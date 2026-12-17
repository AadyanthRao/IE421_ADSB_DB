#!/usr/bin/env python3
"""Check ADS-B positions against window cameras.

Four commands, all reading beast2parquet output (PARQUET_DIR) and a camera
description (camera JSON, see camera_model.py and example_camera.json):

  survey     Before mounting a camera: which directions from this spot see
             the most aircraft close and high enough to show up.
               camera_check.py survey PARQUET_DIR --camera cam.json [--from T --until T]

  predict    Where each aircraft should appear in the image, frame by frame:
             pixel position, range, expected size. Use it to label footage
             and to pick matches for calibration.
               camera_check.py predict PARQUET_DIR --camera cam.json --from T --until T [--step 1] -o pred.csv

  calibrate  Solve the camera's pointing (yaw, pitch, roll; optionally the
             field of view) from a few aircraft you identified in the image.
             matches.csv: t,icao_hex,u,v   (time in ISO 8601 UTC, pixel of the aircraft)
               camera_check.py calibrate PARQUET_DIR --camera cam.json --matches matches.csv [--fit-fov] -o cam_cal.json

  verify     Compare detections from footage with ADS-B. Each detection is
             matched to the aircraft predicted nearest to it in the image
             (Hungarian assignment with a pixel gate). Reports, per frame:
               matched      ADS-B and camera agree; the residual in pixels is
                            converted to metres at the aircraft's range
               unidentified seen by the camera, no ADS-B (not broadcasting,
                            or not an aircraft)
               missing      ADS-B says an aircraft should be in frame and big
                            enough to see, but nothing was detected (cloud,
                            occlusion, missed detection, or a false ADS-B report)
             detections.csv: t,u,v   (one row per detection; frames with no
             detections can be listed in --frames so "missing" is checked there too)
               camera_check.py verify PARQUET_DIR --camera cam.json --detections det.csv -o report.csv

Two cameras that see the same aircraft can triangulate it directly
(camera_model.triangulate), an ADS-B-independent position fix.
"""

from __future__ import annotations

import argparse
import os
import sys

import numpy as np
import pandas as pd
from scipy.optimize import least_squares, linear_sum_assignment

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "risk"))
import collision_risk as cr  # noqa: E402
from camera_model import Camera, expected_size_px, geometric_height_m  # noqa: E402


def _utc(s):
    t = pd.Timestamp(s)
    return t.tz_convert("UTC") if t.tzinfo else t.tz_localize("UTC")


def aircraft_states(pqdir: str, times, qnh_hpa: float, max_age_s: float = 10.0) -> pd.DataFrame:
    """State of every aircraft at each of `times` (dead-reckoned from its last
    position and velocity), with height above the ellipsoid."""
    times = pd.DatetimeIndex(pd.to_datetime(times, utc=True)).sort_values().unique()
    pos, vel = cr.load_tracks(pqdir, times.min() - pd.Timedelta(seconds=max_age_s + 30),
                              times.max() + pd.Timedelta(seconds=1))
    if pos.empty:
        return pd.DataFrame()
    st = cr.states_on_grid(pos, vel, 1.0, max_age_s, grid=times)
    if st.empty:
        return st
    # GNSS-minus-baro difference: per aircraft, median over the window (it
    # changes slowly; it is not sent in every velocity message).
    diff = vel.dropna(subset=["gnss_baro_diff_ft"]).groupby("icao").gnss_baro_diff_ft.median()
    st["gnss_baro_diff_ft"] = st.icao.map(diff)
    st["h_m"] = geometric_height_m(st.alt_ft, st.gnss_baro_diff_ft, qnh_hpa)
    ac = cr.load_aircraft(pqdir).set_index("icao")
    cat = pd.read_parquet(os.path.join(pqdir, "aircraft.parquet"), columns=["icao", "category"])
    cat["icao"] = cat.icao.astype("int64")
    st["icao_hex"] = st.icao.map(ac.icao_hex)
    st["callsign"] = st.icao.map(ac.callsign)
    st["category"] = st.icao.map(cat.set_index("icao").category)
    return st


def project_states(cam: Camera, st: pd.DataFrame) -> pd.DataFrame:
    p = cam.project(st.lat.to_numpy(), st.lon.to_numpy(), st.h_m.to_numpy())
    out = st.copy()
    for k in ("u", "v", "in_frame", "range_m", "az_deg", "el_deg"):
        out[k] = p[k]
    out["size_px"] = expected_size_px(cam, out.range_m, out.category.tolist())
    return out


# ---------------------------------------------------------------------------

def cmd_survey(a):
    cam = Camera.load(a.camera)
    t0, t1 = _span(a)
    times = pd.date_range(t0.ceil("10s"), t1, freq="10s")
    rows = []
    for chunk in np.array_split(np.arange(len(times)), max(1, len(times) // 1080)):  # 3 h at a time
        st = aircraft_states(a.parquet_dir, times[chunk], a.qnh)
        if st.empty:
            continue
        p = project_states(cam, st)
        rows.append(p[["tg", "icao", "az_deg", "el_deg", "range_m", "size_px"]])
    if not rows:
        print("no aircraft in the window")
        return 1
    p = pd.concat(rows)
    seen = p[(p.el_deg >= a.min_el) & (p.size_px >= a.min_px)]
    sector = (np.floor(seen.az_deg / a.sector) * a.sector).astype(int)
    hours = (t1 - t0).total_seconds() / 3600
    tab = seen.groupby(sector).agg(aircraft=("icao", "nunique"), samples=("icao", "size"),
                                   median_range_km=("range_m", lambda r: r.median() / 1000),
                                   median_el_deg=("el_deg", "median"))
    tab["aircraft_minutes_per_hour"] = tab.samples * 10 / 60 / hours
    tab = tab.reindex(range(0, 360, int(a.sector)), fill_value=0)
    tab.index.name = "azimuth_from_deg"
    print(f"From {cam.lat:.4f}, {cam.lon:.4f} over {hours:.1f} h: aircraft at least {a.min_el:g} deg above "
          f"the horizon and at least {a.min_px:g} px wide with a {cam.hfov_deg:g} deg, {cam.width_px} px wide lens")
    print(tab.round(1).to_string())
    best = tab.aircraft_minutes_per_hour.idxmax()
    print(f"\nbusiest direction: {best}-{best + a.sector:g} deg -> try yaw_deg = {best + a.sector / 2:g}")
    if a.out:
        tab.to_csv(a.out)
    return 0


def cmd_predict(a):
    cam = Camera.load(a.camera)
    t0, t1 = _span(a)
    times = pd.date_range(t0, t1, freq=pd.Timedelta(seconds=a.step))
    st = aircraft_states(a.parquet_dir, times, a.qnh)
    if st.empty:
        print("no aircraft in the window", file=sys.stderr)
        return 1
    p = project_states(cam, st)
    p = p[p.in_frame].sort_values(["tg", "u"])
    cols = ["tg", "icao_hex", "callsign", "u", "v", "size_px", "range_m", "az_deg", "el_deg", "alt_ft", "h_m",
            "lat", "lon", "gs_kt", "track_deg", "age_s"]
    p = p[cols].rename(columns={"tg": "t"})
    p.to_csv(a.out, index=False, float_format="%.6g")
    print(f"{len(p):,} predictions for {p.icao_hex.nunique()} aircraft in {len(times)} frames -> {a.out}")
    with pd.option_context("display.width", 160):
        show = p.head(15).copy()
        show["t"] = show.t.dt.strftime("%H:%M:%SZ")
        print(show.round({"u": 0, "v": 0, "size_px": 1, "range_m": 0, "az_deg": 1, "el_deg": 1, "alt_ft": 0,
                          "h_m": 0, "lat": 4, "lon": 4, "gs_kt": 0, "track_deg": 0, "age_s": 1}).to_string(index=False))
    return 0


def cmd_calibrate(a):
    cam = Camera.load(a.camera)
    m = pd.read_csv(a.matches)
    m["t"] = pd.to_datetime(m.t, utc=True)
    st = aircraft_states(a.parquet_dir, m.t, a.qnh)
    m["t"] = m.t.astype("datetime64[ns, UTC]")
    st = st.merge(m.rename(columns={"t": "tg", "u": "u_obs", "v": "v_obs"}), on=["tg", "icao_hex"])
    if len(st) < 2:
        print(f"only {len(st)} of {len(m)} matches have an ADS-B state at that time; need at least 2")
        return 1
    lat, lon, h = st.lat.to_numpy(), st.lon.to_numpy(), st.h_m.to_numpy()
    uo, vo = st.u_obs.to_numpy(), st.v_obs.to_numpy()

    def resid(x):
        c = cam.with_pose(x[0], x[1], x[2], x[3] if a.fit_fov else None)
        p = c.project(lat, lon, h)
        return np.concatenate([p["u"] - uo, p["v"] - vo])

    x0 = [cam.yaw_deg, cam.pitch_deg, cam.roll_deg] + ([cam.hfov_deg] if a.fit_fov else [])
    sol = least_squares(resid, x0, loss="soft_l1", f_scale=5.0)
    cal = cam.with_pose(*sol.x[:3], sol.x[3] if a.fit_fov else None)
    p = cal.project(lat, lon, h)
    err_px = np.hypot(p["u"] - uo, p["v"] - vo)
    err_m = np.radians(err_px * cal.hfov_deg / cal.width_px) * p["range_m"]
    st["err_px"], st["err_m"] = err_px, err_m
    med = np.median(err_px)
    st["outlier"] = err_px > max(3 * med, 10)
    print(f"pose: yaw {cam.yaw_deg:.2f} -> {cal.yaw_deg:.2f} deg, pitch {cam.pitch_deg:.2f} -> {cal.pitch_deg:.2f}, "
          f"roll {cam.roll_deg:.2f} -> {cal.roll_deg:.2f}" + (f", hfov {cam.hfov_deg:.2f} -> {cal.hfov_deg:.2f}"
                                                             if a.fit_fov else ""))
    print(f"residuals over {len(st)} matches: median {med:.1f} px, max {err_px.max():.1f} px")
    with pd.option_context("display.width", 160):
        print(st[["tg", "icao_hex", "callsign", "u_obs", "v_obs", "err_px", "err_m", "outlier"]].round(1)
              .to_string(index=False))
    if st.outlier.any():
        print("\noutliers: the camera and ADS-B disagree for these; check the identification, or the report")
    cal.save(a.out)
    print(f"calibrated camera -> {a.out}")
    return 0


VERIFY_REPORT_COLUMNS = (
    "t", "status", "icao_hex", "callsign", "u_det", "v_det", "u_pred", "v_pred",
    "err_px", "err_m", "range_m", "size_px", "alt_ft",
)


def _read_verify_csv(path, coordinates=()):
    try:
        rows = pd.read_csv(path)
    except (OSError, ValueError) as exc:
        raise ValueError(f"{path}: cannot read CSV: {exc}") from exc
    if len(rows) and not isinstance(rows.index, pd.RangeIndex):
        raise ValueError(f"{path}: CSV has more fields in a data row than in the header")

    missing = [column for column in ("t", *coordinates) if column not in rows]
    if missing:
        raise ValueError(f"{path}: missing required column(s): {', '.join(missing)}")

    rows["t"] = pd.to_datetime(rows["t"], utc=True, format="mixed", errors="coerce")
    invalid = rows["t"].isna()
    if invalid.any():
        raise ValueError(f"{path}: data row {invalid.idxmax() + 1}: 't' must be a valid timestamp")

    for column in coordinates:
        rows[column] = pd.to_numeric(rows[column], errors="coerce").astype(float)
        invalid = ~np.isfinite(rows[column])
        if invalid.any():
            raise ValueError(f"{path}: data row {invalid.idxmax() + 1}: '{column}' must be a finite number")
    return rows


def cmd_verify(a):
    try:
        det = _read_verify_csv(a.detections, ("u", "v"))
        fr = _read_verify_csv(a.frames) if a.frames else None
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2

    cam = Camera.load(a.camera)
    frames = pd.DatetimeIndex(det.t.unique())
    if fr is not None:
        frames = frames.union(pd.DatetimeIndex(fr.t))
    st = aircraft_states(a.parquet_dir, frames, a.qnh) if len(frames) else pd.DataFrame()
    p = project_states(cam, st) if not st.empty else pd.DataFrame(columns=["tg", "u", "v", "in_frame"])
    margin = a.gate_px
    cand = p[(p.range_m > 0) & (p.u > -margin) & (p.u < cam.width_px + margin) &
             (p.v > -margin) & (p.v < cam.height_px + margin)] if len(p) else p
    out = []
    px_to_rad = np.radians(cam.hfov_deg / cam.width_px)
    for t in frames:
        d = det[det.t == t]
        c = cand[cand.tg == t] if len(cand) else cand
        matched_d, matched_c = set(), set()
        if len(d) and len(c):
            cost = np.hypot(d.u.to_numpy()[:, None] - c.u.to_numpy()[None, :],
                            d.v.to_numpy()[:, None] - c.v.to_numpy()[None, :])
            big = cost > a.gate_px
            ri, ci = linear_sum_assignment(np.where(big, 1e6, cost))
            for i, j in zip(ri, ci):
                if big[i, j]:
                    continue
                matched_d.add(i)
                matched_c.add(j)
                cr_ = c.iloc[j]
                out.append({"t": t, "status": "matched", "icao_hex": cr_.icao_hex, "callsign": cr_.callsign,
                            "u_det": d.u.iloc[i], "v_det": d.v.iloc[i], "u_pred": cr_.u, "v_pred": cr_.v,
                            "err_px": cost[i, j], "err_m": cost[i, j] * px_to_rad * cr_.range_m,
                            "range_m": cr_.range_m, "size_px": cr_.size_px, "alt_ft": cr_.alt_ft})
        for i in range(len(d)):
            if i not in matched_d:
                out.append({"t": t, "status": "unidentified", "u_det": d.u.iloc[i], "v_det": d.v.iloc[i]})
        for j in range(len(c)):
            r = c.iloc[j]
            if j not in matched_c and r.in_frame and r.size_px >= a.min_px:
                out.append({"t": t, "status": "missing", "icao_hex": r.icao_hex, "callsign": r.callsign,
                            "u_pred": r.u, "v_pred": r.v, "range_m": r.range_m, "size_px": r.size_px,
                            "alt_ft": r.alt_ft})
    rep = pd.DataFrame(out, columns=VERIFY_REPORT_COLUMNS)
    rep.to_csv(a.out, index=False, float_format="%.6g")
    if rep.empty:
        print("nothing to report")
        return 0
    counts = rep.status.value_counts()
    print(f"{len(frames)} frames: " + ", ".join(f"{counts.get(k, 0)} {k}" for k in ("matched", "unidentified", "missing")))
    mm = rep[rep.status == "matched"]
    if len(mm):
        print(f"matched: median error {mm.err_px.median():.1f} px = {mm.err_m.median():.0f} m at the aircraft; "
              f"95th percentile {mm.err_m.quantile(0.95):.0f} m")
        per = mm.groupby(["icao_hex", "callsign"], dropna=False).agg(frames=("t", "size"), median_err_m=("err_m", "median"),
                                                                     max_err_m=("err_m", "max"))
        print(per.sort_values("median_err_m", ascending=False).round(0).head(10).to_string())
    for k in ("missing", "unidentified"):
        if counts.get(k, 0):
            sub = rep[rep.status == k]
            who = sub.groupby("icao_hex").size().sort_values(ascending=False) if k == "missing" else None
            print(f"\n{k}: {len(sub)}" + (f" (aircraft: {', '.join(f'{h} x{n}' for h, n in who.items())})" if who is not None else ""))
    print(f"report -> {a.out}")
    return 0


def _span(a):
    if not (a.t_from and a.t_until):
        lo, hi = cr.time_span(a.parquet_dir)
        return _utc(a.t_from) if a.t_from else lo, _utc(a.t_until) if a.t_until else hi
    return _utc(a.t_from), _utc(a.t_until)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("parquet_dir")
        p.add_argument("--camera", required=True, help="camera JSON")
        p.add_argument("--qnh", type=float, default=1013.25,
                       help="local altimeter setting in hPa, for aircraft that do not report GNSS height")

    s = sub.add_parser("survey", help="which directions see the most traffic")
    common(s)
    s.add_argument("--from", dest="t_from")
    s.add_argument("--until", dest="t_until")
    s.add_argument("--sector", type=float, default=30.0, help="azimuth sector width, deg")
    s.add_argument("--min-el", type=float, default=3.0, help="minimum elevation above the horizon, deg")
    s.add_argument("--min-px", type=float, default=4.0, help="minimum expected wingspan in pixels")
    s.add_argument("-o", "--out")
    s.set_defaults(fn=cmd_survey)

    s = sub.add_parser("predict", help="where aircraft should appear, frame by frame")
    common(s)
    s.add_argument("--from", dest="t_from", required=True)
    s.add_argument("--until", dest="t_until", required=True)
    s.add_argument("--step", type=float, default=1.0, help="seconds between frames")
    s.add_argument("-o", "--out", default="predicted.csv")
    s.set_defaults(fn=cmd_predict)

    s = sub.add_parser("calibrate", help="solve the camera's pointing from identified aircraft")
    common(s)
    s.add_argument("--matches", required=True, help="CSV: t,icao_hex,u,v")
    s.add_argument("--fit-fov", action="store_true", help="also solve the horizontal field of view")
    s.add_argument("-o", "--out", default="camera_calibrated.json")
    s.set_defaults(fn=cmd_calibrate)

    s = sub.add_parser("verify", help="compare detections with ADS-B")
    common(s)
    s.add_argument("--detections", required=True, help="CSV: t,u,v")
    s.add_argument("--frames", help="CSV with a t column: every processed frame, including ones with no detections")
    s.add_argument("--gate-px", type=float, default=40.0, help="max distance between a detection and its aircraft")
    s.add_argument("--min-px", type=float, default=4.0, help="report 'missing' only for aircraft at least this wide")
    s.add_argument("-o", "--out", default="verify_report.csv")
    s.set_defaults(fn=cmd_verify)

    a = ap.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
