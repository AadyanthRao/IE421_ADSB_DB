"""tools/beam_direction.py on made-up aircraft: the geometry that made the phases is found again."""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import beam_direction as bd  # noqa: E402


def sky(k=30.0, toward=0.6981317, offset=1.0, noise=10.0, seed=0):  # baseline along 40 degrees
    rng = np.random.default_rng(seed)
    rows = []
    for icao in range(40):
        az0, el = rng.uniform(0, 360), rng.uniform(0.5, 20)
        for cell in range(12):
            az = (az0 + 0.3 * cell) % 360
            phase = (bd.predicted(az, el, k, toward, offset) + rng.normal(0, noise)) % 360
            rows.append((icao, cell, az, el, 5, phase))
    return pd.DataFrame(rows, columns=["icao", "cell", "az", "el", "n", "phase"])


def test_direction_of_a_point_due_north_and_above():
    az, el, dist = bd.direction(np.array([41.0]), np.array([-88.0]), np.array([10000.0]), (40.0, -88.0, 200.0))
    assert abs(az[0]) < 0.01 or abs(az[0] - 360) < 0.01
    assert 4.0 < el[0] < 5.5 and 110e3 < dist[0] < 112e3


def test_beams_wrap_around():
    assert list(bd.beam([0, 44, 46, 337, 359])) == [0, 1, 1, 7, 0]
    assert list(bd.beam_gap([0, 0, 0], [45, 315, 180])) == [1, 1, 4]


def test_fit_finds_the_geometry_and_predicts_other_aircraft():
    s = bd.score(sky())
    assert abs(s["k_rad"] - 30.0) < 0.3
    assert abs(s["baseline_deg"] - 40.0) < 1.0
    assert s["test_median_error_deg"] < 15 and s["test_within_one_beam_pct"] > 95
    assert s["fit_r"] > 0.9 and s["fit_r_shuffled"] < 0.3


def test_no_geometry_in_random_phases():
    c = sky()
    c["phase"] = np.random.default_rng(1).uniform(0, 360, len(c))
    s = bd.score(c)
    assert s["fit_r"] < 0.3 and 70 < s["test_median_error_deg"] < 110


def test_cells_need_messages_that_agree():
    steady = pd.DataFrame({"icao": 1, "s": np.linspace(0, 3, 6), "az": 10.0, "el": 2.0, "phase": [100, 102, 98, 101, 99, 100]})
    noisy = steady.assign(icao=2, phase=[0, 60, 120, 180, 240, 300])
    c = bd.cells(pd.concat([steady, noisy]))
    assert list(c.icao) == [1] and abs(c.phase.iloc[0] - 100) < 1


def test_labels_never_show_a_registration():
    names = {1: ("UAL123", "airplane"), 2: ("N145MC", "rotorcraft"), 3: ("N4174L", "airplane")}
    assert [bd.label_of(names, i) for i in (1, 2, 3, 4)] == ["UAL123", "helicopter", "aircraft", "aircraft"]
