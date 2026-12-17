#!/usr/bin/env python3
"""Closest approach between aircraft, from tracks written by extract_tracks.py.

    python3 verify/pair_cpa.py ../IE421_data/rank1_tracks.jsonl \
        --from 2026-11-20T16:52:30Z --until 2026-11-20T16:55:30Z

For every pair of aircraft in the file it reports the moment they were
closest, the horizontal and vertical separation then, and how long they
stayed within --inside-nm.

Method: each aircraft's reported positions are put on a common 1-second grid
by straight-line interpolation in time. A grid second is used for an aircraft
only if it lies between two real position reports no more than --max-gap
seconds apart, so nothing is invented across a reception gap. The report
states how many real positions and what worst gap stand behind each result.

Altitudes are the barometric altitudes the aircraft broadcast (25 ft steps),
so the vertical figure is a difference of two pressure altitudes.
"""

from __future__ import annotations

import argparse
import itertools
import json
import sys

import numpy as np
import pandas as pd

FT_PER_NM = 6076.12


def load(path: str) -> pd.DataFrame:
    rows = []
    with open(path) as f:
        for line in f:
            r = json.loads(line)
            # a position without an altitude would blank its neighbours when interpolated
            if all(r.get(k) is not None for k in ("icao", "latitude", "longitude", "altitude")):
                rows.append((r["icao"], r["t_utc"], r["latitude"], r["longitude"], r["altitude"]))
    d = pd.DataFrame(rows, columns=["icao", "t", "lat", "lon", "alt"])
    # ISO8601: a time landing on a whole second is written without a fraction
    d["t"] = pd.to_datetime(d.t, utc=True, format="ISO8601")
    return d.sort_values(["icao", "t"]).drop_duplicates(["icao", "t"])


def to_utc(text: str) -> pd.Timestamp:
    """Parse a time given with Z, an offset, or nothing (taken as UTC)."""
    t = pd.Timestamp(text)
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


def on_grid(track: pd.DataFrame, grid: pd.DatetimeIndex, max_gap_s: float) -> pd.DataFrame:
    """Interpolate one aircraft onto `grid`; NaN wherever the bracketing reports are too far apart."""
    out = pd.DataFrame(index=grid, columns=["lat", "lon", "alt"], dtype=float)
    if len(track) < 2:
        return out  # nothing to interpolate between (also covers an aircraft with no track)
    # pin the unit: pandas may store timestamps in s, ms, us or ns, and a raw
    # integer view would silently change the meaning of --max-gap
    t = track.t.dt.as_unit("ns").astype("int64").to_numpy() / 1e9
    g = grid.as_unit("ns").astype("int64").to_numpy() / 1e9
    nxt = np.searchsorted(t, g, side="left")
    ok = (nxt > 0) & (nxt < len(t))
    exact = (nxt < len(t)) & (t[np.minimum(nxt, len(t) - 1)] == g)
    gap = np.full(len(g), np.inf)
    gap[ok] = t[nxt[ok]] - t[nxt[ok] - 1]
    use = exact | (ok & (gap <= max_gap_s))
    for c in ("lat", "lon", "alt"):
        v = track[c].to_numpy(dtype=float)
        out[c] = np.where(use, np.interp(g, t, v), np.nan)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tracks", help="JSONL from extract_tracks.py")
    ap.add_argument("--from", dest="t_from", required=True, help="UTC, e.g. 2026-11-20T16:52:30Z")
    ap.add_argument("--until", dest="t_until", required=True)
    ap.add_argument("--max-gap", type=float, default=10.0, help="longest reception gap to interpolate across, s")
    ap.add_argument("--inside-nm", type=float, default=0.5)
    a = ap.parse_args()

    d = load(a.tracks)
    grid = pd.date_range(to_utc(a.t_from), to_utc(a.t_until), freq="1s")
    tracks, info = {}, {}
    for icao, tr in d.groupby("icao"):
        tracks[icao] = on_grid(tr, grid, a.max_gap)
        w = tr[(tr.t >= grid[0]) & (tr.t <= grid[-1])]
        worst = w.t.diff().dt.total_seconds().max() if len(w) > 1 else float("nan")
        info[icao] = (len(w), worst)
        print(f"{icao}: {len(w)} position reports in window, worst gap between them {worst:.1f} s, "
              f"{int(tracks[icao].lat.notna().sum())}/{len(grid)} grid seconds usable")

    print()
    for a_id, b_id in itertools.combinations(sorted(tracks), 2):
        A, B = tracks[a_id], tracks[b_id]
        mid_lat = np.radians(np.nanmean([A.lat.mean(), B.lat.mean()]))
        north = (A.lat - B.lat) * 60 * FT_PER_NM
        east = (A.lon - B.lon) * 60 * FT_PER_NM * np.cos(mid_lat)
        rng = np.hypot(north, east).dropna()
        if rng.empty:
            print(f"{a_id} - {b_id}: no second where both have a usable position")
            continue
        when = rng.idxmin()
        dz = A.alt[when] - B.alt[when]
        inside = int((rng < a.inside_nm * FT_PER_NM).sum())
        print(f"{a_id} - {b_id}: closest {when:%H:%M:%S} UTC, horizontal {rng[when]:.0f} ft "
              f"({rng[when] / FT_PER_NM:.3f} NM), vertical {dz:+.0f} ft, "
              f"{inside} s within {a.inside_nm} NM, compared over {len(rng)} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
