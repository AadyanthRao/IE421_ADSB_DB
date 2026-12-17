#!/usr/bin/env python3
"""Check the collision-risk model's predictions against what the aircraft then did.

    python3 verify/forecast_check.py ../IE421_data/top200_tracks.jsonl -o ../IE421_data/forecast

Input: a JSONL track file from verify/extract_tracks.py (any aircraft; read as
a stream). The file may hold any traffic. If it contains TIS-B / ADS-R
rebroadcasts, list those addresses in --drop-icao-file: the model drops them
(drop_icao in risk/collision_risk.py) but a compact track file does not mark them.

1. PREDICT. Every --step seconds, for every pair within --search-nm and
   --search-ft, repeat the model's calculation from the latest reports at or
   before that moment. Matched to risk/collision_risk.py, by function:

     load_tracks  positions need an altitude; velocities need speed and track;
              a missing vertical rate counts as 0
     main         positions below --min-alt-ft are ignored
     states_on_grid  the time grid; latest position and velocity no
              older than --max-age
     fallback_velocity  without a recent velocity, speed, track and climb rate come
              from an earlier position, 5 s older if possible, else 2 s;
              with less history than that the aircraft is taken as level
     states_on_grid  the last position is carried forward to the grid time
     pair_events  pair search, relative position and motion
     cpa, risk_probability  closest point of approach, probability, age
     main         defaults

   scipy is not needed: the horizontal part (a noncentral chi-square CDF with
   2 degrees of freedom) is integrated numerically. One known difference: the
   model's search scales longitude at the mean latitude of all
   traffic in the air, here at the mean of the aircraft in the file, so a pair
   right at the 40 NM edge can differ. Its probability is 0 either way.

2. OBSERVE. From the tracks over the following --horizon seconds, on a 1 s
   grid that is never interpolated across a gap over --max-gap
   (pair_cpa.on_grid): the closest the pair came, and whether it was inside
   the volume at any second. All altitudes count here, also below
   --min-alt-ft. A fix implying more than --max-speed-kt from the one before
   is dropped and the next one accepted, as the group's converter does
   (README, "How positions are resolved"). Each prediction falls in exactly one group:

     inside now         already inside the volume when the prediction is made
                        (by the model's own state, or by the tracks)
     entered            seen inside the volume at some second
     stayed out         never seen inside, and at every second not seen the
                        pair was too far apart, before and after the gap, to
                        have been inside (see below)
     no usable outcome  not seen inside, but an entry may have been missed

   "Too far apart": nothing is interpolated. To be inside at a moment in a
   gap, the pair must close from its last seen separation and open to its next
   one in the time there is, at no more than both aircraft's highest reported
   speeds plus --speed-margin-kt each, and --max-closing-fpm vertically.

   The main set is "entered" plus "stayed out". Windows with a gap can end up
   there as an entry more easily than as a close miss, which pushes the
   observed frequency up, so two checks are printed with it: the range the
   frequency could have over ALL predictions made outside the volume (every
   unknown a no, every unknown a yes), and the same calibration for "complete"
   windows only, where both aircraft were seen at every second.

3. COMPARE. Calibration, hit and false alarm rates, error by look-ahead time,
   and two baselines that know only where the aircraft are now. Samples of one
   pair are not independent, so 95% intervals resample whole pairs. Pairs that
   share an aircraft are still treated as independent, so the intervals are,
   if anything, too narrow.

If the aircraft were chosen from a ranking, pass it with --ranking. Choosing
pairs by their highest risk keeps those whose risk kept climbing and leaves
out those that turned away in time, so the ranked pairs enter more often than
their earlier, lower predictions say, and the remaining pairs less often. The
calibration is then also printed for the two kinds of pair separately.

Writes OUT/samples.csv.gz (one row per prediction), calibration.csv,
calibration_complete.csv, thresholds.csv, errors_at_lookahead.csv,
errors_of_miss.csv and summary.txt.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pair_cpa import on_grid  # noqa: E402

NM_PER_DEG_LAT = 60.0
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
NS = 1_000_000_000
LOOKAHEADS = (30, 60, 120, 300)
BINS = (0.0, 0.001, 0.01, 0.05, 0.1, 0.2, 0.3, 0.5, 0.7, 0.9, 1.0)


# --- loading ---------------------------------------------------------------

def to_ns(text: str) -> int:
    """ISO time to integer nanoseconds since 1970 (exact; no float rounding)."""
    t = datetime.fromisoformat(text)
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return (t - EPOCH) // timedelta(microseconds=1) * 1000


def load_tracks(path: str, drop=frozenset()):
    """{icao: positions}, {icao: velocities} as time-sorted float arrays plus integer ns times."""
    pos, vel = {}, {}
    with open(path) as f:
        for line in f:
            r = json.loads(line)
            ic = r.get("icao")
            if ic is None or ic in drop:
                continue
            if all(r.get(k) is not None for k in ("latitude", "longitude", "altitude")):
                pos.setdefault(ic, []).append((to_ns(r["t_utc"]), r["latitude"], r["longitude"], r["altitude"]))
            if r.get("groundspeed") is not None and r.get("track") is not None:
                vel.setdefault(ic, []).append((to_ns(r["t_utc"]), r["groundspeed"], r["track"],
                                               r.get("vertical_rate") or 0.0))
    return {k: as_track(v) for k, v in pos.items()}, {k: as_track(v) for k, v in vel.items()}


def as_track(rows):
    """(times in ns, values) sorted by time, one row per time."""
    t = np.array([r[0] for r in rows], dtype=np.int64)
    v = np.array([r[1:] for r in rows], dtype=float)
    t, first = np.unique(t, return_index=True)
    return t, v[first]


def drop_jumps(pos, max_kt: float, slack_nm: float = 0.5):
    """Remove fixes impossibly far from the previous one; after a removal the next fix starts the
    track over. Uses earlier fixes only. Returns (tracks, number removed)."""
    out, removed = {}, 0
    for ic, (t, p) in pos.items():
        dn = np.diff(p[:, 0]) * NM_PER_DEG_LAT
        de = np.diff(p[:, 1]) * NM_PER_DEG_LAT * np.cos(np.radians(p[1:, 0]))
        far = np.hypot(dn, de) > slack_nm + max_kt * np.diff(t) / 1e9 / 3600
        keep = np.ones(len(t), dtype=bool)
        for k in np.flatnonzero(far) + 1:
            keep[k] = not keep[k - 1]  # right after a removed fix: start over
        out[ic] = (t[keep], p[keep])
        removed += int((~keep).sum())
    return out, removed


# --- the model, repeated ---------------------------------------------------

def states(pos, vel, o) -> pd.DataFrame:
    """Each aircraft's state at each grid time, from reports at or before that time only."""
    step, tol = int(round(o.step * NS)), int(round(o.max_age * NS))
    end = max((t[-1] for t, _ in pos.values() if len(t)), default=0)  # the grid stops at the last position
    out = []
    for ic in sorted(pos):
        t, p = pos[ic]
        if not len(t):
            continue
        g = np.arange(-(-t[0] // step) * step, min(t[-1] + tol, end) + 1, step, dtype=np.int64)
        i = np.searchsorted(t, g, side="right") - 1  # latest report at or before g
        ok = (i >= 0) & (g - t[np.maximum(i, 0)] <= tol)
        g, i = g[ok], i[ok]
        if not len(g):
            continue
        # fallback velocity: from an earlier fix at least 5 s older, else 2 s, else
        # 0.5 s (and then level), as collision_risk.fallback_velocity does
        gs, trk, vr = np.full(len(g), np.nan), np.full(len(g), np.nan), np.zeros(len(g))
        for span in (0.5, 2.0, 5.0):  # longest last, so it wins
            prev = np.searchsorted(t, t[i] - int(span * NS), side="right") - 1
            good = (prev >= 0) & (t[i] - t[np.maximum(prev, 0)] <= 30 * NS)
            a, b = i[good], prev[good]
            dt = (t[a] - t[b]) / 1e9
            dn = (p[a, 0] - p[b, 0]) * NM_PER_DEG_LAT
            de = (p[a, 1] - p[b, 1]) * NM_PER_DEG_LAT * np.cos(np.radians(p[a, 0]))
            gs[good], trk[good] = np.hypot(dn, de) / dt * 3600, np.degrees(np.arctan2(de, dn)) % 360
            if span >= 2:
                vr[good] = (p[a, 2] - p[b, 2]) / dt * 60
        if ic in vel:
            tv, v = vel[ic]
            k = np.searchsorted(tv, g, side="right") - 1
            fresh = (k >= 0) & (g - tv[np.maximum(k, 0)] <= tol)
            gs[fresh], trk[fresh], vr[fresh] = v[k[fresh]].T
        age = (g - t[i]) / 1e9
        alt = p[i, 2] + vr * age / 60.0
        have = ~np.isnan(gs) & (alt >= o.min_alt_ft)  # the floor applies to where the aircraft is now
        rad, hrs = np.radians(trk), age / 3600.0
        lat = p[i, 0] + gs * np.cos(rad) * hrs / NM_PER_DEG_LAT
        lon = p[i, 1] + gs * np.sin(rad) * hrs / (NM_PER_DEG_LAT * np.cos(np.radians(lat)))
        out.append(pd.DataFrame({"tg": g, "icao": ic, "lat": lat, "lon": lon, "alt": alt,
                                 "gs": gs, "trk": trk, "vr": vr, "age": age})[have])
    if not out:
        return pd.DataFrame()
    return pd.concat(out, ignore_index=True).sort_values(["tg", "icao"], kind="stable").reset_index(drop=True)


def cpa(rx, ry, vx, vy, dz, dvz, horizon_s):
    vv = vx * vx + vy * vy
    with np.errstate(divide="ignore", invalid="ignore"):
        t_h = np.where(vv > 1e-9, -(rx * vx + ry * vy) / vv, 0.0)  # hours
    t_h = np.clip(t_h, 0.0, horizon_s / 3600.0)
    return t_h * 3600.0, np.hypot(rx + vx * t_h, ry + vy * t_h), dz + dvz * t_h * 60.0


_NODES, _WEIGHTS = np.polynomial.legendre.leggauss(80)


def scaled_i0(x):
    """exp(-x) * I0(x), without overflow."""
    big = np.maximum(x, 1.0)
    series = (1 + 1 / (8 * big) + 9 / (128 * big ** 2) + 225 / (3072 * big ** 3)) / np.sqrt(2 * np.pi * big)
    small = np.minimum(x, 500.0)
    return np.where(x > 500.0, series, np.exp(-small) * np.i0(small))


def p_within(d, radius, sigma):
    """P(distance < radius) when each horizontal axis has error sigma about a miss of d.
    Equals scipy's ncx2.cdf((radius/sigma)^2, 2, (d/sigma)^2): the integral of the Rice density."""
    a, b = np.atleast_1d(d / sigma).astype(float), np.atleast_1d(radius / sigma).astype(float)
    a, b = np.broadcast_arrays(a, b)
    out = np.zeros(a.shape)
    for s in range(0, len(a), 20000):
        aa, bb = a[s:s + 20000], b[s:s + 20000]
        lo, hi = np.maximum(aa - 10.0, 0.0), np.minimum(bb, aa + 10.0)  # nothing beyond 10 sigma
        use = hi > lo
        half, mid = (hi - lo)[use, None] / 2, (hi + lo)[use, None] / 2
        r, c = mid + half * _NODES, aa[use, None]
        out[s:s + 20000][use] = (r * np.exp(-(r - c) ** 2 / 2) * scaled_i0(r * c) * _WEIGHTS).sum(axis=1) * half[:, 0]
    return np.minimum(out, 1.0)


def normal_cdf(x):
    return np.array([0.5 * math.erfc(-v / math.sqrt(2.0)) for v in np.ravel(x)]).reshape(np.shape(x))


def sigmas(t_s, age_s, o):
    """The model's uncertainty (NM per horizontal axis, ft) of a pair's separation t_s ahead."""
    return (np.sqrt(2.0 * (o.sigma_pos_nm ** 2 + (o.sigma_vel_kt * (t_s + age_s) / 3600.0) ** 2)),
            np.sqrt(2.0 * (o.sigma_alt_ft ** 2 + (o.sigma_vrate_fpm * t_s / 60.0) ** 2)))


def risk_probability(d, dz, t_s, age_s, o):
    sig_h, sig_v = sigmas(t_s, age_s, o)
    p_v = normal_cdf((o.vertical_ft - dz) / sig_v) - normal_cdf((-o.vertical_ft - dz) / sig_v)
    return p_within(d, o.radius_nm, sig_h) * p_v


def predict(pos, vel, o) -> pd.DataFrame:
    """One row per (grid time, pair in search range), from past data only."""
    st = states(pos, vel, o)
    if st.empty:
        return pd.DataFrame()
    tg = st.tg.to_numpy()
    ids = st.icao.to_numpy()
    lat, lon, alt, gs, trk, vr, age = (st[c].to_numpy() for c in ("lat", "lon", "alt", "gs", "trk", "vr", "age"))
    vx_all, vy_all = gs * np.sin(np.radians(trk)), gs * np.cos(np.radians(trk))
    I, J = [], []
    cuts = np.flatnonzero(np.diff(tg)) + 1
    for s, e in zip(np.r_[0, cuts], np.r_[cuts, len(tg)]):
        if e - s < 2:
            continue
        i, j = np.triu_indices(e - s, 1)
        i, j = i + s, j + s
        near = np.abs(alt[i] - alt[j]) <= o.search_ft
        i, j = i[near], j[near]
        x = NM_PER_DEG_LAT * np.cos(np.radians(lat[s:e].mean()))
        near = np.hypot((lon[j] - lon[i]) * x, (lat[j] - lat[i]) * NM_PER_DEG_LAT) <= o.search_nm
        I.append(i[near])
        J.append(j[near])
    if not I or not sum(map(len, I)):
        return pd.DataFrame()
    i, j = np.concatenate(I), np.concatenate(J)
    rx = (lon[j] - lon[i]) * NM_PER_DEG_LAT * np.cos(np.radians((lat[i] + lat[j]) / 2))
    ry = (lat[j] - lat[i]) * NM_PER_DEG_LAT
    vx, vy = vx_all[j] - vx_all[i], vy_all[j] - vy_all[i]
    dz, dvz = alt[j] - alt[i], vr[j] - vr[i]
    t_c, d_c, dz_c = cpa(rx, ry, vx, vy, dz, dvz, o.horizon)
    pair_age = np.maximum(age[i], age[j])
    return pd.DataFrame({
        "t_s": tg[i] // NS, "icao1": ids[i], "icao2": ids[j],
        "risk": risk_probability(d_c, np.abs(dz_c), t_c, pair_age, o),
        "range_nm": np.hypot(rx, ry), "dz_now_ft": np.abs(dz), "t_cpa_s": t_c, "d_cpa_nm": d_c,
        "dz_cpa_ft": np.abs(dz_c), "age_s": pair_age,
        "rx": rx, "ry": ry, "vx": vx, "vy": vy, "dz": dz, "dvz": dvz})


# --- what then happened ----------------------------------------------------

def observed_track(track, max_gap_s: float):
    """(whole seconds, lat/lon/alt) for the seconds where the aircraft was really seen."""
    t, p = track
    times = pd.to_datetime(t, utc=True)
    grid = pd.date_range(times[0].ceil("s"), times[-1].floor("s"), freq="1s").as_unit("ns")
    if not len(grid):
        return np.array([], dtype=np.int64), np.zeros((0, 3))
    d = on_grid(pd.DataFrame({"t": times, "lat": p[:, 0], "lon": p[:, 1], "alt": p[:, 2]}), grid, max_gap_s)
    v = d.to_numpy(dtype=float)
    ok = ~np.isnan(v).any(axis=1)
    return grid.astype("int64").to_numpy()[ok] // NS, v[ok]


def may_be_inside(sec, rng, dz, t0: int, size: int, closing_kt: float, o) -> np.ndarray:
    """For seconds t0 .. t0+size-1: True where the pair was not seen but could have been inside.
    `sec`, `rng`, `dz` are the seconds it was seen and its separation then."""
    out = np.zeros(size, dtype=bool)
    if not len(sec):
        out[:] = True
        return out
    # seconds needed to get from each seen separation to the volume (or back)
    need = np.maximum(np.maximum(rng - o.radius_nm, 0) / (closing_kt / 3600.0),
                      np.maximum(np.abs(dz) - o.vertical_ft, 0) / (o.max_closing_fpm / 60.0))
    gaps = np.flatnonzero(np.diff(sec) > 1)
    first = np.r_[-np.inf, np.maximum(sec[gaps] + need[gaps], sec[gaps] + 1), max(sec[-1] + need[-1], sec[-1] + 1)]
    last = np.r_[min(sec[0] - need[0], sec[0] - 1), np.minimum(sec[gaps + 1] - need[gaps + 1], sec[gaps + 1] - 1), np.inf]
    for a, b in zip(np.ceil(np.clip(first - t0, 0, size)), np.floor(np.clip(last - t0, -1, size - 1))):
        out[int(a):int(b) + 1] = True
    return out


def observe(ev: pd.DataFrame, pos, vel, o) -> pd.DataFrame:
    """Add the outcome of every prediction, read from the tracks between t and t + horizon.
    (Reports after the horizon serve only to show that an entry in a gap was impossible.)"""
    H = int(round(o.horizon))
    n = len(ev)
    res = {c: np.full(n, np.nan) for c in ("min_range_nm", "dz_at_min_ft", "t_min_s", "t_enter_s")}
    seconds = np.zeros(n, dtype=int)
    missed = np.zeros(n, dtype=bool)
    inside_now = ((ev.range_nm <= o.radius_nm) & (ev.dz_now_ft <= o.vertical_ft)).to_numpy(copy=True)
    looks = [L for L in LOOKAHEADS if L <= H]
    later = {L: np.full((n, 3), np.nan) for L in looks}
    seen = {ic: observed_track(pos[ic], o.max_gap) for ic in sorted(set(ev.icao1) | set(ev.icao2))}
    top_kt = {ic: (vel[ic][1][:, 0].max() if ic in vel else 600.0) + o.speed_margin_kt for ic in seen}
    t_all = ev.t_s.to_numpy()
    for (a, b), idx in ev.groupby(["icao1", "icao2"], sort=True).indices.items():
        (sa, A), (sb, B) = seen[a], seen[b]
        both, ia, ib = np.intersect1d(sa, sb, assume_unique=True, return_indices=True)
        A, B = A[ia], B[ib]
        t0 = t_all[idx].min()
        size = int(t_all[idx].max() - t0) + H + 1
        n_s = (B[:, 0] - A[:, 0]) * NM_PER_DEG_LAT
        e_s = (B[:, 1] - A[:, 1]) * NM_PER_DEG_LAT * np.cos(np.radians((A[:, 0] + B[:, 0]) / 2))
        z_s = B[:, 2] - A[:, 2]
        use = (both >= t0) & (both < t0 + size)
        k = both[use] - t0
        east, north, dz = (np.full(size, np.nan) for _ in range(3))
        east[k], north[k], dz[k] = e_s[use], n_s[use], z_s[use]
        rng = np.hypot(north, east)
        maybe = may_be_inside(both, np.hypot(n_s, e_s), z_s, t0, size, top_kt[a] + top_kt[b], o)
        inside = (rng < o.radius_nm) & (np.abs(dz) < o.vertical_ft)  # False where unseen
        for s in range(0, len(idx), 5000):
            row = idx[s:s + 5000]
            w = (t_all[row] - t0)[:, None] + np.arange(H + 1)
            r, ins = np.where(np.isnan(rng[w]), np.inf, rng[w]), inside[w]
            seconds[row] = np.isfinite(r).sum(axis=1)
            missed[row] = maybe[w].any(axis=1)
            at = r.argmin(axis=1)
            some = np.isfinite(r[np.arange(len(row)), at])
            res["min_range_nm"][row] = np.where(some, r[np.arange(len(row)), at], np.nan)
            res["dz_at_min_ft"][row] = np.where(some, np.abs(dz[w[np.arange(len(row)), at]]), np.nan)
            res["t_min_s"][row] = np.where(some, at, np.nan)
            res["t_enter_s"][row] = np.where(ins.any(axis=1), ins.argmax(axis=1), np.nan)
            inside_now[row] |= ins[:, 0]
            for L in looks:
                later[L][row] = np.column_stack([east[w[:, L]], north[w[:, L]], dz[w[:, L]]])
    out = ev.assign(**res, seconds_seen=seconds)
    entered = out.t_enter_s.notna().to_numpy()
    out["entered"] = entered
    out["complete"] = seconds == H + 1
    out["group"] = np.select([inside_now, entered, ~missed], ["inside now", "entered", "stayed out"],
                             "no usable outcome")
    for L in looks:
        out[f"east_{L}"], out[f"north_{L}"], out[f"dz_{L}"] = later[L].T
    return out


# --- scoring ---------------------------------------------------------------

def pair_codes(d: pd.DataFrame) -> np.ndarray:
    return d.groupby(["icao1", "icao2"], sort=True).ngroup().to_numpy()


def entry_ids(d: pd.DataFrame, merge_s: float) -> pd.Series:
    """Number the distinct entries: successive entry times of a pair within merge_s are one event."""
    e = d[d.entered].assign(at=lambda x: x.t_s + x.t_enter_s).sort_values(["icao1", "icao2", "at"])
    new = (e["at"].diff() > merge_s) | (e.icao1 != e.icao1.shift()) | (e.icao2 != e.icao2.shift())
    return new.cumsum().reindex(d.index)


def resampled_ratio(num, den, code, rng, n_boot):
    """95% interval of sum(num)/sum(den), resampling whole pairs."""
    k = code.max() + 1 if len(code) else 0
    if k < 2 or not np.sum(den):
        return np.nan, np.nan
    a, b = np.bincount(code, num, k), np.bincount(code, den, k)
    keep = b > 0  # pairs with nothing in the denominator cannot change the ratio
    a, b = a[keep], b[keep]
    w = rng.multinomial(len(a), np.full(len(a), 1 / len(a)), size=n_boot)
    return tuple(np.percentile((w @ a) / (w @ b), [2.5, 97.5]))


def calibration(d: pd.DataFrame, outside: pd.DataFrame, o) -> pd.DataFrame:
    """Predicted probability against observed frequency; `outside` also holds the unusable cases."""
    rng = np.random.default_rng(1)
    rows = []
    for lo, hi in zip(BINS[:-1], BINS[1:]):
        def pick(x, lo=lo, hi=hi):
            return x[(x.risk >= lo) & ((x.risk < hi) | (hi == 1.0))]
        b, al = pick(d), pick(outside)
        ci = resampled_ratio(b.entered.to_numpy(float), np.ones(len(b)), pair_codes(b), rng, o.n_boot)
        n_all = max(len(al), 1)
        rows.append({"from": lo, "to": hi, "samples": len(b), "pairs": b.groupby(["icao1", "icao2"]).ngroups,
                     "pairs_entered": b[b.entered].groupby(["icao1", "icao2"]).ngroups,
                     "predicted": b.risk.mean(), "observed": b.entered.mean(), "ci_lo": ci[0], "ci_hi": ci[1],
                     "all_samples": len(al), "observed_if_unknown_no": al.entered.sum() / n_all,
                     "observed_if_unknown_yes": (al.entered | (al.group == "no usable outcome")).sum() / n_all})
    return pd.DataFrame(rows)


def rates(alarm, entered, event, until_entry, code, rng, n_boot) -> dict:
    hit = alarm & entered
    h = resampled_ratio(hit.astype(float), entered.astype(float), code, rng, n_boot)
    f = resampled_ratio((alarm & ~entered).astype(float), (~entered).astype(float), code, rng, n_boot)
    p = resampled_ratio(hit.astype(float), alarm.astype(float), code, rng, n_boot)
    events = pd.unique(event[entered])
    lead = pd.Series(until_entry[hit]).groupby(event[hit]).max()  # earliest correct alarm of each entry
    return {"alarms": int(alarm.sum()), "alarm_pairs": len(np.unique(code[alarm])),
            "hit_rate": hit.sum() / max(entered.sum(), 1), "hit_lo": h[0], "hit_hi": h[1],
            "false_alarm_rate": (alarm & ~entered).sum() / max((~entered).sum(), 1), "fa_lo": f[0], "fa_hi": f[1],
            "alarms_correct": hit.sum() / alarm.sum() if alarm.any() else np.nan, "ac_lo": p[0], "ac_hi": p[1],
            "entries": len(events), "entries_warned": len(lead), "median_lead_s": lead.median()}


def scores_of(d: pd.DataFrame, o) -> dict:
    """Higher = more likely. The baselines use the present separation only."""
    return {"model": d.risk.to_numpy(),
            "distance now": -d.range_nm.to_numpy(),
            "distance + height now": -np.hypot(d.range_nm / o.radius_nm, d.dz_now_ft / o.vertical_ft).to_numpy()}


def thresholds_table(d: pd.DataFrame, o) -> pd.DataFrame:
    """The model at each threshold, and each baseline tuned to raise the same number of alarms."""
    rng = np.random.default_rng(2)
    code, entered = pair_codes(d), d.entered.to_numpy()
    event = entry_ids(d, o.horizon).to_numpy()
    rows = []
    for th in o.thresholds:
        n = int((d.risk >= th).sum())
        for name, s in scores_of(d, o).items():
            if name == "model":
                alarm, cut = s >= th, th
            else:
                alarm = np.zeros(len(d), dtype=bool)
                alarm[np.argsort(-s, kind="stable")[:n]] = True
                cut = -s[alarm].min() if n else np.nan
            rows.append({"threshold": th, "score": name, "cut": cut,
                         **rates(alarm, entered, event, d.t_enter_s.to_numpy(), code, rng, o.n_boot)})
    return pd.DataFrame(rows)


def auc(score, entered, weight=None) -> float:
    """Chance that a random entry scores above a random non-entry (ties count half)."""
    w = np.ones(len(score)) if weight is None else weight
    _, inv = np.unique(score, return_inverse=True)
    yes, no = np.bincount(inv, w * entered), np.bincount(inv, w * ~entered)
    if not yes.sum() or not no.sum():
        return float("nan")
    return float((yes * (np.cumsum(no) - no / 2)).sum() / (yes.sum() * no.sum()))


def auc_table(d: pd.DataFrame, o) -> pd.DataFrame:
    rng = np.random.default_rng(3)
    code, entered = pair_codes(d), d.entered.to_numpy()
    S = scores_of(d, o)
    boot = {k: [] for k in S}
    k = code.max() + 1
    for _ in range(min(o.n_boot, 300)):
        w = rng.multinomial(k, np.full(k, 1 / k))[code].astype(float)
        for name, s in S.items():
            boot[name].append(auc(s, entered, w))
    rows = []
    for name, s in S.items():
        lo, hi = np.nanpercentile(boot[name], [2.5, 97.5])
        dlo, dhi = np.nanpercentile(np.array(boot["model"]) - np.array(boot[name]), [2.5, 97.5])
        rows.append({"score": name, "auc": auc(s, entered), "lo": lo, "hi": hi,
                     "model_minus_this_lo": dlo, "model_minus_this_hi": dhi})
    return pd.DataFrame(rows)


def lookahead_errors(d: pd.DataFrame, o) -> pd.DataFrame:
    """Straight-line position L seconds ahead against the real one, for every sample seen at t + L.
    ratio_* is the RMS error divided by the model's own sigma: 1 means the sigma is right."""
    rows = []
    for L in [x for x in LOOKAHEADS if x <= o.horizon]:
        for name, sel in (("all pairs", d), (f"within {o.near_nm:g} NM now", d[d.range_nm <= o.near_nm])):
            s = sel[sel[f"dz_{L}"].notna()]
            if s.empty:
                continue
            ex = s.rx + s.vx * L / 3600 - s[f"east_{L}"]
            ey = s.ry + s.vy * L / 3600 - s[f"north_{L}"]
            range_err = (np.hypot(s.rx + s.vx * L / 3600, s.ry + s.vy * L / 3600)
                         - np.hypot(s[f"east_{L}"], s[f"north_{L}"])).abs()
            ez = s.dz + s.dvz * L / 60 - s[f"dz_{L}"]
            sh, sv = sigmas(L, s.age_s, o)
            rows.append({"lookahead_s": L, "which": name, "samples": len(s),
                         "pairs": s.groupby(["icao1", "icao2"]).ngroups,
                         "range_err_median_nm": range_err.median(), "range_err_p90_nm": range_err.quantile(.9),
                         "alt_err_median_ft": ez.abs().median(), "alt_err_p90_ft": ez.abs().quantile(.9),
                         "ratio_h": np.sqrt(((ex ** 2 + ey ** 2) / (2 * sh ** 2)).mean()),
                         "ratio_h_median": np.median(np.hypot(ex, ey) / sh) / math.sqrt(2 * math.log(2)),
                         "ratio_v": np.sqrt(((ez / sv) ** 2).mean()),
                         "ratio_v_median": (ez.abs() / sv).median() / 0.67449})
    return pd.DataFrame(rows)


def miss_errors(d: pd.DataFrame, o) -> pd.DataFrame:
    """Predicted miss against the real closest approach in the horizon, by predicted time to it.
    Positive bias: the aircraft stayed further apart than predicted."""
    rows = []
    edges = [0] + [x for x in LOOKAHEADS if x <= o.horizon]
    for name, sel in (("all pairs", d), (f"predicted miss under {o.near_nm:g} NM", d[d.d_cpa_nm <= o.near_nm])):
        for lo, hi in zip(edges[:-1], edges[1:]):
            s = sel[(sel.t_cpa_s > lo) & (sel.t_cpa_s <= hi) & (sel.t_cpa_s < o.horizon)]
            if s.empty:
                continue
            e, z = s.min_range_nm - s.d_cpa_nm, s.dz_at_min_ft - s.dz_cpa_ft
            rows.append({"which": name, "t_cpa_s": f"{lo}-{hi}", "samples": len(s),
                         "pairs": s.groupby(["icao1", "icao2"]).ngroups,
                         "miss_err_median_nm": e.abs().median(), "miss_err_p90_nm": e.abs().quantile(.9),
                         "miss_bias_nm": e.median(), "alt_err_median_ft": z.abs().median(),
                         "alt_err_p90_ft": z.abs().quantile(.9), "alt_bias_ft": z.median()})
    return pd.DataFrame(rows)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tracks", help="JSONL from extract_tracks.py")
    ap.add_argument("-o", "--out", required=True, help="output folder")
    ap.add_argument("--drop-icao-file", default=None, help="hex addresses to leave out, one per line")
    ap.add_argument("--ranking", default=None, help="CSV the aircraft were chosen from (columns hex1, hex2)")
    ap.add_argument("--note", default="", help="printed at the top of the summary, e.g. how the aircraft were chosen")
    # the model's own options and defaults (collision_risk.py main)
    ap.add_argument("--step", type=float, default=5.0, help="seconds between predictions (whole seconds)")
    ap.add_argument("--max-age", type=float, default=20.0)
    ap.add_argument("--horizon", type=float, default=300.0)
    ap.add_argument("--radius-nm", type=float, default=1.0)
    ap.add_argument("--vertical-ft", type=float, default=1000.0)
    ap.add_argument("--search-nm", type=float, default=40.0)
    ap.add_argument("--search-ft", type=float, default=6000.0)
    ap.add_argument("--min-alt-ft", type=float, default=1500.0)
    ap.add_argument("--sigma-pos-nm", type=float, default=0.05)
    ap.add_argument("--sigma-vel-kt", type=float, default=15.0)
    ap.add_argument("--sigma-alt-ft", type=float, default=50.0)
    ap.add_argument("--sigma-vrate-fpm", type=float, default=400.0)
    # this check's own options
    ap.add_argument("--max-gap", type=float, default=10.0, help="longest reception gap to interpolate across, s")
    ap.add_argument("--max-speed-kt", type=float, default=1500.0, help="drop a fix implying more than this")
    ap.add_argument("--speed-margin-kt", type=float, default=50.0,
                    help="added to each aircraft's highest reported speed when ruling out an entry in a gap")
    ap.add_argument("--max-closing-fpm", type=float, default=12000.0, help="the same, vertical, for the pair")
    ap.add_argument("--thresholds", type=lambda s: [float(x) for x in s.split(",")], default=[0.01, 0.1, 0.5, 0.9])
    ap.add_argument("--near-nm", type=float, default=5.0, help="'near' rows of the error tables")
    ap.add_argument("--n-boot", type=int, default=1000, help="resamples of the pairs for the intervals")
    return ap


def main() -> int:
    ap = build_parser()
    o = ap.parse_args()
    if o.step < 1 or o.step != int(o.step) or o.horizon != int(o.horizon):
        ap.error("--step and --horizon must be whole seconds")
    drop = set()
    if o.drop_icao_file:
        with open(o.drop_icao_file) as f:
            drop = {x.strip().upper() for x in f if x.strip()}
    ranked = set()
    if o.ranking:
        k = pd.read_csv(o.ranking, dtype=str)
        ranked = {tuple(sorted(x)) for x in zip(k.hex1.str.upper(), k.hex2.str.upper())}
    os.makedirs(o.out, exist_ok=True)
    pos, vel = load_tracks(o.tracks, drop)
    pos, jumps = drop_jumps(pos, o.max_speed_kt)
    ev = predict(pos, vel, o)
    if ev.empty:
        print("no pairs within the search volume", file=sys.stderr)
        return 0
    d = observe(ev, pos, vel, o)
    d.to_csv(os.path.join(o.out, "samples.csv.gz"), index=False, float_format="%.6g",
             compression={"method": "gzip", "compresslevel": 1})

    lines = []

    def say(*parts):
        lines.append(" ".join(str(p) for p in parts))
        print(lines[-1])

    def table(t):
        say(t.to_string(index=False, float_format=lambda v: f"{v:.4g}"), "\n")

    if o.note:
        say("NOTE:", o.note, "\n")
    say(f"{len(pos)} aircraft with positions; {len(d):,} predictions of {d.groupby(['icao1', 'icao2']).ngroups:,} pairs, "
        f"every {o.step:g} s; {jumps} impossible position jumps dropped\n")
    g = d.assign(pair=pair_codes(d)).groupby("group")
    table(pd.DataFrame({"samples": g.size(), "pairs": g.pair.nunique(), "mean_risk": g.risk.mean(),
                        "complete": g.complete.sum()}).reset_index())

    outside = d[d.group != "inside now"]
    c = d[d.group.isin(["entered", "stayed out"])]
    if c.empty:
        say("no prediction has a usable outcome")
    else:
        ids = entry_ids(c, o.horizon)
        base = c.entered.mean()
        say(f"MAIN SET (outside at first, outcome known): {len(c):,} samples, "
            f"{c.groupby(['icao1', 'icao2']).ngroups:,} pairs; {int(c.entered.sum()):,} samples entered, from "
            f"{c[c.entered].groupby(['icao1', 'icao2']).ngroups} pairs and {ids.nunique()} separate entries")
        say(f"mean predicted {c.risk.mean():.4f}, observed {base:.4f}; Brier score {((c.risk - c.entered) ** 2).mean():.5f} "
            f"against {base * (1 - base):.5f} for always saying the average\n")
        cal = calibration(c, outside, o)
        thr = thresholds_table(c, o)
        say("Calibration (observed_if_unknown_*: range over all predictions made outside, unusable ones included)")
        table(cal)
        full = c[c.complete]
        say(f"Same, complete windows only: {len(full):,} samples, {entry_ids(full, o.horizon).nunique()} separate entries")
        cal_full = calibration(full, full, o).iloc[:, :9]
        table(cal_full)
        cal_full.to_csv(os.path.join(o.out, "calibration_complete.csv"), index=False)
        if ranked:
            mine = [(a, b) in ranked for a, b in zip(c.icao1, c.icao2)]
            parts = []
            for name, x in (("in the ranking", c[mine]), ("not in it", c[~np.array(mine)])):
                parts.append(calibration(x, x, o).iloc[:, :9].assign(which=name))
                say(f"Same as the first table, pairs {name}: {entry_ids(x, o.horizon).nunique()} separate entries")
                table(parts[-1].drop(columns="which"))
            pd.concat(parts).to_csv(os.path.join(o.out, "calibration_by_ranking.csv"), index=False)
        say("Hits and false alarms (baselines set to raise as many alarms as the model)")
        table(thr)
        if c.entered.any() and not c.entered.all():
            say("Ranking quality (AUC: 0.5 = chance, 1 = perfect)")
            table(auc_table(c, o))
        cal.to_csv(os.path.join(o.out, "calibration.csv"), index=False)
        thr.to_csv(os.path.join(o.out, "thresholds.csv"), index=False)
        me = miss_errors(full, o)
        me.to_csv(os.path.join(o.out, "errors_of_miss.csv"), index=False)
        say("Predicted miss against actual closest approach, by predicted time to it (complete windows)")
        table(me)
    le = lookahead_errors(outside, o)
    le.to_csv(os.path.join(o.out, "errors_at_lookahead.csv"), index=False)
    say("Separation predicted for a fixed time ahead against the actual one then (outside at first, both seen then)")
    table(le)
    ins = d[(d.group == "inside now")]
    if len(ins):
        say(f"ALREADY INSIDE: {len(ins):,} samples, {ins.groupby(['icao1', 'icao2']).ngroups} pairs, mean predicted "
            f"{ins.risk.mean():.3f}; left out of everything above")
    with open(os.path.join(o.out, "summary.txt"), "w") as f:
        f.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
