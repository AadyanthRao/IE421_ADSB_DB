#!/usr/bin/env python3
"""Calibrate a risk column: turn "risk" into "how often such pairs really entered".

The ranking is what the fair test scores, and calibration does not change it (the
map only goes up). It changes what a number on the screen means: when autopilot
says 0.30, how often did such a pair enter the volume? The plan asks for an
isotonic fit on the tuning days, Nov 19-20 (TEAM_STATUS.md).

    python3 tools/calibrate.py WORK_DIR [WORK_DIR ...] [--column autopilot]
        [--holdout nov20] [--out results/calibration_autopilot]

Each WORK_DIR holds one day's scored rows in parts/*.pkl, as tools/step0_score.py
writes them (`--day nov19` or `--day nov20`). Tuning days only: the tool refuses
rows from outside Nov 19-20.

--holdout DAY first fits on the other days and judges DAY with that chart, not
refitted: does the chart carry over to a day it has not seen? Then the chart
that is saved is fitted on every day given.

Read before using the chart:

  - Part of the gap is by design. The score is the chance of being inside the
    volume at one moment (the closest predicted 5-s step); "entered" is being
    inside at ANY moment in the next 300 s (TEAM_STATUS known issue: score vs
    label). A pair that is close for a while has many chances, so the label
    happens more often than the score says, even for a perfect one-moment score.
  - The chart belongs to these settings: verify/kalman_settings.json, 850 ft,
    low pairs left out (risk/ground.py). With other settings the gap differs
    (Sahil's check: about 1.5x with the older settings), and on another day it
    can be off (on Nov 22, a quiet day with 10 entering pairs, it overstated).
    Refit when the settings change.
  - Above the highest score it was fitted on (x_max), the chart says nothing:
    calibrated() returns NaN there; show "unknown".

Rules, fixed in advance:

  - Isotonic (pool-adjacent-violators) fit of entered on the column, every row
    weighted 1, over rows with a usable outcome (what score() returns).
  - Honest check: pairs are split in two by a hash of the pair; each half is fitted
    on the other half and judged on its own (cross-fitting), so the table is not
    the fit grading itself. Log loss and Brier score before and after.
  - Reliability table: bins of the raw risk at 0.001, 0.01, 0.05, 0.1, 0.2, 0.3,
    0.5, 0.7, 1; rows, entered share, entered share counting each pair once (the
    mean over pairs of each pair's share in the bin), raw mean, calibrated mean.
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
TUNING_DAYS = {"nov19", "nov20"}
LAST_TUNING_S = int(pd.Timestamp("2026-11-21T06:00Z").timestamp())   # end of Nov 20, Central
MIN_TOP_PAIRS = 20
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
    """Flat within a block, straight lines across gaps with no data (as scikit-learn does);
    held at the end values outside the fitted range."""
    return np.interp(r, m[0], m[1])


def calibrated(m, r, x_max):
    """The chart for showing: NaN ("unknown") above the highest score it was fitted on."""
    c = apply(m, np.asarray(r, float))
    return np.where(np.asarray(r, float) > x_max, np.nan, c)


def table(r, y, c, pair):
    """Reliability table rows: rows, entered, share, share with each pair once, raw mean, calibrated mean."""
    b = pd.cut(r, BINS, right=False)
    df = pd.DataFrame({"b": b, "y": y, "r": r, "c": c, "p": pair})
    out = []
    for k, x in df.groupby("b", observed=True):
        per_pair = x.groupby("p").y.mean().mean()
        out.append(f"{str(k):<14}{len(x):>11,}{int(x.y.sum()):>9,}{x.y.mean():>9.3f}{per_pair:>11.3f}"
                   f"{x.r.mean():>10.3f}{x.c.mean():>11.3f}")
    return out


HEADER = f"{'raw risk':<14}{'rows':>11}{'entered':>9}{'share':>9}{'per pair':>11}{'raw mean':>10}{'{}':>11}"


def pool_top(m, r, y, pair, min_pairs=MIN_TOP_PAIRS):
    """Pool the top blocks until the top one holds at least min_pairs distinct pairs, so the high
    end of the chart is not set by a handful of encounters. Stays monotone (a pooled mean lies
    between the blocks it pools, both above the block below)."""
    x, v = m
    starts = x[0::2]
    k = len(starts) - 1
    while k > 0 and len(np.unique(pair[r >= starts[k]])) < min_pairs:
        k -= 1
    top = r >= starts[k]
    x, v = x[:2 * k + 1].copy(), v[:2 * k + 1].copy()
    x = np.r_[x, r[top].max()]
    v = np.r_[v[:-1], np.full(2, y[top].mean())]
    return x, v


def log_loss(p, y):
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return float(-(y * np.log(p) + (1 - y) * np.log(1 - p)).mean())


def load(dirs, column):
    parts = [pd.read_pickle(p) for d in dirs for p in sorted(glob.glob(os.path.join(d, "parts", "*.pkl")))]
    if not parts:
        raise SystemExit("no parts/*.pkl found")
    u = pd.concat(parts, ignore_index=True)[["day", "icao1", "icao2", "t_s", "t_enter_s", "entered", column]]
    if not set(u.day.unique()) <= TUNING_DAYS or u.t_s.max() >= LAST_TUNING_S:
        raise SystemExit("rows from outside Nov 19-20: calibration is fitted on the tuning days only (TEAM_STATUS rule 2)")
    return u


def fit(r, y, pair):
    return pool_top(pav(r, y), r, y, pair)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("work", nargs="+")
    ap.add_argument("--column", default="autopilot")
    ap.add_argument("--holdout", default=None, help="a day to judge with the chart of the other days, not refitted")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    out = a.out or os.path.join(ROOT, "results", f"calibration_{a.column}")
    u = load(a.work, a.column)
    r, y = u[a.column].to_numpy(float), u.entered.to_numpy(float)
    pair = pd.factorize(u.icao1 + "|" + u.icao2)[0]
    days = sorted(u.day.unique())
    lines = []
    if a.holdout:
        if a.holdout not in days or len(days) < 2:
            raise SystemExit(f"--holdout needs {a.holdout} and at least one other day among {days}")
        h = (u.day == a.holdout).to_numpy()
        m = fit(r[~h], y[~h], pair[~h])
        x_max = m[0][-1]
        c = apply(m, r[h])
        over = int((r[h] > x_max).sum())
        lines += [f"CARRY-OVER CHECK: chart fitted on {', '.join(d for d in days if d != a.holdout)} only, "
                  f"applied to {a.holdout} without refitting ({int(h.sum()):,} rows, {int(y[h].sum()):,} entered)",
                  f"log loss {log_loss(r[h], y[h]):.5f} -> {log_loss(c, y[h]):.5f}, "
                  f"Brier {((r[h] - y[h]) ** 2).mean():.6f} -> {((c - y[h]) ** 2).mean():.6f}; "
                  f"{over} rows above the chart's range ({x_max:.3f}) left out of the table",
                  "", HEADER.format("chart"),
                  *table(r[h & (r <= x_max)], y[h & (r <= x_max)], apply(m, r[h & (r <= x_max)]), pair[h & (r <= x_max)]),
                  "", ""]
    half = np.array([zlib.crc32(f"{p}|{q}".encode()) % 2 for p, q in zip(u.icao1, u.icao2)])
    cross = np.zeros(len(u))
    for hh in (0, 1):
        k = half != hh
        cross[half == hh] = apply(fit(r[k], y[k], pair[k]), r[half == hh])
    full = fit(r, y, pair)
    x_max = float(full[0][-1])
    e = u[u.entered.to_numpy()]
    n_entries = len(pd.unique(e.icao1 + "|" + e.icao2 + "|" + ((e.t_s + e.t_enter_s) // 60).astype(str)))
    hi = (r >= 0.05) & (r <= x_max)
    ratio = y[hi].mean() / r[hi].mean()
    spans = "; ".join(f"{d} {pd.to_datetime(u.t_s[u.day == d].min(), unit='s', utc=True):%m-%d %H:%MZ} to "
                      f"{pd.to_datetime(u.t_s[u.day == d].max(), unit='s', utc=True):%m-%d %H:%MZ}" for d in days)
    lines += [f"Isotonic calibration of {a.column} on {', '.join(days)} ({spans}); {len(u):,} prediction rows, "
              f"{int(y.sum()):,} entered",
              "the question answered: of prediction rows (one every 5 s) with this score, how many entered within 300 s?",
              f"effective sample: {n_entries} entries from {len(np.unique(pair[y > 0]))} pairs, not millions of rows",
              f"scores 0.05 to {x_max:.2f}: entered {ratio:.1f} x as often as the score said (biased low); "
              "larger factors below 0.05",
              f"cross-fitted by pair halves: log loss {log_loss(r, y):.5f} -> {log_loss(cross, y):.5f}, "
              f"Brier {((r - y) ** 2).mean():.6f} -> {((cross - y) ** 2).mean():.6f}",
              "", HEADER.format("cross-fit"), *table(r, y, cross, pair),
              "", f"chart (full fit, the JSON): {len(full[0]) // 2} steps; 0.10 -> {apply(full, 0.10):.3f}, "
              f"0.20 -> {apply(full, 0.20):.3f}, 0.30 -> {apply(full, 0.30):.3f}; fitted up to {x_max:.3f}, "
              "unknown above.",
              f"top block pooled to at least {MIN_TOP_PAIRS} pairs. Rank on the raw column: the chart keeps the order "
              "only up to ties.",
              "",
              "Read before using:",
              "- part of the gap is by design: the score is 'inside at one moment', the label 'inside at any moment",
              "  in 300 s', so lingering pairs enter more often than a one-moment score says",
              "- the chart is for these settings only (kalman_settings.json, 850 ft, low pairs left out); refit",
              "  when they change. 'per pair' counts each pair once in a bin: no single pair drives the shares"]
    print("\n".join(lines))
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with open(out + ".txt", "w") as f:
        f.write("\n".join(lines) + "\n")
    with open(out + ".json", "w") as f:
        json.dump({"column": a.column, "days": days, "rows": len(u), "entries": int(n_entries),
                   "settings": "verify/kalman_settings.json, vertical_ft 850, low pairs left out (risk/ground.py)",
                   "x_max": x_max, "above_x_max": "unknown",
                   "x": [float(v) for v in full[0]], "y": [float(v) for v in full[1]]}, f)
    return 0


if __name__ == "__main__":
    sys.exit(main())
