"""Learning where aircraft go from those that flew there before, on made-up flights."""

import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "risk"))
import roads  # noqa: E402

T0 = 1_800_000_000


def flight(start, turn_after=200, seconds=800, kt=240.0, side_nm=0.0, gap=None, alt=5000.0):
    """Flies east, then north after `turn_after` s."""
    s = np.arange(0, seconds, 5)
    east, north = np.minimum(s, turn_after) * kt / 3600, np.maximum(s - turn_after, 0) * kt / 3600 + side_nm
    t = (start + s).astype(np.int64) * roads.NS
    p = np.column_stack([roads.LAT0 + north / 60, roads.LON0 + east / roads.NM_LON, np.full(len(s), alt)])
    keep = np.ones(len(s), bool) if gap is None else (s < gap[0]) | (s > gap[1])
    return t[keep], p[keep]


def ask(lib, when, at_s=100, kt=240.0, alt=5000.0, vn=0.0, ve=None):
    """Someone flying east on the same road, `at_s` along it."""
    ve = kt if ve is None else ve
    q = [np.array([v], float) for v in (when, roads.LAT0, roads.LON0 + at_s * 240 / 3600 / roads.NM_LON, alt, vn, ve)]
    rows = roads.find(lib, *q)
    return rows[0], roads.paths(lib, rows, np.hypot(q[4], q[5]), np.array([[60.0, 300.0]]))


def test_the_turn_of_earlier_aircraft_is_predicted():
    lib = roads.library({"A": flight(T0), "B": flight(T0 + 60)})
    rows, p = ask(lib, T0 + 3600)
    assert p["n"][0] == 2
    assert abs(p["east"][0, 0] - 4.0) < 0.05 and abs(p["north"][0, 0]) < 0.05
    assert abs(p["east"][0, 1] - 100 * 240 / 3600) < 0.1 and abs(p["north"][0, 1] - 200 * 240 / 3600) < 0.1


def test_nothing_is_used_before_it_has_been_seen():
    lib = roads.library({"A": flight(T0)})
    start = (T0 // roads.BLOCK_S + 1) * roads.BLOCK_S
    for when in range(T0, start + 1200, 30):
        rows, _ = ask(lib, when)
        for r in rows[rows >= 0]:
            assert lib["t"][r] + roads.STEPS * roads.STEP_S <= when
    assert (rows >= 0).any()


def test_deleting_the_future_changes_nothing():
    fl = {str(k): flight(T0 + 200 * k, turn_after=150 + 20 * k) for k in range(12)}
    when = (T0 // roads.BLOCK_S + 3) * roads.BLOCK_S + 50
    cut = {k: (t[t <= when * roads.NS], p[t <= when * roads.NS]) for k, (t, p) in fl.items()}
    a, b = ask(roads.library(fl), when)[1], ask(roads.library(cut), when)[1]
    assert a["n"][0] > 0 and all(np.allclose(a[k], b[k]) for k in a)


def test_other_direction_height_or_speed_is_another_road():
    lib = roads.library({"A": flight(T0)})
    assert ask(lib, T0 + 3600)[1]["n"][0] == 1
    assert ask(lib, T0 + 3600, ve=-240.0)[1]["n"][0] == 0
    assert ask(lib, T0 + 3600, alt=6500.0)[1]["n"][0] == 0
    assert ask(lib, T0 + 3600, kt=110.0)[1]["n"][0] == 0


def test_paths_across_a_long_silence_are_not_used():
    lib = roads.library({"A": flight(T0, gap=(200, 260))})
    assert ask(lib, T0 + 3600)[1]["n"][0] == 0


def test_joined_recordings_keep_aircraft_apart():
    a, b = roads.library({"A": flight(T0)}), roads.library({"A": flight(T0 + 60)})
    assert ask(roads.join([a, b]), T0 + 3600)[1]["n"][0] == 2


def test_fuse_leans_on_the_more_certain_and_leaves_unknown_roads_alone():
    t = np.array([[60.0, 300.0]] * 2)
    base = dict(north=np.zeros((2, 2)), east=np.zeros((2, 2)), alt_ft=np.full((2, 2), 5000.0),
                var_h=np.array([[0.01, 4.0]] * 2), var_v=np.full((2, 2), 1e4))
    road = dict(n=np.array([5, 0]), north=np.full((2, 2), 1.0), east=np.zeros((2, 2)), climb=np.zeros((2, 2)),
                var_h=np.full((2, 2), 0.01), var_v=np.full((2, 2), 100.0))
    r = roads.fuse(base, road, np.full(2, 5000.0), t, 0.2, 0.1, 100.0, 100.0, 0.0, 0.0)
    assert r["north"][0, 0] < 0.3 and r["north"][0, 1] > 0.9 and r["var_h"][0, 1] < 4.0
    assert all(np.array_equal(r[k][1], base[k][1]) for k in base)
