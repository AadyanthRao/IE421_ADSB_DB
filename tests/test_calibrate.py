"""tools/calibrate.py: the isotonic fit."""

import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import calibrate  # noqa: E402


def test_pav_pools_violations_and_goes_up():
    x = np.array([0.1, 0.2, 0.3, 0.4])
    y = np.array([0.0, 1.0, 0.0, 1.0])
    m = calibrate.pav(x, y)
    assert list(calibrate.apply(m, x)) == [0.0, 0.5, 0.5, 1.0]


def test_pav_matches_rates_of_equal_risks():
    rng = np.random.default_rng(1)
    x = rng.choice([0.01, 0.1, 0.3], 30_000)
    y = (rng.random(30_000) < 2 * x).astype(float)
    got = calibrate.apply(calibrate.pav(x, y), np.array([0.01, 0.1, 0.3]))
    assert np.allclose(got, [0.02, 0.2, 0.6], atol=0.02)
    assert np.all(np.diff(got) >= 0)


def test_top_pooled_to_enough_pairs():
    r = np.r_[np.linspace(0, 0.4, 1000), [0.45, 0.46, 0.47]]
    y = np.r_[(np.linspace(0, 0.4, 1000) > 0.3).astype(float) * 0.5, [1, 1, 1]]
    y[:1000] = (np.random.default_rng(0).random(1000) < r[:1000]).astype(float)
    pair = np.arange(len(r)) // 5                     # 5 rows per pair; the top 3 rows are one pair
    m = calibrate.pool_top(calibrate.pav(r, y), r, y, pair, min_pairs=20)
    top = r >= m[0][-2]
    assert len(np.unique(pair[top])) >= 20 and np.isclose(m[1][-1], y[top].mean())
    assert np.all(np.diff(calibrate.apply(m, np.sort(r))) >= -1e-12)


def test_refuses_days_outside_nov19_20(tmp_path):
    import pandas as pd
    import pytest
    (tmp_path / "parts").mkdir()
    pd.DataFrame({"day": ["nov22"], "icao1": ["A"], "icao2": ["B"], "t_s": [1795400000], "t_enter_s": [np.nan],
                  "entered": [False], "autopilot": [0.1]}).to_pickle(tmp_path / "parts" / "0000.pkl")
    with pytest.raises(SystemExit, match="Nov 19-20"):
        calibrate.load([str(tmp_path)], "autopilot")
