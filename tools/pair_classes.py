#!/usr/bin/env python3
"""Labels for pairs of aircraft at one moment: what kind of encounter is this?

Used by tools/step0_breakdown.py to sort autopilot's false alarms on Nov 19, and
meant for the descriptive strata of the fair test (at least one airline aircraft,
adjacent finals, near the boundary, GA-GA). Labels describe; they never change a
risk and never hide a pair.

Every rule is written here. They were set before counting (TEAM_STATUS.md, debate
verdict in the project notes), except "final", whose direction test was added after
review (docs/step0.md):

  final          both aircraft on a published final approach: within FINAL_NM of a
                 final segment of results/routes.csv, within FINAL_RANGE_NM of
                 that procedure's airport, and tracking within FINAL_DEG of the
                 segment's course towards the runway (so departures climbing out
                 the other way and aircraft crossing the line don't count)
                 ("parallel/same final"; the "adjacent finals" stratum).
  dep_arr        one climbing, one descending (|vertical rate| > CLIMB_FPM), both
                 within HUB_NM of O'Hare or Midway and below HUB_CEILING_FT.
  in_trail       tracks within TRAIL_DEG of each other.
  level_off      one aircraft climbing or descending (> CLIMB_FPM) towards a selected
                 altitude at least LEVEL_FT from the other aircraft's altitude.
  update_gap     either aircraft's latest position older than GAP_S.
  eligibility    either aircraft near the low-pair rule in risk/ground.py: within
                 EDGE_FT of 1,000 ft above an airport (inside 5.5 NM), within EDGE_NM
                 of 5 NM from one (below 1,300 ft), or within GROUND_EDGE_FT of the
                 150 ft on-ground height.
  near_boundary  what really happened came within 0.5 NM / 300 ft of the volume
                 (closest distance < radius + 0.5 NM with height difference there
                 < vertical + 300 ft).
  ga             either aircraft general aviation: an N-number callsign, or no
                 airline callsign and emitter category A1 (light).
  airline        either aircraft has an airline callsign (three letters, then a digit),
                 not counting business-jet operators (BIZJET: NetJets, Flexjet ...).
                 Canadian and military callsigns are neither airline nor GA unless
                 they send category A1.
  ga_ga          both general aviation.

PRIORITY and PRIORITY_ALT give the two frozen orders for "first class that fits".
Nothing here reads December.
"""

from __future__ import annotations

import os
import re
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "risk"))
import ground  # noqa: E402

NS = 1_000_000_000
NM_PER_DEG = 60.0
FINAL_NM, FINAL_RANGE_NM, FINAL_DEG = 0.3, 8.0, 30.0
CLIMB_FPM, HUB_NM, HUB_CEILING_FT = 500.0, 10.0, 10_000.0
TRAIL_DEG, LEVEL_FT, GAP_S = 20.0, 1_000.0, 10.0
EDGE_FT, EDGE_NM, GROUND_EDGE_FT = 300.0, 0.5, 100.0
BOUNDARY_NM, BOUNDARY_FT = 0.5, 300.0
HUBS = ("ORD", "MDW")

PRIORITY = ["final", "dep_arr", "in_trail", "level_off", "update_gap", "eligibility", "near_boundary", "ga"]
PRIORITY_ALT = ["near_boundary", "eligibility", "update_gap", "final", "dep_arr", "in_trail", "level_off", "ga"]
FIXABLE = {"final", "dep_arr", "in_trail", "level_off"}  # geometry a rule could predict

AIRLINE = re.compile(r"^[A-Z]{3}[0-9]")
# fractional and charter business-jet operators: three-letter codes, but not airlines
BIZJET = {"EJA", "EJM", "LXJ", "JRE", "XOJ", "VJT", "TWY", "JTL"}
N_NUMBER = re.compile(r"^N[0-9][0-9A-Z]{0,4}$")


def at(track, t_s):
    """Latest values at or before each time in t_s (NaN before the first), and their age in seconds."""
    times, vals = track
    k = np.searchsorted(times, np.asarray(t_s, np.int64) * NS, side="right") - 1
    ok = k >= 0
    out = np.full((len(k), vals.shape[1]), np.nan)
    age = np.full(len(k), np.inf)
    out[ok] = vals[k[ok]]
    age[ok] = np.asarray(t_s)[ok] - times[k[ok]] / NS
    return out, age


def states(icao, t_s, pos, vel, targets):
    """lat, lon, alt, gs, track, vrate, selected altitude and position age per (icao, t_s)."""
    n = len(icao)
    out = {c: np.full(n, np.nan) for c in ("lat", "lon", "alt", "gs", "track", "vrate", "sel_alt")}
    out["age"] = np.full(n, np.inf)
    t_s = np.asarray(t_s, np.int64)
    for ic, rows in pd.Series(np.arange(n)).groupby(np.asarray(icao)).groups.items():
        rows = np.asarray(rows)
        if ic in pos:
            v, out["age"][rows] = at(pos[ic], t_s[rows])
            out["lat"][rows], out["lon"][rows], out["alt"][rows] = v.T
        if ic in vel:
            v, _ = at(vel[ic], t_s[rows])
            out["gs"][rows], out["track"][rows], out["vrate"][rows] = v.T
        if ic in targets:
            v, _ = at(targets[ic], t_s[rows])
            out["sel_alt"][rows] = np.where(v[:, 0] > 0, v[:, 0], np.nan)
    return pd.DataFrame(out)


def final_segments(routes: pd.DataFrame, airports: pd.DataFrame):
    """Straight pieces of every published final: (lat1, lon1, lat2, lon2, airport lat, airport lon)."""
    f = routes[(routes.segment == "final") & (routes.on_path == 1)].dropna(subset=["lat", "lon"])
    # routes.csv names airports by ICAO code (KORD), airports.csv by FAA code (ORD) with icao_id beside it
    where = pd.concat([airports.dropna(subset=["icao_id"]).set_index("icao_id")[["lat", "lon"]],
                       airports.set_index("faa_id")[["lat", "lon"]]])
    where = where[~where.index.duplicated()]
    rows = []
    for (ap, *_), g in f.sort_values("seq").groupby(["airport", "procedure", "runway", "transition"], dropna=False):
        if ap not in where.index or len(g) < 2:
            continue
        a = g[["lat", "lon"]].to_numpy()
        for p, q in zip(a[:-1], a[1:]):
            if not np.allclose(p, q):
                rows.append([*p, *q, *where.loc[ap]])
    return np.array(rows).reshape(-1, 6)


def _flat(lat0, lat, lon):
    return np.column_stack([(lon) * NM_PER_DEG * np.cos(np.radians(lat0)), lat * NM_PER_DEG])


def on_final(lat, lon, seg, track=None):
    """True where a point is within FINAL_NM of a final piece and FINAL_RANGE_NM of its airport,
    and (when `track` is given) heading along it towards the runway within FINAL_DEG."""
    out = np.zeros(len(lat), bool)
    if not len(seg):
        return out
    lat0 = 41.9
    p = _flat(lat0, lat, lon)
    a, b, ap = _flat(lat0, seg[:, 0], seg[:, 1]), _flat(lat0, seg[:, 2], seg[:, 3]), _flat(lat0, seg[:, 4], seg[:, 5])
    for c in range(0, len(p), 2000):
        q = p[c:c + 2000, None, :]
        ab = b - a
        u = np.clip(((q - a) * ab).sum(-1) / np.maximum((ab * ab).sum(-1), 1e-12), 0, 1)
        d = np.hypot(*(q - (a + u[..., None] * ab)).transpose(2, 0, 1))
        r = np.hypot(*(q - ap).transpose(2, 0, 1))
        ok = (d < FINAL_NM) & (r < FINAL_RANGE_NM)
        if track is not None:
            course = np.degrees(np.arctan2(ab[:, 0], ab[:, 1])) % 360          # east, north -> bearing
            off = np.abs((track[c:c + 2000, None] - course[None, :] + 180) % 360 - 180)
            ok &= off < FINAL_DEG
        out[c:c + 2000] = ok.any(axis=1)
    return out


def ga_or_airline(icao, aircraft: pd.DataFrame):
    a = aircraft.set_index("icao_hex")
    cs = a.callsign.reindex(icao).fillna("").str.strip().str.upper().to_numpy()
    cat = a.category.reindex(icao).fillna("").astype(str).to_numpy()
    airline = np.array([bool(AIRLINE.match(c)) and not N_NUMBER.match(c) and c[:3] not in BIZJET for c in cs])
    ga = np.array([bool(N_NUMBER.match(c)) for c in cs]) | (~airline & (cat == "A1"))
    return ga, airline


def label(rows: pd.DataFrame, pos, vel, targets, aircraft, routes, airports_csv, airports_cifp,
          radius_nm=1.0, vertical_ft=850.0) -> pd.DataFrame:
    """Boolean label columns for `rows` (icao1, icao2, t_s, and min_range_nm, dz_at_min_ft from
    verify/forecast_check.observe)."""
    t = rows.t_s.to_numpy()
    A = states(rows.icao1.to_numpy(), t, pos, vel, targets)
    B = states(rows.icao2.to_numpy(), t, pos, vel, targets)
    seg = final_segments(routes, airports_csv)
    hubs = airports_csv.set_index("faa_id").loc[list(HUBS), ["lat", "lon"]].to_numpy()

    def hub_nm(s):
        dn = (s.lat.to_numpy()[:, None] - hubs[:, 0]) * NM_PER_DEG
        de = (s.lon.to_numpy()[:, None] - hubs[:, 1]) * NM_PER_DEG * np.cos(np.radians(hubs[:, 0]))
        return np.hypot(dn, de).min(axis=1)

    out = pd.DataFrame(index=rows.index)
    out["final"] = (on_final(A.lat.to_numpy(), A.lon.to_numpy(), seg, A.track.to_numpy())
                    & on_final(B.lat.to_numpy(), B.lon.to_numpy(), seg, B.track.to_numpy()))
    up = lambda s: s.vrate.to_numpy() > CLIMB_FPM  # noqa: E731
    down = lambda s: s.vrate.to_numpy() < -CLIMB_FPM  # noqa: E731
    near_hub = (hub_nm(A) < HUB_NM) & (hub_nm(B) < HUB_NM) & (A.alt.to_numpy() < HUB_CEILING_FT) & (B.alt.to_numpy() < HUB_CEILING_FT)
    out["dep_arr"] = near_hub & ((up(A) & down(B)) | (down(A) & up(B)))
    dtrk = np.abs((A.track.to_numpy() - B.track.to_numpy() + 180) % 360 - 180)
    out["in_trail"] = dtrk < TRAIL_DEG

    def levels(s, o):  # s moves towards a selected altitude that stays LEVEL_FT clear of o
        moving = np.abs(s.vrate.to_numpy()) > CLIMB_FPM
        towards = np.sign(s.sel_alt.to_numpy() - s.alt.to_numpy()) == np.sign(s.vrate.to_numpy())
        return moving & towards & (np.abs(s.sel_alt.to_numpy() - o.alt.to_numpy()) >= LEVEL_FT)
    out["level_off"] = levels(A, B) | levels(B, A)
    out["update_gap"] = (A.age.to_numpy() > GAP_S) | (B.age.to_numpy() > GAP_S)

    corr = ground.pressure_correction(targets, t)
    edge = np.zeros(len(rows), bool)
    for s in (A, B):
        h, nm = ground.above_ground(airports_cifp, s.lat.to_numpy(), s.lon.to_numpy(), s.alt.to_numpy(), corr)
        edge |= (np.abs(h - ground.LOW_FT) < EDGE_FT) & (nm < ground.NEAR_NM + EDGE_NM)
        edge |= (np.abs(nm - ground.NEAR_NM) < EDGE_NM) & (h < ground.LOW_FT + EDGE_FT)
        edge |= np.abs(h - ground.ON_GROUND_FT) < GROUND_EDGE_FT
    out["eligibility"] = edge
    out["near_boundary"] = ((rows.min_range_nm.to_numpy() < radius_nm + BOUNDARY_NM)
                            & (rows.dz_at_min_ft.to_numpy() < vertical_ft + BOUNDARY_FT))
    ga1, al1 = ga_or_airline(rows.icao1.to_numpy(), aircraft)
    ga2, al2 = ga_or_airline(rows.icao2.to_numpy(), aircraft)
    out["ga"], out["airline"], out["ga_ga"] = ga1 | ga2, al1 | al2, ga1 & ga2
    return out


def first_class(labels: pd.DataFrame, order) -> pd.Series:
    """The first label in `order` that is true, else 'other'."""
    out = pd.Series("other", index=labels.index, dtype=object)
    for c in reversed(order):
        out[labels[c].to_numpy()] = c
    return out
