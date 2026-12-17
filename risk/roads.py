"""The roads aircraft really use, learned from the aircraft that flew there before.

For an aircraft now, find up to 5 earlier ones that passed within about half a
mile and 700 ft of it, in the same direction and at a similar speed, and see
where they went next. Their average path and how much they disagree give a second
opinion on the next 5 minutes. `fuse` combines it with the filter's prediction,
each weighted by how certain it is.

Only what had already been seen is used: an earlier aircraft counts once its
whole following path lies in the past.

Published FAA routes (CIFP, Oct 29 2026) were tried for this and are not used: where
no earlier aircraft was available, following them was worse than the filter alone.
"""

from __future__ import annotations

import numpy as np
from scipy.spatial import cKDTree

NS = 1_000_000_000
STEP_S, STEPS = 10, 33           # paths are kept every 10 s, 330 s ahead
MAX_GAP_S = 20                   # longer silences are not bridged
BLOCK_S = 600                    # the memory is refreshed every 10 minutes
NEAR_NM, NEAR_FT, NEAR_TURN, NEAR_SPEED = 0.5, 700.0, 0.25, 0.35   # one unit of "distance"
MOST = 5
LAT0, LON0 = 41.9, -88.0         # centre of the flat map, near the receiver's area
NM_LON = 60 * np.cos(np.radians(LAT0))


def library(tracks, reach_nm=100.0):
    """Every track as points 10 s apart: dict of arrays t (s), x, y (NM), z (ft), vx, vy (kt), who, whole.
    tracks: {icao: (times in ns, [lat, lon, alt_ft])}. `whole`: the next 330 s are there without gaps."""
    parts = []
    for n, (t, p) in enumerate(tracks.values()):
        if len(t) < 2:
            continue
        g = np.arange(-(-t[0] // (STEP_S * NS)) * STEP_S, t[-1] // NS + 1, STEP_S)
        if len(g) < STEPS + 2:
            continue
        k = np.clip(np.searchsorted(t, g * NS), 1, len(t) - 1)
        bad = np.r_[0, np.cumsum(t[k] - t[k - 1] > MAX_GAP_S * NS)]
        x, y, z = ((np.interp(g, t / NS, p[:, c]) - o) * f for c, o, f in ((1, LON0, NM_LON), (0, LAT0, 60), (2, 0, 1)))
        whole = np.zeros(len(g), bool)
        whole[:-STEPS] = bad[STEPS + 1:] == bad[:len(g) - STEPS]
        whole &= np.hypot(x, y) < reach_nm
        vx, vy = np.gradient(x) / STEP_S * 3600, np.gradient(y) / STEP_S * 3600
        parts.append(np.column_stack([g, x, y, z, vx, vy, np.full(len(g), n), whole]))
    a = np.vstack(parts) if parts else np.zeros((0, 8))
    return dict(zip(("t", "x", "y", "z", "vx", "vy", "who", "whole"), a.T))


def join(libs):
    """One memory from several recordings. An aircraft seen in two of them counts as two."""
    out, shift = {k: np.concatenate([a[k] for a in libs]) for k in libs[0]}, 0
    at = 0
    for a in libs:
        out["who"][at:at + len(a["t"])] += shift
        at, shift = at + len(a["t"]), shift + (a["who"].max() + 1 if len(a["t"]) else 0)
    return out


def _features(x, y, z, vx, vy):
    v = np.maximum(np.hypot(vx, vy), 1.0)
    return np.column_stack([x / NEAR_NM, y / NEAR_NM, z / NEAR_FT, vx / v / NEAR_TURN, vy / v / NEAR_TURN,
                            np.log(v) / NEAR_SPEED])


def find(lib, t_s, lat, lon, alt, vn, ve):
    """Rows of `lib` where earlier aircraft were in the same situation: (n x 5), -1 where there is none."""
    out = np.full((len(t_s), MOST), -1)
    speed = np.hypot(lib["vx"], lib["vy"])
    usable = np.flatnonzero((lib["whole"] > 0) & (speed > 50))
    if not len(usable) or not len(t_s):
        return out
    feat = _features(*(lib[c][usable] for c in ("x", "y", "z", "vx", "vy")))
    me = _features((lon - LON0) * NM_LON, (lat - LAT0) * 60, alt, ve, vn)
    good = np.isfinite(me).all(1) & (np.hypot(vn, ve) > 50)
    seen = lib["t"][usable] + STEPS * STEP_S      # when its whole path was known
    block = t_s // BLOCK_S
    first = block[good].min() * BLOCK_S if good.any() else 0
    old = np.flatnonzero(seen <= first)
    trees = [(old, cKDTree(feat[old]))] if len(old) else []
    for b in np.unique(block[good]):
        row = np.flatnonzero(good & (block == b))
        new = np.flatnonzero((seen > first) & (seen <= b * BLOCK_S))
        dist, at = [], []
        for idx, tree in trees + ([(new, cKDTree(feat[new]))] if len(new) else []):
            d, i = tree.query(me[row], k=min(40, len(idx)), distance_upper_bound=1.0)
            d, i = d.reshape(len(row), -1), i.reshape(len(row), -1)
            dist.append(d)
            at.append(np.where(np.isfinite(d), usable[idx[np.minimum(i, len(idx) - 1)]], -1))
        if not dist:
            continue
        dist, at = np.hstack(dist), np.hstack(at)
        for n in np.flatnonzero(np.isfinite(dist).any(1)):
            c = at[n][np.argsort(dist[n], kind="stable")]
            c = c[c >= 0]
            _, k = np.unique(lib["who"][c], return_index=True)   # each aircraft once, at its nearest point
            c = c[np.sort(k)[:MOST]]
            out[row[n], :len(c)] = c
    return out


def paths(lib, rows, speed, t):
    """Average path of the aircraft found. t: (n x m) seconds ahead. Returns dict of (n x m) arrays:
    north, east (NM), climb (ft), their disagreement var_h (NM^2 per axis), var_v (ft^2); and n, how many."""
    have = rows >= 0
    n = have.sum(1)
    r = np.maximum(rows, 0)
    # at my speed: a slower aircraft gets less far along the same path
    pace = np.clip(speed[:, None] / np.maximum(np.hypot(lib["vx"][r], lib["vy"][r]), 1.0), 0.6, 1.0)
    u = np.clip(t[:, None, :] * pace[:, :, None] / STEP_S, 0, STEPS - 1e-6)
    k = u.astype(int)
    f = u - k
    last = len(lib["t"]) - 1
    w = have[:, :, None] / np.maximum(n, 1)[:, None, None]
    out = {"n": n}
    var = {}
    for c, name in (("y", "north"), ("x", "east"), ("z", "climb")):
        a = lib[c]
        p = a[np.minimum(r[:, :, None] + k, last)] * (1 - f) + a[np.minimum(r[:, :, None] + k + 1, last)] * f - a[r][:, :, None]
        out[name] = (w * p).sum(1)
        var[name] = (w * (p - out[name][:, None, :]) ** 2).sum(1)
    out["var_h"], out["var_v"] = (var["north"] + var["east"]) / 2, var["climb"]
    return out


def fuse(base, road, alt, t, floor_nm, grow_nm, floor_ft, grow_ft, doubt_kt, doubt_fpm):
    """The filter's prediction `base` (dict as from kalman.ahead) combined with the road's.

    The road's error: a floor, growing per minute, or the disagreement seen, the more aircraft the more
    it counts. doubt_kt, doubt_fpm: extra error of `base` where a road is known (per sqrt(s)), because the
    road shows turns and level changes that the filter cannot see coming."""
    n = road["n"][:, None]
    m = t / 60
    rh = floor_nm ** 2 + (n * road["var_h"] + 2 * (grow_nm * m) ** 2) / (n + 2)
    rv = floor_ft ** 2 + (n * road["var_v"] + 2 * (grow_ft * m) ** 2) / (n + 2)
    bh = base["var_h"] + doubt_kt ** 2 * t ** 3 / 3 / 3600 ** 2
    bv = base["var_v"] + doubt_fpm ** 2 * t ** 3 / 3 / 3600
    kh, kv = np.where(n > 0, bh / (bh + rh), 0.0), np.where(n > 0, bv / (bv + rv), 0.0)
    return {"north": base["north"] + kh * (road["north"] - base["north"]),
            "east": base["east"] + kh * (road["east"] - base["east"]),
            "alt_ft": base["alt_ft"] + kv * (alt[:, None] + road["climb"] - base["alt_ft"]),
            "var_h": np.where(n > 0, bh * (1 - kh), base["var_h"]), "var_v": np.where(n > 0, bv * (1 - kv), base["var_v"])}
