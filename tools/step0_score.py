#!/usr/bin/env python3
"""Score a tuning day in chunks (a whole day at once needs more than 8 GB).

    python3 tools/step0_score.py PARQUET_DIR WORK_DIR CIFP_FILE [CHUNK_ROWS] [--day nov19|nov20]

Prepares a tuning window of verify/recheck.py (nov19: 2026-11-19T15:36Z to
2026-11-20T02:00Z, the default; nov20: 2026-11-20T14:00Z to 2026-11-21T02:00Z),
850 ft, low pairs left out by the CIFP airports, with verify/kalman_compare.py,
then runs its score() on the rows of load_day in order, writing
WORK_DIR/parts/NNNN.pkl. Use one WORK_DIR per day. Rerun to continue after an
interruption: finished chunks are kept. Tuning days only.
"""

import gc
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [os.path.join(ROOT, "verify"), os.path.join(ROOT, "risk")]
import kalman_compare as kc  # noqa: E402

WINDOWS = {"nov19": ("2026-11-19T15:36Z", "2026-11-20T02:00Z"), "nov20": ("2026-11-20T14:00Z", "2026-11-21T02:00Z")}
args = sys.argv[1:]
DAY = "nov19"
if "--day" in args:
    k = args.index("--day")
    DAY = args[k + 1]
    del args[k:k + 2]
if DAY not in WINDOWS:
    raise SystemExit(f"--day must be one of {sorted(WINDOWS)} (tuning days only)")
PQ, W, CIFP = args[:3]
CH = int(args[3]) if len(args) > 3 else 50_000
os.makedirs(W, exist_ok=True)
job = (PQ, W, DAY, *WINDOWS[DAY], 850.0, CIFP)
tp, p = kc.targets_of(job), kc.prepare(job)
rp = kc.roads_of(p)
s = json.load(open(os.path.join(ROOT, "verify", "kalman_settings.json")))
s["vertical_ft"] = 850.0
P, V, T, d = kc.load_day(p, tp)
lib = kc.load_roads([rp])
print("rows", len(d), "entered", int(d.entered.sum()), flush=True)
os.makedirs(os.path.join(W, "parts"), exist_ok=True)
for k, lo in enumerate(range(0, len(d), CH)):
    out = os.path.join(W, "parts", f"{k:04d}.pkl")
    if os.path.exists(out):
        continue
    t = time.time()
    u = kc.score(P, V, T, d.iloc[lo:lo + CH].reset_index(drop=True), lib, s)
    u.to_pickle(out + ".tmp")
    os.rename(out + ".tmp", out)
    print(k, len(u), round(time.time() - t, 1), flush=True)
    del u
    gc.collect()
