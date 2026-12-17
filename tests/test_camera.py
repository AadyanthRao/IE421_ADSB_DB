"""Camera cross-check tests: geometry, calibration, verification, triangulation.

The scripted capture (conftest.encounter) has AAA001 and AAA002 crossing over
Willard Airport (CMI) at about 11,000 ft. A camera 5 NM south of the field,
looking north and up, has both in view around t = 240 s.
"""

import json
import os
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "camera"))
from camera_model import Camera, ecef_to_geodetic, geodetic_to_ecef, triangulate  # noqa: E402
import camera_check  # noqa: E402

CLI = [sys.executable, os.path.join(ROOT, "camera", "camera_check.py")]
T0 = pd.Timestamp("2026-11-19T15:36:00Z")

CAM = Camera(name="test", lat=40.0392 - 5 / 60, lon=-88.2781, height_m=200.0, yaw_deg=0.0, pitch_deg=18.0,
             roll_deg=0.0, width_px=1920, height_px=1080, hfov_deg=40.0, k1=-0.05, k2=0.0)


def test_ecef_round_trip():
    lat, lon, h = 41.55, -88.06, 3500.0
    la, lo, hh = ecef_to_geodetic(geodetic_to_ecef(lat, lon, h))
    assert la == pytest.approx(lat, abs=1e-9) and lo == pytest.approx(lon, abs=1e-9) and hh == pytest.approx(h, abs=1e-3)


def test_point_on_axis_is_image_centre():
    cam = CAM.with_pose(37.0, 12.0, 5.0)
    # a point 10 km along the optical axis
    d = cam.pixel_ray(cam.width_px / 2, cam.height_px / 2)
    lat, lon, h = ecef_to_geodetic(cam.ecef + 10_000 * d)
    p = cam.project(lat, lon, h)
    assert p["u"] == pytest.approx(960, abs=1e-6) and p["v"] == pytest.approx(540, abs=1e-6)
    assert p["az_deg"] == pytest.approx(37.0, abs=0.01) and p["el_deg"] == pytest.approx(12.0, abs=0.05)


def test_pixel_ray_inverts_projection_with_distortion():
    for u, v in [(100, 100), (1800, 900), (960, 200)]:
        d = CAM.pixel_ray(u, v)
        lat, lon, h = ecef_to_geodetic(CAM.ecef + 8_000 * d)
        p = CAM.project(lat, lon, h)
        assert p["u"] == pytest.approx(u, abs=0.01) and p["v"] == pytest.approx(v, abs=0.01)


def test_up_is_up_and_right_is_right():
    cam = CAM.with_pose(0, 0, 0)  # looking north at the horizon
    east = cam.project(cam.lat + 0.1, cam.lon + 0.01, cam.height_m + 100)
    assert east["u"] > 960 and east["v"] < 540  # to the right and above the centre


def _truth_detections(pq, cam, times):
    st = camera_check.aircraft_states(str(pq), times, 1013.25)
    p = camera_check.project_states(cam, st)
    return p[p.in_frame]


def test_calibration_recovers_pose(encounter, tmp_path):
    d, _ = encounter
    times = T0 + pd.to_timedelta(np.arange(200, 280, 8), unit="s")
    truth = _truth_detections(d / "pq", CAM, times)
    assert truth.icao_hex.nunique() >= 2 and len(truth) >= 10
    rng = np.random.default_rng(1)
    m = pd.DataFrame({"t": truth.tg.dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ"), "icao_hex": truth.icao_hex,
                      "u": truth.u + rng.normal(0, 1, len(truth)), "v": truth.v + rng.normal(0, 1, len(truth))})
    m.to_csv(tmp_path / "matches.csv", index=False)
    wrong = CAM.with_pose(CAM.yaw_deg + 3, CAM.pitch_deg - 2, CAM.roll_deg + 1.5)
    wrong.save(tmp_path / "wrong.json")
    subprocess.run(CLI + ["calibrate", str(d / "pq"), "--camera", str(tmp_path / "wrong.json"),
                          "--matches", str(tmp_path / "matches.csv"), "-o", str(tmp_path / "cal.json")],
                   check=True, capture_output=True)
    cal = Camera.load(tmp_path / "cal.json")
    assert cal.yaw_deg == pytest.approx(CAM.yaw_deg, abs=0.05)
    assert cal.pitch_deg == pytest.approx(CAM.pitch_deg, abs=0.05)
    assert cal.roll_deg == pytest.approx(CAM.roll_deg, abs=0.1)


def test_verify_flags_unidentified_and_missing(encounter, tmp_path):
    d, _ = encounter
    times = T0 + pd.to_timedelta(np.arange(220, 260, 5), unit="s")
    truth = _truth_detections(d / "pq", CAM, times)
    det = truth[["tg", "u", "v", "icao_hex"]].rename(columns={"tg": "t"}).copy()
    # AAA002 is never detected (as if its ADS-B position were false) ...
    det = det[det.icao_hex != "AAA002"]
    # ... and something without ADS-B is seen in every frame.
    extra = pd.DataFrame({"t": times, "u": 300.0, "v": 200.0, "icao_hex": None})
    det = pd.concat([det, extra])
    det["t"] = pd.to_datetime(det.t, utc=True).dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    det[["t", "u", "v"]].to_csv(tmp_path / "det.csv", index=False)
    CAM.save(tmp_path / "cam.json")
    subprocess.run(CLI + ["verify", str(d / "pq"), "--camera", str(tmp_path / "cam.json"),
                          "--detections", str(tmp_path / "det.csv"), "--min-px", "1",
                          "-o", str(tmp_path / "rep.csv")], check=True, capture_output=True)
    rep = pd.read_csv(tmp_path / "rep.csv")
    matched = rep[rep.status == "matched"]
    assert set(matched.icao_hex) == set(truth.icao_hex) - {"AAA002"}
    assert matched.err_px.max() < 0.5  # same states, same camera: exact
    assert (rep.status == "unidentified").sum() == len(times)
    missing = rep[rep.status == "missing"]
    assert set(missing.icao_hex) == {"AAA002"}
    assert len(missing) == (truth.icao_hex == "AAA002").sum()


def test_verify_checks_frame_with_no_detections(encounter, tmp_path):
    d, _ = encounter
    time = T0 + pd.Timedelta(seconds=240)
    expected = _truth_detections(d / "pq", CAM, [time])
    expected = expected[expected.size_px >= 1]
    assert not expected.empty

    CAM.save(tmp_path / "cam.json")
    (tmp_path / "det.csv").write_text("t,u,v\n")
    (tmp_path / "frames.csv").write_text(f"t\n{time.isoformat()}\n")
    report = tmp_path / "rep.csv"
    cmd = CLI + ["verify", str(d / "pq"), "--camera", str(tmp_path / "cam.json"),
                 "--detections", str(tmp_path / "det.csv"), "--min-px", "1", "-o", str(report)]
    subprocess.run(cmd + ["--frames", str(tmp_path / "frames.csv")], check=True, capture_output=True)
    rep = pd.read_csv(report)
    assert rep.status.tolist() == ["missing"] * len(expected)
    assert set(rep.icao_hex) == set(expected.icao_hex)

    subprocess.run(cmd, check=True, capture_output=True)
    empty = pd.read_csv(report)
    assert empty.empty
    assert empty.columns.tolist() == rep.columns.tolist()
    assert {"t", "status", "u_det", "err_px"}.issubset(empty.columns)


@pytest.mark.parametrize(("option", "contents", "message"), [
    ("--detections", "t,u\n", "missing required column(s): v"),
    ("--detections", "t,u,v\ninvalid,1,2\n", "data row 1: 't' must be a valid timestamp"),
    ("--detections", "t,u,v\n2026-11-19T15:36:00Z,abc,2\n", "data row 1: 'u' must be a finite number"),
    ("--detections", "t,u,v\n2026-11-19T15:36:00Z,1,inf\n", "data row 1: 'v' must be a finite number"),
    ("--frames", "time\n", "missing required column(s): t"),
    ("--frames", "t\ninvalid\n", "data row 1: 't' must be a valid timestamp"),
])
def test_verify_rejects_invalid_csv(tmp_path, option, contents, message):
    detections = tmp_path / "det.csv"
    detections.write_text("t,u,v\n")
    bad_csv = detections if option == "--detections" else tmp_path / "frames.csv"
    bad_csv.write_text(contents)
    args = ["--frames", str(bad_csv)] if option == "--frames" else []
    result = subprocess.run(
        CLI + ["verify", str(tmp_path / "pq"), "--camera", str(tmp_path / "cam.json"),
               "--detections", str(detections), *args],
        capture_output=True, text=True,
    )
    assert result.returncode == 2
    assert str(bad_csv) in result.stderr
    assert message in result.stderr


def test_two_camera_triangulation():
    cam2 = Camera(name="b", lat=40.0392, lon=-88.2781 + 6 / 60 / np.cos(np.radians(40)), height_m=220.0,
                  yaw_deg=270.0, pitch_deg=20.0, roll_deg=0.0, width_px=1920, height_px=1080, hfov_deg=40.0)
    lat, lon, h = 40.02, -88.25, 3350.0
    pix = []
    for c in (CAM, cam2):
        p = c.project(lat, lon, h)
        assert p["in_frame"]
        pix.append((float(p["u"]), float(p["v"])))
    la, lo, hh, miss = triangulate([CAM, cam2], pix)
    assert miss < 0.01
    err = np.linalg.norm(geodetic_to_ecef(la, lo, hh) - geodetic_to_ecef(lat, lon, h))
    assert err < 0.05
    # a 2-pixel error in one camera moves the fix by metres, and shows up as ray miss distance
    la, lo, hh, miss = triangulate([CAM, cam2], [pix[0], (pix[1][0] + 2, pix[1][1])])
    err = np.linalg.norm(geodetic_to_ecef(la, lo, hh) - geodetic_to_ecef(lat, lon, h))
    assert 1 < err < 60 and miss > 0.5
