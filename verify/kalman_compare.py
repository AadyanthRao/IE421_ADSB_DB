#!/usr/bin/env python3
"""Does a Kalman filter predict close approaches better than the current ranking model?

Every version scores the SAME predictions (same pairs, same moments, taken from
forecast_check.py) and is checked against the same outcomes:

    current     risk/collision_risk.py as it is: latest report, straight line
    retuned     the same, with its four error sizes tuned on the tuning days.
                Without this a gain from tuning could pass for a gain from filtering
    kalman      Kalman filter, straight-line prediction, one error growth for all
    kalman+     the same, but it finishes the present turn and climb gradually,
                and recently manoeuvring aircraft get a faster growing error
    autopilot   kalman+, and aircraft follow the altitude and heading selected on
                their autopilot, which they broadcast (risk/autopilot.py)
    roads       autopilot, and aircraft tend to go where earlier ones went from
                the same place (risk/roads.py)

MAIN SCORE, fixed before any test day was looked at: the share of alarms that
are false when each version is set to catch as many of the entries (samples
that entered the volume) as `current` does at a 10% threshold. Intervals
resample whole pairs of aircraft, the same resample for every version.

    python3 verify/kalman_compare.py PARQUET_DIR WORK_DIR \\
        --day nov21 2026-11-21T14:00Z 2026-11-22T02:00Z --day nov22 ...

The slow part (predictions and outcomes of a day) is kept in WORK_DIR and used
again. Settings come from kalman_settings.json, tuned on Nov 19 and 20.
"""

from __future__ import annotations

import argparse
import json
import os
import pickle
import sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "risk")]
import autopilot  # noqa: E402
import ground  # noqa: E402
import roads  # noqa: E402
import forecast_check as fc  # noqa: E402
import kalman  # noqa: E402

NS = 1_000_000_000
VERSIONS = ["current", "retuned", "kalman", "kalman+", "autopilot", "roads"]
TAU = np.arange(0, 301, 5.0)  # seconds ahead at which a pair is examined
CURRENT = dict(sigma_pos_nm=0.05, sigma_vel_kt=15.0, sigma_alt_ft=50.0, sigma_vrate_fpm=400.0)


def grid_states(pos, vel, keys: pd.DataFrame, s: kalman.Settings):
    """Filtered state of each (icao, t_s) in `keys` from reports up to then, and its age in seconds."""
    st, age = np.full((len(keys), len(kalman.COLS)), np.nan), np.full(len(keys), np.nan)
    t_all = keys.t_s.to_numpy()
    for ic, row in keys.groupby("icao").indices.items():
        tp, p = pos[ic]
        tv, v = vel.get(ic, (np.zeros(0, np.int64), np.zeros((0, 3))))
        zero = tp[0]
        T, S = kalman.run((tp - zero) / NS, p, (tv - zero) / NS, v, s)
        g = (t_all[row] * NS - zero) / NS
        k = np.searchsorted(T, g + 1e-9, side="right") - 1
        ok = k >= 0
        st[row[ok]], age[row[ok]] = S[k[ok]], g[ok] - T[k[ok]]
    return st, age


def aircraft_moments(ev: pd.DataFrame):
    """The distinct (icao, t_s) behind the predictions, and each prediction's two rows in that list."""
    both = pd.concat([ev[["icao1", "t_s"]].set_axis(["icao", "t_s"], axis=1),
                      ev[["icao2", "t_s"]].set_axis(["icao", "t_s"], axis=1)], ignore_index=True)
    code, _ = pd.factorize(pd.MultiIndex.from_frame(both))
    keys = both.loc[~pd.Series(code).duplicated()].reset_index(drop=True)
    return keys, code[:len(ev)], code[len(ev):]


def volume_probability(d, dz, var_h, var_v, radius_nm=1.0, vertical_ft=1000.0):
    sh, sv = np.sqrt(var_h), np.sqrt(var_v)
    return fc.p_within(d, radius_nm, sh) * (fc.normal_cdf((vertical_ft - dz) / sv) - fc.normal_cdf((-vertical_ft - dz) / sv))


def pair_risk(st, age, i, j, s: kalman.Settings, chunk: int = 100_000, table=None,
              vertical_ft: float = 1000.0) -> np.ndarray:
    """Probability that each pair (rows i, j of `st`) is inside the volume at its most dangerous
    moment in the next 300 s: the one where the volume is fewest sigmas away."""
    a = table if table is not None else kalman.ahead(st[:, None, :], age[:, None] + TAU[None, :], s)
    tab = {k: v.astype(np.float32) for k, v in a.items()}
    lat, lon = st[:, 0], st[:, 1]
    out = np.zeros(len(i))
    for c in range(0, len(i), chunk):
        a, b = i[c:c + chunk], j[c:c + chunk]
        north = ((lat[b] - lat[a]) * 60)[:, None] + tab["north"][b] - tab["north"][a]
        east = ((lon[b] - lon[a]) * 60 * np.cos(np.radians((lat[a] + lat[b]) / 2)))[:, None] + tab["east"][b] - tab["east"][a]
        d, dz = np.hypot(north, east), np.abs(tab["alt_ft"][b] - tab["alt_ft"][a])
        vh, vv = tab["var_h"][a] + tab["var_h"][b], tab["var_v"][a] + tab["var_v"][b]
        far = np.maximum(d - 1.0, 0) ** 2 / vh + np.maximum(dz - vertical_ft, 0) ** 2 / vv
        k = (far + 1e-6 * d).argmin(axis=1)
        n = np.arange(len(a))
        m = far[n, k] < 60  # beyond ~8 sigma the probability is nil
        r = np.zeros(len(a))
        if m.any():
            r[m] = volume_probability(d[n, k][m].astype(float), dz[n, k][m].astype(float), vh[n, k][m], vv[n, k][m],
                                      vertical_ft=vertical_ft)
        out[c:c + chunk] = r
    return out


def grid_plans(targets, keys: pd.DataFrame, st):
    """What the autopilot settings say at each (icao, t_s). `targets`: {icao: (times, settings)}."""
    out = np.column_stack([np.zeros(len(keys)), np.full((len(keys), 2), np.nan)])
    t_all = keys.t_s.to_numpy()
    for ic, row in keys.groupby("icao").indices.items():
        if ic in targets:
            out[row] = autopilot.plan(*targets[ic], t_all[row] * NS, st[row])
    return out


def plan_trust(plans, i, j, follow_alt, follow_head):
    trust = np.where(plans[:, 0] > 0, follow_alt, 1.0) * np.where(np.isnan(plans[:, 2]), 1.0, follow_head)
    return trust[i] * trust[j]


def pair_risk_with_plans(st, age, i, j, s: kalman.Settings, plans, follow_alt, follow_head, hold_fpm,
                         vertical_ft: float = 1000.0) -> np.ndarray:
    """Two possible futures, weighted: both aircraft follow their settings, or they go on as they are.
    follow_alt, follow_head: how far each kind of setting is trusted."""
    w = plan_trust(plans, i, j, follow_alt, follow_head)
    out = pair_risk(st, age, i, j, s, vertical_ft=vertical_ft)
    has = np.flatnonzero((plans[i, 0] > 0) | (plans[j, 0] > 0) | ~np.isnan(plans[i, 2]) | ~np.isnan(plans[j, 2]))
    tab = autopilot.ahead(st[:, None, :], plans[:, None, :], age[:, None] + TAU[None, :], s, hold_fpm)
    out[has] = w[has] * pair_risk(st, age, i[has], j[has], s, table=tab, vertical_ft=vertical_ft) + (1 - w[has]) * out[has]
    return out


def grid_roads(lib, keys: pd.DataFrame, st, age):
    """Where earlier aircraft went from where each (icao, t_s) is now."""
    c = {name: st[:, n] for n, name in enumerate(kalman.COLS)}
    rows = roads.find(lib, keys.t_s.to_numpy(), c["lat"], c["lon"], c["alt"], c["vn"], c["ve"])
    has = np.flatnonzero(rows[:, 0] >= 0)
    speed, t = np.hypot(c["vn"], c["ve"]), age[:, None] + TAU[None, :]
    out = {k: np.zeros(t.shape, np.float32) for k in ("north", "east", "climb", "var_h", "var_v")}
    out["n"] = np.zeros(len(st), int)
    for b in range(0, len(has), 10_000):
        q = has[b:b + 10_000]
        for k, v in roads.paths(lib, rows[q], speed[q], t[q]).items():
            out[k][q] = v
    return out


def pair_risk_with_roads(st, age, i, j, s: kalman.Settings, plans, road, without, hold_fpm, follow_road,
                         vertical_ft: float = 1000.0, **error):
    """A third possible future next to those of pair_risk_with_plans, whose result is `without`:
    both aircraft keep to the road where one is known. follow_road: how far a road is trusted."""
    t = age[:, None] + TAU[None, :]
    tab = roads.fuse(autopilot.ahead(st[:, None, :], plans[:, None, :], t, s, hold_fpm), road,
                     st[:, kalman.COLS.index("alt")], t, **error)
    trust = np.where(road["n"] > 0, follow_road, 1.0)
    has = np.flatnonzero((road["n"][i] > 0) | (road["n"][j] > 0))
    w = (trust[i] * trust[j])[has]
    out = without.copy()
    out[has] = w * pair_risk(st, age, i[has], j[has], s, table=tab, vertical_ft=vertical_ft) + (1 - w) * without[has]
    return out


def current_risk(ev: pd.DataFrame, sizes: dict, vertical_ft: float = 1000.0) -> np.ndarray:
    o = fc.build_parser().parse_args(["x", "-o", "x"])
    o.vertical_ft = vertical_ft
    for k, v in sizes.items():
        setattr(o, k, v)
    return fc.risk_probability(ev.d_cpa_nm.to_numpy(), ev.dz_cpa_ft.to_numpy(), ev.t_cpa_s.to_numpy(), ev.age_s.to_numpy(), o)


# --- scores ----------------------------------------------------------------

def log_loss(risk, entered) -> float:
    p = np.clip(risk, 1e-5, 1 - 1e-5)
    return float(-np.where(entered, np.log(p), np.log(1 - p)).mean())


def false_share(risk, entered, catch: float, w=None):
    """(share of alarms that are false, threshold) at the threshold that catches `catch` of the entries."""
    w = np.ones(len(risk)) if w is None else w
    order = np.argsort(-risk, kind="stable")
    r, yes, ww = risk[order], (w * entered)[order], w[order]
    hit, all_ = np.cumsum(yes), np.cumsum(ww)
    k = min(np.searchsorted(hit, catch * hit[-1] - 1e-9), len(r) - 1)
    k = np.searchsorted(-r, -r[k], side="right") - 1  # everything tied with the threshold alarms too
    return 1 - hit[k] / all_[k], r[k]


def compare(d: pd.DataFrame, names, main="current", threshold=0.10, n_boot=500, seed=5):
    """One row per version. `d`: predictions with a usable outcome, one risk column per name."""
    entered = d.entered.to_numpy()
    code = fc.pair_codes(d)
    event = fc.entry_ids(d, 300.0).to_numpy()
    catch = float((d[main].to_numpy()[entered] >= threshold).mean())
    risks = {n: d[n].to_numpy() for n in names}
    # only predictions some version puts anywhere near its threshold can matter for the main score
    rng, k = np.random.default_rng(seed), code.max() + 1
    boot = {n: [] for n in names}
    cand = entered | np.any([r > 0.002 for r in risks.values()], axis=0)
    for _ in range(n_boot):
        w = np.bincount(rng.integers(0, k, k), minlength=k)[code[cand]].astype(float)
        e = entered[cand]
        c = (w * e * (risks[main][cand] >= threshold)).sum() / max((w * e).sum(), 1)
        for n in names:
            boot[n].append(false_share(risks[n][cand], e, c, w)[0])
    rows = []
    for n in names:
        fs, cut = false_share(risks[n], entered, catch)
        alarm = risks[n] >= cut
        hit = alarm & entered
        lead = pd.Series(d.t_enter_s.to_numpy()[hit]).groupby(event[hit]).max()
        diff = np.array(boot[n]) - np.array(boot[main])
        rows.append({"version": n, "caught": hit.sum() / entered.sum(), "cut": cut, "alarms": int(alarm.sum()),
                     "false_share": fs, "lo": np.percentile(boot[n], 2.5), "hi": np.percentile(boot[n], 97.5),
                     "minus_main": fs - false_share(risks[main], entered, catch)[0],
                     "diff_lo": np.percentile(diff, 2.5), "diff_hi": np.percentile(diff, 97.5),
                     "entries_warned": len(lead), "of": len(np.unique(event[entered])), "median_lead_s": lead.median(),
                     "log_loss": log_loss(risks[n], entered), "brier": float(((risks[n] - entered) ** 2).mean())})
    return pd.DataFrame(rows)


# --- days ------------------------------------------------------------------

def prepare(job):
    """Tracks, the current model's predictions and their outcomes for one window. Kept on disk."""
    parquet, work, name, t0, t1, vertical_ft, airports = job
    path = os.path.join(work, name + ".pkl")
    if os.path.exists(path):
        return path
    import collision_risk as cr
    pos, vel = cr.load_tracks(parquet, pd.Timestamp(t0), pd.Timestamp(t1))
    ac, own = cr.load_aircraft(parquet), cr.df17_position_senders(parquet)
    bad = set(ac.icao[ac.non_icao | (ac.icao >= cr.FIRST_UNASSIGNED_ICAO)])

    def tracks(d, cols):  # the same reports the ranking uses
        d = d[~d.icao.isin(bad) & ~((d.df == 18) & d.icao.isin(own))]
        d = d.assign(ns=d.t.astype("datetime64[ns, UTC]").astype("int64")).sort_values(["icao", "ns"], kind="stable")
        return {f"{k:06X}": (g.ns.to_numpy(), g[cols].to_numpy(float))
                for k, g in d.drop_duplicates(["icao", "ns"]).groupby("icao")}
    o = fc.build_parser().parse_args(["x", "-o", "x"])
    P, _ = fc.drop_jumps(tracks(pos, ["lat", "lon", "alt_ft"]), o.max_speed_kt)
    V = tracks(vel, ["gs_kt", "track_deg", "vrate_fpm"])
    o.vertical_ft = vertical_ft
    if airports:
        o.min_alt_ft = -1e9
    ev = fc.predict(P, V, o)
    if airports:
        with open(targets_of(job), "rb") as f:
            ev = drop_low(ev, P, pickle.load(f), ground.read_airports(airports))
    ev = fc.observe(ev, P, V, o)
    with open(path, "wb") as f:
        pickle.dump((P, V, ev), f, protocol=5)
    return path


def drop_low(ev, pos, targets, airports):
    """Leave out pairs at an airport or on the ground, by the latest report of each (see risk/ground.py)."""
    keys, i, j = aircraft_moments(ev)
    last, t = np.full((len(keys), 3), np.nan), keys.t_s.to_numpy()
    for ic, row in keys.groupby("icao").indices.items():
        last[row] = pos[ic][1][np.searchsorted(pos[ic][0], t[row] * NS, side="right") - 1]
    h, nm = ground.above_ground(airports, *last.T, ground.pressure_correction(targets, t))
    return ev[~ground.left_out(h[i], nm[i], h[j], nm[j])].reset_index(drop=True)


def targets_of(job):
    """Autopilot settings sent in one window: {icao: (times, [altitude, pressure, heading, navigation mode])}."""
    parquet, work, name, t0, t1 = job[:5]
    path = os.path.join(work, name + ".targets")
    if os.path.exists(path):
        return path
    import pyarrow.compute as pc
    import pyarrow.dataset as ds
    import collision_risk as cr
    f = ds.field
    m = ds.dataset(os.path.join(parquet, "messages.parquet")).to_table(
        columns=["msg_id", "t", "icao"], filter=(f("tc") == 29) & (f("df") == 17)
        & (f("t") >= cr._ts(pd.Timestamp(t0))) & (f("t") < cr._ts(pd.Timestamp(t1))))
    lo, hi = pc.min(m["msg_id"]), pc.max(m["msg_id"])
    t = ds.dataset(os.path.join(parquet, "target_state.parquet")).to_table(
        columns=["msg_id", "selected_alt_ft", "baro_setting_hpa", "selected_heading_deg", "lnav"],
        filter=(f("msg_id") >= lo) & (f("msg_id") <= hi)).to_pandas().merge(m.to_pandas(), on="msg_id")
    t["lnav"] = t.lnav.map({True: 1.0, False: 0.0}).astype(float)
    t["ns"] = t.t.astype("datetime64[ns, UTC]").astype("int64")
    t = t.sort_values(["icao", "ns"], kind="stable").drop_duplicates(["icao", "ns"])
    cols = ["selected_alt_ft", "baro_setting_hpa", "selected_heading_deg", "lnav"]
    with open(path, "wb") as out:
        pickle.dump({f"{k:06X}": (g.ns.to_numpy(), g[cols].to_numpy(float)) for k, g in t.groupby("icao")}, out, protocol=5)
    return path


def roads_of(path):
    """The tracks of one prepared window as a memory for roads.find. Kept on disk."""
    out = path[:-4] + ".roads.npz"
    if not os.path.exists(out):
        with open(path, "rb") as f:  # our own file from prepare()
            lib = roads.library(pickle.load(f)[0])
        np.savez(out, **lib)
    return out


def load_roads(paths):
    return roads.join([dict(np.load(p)) for p in paths])


def load_day(path, target_path):
    with open(path, "rb") as f:  # our own files from prepare() and targets_of()
        P, V, ev = pickle.load(f)
    with open(target_path, "rb") as f:
        targets = pickle.load(f)
    d = ev[ev.group.isin(["entered", "stayed out"])].reset_index(drop=True)
    d["t_s"] = d.t_s.astype("int64")
    d["day"] = os.path.basename(path)[:-4]
    return P, V, targets, d


def score_day(job):
    """All versions' risk for the usable predictions of one prepared day."""
    path, target_path, road_paths, settings = job
    P, V, targets, d = load_day(path, target_path)
    return score(P, V, targets, d, load_roads(road_paths), settings)


def live_check(job, moments=6):
    """Largest change in any risk when everything after the moment of prediction is deleted (0: no peeking)."""
    path, target_path, road_paths, settings = job
    P, V, targets, d = load_day(path, target_path)
    worst, n, with_road = 0.0, 0, 0
    everything = load_roads(road_paths)
    busy = d.groupby("t_s").size().sort_values(ascending=False).index[:200]
    for now in np.random.default_rng(1).choice(busy, moments, replace=False):
        def cut(x, now=now):
            return {k: (t[t <= now * NS], v[t <= now * NS]) for k, (t, v) in x.items()}
        q = d[d.t_s == now].reset_index(drop=True)
        libs = [roads.library(cut(P))]
        for p in road_paths:  # other recordings: only those over by now
            a = load_roads([p])
            if p != roads_of(path) and a["t"].max() <= now:
                libs.append(a)
        a = score(P, V, targets, q, everything, settings)
        b = score(cut(P), cut(V), cut(targets), q, roads.join(libs), settings)
        worst = max(worst, float(np.abs(a[VERSIONS].to_numpy() - b[VERSIONS].to_numpy()).max()))
        n, with_road = n + len(q), with_road + int((a.roads != a.autopilot).sum())
    return worst, n, with_road


def details(u, new, old):
    """Is the gain of `new` over `old` real? By day, at other thresholds, and how honest the percentages are."""
    show = ["false_share", "minus_main", "diff_lo", "diff_hi", "entries_warned", "of"]
    rows = []
    cases = [(d, u[u.day == d].reset_index(drop=True), old, 0.10) for d in u.day.unique()]
    cases += [("all", u, old, 0.10), ("all, 1%", u, "current", 0.01), ("all, 50%", u, "current", 0.50)]
    for name, x, main, at in cases:
        t = compare(x, [main, new], main=main, threshold=at, n_boot=200)
        rows.append({"case": name, "against": main, "its": t.false_share[0], **t.loc[1, show].to_dict()})
    print(f"\n{new} (minus_main: share of false alarms less that of the version it is compared with)")
    print(pd.DataFrame(rows).round(3).to_string(index=False))
    g = u.groupby(pd.cut(u[new], [.01, .05, .1, .2, .3, .5, .7, 1.01], right=False), observed=True)
    print("\nsaid / entered: " + ", ".join(f"{a:.0%}/{b:.0%}" for a, b in zip(g[new].mean(), g.entered.mean())))


def score(P, V, targets, d, lib, settings):
    d = d.copy()
    ft = settings.get("vertical_ft", 1000.0)
    d["current"], d["retuned"] = d.risk, current_risk(d, settings["retuned"], ft)
    keys, i, j = aircraft_moments(d)
    for name in ("kalman", "kalman+"):
        s = kalman.Settings(**settings[name])
        d[name] = pair_risk(*grid_states(P, V, keys, s), i, j, s, vertical_ft=ft)
    own = dict(settings["autopilot"])
    trust = {k: own.pop(k) for k in ("follow_alt", "follow_head", "hold_fpm")}
    s = kalman.Settings(**own)
    st, age = grid_states(P, V, keys, s)
    d["autopilot"] = pair_risk_with_plans(st, age, i, j, s, plans := grid_plans(targets, keys, st), **trust, vertical_ft=ft)
    road = grid_roads(lib, keys, st, age)
    d["roads"] = pair_risk_with_roads(st, age, i, j, s, plans, road, d.autopilot.to_numpy(), trust["hold_fpm"],
                                      vertical_ft=ft, **settings["roads"])
    return d[["day", "icao1", "icao2", "t_s", "t_enter_s", "entered", *VERSIONS]]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("parquet_dir")
    ap.add_argument("work_dir")
    ap.add_argument("--day", nargs=3, action="append", required=True, metavar=("NAME", "FROM", "UNTIL"))
    ap.add_argument("--memory", nargs=3, action="append", default=[], metavar=("NAME", "FROM", "UNTIL"),
                    help="more recordings to learn roads from (each prediction uses only what came before it)")
    ap.add_argument("--settings", default=os.path.join(HERE, "kalman_settings.json"))
    ap.add_argument("--vertical-ft", type=float, default=1000.0,
                    help="height of the volume, for predictions and outcomes. 850: 1,000 ft spacing is not a danger")
    ap.add_argument("--airports", help="FAACIFP18: leave out low aircraft by risk/ground.py, not below 1,500 ft")
    ap.add_argument("--against", default="current", choices=VERSIONS, help="the version the others are compared with")
    ap.add_argument("--details", action="store_true", help="the newest version against the one before, by day and threshold")
    ap.add_argument("--live", action="store_true", help="only check that no prediction uses anything after its moment")
    ap.add_argument("--jobs", type=int, default=2)
    a = ap.parse_args()
    os.makedirs(a.work_dir, exist_ok=True)
    with open(a.settings) as f:
        settings = json.load(f)
    settings["vertical_ft"] = a.vertical_ft
    # WORK_DIR keeps finished days: never mix those made with other limits
    mark, made = os.path.join(a.work_dir, "limits.json"), [a.vertical_ft, bool(a.airports)]
    if os.path.exists(mark):
        with open(mark) as f:
            before = json.load(f)
    else:
        before = [1000.0, False] if any(x.endswith(".pkl") for x in os.listdir(a.work_dir)) else made
    if before != made:
        ap.error(f"{a.work_dir} holds days made with other limits (height, airports: {before}); use another WORK_DIR")
    with open(mark, "w") as f:
        json.dump(made, f)
    with ProcessPoolExecutor(a.jobs) as ex:
        end = (a.vertical_ft, a.airports)
        jobs = [(a.parquet_dir, a.work_dir, *d, *end) for d in a.day]
        paths, targets = list(ex.map(prepare, jobs)), list(ex.map(targets_of, jobs))
        more = list(ex.map(prepare, [(a.parquet_dir, a.work_dir, *d, *end) for d in a.memory]))
        memory = list(ex.map(roads_of, paths + more))
        work = [(p, q, memory, settings) for p, q in zip(paths, targets)]
        if a.live:
            for d, (worst, n, road) in zip(a.day, ex.map(live_check, work)):
                print(f"{d[0]}: {n} predictions ({road} using a road), largest change without the future {worst:.2g}")
            return 0
        u = pd.concat(ex.map(score_day, work), ignore_index=True)
    t = compare(u, VERSIONS, main=a.against)
    name = "_".join(d[0] for d in a.day)
    t.to_csv(os.path.join(a.work_dir, f"compare_{name}_against_{a.against}.csv"), index=False)
    u.to_pickle(os.path.join(a.work_dir, f"scored_{name}.pkl"))
    print(f"{len(u):,} predictions with a known outcome, {', '.join(d[0] for d in a.day)}")
    print(t.round(4).to_string(index=False))
    if a.details:
        details(u, VERSIONS[-1], VERSIONS[-2])
    return 0


if __name__ == "__main__":
    sys.exit(main())
