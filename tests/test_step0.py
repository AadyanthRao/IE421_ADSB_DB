"""tools/step0_breakdown.py clustering and tools/pair_classes.py ordering."""

import os
import sys

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import pair_classes as pcl  # noqa: E402
import step0_breakdown as s0  # noqa: E402


def test_clusters_join_episodes_that_share_an_aircraft():
    fa = pd.DataFrame({"icao1": ["A", "A", "A", "A", "C", "E"], "icao2": ["B", "B", "B", "C", "D", "F"],
                       "t_s": [0, 100, 1000, 120, 130, 140]})
    c = s0.clusters(fa)
    assert c[0] == c[1] != c[2]                       # 900 s later: a new episode of A-B
    assert c[3] == c[0] and c[4] == c[0]              # A-C overlaps A-B in time, C-D overlaps A-C
    assert c[5] not in (c[0], c[2])                   # E-F shares no aircraft


def test_first_class_follows_the_order():
    lab = pd.DataFrame({c: [False] * 3 for c in pcl.PRIORITY})
    lab.loc[0, ["ga", "near_boundary"]] = True
    lab.loc[1, "final"] = True
    assert list(pcl.first_class(lab, pcl.PRIORITY)) == ["near_boundary", "final", "other"]
    assert list(pcl.first_class(lab, ["ga", *[c for c in pcl.PRIORITY if c != "ga"]])) == ["ga", "final", "other"]


def test_on_final_needs_the_line_and_the_airport():
    seg = np.array([[41.0, -88.0, 41.0, -87.9, 41.0, -87.9]])   # 4.5 NM east-west final, airport at its end
    lat = np.array([41.0, 41.01, 41.0])
    lon = np.array([-87.95, -87.95, -88.3])
    assert list(pcl.on_final(lat, lon, seg)) == [True, False, False]   # on it; 0.6 NM off; beyond the end
