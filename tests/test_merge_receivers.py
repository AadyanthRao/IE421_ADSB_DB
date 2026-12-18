"""tools/merge_receivers.py: two receivers that each missed different frames of the
same recording, merged back, compared with the full recording."""

import datetime as dt
import json
import os
import shutil
import subprocess
import sys

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from fake_pi import frames  # noqa: E402
import merge_receivers as mr  # noqa: E402

TOOL = [sys.executable, os.path.join(ROOT, "tools", "merge_receivers.py")]
B2P = os.path.join(ROOT, "converter", "build", "beast2parquet")
T0_NS = int(dt.datetime(2026, 12, 9, 14, 20, 30, tzinfo=dt.timezone.utc).timestamp()) * 1_000_000_000


def iso(ns):
    s, f = divmod(ns, 1_000_000_000)
    return dt.datetime.fromtimestamp(s, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + f".{f:09d}Z"


def convert(fr, t0, path, out, shift_ns=0):
    path.write_bytes(b"".join(f for _, f in fr))
    start = T0_NS + round((fr[0][0] - t0) * 1e9 / 12e6) + shift_ns
    subprocess.run([B2P, str(path), "-o", str(out), "--start", iso(start), "--receiver", "40.04,-88.28"],
                   check=True, capture_output=True)


@pytest.fixture(scope="module")
def setup(encounter, tmp_path_factory):
    if not os.path.exists(B2P):
        pytest.skip("build converter/ first")
    d, _ = encounter
    fr = list(frames((d / "enc.beast").read_bytes()))
    t0 = fr[0][0]
    w = tmp_path_factory.mktemp("merge")
    convert(fr, t0, w / "all.beast", w / "all")
    rx1 = [f for k, f in enumerate(fr) if k % 3]          # misses every 3rd frame
    rx2 = [f for k, f in enumerate(fr) if k % 5]          # misses every 5th
    convert(rx1, t0, w / "rx1.beast", w / "rx1")
    convert(rx2, t0, w / "rx2.beast", w / "rx2")
    convert(rx2, t0, w / "rx2late.beast", w / "rx2late", shift_ns=250_000_000)
    convert(rx2, t0, w / "rx2far.beast", w / "rx2far", shift_ns=3_000_000_000)
    shutil.copytree(w / "rx2", w / "rx2drift")             # 250 ms late, and the clock runs 10 ppm fast
    m = pq.read_table(w / "rx2" / "messages.parquet")
    t = pc.cast(m["t"], pa.int64()).to_numpy()
    t = t + 250_000_000 + ((t - t[0]) * 1e-5).astype(np.int64)
    k = m.column_names.index("t")
    pq.write_table(m.set_column(k, m.schema.field(k), pc.cast(pa.array(t), m.schema.field(k).type)),
                   w / "rx2drift" / "messages.parquet")
    shutil.copytree(w / "rx2", w / "rx2missing")
    os.remove(w / "rx2missing" / "mode_ac.parquet")
    expect = set(_msgs(w / "rx1")) | set(_msgs(w / "rx2"))
    return w, len(fr), expect


def _msgs(folder):
    """(time, address, DF, type code) of each message: frame identity without raw bytes."""
    m = pq.read_table(folder / "messages.parquet", columns=["t", "icao", "df", "tc"]).to_pandas()
    return list(zip(m.t.astype("int64"), m.icao, m.df, m.tc.fillna(-1).astype(int)))


def run(*args):
    return subprocess.run(TOOL + [str(a) for a in args], capture_output=True, text=True)


def test_merge_is_the_union_without_duplicates(setup):
    w, n, expect = setup
    r = run(w / "rx1", w / "rx2", "--out", w / "m")
    assert r.returncode == 0, r.stderr
    got = _msgs(w / "m")
    got_set = set(got)
    assert len(got) == len(got_set)                    # no message twice
    assert got_set == expect                           # every frame heard by either, once
    m = pq.read_table(w / "m" / "messages.parquet").to_pandas()
    assert (m.msg_id.diff().dropna() == 1).all() and m.t.is_monotonic_increasing
    info = json.load(open(w / "m" / "merge.json"))
    assert abs(info["offset_median_s"]) < 1e-6 and info["merged_messages"] == len(got)


def test_other_tables_follow(setup):
    w, _, _ = setup
    ids = set(pq.read_table(w / "m" / "messages.parquet", columns=["msg_id"]).column(0).to_pylist())
    for name in ("airborne_position.parquet", "velocity.parquet", "identification.parquet"):
        t = pq.read_table(w / "m" / name).to_pandas()
        assert t.msg_id.isin(ids).all() and t.msg_id.is_unique and t.msg_id.is_monotonic_increasing, name
    a = pq.read_table(w / "m" / "aircraft.parquet").to_pandas().set_index("icao")
    m = pq.read_table(w / "m" / "messages.parquet", columns=["icao"]).to_pandas()
    assert (a.n_messages.sort_index() == m.icao.value_counts().sort_index()).all()
    assert set(os.listdir(w / "m")) - {"merge.json"} == {f for f in os.listdir(w / "rx1") if f.endswith(".parquet")}


def test_offset_measured_and_limited(setup):
    w, _, _ = setup
    r = run(w / "rx1", w / "rx2late", "--check-only")
    assert r.returncode == 0 and "+250.000 ms at the start" in r.stdout, r.stdout
    r = run(w / "rx1", w / "rx2late", "--out", w / "late")
    assert r.returncode == 0, r.stderr
    assert _msgs(w / "late") == _msgs(w / "m")         # 250 ms put back on rx1's clock
    r = run(w / "rx1", w / "rx2far", "--out", w / "far")
    assert r.returncode != 0 and "over 1.0 s" in r.stderr and not os.path.exists(w / "far"), r.stderr
    assert not os.path.exists(w / "far.partial")
    r = run(w / "rx1", w / "rx2far", "--out", w / "far", "--shift")
    assert r.returncode == 0, r.stderr
    assert _msgs(w / "far") == _msgs(w / "m")          # shifted back: the same merge
    r = run(w / "rx1", w / "rx2", "--out", w / "m")
    assert r.returncode != 0 and "exists" in r.stderr


def test_merged_with_itself_is_unchanged(setup):
    w, _, _ = setup
    r = run(w / "all", w / "all", "--out", w / "self")
    assert r.returncode == 0, r.stderr
    assert _msgs(w / "self") == _msgs(w / "all")       # every message once: one-to-one matching


def test_clock_drift_followed(setup):
    w, _, _ = setup
    r = run(w / "rx1", w / "rx2drift", "--out", w / "drift")
    assert r.returncode == 0, r.stderr
    assert {x[1:] for x in _msgs(w / "drift")} == {x[1:] for x in _msgs(w / "m")}
    assert len(_msgs(w / "drift")) == len(_msgs(w / "m"))   # nothing counted twice, nothing lost
    info = json.load(open(w / "drift" / "merge.json"))
    assert info["offset_end_s"] > info["offset_start_s"] + 0.0005


def test_different_tables_refused(setup):
    w, _, _ = setup
    r = run(w / "rx1", w / "rx2missing", "--check-only")
    assert r.returncode != 0 and "different tables" in r.stderr


def test_hash_does_not_depend_on_nulls_elsewhere():
    a = pa.table({"x": pa.array([1, 2, None], pa.int32()), "b": pa.array([True, False, None])})
    b = pa.table({"x": pa.array([1, 2], pa.int32()), "b": pa.array([True, False])})
    assert list(mr._hash(a)[:2]) == list(mr._hash(b))


def test_close_real_repeats_not_merged():
    """Two different frames with the same content 300 us apart, one heard by each receiver."""
    code = np.array([7], np.uint64)
    d1, d2 = mr.duplicates(np.array([0]), code, np.array([300_000]), code, mr.FLOOR_S)
    assert not d2.any()
    d1, d2 = mr.duplicates(np.array([0]), code, np.array([5_000]), code, mr.FLOOR_S)
    assert d2.all()
