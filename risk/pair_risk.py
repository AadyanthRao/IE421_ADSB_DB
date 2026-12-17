"""How likely two filtered aircraft are to come too close in the next 300 s.

The volume is 1 NM sideways and `vertical_ft` up and down. Each aircraft's path and
its likely error come from kalman.ahead or autopilot.ahead, every 5 s up to 300 s.
The pair is judged at its closest point: the moment when the volume is the fewest
likely errors away, or, once it is inside, when the horizontal distance is smallest.

Used by live_engine.py (live) and verify/kalman_compare.py (evaluation), so that what
runs is what was tested.
"""

from __future__ import annotations

import math

import numpy as np

import autopilot
import kalman

TAU = np.arange(0, 301, 5.0)  # seconds ahead at which a pair is examined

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


def volume_probability(d, dz, var_h, var_v, radius_nm=1.0, vertical_ft=1000.0):
    sh, sv = np.sqrt(var_h), np.sqrt(var_v)
    return p_within(d, radius_nm, sh) * (normal_cdf((vertical_ft - dz) / sv) - normal_cdf((-vertical_ft - dz) / sv))


def outlook(st, age, i, j, s: kalman.Settings, chunk: int = 100_000, table=None, vertical_ft: float = 1000.0) -> np.ndarray:
    """One row per pair (rows i, j of `st`): the probability that it is inside the volume at its closest
    point, and that point: seconds from now, distance (NM), height difference (ft)."""
    a = table if table is not None else kalman.ahead(st[:, None, :], age[:, None] + TAU[None, :], s)
    tab = {k: v.astype(np.float32) for k, v in a.items()}
    lat, lon = st[:, 0], st[:, 1]
    out = np.zeros((len(i), 4))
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
        out[c:c + chunk] = np.column_stack([r, TAU[k], d[n, k], dz[n, k]])
    return out


def pair_risk(*args, **kw) -> np.ndarray:
    """The probability alone."""
    return outlook(*args, **kw)[:, 0]


def plan_trust(plans, i, j, follow_alt, follow_head):
    trust = np.where(plans[:, 0] > 0, follow_alt, 1.0) * np.where(np.isnan(plans[:, 2]), 1.0, follow_head)
    return trust[i] * trust[j]


def outlook_with_plans(st, age, i, j, s: kalman.Settings, plans, follow_alt, follow_head, hold_fpm,
                       vertical_ft: float = 1000.0) -> np.ndarray:
    """Two possible futures, weighted: both aircraft follow their settings, or they go on as they are.
    follow_alt, follow_head: how far each kind of setting is trusted. Rows as in `outlook`; the closest
    point is that of the future which adds more to the probability."""
    w = plan_trust(plans, i, j, follow_alt, follow_head)
    out = outlook(st, age, i, j, s, vertical_ft=vertical_ft)
    has = np.flatnonzero((plans[i, 0] > 0) | (plans[j, 0] > 0) | ~np.isnan(plans[i, 2]) | ~np.isnan(plans[j, 2]))
    tab = autopilot.ahead(st[:, None, :], plans[:, None, :], age[:, None] + TAU[None, :], s, hold_fpm)
    follow, go_on, w = outlook(st, age, i[has], j[has], s, table=tab, vertical_ft=vertical_ft), out[has], w[has]
    more = w * follow[:, 0] >= (1 - w) * go_on[:, 0]
    out[has] = np.where(more[:, None], follow, go_on)
    out[has, 0] = w * follow[:, 0] + (1 - w) * go_on[:, 0]
    return out


def pair_risk_with_plans(*args, **kw) -> np.ndarray:
    """The probability alone."""
    return outlook_with_plans(*args, **kw)[:, 0]
