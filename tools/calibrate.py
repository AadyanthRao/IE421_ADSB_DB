#!/usr/bin/env python3
"""Calibrate a risk column: turn "risk" into "how often such pairs really entered".

The ranking is what the fair test scores, and calibration does not change it (the
map only goes up). It changes what a number on the screen means: when autopilot
says 0.30, how often did such a pair enter the volume? The plan asks for an
isotonic fit on the tuning days, Nov 19-20 (TEAM_STATUS.md).

    python3 tools/calibrate.py WORK_DIR [WORK_DIR ...] [--column autopilot]
        [--out results/calibration_autopilot]

Each WORK_DIR holds scored rows in parts/*.pkl, as tools/step0_score.py (PR #31)
writes them from verify/kalman_compare.score. Tuning days only: the tool refuses
rows from after Nov 24.

Rules, fixed in advance:

  - Isotonic (pool-adjacent-violators) fit of entered on the column, every row
    weighted 1, over rows with a usable outcome (what score() returns).
  - Honest check: pairs are split in two by a hash of the pair; each half is fitted
    on the other half and judged on its own (cross-fitting), so the table is not
    the fit grading itself. Log loss and Brier score before and after.
  - Reliability table: bins of the raw risk at 0.001, 0.01, 0.05, 0.1, 0.2, 0.3,
    0.5, 0.7, 1; rows, entered share, raw mean, calibrated mean in each.
  - Output: OUT.json (breakpoints x, values y: calibrated = interp(risk, x, y)) and
    OUT.txt (the table). Counts and shares only.

Use the map for showing probabilities, not for ranking: flat steps make ties, and
verify/kalman_compare.false_share raises an alarm on every tie at the cut.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import zlib

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
LAST_TUNING_S = int(pd.Timestamp("2026-11-25T00:00Z").timestamp())
BINS = [0, 0.001, 0.01, 0.05, 0.1, 0.2, 0.3, 0.5, 0.7, 1.0000001]


def pav(x, y, w=None):
    """Isotonic regression of y on x. Returns (breakpoints, values) for np.interp."""
    o = np.argsort(x, kind="stable")
    x, y = np.asarray(x, float)[o], np.asarray(y, float)[o]
    w = np.ones(len(x)) if w is None else np.asarray(w, float)[o]
    ux, start = np.unique(x, return_index=True)   # equal x: one block
    sw = np.add.reduceat(w, start)
    sy = np.add.reduceat(w * y, start)
    vals, wts, lo, hi = [], [], [], []
    for k in range(len(ux)):
        v, ww, a = sy[k] / sw[k], sw[k], k
        while vals and vals[-1] >= v:
            pv, pw = vals.pop(), wts.pop()
            v, ww = (pv * pw + v * ww) / (pw + ww), pw + ww
            a = lo.pop()
            hi.pop()
        vals.append(v)
        wts.append(ww)
        lo.append(a)
        hi.append(k)
    bx, by = [], []
    for v, a, b in zip(vals, lo, hi):
        bx += [ux[a], ux[b]]
        by += [v, v]
    return np.array(bx), np.array(by)


def apply(m, r):
    return np.interp(r, m[0], m[1])


def log_loss(p, y):
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return float(-(y * np.log(p) + (1 - y) * np.log(1 - p)).mean())


def load(dirs, column):
    parts = [pd.read_pickle(p) for d in dirs for p in sorted(glob.glob(os.path.join(d, "parts", "*.pkl")))]
    if not parts:
        raise SystemExit("no parts/*.pkl found")
    u = pd.concat(parts, ignore_index=True)[["day", "icao1", "icao2", "t_s", "entered", column]]
    if u.t_s.max() >= LAST_TUNING_S:
        raise SystemExit("rows after Nov 24: calibration is fitted on tuning days only")
    return u


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("work", nargs="+")
    ap.add_argument("--column", default="autopilot")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    out = a.out or os.path.join(ROOT, "results", f"calibration_{a.column}")
    u = load(a.work, a.column)
    r, y = u[a.column].to_numpy(float), u.entered.to_numpy(float)
    half = np.array([zlib.crc32(f"{p}|{q}".encode()) % 2 for p, q in zip(u.icao1, u.icao2)])
    cross = np.zeros(len(u))
    for h in (0, 1):
        m = pav(r[half != h], y[half != h])
        cross[half == h] = apply(m, r[half == h])
    full = pav(r, y)
    t0, t1 = pd.to_datetime([u.t_s.min(), u.t_s.max()], unit="s", utc=True)
    lines = [f"Isotonic calibration of {a.column} on {', '.join(sorted(u.day.unique()))} "
             f"({t0:%Y-%m-%d %H:%MZ} to {t1:%Y-%m-%d %H:%MZ}); {len(u):,} rows, {int(y.sum()):,} entered",
             f"cross-fitted by pair halves: log loss {log_loss(r, y):.5f} -> {log_loss(cross, y):.5f}, "
             f"Brier {((r - y) ** 2).mean():.6f} -> {((cross - y) ** 2).mean():.6f}",
             "",
             f"{'raw risk':<14}{'rows':>11}{'entered':>9}{'share':>9}{'raw mean':>10}{'calibrated':>12}"]
    b = pd.cut(r, BINS, right=False)
    g = pd.DataFrame({"b": b, "y": y, "r": r, "c": cross}).groupby("b", observed=True)
    for k, x in g:
        lines.append(f"{str(k):<14}{len(x):>11,}{int(x.y.sum()):>9,}{x.y.mean():>9.3f}{x.r.mean():>10.3f}{x.c.mean():>12.3f}")
    lines += ["", f"map: {len(full[0]) // 2} steps; at 0.10 -> {apply(full, 0.10):.3f}, 0.30 -> {apply(full, 0.30):.3f}, "
              f"0.50 -> {apply(full, 0.50):.3f}"]
    print("\n".join(lines))
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with open(out + ".txt", "w") as f:
        f.write("\n".join(lines) + "\n")
    with open(out + ".json", "w") as f:
        json.dump({"column": a.column, "days": sorted(u.day.unique()), "rows": len(u),
                   "x": [round(v, 10) for v in full[0]], "y": [round(v, 8) for v in full[1]]}, f)
    return 0


if __name__ == "__main__":
    sys.exit(main())
