#!/usr/bin/env python3
"""Independently re-check a collision-risk ranking and label each pair.

    python3 verify/audit_pairs.py results/risk_top200_first26h.csv \
        ../IE421_data/top200_tracks.jsonl -o ../IE421_data/audit_top200.csv

Inputs
  ranking   CSV written by risk/collision_risk.py (one row per aircraft pair)
  tracks    JSONL from verify/extract_tracks.py --compact for the aircraft in
            that ranking. These positions come from pyModeS, a different
            decoder from the one the ranking was built with.

For every pair it does two separate jobs:

1. CHECK. At the moment the ranking says the pair was closest
   (t_min_range), work out the separation from the independently decoded
   tracks and compare it with the ranking's own figures (min_range_nm,
   dz_at_min_range_ft):

     agrees                  same separation, within the tolerances
     disagrees: ...          both have fresh reports yet the numbers differ:
                             a lead on a bug in a decoder or in the ranking
     ranking dead-reckoned   the tracks have no position report within
                             --max-gap seconds either side of that moment,
                             but do have one up to --rank-max-age seconds
                             before it. The ranking carries each aircraft's
                             last report forward in a straight line for up
                             to that long, so its figure here is an
                             extrapolation, not a measurement, and cannot
                             be confirmed
     no position in tracks   the tracks have no position at all within
                             --rank-max-age seconds before that moment, yet
                             the ranking has one: the two decoders disagree
                             about what was received. A lead.
     cannot check            too little track data, or the ranking row is
                             missing its closest-approach figures

   Separately it reports the closest approach seen in the tracks on a 1 s
   grid (the ranking samples every 5 s), which can be closer.

2. LABEL. Say what kind of situation it was, so normal traffic can be
   separated from the pairs worth a human look. First rule that fits wins:

     no data             too few seconds where both aircraft have positions
     formation           same heading and speed, close together for a long time
     close pass          measured inside --close-nm and --close-ft at the same time
     parallel approach   both low near a major airport, same heading, side by side
     never close         never inside the alert volume at all (prediction only)
     vertical 1000 ft    never closer than ~1000 ft vertically while inside 1 NM
     vertical 500 ft     never closer than ~500 ft vertically while inside 1 NM
     airfield traffic    both low and near the same small airfield
     unexplained         none of the above: look at this one

Every threshold is a command-line option. Airport positions are a small
built-in table of approximate coordinates (good to about a mile); pass
--airports FILE.csv (code,lat,lon,major) to replace it.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pair_cpa import FT_PER_NM, on_grid  # noqa: E402

# code: (lat, lon, is_major). Approximate; used only with radii of 5 NM or more.
AIRPORTS = {
    "ORD": (41.9786, -87.9048, True), "MDW": (41.7868, -87.7522, True),
    "DPA": (41.9078, -88.2486, False), "ARR": (41.7719, -88.4757, False),
    "DKB": (41.9338, -88.7057, False), "LOT": (41.6073, -88.0962, False),
    "JOT": (41.5178, -88.1755, False), "PWK": (42.1142, -87.9015, False),
    "GYY": (41.6163, -87.4128, False), "1C5": (41.6960, -88.1292, False),
    "C09": (41.4254, -88.4187, False), "RFD": (42.1954, -89.0972, False),
    "UGN": (42.4222, -87.8679, False), "06C": (41.9893, -88.1012, False),
    "LL10": (41.7348, -88.2034, False), "IGQ": (41.5349, -87.5295, False),
    "C56": (41.3776, -87.6814, False), "IKK": (41.0714, -87.8463, False),
}


def heading_diff(a: float, b: float) -> float:
    """Smallest angle between two headings, 0..180 degrees."""
    d = abs(a - b) % 360.0
    return 360.0 - d if d > 180.0 else d


def dist_nm(lat1, lon1, lat2, lon2) -> float:
    """Flat-earth distance; fine for the tens of miles used here."""
    north = (lat1 - lat2) * 60.0
    east = (lon1 - lon2) * 60.0 * np.cos(np.radians((lat1 + lat2) / 2.0))
    return float(np.hypot(north, east))


def nearest_airport(lat: float, lon: float, airports=AIRPORTS, major_only=False):
    """(code, distance NM) of the nearest airport, or (None, inf)."""
    best = (None, float("inf"))
    for code, (alat, alon, major) in airports.items():
        if major_only and not major:
            continue
        d = dist_nm(lat, lon, alat, alon)
        if d < best[1]:
            best = (code, d)
    return best


def aircraft_class(callsign) -> str:
    """'private' for US N-number callsigns, 'operator' for airline-style ones."""
    s = str(callsign or "").strip().upper()
    if not s or s == "NAN":
        return "unknown"
    if re.fullmatch(r"N\d[0-9A-Z]{0,4}", s):
        return "private"
    if re.fullmatch(r"[A-Z]{3}\d[0-9A-Z]{0,4}", s):
        return "operator"
    return "other"


def label_pair(m: dict, o) -> str:
    """Pure labelling rule. `m` holds the measured facts for one pair, `o` the thresholds."""
    if m["seconds_compared"] < o.min_seconds:
        return "no data"
    same_way = (m["heading_diff_deg"] is not None and m["heading_diff_deg"] <= o.same_heading_deg)
    same_speed = (m["speed_diff_kt"] is not None and m["speed_diff_kt"] <= o.same_speed_kt)
    if same_way and same_speed and m["seconds_within_formation"] >= o.formation_s:
        return "formation"
    if m["seconds_close"] > 0:
        return "close pass"
    if (same_way and m["major_airport"] is not None and m["major_airport_nm"] <= o.approach_nm
            and m["max_alt_ft"] <= o.approach_alt_ft and m["min_range_nm"] >= o.parallel_min_nm):
        return "parallel approach"
    if m["seconds_inside"] == 0:
        return "never close"
    if m["min_abs_dz_inside_ft"] >= o.ifr_dz_ft:
        return "vertical 1000 ft"
    if m["min_abs_dz_inside_ft"] >= o.vfr_dz_ft:
        return "vertical 500 ft"
    if (m["small_airport"] is not None and m["small_airport_nm"] <= o.airfield_nm
            and m["max_alt_ft"] <= o.airfield_alt_ft):
        return "airfield traffic"
    return "unexplained"


def check_pair(m: dict, rank_row, o) -> str:
    """Compare the independent measurement with the ranking's own numbers,
    both taken at the moment the ranking calls the closest (t_min_range)."""
    if m["seconds_compared"] < o.min_seconds:
        return "cannot check"
    ranked = (getattr(rank_row, "min_range_nm", None), getattr(rank_row, "dz_at_min_range_ft", None))
    if any(v is None or pd.isna(v) for v in ranked) or not m["has_ranked_moment"]:
        return "cannot check"
    if m["gap_at_ranked_s"] > o.max_gap:
        return "ranking dead-reckoned" if m["age_at_ranked_s"] <= o.rank_max_age else "no position in tracks"
    if m["range_at_ranked_nm"] is None:
        return "cannot check"
    d_range = m["range_at_ranked_nm"] - float(rank_row.min_range_nm)
    d_dz = abs(m["dz_at_ranked_ft"]) - abs(float(rank_row.dz_at_min_range_ft))
    if abs(d_range) > o.tol_range_nm:
        return "disagrees: range"
    if abs(d_dz) > o.tol_dz_ft:
        return "disagrees: vertical"
    return "agrees"


def bracket_gap_s(p: pd.DataFrame | None, when: pd.Timestamp) -> float:
    """Seconds between the position reports just before and just after `when`
    (0 if a report lands exactly on it, inf if `when` is outside the track)."""
    if p is None or p.empty:
        return float("inf")
    t = p.t.astype("int64").to_numpy()
    w = when.as_unit("ns").value
    i = int(np.searchsorted(t, w, side="left"))
    if i < len(t) and t[i] == w:
        return 0.0
    if i == 0 or i >= len(t):
        return float("inf")
    return float(t[i] - t[i - 1]) / 1e9


def age_s(p: pd.DataFrame | None, when: pd.Timestamp) -> float:
    """Seconds from the latest position report at or before `when` (inf if none)."""
    if p is None or p.empty:
        return float("inf")
    t = p.t.astype("int64").to_numpy()
    w = when.as_unit("ns").value
    i = int(np.searchsorted(t, w, side="right")) - 1
    return float(w - t[i]) / 1e9 if i >= 0 else float("inf")


def load_tracks(path: str):
    pos, vel = {}, {}
    with open(path) as f:
        for line in f:
            r = json.loads(line)
            ic = r.get("icao")
            if ic is None:
                continue  # a record extract_tracks.py could not decode
            if r.get("latitude") is not None and r.get("longitude") is not None and r.get("altitude") is not None:
                pos.setdefault(ic, []).append((r["t_utc"], r["latitude"], r["longitude"], r["altitude"]))
            if r.get("groundspeed") is not None and r.get("track") is not None:
                vel.setdefault(ic, []).append((r["t_utc"], r["groundspeed"], r["track"], r.get("vertical_rate")))

    def frame(rows, cols):
        d = pd.DataFrame(rows, columns=["t"] + cols)
        # ISO8601: a time landing on a whole second is written without a fraction
        d["t"] = pd.to_datetime(d.t, utc=True, format="ISO8601").dt.as_unit("ns")
        return d.sort_values("t").drop_duplicates("t").reset_index(drop=True)

    return ({k: frame(v, ["lat", "lon", "alt"]) for k, v in pos.items()},
            {k: frame(v, ["gs", "trk", "vr"]) for k, v in vel.items()})


def velocity_at(v: pd.DataFrame | None, when: pd.Timestamp, max_age_s: float):
    """The (groundspeed, track, vertical_rate) report nearest in time to `when`,
    before or after, if it is within max_age_s."""
    if v is None or v.empty:
        return None
    t = v.t.astype("int64").to_numpy()
    w = when.as_unit("ns").value
    i = int(np.argmin(np.abs(t - w)))
    if abs(int(t[i]) - w) / 1e9 > max_age_s:
        return None
    return float(v.gs[i]), float(v.trk[i]), (None if pd.isna(v.vr[i]) else float(v.vr[i]))


def measure(row, pos, vel, o) -> dict:
    a_id, b_id = row.hex1.upper(), row.hex2.upper()
    # Everything is measured around the ranking's closest moment. If the row has
    # none, the riskiest moment is used for labelling only and the check is skipped.
    has_ranked = isinstance(row.t_min_range, str) and bool(row.t_min_range.strip())
    t_rank = pd.Timestamp(row.t_min_range if has_ranked else row.t)
    if t_rank.tzinfo is None:
        t_rank = t_rank.tz_localize("UTC")
    lo = t_rank - pd.Timedelta(seconds=o.window_s)
    hi = t_rank + pd.Timedelta(seconds=o.window_s)
    grid = pd.date_range(lo.floor("s"), hi.ceil("s"), freq="1s").as_unit("ns")
    empty = pd.DataFrame(columns=["t", "lat", "lon", "alt"])
    A = on_grid(pos.get(a_id, empty), grid, o.max_gap)
    B = on_grid(pos.get(b_id, empty), grid, o.max_gap)

    north = (A.lat - B.lat) * 60.0
    east = (A.lon - B.lon) * 60.0 * np.cos(np.radians((A.lat + B.lat) / 2.0))
    rng = np.hypot(north, east)
    dz = A.alt - B.alt
    both = rng.notna() & dz.notna()
    m = {"seconds_compared": int(both.sum()), "has_ranked_moment": has_ranked,
         "age_at_ranked_s": max(age_s(pos.get(a_id), t_rank), age_s(pos.get(b_id), t_rank)),
         "min_range_nm": None, "dz_at_min_ft": None, "t_min": None,
         "seconds_inside": 0, "min_abs_dz_inside_ft": float("inf"), "seconds_within_formation": 0,
         "seconds_close": 0, "range_at_ranked_nm": None, "dz_at_ranked_ft": None,
         "gap_at_ranked_s": max(bracket_gap_s(pos.get(a_id), t_rank), bracket_gap_s(pos.get(b_id), t_rank)),
         "heading_diff_deg": None, "speed_diff_kt": None, "max_alt_ft": None,
         "major_airport": None, "major_airport_nm": float("inf"),
         "small_airport": None, "small_airport_nm": float("inf")}
    if not both.any():
        return m
    rng, dz = rng[both], dz[both]
    when = rng.idxmin()
    at = t_rank.round("s").as_unit("ns")
    if at in rng.index:
        m["range_at_ranked_nm"], m["dz_at_ranked_ft"] = float(rng[at]), float(dz[at])
    inside_h = rng < o.volume_nm
    inside = inside_h & (dz.abs() < o.volume_ft)
    m.update(
        seconds_close=int(((rng < o.close_nm) & (dz.abs() < o.close_ft)).sum()),
        min_range_nm=float(rng[when]), dz_at_min_ft=float(dz[when]), t_min=when,
        seconds_inside=int(inside.sum()),
        min_abs_dz_inside_ft=float(dz.abs()[inside_h].min()) if inside_h.any() else float("inf"),
        seconds_within_formation=int(((rng < o.formation_nm) & (dz.abs() < o.formation_ft)).sum()),
        max_alt_ft=float(max(A.alt[when], B.alt[when])),
    )
    va, vb = velocity_at(vel.get(a_id), when, o.max_gap), velocity_at(vel.get(b_id), when, o.max_gap)
    if va and vb:
        m["heading_diff_deg"] = heading_diff(va[1], vb[1])
        m["speed_diff_kt"] = abs(va[0] - vb[0])
    mid_lat, mid_lon = (A.lat[when] + B.lat[when]) / 2.0, (A.lon[when] + B.lon[when]) / 2.0
    m["major_airport"], m["major_airport_nm"] = nearest_airport(mid_lat, mid_lon, o.airports, major_only=True)
    small = {k: v for k, v in o.airports.items() if not v[2]}
    m["small_airport"], m["small_airport_nm"] = nearest_airport(mid_lat, mid_lon, small)
    return m


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ranking")
    ap.add_argument("tracks")
    ap.add_argument("-o", "--out", required=True)
    ap.add_argument("--airports", dest="airports_file", default=None, help="CSV with columns code,lat,lon,major (0/1)")
    ap.add_argument("--window-s", type=float, default=240.0, help="seconds examined either side of the ranked moment")
    ap.add_argument("--max-gap", type=float, default=10.0, help="longest reception gap to interpolate across, s")
    ap.add_argument("--min-seconds", type=int, default=10, help="fewer common seconds than this = no data")
    ap.add_argument("--close-nm", type=float, default=0.25, help="'close pass' if measured inside this ...")
    ap.add_argument("--close-ft", type=float, default=500.0, help="... and this, at the same second")
    ap.add_argument("--volume-nm", type=float, default=1.0, help="alert volume, horizontal (the ranking's default)")
    ap.add_argument("--volume-ft", type=float, default=1000.0, help="alert volume, vertical")
    ap.add_argument("--same-heading-deg", type=float, default=20.0)
    ap.add_argument("--same-speed-kt", type=float, default=25.0)
    ap.add_argument("--formation-nm", type=float, default=0.5)
    ap.add_argument("--formation-ft", type=float, default=500.0)
    ap.add_argument("--formation-s", type=int, default=90)
    ap.add_argument("--rank-max-age", type=float, default=20.0,
                    help="oldest position the ranking will carry forward (its --max-age)")
    ap.add_argument("--approach-nm", type=float, default=15.0, help="max distance from a major airport")
    ap.add_argument("--approach-alt-ft", type=float, default=6000.0)
    ap.add_argument("--parallel-min-nm", type=float, default=0.4, help="parallel runways are at least this far apart")
    ap.add_argument("--ifr-dz-ft", type=float, default=900.0)
    ap.add_argument("--vfr-dz-ft", type=float, default=450.0)
    ap.add_argument("--airfield-nm", type=float, default=5.0)
    ap.add_argument("--airfield-alt-ft", type=float, default=3000.0)
    ap.add_argument("--tol-range-nm", type=float, default=0.10, help="allowed range difference at the ranked moment")
    ap.add_argument("--tol-dz-ft", type=float, default=150.0)
    return ap


def main() -> int:
    o = build_parser().parse_args()
    if o.airports_file:
        t = pd.read_csv(o.airports_file)
        o.airports = {str(r.code): (float(r.lat), float(r.lon), bool(int(r.major))) for r in t.itertuples()}
    else:
        o.airports = AIRPORTS

    rank = pd.read_csv(o.ranking)
    pos, vel = load_tracks(o.tracks)
    rows = []
    for row in rank.itertuples():
        m = measure(row, pos, vel, o)
        rows.append({
            "rank": row.rank, "callsign1": row.callsign1, "callsign2": row.callsign2,
            "hex1": row.hex1, "hex2": row.hex2, "ranking_kind": row.kind,
            "classes": "/".join(sorted([aircraft_class(row.callsign1), aircraft_class(row.callsign2)])),
            "label": label_pair(m, o), "check": check_pair(m, row, o),
            "ranking_min_range_nm": row.min_range_nm, "tracks_range_at_ranked_nm": m["range_at_ranked_nm"],
            "ranking_dz_ft": row.dz_at_min_range_ft, "tracks_dz_at_ranked_ft": m["dz_at_ranked_ft"],
            "gap_at_ranked_s": m["gap_at_ranked_s"], "age_at_ranked_s": m["age_at_ranked_s"],
            "tracks_min_range_nm": m["min_range_nm"], "tracks_dz_ft": m["dz_at_min_ft"],
            "seconds_close": m["seconds_close"],
            "tracks_t_min": m["t_min"], "seconds_compared": m["seconds_compared"],
            "seconds_inside": m["seconds_inside"], "min_abs_dz_inside_ft": m["min_abs_dz_inside_ft"],
            "seconds_within_formation": m["seconds_within_formation"],
            "heading_diff_deg": m["heading_diff_deg"], "speed_diff_kt": m["speed_diff_kt"],
            "max_alt_ft": m["max_alt_ft"], "major_airport": m["major_airport"],
            "major_airport_nm": m["major_airport_nm"], "small_airport": m["small_airport"],
            "small_airport_nm": m["small_airport_nm"],
        })
    out = pd.DataFrame(rows)
    out.to_csv(o.out, index=False, float_format="%.4f")

    print(f"{len(out)} pairs audited -> {o.out}\n")
    print("What the pairs are:")
    print(out.label.value_counts().to_string(), "\n")
    print("Do independent tracks reproduce the ranking's figures at its closest moment?")
    print(out.check.value_counts().to_string(), "\n")
    cols = ["rank", "callsign1", "callsign2", "classes", "tracks_min_range_nm", "tracks_dz_ft",
            "seconds_inside", "max_alt_ft", "small_airport", "small_airport_nm"]
    print("Close passes and unexplained pairs (worth a human look):")
    print(out[out.label.isin(["close pass", "unexplained"])][["label"] + cols].round(2).to_string(index=False), "\n")
    print("Disagreements (possible bugs):")
    cols = ["rank", "callsign1", "callsign2", "ranking_kind", "check", "ranking_min_range_nm",
            "tracks_range_at_ranked_nm", "ranking_dz_ft", "tracks_dz_at_ranked_ft", "gap_at_ranked_s"]
    print(out[out.check.str.startswith("disagrees")][cols].round(2).to_string(index=False), "\n")
    print("No position in the tracks where the ranking has one (decoders disagree on coverage):")
    print(out[out.check == "no position in tracks"][cols + ["age_at_ranked_s"]].round(2).to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
