#!/usr/bin/env python3
"""Airports, heliports and runways near Chicago, from the FAA's airport database.

    # get the current FAA data (28-day NASR cycle, airport CSV part, about 9 MB)
    python3 tools/airports.py download --dir ~/faa
    # write airports.csv and runways.csv
    python3 tools/airports.py build --nasr ~/faa/<cycle>_APT_CSV.zip -o airports.csv --runways runways.csv
        [--center 41.8781,-87.6298] [--radius-nm 60] [--types A,H,C,G,U,B] [--include-closed]
        [--cifp FAACIFP18]   # optional cross-check of positions and elevations

Source: FAA National Airspace System Resources (NASR) 28-day subscription,
files APT_BASE.csv (one row per landing facility), APT_RWY.csv (runways) and
APT_RWY_END.csv (runway ends). Public data.

"Chicago" is the city centre (41.8781 N, 87.6298 W) unless --center is given;
distance is great-circle in nautical miles.

airports.csv, one row per facility:
  faa_id, icao_id, name, city, state, site_type (airport, heliport, seaplane base,
  gliderport, ultralight, balloonport), use (public/private), status, lat, lon,
  elev_ft (above mean sea level), distance_nm and bearing_deg from the centre,
  mag_var_deg (east positive; mag_var_source "nearest" where the FAA has none
  for that field and the nearest airport's is used), tower, n_runways,
  runway_headings.
  runway_headings lists each runway with the TRUE direction of each end,
  e.g. "04L/22R 039/219; 09C/27C 090/270" (a helipad without a direction: "H1 -").

runways.csv, one row per runway end:
  faa_id, runway, end, true_heading_deg, heading_source, mag_heading_deg,
  length_ft, width_ft, surface, end_lat, end_lon, end_elev_ft.
  heading_source says where the direction came from, best first:
    faa       the FAA's own true alignment of that end
    ends      computed from the two ends' surveyed positions
    number    the runway number x 10 (magnetic) converted to true with the
              airport's magnetic variation: measured against the FAA
              alignments near Chicago, median error 2 deg, 95% within 7 deg
  About two thirds of runway ends (mostly small private fields) have no FAA
  alignment, hence the fallbacks.
"""

from __future__ import annotations

import argparse
import csv
import io
import os
import re
import sys
import urllib.request
import zipfile

import numpy as np
import pandas as pd

CHICAGO = (41.8781, -87.6298)
EARTH_NM = 3440.065
SITE_TYPES = {"A": "airport", "H": "heliport", "C": "seaplane base", "G": "gliderport", "U": "ultralight",
              "B": "balloonport"}
STATUS = {"O": "operational", "CI": "closed indefinitely", "CP": "closed permanently"}
USE = {"PU": "public", "PR": "private"}
NASR_PAGE = "https://www.faa.gov/air_traffic/flight_info/aeronav/aero_data/NASR_Subscription/"


# ---------------------------------------------------------------------------
# geometry
# ---------------------------------------------------------------------------

def distance_nm(lat1, lon1, lat2, lon2):
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dp, dl = p2 - p1, np.radians(np.asarray(lon2) - np.asarray(lon1))
    h = np.sin(dp / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * EARTH_NM * np.arcsin(np.minimum(1.0, np.sqrt(h)))


def bearing_deg(lat1, lon1, lat2, lon2):
    """Initial great-circle bearing from point 1 to point 2, degrees true."""
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dl = np.radians(np.asarray(lon2) - np.asarray(lon1))
    y = np.sin(dl) * np.cos(p2)
    x = np.cos(p1) * np.sin(p2) - np.sin(p1) * np.cos(p2) * np.cos(dl)
    return np.degrees(np.arctan2(y, x)) % 360


# ---------------------------------------------------------------------------
# reading NASR
# ---------------------------------------------------------------------------

def _read(src: str, name: str) -> pd.DataFrame:
    """One CSV from a NASR APT_CSV zip or an unpacked folder (strings only)."""
    if os.path.isdir(src):
        return pd.read_csv(os.path.join(src, name), dtype=str, low_memory=False, encoding="latin-1")
    with zipfile.ZipFile(src) as z:
        member = next((m for m in z.namelist() if os.path.basename(m) == name), None)
        if member is None:
            raise SystemExit(f"{src} has no {name}: is it the APT_CSV part of the NASR subscription?")
        with z.open(member) as f:
            return pd.read_csv(io.TextIOWrapper(f, encoding="latin-1"), dtype=str, low_memory=False)


def num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s, errors="coerce")


def runway_number_heading(end_id: str):
    """Magnetic heading implied by a runway end's number ('04L' -> 40), or None ('H1', 'N', 'NE')."""
    m = re.fullmatch(r"(\d{1,2})[LCRWT]?", str(end_id).strip())
    if not m:
        return None
    n = int(m.group(1))
    return None if not 1 <= n <= 36 else (n * 10) % 360


def build(nasr: str, center=CHICAGO, radius_nm=60.0, types="A,H,C,G,U,B", include_closed=False):
    base = _read(nasr, "APT_BASE.csv")
    rwy = _read(nasr, "APT_RWY.csv")
    ends = _read(nasr, "APT_RWY_END.csv")

    base["lat"], base["lon"] = num(base.LAT_DECIMAL), num(base.LONG_DECIMAL)
    base["distance_nm"] = distance_nm(center[0], center[1], base.lat, base.lon)
    keep = (base.distance_nm <= radius_nm) & base.SITE_TYPE_CODE.isin(types.split(","))
    if not include_closed:
        keep &= base.ARPT_STATUS.eq("O")
    ap = base[keep].copy()
    var = num(ap.MAG_VARN)
    ap["mag_var_deg"] = np.where(ap.MAG_HEMIS.eq("W"), -var, var)  # east positive
    # Small private fields often have no variation on file: use the nearest
    # airport that has one (it changes by about a degree per 100 NM here).
    known = ap[ap.mag_var_deg.notna()]
    ap["mag_var_source"] = np.where(ap.mag_var_deg.notna(), "faa", "nearest")
    if len(known):
        for i in ap.index[ap.mag_var_deg.isna()]:
            d = distance_nm(ap.at[i, "lat"], ap.at[i, "lon"], known.lat, known.lon)
            ap.at[i, "mag_var_deg"] = known.mag_var_deg.iloc[int(np.argmin(d))]

    # ---- runway ends -------------------------------------------------------
    e = ends[ends.SITE_NO.isin(ap.SITE_NO)].copy()
    e = e.merge(rwy[["SITE_NO", "RWY_ID", "RWY_LEN", "RWY_WIDTH", "SURFACE_TYPE_CODE"]],
                on=["SITE_NO", "RWY_ID"], how="left")
    e = e.merge(ap[["SITE_NO", "mag_var_deg"]], on="SITE_NO", how="left")
    e["end_lat"], e["end_lon"] = num(e.LAT_DECIMAL), num(e.LONG_DECIMAL)
    e["true_heading_deg"], e["heading_source"] = num(e.TRUE_ALIGNMENT), np.where(num(e.TRUE_ALIGNMENT).notna(), "faa", "")

    # from the two ends' positions: this end looks along the runway towards the other end
    other = e[["SITE_NO", "RWY_ID", "RWY_END_ID", "end_lat", "end_lon"]].rename(
        columns={"RWY_END_ID": "OTHER_END", "end_lat": "o_lat", "end_lon": "o_lon"})
    pairs = e.merge(other, on=["SITE_NO", "RWY_ID"])
    pairs = pairs[pairs.RWY_END_ID != pairs.OTHER_END]
    pairs = pairs.drop_duplicates(["SITE_NO", "RWY_ID", "RWY_END_ID"])
    comp = pd.Series(bearing_deg(pairs.end_lat, pairs.end_lon, pairs.o_lat, pairs.o_lon), index=pairs.index)
    sep = distance_nm(pairs.end_lat, pairs.end_lon, pairs.o_lat, pairs.o_lon) * 1852
    comp[(sep < 100) | comp.isna()] = np.nan  # less than 100 m apart: not a usable direction
    by_key = dict(zip(zip(pairs.SITE_NO, pairs.RWY_ID, pairs.RWY_END_ID), comp))
    fill = e.true_heading_deg.isna()
    from_ends = pd.Series([by_key.get(k, np.nan) for k in zip(e.SITE_NO, e.RWY_ID, e.RWY_END_ID)], index=e.index)
    use = fill & from_ends.notna()
    e.loc[use, "true_heading_deg"] = from_ends[use].round()
    e.loc[use, "heading_source"] = "ends"

    # from the runway number (magnetic) and the airport's variation
    fill = e.true_heading_deg.isna()
    mag = e.RWY_END_ID.map(runway_number_heading)
    use = fill & mag.notna()
    e.loc[use, "true_heading_deg"] = ((mag[use] + e.loc[use, "mag_var_deg"]) % 360).round()
    e.loc[use, "heading_source"] = "number"

    e["mag_heading_deg"] = ((e.true_heading_deg - e.mag_var_deg) % 360).round()
    e.loc[e.true_heading_deg.isna(), "mag_heading_deg"] = np.nan
    # headings run 001-360 (a north-facing runway is 360, as on charts)
    for c in ("true_heading_deg", "mag_heading_deg"):
        e[c] = e[c] % 360
        e.loc[e[c] == 0, c] = 360.0

    runways = e.merge(ap[["SITE_NO", "ARPT_ID"]], on="SITE_NO", suffixes=("_x", ""))
    runways = pd.DataFrame({
        "faa_id": runways.ARPT_ID, "runway": runways.RWY_ID, "end": runways.RWY_END_ID,
        "true_heading_deg": runways.true_heading_deg, "heading_source": runways.heading_source,
        "mag_heading_deg": runways.mag_heading_deg, "length_ft": num(runways.RWY_LEN),
        "width_ft": num(runways.RWY_WIDTH), "surface": runways.SURFACE_TYPE_CODE,
        "end_lat": runways.end_lat, "end_lon": runways.end_lon, "end_elev_ft": num(runways.RWY_END_ELEV),
    })
    # runways with no end records still get a row (a few heliports / water lanes)
    known = set(zip(runways.faa_id, runways.runway))
    bare = rwy[rwy.SITE_NO.isin(ap.SITE_NO)].merge(ap[["SITE_NO", "ARPT_ID"]], on="SITE_NO", suffixes=("_x", ""))
    bare = bare[[(a, r) not in known for a, r in zip(bare.ARPT_ID, bare.RWY_ID)]]
    if len(bare):
        runways = pd.concat([runways, pd.DataFrame({
            "faa_id": bare.ARPT_ID, "runway": bare.RWY_ID, "end": "", "heading_source": "",
            "length_ft": num(bare.RWY_LEN), "width_ft": num(bare.RWY_WIDTH), "surface": bare.SURFACE_TYPE_CODE})],
            ignore_index=True)
    runways = runways.sort_values(["faa_id", "runway", "end"]).reset_index(drop=True)

    # ---- one line per airport ---------------------------------------------
    def headings(g: pd.DataFrame) -> str:
        parts = []
        for rid, r in g.groupby("runway", sort=True):
            hs = [f"{h:03.0f}" for h in r.true_heading_deg if pd.notna(h)]
            parts.append(f"{rid} {'/'.join(hs) if hs else '-'}")
        return "; ".join(parts)

    summary = runways.groupby("faa_id").apply(headings, include_groups=False) if len(runways) else pd.Series(dtype=str)
    counts = runways.groupby("faa_id").runway.nunique() if len(runways) else pd.Series(dtype=int)
    out = pd.DataFrame({
        "faa_id": ap.ARPT_ID, "icao_id": ap.ICAO_ID.fillna(""), "name": ap.ARPT_NAME, "city": ap.CITY,
        "state": ap.STATE_CODE, "site_type": ap.SITE_TYPE_CODE.map(SITE_TYPES),
        "use": ap.FACILITY_USE_CODE.map(USE), "status": ap.ARPT_STATUS.map(STATUS),
        "lat": ap.lat.round(6), "lon": ap.lon.round(6), "elev_ft": num(ap.ELEV),
        "distance_nm": ap.distance_nm.round(1),
        "bearing_deg": bearing_deg(center[0], center[1], ap.lat, ap.lon).round(0),
        "mag_var_deg": ap.mag_var_deg, "mag_var_source": ap.mag_var_source, "tower": ap.TWR_TYPE_CODE.fillna(""),
    })
    out["n_runways"] = out.faa_id.map(counts).fillna(0).astype(int)
    out["runway_headings"] = out.faa_id.map(summary).fillna("")
    out = out.sort_values(["distance_nm", "faa_id"]).reset_index(drop=True)
    return out, runways


# ---------------------------------------------------------------------------
# cross-check against CIFP
# ---------------------------------------------------------------------------

def cifp_check(out: pd.DataFrame, cifp_path: str) -> str:
    """Compare positions and elevations with the FAA's coded procedures file
    (what risk/ground.py uses). Only airports with instrument procedures are in it."""
    rows = []
    with open(cifp_path, encoding="latin-1") as f:
        for r in f:
            if r[:1] == "S" and r[4:5] == "P" and r[12:13] == "A" and r[21:22] in "01":
                try:
                    lat = (1 if r[32] == "N" else -1) * (int(r[33:35]) + int(r[35:37]) / 60 + int(r[37:41]) / 360000)
                    lon = (1 if r[41] == "E" else -1) * (int(r[42:45]) + int(r[45:47]) / 60 + int(r[47:51]) / 360000)
                    rows.append((r[6:10].strip(), lat, lon, float(r[56:61])))
                except ValueError:
                    continue
    c = pd.DataFrame(rows, columns=["ident", "c_lat", "c_lon", "c_elev"]).drop_duplicates("ident")
    m = out.assign(ident=np.where(out.icao_id != "", out.icao_id, out.faa_id)).merge(c, on="ident")
    if m.empty:
        return "CIFP: no airport in common"
    d_m = distance_nm(m.lat, m.lon, m.c_lat, m.c_lon) * 1852
    d_e = (m.elev_ft - m.c_elev).abs()
    worst = m.assign(d_m=d_m, d_e=d_e).sort_values("d_m").tail(1).iloc[0]
    return (f"CIFP cross-check: {len(m)} airports in both; position difference median {np.median(d_m):.0f} m, "
            f"max {d_m.max():.0f} m ({worst.faa_id}); elevation difference median {np.median(d_e):.1f} ft, "
            f"max {d_e.max():.1f} ft")


# ---------------------------------------------------------------------------
# download
# ---------------------------------------------------------------------------

def download(dest: str, cycle: str | None = None) -> str:
    os.makedirs(dest, exist_ok=True)
    page = urllib.request.urlopen(NASR_PAGE, timeout=60).read().decode("utf-8", "replace")
    cycles = sorted(set(re.findall(r"NASR_Subscription/(\d{4}-\d{2}-\d{2})", page)))
    if not cycles:
        raise SystemExit(f"no NASR cycles found on {NASR_PAGE}")
    if cycle is None:
        import datetime as dt
        today = dt.date.today().isoformat()
        current = [c for c in cycles if c <= today]
        cycle = current[-1] if current else cycles[0]
    page = urllib.request.urlopen(NASR_PAGE + cycle, timeout=60).read().decode("utf-8", "replace")
    m = re.search(r'href="([^"]*_APT_CSV\.zip)"', page)
    if not m:
        raise SystemExit(f"no APT_CSV download on the {cycle} page")
    url = m.group(1)
    path = os.path.join(dest, os.path.basename(url))
    with urllib.request.urlopen(url, timeout=300) as r, open(path, "wb") as f:
        f.write(r.read())
    print(f"cycle {cycle}: {url} -> {path}")
    return path


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("download", help="fetch the airport CSVs of a NASR cycle")
    d.add_argument("--dir", required=True)
    d.add_argument("--cycle", help="YYYY-MM-DD effective date (default: the one in effect today)")
    b = sub.add_parser("build", help="write airports.csv (and runways.csv)")
    b.add_argument("--nasr", required=True, help="the *_APT_CSV.zip, or a folder with APT_BASE.csv etc.")
    b.add_argument("-o", "--out", default="airports.csv")
    b.add_argument("--runways", default=None, help="also write one row per runway end here")
    b.add_argument("--center", default=f"{CHICAGO[0]},{CHICAGO[1]}", help="LAT,LON (default Chicago city centre)")
    b.add_argument("--radius-nm", type=float, default=60.0)
    b.add_argument("--types", default="A,H,C,G,U,B",
                   help="A airport, H heliport, C seaplane base, G gliderport, U ultralight, B balloonport")
    b.add_argument("--include-closed", action="store_true")
    b.add_argument("--cifp", default=None, help="FAACIFP18 file, to cross-check positions and elevations")
    a = ap.parse_args()

    if a.cmd == "download":
        download(a.dir, a.cycle)
        return 0
    lat, lon = (float(x) for x in a.center.split(","))
    out, runways = build(a.nasr, (lat, lon), a.radius_nm, a.types, a.include_closed)
    out.to_csv(a.out, index=False, quoting=csv.QUOTE_MINIMAL)
    if a.runways:
        runways.to_csv(a.runways, index=False)
    kinds = out.site_type.value_counts().to_dict()
    src = runways.heading_source.replace("", "none").value_counts().to_dict()
    print(f"{len(out)} facilities within {a.radius_nm:g} NM of {lat:.4f}, {lon:.4f}: "
          + ", ".join(f"{v} {k}" for k, v in kinds.items()) + f" -> {a.out}")
    print(f"{len(runways)} runway ends; heading from: "
          + ", ".join(f"{k} {v}" for k, v in src.items()) + (f" -> {a.runways}" if a.runways else ""))
    if a.cifp:
        print(cifp_check(out, a.cifp))
    return 0


if __name__ == "__main__":
    sys.exit(main())
