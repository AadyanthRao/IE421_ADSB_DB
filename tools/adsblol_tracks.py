#!/usr/bin/env python3
"""Cut adsb.lol's daily archive down to the aircraft near one place and time, as a tracks CSV.

    python3 tools/adsblol_tracks.py DAY.tar[.aa DAY.tar.ab ...] | DAY_DIR \\
        --at LAT,LON --radius-km 15 --from 2026-12-19T17:50Z --until 2026-12-19T18:20Z \\
        [--ground-ft 618] -o tracks.csv

adsb.lol publishes one release per day (open data, ODbL licence) at
https://github.com/adsblol/globe_history_2026/releases. Each release holds one gzip JSON
"trace" per aircraft for the whole day. Give the release's tar parts in order (they are read
as one stream, nothing is unpacked), or a folder where it was unpacked.

Each trace point is [seconds after the file's timestamp, lat, lon, altitude (ft, "ground"
or null), ground speed (kt), track (deg; true heading when on the ground), flags, vertical
rate (ft/min), details, source, geometric altitude (ft), ...]. Flag 8 means the altitude is
geometric. Points on the ground are dropped unless --ground-ft (the airport's elevation)
is given, which then stands in for their height.

The output has the columns tools/acoustic_check.py --tracks reads:
icao, t, lat, lon, alt_ft, alt_geom_ft, gs_kt, track_deg, vrate_fpm.
"""
from __future__ import annotations

import argparse
import gzip
import io
import json
import math
import os
import sys
import tarfile

import pandas as pd

COLUMNS = ["icao", "t", "lat", "lon", "alt_ft", "alt_geom_ft", "gs_kt", "track_deg", "vrate_fpm"]


class Chained(io.RawIOBase):
    """Several files read back to back as one stream (a tar split into parts)."""

    def __init__(self, paths: list[str]):
        self.paths, self.f = list(paths), None

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        while True:
            if self.f is None:
                if not self.paths:
                    return 0
                self.f = open(self.paths.pop(0), "rb")
            n = self.f.readinto(b)
            if n:
                return n
            self.f.close()
            self.f = None


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else math.nan


def points(trace: dict, lat0: float, lon0: float, radius_m: float, t0: float, t1: float,
           ground_ft: float | None) -> list[dict]:
    """The trace's points inside the circle and the time window."""
    base = float(trace.get("timestamp", 0))
    icao = str(trace.get("icao", "")).lower()       # "~" marks a non-ICAO address: kept apart
    coslat = math.cos(math.radians(lat0))
    out = []
    for p in trace.get("trace", []):
        if len(p) < 6 or p[1] is None or p[2] is None:
            continue
        t = base + float(p[0])
        if not t0 <= t <= t1:
            continue
        dy = math.radians(p[1] - lat0) * 6_371_000.0
        dx = math.radians(p[2] - lon0) * 6_371_000.0 * coslat
        if dx * dx + dy * dy > radius_m * radius_m:
            continue
        flags = p[6] if len(p) > 6 and isinstance(p[6], int) else 0
        alt, geom = p[3], (_num(p[10]) if len(p) > 10 else math.nan)
        if alt == "ground":
            if ground_ft is None:
                continue
            baro = geom = float(ground_ft)
        elif flags & 8:                                  # this altitude is already geometric
            baro, geom = math.nan, _num(alt)
        else:
            baro = _num(alt)
        if math.isnan(baro) and math.isnan(geom):
            continue
        out.append({"icao": icao, "t": t, "lat": float(p[1]), "lon": float(p[2]), "alt_ft": baro, "alt_geom_ft": geom,
                    "gs_kt": _num(p[4]), "track_deg": _num(p[5]),
                    "vrate_fpm": _num(p[7]) if len(p) > 7 else math.nan})
    return out


def _load(data: bytes) -> dict:
    return json.loads(gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data)


def traces(paths: list[str]):
    """(name, bytes) of every trace_full_*.json in a folder or in a (split) tar stream."""
    if len(paths) == 1 and os.path.isdir(paths[0]):
        for root, _, files in os.walk(paths[0]):
            for f in files:
                if f.startswith("trace_full_"):
                    with open(os.path.join(root, f), "rb") as fh:
                        yield f, fh.read()
        return
    stream = io.BufferedReader(Chained(paths), buffer_size=1 << 20)
    with tarfile.open(fileobj=stream, mode="r|*") as tar:
        for m in tar:
            if m.isfile() and os.path.basename(m.name).startswith("trace_full_"):
                f = tar.extractfile(m)
                if f is not None:
                    yield os.path.basename(m.name), f.read()


def cut(paths: list[str], at: tuple[float, float], radius_km: float, t_from: pd.Timestamp, t_until: pd.Timestamp,
        ground_ft: float | None = None) -> pd.DataFrame:
    t0, t1 = t_from.timestamp(), t_until.timestamp()
    rows, n, bad = [], 0, 0
    for _name, data in traces(paths):
        n += 1
        try:
            tr = _load(data)
        except (OSError, ValueError):
            bad += 1
            continue
        rows += points(tr, at[0], at[1], radius_km * 1000.0, t0, t1, ground_ft)
    d = pd.DataFrame(rows, columns=COLUMNS)
    if not d.empty:
        d["t"] = pd.to_datetime(d.t, unit="s", utc=True).dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        d = d.sort_values(["icao", "t"]).reset_index(drop=True)
    print(f"{n:,} traces read ({bad} unreadable); {d.icao.nunique() if not d.empty else 0} aircraft, "
          f"{len(d):,} points within {radius_km:g} km", file=sys.stderr)
    return d


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", nargs="+", help="the day's tar parts in order, or one unpacked folder")
    ap.add_argument("--at", required=True, metavar="LAT,LON")
    ap.add_argument("--radius-km", type=float, default=15.0)
    ap.add_argument("--from", dest="t_from", required=True, help="start of the window, with time zone")
    ap.add_argument("--until", dest="t_until", required=True, help="end of the window, with time zone")
    ap.add_argument("--ground-ft", type=float, default=None, help="airport elevation, to keep points on the ground")
    ap.add_argument("-o", "--out", required=True)
    a = ap.parse_args()
    t_from, t_until = pd.Timestamp(a.t_from), pd.Timestamp(a.t_until)
    if t_from.tzinfo is None or t_until.tzinfo is None:
        ap.error("give --from and --until with a time zone, e.g. 2026-12-19T17:50Z")
    lat, lon = (float(v) for v in a.at.split(","))
    cut(a.source, (lat, lon), a.radius_km, t_from, t_until, a.ground_ft).to_csv(a.out, index=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
