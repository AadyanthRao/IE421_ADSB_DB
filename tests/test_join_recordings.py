"""tools/join_recordings.py: three consecutive pieces of one recording, converted
separately, joined back, compared with converting the recording whole."""

import csv
import datetime as dt
import json
import os
import shutil
import subprocess
import sys

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from fake_pi import frames  # noqa: E402
from join_recordings import merge_aircraft  # noqa: E402

TOOL = [sys.executable, os.path.join(ROOT, "tools", "join_recordings.py")]
B2P = os.path.join(ROOT, "converter", "build", "beast2parquet")
T0 = dt.datetime(2026, 12, 9, 14, 20, 30, tzinfo=dt.timezone.utc)   # 08:20:30 Central
T0_NS = int(T0.timestamp()) * 1_000_000_000


def iso(ns):
    s, f = divmod(ns, 1_000_000_000)
    return dt.datetime.fromtimestamp(s, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + f".{f:09d}Z"


def ns(s):
    """inverse of iso()"""
    whole, frac = s.rstrip("Z").split(".")
    t = dt.datetime.fromisoformat(whole).replace(tzinfo=dt.timezone.utc)
    return int(t.timestamp()) * 1_000_000_000 + int(frac.ljust(9, "0"))


def convert(beast, out, start_ns):
    subprocess.run([B2P, str(beast), "-o", str(out), "--start", iso(start_ns), "--receiver", "40.04,-88.28"],
                   check=True, capture_output=True)


def write_csv(path, rows):
    with open(path, "w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=list(rows[0]))
        wr.writeheader()
        wr.writerows(rows)


def run(csv_path, out, *flags):
    return subprocess.run(TOOL + [str(csv_path), "--out", str(out), *flags], capture_output=True, text=True)


def parquet_names(folder):
    return sorted(n for n in os.listdir(folder) if n.endswith(".parquet"))


def rows_of(w):
    return [r for r in csv.DictReader(open(w / "recordings.csv")) if r["kind"] == "radio-samples"]


@pytest.fixture(scope="module")
def joined(encounter, tmp_path_factory):
    if not os.path.exists(B2P):
        pytest.skip("build converter/ first")
    d, _ = encounter
    beast = (d / "enc.beast").read_bytes()
    fr = list(frames(beast))
    t0 = fr[0][0]
    span = fr[-1][0] - t0
    w = tmp_path_factory.mktemp("join")
    convert(d / "enc.beast", w / "whole", T0_NS)
    rows = []
    cuts = [t0, t0 + span // 3, t0 + 2 * span // 3, fr[-1][0] + 1]
    for k in range(3):
        part = [(ts, f) for ts, f in fr if cuts[k] <= ts < cuts[k + 1]]
        p = w / f"piece{k}.beast"
        p.write_bytes(b"".join(f for _, f in part))
        start = T0_NS + round((part[0][0] - t0) * 1e9 / 12e6)
        convert(p, w / f"piece{k}", start)
        rows.append({"source": p.name, "kind": "radio-samples", "receiver": "rx1", "status": "converted",
                     "out_dir": str(w / f"piece{k}"), "name_start_utc": iso(start), "start_utc": iso(start)})
    rows.insert(1, {"source": "video.mp4", "kind": "video", "receiver": "", "status": "listed (video is not converted)",
                    "out_dir": "", "name_start_utc": iso(T0_NS), "start_utc": iso(T0_NS)})
    write_csv(w / "recordings.csv", list(reversed(rows)))     # order in the file must not matter
    r = subprocess.run(TOOL + [str(w / "recordings.csv"), "--out", str(w / "joined")],
                       capture_output=True, text=True, check=True)
    return w, r.stdout


def test_messages_and_ids(joined):
    w, out = joined
    assert "20261209 rx1: 3 pieces" in out
    j = pq.read_table(w / "joined" / "20261209_rx1" / "messages.parquet").to_pandas()
    whole = pq.read_table(w / "whole" / "messages.parquet").to_pandas()
    assert len(j) == len(whole)
    assert (j.msg_id.diff().dropna() == 1).all() and j.msg_id.iloc[0] == 1      # renumbered, still in order
    dt_ns = (j.t.astype("int64").to_numpy() - whole.t.astype("int64").to_numpy())
    assert abs(dt_ns).max() <= 2                                               # same times, within 2 ns
    assert (j.raw.to_numpy() == whole.raw.to_numpy()).all()


def test_tables_point_at_the_right_messages(joined):
    w, _ = joined
    j = w / "joined" / "20261209_rx1"
    msgs = pq.read_table(j / "messages.parquet", columns=["msg_id", "icao"]).to_pandas().set_index("msg_id")
    for name in ("airborne_position.parquet", "velocity.parquet", "identification.parquet"):
        t = pq.read_table(j / name).to_pandas()
        assert t.msg_id.isin(msgs.index).all(), name
        assert t.msg_id.is_unique, name
    pos_j = pq.read_table(j / "airborne_position.parquet").to_pandas().dropna(subset=["lat"])
    pos_w = pq.read_table(w / "whole" / "airborne_position.parquet").to_pandas().dropna(subset=["lat"])
    # positions restart decoding at each seam: a few may be lost, none invented
    assert 0.95 * len(pos_w) <= len(pos_j) <= len(pos_w)


def test_aircraft_merged_like_the_loader(joined):
    w, _ = joined
    a = pq.read_table(w / "joined" / "20261209_rx1" / "aircraft.parquet").to_pandas().set_index("icao").sort_index()
    b = pq.read_table(w / "whole" / "aircraft.parquet").to_pandas().set_index("icao").sort_index()
    assert list(a.index) == list(b.index)
    assert (a.n_messages == b.n_messages).all()
    assert (abs(a.first_seen - b.first_seen).dt.total_seconds() < 1e-6).all()
    assert (abs(a.last_seen - b.last_seen).dt.total_seconds() < 1e-6).all()
    assert (a.callsign.fillna("") == b.callsign.fillna("")).all()


def test_join_json_and_refusals(joined):
    w, _ = joined
    info = json.load(open(w / "joined" / "20261209_rx1" / "join.json"))
    assert info["pieces"] == 3 and info["seam_gaps_s"]["over_60_s"] == 0
    assert [p["msg_id_offset"] for p in info["pieces_detail"]][0] == 0
    # a second run must not overwrite
    r = subprocess.run(TOOL + [str(w / "recordings.csv"), "--out", str(w / "joined")], capture_output=True, text=True)
    assert r.returncode != 0 and "already exist" in (r.stderr + r.stdout)
    # overlapping pieces (the same piece listed twice under another name) are refused
    rows = list(csv.DictReader(open(w / "recordings.csv")))
    dup = dict(next(r for r in rows if r["out_dir"].endswith("piece1")), source="copy")
    write_csv(w / "dup.csv", rows + [dup])
    r = subprocess.run(TOOL + [str(w / "dup.csv"), "--out", str(w / "dupout")], capture_output=True, text=True)
    assert r.returncode != 0 and "overlapping" in (r.stderr + r.stdout)


def test_same_tables_as_the_whole_conversion(joined):
    # tables empty in every piece (target_state, mode_ac, ... on a short capture) are still written,
    # with the pieces' schema: risk/ and verify/ open them unconditionally
    w, _ = joined
    j = w / "joined" / "20261209_rx1"
    assert parquet_names(j) == parquet_names(w / "whole")
    for name in parquet_names(j):
        a, b = pq.ParquetFile(j / name), pq.ParquetFile(w / "whole" / name)
        assert a.schema_arrow.equals(b.schema_arrow), name
        if b.metadata.num_rows == 0:
            assert a.metadata.num_rows == 0, name


def test_refusal_leaves_no_partial_and_skip_existing(joined):
    w, _ = joined
    out = w / "joined"
    stale = out / "20261209_rx1.partial"
    stale.mkdir()
    (stale / "junk.parquet").write_bytes(b"x")
    r = run(w / "recordings.csv", out)
    assert r.returncode != 0 and "already exist" in r.stderr and "20261209_rx1" in r.stderr
    before = sorted(os.listdir(out))
    r = run(w / "recordings.csv", out, "--dry-run")                # reported in a dry run too
    assert r.returncode != 0 and "already exist" in r.stderr and "would refuse" in r.stdout
    assert sorted(os.listdir(out)) == before
    r = run(w / "recordings.csv", out, "--skip-existing")
    assert r.returncode == 0 and "skipped" in r.stdout
    assert sorted(os.listdir(out)) == before                       # nothing rewritten
    # a real run removes a stale .partial before writing, and leaves none behind
    shutil.rmtree(out / "20261209_rx1")
    r = run(w / "recordings.csv", out)
    assert r.returncode == 0, r.stderr
    assert sorted(os.listdir(out)) == ["20261209_rx1"]
    assert "junk.parquet" not in os.listdir(out / "20261209_rx1")


def test_dry_run_writes_nothing(joined):
    w, _ = joined
    r = run(w / "recordings.csv", w / "dry", "--dry-run")
    assert r.returncode == 0 and "20261209 rx1: 3 pieces" in r.stdout
    assert not (w / "dry").exists()


def test_empty_piece_and_missing_table(joined, tmp_path):
    w, _ = joined
    rows = rows_of(w)
    by = {r["source"]: r for r in rows}
    # a 0-message piece between piece0 and piece1, and piece2 without velocity.parquet
    (tmp_path / "none.beast").write_bytes(b"")
    empty = tmp_path / "empty"
    convert(tmp_path / "none.beast", empty, ns(by["piece1.beast"]["start_utc"]))
    assert pq.ParquetFile(empty / "messages.parquet").metadata.num_rows == 0
    p2 = tmp_path / "piece2"
    shutil.copytree(by["piece2.beast"]["out_dir"], p2)
    os.remove(p2 / "velocity.parquet")
    rows2 = [by["piece0.beast"], dict(by["piece1.beast"], source="empty.beast", out_dir=str(empty)),
             by["piece1.beast"], dict(by["piece2.beast"], out_dir=str(p2))]   # equal times keep file order
    write_csv(tmp_path / "r.csv", rows2)
    r = run(tmp_path / "r.csv", tmp_path / "out")
    assert r.returncode == 0, r.stderr
    j = tmp_path / "out" / "20261209_rx1"
    assert parquet_names(j) == parquet_names(w / "whole")
    n = [pq.ParquetFile(os.path.join(x["out_dir"], "messages.parquet")).metadata.num_rows for x in rows]
    assert pq.ParquetFile(j / "messages.parquet").metadata.num_rows == sum(n)
    v = [pq.ParquetFile(os.path.join(by[s]["out_dir"], "velocity.parquet")).metadata.num_rows
         for s in ("piece0.beast", "piece1.beast")]
    assert pq.ParquetFile(j / "velocity.parquet").metadata.num_rows == sum(v)
    info = json.load(open(j / "join.json"))
    assert info["pieces"] == 4 and [p["messages"] for p in info["pieces_detail"]][1] == 0


def test_gaps_refused_and_skipped_rows_reported(joined, tmp_path):
    w, _ = joined
    rows = rows_of(w)
    by = {r["source"]: r for r in rows}
    # piece2 converted with a start 120 s later: a 2-minute hole at the second seam
    late = tmp_path / "late"
    start = ns(by["piece2.beast"]["start_utc"]) + 120_000_000_000
    convert(w / "piece2.beast", late, start)
    gap_rows = [by["piece0.beast"], by["piece1.beast"],
                dict(by["piece2.beast"], source="late.beast", out_dir=str(late),
                     name_start_utc=iso(start), start_utc=iso(start))]
    failed = dict(by["piece1.beast"], source="bad.beast", status="failed (exit 1); see bad.log", out_dir="")
    write_csv(tmp_path / "gap.csv", gap_rows + [failed])
    r = run(tmp_path / "gap.csv", tmp_path / "out")
    assert r.returncode != 0 and "piece1.beast -> late.beast" in r.stderr and "--allow-gaps" in r.stderr
    assert "1 radio row(s) not converted" in r.stdout and "failed (exit 1)" in r.stdout
    assert not (tmp_path / "out" / "20261209_rx1").exists()
    assert not (tmp_path / "out" / "20261209_rx1.partial").exists()
    r = run(tmp_path / "gap.csv", tmp_path / "out", "--allow-gaps")
    assert r.returncode == 0, r.stderr
    assert "1 over 60 s" in r.stdout


def _ac(rows):
    ts = pa.timestamp("ns", tz="UTC")
    schema = pa.schema([pa.field("icao", pa.int32(), False), pa.field("icao_hex", pa.string(), False),
                        pa.field("first_seen", ts, False), pa.field("last_seen", ts, False),
                        pa.field("n_messages", pa.int64(), False), pa.field("n_positions", pa.int64(), False),
                        pa.field("callsign", pa.string()), pa.field("category", pa.string()),
                        pa.field("adsb_version", pa.int16()), pa.field("non_icao", pa.bool_(), False)])
    cols = list(zip(*rows))
    return pa.Table.from_arrays([pa.array(c, type=f.type) for c, f in zip(cols, schema)], schema=schema)


def test_merge_aircraft_rules():
    T = pd.Timestamp("2026-12-09T14:20:30Z")
    s = pd.Timedelta(seconds=1)
    # icao, hex, first, last, n_msg, n_pos, callsign, category, adsb_version, non_icao
    p0 = _ac([(1, "000001", T, T + 10 * s, 5, 2, "AAL1", "A3", 2, False),
              (2, "000002", T, T + 5 * s, 3, 0, None, None, None, True),
              (3, "000003", T, T + 5 * s, 1, 0, None, None, None, False)])
    p1 = _ac([(1, "000001", T + 100 * s, T + 150 * s, 7, 4, None, None, None, False),
              (2, "000002", T + 100 * s, T + 120 * s, 4, 1, "N123", "A1", 1, False)])
    p2 = _ac([(1, "000001", T + 200 * s, T + 210 * s, 1, 1, "AAL1X", "A5", None, False)])
    m = merge_aircraft([p0, p1, p2])
    assert m.schema.equals(p0.schema)
    d = m.to_pylist()
    a = {r["icao"]: r for r in d}
    assert [r["icao"] for r in d] == [1, 2, 3]
    assert a[1]["first_seen"] == T and a[1]["last_seen"] == T + 210 * s
    assert (a[1]["n_messages"], a[1]["n_positions"]) == (13, 7)
    assert a[1]["callsign"] == "AAL1X" and a[1]["category"] == "A5"     # latest piece that has one
    assert a[1]["adsb_version"] == 2                                     # later pieces null: kept
    assert a[1]["non_icao"] is False
    assert a[2]["non_icao"] is True                                      # any piece says so
    assert (a[2]["callsign"], a[2]["category"], a[2]["adsb_version"]) == ("N123", "A1", 1)
    assert (a[3]["callsign"], a[3]["category"], a[3]["adsb_version"]) == (None, None, None)  # nulls preserved
