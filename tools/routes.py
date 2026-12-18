#!/usr/bin/env python3
"""Published "roads in the sky" near Chicago: arrival routes (STARs), departure
routes (SIDs), instrument approaches and airways, from the FAA's coded
procedures file (CIFP, ARINC 424).

    # get a CIFP edition (28-day cycle; --cycle YYMMDD of its effective date, e.g. 261029)
    python3 tools/routes.py download --dir ~/faa [--cycle 261029]
    # write routes.csv (one row per leg) and, optionally, airways.csv and a GeoJSON for maps
    python3 tools/routes.py build --cifp ~/faa/FAACIFP18 -o routes.csv
        [--airways airways.csv] [--geojson routes.geojson]
        [--center 41.8781,-87.6298] [--radius-nm 60] [--airports KORD,KMDW]

Source: FAA Coded Instrument Flight Procedures (CIFP), public data. Its
SID/STAR/approach records name each fix; positions come from the file's
waypoint, navaid and runway records.

routes.csv, one row per leg, in flying order within each procedure/transition:
  airport (ICAO), kind (STAR, SID, APPROACH), procedure (e.g. WATSN4, I10C),
  runway (approaches: e.g. 10C), route_type (ARINC code), transition (an entry
  or exit branch; blank or ALL for the common part), segment (STAR/SID:
  transition or route; approach: transition, final up to the missed approach
  point, missed after it), seq, fix, fix_kind (waypoint,
  terminal waypoint, VOR/DME, NDB, runway), lat, lon (blank for legs that end
  at no fix, e.g. "climb to 3,000 ft then expect vectors"), on_path (1 if the
  leg ends at its fix, so the fix lies on the flown path; 0 for legs such as
  "heading, expect vectors" that name a fix, often the airport, only as a
  reference: draw and measure routes through on_path fixes only), path_term, leg
  (the path terminator in words), turn, course_deg (magnetic), alt_desc,
  alt1_ft, alt2_ft, alt_rule (e.g. "at or above 9000", or on an approach
  "at or above 5000 (glide slope intercept 2300)"), speed_kt, distance_nm
  (fix from the centre).

How a route ends matters. Many Chicago arrivals end in a "from fix, expect
vectors" leg (path_term FM or VM): past that point controllers steer each
aircraft by radio until it joins a final approach, so the published road has a
gap there. Final approach courses (from the approaches) are flown closely.

airways.csv (with --airways), one row per airway fix within --radius-nm:
  airway, seq, fix, lat, lon, distance_nm.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import re
import sys
import urllib.request
import zipfile

CHICAGO = (41.8781, -87.6298)
EARTH_NM = 3440.065
CIFP_URL = "https://aeronav.faa.gov/Upload_313-d/cifp/CIFP_{cycle}.zip"

KIND = {"D": "SID", "E": "STAR", "F": "APPROACH"}
FIX_KIND = {("E", "A"): "waypoint", ("P", "C"): "terminal waypoint", ("D", " "): "VOR/DME", ("P", "A"): "airport",
            ("D", "B"): "NDB", ("P", "N"): "terminal NDB", ("P", "G"): "runway"}
PATH_TERM = {
    "IF": "start at fix", "TF": "straight to fix", "CF": "course to fix", "DF": "direct to fix",
    "RF": "arc to fix", "AF": "DME arc to fix", "FA": "from fix, climb to altitude",
    "FC": "from fix, course for a distance", "FD": "from fix to DME distance",
    "FM": "from fix, expect vectors", "CA": "course to altitude", "CD": "course to DME distance",
    "CI": "course to intercept", "CR": "course to radial", "VA": "heading to altitude",
    "VD": "heading to DME distance", "VI": "heading to intercept", "VM": "heading, expect vectors",
    "VR": "heading to radial", "PI": "procedure turn", "HA": "hold to altitude", "HF": "hold, one circuit",
    "HM": "hold until told",
}
# ARINC 424 altitude description (5.29): the constraint on altitude 1, and for some
# codes what altitude 2 is. "C" constrains altitude 2 itself; "B" is between the two.
ALT_DESC = {" ": "at", "@": "at", "+": "at or above", "-": "at or below", "C": "at or above",
            "G": "at", "H": "at or above", "I": "at", "J": "at or above",
            "V": "at or above", "X": "at", "Y": "at or below"}
ALT2_NOTE = {"G": "glide slope", "H": "glide slope", "I": "glide slope intercept", "J": "glide slope intercept",
             "V": "step-down, on the descent path", "X": "step-down, on the descent path",
             "Y": "step-down, on the descent path"}

# legs whose path ends at their fix: the fix is a point on the flown path. Other legs
# (e.g. VM "heading, expect vectors", CA "course to altitude") name a fix only as a
# reference, sometimes the airport itself, and must not be drawn as a line to it.
ENDS_AT_FIX = {"IF", "TF", "CF", "DF", "RF", "AF", "HA", "HF", "HM"}

COLUMNS = ["airport", "kind", "procedure", "runway", "route_type", "transition", "segment", "seq", "fix", "fix_kind",
           "lat", "lon", "on_path", "path_term", "leg", "turn", "course_deg", "alt_desc", "alt1_ft", "alt2_ft",
           "alt_rule", "speed_kt", "distance_nm"]


def nm_between(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    c = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_NM * math.asin(min(1.0, math.sqrt(c)))


def parse_latlon(lat: str, lon: str) -> tuple[float, float] | None:
    """N41583699 / W087542934 (degrees, minutes, seconds and hundredths) -> decimal degrees."""
    if not (len(lat) == 9 and len(lon) == 10 and lat[0] in "NS" and lon[0] in "EW"):
        return None
    try:
        la = int(lat[1:3]) + int(lat[3:5]) / 60 + int(lat[5:9]) / 360000
        lo = int(lon[1:4]) + int(lon[4:6]) / 60 + int(lon[6:10]) / 360000
    except ValueError:
        return None
    return (-la if lat[0] == "S" else la), (-lo if lon[0] == "W" else lo)


def parse_alt(field: str) -> int | None:
    f = field.strip()
    if not f:
        return None
    if f.startswith("FL") and f[2:].isdigit():
        return int(f[2:]) * 100
    return int(f) if f.lstrip("-").isdigit() else None


def read_cifp(path: str) -> list[str]:
    if path.lower().endswith(".zip"):
        with zipfile.ZipFile(path) as z:
            name = next(n for n in z.namelist() if os.path.basename(n) == "FAACIFP18")
            return z.read(name).decode("latin-1").splitlines()
    with open(path, encoding="latin-1") as f:
        return f.read().splitlines()


def cycle_of(lines: list[str]) -> str:
    """The AIRAC cycle in the header, e.g. 2612."""
    for ln in lines[:5]:
        if ln.startswith("HDR01"):
            m = re.search(r"\d{9}(\d{4})\s", ln)
            if m:
                return m.group(1)
    return ""


def fixes(lines: list[str]) -> tuple[dict, dict]:
    """Positions of named fixes and of airports.

    fix key: (section, subsection, ident, icao region, airport for terminal fixes or "")."""
    fx, apt = {}, {}
    for ln in lines:
        if len(ln) < 51 or ln[0] != "S":
            continue
        sec = ln[4]
        if sec == "E" and ln[5] == "A":                                     # enroute waypoint
            p = parse_latlon(ln[32:41], ln[41:51])
            if p:
                fx[("E", "A", ln[13:18].strip(), ln[19:21], "")] = p
        elif sec == "D" and ln[5] in " B":                                  # VHF navaid / NDB
            p = parse_latlon(ln[32:41], ln[41:51]) or parse_latlon(ln[55:64], ln[64:74])
            if p:
                fx[("D", ln[5], ln[13:17].strip(), ln[19:21], "")] = p
        elif sec == "P" and ln[5] == "N":                                   # terminal NDB
            p = parse_latlon(ln[32:41], ln[41:51])
            if p:
                fx[("P", "N", ln[13:17].strip(), ln[19:21], ln[6:10].strip())] = p
        elif sec == "P":
            sub, a = ln[12], ln[6:10].strip()
            if sub in "CG":                                                 # terminal waypoint, runway
                p = parse_latlon(ln[32:41], ln[41:51])
                if p:
                    region = ln[19:21] if sub == "C" else ln[10:12]
                    fx[("P", sub, ln[13:18].strip(), region, a)] = p
            elif sub == "A":                                                # airport reference point
                p = parse_latlon(ln[32:41], ln[41:51])
                if p:
                    apt[a] = (p, ln[93:123].strip())
    return fx, apt


def lookup(fx: dict, ln: str, airport: str, apt: dict):
    ident, region, sec, sub = ln[29:34].strip(), ln[34:36], ln[36], ln[37]
    if not ident:
        return None, ""
    if sec == "P" and sub == "A":                                           # the airport itself
        return (apt[ident][0] if ident in apt else None), "airport"
    kind = FIX_KIND.get((sec, sub), f"{sec}{sub}".strip())
    owner = airport if sec == "P" else ""
    if sec == "P" and sub == "G":
        region = ln[10:12]
    return fx.get((sec, sub, ident, region, owner)), kind


def runway_of(kind: str, proc: str) -> str:
    if kind != "APPROACH":
        return ""
    m = re.search(r"(\d{2}[LRC]?)", proc)
    return m.group(1) if m else ""


def alt_rule(ad: str, a1: int | None, a2: int | None) -> str:
    """The altitude constraint in words, e.g. "at or above 5000 (glide slope intercept 2300)"."""
    if ad == "C":                                                           # at or above altitude 2
        a = a2 if a2 is not None else a1
        return "" if a is None else f"at or above {a}"
    if a1 is None:
        return ""
    if ad == "B" and a2 is not None:
        return f"between {a2} and {a1}"
    rule = f"{ALT_DESC.get(ad, ad)} {a1}"
    if ad in ALT2_NOTE and a2 is not None:
        rule += f" ({ALT2_NOTE[ad]} {a2})"
    return rule


def legs(lines, fx, apt, airports: set[str], center) -> list[dict]:
    out = []
    for ln in lines:
        if len(ln) < 102 or not ln.startswith("S") or ln[4] != "P" or ln[12] not in KIND:
            continue
        a = ln[6:10].strip()
        if a not in airports or ln[38] not in "01":                       # primary records only
            continue
        kind, proc = KIND[ln[12]], ln[13:19].strip()
        p, fkind = lookup(fx, ln, a, apt)
        pt = ln[47:49].strip()
        a1, a2, ad = parse_alt(ln[84:89]), parse_alt(ln[89:94]), ln[82]
        rule = alt_rule(ad, a1, a2)
        course = ln[70:74].strip()
        speed = ln[99:102].strip()
        out.append({
            "airport": a, "kind": kind, "procedure": proc, "runway": runway_of(kind, proc),
            "route_type": ln[19], "transition": ln[20:25].strip(), "segment": "", "map": ln[42] == "M",
            "seq": int(ln[26:29]),
            "fix": ln[29:34].strip(), "fix_kind": fkind if ln[29:34].strip() else "",
            "lat": round(p[0], 7) if p else "", "lon": round(p[1], 7) if p else "",
            "on_path": int(bool(p) and pt in ENDS_AT_FIX),
            "path_term": pt, "leg": PATH_TERM.get(pt, pt), "turn": ln[43].strip(),
            "course_deg": f"{int(course) / 10:.1f}" if course.isdigit() else "",
            "alt_desc": ad.strip(), "alt1_ft": a1 if a1 is not None else "", "alt2_ft": a2 if a2 is not None else "",
            "alt_rule": rule, "speed_kt": int(speed) if speed.isdigit() else "",
            "distance_nm": round(nm_between(center[0], center[1], *p), 2) if p else "",
        })
    out.sort(key=lambda r: (r["airport"], r["kind"], r["procedure"], r["route_type"], r["transition"], r["seq"]))
    # approach segments: entry transitions; final up to the missed approach point; missed after it
    missed, prev = False, None
    for r in out:
        key = (r["airport"], r["procedure"], r["route_type"], r["transition"])
        if key != prev:
            missed, prev = False, key
        if r["kind"] != "APPROACH":
            r["segment"] = "transition" if r["transition"] and r["route_type"] not in "25" else "route"
        elif r["route_type"] == "A":
            r["segment"] = "transition"
        else:
            r["segment"] = "missed" if missed else "final"
            missed = missed or r.pop("map")
        r.pop("map", None)
    return out


def airways(lines, fx, center, radius_nm) -> list[dict]:
    out = []
    for ln in lines:
        if len(ln) < 40 or not ln.startswith("S") or ln[4:6] != "ER" or ln[38] not in "01":
            continue
        p = fx.get((ln[36], ln[37], ln[29:34].strip(), ln[34:36], ""))
        if not p:
            continue
        d = nm_between(center[0], center[1], *p)
        if d <= radius_nm:
            out.append({"airway": ln[13:18].strip(), "seq": int(ln[25:29]), "fix": ln[29:34].strip(),
                        "lat": round(p[0], 7), "lon": round(p[1], 7), "distance_nm": round(d, 2)})
    out.sort(key=lambda r: (r["airway"], r["seq"]))
    return out


def geojson(routes: list[dict], aw: list[dict]) -> dict:
    """One LineString per procedure branch (and per airway), through the legs that have a position."""
    feats, groups = [], {}
    for r in routes:
        groups.setdefault((r["airport"], r["kind"], r["procedure"], r["route_type"], r["transition"]), []).append(r)
    for (a, kind, proc, rt, tr), rs in groups.items():
        pts = [[r["lon"], r["lat"]] for r in rs if r["on_path"]]
        if len(pts) >= 2:
            feats.append({"type": "Feature", "geometry": {"type": "LineString", "coordinates": pts},
                          "properties": {"airport": a, "kind": kind, "procedure": proc, "route_type": rt,
                                         "transition": tr, "runway": rs[0]["runway"],
                                         "ends_in_vectors": any(r["path_term"] in ("FM", "VM") for r in rs)}})
    for name in sorted({r["airway"] for r in aw}):
        pts = [[r["lon"], r["lat"]] for r in aw if r["airway"] == name]
        if len(pts) >= 2:
            feats.append({"type": "Feature", "geometry": {"type": "LineString", "coordinates": pts},
                          "properties": {"kind": "AIRWAY", "procedure": name}})
    return {"type": "FeatureCollection", "features": feats}


def write_csv(rows, path, cols):
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


def cmd_download(a) -> int:
    os.makedirs(a.dir, exist_ok=True)
    url = CIFP_URL.format(cycle=a.cycle)
    print(f"GET {url}")
    with urllib.request.urlopen(url, timeout=120) as r:
        data = r.read()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        name = next(n for n in z.namelist() if os.path.basename(n) == "FAACIFP18")
        out = os.path.join(a.dir, f"FAACIFP18_{a.cycle}")
        with open(out, "wb") as f:
            f.write(z.read(name))
    print(f"-> {out}")
    return 0


def cmd_build(a) -> int:
    center = tuple(float(x) for x in a.center.split(","))
    lines = read_cifp(a.cifp)
    fx, apt = fixes(lines)
    if a.airports:
        chosen = {x.strip().upper() for x in a.airports.split(",") if x.strip()}
    else:
        chosen = {k for k, (p, _) in apt.items() if nm_between(center[0], center[1], *p) <= a.radius_nm}
    rows = legs(lines, fx, apt, chosen, center)
    write_csv(rows, a.output, COLUMNS)
    aw = airways(lines, fx, center, a.radius_nm) if a.airways else []
    if a.airways:
        write_csv(aw, a.airways, ["airway", "seq", "fix", "lat", "lon", "distance_nm"])
    if a.geojson:
        with open(a.geojson, "w") as f:
            json.dump(geojson(rows, aw), f)
    cyc = cycle_of(lines)
    procs = {(r["airport"], r["kind"], r["procedure"]) for r in rows}
    unresolved = sum(1 for r in rows if r["fix"] and r["lat"] == "")
    where = f"within {a.radius_nm:g} NM" if not a.airports else "asked for"
    print(f"CIFP cycle {cyc or '?'}: {len({r['airport'] for r in rows})} airports with procedures "
          f"(of {len(chosen)} airports {where}), "
          f"{len(procs)} procedures, {len(rows)} legs ({unresolved} fixes without a position)")
    for k in ("STAR", "SID", "APPROACH"):
        by = {}
        for ap, kind, pr in procs:
            if kind == k:
                by.setdefault(ap, []).append(pr)
        if by:
            busiest = sorted(by.items(), key=lambda x: (-len(x[1]), x[0]))[:4]
            print(f"  {k}: " + "; ".join(f"{ap} {len(p)}" for ap, p in busiest))
    vec = {(r["airport"], r["procedure"]) for r in rows if r["kind"] == "STAR" and r["path_term"] in ("FM", "VM")}
    stars = {(r["airport"], r["procedure"]) for r in rows if r["kind"] == "STAR"}
    if stars:
        print(f"  {len(vec)} of {len(stars)} arrival routes end in 'expect vectors'")
    if a.airways:
        print(f"  {len({r['airway'] for r in aw})} airways, {len(aw)} airway fixes within {a.radius_nm} NM")
    print(f"-> {a.output}" + (f", {a.airways}" if a.airways else "") + (f", {a.geojson}" if a.geojson else ""))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("download")
    d.add_argument("--dir", required=True)
    d.add_argument("--cycle", required=True, help="effective date of the edition, YYMMDD, e.g. 261029")
    b = sub.add_parser("build")
    b.add_argument("--cifp", required=True, help="FAACIFP18, or the CIFP_YYMMDD.zip it came in")
    b.add_argument("-o", "--output", required=True)
    b.add_argument("--airways", default=None)
    b.add_argument("--geojson", default=None)
    b.add_argument("--center", default=f"{CHICAGO[0]},{CHICAGO[1]}")
    b.add_argument("--radius-nm", type=float, default=60.0)
    b.add_argument("--airports", default=None, help="ICAO codes instead of every airport in the radius")
    a = ap.parse_args()
    return cmd_download(a) if a.cmd == "download" else cmd_build(a)


if __name__ == "__main__":
    sys.exit(main())
