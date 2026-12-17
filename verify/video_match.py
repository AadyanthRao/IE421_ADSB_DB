#!/usr/bin/env python3
"""Match lights tracked in a video to aircraft heard by radio.

    python3 verify/video_match.py camera.json positions.csv detections.csv -o OUT

camera.json     camera position and pointing (camera/camera_model.py format).
                It must come from landmarks, not from aircraft, or the test is circular.
positions.csv   utc, icao, callsign, lat, lon, altitude_ft, gnss_minus_baro_ft,
                ground_speed_kt, track_deg, vertical_rate_fpm
detections.csv  utc_time, u, v, track_id  (pixels, origin top-left)

For every video track and every aircraft, the aircraft's position is worked out
once a second, turned into a direction from the camera, and compared with the
direction of the light. Nothing is fitted.

Rules, fixed before the first run on real data. A track is MATCHED when
  1. the aircraft has a usable position for at least half of the track,
  2. the median angle between the two is at most --max-error-deg (1.5),
  3. the next best aircraft is at least --margin (3) times worse,
  4. it also moves the same way: after removing the mean offset, the median
     angle left is at most a quarter of how far the light moves.
Otherwise the best aircraft is listed as "not matched".

Control: the whole comparison is repeated with the radio shifted in time by
-90 to +90 s. A true match gets worse quickly on both sides of zero.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "camera"))
from camera_model import FT, Camera, enu_basis, geodetic_to_ecef  # noqa: E402

M_PER_DEG = 111_320.0
KT = 0.514444


def seconds(column) -> np.ndarray:
    t = pd.to_datetime(column, utc=True, format="ISO8601")
    return t.dt.as_unit("ns").astype("int64").to_numpy() / 1e9


def aircraft_paths(pos: pd.DataFrame, baro_to_wgs84_ft: float):
    """{icao: dict of time-sorted arrays}. Height is above the WGS-84 ellipsoid: the aircraft's own
    GNSS-minus-barometric difference where it sends one, otherwise a fixed correction."""
    out = {}
    pos = pos.assign(ts=seconds(pos.utc), alt=pd.to_numeric(pos.altitude_ft, errors="coerce"))
    for ic, g in pos.dropna(subset=["lat", "lon", "alt"]).groupby("icao"):
        g = g.drop_duplicates("ts").sort_values("ts")
        diff = g.gnss_minus_baro_ft.median()
        own = bool(np.isfinite(diff))
        out[ic] = {"t": g.ts.to_numpy(), "lat": g.lat.to_numpy(), "lon": g.lon.to_numpy(),
                   "h": (g.alt.to_numpy() + (diff if own else baro_to_wgs84_ft)) * FT, "own_height": own,
                   "gs": g.ground_speed_kt.to_numpy(float), "trk": g.track_deg.to_numpy(float),
                   "name": next((c for c in g.callsign if isinstance(c, str)), "")}
    return out


def at_times(a, t, max_gap_s: float):
    """lat, lon, height at times t. Between two reports the path is a curve that also matches the
    reported speeds and directions (cubic Hermite); NaN where the reports are over max_gap_s apart."""
    n = len(a["t"])
    out = np.full((len(t), 3), np.nan)
    if n < 2:
        return out
    i = np.clip(np.searchsorted(a["t"], t, side="right") - 1, 0, n - 2)
    t0, t1 = a["t"][i], a["t"][i + 1]
    ok = (t >= a["t"][0]) & (t <= a["t"][-1]) & (t1 - t0 <= max_gap_s)
    h = t1 - t0
    s = np.where(ok, (t - t0) / h, 0.0)
    for k, key in enumerate(("lat", "lon")):
        p = a[key]
        part = np.cos(np.radians(a["trk"])) if key == "lat" else \
            np.sin(np.radians(a["trk"])) / np.cos(np.radians(a["lat"]))
        rate = a["gs"] * KT * part / M_PER_DEG
        chord = (p[i + 1] - p[i]) / h
        m0 = np.where(np.isfinite(rate[i]), rate[i], chord)
        m1 = np.where(np.isfinite(rate[i + 1]), rate[i + 1], chord)
        out[:, k] = ((2 * s**3 - 3 * s**2 + 1) * p[i] + (s**3 - 2 * s**2 + s) * h * m0
                     + (-2 * s**3 + 3 * s**2) * p[i + 1] + (s**3 - s**2) * h * m1)
    out[:, 2] = a["h"][i] + s * (a["h"][i + 1] - a["h"][i])
    out[~ok] = np.nan
    return out


def light_directions(cam: Camera, det: pd.DataFrame):
    """One direction (unit ENU vector) per second of a track: the detection nearest each whole second."""
    t = seconds(det.utc_time)
    o = np.argsort(t)
    t, uv = t[o], det[["u", "v"]].to_numpy(float)[o]
    want = np.arange(np.ceil(t[0]), np.floor(t[-1]) + 1)
    j = np.array([np.abs(t - w).argmin() for w in want], dtype=int)
    j = np.unique(j[np.abs(t[j] - want) <= 0.5]) if len(want) else j
    d = cam.pixel_ray(uv[j, 0], uv[j, 1]) @ enu_basis(cam.lat, cam.lon).T
    return t[j], d


def aircraft_directions(cam: Camera, lat, lon, h):
    d = (geodetic_to_ecef(lat, lon, h) - geodetic_to_ecef(cam.lat, cam.lon, cam.height_m)) \
        @ enu_basis(cam.lat, cam.lon).T
    r = np.linalg.norm(d, axis=-1)
    return d / r[:, None], r


def angle_deg(a, b):
    return np.degrees(2 * np.arcsin(np.clip(np.linalg.norm(a - b, axis=-1) / 2, 0, 1)))


def compare(light, plane):
    """(usable share, median angle, median angle after removing the mean offset, light's spread)"""
    ok = np.isfinite(plane).all(axis=1)
    if ok.sum() < 3:
        return ok.mean(), np.nan, np.nan, np.nan
    a, b = light[ok], plane[ok]
    left = np.degrees(np.linalg.norm((a - a.mean(0)) - (b - b.mean(0)), axis=1))
    spread = np.degrees(np.linalg.norm(a - a.mean(0), axis=1))
    return ok.mean(), float(np.median(angle_deg(a, b))), float(np.median(left)), float(np.median(spread))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("camera")
    ap.add_argument("positions")
    ap.add_argument("detections")
    ap.add_argument("-o", "--out", required=True, help="output folder")
    ap.add_argument("--time-offset-s", type=float, default=0.0, help="added to the radio times")
    ap.add_argument("--max-gap-s", type=float, default=20.0)
    ap.add_argument("--max-error-deg", type=float, default=1.5)
    ap.add_argument("--margin", type=float, default=3.0)
    ap.add_argument("--baro-to-wgs84-ft", type=float, default=-238.0,
                    help="used only for aircraft that send no GNSS-minus-barometric difference; default: "
                         "-130 ft to sea level (measured on parked aircraft that evening), -108 ft to WGS-84")
    o = ap.parse_args()
    os.makedirs(o.out, exist_ok=True)

    cam = Camera.load(o.camera)
    paths = aircraft_paths(pd.read_csv(o.positions, low_memory=False), o.baro_to_wgs84_ft)
    det = pd.read_csv(o.detections)
    rows, shifts = [], []
    for tid, d in det.groupby("track_id"):
        t, light = light_directions(cam, d)
        if len(t) < 3:
            continue
        for ic, a in paths.items():
            def score(shift, a=a, t=t, light=light):
                p = at_times(a, t - o.time_offset_s - shift, o.max_gap_s)
                plane, r = aircraft_directions(cam, p[:, 0], p[:, 1], p[:, 2])
                return compare(light, plane), r
            (share, err, left, spread), r = score(0.0)
            rows.append({"track": tid, "icao": ic, "callsign": a["name"], "seconds": len(t), "share": share,
                         "error_deg": err, "shape_error_deg": left, "light_spread_deg": spread,
                         "range_nm": np.nanmedian(r) / 1852 if np.isfinite(r).any() else np.nan,
                         "own_height": a["own_height"]})
            if share >= 0.5 and err < 15:
                for s in np.arange(-90, 90.5, 0.5):
                    (sh, e, sl, _), _ = score(s)
                    shifts.append({"track": tid, "icao": ic, "shift_s": s, "share": sh, "error_deg": e,
                                   "shape_error_deg": sl})
    every = pd.DataFrame(rows).sort_values(["track", "error_deg"])
    every.to_csv(os.path.join(o.out, "all_pairs.csv"), index=False)
    shifts = pd.DataFrame(shifts, columns=["track", "icao", "shift_s", "share", "error_deg", "shape_error_deg"])
    shifts.to_csv(os.path.join(o.out, "time_shifts.csv"), index=False)

    result = []
    for tid, g in every[every.share >= 0.5].groupby("track"):
        b = g.iloc[0]
        second = float(g.error_deg.iloc[1]) if len(g) > 1 else float("inf")
        ok = (b.error_deg <= o.max_error_deg and second >= o.margin * b.error_deg
              and b.shape_error_deg <= b.light_spread_deg / 4)
        s = shifts[(shifts.track == tid) & (shifts.icao == b.icao) & (shifts.share >= 0.5)]
        result.append({"track": tid, "verdict": "MATCHED" if ok else "not matched", "icao": b.icao,
                       "callsign": b.callsign, "error_deg": b.error_deg, "next_best_deg": second,
                       "shape_error_deg": b.shape_error_deg, "light_spread_deg": b.light_spread_deg,
                       "range_nm": b.range_nm, "share": b.share,
                       "best_shift_s": float(s.shift_s[s.shape_error_deg.idxmin()]) if len(s) else None})
    table = pd.DataFrame(result)
    table.to_csv(os.path.join(o.out, "matches.csv"), index=False)
    with open(os.path.join(o.out, "settings.json"), "w") as f:
        json.dump(vars(o), f, indent=2)
    print(table.round(2).to_string(index=False) if len(table) else "no track has an aircraft to compare with")
    return 0


if __name__ == "__main__":
    sys.exit(main())
