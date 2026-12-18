#!/usr/bin/env python3
"""Score Nov 19 for Step 0 in chunks (the whole day at once needs more than 8 GB).

    python3 tools/step0_score.py PARQUET_DIR WORK_DIR CIFP_FILE [CHUNK_ROWS]

Prepares the tuning window nov19 (2026-11-19T15:36Z to 2026-11-20T02:00Z, 850 ft,
low pairs left out by the CIFP airports) with verify/kalman_compare.py, then runs
its score() on the rows of load_day in order, writing WORK_DIR/parts/NNNN.pkl.
Rerun to continue after an interruption: finished chunks are kept. Nov 19 only.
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

PQ, W, CIFP = sys.argv[1:4]
CH = int(sys.argv[4]) if len(sys.argv) > 4 else 50_000
os.makedirs(W, exist_ok=True)
job = (PQ, W, "nov19", "2026-11-19T15:36Z", "2026-11-20T02:00Z", 850.0, CIFP)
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
