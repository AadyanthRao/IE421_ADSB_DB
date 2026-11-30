"""End-to-end and unit tests. Run from the project root after building:

    cmake -S converter -B converter/build -DG19_CORE=../IE421-G19-ADSB/core && cmake --build converter/build
    python3 -m pytest -q tests

The end-to-end test writes a scripted capture with a known answer
(converter/tests/make_encounter.cpp), converts it, checks positions against
the ground truth and checks that the collision ranking puts the scripted
near miss first.
"""

import os
import subprocess
import sys

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(ROOT, "converter", "build")
sys.path.insert(0, os.path.join(ROOT, "risk"))
import collision_risk as cr  # noqa: E402


# ---------------------------------------------------------------- unit tests

def test_cpa_head_on():
    # j 10 NM east of i, closing at 600 kt, same level: CPA 0 NM after 60 s
    t, d, dz = cr.cpa(np.array([10.0]), np.array([0.0]), np.array([-600.0]), np.array([0.0]),
                      np.array([0.0]), np.array([0.0]), 300)
    assert t[0] == pytest.approx(60.0)
    assert d[0] == pytest.approx(0.0, abs=1e-9)


def test_cpa_diverging_is_now():
    t, d, _ = cr.cpa(np.array([5.0]), np.array([0.0]), np.array([100.0]), np.array([0.0]),
                     np.array([0.0]), np.array([0.0]), 300)
    assert t[0] == 0.0 and d[0] == pytest.approx(5.0)


def test_cpa_clipped_to_horizon():
    # would meet in 600 s, horizon 300 s: report the state at 300 s
    t, d, _ = cr.cpa(np.array([10.0]), np.array([0.0]), np.array([-60.0]), np.array([0.0]),
                     np.array([0.0]), np.array([0.0]), 300)
    assert t[0] == pytest.approx(300.0) and d[0] == pytest.approx(5.0)


def test_risk_monotone():
    p = cr.risk_probability(np.array([0.1, 0.5, 1.0, 3.0]), np.zeros(4), np.full(4, 30.0), np.zeros(4), 1.0, 1000.0)
    assert np.all(np.diff(p) < 0) and p[0] > 0.99 and p[-1] < 0.01
    p_v = cr.risk_probability(np.zeros(3), np.array([0.0, 900.0, 3000.0]), np.full(3, 30.0), np.zeros(3), 1.0, 1000.0)
    assert np.all(np.diff(p_v) < 0)


def test_risk_more_uncertain_further_ahead():
    near = cr.risk_probability(np.array([2.0]), np.array([0.0]), np.array([10.0]), np.array([0.0]), 1.0, 1000.0)
    far = cr.risk_probability(np.array([2.0]), np.array([0.0]), np.array([290.0]), np.array([0.0]), 1.0, 1000.0)
    assert far[0] > near[0]  # a 2 NM miss predicted 5 min out is less certain to stay a miss


# ---------------------------------------------------------------- end to end

@pytest.fixture(scope="module")
def encounter(tmp_path_factory):
    exe = os.path.join(BUILD, "make_encounter")
    b2p = os.path.join(BUILD, "beast2parquet")
    if not (os.path.exists(exe) and os.path.exists(b2p)):
        pytest.skip("build converter/ first")
    d = tmp_path_factory.mktemp("enc")
    subprocess.run([exe, str(d / "enc.beast"), str(d / "truth.csv")], check=True)
    r = subprocess.run([b2p, str(d / "enc.beast"), "-o", str(d / "pq"), "--start", "2026-11-19T15:36:00Z",
                        "--receiver", "40.04,-88.28"], check=True, capture_output=True, text=True)
    return d, r.stdout


def test_counts(encounter):
    d, out = encounter
    m = pq.read_table(d / "pq" / "messages.parquet").to_pandas()
    assert len(m) == 25240  # every frame but the unconfirmed Address/Parity one
    assert "1 Address/Parity from unconfirmed aircraft dropped" in out
    assert m.msg_id.is_monotonic_increasing and m.msg_id.iloc[0] == 1
    a = pq.read_table(d / "pq" / "aircraft.parquet").to_pandas()
    assert sorted(a.icao_hex) == [f"AAA00{i}" for i in range(1, 9)]
    assert set(a.callsign.dropna()) == {f"AAA00{i}" for i in range(1, 8)}  # the taxiing one sends no ident
    # every per-kind row points at a message (normalisation: 1:1 on msg_id)
    for t in ["identification", "airborne_position", "surface_position", "velocity", "altitude_reply",
              "identity_reply", "all_call"]:
        ids = pq.read_table(d / "pq" / f"{t}.parquet", columns=["msg_id"]).column(0).to_numpy()
        assert np.isin(ids, m.msg_id.to_numpy()).all(), t
        assert len(np.unique(ids)) == len(ids), t


def test_positions_match_truth(encounter):
    d, _ = encounter
    m = pq.read_table(d / "pq" / "messages.parquet", columns=["msg_id", "icao", "t"]).to_pandas()
    tr = pd.read_csv(d / "truth.csv")
    tr["icao"] = tr.icao.apply(lambda h: int(h, 16))
    t0 = pd.Timestamp("2026-11-19T15:36:00Z")
    for kind, tol_m in [("airborne_position", 15.0), ("surface_position", 5.0)]:
        p = pq.read_table(d / "pq" / f"{kind}.parquet").to_pandas().merge(m, on="msg_id").dropna(subset=["lat"])
        assert len(p) > 500
        for ic, g in p.groupby("icao"):
            truth = tr[tr.icao == ic].sort_values("t_s")
            ts = (g.t - t0).dt.total_seconds().to_numpy()
            # truth is sampled every second: interpolate it to each message time
            lat = np.interp(ts, truth.t_s, truth.lat)
            lon = np.interp(ts, truth.t_s, truth.lon)
            err_m = 1852 * 60 * np.hypot(g.lat - lat, (g.lon - lon) * np.cos(np.radians(lat)))
            assert np.percentile(err_m, 99) < tol_m, (kind, hex(ic), np.percentile(err_m, 99))


def test_ranking_puts_scripted_near_miss_first(encounter):
    d, _ = encounter
    subprocess.run([sys.executable, os.path.join(ROOT, "risk", "collision_risk.py"), str(d / "pq"),
                    "--min-alt-ft", "500"], check=True, capture_output=True)
    r = pd.read_csv(d / "pq" / "risk_pairs.csv")
    assert (r.hex1.iloc[0], r.hex2.iloc[0]) == ("AAA001", "AAA002")
    assert r.d_cpa_nm.iloc[0] == pytest.approx(0.336, abs=0.05)
    assert r.dz_cpa_ft.iloc[0] == pytest.approx(300, abs=60)
    assert (r.hex1.iloc[1], r.hex2.iloc[1]) == ("AAA005", "AAA006")
    par = r[(r.hex1 == "AAA003") & (r.hex2 == "AAA004")]
    assert par.risk.iloc[0] < 1e-3  # parallel, 5 NM apart
