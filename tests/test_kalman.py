"""The Kalman filter on made-up flights where the right answer is known."""

import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "risk"))
import kalman  # noqa: E402

KT = 1 / 3600.0


def flight(seconds, speed=120.0, turn=0.0, climb=0.0, noise=0.0, seed=0):
    """Reports of an aircraft leaving 41 N 88 W northbound: times, (lat, lon, alt), (speed, track, climb)."""
    t = np.asarray(seconds, float)
    r = np.random.default_rng(seed)
    fine = np.arange(0, t[-1] + 0.02, 0.01)
    a = np.radians(turn * fine)
    n = np.interp(t, fine, np.cumsum(np.cos(a)) * speed * KT * 0.01) + r.normal(0, noise, len(t))
    e = np.interp(t, fine, np.cumsum(np.sin(a)) * speed * KT * 0.01) + r.normal(0, noise, len(t))
    lat = 41 + n / 60
    pos = np.c_[lat, -88 + e / 60 / np.cos(np.radians(lat)), 3000 + climb * t / 60]
    return t, pos, np.c_[np.full(len(t), speed), (turn * t) % 360, np.full(len(t), climb)]


def last(t, pos, vel, s=kalman.Settings()):
    _, st = kalman.run(t, pos, t, vel, s)
    return st[-1:], dict(zip(kalman.COLS, st[-1]))


def test_straight_climb_is_followed_and_predicted():
    st, c = last(*flight(np.arange(0, 60)))
    assert abs(c["vn"] - 120) < 0.5 and abs(c["ve"]) < 0.5 and abs(c["turn"]) < 0.01
    t, pos, vel = flight(np.arange(0, 60), climb=600)
    st, c = last(t, pos, vel)
    p = kalman.ahead(st, np.array([60.0]))
    assert abs(p["north"][0] - 2.0) < 0.02 and abs(p["alt_ft"][0] - (pos[-1, 2] + 600)) < 15


def test_noise_is_smoothed():
    t, pos, vel = flight(np.arange(0, 120), noise=0.05)
    _, st = kalman.run(t, pos, t, vel, kalman.Settings(pos_nm=0.05))
    true = flight(np.arange(0, 120))[1]
    raw, filtered = np.abs(pos[60:, 0] - true[60:, 0]).mean(), np.abs(st[1::2][60:, 0] - true[60:, 0]).mean()
    assert filtered < raw / 2


def test_turning_aircraft_is_predicted_to_keep_turning_for_a_while():
    st, c = last(*flight(np.arange(0, 40, 0.5), turn=3.0))
    assert 2.3 < c["turn"] < 3.3
    real = flight(np.arange(0, 60, 0.5), turn=3.0)[1]
    went = np.array([(real[99, 0] - real[79, 0]) * 60, (real[99, 1] - real[79, 1]) * 60 * np.cos(np.radians(41))])
    error = {}
    for turn_s in (0.0, 1000.0):
        p = kalman.ahead(st, np.array([10.0]), kalman.Settings(turn_s=turn_s))
        error[turn_s] = np.hypot(p["north"][0] - went[0], p["east"][0] - went[1])
    assert error[1000.0] < error[0.0] / 3


def test_less_certain_further_ahead_and_after_silence():
    st, _ = last(*flight(np.arange(0, 60)))
    v = kalman.ahead(np.repeat(st, 3, 0), np.array([0.0, 60.0, 300.0]))
    assert (np.diff(v["var_h"]) > 0).all() and (np.diff(v["var_v"]) > 0).all()


def test_manoeuvring_aircraft_is_less_certain_than_a_steady_one():
    s = kalman.Settings(grow_busy=2.0)
    steady, _ = last(*flight(np.arange(0, 60)))
    busy, _ = last(*flight(np.arange(0, 60), turn=3.0))
    assert kalman.ahead(busy, np.array([60.0]), s)["var_h"][0] > 2 * kalman.ahead(steady, np.array([60.0]), s)["var_h"][0]


def test_heading_across_north_is_not_a_turn():
    t = np.arange(0, 60.0)
    _, pos, vel = flight(t)
    vel[:, 1] = np.where(t % 2 == 0, 359.5, 0.5)
    _, c = last(t, pos, vel)
    assert abs(c["turn"]) < 0.5 and abs(c["vn"] - 120) < 1


def test_uses_only_past_reports():
    t, pos, vel = flight(np.arange(0, 60), turn=2.0, noise=0.02)
    _, full = kalman.run(t, pos, t, vel)
    _, part = kalman.run(t[:30], pos[:30], t[:30], vel[:30])
    assert np.allclose(full[:60], part, equal_nan=True)


def test_long_silence_starts_over():
    t = np.r_[np.arange(0, 30.0), np.arange(400, 402.0)]
    pos = np.c_[np.full(32, 41.0), np.full(32, -88.0), np.full(32, 3000.0)]
    pos[30:, 0] = 41.5
    _, st = kalman.run(t, pos, t, np.c_[np.full(32, 0.0), np.zeros(32), np.zeros(32)])
    assert abs(st[60, 0] - 41.5) < 1e-9
