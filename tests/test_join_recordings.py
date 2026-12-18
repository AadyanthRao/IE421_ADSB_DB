"""tools/join_recordings.py: three consecutive pieces of one recording, converted
separately, joined back, compared with converting the recording whole."""

import csv
import datetime as dt
import json
import os
import subprocess
import sys

import pyarrow.parquet as pq
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from fake_pi import frames  # noqa: E402

TOOL = [sys.executable, os.path.join(ROOT, "tools", "join_recordings.py")]
B2P = os.path.join(ROOT, "converter", "build", "beast2parquet")
T0 = dt.datetime(2026, 12, 9, 14, 20, 30, tzinfo=dt.timezone.utc)   # 08:20:30 Central
T0_NS = int(T0.timestamp()) * 1_000_000_000


def iso(ns):
    s, f = divmod(ns, 1_000_000_000)
    return dt.datetime.fromtimestamp(s, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + f".{f:09d}Z"


def convert(beast, out, start_ns):
    subprocess.run([B2P, str(beast), "-o", str(out), "--start", iso(start_ns), "--receiver", "40.04,-88.28"],
                   check=True, capture_output=True)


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
    with open(w / "recordings.csv", "w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=list(rows[0]))
        wr.writeheader()
        wr.writerows(reversed(rows))                           # order in the file must not matter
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
    assert abs(dt_ns).max() <= 2                                               # same times, to the ns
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
    assert r.returncode != 0 and "exists" in (r.stderr + r.stdout)
    # overlapping pieces (the same piece listed twice under another name) are refused
    rows = list(csv.DictReader(open(w / "recordings.csv")))
    dup = dict(next(r for r in rows if r["out_dir"].endswith("piece1")), source="copy")
    with open(w / "dup.csv", "w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=list(rows[0]))
        wr.writeheader()
        wr.writerows(rows + [dup])
    r = subprocess.run(TOOL + [str(w / "dup.csv"), "--out", str(w / "dupout")], capture_output=True, text=True)
    assert r.returncode != 0 and "overlapping" in (r.stderr + r.stdout)
