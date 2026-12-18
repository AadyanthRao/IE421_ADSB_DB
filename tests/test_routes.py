"""tools/routes.py on a hand-made CIFP extract: an arrival route with branches that
ends in vectors, an approach with a missed approach, an airway, and an airport
outside the radius."""

import csv
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import routes  # noqa: E402

TOOL = [sys.executable, os.path.join(ROOT, "tools", "routes.py")]


def rec(*fields):
    """A 132-character ARINC 424 record from (0-based column, text) pairs."""
    line = [" "] * 132
    for col, text in fields:
        line[col:col + len(text)] = list(text)
    return "".join(line)


def leg(apt, sub, proc, rtype, trans, seq, fix, region, fsec, fsub, pt, desc="E   ", alt_desc=" ", alt1="",
        alt2="", speed="", course=""):
    return rec((0, "SUSAP "), (6, f"{apt:<4}K5"), (12, sub), (13, f"{proc:<6}"), (19, rtype), (20, f"{trans:<5}"),
               (26, f"{seq:03d}"), (29, f"{fix:<5}"), (34, region), (36, fsec + fsub), (38, "0"), (39, desc),
               (47, pt), (70, course), (82, alt_desc), (84, alt1), (89, alt2), (99, speed))


def waypoint(apt, ident, lat, lon):
    return rec((0, "SUSAP "), (6, f"{apt:<4}K5"), (12, "C"), (13, f"{ident:<5}"), (19, "K5"), (21, "0"),
               (32, lat), (41, lon))


CIFP = [
    "HDR01FAACIFP18      001P013203973042611  07-OCT-202615:55:03  U.S.A. DOT FAA",
    rec((0, "SUSAP "), (6, "KORDK5"), (12, "A"), (13, "ORD"), (32, "N41583699"), (41, "W087542934"),
        (93, "CHICAGO O'HARE INTL")),
    rec((0, "SUSAP "), (6, "KFAR"), (12, "A"), (13, "FAR"), (32, "N46553000"), (41, "W096485000")),
    # an airport in the radius with no procedures: counted in the radius, not as "with procedures"
    rec((0, "SUSAP "), (6, "KPWKK5"), (12, "A"), (13, "PWK"), (32, "N42065200"), (41, "W087540900")),
    rec((0, "SUSAEAENRT   "), (13, "BONNT"), (19, "K5"), (32, "N41300000"), (41, "W087000000")),
    rec((0, "SUSAEAENRT   "), (13, "WATSN"), (19, "K5"), (32, "N41450000"), (41, "W087300000")),
    rec((0, "SUSAD        "), (13, "CGT "), (19, "K5"), (32, "N41303602"), (41, "W087341757")),
    waypoint("KORD", "CENAK", "N41595000", "W087250000"),
    waypoint("KORD", "SHARN", "N41580000", "W088100000"),
    waypoint("KORD", "RAYYY", "N41580000", "W088020000"),
    rec((0, "SUSAP "), (6, "KORDK5"), (12, "G"), (13, "RW10C"), (32, "N41575653"), (41, "W087555348")),
    # arrival: branch BONNT -> WATSN, common WATSN -> CENAK, then vectors
    leg("KORD", "E", "WATSN4", "4", "BONNT", 10, "BONNT", "K5", "E", "A", "IF", alt_desc=" ", alt1="FL180"),
    leg("KORD", "E", "WATSN4", "4", "BONNT", 20, "WATSN", "K5", "E", "A", "TF"),
    leg("KORD", "E", "WATSN4", "5", "ALL", 10, "WATSN", "K5", "E", "A", "IF"),
    leg("KORD", "E", "WATSN4", "5", "ALL", 20, "CENAK", "K5", "P", "C", "TF", alt_desc="B", alt1="12000",
        alt2="10000", speed="250"),
    leg("KORD", "E", "WATSN4", "5", "ALL", 30, "KORD", "K5", "P", "A", "VM", course="2700"),
    # approach: final to the runway (missed approach point), then a missed approach
    leg("KORD", "F", "I10C", "I", "", 10, "SHARN", "K5", "P", "C", "IF", desc="E  I", alt_desc="J", alt1="05000",
        alt2="02300"),
    leg("KORD", "F", "I10C", "I", "", 20, "RAYYY", "K5", "P", "C", "CF", desc="E  F", alt_desc="H", alt1="02300",
        alt2="02300", course="0930"),
    leg("KORD", "F", "I10C", "I", "", 30, "RW10C", "K5", "P", "G", "CF", desc="GY M", alt1="00725", course="0930"),
    leg("KORD", "F", "I10C", "I", "", 40, "", "  ", " ", " ", "VI", desc="  M ", course="0929"),
    leg("KORD", "F", "I10C", "I", "", 50, "CGT", "K5", "D", " ", "CF", alt_desc="+", alt1="04000"),
    # an approach at an airport 600 NM away: left out by the radius
    leg("KFAR", "F", "I18", "I", "", 10, "BONNT", "K5", "E", "A", "IF"),
    # airway J146 through BONNT and WATSN
    rec((0, "SUSAER       "), (13, "J146 "), (25, "0010"), (29, "BONNT"), (34, "K5"), (36, "EA"), (38, "0")),
    rec((0, "SUSAER       "), (13, "J146 "), (25, "0020"), (29, "WATSN"), (34, "K5"), (36, "EA"), (38, "0")),
]


def test_parse_latlon_and_alt():
    lat, lon = routes.parse_latlon("N41583699", "W087542934")
    assert lat == pytest.approx(41 + 58 / 60 + 36.99 / 3600) and lon == pytest.approx(-(87 + 54 / 60 + 29.34 / 3600))
    assert routes.parse_latlon("         ", "          ") is None
    assert routes.parse_alt("FL180") == 18000 and routes.parse_alt("05000") == 5000 and routes.parse_alt("") is None


@pytest.fixture()
def built(tmp_path):
    f = tmp_path / "FAACIFP18"
    f.write_text("\n".join(CIFP) + "\n", encoding="latin-1")
    out = subprocess.run(TOOL + ["build", "--cifp", str(f), "-o", str(tmp_path / "routes.csv"), "--airways",
                                 str(tmp_path / "airways.csv"), "--geojson", str(tmp_path / "routes.geojson")],
                         capture_output=True, text=True, check=True).stdout
    rows = list(csv.DictReader(open(tmp_path / "routes.csv")))
    return tmp_path, out, rows


def test_routes_csv(built):
    tmp_path, out, rows = built
    assert "CIFP cycle 2611" in out and "0 fixes without a position" in out
    assert "1 of 1 arrival routes end in 'expect vectors'" in out
    assert "1 airports with procedures (of 2 airports within 60 NM)" in out
    assert {r["airport"] for r in rows} == {"KORD"}                     # KFAR is outside 60 NM
    star = [r for r in rows if r["procedure"] == "WATSN4"]
    # flying order: the entry branch (route type 4), then the common part (5)
    assert [(r["transition"], r["fix"]) for r in star] == [("BONNT", "BONNT"), ("BONNT", "WATSN"), ("ALL", "WATSN"),
                                                           ("ALL", "CENAK"), ("ALL", "KORD")]
    star = star[2:] + star[:2]
    cenak = star[1]
    assert cenak["fix_kind"] == "terminal waypoint" and float(cenak["lat"]) == pytest.approx(41 + 59 / 60 + 50 / 3600)
    assert cenak["alt_rule"] == "between 10000 and 12000" and cenak["speed_kt"] == "250"
    assert star[2]["leg"] == "heading, expect vectors" and star[2]["fix_kind"] == "airport"
    assert star[2]["lat"] != "" and star[2]["on_path"] == "0" and star[1]["on_path"] == "1"
    assert star[3]["alt_rule"] == "at 18000" and star[3]["segment"] == "transition" and star[0]["segment"] == "route"
    app = [r for r in rows if r["procedure"] == "I10C"]
    assert [r["segment"] for r in app] == ["final", "final", "final", "missed", "missed"]
    assert app[0]["runway"] == "10C" and app[2]["fix_kind"] == "runway" and app[1]["course_deg"] == "93.0"
    assert app[0]["alt_rule"] == "at or above 5000 (glide slope intercept 2300)"
    assert app[1]["alt_rule"] == "at or above 2300 (glide slope 2300)"
    assert app[3]["lat"] == "" and app[4]["fix_kind"] == "VOR/DME" and app[4]["alt_rule"] == "at or above 4000"


def test_airways_and_geojson(built):
    tmp_path, _, _ = built
    aw = list(csv.DictReader(open(tmp_path / "airways.csv")))
    assert [(r["airway"], r["fix"]) for r in aw] == [("J146", "BONNT"), ("J146", "WATSN")]
    g = json.load(open(tmp_path / "routes.geojson"))
    kinds = sorted((f["properties"]["kind"], f["properties"]["procedure"]) for f in g["features"])
    assert ("AIRWAY", "J146") in kinds and ("STAR", "WATSN4") in kinds and ("APPROACH", "I10C") in kinds
    star = next(f for f in g["features"] if f["properties"]["procedure"] == "WATSN4"
                and f["properties"]["transition"] == "ALL")
    # the vectors leg names the airport but is not a line to it
    assert star["properties"]["ends_in_vectors"] and len(star["geometry"]["coordinates"]) == 2


def test_airports_option(tmp_path):
    f = tmp_path / "FAACIFP18"
    f.write_text("\n".join(CIFP) + "\n", encoding="latin-1")
    subprocess.run(TOOL + ["build", "--cifp", str(f), "-o", str(tmp_path / "r.csv"), "--airports", "KFAR"],
                   capture_output=True, check=True)
    rows = list(csv.DictReader(open(tmp_path / "r.csv")))
    assert {r["airport"] for r in rows} == {"KFAR"}


def test_alt_rule():
    r = routes.alt_rule
    assert r(" ", 3000, None) == "at 3000" and r("+", 3000, None) == "at or above 3000"
    assert r("-", 3000, None) == "at or below 3000" and r("B", 12000, 10000) == "between 10000 and 12000"
    assert r("C", 2000, 4000) == "at or above 4000"                       # C: altitude 2 is the limit
    assert r("J", 5000, 2300) == "at or above 5000 (glide slope intercept 2300)"
    assert r("I", 3000, 2500) == "at 3000 (glide slope intercept 2500)"
    assert r("G", 2000, 2000) == "at 2000 (glide slope 2000)"
    assert r("V", 1160, 1169) == "at or above 1160 (step-down, on the descent path 1169)"
    assert r(" ", None, None) == ""


def test_check_distances():
    import numpy as np

    import routes_check as rc
    segs = [(0.0, 0.0, 10.0, 0.0, "A"), (10.0, 0.0, 10.0, 10.0, "A")]
    d = rc.seg_dist(np.array([5.0, 12.0, -3.0]), np.array([1.0, 5.0, 4.0]), segs).min(1)
    assert d == pytest.approx([1.0, 2.0, 5.0])


# ---- routes_check: events, cleaning, chance, empty windows (no Parquet needed)

ORD = (41.9769403, -87.9081497, 680)


def track(icao, t0, pts):
    """Positions every 10 s from (x NM east, y NM north, alt ft) points around O'Hare."""
    import numpy as np
    import pandas as pd

    x, y, alt = (np.array(c, float) for c in zip(*pts))
    lat = ORD[0] + y / 60
    lon = ORD[1] + x / (60 * np.cos(np.radians(ORD[0])))
    t = pd.Timestamp(t0) + pd.to_timedelta(np.arange(len(pts)) * 10, unit="s")
    return pd.DataFrame({"icao": icao, "t": t, "lat": lat, "lon": lon, "alt_ft": alt})


def scripted():
    import numpy as np
    import pandas as pd

    n = 121                                                        # 20 min in, 30 NM east to the field
    arr = [(30 * (1 - k / (n - 1)), 0.0, 700 + 9000 * (1 - k / (n - 1))) for k in range(n)]
    dep = [(0.0, -25 * k / (n - 1), 700 + 9000 * k / (n - 1)) for k in range(n)]   # out to the south
    glitch = arr[:50] + [(arr[50][0] + 20, 10.0, arr[50][2])] + arr[51:]          # one decoding glitch
    return pd.concat([track(1, "2026-11-19T16:00Z", arr), track(2, "2026-11-19T16:30Z", dep),
                      track(3, "2026-11-19T17:00Z", glitch)], ignore_index=True), np


def test_check_events_arrival_and_departure():
    import routes_check as rc
    d, np = scripted()
    arr, dep = rc.events(d, "KORD", ORD)
    assert sorted(arr.icao.unique()) == [1, 3] and list(dep.icao.unique()) == [2]
    a1 = arr[arr.icao == 1]
    assert a1.r.max() > 25 and (np.diff(a1.r.to_numpy()) < 0).all()     # 25 min before touchdown, closing in
    assert dep.r.max() > 20 and (dep.y <= 0).all()
    assert len(arr[arr.icao == 3]) == len(a1) - 1                         # the glitch was dropped


def test_check_clean():
    import routes_check as rc
    d, _ = scripted()
    g = d[d.icao == 3].sort_values("t")
    c = rc.clean(g)
    assert len(c) == len(g) - 1 and 50 not in c.index - g.index[0]
    one = g.iloc[:2]
    assert len(rc.clean(one)) == 2                                       # too short to judge: kept


def test_check_chance():
    import routes_check as rc
    segs = [(-100.0, 0.0, 100.0, 0.0, "A")]                               # one long straight line through
    c = rc.chance(segs, rings=[0, 10, 20], n=20000)
    # a 2 NM wide band through a disc of radius 10: about 2*2*10 / (pi*100) = 12.7%
    assert abs(c[(0, 10)][1] - 0.127) < 0.01
    assert c[(0, 10)][0] < c[(0, 10)][1]
    assert rc.chance(segs, rings=[0, 10], n=1000) == rc.chance(segs, rings=[0, 10], n=1000)   # fixed seed


def test_check_empty_windows(monkeypatch):
    import pandas as pd

    import routes_check as rc
    monkeypatch.setattr(rc.cr, "load_tracks", lambda *a: (pd.DataFrame(), None))
    d = rc.load("unused", "2026-11-19T15:30Z", "2026-11-19T15:40Z")
    assert d.empty
    rows = pd.DataFrame([{"airport": "KORD", "kind": "STAR", "procedure": "X1", "route_type": "5",
                          "transition": "", "segment": "route", "seq": k, "on_path": 1,
                          "lat": ORD[0], "lon": ORD[1] + 0.1 * k} for k in range(1, 4)])
    assert "no data" in rc.report(d, rows)[0]
    # positions, but nobody lands or takes off
    quiet = track(9, "2026-11-19T16:00Z", [(40.0, 0.0, 30000.0)] * 5)
    arr, dep = rc.events(quiet, "KORD", ORD)
    assert arr.empty and dep.empty and "ev" in arr.columns
    text = "\n".join(rc.report(quiet, rows))
    assert "KORD: 0 arrivals, 0 departures" in text and "no arrivals" in text
    assert "no published routes" in text                                  # KMDW has none in this file
