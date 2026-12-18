#!/usr/bin/env python3
"""How closely do arrivals and departures at O'Hare and Midway follow the published
routes in routes.csv (tools/routes.py)?

    python3 tools/routes_check.py PARQUET_DIR routes.csv --from 2026-11-19T15:30Z --until 2026-11-20T18:30Z
        [-o OUT_DIR | -o OUT_FILE.txt]

Only reads the recording; scores nothing. For each aircraft that comes within
2.5 NM of the airport below 1,500 ft above it, the 25 minutes before (an arrival,
if it was more than 15 NM away in that time) and the 20 minutes after (a
departure, likewise) are taken, one position per 10 s. Each position's
cross-track distance to the nearest published leg is reported by distance from
the airport, for each kind of route (missed approaches left out). Two comparisons:
departures, which should not follow arrival routes, and chance: the share of
points spread evenly over the same ring that fall as close to a published leg
(20,000 points per ring, fixed seed). Routes crowd together near the airport, so
chance is high there and the arrivals only say something where they beat it.

Prints the tables and writes OUT_DIR/routes_check.txt (or OUT_FILE.txt).
"""
import argparse
import os
import sys

import numpy as np
import pandas as pd

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "risk"))
import collision_risk as cr  # noqa: E402

# airport reference point (CIFP) and field elevation, ft
APTS = {"KORD": (41.9769403, -87.9081497, 680), "KMDW": (41.7859722, -87.7524167, 620)}
RINGS = [0, 3, 8, 15, 30, 45, 60]
CHANCE_POINTS = 20_000
EVENT_COLUMNS = ["icao", "x", "y", "r", "alt", "ev"]


def xy(lat, lon, ref):
    return (np.asarray(lon) - ref[1]) * 60 * np.cos(np.radians(ref[0])), (np.asarray(lat) - ref[0]) * 60


def segments(r, ref):
    segs = []
    for _, g in r.groupby(["procedure", "route_type", "transition"], dropna=False, sort=False):
        g = g[g.on_path == 1].sort_values("seq")
        x, y = xy(g.lat.to_numpy(), g.lon.to_numpy(), ref)
        for i in range(len(g) - 1):
            if (x[i], y[i]) != (x[i + 1], y[i + 1]):
                segs.append((x[i], y[i], x[i + 1], y[i + 1], g.procedure.iloc[0]))
    return segs


def seg_dist(px, py, segs):
    """(n, m) distances from n points to m segments."""
    a = np.array([[s[0], s[1], s[2], s[3]] for s in segs])
    ax, ay, bx, by = (a[:, i][None, :] for i in range(4))
    dx, dy = bx - ax, by - ay
    t = np.clip(((px[:, None] - ax) * dx + (py[:, None] - ay) * dy) / np.maximum(dx * dx + dy * dy, 1e-12), 0, 1)
    return np.hypot(px[:, None] - (ax + t * dx), py[:, None] - (ay + t * dy))


def nearest(px, py, segs, chunk=2000):
    """Distance from each point to the nearest of segs, in chunks to bound memory."""
    px, py = np.asarray(px, float), np.asarray(py, float)
    if not segs:
        return np.full(len(px), np.inf)
    return np.concatenate([seg_dist(px[i:i + chunk], py[i:i + chunk], segs).min(1)
                           for i in range(0, len(px), chunk)] or [np.empty(0)])


def chance(segs, rings=RINGS, n=CHANCE_POINTS, seed=421):
    """{(r0, r1): (share within 0.5 NM, share within 1 NM)} of n points spread uniformly
    over each ring around the airport: how often 'near a published leg' happens anyway."""
    rng = np.random.default_rng(seed)
    out = {}
    for r0, r1 in zip(rings[:-1], rings[1:]):
        r = np.sqrt(rng.uniform(r0 * r0, r1 * r1, n))
        a = rng.uniform(0, 2 * np.pi, n)
        d = nearest(r * np.cos(a), r * np.sin(a), segs)
        out[(r0, r1)] = (float(np.mean(d < 0.5)), float(np.mean(d < 1)))
    return out


def load(pq, t_from, t_until):
    parts = []
    edges = list(pd.date_range(t_from, t_until, freq="3h"))
    if edges and edges[-1] < pd.Timestamp(t_until):
        edges.append(pd.Timestamp(t_until))
    for a, b in zip(edges[:-1], edges[1:]):
        pos, _ = cr.load_tracks(pq, a, b)
        if pos.empty:
            continue
        keep = np.zeros(len(pos), bool)
        for ref in APTS.values():
            x, y = xy(pos.lat, pos.lon, ref)
            keep |= (np.hypot(x, y) < 62) & (pos.alt_ft < 20000)
        p = pos.loc[keep, ["icao", "t", "lat", "lon", "alt_ft"]].copy()
        p["s"] = (p.t.astype("int64") // 10**10)  # 10 s bins
        p = p.sort_values("t").drop_duplicates(["icao", "s"])
        parts.append(p)
    if not parts:
        return pd.DataFrame(columns=["icao", "t", "lat", "lon", "alt_ft", "s"])
    return pd.concat(parts, ignore_index=True)


def clean(g):
    """Drop single reports that jump away from both neighbours (decoding glitches)."""
    x, y = g.lon.to_numpy() * 45, g.lat.to_numpy() * 60
    j = np.hypot(np.diff(x), np.diff(y))
    bad = np.zeros(len(g), bool)
    if len(g) > 2:
        bad[1:-1] = (j[:-1] > 5) & (j[1:] > 5)
    return g[~bad]


def events(d, name, ref):
    """Arrival and departure tracks: within 2.5 NM of the airport below 1,500 ft above it,
    having been (arrival) or then being (departure) more than 15 NM away within 20 min."""
    arr, dep = [], []
    for ic, g in d.groupby("icao"):
        g = clean(g.sort_values("t"))
        x, y = xy(g.lat.to_numpy(), g.lon.to_numpy(), ref)
        r = np.hypot(x, y)
        t = g.t.astype("int64").to_numpy() / 1e9
        low = (r < 2.5) & (g.alt_ft.to_numpy() < ref[2] + 1500)
        if not low.any():
            continue
        idx = np.flatnonzero(low)
        groups = np.split(idx, np.flatnonzero(np.diff(t[idx]) > 600) + 1)
        for k in groups:
            t0, t1 = t[k[0]], t[k[-1]]
            before = (t >= t0 - 1500) & (t < t0)
            after = (t > t1) & (t <= t1 + 1200)
            if before.any() and r[before].max() > 15:
                arr.append(pd.DataFrame({"icao": ic, "x": x[before], "y": y[before], "r": r[before],
                                         "alt": g.alt_ft.to_numpy()[before], "ev": f"{ic}_{int(t0)}"}))
            if after.any() and r[after].max() > 15:
                dep.append(pd.DataFrame({"icao": ic, "x": x[after], "y": y[after], "r": r[after],
                                         "alt": g.alt_ft.to_numpy()[after], "ev": f"{ic}_{int(t1)}"}))
    return (pd.concat(arr, ignore_index=True) if arr else pd.DataFrame(columns=EVENT_COLUMNS),
            pd.concat(dep, ignore_index=True) if dep else pd.DataFrame(columns=EVENT_COLUMNS))


def report(d, routes):
    """The report's lines, from positions d (icao, t, lat, lon, alt_ft) and routes.csv rows."""
    routes = routes[routes.segment != "missed"]
    if d.empty:
        return ["no data: no positions near O'Hare or Midway in this window"]
    lines = []
    for name, ref in APTS.items():
        rr = routes[routes.airport == name]
        S = {"STAR": segments(rr[rr.kind == "STAR"], ref),
             "approach entry": segments(rr[(rr.kind == "APPROACH") & (rr.segment == "transition")], ref),
             "final approach": segments(rr[(rr.kind == "APPROACH") & (rr.segment == "final")], ref),
             "SID": segments(rr[rr.kind == "SID"], ref)}
        S = {k: v for k, v in S.items() if v}
        allsegs = [s for v in S.values() for s in v]
        arr, dep = events(d, name, ref)
        lines.append(f"\n## {name}: {arr.ev.nunique()} arrivals, {dep.ev.nunique()} departures "
                     f"({len(S.get('STAR', []))} STAR, {len(S.get('final approach', []))} final-approach segments)")
        if not allsegs:
            lines.append("no published routes for this airport in the routes file")
            continue
        if arr.empty:
            lines.append("no arrivals in this window")
        base = chance(allsegs)
        for label, tr in (("arrivals", arr), ("departures (should NOT follow arrival roads)", dep)):
            if tr.empty:
                continue
            px, py = tr.x.to_numpy(float), tr.y.to_numpy(float)
            dist = {k: nearest(px, py, v) for k, v in S.items()}
            dist["any published"] = nearest(px, py, allsegs)
            tr = tr.assign(**{f"d_{k}": v for k, v in dist.items()},
                           ring=pd.cut(tr.r.astype(float), RINGS, right=False))
            rows = []
            for ring, g in tr.groupby("ring", observed=True):
                row = {"distance from airport": str(ring), "points": len(g)}
                for k in dist:
                    v = g[f"d_{k}"]
                    row[k] = f"{v.median():.2f} | {np.mean(v < 0.5):.0%} | {np.mean(v < 1):.0%}"
                c5, c1 = base[(int(ring.left), int(ring.right))]
                row["chance (any published)"] = f"- | {c5:.0%} | {c1:.0%}"
                rows.append(row)
            lines.append(f"\n{label}: median NM | share within 0.5 NM | within 1 NM"
                         " (chance: points spread evenly over the ring)")
            lines.append(pd.DataFrame(rows).to_string(index=False))
            if label == "arrivals":
                # per arrival: which STAR, and on which final
                stars = S.get("STAR", [])
                outer = tr[(tr.r >= 25) & (tr.r < 60)]
                if stars and len(outer):
                    dd = seg_dist(outer.x.to_numpy(float), outer.y.to_numpy(float), stars)
                    names = np.array([s[4] for s in stars])
                    best = pd.DataFrame({"ev": outer.ev.to_numpy(), "star": names[dd.argmin(1)], "d": dd.min(1)})
                    per = best.groupby("ev").agg(d=("d", "median"), star=("star", lambda s: s.mode().iat[0]))
                    on = per[per.d < 1.0]
                    lines.append(f"\narrivals seen 25-60 NM out: {len(per)}; median within 1 NM of a STAR: "
                                 f"{len(on)} ({len(on) / max(len(per), 1):.0%}). By STAR: "
                                 + ", ".join(f"{k} {v}" for k, v in on.star.value_counts().items()))
                fin = tr[tr.r < 8]
                if len(fin) and "final approach" in S:
                    per = fin.groupby("ev")["d_final approach"].median()
                    lines.append(f"arrivals seen inside 8 NM: {len(per)}; median within 0.3 NM of a published "
                                 f"final approach: {np.mean(per < 0.3):.0%}, within 0.5 NM: {np.mean(per < 0.5):.0%}")
    return lines


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("parquet_dir")
    ap.add_argument("routes")
    ap.add_argument("--from", dest="t_from", required=True)
    ap.add_argument("--until", required=True)
    ap.add_argument("-o", "--out", default=".", help="folder for routes_check.txt, or a .txt file")
    a = ap.parse_args()
    routes = pd.read_csv(a.routes)
    d = load(a.parquet_dir, a.t_from, a.until)
    text = "\n".join(report(d, routes))
    print(text)
    path = a.out if a.out.endswith(".txt") else os.path.join(a.out, "routes_check.txt")
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text + "\n")


if __name__ == "__main__":
    main()
