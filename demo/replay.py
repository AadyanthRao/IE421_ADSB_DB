#!/usr/bin/env python3
"""Prepare a replay of a few recorded minutes for the warning screen (screen.html).

    python3 demo/replay.py WINDOW ICAO1 ICAO2 "2026-11-24T18:00:28Z" OUT_DIR

WINDOW is the path of a prepared day (NAME.pkl, with NAME.targets next to it, from
verify/kalman_compare.py). The two aircraft are the ones the close-up follows.

Everything shown at a moment is worked out from reports received up to then: positions
(filtered, carried forward by at most 20 s), predicted paths and warnings (autopilot
version). Only the outcome list at the end uses what came later. Aircraft that are
not airline flights get letters instead of their call signs.
"""

from __future__ import annotations

import argparse
import json
import os
import pickle
import re
import shutil
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "verify"), os.path.join(HERE, "..", "risk")]
import autopilot  # noqa: E402
import kalman  # noqa: E402
import kalman_compare as kc  # noqa: E402

WARN = 0.12          # risk from which a pair is shown as a warning: the level used in verify/KALMAN.md
MAX_AGE_S = 20
TRAIL_S = 60


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("window")
    ap.add_argument("icao", nargs=2)
    ap.add_argument("closest")
    ap.add_argument("out")
    ap.add_argument("--parquet", required=True, help="folder with aircraft.parquet, for call signs")
    ap.add_argument("--before", type=int, default=150)
    ap.add_argument("--after", type=int, default=25)
    ap.add_argument("--half-width-nm", type=float, default=24)
    ap.add_argument("--half-height-nm", type=float, default=19)
    a = ap.parse_args()
    with open(os.path.join(HERE, "..", "verify", "kalman_settings.json")) as f:
        own = json.load(f)["autopilot"]
    trust = {k: own.pop(k) for k in ("follow_alt", "follow_head", "hold_fpm")}
    s = kalman.Settings(**own)
    with open(a.window, "rb") as f:  # our own files
        P, V, ev = pickle.load(f)
    with open(a.window[:-4] + ".targets", "rb") as f:
        targets = pickle.load(f)
    end = int(pd.Timestamp(a.closest).timestamp())
    t0, t1 = end - a.before, end + a.after
    t0 -= (t0 - int(ev.t_s.iloc[0])) % 5     # warnings are worked out every 5 s: start on one

    # positions, second by second
    live = {k: v for k, v in P.items() if len(v[0]) and v[0][0] <= t1 * kc.NS and v[0][-1] >= (t0 - TRAIL_S - MAX_AGE_S) * kc.NS}
    sec = np.arange(t0 - TRAIL_S, t1 + 1)
    keys = pd.DataFrame({"icao": np.repeat(list(live), len(sec)), "t_s": np.tile(sec, len(live))})
    st, age = kc.grid_states(live, V, keys, s)
    r = kalman.ahead(st, age, s)
    c = {n: st[:, k] for k, n in enumerate(kalman.COLS)}
    mid = keys.index[(keys.icao == a.icao[0]) & (keys.t_s == end)][0]
    lat0, lon0 = float(c["lat"][mid]), float(c["lon"][mid])
    k = 60 * np.cos(np.radians(lat0))
    keys = keys.assign(x=(c["lon"] - lon0) * k + r["east"], y=(c["lat"] - lat0) * 60 + r["north"], alt=r["alt_ft"],
                       dir=np.degrees(np.arctan2(c["ve"], c["vn"])), ok=(age <= MAX_AGE_S))
    near = keys[keys.ok & (keys.x.abs() < a.half_width_nm) & (keys.y.abs() < a.half_height_nm)]
    seen = near.icao.unique()
    print(f"{len(seen)} aircraft in view")

    # warnings, every 5 s
    q = ev[ev.t_s.between(t0, t1) & ev.icao1.isin(seen) & ev.icao2.isin(seen)].reset_index(drop=True)
    q["t_s"] = q.t_s.astype("int64")
    ks, i, j = kc.aircraft_moments(q)
    st2, age2 = kc.grid_states(P, V, ks, s)
    plans = kc.grid_plans(targets, ks, st2)
    q["risk5"] = kc.pair_risk_with_plans(st2, age2, i, j, s, plans, **trust)
    q["inside"] = q.group == "inside now"
    ahead = np.arange(0, 121, 10.0)
    path = autopilot.ahead(st2[:, None, :], plans[:, None, :], age2[:, None] + ahead, s, trust["hold_fpm"])
    c2 = {n: st2[:, m] for m, n in enumerate(kalman.COLS)}
    px, py = (c2["lon"][:, None] - lon0) * k + path["east"], (c2["lat"][:, None] - lat0) * 60 + path["north"]
    here = set(zip(near.icao, near.t_s))
    q["shown"] = [(x, t) in here and (y, t) in here for x, y, t in zip(q.icao1, q.icao2, q.t_s)]
    assert ((q.t_s - t0) % 5 == 0).all()
    on = q[q.shown & ((q.risk5 >= WARN) | q.inside)]

    calls = pd.read_parquet(os.path.join(a.parquet, "aircraft.parquet"), columns=["icao_hex", "callsign"])
    calls = calls.drop_duplicates("icao_hex").set_index("icao_hex").callsign.fillna("")
    name = {x: calls.get(x, "").strip() for x in seen}
    name = {x: n if re.match(r"^[A-Z]{3}\d", n) else "" for x, n in name.items()}
    first = list(dict.fromkeys(list(a.icao) + [x for row in on.sort_values("t_s").itertuples() for x in (row.icao1, row.icao2)]))
    letters = iter("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
    for x in first:
        name[x] = name.get(x) or f"Plane {next(letters)}"
    num = {x: n for n, x in enumerate(seen)}

    def rnd(v, d=3):
        return [None if not np.isfinite(x) else round(float(x), d) for x in v]
    planes = []
    for x in seen:
        g = keys[keys.icao == x]
        g = g.assign(**{n: g[n].where(g.ok) for n in ("x", "y", "alt", "dir")})
        planes.append({"name": name[x], "x": rnd(g.x), "y": rnd(g.y), "alt": rnd(g.alt, 0), "dir": rnd(g.dir, 0)})
    warn = {}
    for n in on.index:
        row = q.loc[n]
        warn.setdefault(int(row.t_s - t0), []).append(
            {"a": num[row.icao1], "b": num[row.icao2], "risk": round(float(row.risk5), 3), "inside": bool(row.inside),
             "pa": [rnd(px[i[n]], 2), rnd(py[i[n]], 2)], "pb": [rnd(px[j[n]], 2), rnd(py[j[n]], 2)]})

    # what became of each warned pair, in the 5 minutes after its last warning
    outcome = []
    for (x, y), g in on.groupby(["icao1", "icao2"]):
        later = ev[(ev.icao1 == x) & (ev.icao2 == y) & ev.t_s.between(g.t_s.min(), g.t_s.max())]
        w = g[(g.risk5 >= WARN) & ~g.inside]
        came = bool(later.group.isin(["entered", "inside now"]).any())
        unknown = not came and (later.group == "no usable outcome").any()
        warned = len(w) > 0 and (not came or bool((w.group == "entered").any()))
        lead = float(w.t_enter_s[w.group == "entered"].max()) if came and warned else None
        # the model leaves out aircraft below 1,500 ft, so a pair can be inside when it is first looked at
        before = ev[(ev.icao1 == x) & (ev.icao2 == y) & ev.t_s.between(g.t_s.min() - 300, g.t_s.min())].sort_values("t_s")
        late = before.group.iloc[0] == "inside now"
        x, y = sorted((x, y), key=lambda v: name[v])
        outcome.append({"a": num[x], "b": num[y], "late": bool(late), "result": "true" if came else "unknown" if unknown else "false",
                        "warned": warned, "lead": lead, "first": int(g.t_s.min() - t0)})
    outcome.sort(key=lambda o: o["first"])
    for o in outcome:
        print(planes[o["a"]]["name"], "+", planes[o["b"]]["name"], o["result"], "warned" if o["warned"] else "not warned", o["lead"],
              f"first shown at {o['first']} s", "already inside when first checked" if o["late"] else "")
    data = {"start": t0, "seconds": t1 - t0, "trail": TRAIL_S, "lat0": lat0, "lon0": lon0, "half": [a.half_width_nm, a.half_height_nm],
            "warn_at": WARN, "main": [num[x] for x in a.icao], "planes": planes, "warnings": warn, "outcome": outcome}
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "data.js"), "w") as f:
        f.write("window.DATA = " + json.dumps(data, separators=(",", ":")) + ";\n")
    shutil.copy(os.path.join(HERE, "screen.html"), a.out)
    print("open", os.path.join(a.out, "screen.html"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
