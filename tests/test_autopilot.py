"""Predictions that follow the autopilot settings, on made-up flights."""

import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "risk"))
import autopilot as ap  # noqa: E402
import kalman  # noqa: E402

S = kalman.Settings()


def state(alt=5000.0, climb=0.0, vn=240.0, ve=0.0, turn=0.0):
    d = dict.fromkeys(kalman.COLS, 0.0) | dict(lat=41.0, lon=-88.0, vn=vn, ve=ve, alt=alt, climb=climb, turn=turn, zz=100.0)
    return np.array([[d[c] for c in kalman.COLS]])


def plan(st, alt=np.nan, head=np.nan, hpa=1013.25, nav=np.nan, before=None, changed_s=10, age_s=1):
    """Settings sent each second for 200 s up to `age_s` before now; `before`: (alt, head) until changed_s ago."""
    t = np.arange(0, 200) - 199 - age_s
    v = np.tile([alt, hpa, head, nav], (200, 1)).astype(float)
    if before:
        v[t < -changed_s, 0], v[t < -changed_s, 2] = before
    return ap.plan(t.astype(np.int64) * ap.NS, v, np.array([0], np.int64), st)


def after(st, p, t):
    return {k: v[0] for k, v in ap.ahead(st, p, np.array([float(t)]), S, 20.0).items()}


def test_climb_stops_at_the_selected_altitude():
    st = state(alt=5000, climb=2000)
    p = plan(st, alt=6000)
    assert p[0, 0] == ap.STOP_AT
    assert abs(after(st, p, 15)["alt_ft"] - 5500) < 1 and after(st, p, 120)["alt_ft"] == 6000
    assert after(st, p, 120)["var_v"] < kalman.ahead(st, np.array([120.0]), S)["var_v"][0]


def test_level_aircraft_starts_towards_a_new_setting_only():
    st = state()
    p = plan(st, alt=7000, before=(5000, np.nan))
    assert p[0, 0] == ap.GO_TO and 5500 < after(st, p, 60)["alt_ft"] < 7000 and after(st, p, 300)["alt_ft"] == 7000
    assert plan(st, alt=7000)[0, 0] == ap.NONE                                             # never seen to change
    assert plan(st, alt=7000, before=(5000, np.nan), changed_s=100)[0, 0] == ap.NONE      # long ago


def test_pressure_setting_is_applied():
    # 1 hPa below standard pressure: the same height reads 27.5 ft more on the standard scale
    assert abs(plan(state(alt=5000, climb=1000), alt=6000, hpa=1003.25)[0, 1] - 6275) < 1
    assert plan(state(alt=30000, climb=1000), alt=34000, hpa=1003.25)[0, 1] == 34000


def test_new_heading_is_turned_to_and_old_or_unconnected_ones_are_not():
    st = state()
    east = 90 - ap.TRACK_MINUS_HEADING
    p = plan(st, head=east, before=(np.nan, 0.0))
    assert abs(p[0, 2] - 90) < 1e-6
    one, two = after(st, p, 200), after(st, p, 260)
    assert abs(two["north"] - one["north"]) < 1e-6 and abs(two["east"] - one["east"] - 4.0) < 1e-6  # eastbound, 240 kt
    assert np.isnan(plan(st, head=east)[0, 2])
    assert np.isnan(plan(st, head=east, before=(np.nan, 0.0), nav=1)[0, 2])


def test_knob_passing_north_is_not_a_change():
    st = state()
    t = np.arange(-199, 1).astype(np.int64) * ap.NS
    v = np.tile([np.nan, 1013.25, 0.0, np.nan], (200, 1))
    v[::2, 2] = 359.5
    assert np.isnan(ap.plan(t, v, np.array([0], np.int64), state(vn=170.0, ve=170.0))[0, 2])


def test_stale_settings_and_no_settings_change_nothing():
    st = state(climb=1000)
    p = plan(st, alt=6000, age_s=30)
    assert p[0, 0] == ap.NONE
    assert ap.plan(np.zeros(0, np.int64), np.zeros((0, 4)), np.array([0], np.int64), st)[0, 0] == ap.NONE
    a, b = after(st, p, 100), kalman.ahead(st, np.array([100.0]), S)
    assert all(a[k] == b[k][0] for k in b)
