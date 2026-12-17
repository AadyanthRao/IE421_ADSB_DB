"""Ranking rules on small hand-made Parquet tables (no converter build needed)."""

import os
import subprocess
import sys

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T0 = pd.Timestamp("2026-11-20T12:00:00Z")
A, B, C = 0xA00001, 0xA00002, 0xA00003


def leg(icao, seconds, lat, lon=-88.0, alt=3000.0, df=17, gs=0.0, gnss=False):
    """One position and one velocity report a second. lat / alt: constant or function of seconds.
    gs=None: no velocity report. gnss: alt is GNSS height, not pressure altitude."""
    f = lambda v, s: float(v(s) if callable(v) else v)  # noqa: E731
    return [(s, icao, df, f(lat, s), lon, f(alt, s), gs, gnss) for s in seconds]


def rank(tmp_path, rows, *options):
    rows = sorted(rows, key=lambda r: r[0])
    msg, pos, vel = [], [], []
    for n, (s, icao, df, lat, lon, alt, gs, gnss) in enumerate(rows):
        t = T0 + pd.Timedelta(seconds=s)
        msg += [(2 * n, t, icao, df, 11), (2 * n + 1, t, icao, df, 19)]
        pos.append((2 * n, lat, lon, alt, gnss))
        if gs is not None:
            vel.append((2 * n + 1, gs, 0.0, 0.0, None))
    u = pa.uint64()
    tables = {
        "messages": pa.table({"msg_id": pa.array([m[0] for m in msg], u),
                              "t": pa.array([m[1].value for m in msg], pa.timestamp("ns", "UTC")),
                              "icao": pa.array([m[2] for m in msg], pa.uint32()),
                              "df": pa.array([m[3] for m in msg], pa.uint8()),
                              "tc": pa.array([m[4] for m in msg], pa.uint8())}),
        "airborne_position": pa.table({"msg_id": pa.array([p[0] for p in pos], u), "lat": [p[1] for p in pos],
                                       "lon": [p[2] for p in pos], "alt_ft": [p[3] for p in pos],
                                       "alt_gnss": [p[4] for p in pos]}),
        "velocity": pa.table({"msg_id": pa.array([v[0] for v in vel], u), "gs_kt": [v[1] for v in vel],
                              "track_deg": [v[2] for v in vel], "vrate_fpm": [v[3] for v in vel],
                              "gnss_baro_diff_ft": pa.array([v[4] for v in vel], pa.float64())}),
    }
    ids = sorted({r[1] for r in rows})
    tables["aircraft"] = pa.table({"icao": pa.array(ids, pa.uint32()), "icao_hex": [f"{i:06X}" for i in ids],
                                   "callsign": [None] * len(ids), "non_icao": [False] * len(ids)},)
    for name, t in tables.items():
        pq.write_table(t, tmp_path / f"{name}.parquet")
    subprocess.run([sys.executable, os.path.join(ROOT, "risk", "collision_risk.py"), str(tmp_path), *options],
                   check=True, capture_output=True, text=True)
    pairs = pd.read_csv(tmp_path / "risk_pairs.csv").set_index(["hex1", "hex2"])
    return pairs, pd.read_parquet(tmp_path / "risk_events.parquet")


def test_floor_applies_to_the_latest_position(tmp_path):
    """A drops below the floor at 31 s. Its last high report must not stand in for it afterwards."""
    _, ev = rank(tmp_path, leg(A, range(60), 41.0, alt=lambda s: 1600 if s <= 30 else 1200)
                 + leg(B, range(60), 41.005, alt=2000))
    assert ev.t.max() == T0 + pd.Timedelta(seconds=30)


def test_rebroadcast_does_not_replace_an_aircrafts_own_position(tmp_path):
    """A reports itself 12 NM from B, while DF18 under A's address sits on top of B (and is newest at each step)."""
    rows = (leg(A, [s + 0.5 for s in range(60)], 41.2) + leg(A, range(60), 41.001, df=18)
            + leg(B, range(60), 41.0))
    pairs, _ = rank(tmp_path, rows)
    assert pairs.min_range_nm.loc[("A00001", "A00002")] > 11
    pairs, _ = rank(tmp_path, rows, "--include-non-icao")
    assert pairs.min_range_nm.loc[("A00001", "A00002")] < 0.1


def test_satellite_height_is_not_compared_with_pressure_altitude(tmp_path):
    """A is level with B by pressure altitude. Its GNSS reports, 800 ft higher and the newest, must not count."""
    rows = (leg(A, [s + 0.5 for s in range(60)], 41.0) + leg(A, range(60), 41.0, alt=3800, gnss=True)
            + leg(B, range(60), 41.005))
    _, ev = rank(tmp_path, rows)
    assert len(ev) and ev.dz_now_ft.max() < 1


def test_aircraft_heard_only_through_rebroadcast_is_kept(tmp_path):
    pairs, _ = rank(tmp_path, leg(C, range(60), 41.005, df=18) + leg(B, range(60), 41.0))
    assert pairs.kind.loc[("A00002", "A00003")] == "encounter"


def test_separate_meetings_are_not_added_together(tmp_path):
    """A and B meet twice for 40 s, ten minutes apart; C stays with B for 100 s.
    The reports end just after a grid step, so nothing is carried to the next one."""
    twice = [*range(0, 36), *range(600, 636)]
    pairs, _ = rank(tmp_path, leg(A, twice, 41.005) + leg(B, range(640), 41.0)
                    + leg(C, range(200, 296), 40.995), "--max-age", "4")
    ab, bc = pairs.loc[("A00001", "A00002")], pairs.loc[("A00002", "A00003")]
    assert ab.kind == "encounter" and ab.time_inside_s == 40 and ab.time_inside_total_s == 80
    assert bc.kind == "sustained" and bc.time_inside_s == 100


def test_short_dropout_does_not_split_a_meeting(tmp_path):
    seconds = [*range(0, 50), *range(80, 130)]
    pairs, _ = rank(tmp_path, leg(A, seconds, 41.005) + leg(B, range(130), 41.0))
    assert pairs.kind.loc[("A00001", "A00002")] == "sustained"


def test_no_pair_ever_inside(tmp_path):
    pairs, _ = rank(tmp_path, leg(A, range(30), 41.1) + leg(B, range(30), 41.0))
    assert pairs.kind.tolist() == ["predicted only"] and pairs.time_inside_s.tolist() == [0]


def altitude_of_a(ev, second):
    return ev.alt1_ft[ev.t == T0 + pd.Timedelta(seconds=second)].item()


def test_one_altitude_step_is_not_a_steep_climb(tmp_path):
    """A sends no velocity. Its last two positions are 0.5 s and one 25 ft step apart."""
    _, ev = rank(tmp_path, leg(A, range(31), 41.005, gs=None) + leg(A, [30.5], 41.005, alt=3025, gs=None)
                 + leg(B, range(60), 41.0))
    assert abs(altitude_of_a(ev, 45) - 3025) < 100


def test_real_climb_without_velocity_reports_is_followed(tmp_path):
    """A climbs 1,500 ft/min and goes silent after 30 s."""
    climb = lambda s: 3000 + 25 * s  # noqa: E731
    _, ev = rank(tmp_path, leg(A, range(31), 41.005, alt=climb, gs=None) + leg(B, range(60), 41.0))
    assert abs(altitude_of_a(ev, 45) - climb(45)) < 1


def test_aircraft_with_under_2_s_of_history_is_kept_level(tmp_path):
    _, ev = rank(tmp_path, leg(A, [0], 41.005, gs=None) + leg(A, [0.6], 41.005, alt=3025, gs=None)
                 + leg(B, range(30), 41.0))
    assert altitude_of_a(ev, 15) == 3025


def test_ground_test_signals_are_dropped(tmp_path):
    """Two test addresses at one fixed point must not become the top near miss."""
    pairs, _ = rank(tmp_path, leg(0xFAA303, range(10), 41.0, alt=60000, df=18, gs=None)
                    + leg(0xFAA304, range(10), 41.0, alt=60000, df=18, gs=None)
                    + leg(A, range(30), 41.1) + leg(B, range(30), 41.0))
    assert pairs.index.tolist() == [("A00001", "A00002")]
