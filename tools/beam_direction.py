#!/usr/bin/env python3
"""Does an aircraft's direction predict the phase between the two antennas (its beam)?

tools/beamform.py adds the two channels of the Pluto+ with 8 fixed phase steps (beams 0 to 7)
and lets the decoder pick. This tool asks the question behind it: if we know where an aircraft
is, do we know which beam it is in?

    python3 tools/beam_direction.py measure PARQUET RX1 RX2 --receiver LAT,LON,HEIGHT_M \
                                            --start 2026-12-15T01:21:14.916818175Z -o phases.csv
    python3 tools/beam_direction.py fit phases.csv [-o fit.json]
    python3 tools/beam_direction.py film phases.csv -o sky_view.mp4 [--names aircraft.csv]

measure: for every ADS-B message of an aircraft whose position is known, the direction of the
  aircraft seen from the receiver (compass direction and angle above the horizon, from its
  decoded position) and the phase of rx1 against rx2 over the 120 microseconds of the message
  in the raw samples. PARQUET is the converted recording (beast2parquet tables), RX1 and RX2 the
  raw cs16 files, --start the time of the first sample. The receiver's position is given on the
  command line and is not written to the output.

fit: fits the phase a pair of antennas would give, phase = offset + K cos(elevation)
  cos(direction - baseline), on every second aircraft (ordered by address) and scores it on the
  others. K = 2 pi spacing / wavelength. Also prints the two controls: how alike the phases of
  different aircraft in the same direction are, and the fit with the phases shuffled.

film: the view from the receiver. Stripes are the beam the fitted geometry predicts for each
  part of the sky; dots are aircraft at their decoded position, coloured and numbered by the
  beam measured. Aircraft with a white ring were not used in the fit.

Two antennas give one angle, not a full direction, so the prediction is a set of stripes.
Result and limits: docs/studies/beam-direction.md.
"""
from __future__ import annotations

import argparse
import colorsys
import json
import re
import subprocess
import sys

import numpy as np
import pandas as pd

RATE = 2.4e6                # samples per second of the raw recording
MESSAGE = 288               # samples in one 120 microsecond message
WAVELENGTH_M = 0.2752       # at 1090 MHz
BEAMS = 8
CELL_S = 4                  # one phase per aircraft per this many seconds


# --------------------------------------------------------------------------- geometry

def ecef(lat, lon, h):
    a, e2 = 6378137.0, 6.69437999014e-3
    la, lo = np.radians(lat), np.radians(lon)
    n = a / np.sqrt(1 - e2 * np.sin(la) ** 2)
    return np.stack([(n + h) * np.cos(la) * np.cos(lo), (n + h) * np.cos(la) * np.sin(lo),
                     (n * (1 - e2) + h) * np.sin(la)], -1)


def direction(lat, lon, h, receiver):
    """(compass direction deg, angle above the horizon deg, distance m) of points seen from the receiver."""
    lat0, lon0, h0 = receiver
    d = ecef(lat, lon, h) - ecef(lat0, lon0, h0)
    la, lo = np.radians(lat0), np.radians(lon0)
    east = -np.sin(lo) * d[..., 0] + np.cos(lo) * d[..., 1]
    north = -np.sin(la) * np.cos(lo) * d[..., 0] - np.sin(la) * np.sin(lo) * d[..., 1] + np.cos(la) * d[..., 2]
    up = np.cos(la) * np.cos(lo) * d[..., 0] + np.cos(la) * np.sin(lo) * d[..., 1] + np.sin(la) * d[..., 2]
    dist = np.sqrt(east ** 2 + north ** 2 + up ** 2)
    return np.degrees(np.arctan2(east, north)) % 360, np.degrees(np.arcsin(up / dist)), dist


def predicted(az, el, k, toward, offset):
    """Phase in degrees that two antennas give for a direction. `toward` and `offset` in radians."""
    return np.degrees(k * np.cos(np.radians(el)) * np.cos(np.radians(az) - toward) + offset) % 360


def beam(phase):
    return np.round(np.asarray(phase) / (360 / BEAMS)).astype(int) % BEAMS


def beam_gap(a, b):
    """How many beams apart two phases are (0 to BEAMS / 2)."""
    return np.minimum((beam(a) - beam(b)) % BEAMS, (beam(b) - beam(a)) % BEAMS)


def turn(a, b):
    """Smallest angle from b to a, in degrees, -180 to 180."""
    return (np.asarray(a) - np.asarray(b) + 180) % 360 - 180


# --------------------------------------------------------------------------- measure

def phase_of(x1, x2, centre):
    """Phase (deg), coherence and signal-to-noise (dB) of one message near sample `centre`, or None."""
    a, b = centre - 320, centre + 620
    if a < 0 or b > len(x1) or b > len(x2):
        return None
    u, v = x1[a:b].astype(np.float32), x2[a:b].astype(np.float32)
    z1, z2 = u[:, 0] + 1j * u[:, 1], v[:, 0] + 1j * v[:, 1]
    power = np.concatenate([[0], np.cumsum(np.abs(z1) ** 2 + np.abs(z2) ** 2)])
    energy = power[MESSAGE:] - power[:-MESSAGE]
    i = int(np.argmax(energy))                      # where the message really is
    w1, w2 = z1[i:i + MESSAGE], z2[i:i + MESSAGE]
    z = np.vdot(w2, w1)                             # sum of rx1 * conj(rx2)
    coherence = abs(z) / np.sqrt((np.abs(w1) ** 2).sum() * (np.abs(w2) ** 2).sum())
    noise = (power[-1] - energy[i]) / (len(u) - MESSAGE)
    return np.degrees(np.angle(z)) % 360, coherence, 10 * np.log10(energy[i] / MESSAGE / max(noise, 1e-9))


def measure(a) -> int:
    import pyarrow.parquet as pq
    receiver = tuple(float(x) for x in a.receiver.split(","))
    msg = pq.read_table(f"{a.parquet}/messages.parquet", columns=["msg_id", "t", "icao", "df"]).to_pandas()
    pos = pq.read_table(f"{a.parquet}/airborne_position.parquet",
                        columns=["msg_id", "alt_ft", "lat", "lon"]).to_pandas().dropna(subset=["lat"])
    msg["s"] = (msg.t - pd.Timestamp(a.start)).dt.total_seconds()
    pos = pos.merge(msg[["msg_id", "s", "icao"]], on="msg_id").sort_values(["icao", "s"])
    x1 = np.memmap(a.rx1, dtype="<i2", mode="r").reshape(-1, 2)
    x2 = np.memmap(a.rx2, dtype="<i2", mode="r").reshape(-1, 2)
    rows = []
    for icao, g in msg[msg.df.isin([17, 18])].groupby("icao"):
        q = pos[pos.icao == icao]
        if len(q) < 5:
            continue
        s, qs = g.s.to_numpy(), q.s.to_numpy()
        j = np.clip(np.searchsorted(qs, s), 1, len(qs) - 1)
        s = s[(s >= qs[0]) & (s <= qs[-1]) & (qs[j] - qs[j - 1] <= 10)]   # between two positions at most 10 s apart
        if not len(s):
            continue
        az, el, dist = direction(np.interp(s, qs, q.lat), np.interp(s, qs, q.lon),
                                 np.interp(s, qs, q.alt_ft) * 0.3048, receiver)
        for k, sec in enumerate(s):
            got = phase_of(x1, x2, int(round(sec * RATE)))
            if got:
                rows.append((icao, sec, az[k], el[k], dist[k] / 1852, *got))
    d = pd.DataFrame(rows, columns=["icao", "s", "az", "el", "range_nm", "phase", "coh", "snr_db"])
    d.round(4).to_csv(a.out, index=False)
    print(f"{len(d):,} messages of {d.icao.nunique()} aircraft -> {a.out}")
    return 0


# --------------------------------------------------------------------------- fit

def usable(d: pd.DataFrame) -> pd.DataFrame:
    """Messages with a sane position and a clear signal on both antennas."""
    return d[(d.range_nm < 250) & (d.el > -1) & (d.coh > 0.6) & (d.snr_db > 8)].copy()


def cells(d: pd.DataFrame, seconds: float = CELL_S) -> pd.DataFrame:
    """One steady phase per aircraft per `seconds`: at least 4 messages that agree with each other."""
    d = d.assign(cell=(d.s // seconds).astype(int))
    c = d.groupby(["icao", "cell"]).agg(az=("az", "median"), el=("el", "median"), n=("phase", "size"),
                                         z=("phase", lambda x: np.exp(1j * np.radians(x)).mean())).reset_index()
    c = c[(c.n >= 4) & (np.abs(c.z) > 0.8)].copy()
    c["phase"] = np.degrees(np.angle(c.z.to_numpy())) % 360
    return c.drop(columns="z")


def fit_geometry(c: pd.DataFrame, k_max: float = 160.0, k_step: float = 0.05):
    """(K, baseline direction rad, offset rad, R). R is 1 when every phase fits and near 0 when none does."""
    az, el, z = np.radians(c.az.to_numpy()), np.radians(c.el.to_numpy()), np.exp(1j * np.radians(c.phase.to_numpy()))
    toward = np.radians(np.arange(0, 360, 0.25))
    shape = np.cos(el)[None] * np.cos(az[None] - toward[:, None])
    best = (0.0, 0.0, 0.0)
    for k in np.arange(1, k_max, k_step):
        r = np.abs((z[None] * np.exp(-1j * k * shape)).mean(1))
        i = int(r.argmax())
        if r[i] > best[0]:
            best = (float(r[i]), float(k), float(toward[i]))
    r, k, b = best
    offset = float(np.angle((z * np.exp(-1j * k * np.cos(el) * np.cos(az - b))).mean()))
    return k, b, offset, r


def split(c: pd.DataFrame):
    """Every second aircraft, ordered by address, is used to fit; the others to test."""
    ids = np.sort(c.icao.unique())
    used = c.icao.isin(ids[::2])
    return c[used], c[~used]


def same_direction(c: pd.DataFrame, d_az: float = 0.1, d_el: float = 0.3) -> np.ndarray:
    """Phase gaps (deg) between different aircraft seen within d_az and d_el of each other."""
    az, el, ph, ic = c.az.to_numpy(), c.el.to_numpy(), c.phase.to_numpy(), c.icao.to_numpy()
    out = []
    for i in range(len(c)):
        j = np.flatnonzero((ic != ic[i]) & (np.abs(turn(az, az[i])) < d_az) & (np.abs(el - el[i]) < d_el))
        out.extend(np.abs(turn(ph[j[j > i]], ph[i])))
    return np.array(out)


def score(c: pd.DataFrame) -> dict:
    train, test = split(c)
    k, b, offset, r = fit_geometry(train)
    err = np.abs(turn(test.phase, predicted(test.az, test.el, k, b, offset)))
    gap = beam_gap(test.phase, predicted(test.az, test.el, k, b, offset))
    alike = same_direction(c)
    rng = np.random.default_rng(0)
    shuffled = fit_geometry(train.assign(phase=rng.permutation(train.phase.to_numpy())), k_step=0.5)[3]
    return {"cells": int(len(c)), "aircraft_fit": int(train.icao.nunique()), "aircraft_test": int(test.icao.nunique()),
            "cells_test": int(len(test)), "k_rad": k, "wavelengths": k / (2 * np.pi),
            "spacing_m": k / (2 * np.pi) * WAVELENGTH_M, "baseline_deg": float(np.degrees(b) % 180),
            "offset_rad": offset, "toward_rad": b, "fit_r": r, "fit_r_shuffled": shuffled,
            "test_median_error_deg": float(np.median(err)), "test_same_beam_pct": float(100 * (gap == 0).mean()),
            "test_within_one_beam_pct": float(100 * (gap <= 1).mean()),
            "same_direction_pairs": int(len(alike)), "same_direction_median_gap_deg": float(np.median(alike))}


def fit(a) -> int:
    s = score(cells(usable(pd.read_csv(a.phases))))
    print(f"{s['cells']:,} steady phases; fitted on {s['aircraft_fit']} aircraft, tested on {s['aircraft_test']}")
    print(f"different aircraft in the same direction (0.1 deg): median phase gap {s['same_direction_median_gap_deg']:.1f} deg"
          f" over {s['same_direction_pairs']:,} pairs (90 by chance)")
    print(f"geometry: antennas {s['spacing_m']:.2f} m apart ({s['wavelengths']:.1f} wavelengths), line of the two"
          f" antennas along {s['baseline_deg']:.1f} deg; R = {s['fit_r']:.2f}, with phases shuffled {s['fit_r_shuffled']:.2f}")
    print(f"on the test aircraft: median phase error {s['test_median_error_deg']:.1f} deg (90 by chance); "
          f"same beam {s['test_same_beam_pct']:.0f}% (12.5% by chance); "
          f"same or next beam {s['test_within_one_beam_pct']:.0f}% (37.5% by chance)")
    if a.out:
        with open(a.out, "w") as f:
            json.dump(s, f, indent=1)
    return 0


# --------------------------------------------------------------------------- film

def label_of(names: dict, icao: int) -> str:
    """An airline flight number, or just what kind of aircraft it is. Never a registration."""
    call, kind = names.get(icao, ("", ""))
    if re.fullmatch(r"[A-Z]{3}\d{1,4}[A-Z]{0,2}", call):
        return call
    return "helicopter" if kind == "rotorcraft" else "aircraft"


def film(a) -> int:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.colors import ListedColormap

    d = usable(pd.read_csv(a.phases))
    s = score(cells(d))
    k, b, offset = s["k_rad"], s["toward_rad"], s["offset_rad"]
    fitted = set(np.sort(cells(d).icao.unique())[::2])
    names = {}
    if a.names:
        t = pd.read_csv(a.names)
        names = {int(h, 16): (str(c).strip(), str(kd)) for h, c, kd in zip(t.icao, t.callsign, t.kind)}
    colours = [colorsys.hls_to_rgb(i / BEAMS, 0.56, 0.62) for i in range(BEAMS)]
    az0, az1, el0, el1 = a.az_from, a.az_to, -0.4, 12.0
    grid_az, grid_el = np.meshgrid(np.linspace(az0, az1, 1900), np.linspace(el0, el1, 300))
    stripes = beam(predicted(grid_az, grid_el, k, b, offset))
    plt.rcParams.update({"font.size": 13, "text.color": "#efefef", "axes.labelcolor": "#9c9c9c",
                         "xtick.color": "#9c9c9c", "ytick.color": "#9c9c9c"})
    fig = plt.figure(figsize=(19.2, 10.8), dpi=100, facecolor="#191919")
    sky = fig.add_axes([0.045, 0.30, 0.70, 0.56])
    bars = fig.add_axes([0.045, 0.07, 0.70, 0.13])
    out = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", "1920x1080",
                            "-r", "12", "-i", "-", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", a.out],
                           stdin=subprocess.PIPE)
    seen, end = [], int(d.s.max())
    for now in range(2, end - 1):
        w = d[(d.s >= now - 2) & (d.s < now + 2)]
        g = cells(w.assign(s=0.0))
        g["want"] = predicted(g.az, g.el, k, b, offset)
        g["gap"] = beam_gap(g.phase, g.want)
        g["test"] = ~g.icao.isin(fitted)
        seen.extend((now, x) for x in g.gap[g.test])
        sky.clear()
        sky.set_facecolor("#191919")
        sky.imshow(stripes, extent=[az0, az1, el0, el1], origin="lower", aspect="auto", cmap=ListedColormap(colours),
                   vmin=-0.5, vmax=BEAMS - 0.5, alpha=0.62, interpolation="nearest")
        sky.axhspan(el0, 0, color="#0d0d0d", zorder=2)
        sky.axhline(0, color="#666", lw=1, zorder=3)
        for r in g[(g.az > az0) & (g.az < az1) & (g.el < el1)].itertuples():
            sky.scatter(r.az, r.el, s=330, color=colours[int(beam(r.phase))], zorder=6,
                        edgecolor="#ffffff" if r.test else "#191919", linewidth=2.4 if r.test else 1.5)
            sky.text(r.az, r.el, str(int(beam(r.phase))), ha="center", va="center", fontsize=11, fontweight="bold",
                     color="#111", zorder=7)
            wrong = "" if r.gap == 0 else f"  (predicted {int(beam(r.want))})"
            sky.text(r.az + 0.45, r.el + 0.42, label_of(names, int(r.icao)) + wrong, fontsize=10.5, zorder=7,
                     color="#efefef" if r.gap == 0 else "#e8a23a")
        sky.set_xlim(az0, az1)
        sky.set_ylim(el0, el1)
        sky.set_xlabel("compass direction from the receiver (degrees)")
        sky.set_ylabel("angle above the horizon (degrees)")
        fig.texts.clear()
        fig.text(0.045, 0.945, "The beam each aircraft should be in, and the beam it is in", fontsize=21, fontweight="bold")
        fig.text(0.045, 0.905, "Stripes: the beam (0 to 7) the two-antenna geometry predicts for that part of the sky. "
                 "Dots: aircraft at their ADS-B position, coloured and numbered by the beam measured.",
                 fontsize=12.5, color="#9c9c9c")
        fig.text(0.045, 0.878, "A dot that matches its stripe was predicted correctly. White ring: not used to fit the "
                 "geometry.", fontsize=12.5, color="#9c9c9c")
        fig.text(0.955, 0.945, f"{now // 60:02d}:{now % 60:02d} of {end // 60:02d}:{end % 60:02d}", fontsize=15, ha="right")
        if seen:
            h = pd.DataFrame(seen, columns=["t", "gap"])
            fig.text(0.79, 0.62, f"{100 * (h.gap == 0).mean():.0f}%", fontsize=34, fontweight="bold")
            fig.text(0.79, 0.585, "of test aircraft in the predicted beam\n(1 in 8 by chance)", fontsize=12,
                     color="#9c9c9c", va="top")
            fig.text(0.79, 0.46, f"{100 * (h.gap <= 1).mean():.0f}%", fontsize=34, fontweight="bold")
            fig.text(0.79, 0.425, "in it or the next one\n(3 in 8 by chance)", fontsize=12, color="#9c9c9c", va="top")
            bars.clear()
            bars.set_facecolor("#191919")
            q = h.groupby(h.t // 10 * 10).gap.agg(lambda x: 100 * (x == 0).mean())
            bars.bar(q.index + 5, q, width=8, color="#338ced")
            bars.axhline(100 / BEAMS, color="#9c9c9c", lw=1, ls="--")
            bars.set_xlim(0, end)
            bars.set_ylim(0, 100)
            bars.set_title("Test aircraft in the predicted beam, per 10 s (%); dashed: chance", loc="left", fontsize=12,
                           color="#9c9c9c")
        fig.text(0.79, 0.30, f"Geometry fitted from {s['aircraft_fit']} other aircraft:\nantennas {s['spacing_m']:.1f} m "
                 f"apart ({s['wavelengths']:.0f} wavelengths).", fontsize=12, color="#9c9c9c", va="top")
        fig.canvas.draw()
        out.stdin.write(np.asarray(fig.canvas.buffer_rgba()).tobytes())
        if a.still and now == a.still_at:
            fig.savefig(a.still, facecolor=fig.get_facecolor())
    out.stdin.close()
    out.wait()
    print(f"{end - 3} frames -> {a.out}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("measure")
    m.add_argument("parquet")
    m.add_argument("rx1")
    m.add_argument("rx2")
    m.add_argument("--receiver", required=True, metavar="LAT,LON,HEIGHT_M")
    m.add_argument("--start", required=True, help="UTC time of the first sample")
    m.add_argument("-o", "--out", required=True)
    f = sub.add_parser("fit")
    f.add_argument("phases")
    f.add_argument("-o", "--out", default=None, help="also write the numbers here (JSON)")
    v = sub.add_parser("film")
    v.add_argument("phases")
    v.add_argument("-o", "--out", required=True)
    v.add_argument("--names", default=None, help="CSV with icao (hex), callsign, kind: for labels")
    v.add_argument("--az-from", type=float, default=232.0)
    v.add_argument("--az-to", type=float, default=308.0)
    v.add_argument("--still", default=None, help="also save one frame as a picture")
    v.add_argument("--still-at", type=int, default=200, help="second of that frame")
    a = ap.parse_args()
    return {"measure": measure, "fit": fit, "film": film}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
