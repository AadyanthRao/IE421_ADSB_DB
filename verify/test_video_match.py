#!/usr/bin/env python3
"""Tests for video_match.py on a made-up camera and made-up flights.  python3 verify/test_video_match.py"""

import os
import subprocess
import sys
import tempfile

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import video_match as vm  # noqa: E402

CAM = vm.Camera("t", 41.88, -87.64, 200.0, 270.0, 5.0, 0.0, 3840, 2160, 70.0)
T0 = pd.Timestamp("2026-12-15T01:22:00Z")


def flight(icao, lat, lon, trk, gs=100.0, alt=2000.0, seconds=60, every=3.0):
    """A straight flight; GNSS minus baro is 0, so altitude is height above WGS-84."""
    s = np.arange(0, seconds + 0.1, every)
    d = gs * vm.KT * s / vm.M_PER_DEG
    la = lat + d * np.cos(np.radians(trk))
    return pd.DataFrame({"utc": [(T0 + pd.Timedelta(seconds=x)).isoformat() for x in s], "icao": icao, "callsign": icao,
                         "lat": la, "lon": lon + d * np.sin(np.radians(trk)) / np.cos(np.radians(la)),
                         "altitude_ft": alt, "gnss_minus_baro_ft": 0.0, "ground_speed_kt": gs, "track_deg": trk,
                         "vertical_rate_fpm": 0.0})


def film(pos, track="T", late_s=0.0, step=0.5):
    """What the camera would record of a flight."""
    a = vm.aircraft_paths(pos, 0.0)[pos.icao.iloc[0]]
    t = np.arange(a["t"][0], a["t"][-1], step)
    p = vm.at_times(a, t, 20)
    q = CAM.project(p[:, 0], p[:, 1], p[:, 2])
    when = pd.to_datetime(((t + late_s) * 1e9).astype("int64"), utc=True)
    d = pd.DataFrame({"utc_time": [x.isoformat() for x in when], "u": q["u"], "v": q["v"], "track_id": track})
    assert q["in_frame"].all()
    return d


def run(pos, det, *options):
    with tempfile.TemporaryDirectory() as d:
        CAM.save(f"{d}/cam.json")
        pos.to_csv(f"{d}/p.csv", index=False)
        det.to_csv(f"{d}/d.csv", index=False)
        subprocess.run([sys.executable, vm.__file__, f"{d}/cam.json", f"{d}/p.csv", f"{d}/d.csv", "-o", f"{d}/o", *options],
                       check=True, capture_output=True)
        return pd.read_csv(f"{d}/o/matches.csv").iloc[0]


A = flight("AAAAAA", 41.87, -87.70, 0)
B = flight("BBBBBB", 41.89, -87.72, 180)


def test_right_aircraft_is_matched():
    m = run(pd.concat([A, B]), film(A))
    assert m.verdict == "MATCHED" and m.icao == "AAAAAA" and m.error_deg < 0.05 and abs(m.best_shift_s) <= 0.5


def test_light_with_no_aircraft_is_not_matched():
    assert run(B, film(A)).verdict == "not matched"


def test_same_place_but_wrong_motion_is_not_matched():
    """An aircraft hovering in the middle of the light's path."""
    still = flight("CCCCCC", A.lat.mean(), A.lon.iloc[0], 0, gs=0.0)
    assert run(still, film(A), "--max-error-deg", "30").verdict == "not matched"


def test_two_aircraft_together_are_ambiguous():
    twin = A.assign(icao="DDDDDD", lat=A.lat + 0.0003)
    assert run(pd.concat([A, twin]), film(A.assign(lat=A.lat + 0.00012))).verdict == "not matched"


def test_time_error_is_found():
    assert abs(run(A, film(A, late_s=6.0), "--max-error-deg", "10").best_shift_s - 6.0) <= 0.5


def test_gap_is_not_bridged():
    a = vm.aircraft_paths(A[(A.index < 5) | (A.index > 15)], 0.0)["AAAAAA"]
    p = vm.at_times(a, a["t"][0] + np.array([6.0, 30.0]), 20)
    assert np.isfinite(p[0]).all() and np.isnan(p[1]).all()


def test_path_between_reports_follows_a_turn():
    """Reports 10 s apart on a circle: the curve stays within 15 m, a straight line would be 85 m off."""
    w, r = np.radians(6), 750.0
    s = np.arange(0, 41, 10.0)
    lat = 41.88 + r * np.sin(w * s) / vm.M_PER_DEG
    lon = -87.7 + r * (1 - np.cos(w * s)) / vm.M_PER_DEG / np.cos(np.radians(41.88))
    a = {"t": s, "lat": lat, "lon": lon, "h": s * 0, "gs": s * 0 + w * r / vm.KT, "trk": np.degrees(w * s)}
    q = vm.at_times(a, np.array([15.0]), 20)[0]
    north = (q[0] - 41.88) * vm.M_PER_DEG - r * np.sin(w * 15)
    east = (q[1] + 87.7) * vm.M_PER_DEG * np.cos(np.radians(41.88)) - r * (1 - np.cos(w * 15))
    assert np.hypot(north, east) < 15


if __name__ == "__main__":
    tests = [f for n, f in list(globals().items()) if n.startswith("test_")]
    for f in tests:
        f()
    print(f"{len(tests)} passed")
