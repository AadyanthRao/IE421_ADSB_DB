#!/usr/bin/env python3
"""The one fair test of the close-approach warnings: recordings nobody has looked at, scored once.

    python3 verify/fresh_test.py choose PLAN --airports FAACIFP18 --types types.csv \\
        --day PARQUET_DIR NAME FROM UNTIL [--day ...]
    python3 verify/fresh_test.py score PLAN

`choose` writes the plan: which days, which settings, which questions, which version
of the code. Do it BEFORE looking at any result of those days; it reads no results.
`score` runs the plan, writes the answers next to it, and refuses to run again, or to
run if the settings or the code changed in between. Data stay on the machine.

PARQUET_DIR comes from tools/run_pipeline.sh RECORDING OUT_DIR --no-db, types.csv from
tools/aircraft_types.py. Choose whole days by date, not by what happened on them.

Questions, the same for every plan (danger: inside 1 NM and 850 ft within 5 minutes):
  1. Is `autopilot` better than `current`?
  2. Is `roads` better than `autopilot`?
  3. Is warning at 850 ft better than at 1,000 ft (`autopilot`)?
Better: fewer of its warnings are false when both catch the same share of the dangers.
Proven only if the whole 95% interval is below zero.
"""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "risk")]
import kalman_compare as kc  # noqa: E402

SETTINGS = os.path.join(HERE, "kalman_settings.json")
QUESTIONS = [("autopilot", "current"), ("roads", "autopilot"), ("autopilot", "autopilot at 1,000 ft")]
USED = [("2026-11-19T15:00Z", "2026-11-24T20:00Z")]  # tuned on or scored before
DANGER_FT = 850.0


def fingerprint() -> str:
    """Of everything that decides a score."""
    h = hashlib.sha256()
    for p in [SETTINGS, *sorted(glob.glob(os.path.join(HERE, "..", "risk", "*.py"))),
              *(os.path.join(HERE, n) for n in ("kalman_compare.py", "forecast_check.py", "fresh_test.py", "pair_cpa.py"))]:
        with open(p, "rb") as f:
            h.update(f.read())
    return h.hexdigest()[:16]


def choose(plan, airports, types, days, rehearsal=False):
    if os.path.exists(plan):
        raise SystemExit(f"{plan} exists: a plan is made once")
    rows = []
    for parquet, name, t0, t1 in days:
        a, b = (pd.Timestamp(t) for t in (t0, t1))
        if a.tzinfo is None or b.tzinfo is None or a >= b:
            raise SystemExit(f"{name}: needs FROM before UNTIL, both ending in Z")
        if not rehearsal and any(a < pd.Timestamp(v) and b > pd.Timestamp(u) for u, v in USED):
            raise SystemExit(f"{name}: overlaps days already used for tuning or scored before")
        if not os.path.exists(os.path.join(parquet, "messages.parquet")):
            raise SystemExit(f"{name}: no tables in {parquet}")
        rows.append([os.path.abspath(parquet), name, t0, t1])
    if len({r[1] for r in rows}) < len(rows):
        raise SystemExit("day names must differ")
    with open(plan, "x") as f:
        json.dump({"days": rows, "airports": os.path.abspath(airports), "types": os.path.abspath(types),
                   "rehearsal": rehearsal, "danger_ft": DANGER_FT, "questions": QUESTIONS, "code": fingerprint()}, f, indent=1)


def question(u, new, old) -> dict:
    t = kc.compare(u, [old, new], main=old).iloc[1]
    before = kc.false_share(u[old].to_numpy(), u.entered.to_numpy(), t.caught)[0]
    verdict = "better" if t.diff_hi < 0 else "worse" if t.diff_lo > 0 else "not proven"
    return {"new": new, "old": old, "false_old": before, "false_new": t.false_share, "difference": t.minus_main,
            "low": t.diff_lo, "high": t.diff_hi, "entries_warned": t.entries_warned, "of": t.of, "verdict": verdict}


def by_size(u, sizes, cut) -> pd.DataFrame:
    a, b = (sizes.reindex(u[c]).fillna("unknown").to_numpy() for c in ("icao1", "icao2"))
    large, heli = (a == "large").astype(int) + (b == "large"), (a == "helicopter") | (b == "helicopter")
    kind = np.select([large == 2, (large == 1) & heli, large == 1, heli],
                     ["two large", "large and helicopter", "large and other", "helicopter and other"], "other")
    pair, warned = kc.fc.pair_codes(u), (u.autopilot >= cut).to_numpy()
    rows = []
    for k in pd.unique(kind):
        m, e = kind == k, u.entered.to_numpy()
        rows.append({"pair": k, "warned_pairs": len(np.unique(pair[m & warned])), "false": 1 - e[m & warned].mean() if (m & warned).any() else np.nan,
                     "pairs_that_got_close": len(np.unique(pair[m & e])), "caught": warned[m & e].mean() if (m & e).any() else np.nan})
    return pd.DataFrame(rows).sort_values("pairs_that_got_close", ascending=False)


def run(plan):
    with open(plan) as f:
        p = json.load(f)
    base = os.path.splitext(plan)[0]
    answer, started = base + "_answers.csv", base + "_scored"
    if os.path.exists(started):
        raise SystemExit(f"already scored (see {answer}): these days are used up")
    if p["code"] != fingerprint():
        raise SystemExit("code or settings changed since the plan was made: go back to them, or plan other days")
    with open(SETTINGS) as f:
        settings = json.load(f)
    work = base + "_work"
    os.makedirs(work, exist_ok=True)
    made = []
    for parquet, name, t0, t1 in p["days"]:     # the slow part; may be interrupted and started again
        job = (parquet, work, name, t0, t1, p["danger_ft"], p["airports"])
        made.append((kc.prepare(job), kc.targets_of(job)))
        print(f"{name}: prepared", flush=True)
    library = kc.load_roads([kc.roads_of(a) for a, _ in made])
    parts = []
    for path, targets in made:
        P, V, T, d = kc.load_day(path, targets)
        s = kc.score(P, V, T, d, library, {**settings, "vertical_ft": p["danger_ft"]})
        s["autopilot at 1,000 ft"] = kc.score(P, V, T, d, library, {**settings, "vertical_ft": 1000.0}).autopilot
        parts.append(s)
    u = pd.concat(parts, ignore_index=True)
    if not u.entered.any():
        raise SystemExit("no close approach on these days: nothing to score")
    open(started, "x").close()                  # from here on the days have been looked at
    t = pd.DataFrame([question(u, *q) for q in p["questions"]])
    t.to_csv(answer, index=False)
    u.to_pickle(base + "_scored.pkl")
    title = "REHEARSAL on used days, proves nothing" if p["rehearsal"] else "Fresh days, scored once"
    print(f"\n{title}: {len(u):,} predictions, {int(t.of[0])} entries, {len(p['days'])} days")
    print(t.round(3).to_string(index=False))
    sizes = pd.read_csv(p["types"]).set_index("icao_hex")["size"]
    cut = kc.compare(u, ["current", "autopilot"], n_boot=1).cut[1]
    table = by_size(u, sizes, cut)
    table.to_csv(base + "_by_size.csv", index=False)
    print("\n`autopilot`, by size of the two aircraft (description only, not a test)")
    print(table.round(3).to_string(index=False))
    return t


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="do", required=True)
    c = sub.add_parser("choose")
    c.add_argument("plan")
    c.add_argument("--airports", required=True)
    c.add_argument("--types", required=True)
    c.add_argument("--day", nargs=4, action="append", required=True, metavar=("PARQUET_DIR", "NAME", "FROM", "UNTIL"))
    c.add_argument("--rehearsal", action="store_true", help="allow used days, to try the command")
    sub.add_parser("score").add_argument("plan")
    a = ap.parse_args()
    if a.do == "choose":
        choose(a.plan, a.airports, a.types, a.day, a.rehearsal)
        print(f"plan written: {a.plan}. Commit or send it to someone before scoring.")
    else:
        run(a.plan)
    return 0


if __name__ == "__main__":
    sys.exit(main())
