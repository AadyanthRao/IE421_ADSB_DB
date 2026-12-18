#!/usr/bin/env python3
"""Step 0 of the fair-test plan: what are autopilot's false alarms on Nov 19?

Nov 19 is a tuning day (TEAM_STATUS.md). Nothing here reads December.

    python3 tools/step0_breakdown.py PARQUET_DIR WORK_DIR CIFP_FILE [--out results/step0_nov19.txt]

(the same argument order as tools/step0_score.py)

WORK_DIR holds what verify/kalman_compare.py makes for the day "nov19"
(2026-11-19T15:36Z to 2026-11-20T02:00Z, 850 ft, CIFP airports): nov19.pkl,
nov19.targets, and the scored rows in parts/*.pkl (kalman_compare.score on the
rows of load_day, in order, in chunks; see docs/step0.md).

Rules, from the debate verdict (Dec 18). Set before counting, except the "final"
label and the check 1 tie rule, adjusted after review (docs/step0.md):

  1. Operating point: autopilot >= 0.10, the threshold fresh_test uses for it.
     A false alarm is an alarm row whose own outcome is "did not enter within 300 s"
     (the same pair may enter at another time; such clusters are counted separately).
  2. Clusters: a pair's false-alarm rows less than 300 s apart are one episode;
     episodes that share an aircraft and overlap in time (within 300 s) are one
     cluster. Each cluster is labelled at its highest-risk row.
  3. Labels from tools/pair_classes.py, first true label under PRIORITY and under
     PRIORITY_ALT; multi-label counts beside them.
  4. Gate (i): the geometry (landing-lane) rule goes forward only if "final" is the
     largest class under BOTH orders, with at least 25% of clusters and at least 30.
  5. Otherwise swept-volume S (rho = 0.1) is checked on Nov 19:
       L = -sum_t w_t log(1 - p_t), w = 1 at autopilot's own step, rho elsewhere,
       steps with far < 60 only, float64; S = -expm1(-L), mixed over the two
       futures with autopilot's own weights.
     Check 1: terciles of predicted lingering (5-s steps with predicted distance
     < 1.5 NM, in the future with the larger weight: "follow the settings" when
     w >= 0.5, else "go on as now") among rows with autopilot > 0.002; slope of
     entered on autopilot per tercile; the 500-resample (seed 5, whole pairs)
     interval of top minus bottom excludes 0.
     Ties: the debate did not say what happens when a tercile cut is tied. Decided
     after seeing the data, so stated openly: undefined terciles count as FAIL, and
     the report shows every reasonable tie-break beside it so the team can judge.
     Check 2: rank correlation of S with autopilot over the top 1% of either < 0.95.
     Check 3: S's false-alarm share at autopilot's catch is not worse (effect >= 0).
     Ties of S at its cut over 1% of alarms: S is not evaluable.
  6. Otherwise the slot stays empty.

The report holds counts and shares only: no positions, no aircraft addresses.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import time

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, os.path.join(ROOT, "verify"), os.path.join(ROOT, "risk")]
import pair_classes as pcl  # noqa: E402

THRESHOLD, MERGE_S, RHO, LINGER_NM = 0.10, 300, 0.1, 1.5
GATE_SHARE, GATE_N = 0.25, 30


def load(work):
    import kalman_compare as kc
    P, V, T, d = kc.load_day(os.path.join(work, "nov19.pkl"), os.path.join(work, "nov19.targets"))
    parts = sorted(glob.glob(os.path.join(work, "parts", "*.pkl")))
    u = pd.concat([pd.read_pickle(p) for p in parts], ignore_index=True)
    if len(u) != len(d) or not (u.t_s.to_numpy() == d.t_s.to_numpy()).all() or not (u.icao1.to_numpy() == d.icao1.to_numpy()).all():
        raise SystemExit(f"scored parts ({len(u)} rows) do not line up with the day ({len(d)} rows)")
    u["min_range_nm"], u["dz_at_min_ft"] = d.min_range_nm.to_numpy(), d.dz_at_min_ft.to_numpy()
    return P, V, T, d, u


def clusters(fa: pd.DataFrame) -> np.ndarray:
    """Cluster number of each false-alarm row (rule 2)."""
    fa = fa.sort_values(["icao1", "icao2", "t_s"])
    new = (fa.t_s.diff() >= MERGE_S) | (fa.icao1 != fa.icao1.shift()) | (fa.icao2 != fa.icao2.shift())
    ep = new.cumsum().to_numpy() - 1
    span = pd.DataFrame({"ep": ep, "a": fa.icao1.to_numpy(), "b": fa.icao2.to_numpy(), "t": fa.t_s.to_numpy()}) \
        .groupby("ep").agg(a=("a", "first"), b=("b", "first"), t0=("t", "min"), t1=("t", "max"))
    parent = np.arange(len(span))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    by_ac = pd.concat([span[["a", "t0", "t1"]].rename(columns={"a": "ac"}), span[["b", "t0", "t1"]].rename(columns={"b": "ac"})])
    for _, g in by_ac.sort_values("t0").groupby("ac"):
        idx, t0, t1 = g.index.to_numpy(), g.t0.to_numpy(), g.t1.to_numpy()
        end = t1[0]
        for k in range(1, len(idx)):
            if t0[k] <= end + MERGE_S:
                parent[find(idx[k])] = find(idx[k - 1])
            end = max(end, t1[k]) if t0[k] <= end + MERGE_S else t1[k]
    root = np.array([find(x) for x in range(len(span))])
    out = pd.Series(pd.factorize(root[ep])[0], index=fa.index)
    return out.sort_index().to_numpy()


def swept(P, V, T, rows, settings, vertical_ft=850.0, rho=RHO, chunk=50_000):
    """S and predicted lingering (rule 5) for `rows`, with autopilot's own settings and futures."""
    import autopilot
    import kalman
    import kalman_compare as kc
    from pair_risk import TAU, plan_trust, volume_probability
    own = dict(settings["autopilot"])
    trust = {k: own.pop(k) for k in ("follow_alt", "follow_head", "hold_fpm")}
    s = kalman.Settings(**own)
    S, linger = np.zeros(len(rows)), np.zeros(len(rows), np.int64)
    for c in range(0, len(rows), chunk):
        part = rows.iloc[c:c + chunk].reset_index(drop=True)
        keys, i, j = kc.aircraft_moments(part)
        st, age = kc.grid_states(P, V, keys, s)
        plans = kc.grid_plans(T, keys, st)
        w = plan_trust(plans, i, j, trust["follow_alt"], trust["follow_head"])
        has = (plans[i, 0] > 0) | (plans[j, 0] > 0) | ~np.isnan(plans[i, 2]) | ~np.isnan(plans[j, 2])
        w = np.where(has, w, 0.0)
        go_on = kalman.ahead(st[:, None, :], age[:, None] + TAU[None, :], s)
        follow = autopilot.ahead(st[:, None, :], plans[:, None, :], age[:, None] + TAU[None, :], s, trust["hold_fpm"])
        lat, lon = st[:, 0], st[:, 1]
        res = []
        for tab in (follow, go_on):
            north = ((lat[j] - lat[i]) * 60)[:, None] + tab["north"][j] - tab["north"][i]
            east = ((lon[j] - lon[i]) * 60 * np.cos(np.radians((lat[i] + lat[j]) / 2)))[:, None] + tab["east"][j] - tab["east"][i]
            d, dz = np.hypot(north, east), np.abs(tab["alt_ft"][j] - tab["alt_ft"][i])
            vh, vv = tab["var_h"][i] + tab["var_h"][j], tab["var_v"][i] + tab["var_v"][j]
            far = np.maximum(d - 1.0, 0) ** 2 / vh + np.maximum(dz - vertical_ft, 0) ** 2 / vv
            k = (far + 1e-6 * d).argmin(axis=1)
            p = np.zeros(far.shape)
            m = far < 60
            p[m] = volume_probability(d[m], dz[m], vh[m], vv[m], vertical_ft=vertical_ft)
            wt = np.full(far.shape, rho)
            wt[np.arange(len(k)), k] = 1.0
            L = -(wt * np.log1p(-np.minimum(p, 1 - 1e-15))).sum(axis=1)
            res.append((-np.expm1(-L), (d < LINGER_NM).sum(axis=1)))
        (sf, lf), (sg, lg) = res
        S[c:c + len(part)] = np.nan_to_num(w * sf + (1 - w) * sg)
        linger[c:c + len(part)] = np.where(w >= 0.5, lf, lg)
    return S, linger


def slope(x, y, wt):
    xm = (wt * x).sum() / wt.sum()
    ym = (wt * y).sum() / wt.sum()
    v = (wt * (x - xm) ** 2).sum()
    return (wt * (x - xm) * (y - ym)).sum() / v if v > 0 else np.nan


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("parquet")
    ap.add_argument("work")
    ap.add_argument("cifp")
    ap.add_argument("--out", default=os.path.join(ROOT, "results", "step0_nov19.txt"))
    a = ap.parse_args()
    import ground
    import kalman_compare as kc
    from forecast_check import pair_codes
    lines = []

    def say(x=""):
        print(x, flush=True)
        lines.append(x)

    P, V, T, d, u = load(a.work)
    risk = u.autopilot.to_numpy()
    alarm = risk >= THRESHOLD
    fa = u[alarm & ~u.entered.to_numpy()].copy()
    say("Step 0: autopilot's false alarms on Nov 19 (tuning day), 2026-11-19T15:36Z to 2026-11-20T02:00Z")
    say(f"volume 1 NM / 850 ft, low pairs left out by risk/ground.py; operating point autopilot >= {THRESHOLD}")
    say(f"rows {len(u):,}; entered {int(u.entered.sum()):,} in {len(np.unique(kc.fc.entry_ids(u, 300.0).dropna()))} entries; "
        f"alarms {int(alarm.sum()):,}; false {len(fa):,} ({len(fa) / max(alarm.sum(), 1):.1%})")
    say(f"rows tied exactly at the threshold: {int((risk == THRESHOLD).sum())}")
    fa["cluster"] = clusters(fa)
    rep = fa.loc[fa.groupby("cluster").autopilot.idxmax()].sort_values("cluster").reset_index(drop=True)
    n = len(rep)
    say(f"false-alarm clusters: {n} (pair episodes {MERGE_S} s apart, joined when they share an aircraft and overlap)")
    ent = u[u.entered.to_numpy()]
    enter_at = (ent.t_s + ent.t_enter_s).groupby([ent.icao1, ent.icao2]).apply(lambda x: np.sort(x.to_numpy()))
    def early(row):
        t = enter_at.get((row.icao1, row.icao2))
        return t is not None and bool(((t > row.t_s) & (t <= row.t_s + 900)).any())
    fa_early = fa.groupby("cluster").apply(lambda g: any(early(r) for r in g.itertuples()))
    entered_some_time = fa.groupby("cluster").apply(lambda g: any((r.icao1, r.icao2) in enter_at.index for r in g.itertuples()))
    say(f"  of these, {int(entered_some_time.sum())} hold a pair that entered at another time on Nov 19; "
        f"{int(fa_early.sum())} enter within 900 s after the alarm (early warnings rather than nuisance alarms)")
    ac = pq.read_table(os.path.join(a.parquet, "aircraft.parquet"), columns=["icao_hex", "callsign", "category"]).to_pandas()
    routes = pd.read_csv(os.path.join(ROOT, "results", "routes.csv"))
    airports = pd.read_csv(os.path.join(ROOT, "results", "airports.csv"))
    lab = pcl.label(rep, P, V, T, ac, routes, airports, ground.read_airports(a.cifp))
    first = {name: pcl.first_class(lab, order) for name, order in (("main", pcl.PRIORITY), ("alt", pcl.PRIORITY_ALT))}
    say("")
    say(f"{'class':<14}{'any':>7}{'first (main order)':>22}{'first (alt order)':>21}")
    for c in [*pcl.PRIORITY, "other"]:
        anyc = int(lab[c].sum()) if c in lab else int((first['main'] == 'other').sum())
        say(f"{c:<14}{anyc:>7}{(first['main'] == c).sum():>14} ({(first['main'] == c).mean():5.1%}){(first['alt'] == c).sum():>13} ({(first['alt'] == c).mean():5.1%})")
    say(f"strata: airline in pair {int(lab.airline.sum())}, GA-GA {int(lab.ga_ga.sum())}, no label at all {int((~lab[pcl.PRIORITY].any(axis=1)).sum())}")
    say("main order: " + " > ".join(pcl.PRIORITY))
    say("alt order:  " + " > ".join(pcl.PRIORITY_ALT))

    top = {k: v.value_counts() for k, v in first.items()}
    def largest(v):
        v = v[v.index != "other"]
        return sorted(v.index[v == v.max()]) if len(v) else []
    win = {k: largest(v) for k, v in top.items()}
    share = (first["main"] == "final").mean()
    passed = win["main"] == ["final"] and win["alt"] == ["final"] and share >= GATE_SHARE and (first["main"] == "final").sum() >= GATE_N \
        and (first["alt"] == "final").mean() >= GATE_SHARE and (first["alt"] == "final").sum() >= GATE_N
    say("")
    say(f"largest class: {' = '.join(win['main'])} (main order), {' = '.join(win['alt'])} (alt order)")
    say(f"GATE (i), geometry rule: final must be largest under both orders, >= {GATE_SHARE:.0%} and >= {GATE_N} clusters: "
        f"{'PASS' if passed else 'FAIL'} (final {(first['main'] == 'final').sum()} / {(first['alt'] == 'final').sum()} of {n})")
    result = {"clusters": n, "gate_i": bool(passed), "branch": "geometry" if passed else None}
    if not passed:
        say("")
        say(f"swept-volume S (rho = {RHO}) on Nov 19")
        settings = json.load(open(os.path.join(ROOT, "verify", "kalman_settings.json")))
        cand = np.flatnonzero((risk > 1e-12) | u.entered.to_numpy())
        t0 = time.time()
        cache = os.path.join(a.work, f"swept_rho{RHO}.npz")
        stamp = json.dumps([len(cand), int(cand.sum()), RHO, LINGER_NM, settings], sort_keys=True)
        fresh = True
        if os.path.exists(cache):
            z = np.load(cache)
            if "stamp" in z and str(z["stamp"]) == stamp:
                S_c, lin_c, fresh = z["S"], z["linger"], False
        if fresh:
            S_c, lin_c = swept(P, V, T, u.iloc[cand], settings)
            np.savez(cache, S=S_c, linger=lin_c, stamp=stamp)
        S, linger = np.zeros(len(u)), np.zeros(len(u), np.int64)
        S[cand], linger[cand] = S_c, lin_c
        how = f"computed in {time.time() - t0:.0f} s" if fresh else "from the cache, made with the same rows and settings"
        say(f"  S on {len(cand):,} rows with any risk or an entry ({how}); the rest have S = 0")
        u["S"] = S
        y = u.entered.to_numpy().astype(float)
        code = pair_codes(u)
        k = code.max() + 1
        m = risk > 0.002
        vals, cnt = np.unique(linger[m], return_counts=True)
        say("  predicted lingering (steps < 1.5 NM) among rows with risk > 0.002: "
            + ", ".join(f"{v}: {c:,}" for v, c in list(zip(vals, cnt))[:8]) + (" ..." if len(vals) > 8 else ""))
        def tercile_test(sub, label, split_tie=False, by_rank=False):
            if by_rank:  # ties broken by row order
                idx = np.flatnonzero(sub)
                rank = np.empty(len(idx))
                rank[np.argsort(linger[idx], kind="stable")] = np.arange(len(idx))
                lo, hi = np.zeros(len(u), bool), np.zeros(len(u), bool)
                lo[idx[rank < len(idx) / 3]], hi[idx[rank >= 2 * len(idx) / 3]] = True, True
                q = (np.nan, np.nan)
            else:
                q = np.quantile(linger[sub], [1 / 3, 2 / 3])
                if q[0] == q[1] and not split_tie:
                    say(f"  check 1{label}: tercile cuts tie at {q[0]:.0f} steps (over a third of rows share one value); "
                        "terciles are not defined: FAIL")
                    return False
                lo, hi = sub & (linger <= q[0]), sub & (linger > q[1])
            diff0 = slope(risk[hi], y[hi], np.ones(hi.sum())) - slope(risk[lo], y[lo], np.ones(lo.sum()))
            rng = np.random.default_rng(5)
            boot = []
            for _ in range(500):
                wts = np.bincount(rng.integers(0, k, k), minlength=k)[code].astype(float)
                boot.append(slope(risk[hi], y[hi], wts[hi]) - slope(risk[lo], y[lo], wts[lo]))
            blo, bhi = np.nanpercentile(boot, [2.5, 97.5])
            ok = bool((blo > 0) or (bhi < 0))
            say(f"  check 1{label}: cuts {q[0]:.0f}, {q[1]:.0f} steps ({lo.sum():,} / {hi.sum():,} rows); slope of entered "
                f"on autopilot, top - bottom {diff0:+.3f} [{blo:+.3f}, {bhi:+.3f}]: {'PASS' if ok else 'FAIL'}")
            return ok
        c1 = tercile_test(m, ", as frozen")
        say("  check 1 tie-breaks (NOT frozen; shown so the FAIL above is not a technicality):")
        tercile_test(m, "  a. split at the tied value (0 vs > 0), risk > 0.002", split_tie=True)
        tercile_test(risk > 0, "  b. split at the tied value, any risk", split_tie=True)
        tercile_test(m, "  c. rank terciles, ties broken by row order", by_rank=True)
        tercile_test(m & (linger > 0), "  d. rows with lingering > 0 only")
        n_top = max(int(0.01 * len(u)), 1)
        top_rows = np.union1d(np.argsort(-S)[:n_top], np.argsort(-risk)[:n_top])
        rho_s = pd.Series(S[top_rows]).rank().corr(pd.Series(risk[top_rows]).rank())
        c2 = rho_s < 0.95
        say(f"  check 2, top-1% rank correlation with autopilot: {rho_s:.3f} (< 0.95: {'PASS' if c2 else 'FAIL'})")
        cmp = kc.compare(u, ["autopilot", "S"], main="autopilot", threshold=THRESHOLD)
        eff = -float(cmp.minus_main[1])
        cut = float(cmp.cut[1])
        ties = int((S == cut).sum())
        evaluable = ties <= 0.01 * max(int(cmp.alarms[1]), 1)
        c3 = eff >= 0
        say(f"  check 3, effect at autopilot's catch: false share {cmp.false_share[0]:.1%} -> {cmp.false_share[1]:.1%} "
            f"(cut {eff * 100:+.1f} points, interval of S - autopilot [{cmp.diff_lo[1] * 100:+.1f}, {cmp.diff_hi[1] * 100:+.1f}]): "
            f"{'PASS' if c3 else 'FAIL'}")
        say(f"  ties of S at its cut: {ties} of {int(cmp.alarms[1])} alarms ({'evaluable' if evaluable else 'NOT evaluable'})")
        ok = c1 and c2 and c3 and evaluable
        result.update(S_check1=bool(c1), S_check2=bool(c2), S_check3=bool(c3), S_evaluable=bool(evaluable),
                      branch="swept-volume S" if ok else "empty")
    say("")
    say(f"BRANCH: {result['branch'] or 'empty'}  (to be written into the plan with a timestamp before Nov 20 is scored)")
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    with open(a.out, "w") as f:
        f.write("\n".join(lines) + "\n")
    with open(os.path.splitext(a.out)[0] + ".json", "w") as f:
        json.dump(result, f, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
