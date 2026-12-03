"""Tests for the pure logic in verify/audit_pairs.py (needs numpy and pandas).

    python3 -m pytest verify/test_audit_pairs.py     or     python3 verify/test_audit_pairs.py
"""

from __future__ import annotations

import os
import sys
from types import SimpleNamespace

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from audit_pairs import (AIRPORTS, aircraft_class, bracket_gap_s, build_parser, check_pair,  # noqa: E402
                         heading_diff, label_pair, measure, nearest_airport)

T0 = pd.Timestamp("2026-11-20T16:00:00Z")


def opts(**kw):
    o = build_parser().parse_args(["ranking.csv", "tracks.jsonl", "-o", "out.csv"])
    o.airports = AIRPORTS
    for k, v in kw.items():
        setattr(o, k, v)
    return o


def facts(**kw):
    m = {"seconds_compared": 300, "min_range_nm": 0.8, "dz_at_min_ft": 100.0, "seconds_inside": 20,
         "min_abs_dz_inside_ft": 100.0, "seconds_within_formation": 0, "seconds_close": 0,
         "heading_diff_deg": 90.0, "speed_diff_kt": 40.0, "max_alt_ft": 8000.0,
         "major_airport": "ORD", "major_airport_nm": 30.0, "small_airport": "DKB", "small_airport_nm": 20.0,
         "range_at_ranked_nm": 0.8, "dz_at_ranked_ft": 100.0, "gap_at_ranked_s": 1.0,
         "age_at_ranked_s": 0.5, "has_ranked_moment": True}
    m.update(kw)
    return m


def test_heading_diff_wraps():
    assert heading_diff(350, 10) == 20
    assert heading_diff(10, 350) == 20
    assert heading_diff(0, 180) == 180
    assert heading_diff(270, 270) == 0


def test_aircraft_class():
    assert aircraft_class("N314PB") == "private"
    assert aircraft_class("N61US ") == "private"
    assert aircraft_class("SWA2177") == "operator"
    assert aircraft_class("CXK1114") == "operator"
    assert aircraft_class(None) == "unknown"
    assert aircraft_class(float("nan")) == "unknown"


def test_nearest_airport():
    code, d = nearest_airport(41.98, -87.90)
    assert code == "ORD" and d < 1
    code, d = nearest_airport(41.93, -88.70, major_only=True)
    assert code in ("ORD", "MDW") and d > 30


def test_label_order():
    o = opts()
    assert label_pair(facts(seconds_compared=3), o) == "no data"
    assert label_pair(facts(heading_diff_deg=2, speed_diff_kt=3, seconds_within_formation=200, seconds_close=200), o) == "formation"
    # a close pass is reported even right next to an airfield and at low altitude
    assert label_pair(facts(seconds_close=4, small_airport_nm=2, max_alt_ft=2000), o) == "close pass"
    assert label_pair(facts(heading_diff_deg=3, speed_diff_kt=10, major_airport_nm=6, max_alt_ft=2100,
                            min_range_nm=0.9), o) == "parallel approach"
    assert label_pair(facts(seconds_inside=0, min_abs_dz_inside_ft=float("inf")), o) == "never close"
    assert label_pair(facts(min_abs_dz_inside_ft=1000), o) == "vertical 1000 ft"
    assert label_pair(facts(min_abs_dz_inside_ft=500), o) == "vertical 500 ft"
    assert label_pair(facts(small_airport_nm=2, max_alt_ft=2000), o) == "airfield traffic"
    assert label_pair(facts(), o) == "unexplained"


def test_label_handles_missing_velocity():
    o = opts()
    assert label_pair(facts(heading_diff_deg=None, speed_diff_kt=None, seconds_within_formation=500), o) == "unexplained"


def test_check_outcomes():
    o = opts()
    row = SimpleNamespace(min_range_nm=0.80, dz_at_min_range_ft=100.0)
    assert check_pair(facts(), row, o) == "agrees"
    assert check_pair(facts(dz_at_ranked_ft=-100.0), row, o) == "agrees"  # sign of dz is not compared
    assert check_pair(facts(range_at_ranked_nm=1.2), row, o) == "disagrees: range"
    assert check_pair(facts(dz_at_ranked_ft=400.0), row, o) == "disagrees: vertical"
    assert check_pair(facts(gap_at_ranked_s=25.0, age_at_ranked_s=14.0, range_at_ranked_nm=None), row, o) == "ranking dead-reckoned"
    assert check_pair(facts(gap_at_ranked_s=400.0, age_at_ranked_s=120.0, range_at_ranked_nm=None), row, o) == "no position in tracks"
    assert check_pair(facts(gap_at_ranked_s=float("inf"), age_at_ranked_s=float("inf")), row, o) == "no position in tracks"
    nan = float("nan")
    assert check_pair(facts(), SimpleNamespace(min_range_nm=nan, dz_at_min_range_ft=nan), o) == "cannot check"
    assert check_pair(facts(has_ranked_moment=False), row, o) == "cannot check"
    assert check_pair(facts(seconds_compared=2), row, o) == "cannot check"
    assert check_pair(facts(range_at_ranked_nm=None, dz_at_ranked_ft=None), row, o) == "cannot check"


def _track(seconds):
    return pd.DataFrame({"t": pd.DatetimeIndex([T0 + pd.Timedelta(seconds=s) for s in seconds]).as_unit("ns")})


def test_bracket_gap():
    p = _track([0, 2, 30])
    assert bracket_gap_s(p, T0 + pd.Timedelta(seconds=1)) == 2.0
    assert bracket_gap_s(p, T0 + pd.Timedelta(seconds=10)) == 28.0
    assert bracket_gap_s(p, T0 + pd.Timedelta(seconds=2)) == 0.0
    assert bracket_gap_s(p, T0 - pd.Timedelta(seconds=1)) == float("inf")
    assert bracket_gap_s(p, T0 + pd.Timedelta(seconds=31)) == float("inf")
    assert bracket_gap_s(None, T0) == float("inf")


def _pos(lat0, lon0, dlat, dlon, alt, n=121):
    t = pd.DatetimeIndex([T0 + pd.Timedelta(seconds=s) for s in range(n)]).as_unit("ns")
    return pd.DataFrame({"t": t, "lat": [lat0 + dlat * s for s in range(n)],
                         "lon": [lon0 + dlon * s for s in range(n)], "alt": [float(alt)] * n})


def _vel(gs, trk, n=121):
    t = pd.DatetimeIndex([T0 + pd.Timedelta(seconds=s) for s in range(n)]).as_unit("ns")
    return pd.DataFrame({"t": t, "gs": [float(gs)] * n, "trk": [float(trk)] * n, "vr": [0.0] * n})


def test_measure_on_a_known_crossing():
    # A flies due north through (42.00, -89.00) at t=60 s; B flies due east through the
    # same point at the same second, 300 ft higher. Far from every airport in the table.
    step = 0.0005  # degrees of latitude per second = 0.03 NM/s = 108 kt
    pos = {"AAAAAA": _pos(42.0 - 60 * step, -89.0, step, 0.0, 3000),
           "BBBBBB": _pos(42.0, -89.0 - 60 * step, 0.0, step, 3300)}
    vel = {"AAAAAA": _vel(108, 0), "BBBBBB": _vel(80, 90)}
    when = T0 + pd.Timedelta(seconds=60)
    row = SimpleNamespace(hex1="aaaaaa", hex2="bbbbbb", t=str(when), t_min_range=str(when),
                          min_range_nm=0.0, dz_at_min_range_ft=300.0)
    o = opts()
    m = measure(row, pos, vel, o)
    assert m["t_min"] == when
    assert m["min_range_nm"] < 1e-6 and m["range_at_ranked_nm"] < 1e-6
    assert m["dz_at_min_ft"] == -300.0 and m["dz_at_ranked_ft"] == -300.0
    assert m["heading_diff_deg"] == 90.0 and m["speed_diff_kt"] == 28.0
    assert m["gap_at_ranked_s"] == 0.0
    assert m["seconds_close"] > 0
    assert label_pair(m, o) == "close pass"
    assert check_pair(m, row, o) == "agrees"


def test_formation_needs_vertical_closeness_too():
    # same heading and speed, 0.1 NM apart sideways but 8,000 ft apart vertically
    pos = {"AAAAAA": _pos(42.0, -89.0, 0.0005, 0.0, 3000, n=400),
           "BBBBBB": _pos(42.0, -89.0 + 0.1 / 60 / 0.743, 0.0005, 0.0, 11000, n=400)}
    vel = {"AAAAAA": _vel(108, 0, n=400), "BBBBBB": _vel(108, 0, n=400)}
    when = T0 + pd.Timedelta(seconds=200)
    row = SimpleNamespace(hex1="AAAAAA", hex2="BBBBBB", t=str(when), t_min_range=str(when),
                          min_range_nm=0.1, dz_at_min_range_ft=8000.0)
    o = opts()
    m = measure(row, pos, vel, o)
    assert m["seconds_within_formation"] == 0
    assert label_pair(m, o) != "formation"


def test_row_without_closest_moment_is_not_checked():
    pos = {"AAAAAA": _pos(42.0, -89.0, 0.0005, 0.0, 3000), "BBBBBB": _pos(42.0, -89.01, 0.0005, 0.0, 3000)}
    when = T0 + pd.Timedelta(seconds=60)
    row = SimpleNamespace(hex1="AAAAAA", hex2="BBBBBB", t=str(when), t_min_range=float("nan"),
                          min_range_nm=float("nan"), dz_at_min_range_ft=float("nan"))
    o = opts()
    assert check_pair(measure(row, pos, {}, o), row, o) == "cannot check"


def test_measure_with_missing_aircraft_does_not_crash():
    pos = {"AAAAAA": _pos(42.0, -89.0, 0.0005, 0.0, 3000)}
    when = T0 + pd.Timedelta(seconds=60)
    row = SimpleNamespace(hex1="AAAAAA", hex2="CCCCCC", t=str(when), t_min_range=str(when),
                          min_range_nm=0.5, dz_at_min_range_ft=0.0)
    o = opts()
    m = measure(row, pos, {}, o)
    assert m["seconds_compared"] == 0
    assert label_pair(m, o) == "no data" and check_pair(m, row, o) == "cannot check"


if __name__ == "__main__":
    tests = [(k, v) for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for name, fn in tests:
        fn()
        print("ok  ", name)
    print(f"{len(tests)} passed")
