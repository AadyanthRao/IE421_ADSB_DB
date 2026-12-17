#!/usr/bin/env python3
"""Does the live engine give the same probabilities as the evaluation did?

    python3 verify/live_equality.py PARQUET_DIR WORK_DIR FAACIFP18 FROM UNTIL

Scores one window twice: with kalman_compare.py, which has the whole window at hand, and
with risk/live_engine.py, which gets one report at a time. Compares the pairs looked at
and the `autopilot` probability of each pair at each moment, two ways:

    same reports   the engine gets the reports the evaluation used. Must be equal.
    as live        it gets everything and must find out by itself who sends their own
                   position. The evaluation reads that from the whole recording.

The window must not be one of the test days (Nov 21 to 24).
"""

from __future__ import annotations

import os
import pickle
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, *(os.path.join(os.path.dirname(HERE), d) for d in ("risk", "live"))]
import collision_risk as cr  # noqa: E402
import ground  # noqa: E402
import kalman  # noqa: E402
import kalman_compare as kc  # noqa: E402
import live_engine  # noqa: E402
import live_warnings as lw  # noqa: E402

KEY = ["t_s", "icao1", "icao2"]


def batch(P, V, targets, ev, vertical_ft=850.0) -> pd.DataFrame:
    """The `autopilot` column of kalman_compare.score for the predictions `ev`."""
    own = live_engine.load_settings()
    trust = {k: own.pop(k) for k in ("follow_alt", "follow_head", "hold_fpm")}
    s = kalman.Settings(**own)
    keys, i, j = kc.aircraft_moments(ev)
    st, age = kc.grid_states(P, V, keys, s)
    risk = kc.pair_risk_with_plans(st, age, i, j, s, kc.grid_plans(targets, keys, st), **trust, vertical_ft=vertical_ft)
    return ev[KEY].assign(batch=risk)


def live(stream, airports, until_s, vertical_ft=850.0) -> pd.DataFrame:
    engine, out = live_engine.Engine(live_engine.load_settings(), airports, vertical_ft), []

    def look(moment):
        r = engine.evaluate(moment)
        out.append(pd.DataFrame({"t_s": moment // kc.NS, "icao1": r["icao1"], "icao2": r["icao2"], "live": r["probability"]}))
    for t, kind, icao, again, v in stream:
        for moment in engine.moments_before(t):
            look(moment)
        lw.give(engine, kind, t, icao, again, v)
    if engine.next <= until_s * kc.NS:      # the last moment has no later report to set it off
        look(engine.next)
    d = pd.concat(out, ignore_index=True)
    for c in ("icao1", "icao2"):
        d[c] = d[c].map("{:06X}".format)
    return d


def compare(b: pd.DataFrame, e: pd.DataFrame, name: str, threshold=0.10) -> pd.DataFrame:
    d = b.merge(e, on=KEY, how="outer", indicator="where")
    both = d[d["where"] == "both"]
    gap = (both.batch - both.live).abs()
    p = d[["batch", "live"]].fillna(0.0)
    print(f"{name}: {len(b):,} predictions by the evaluation, {len(e):,} live, {len(both):,} in both. Largest difference "
          f"{gap.max():.2g}, {int((gap > 1e-6).sum())} above 1e-6. Only in the evaluation {int((d['where'] == 'left_only').sum())}, "
          f"only live {int((d['where'] == 'right_only').sum())}. At {threshold:.0%}: {int((p.batch >= threshold).sum())} and "
          f"{int((p.live >= threshold).sum())} warned, {int(((p.batch >= threshold) != (p.live >= threshold)).sum())} differ")
    return d[(d["where"] != "both") | ((d.batch - d.live).abs() > 1e-6)]


def main() -> int:
    if len(sys.argv) != 6:
        raise SystemExit(__doc__)
    parquet, work, cifp, t0, t1 = sys.argv[1:]
    if pd.Timestamp(t1) > pd.Timestamp("2026-11-21T14:00Z"):
        raise SystemExit("the test days are not for this")
    os.makedirs(work, exist_ok=True)
    job = (parquet, work, "window", t0, t1, 850.0, cifp)
    with open(kc.prepare(job), "rb") as f:
        P, V, ev = pickle.load(f)           # our own files
    with open(kc.targets_of(job), "rb") as f:
        targets = pickle.load(f)
    ev["t_s"] = ev.t_s.astype("int64")
    b, airports, until = batch(P, V, targets, ev), ground.read_airports(cifp), int(ev.t_s.max())
    own = cr.df17_position_senders(parquet)
    same = (r for r in lw.reports(parquet, t0, t1) if not (r[3] and r[2] in own))
    one = compare(b, live(same, airports, until), "same reports")
    two = compare(b, live(lw.reports(parquet, t0, t1), airports, until), "as live")
    one.to_csv(os.path.join(work, "differences_same_reports.csv"), index=False)
    two.to_csv(os.path.join(work, "differences_as_live.csv"), index=False)
    late = {f"{k:06X}" for k in own}        # send their own position at some time in the recording
    other = two[~(two.icao1.isin(late) | two.icao2.isin(late))]
    print(f"as live: {len(two)} rows differ, {np.unique(two[['icao1', 'icao2']]).size} aircraft; {len(other)} of them "
          f"without any aircraft that sends its own position")
    return 0


if __name__ == "__main__":
    sys.exit(main())
