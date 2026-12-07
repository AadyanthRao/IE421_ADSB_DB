"""Tests for verify/pair_cpa.py (needs numpy and pandas).

    python3 -m pytest verify/test_pair_cpa.py     or     python3 verify/test_pair_cpa.py
"""

from __future__ import annotations

import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pair_cpa import on_grid  # noqa: E402

T0 = pd.Timestamp("2026-11-20T16:00:00Z")


def track(seconds, lats, unit="us"):
    t = pd.DatetimeIndex([T0 + pd.Timedelta(seconds=s) for s in seconds]).as_unit(unit)
    return pd.DataFrame({"t": t, "lat": lats, "lon": [-88.0] * len(lats), "alt": [2000.0] * len(lats)})


def grid(n, unit="us"):
    return pd.date_range(T0, periods=n, freq="1s").as_unit(unit)


def test_interpolates_linearly_between_reports():
    out = on_grid(track([0, 4], [41.0, 41.4]), grid(5), max_gap_s=10)
    assert np.allclose(out.lat, [41.0, 41.1, 41.2, 41.3, 41.4])


def test_no_values_invented_across_a_long_gap_in_any_time_unit():
    # reports at 0, 2, then nothing until 30, 32: seconds 3..29 must be empty
    for unit in ("s", "ms", "us", "ns"):
        out = on_grid(track([0, 2, 30, 32], [41.0, 41.02, 41.3, 41.32], unit), grid(33, unit), max_gap_s=10)
        have = out.lat.notna().to_numpy()
        want = np.array([s <= 2 or s >= 30 for s in range(33)])
        assert (have == want).all(), unit


def test_nothing_before_first_or_after_last_report():
    out = on_grid(track([5, 6], [41.0, 41.1]), grid(10), max_gap_s=10)
    assert out.lat.notna().to_numpy().tolist() == [False] * 5 + [True, True] + [False] * 3


def test_single_report_gives_nothing():
    assert on_grid(track([3], [41.0]), grid(6), max_gap_s=10).lat.notna().sum() == 0


if __name__ == "__main__":
    tests = [(k, v) for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for name, fn in tests:
        fn()
        print("ok  ", name)
    print(f"{len(tests)} passed")
