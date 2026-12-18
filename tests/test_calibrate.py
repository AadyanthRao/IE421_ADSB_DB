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
