"""monitor/build_replay.py on made-up flights: privacy, outcomes, the chance chart and the layout of the file."""

import json
import os
import re
import sys

import numpy as np
import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, d) for d in ("risk", "verify", "live", "monitor")]
import build_replay as br  # noqa: E402
import live_engine as le  # noqa: E402
import live_warnings as lw  # noqa: E402

NS = le.NS
T0 = 1_800_000_000
AIRPORTS = np.array([[41.0, -87.0, 600.0]])
A, B, C = 0xA00001, 0xA00002, 0xA00003
CHART = {"x": [0.0, 0.1, 0.4], "y": [0.0, 0.2, 0.8], "x_max": 0.4}
NAMES = {"A00001": ("UAL123", "N12345", "B738", "BOEING 737-800", "large"),
         "A00002": ("N787FM", "N787FM", "C172", "CESSNA 172 Skyhawk", "light"),
         "A00003": (None, None, None, None, None),
         "A00004": ("UAL9", "N77012", "B772", "BOEING 777-200", "large")}      # heard, not flying here: a second United


def flight(icao, lat, lon, alt, speed, track, seconds=400):
    """Reports of one aircraft, twice a second, as live_warnings.reports gives them."""
    out = []
    for t in np.arange(0, seconds, 0.5):
        h, a = t / 3600, np.radians(track)
        ns = int((T0 + t) * NS) + icao % 7 * 10_000_000
        where = [lat + speed * np.cos(a) * h / 60, lon + speed * np.sin(a) * h / 60 / np.cos(np.radians(lat)), alt]
        out.append((ns, lw.POSITION, icao, False, [*where, np.nan]))
        out.append((ns + 1000, lw.VELOCITY, icao, False, [speed, track, 0.0, np.nan]))
    return out


def head_on():
    """Two aircraft 20 NM apart at 8,000 ft flying at each other: they meet after 150 s. A third is far away."""
    east = -88 + 20 / 60 / np.cos(np.radians(41.5))
    return sorted(flight(A, 41.5, -88, 8000, 240, 90) + flight(B, 41.5, east, 8000, 240, 270)
                  + flight(C, 43.5, -88, 30000, 240, 90))


def tracks(stream):
    """The same reports as the harness reads them: {hex: (times ns, values)}."""
    out = []
    for kind in (lw.POSITION, lw.VELOCITY):
        rows = {}
        for t, k, icao, _, v in stream:
            if k == kind:
                rows.setdefault(f"{icao:06X}", []).append((t, *v[:3]))
        out.append({ic: (np.array([r[0] for r in x], np.int64), np.array([r[1:] for r in x], float)) for ic, x in rows.items()})
    return out


@pytest.fixture(scope="module")
def replay(tmp_path_factory):
    stream = head_on()
    o = br.options(850.0)
    csv = tmp_path_factory.mktemp("replay") / "warnings.csv"
    warned, counts = br.run_engine(iter(stream), AIRPORTS, 0.10, 850.0, str(csv))
    P, V = tracks(stream)
    d = br.truth(P, V, {}, AIRPORTS, o)
    r = br.assemble(warned, counts, P, V, d, o, T0, T0 + 400, NAMES, CHART, 0.10, evidence=[{"new": "autopilot"}],
                    airports_of=lambda view: [])
    return r, pd.read_csv(csv), counts


def test_layout(replay, tmp_path):
    r, _, _ = replay
    assert set(r) == {"meta", "airports", "aircraft", "warnings", "close", "summary", "evidence"}
    assert {"title", "recording_utc", "t0", "duration_s", "step_s", "threshold", "danger", "horizon_s", "model", "view",
            "generated_utc", "commit"} <= set(r["meta"])
    assert r["meta"]["danger"] == {"nm": 1.0, "ft": 850.0} and r["meta"]["horizon_s"] == 300 and r["meta"]["step_s"] == 5
    assert set(r["meta"]["view"]) == {"lat_min", "lat_max", "lon_min", "lon_max"}
    for a in r["aircraft"]:
        assert {"label", "type", "model", "size", "private", "t", "lat", "lon", "alt", "trk"} == set(a)
        assert len(a["t"]) == len(a["lat"]) == len(a["lon"]) == len(a["alt"]) == len(a["trk"]) >= 6
        assert all(t % 5 == 0 for t in a["t"]) and a["t"] == sorted(a["t"])
    for w in r["warnings"]:
        assert {"a", "b", "start", "end", "ended", "t", "p", "chance", "ttc", "dist", "dz", "miss_nm", "miss_ft", "outcome",
                "unknown_why", "already_why", "enter", "lead_s", "inside"} == set(w)
        assert w["outcome"] in br.OUTCOMES and all(u <= v for u, v in w["inside"])
        assert len(w["t"]) == len(w["p"]) == len(w["chance"]) == len(w["ttc"]) == len(w["dist"]) == len(w["dz"])
        assert w["t"][0] == w["start"] and min(w["p"]) >= 0.10 - 5e-5
    for c in r["close"]:
        assert {"a", "b", "enter", "exit", "inside", "min_dist_nm", "dz_at_min_ft", "warned_before", "lead_s"} == set(c)
        assert c["inside"][0][0] == c["enter"] and c["inside"][-1][1] == c["exit"]
    assert {"aircraft", "positions", "evaluations", "eval_ms_median", "eval_ms_max", "close_approaches", "warned_before",
            "median_lead_s", "warnings", "warning_pairs", "pairs_came_close", "pairs_already_close", "pairs_did_not",
            "pairs_unknown", "warnings_came_close", "warnings_already_close", "warnings_did_not", "warnings_unknown",
            "unknown_recording_ends", "unknown_not_seen", "already_seen", "already_estimated"} <= set(r["summary"])
    assert r["evidence"] == {"fair_test": [{"new": "autopilot"}]}
    br.write(r, tmp_path)
    text = (tmp_path / "replay.json").read_text()
    assert json.loads(text) == json.loads(json.dumps(r))
    assert (tmp_path / "replay.js").read_text() == "window.REPLAY = " + text + ";\n"


def test_what_happened(replay):
    """The two meet after 150 s: one warning before it, one close approach, and the numbers agree with each other."""
    r, csv, counts = replay
    label = [a["label"] for a in r["aircraft"]]
    assert len(r["close"]) == 1 and len(r["warnings"]) >= 1
    c, w = r["close"][0], r["warnings"][0]
    assert {label[c["a"]], label[c["b"]]} == {"UAL123", "Cessna 172 Skyhawk"} == {label[w["a"]], label[w["b"]]}
    assert 130 <= c["enter"] <= 150 and c["exit"] > c["enter"] and c["min_dist_nm"] < 0.1 and c["dz_at_min_ft"] == 0
    assert w["outcome"] == "came_close" and w["enter"] == c["enter"] and w["lead_s"] == c["enter"] - w["start"] > 0
    assert c["warned_before"] and c["lead_s"] == w["lead_s"]
    assert w["inside"][0][0] == w["enter"] and w["already_why"] is None and w["unknown_why"] is None
    assert [u for u, v in w["inside"] if u <= c["exit"]] == [u for u, v in c["inside"]]      # the same seconds, seen inside
    assert w["dist"][0] > w["dist"][-1] and w["dz"][0] == 0     # closing, at the same height
    s = r["summary"]
    assert (s["close_approaches"], s["warned_before"], s["median_lead_s"]) == (1, 1, c["lead_s"])
    assert s["warnings"] == len(r["warnings"]) == len(csv) and s["warning_pairs"] == 1 == s["pairs_came_close"]
    assert s["pairs_did_not"] == s["pairs_unknown"] == s["pairs_already_close"] == 0 and s["aircraft"] == 3
    assert sum(s[f"warnings_{k}"] for k in br.OUTCOMES) == s["warnings"]
    assert s["positions"] == 3 * 800 and s["evaluations"] == counts["evaluations"] == 80
    # the same warnings as live_warnings.py writes, row for row
    for row, x in zip(csv.sort_values("start").itertuples(), r["warnings"]):
        assert pd.Timestamp(row.start).timestamp() == r["meta"]["t0"] + x["start"]
        assert pd.Timestamp(row.end).timestamp() == r["meta"]["t0"] + x["end"]
        assert (row.probability, row.seconds, row.distance_nm, row.height_ft) == (x["p"][0], x["ttc"][0], x["miss_nm"][0], x["miss_ft"][0])


def test_privacy(replay):
    r, _, _ = replay
    text = json.dumps(r)
    for secret in ("N787FM", "N12345", "A00001", "A00002", "A00003"):
        assert secret not in text.upper()
    assert not re.search(r'"N[1-9][0-9A-Z]{1,4}"', text)
    private = {a["label"]: a["private"] for a in r["aircraft"]}
    assert private == {"UAL123": False, "Cessna 172 Skyhawk": True, "Type not known": True}
    assert "receiver" not in text.lower()
    assert "private aircraft" not in text.lower()      # `private` is only the name of the field


def test_labels():
    """A call sign is shown only if it is a flight number of an operator with two aircraft, and no registration."""
    ops = {"AAL", "ACA", "RPC"}
    assert br.label_of("AAL2137", "BOEING 737-800", "B738", "N917NN", operators=ops) == ("AAL2137", False)
    assert br.label_of("AAL2137", "BOEING 737-800", "B738", "N917NN") == ("Boeing 737-800", True)     # no operators given: type only
    assert br.label_of("BAW26E", "BOEING 787-9", "B789", "G-ZBKD", operators=ops) == ("Boeing 787-9", True)   # the only BAW heard
    assert br.label_of("N5116J ", "PIPER PA-28-140/150/160/180", "P28A", "N5116J", operators=ops) == ("Piper PA-28-140/150/160/180", True)
    assert br.label_of("N787FM", operators=ops) == ("Type not known", True)
    assert br.label_of(None, None, "C172", operators=ops) == ("C172", True)
    assert br.label_of("CFOEG", "CESSNA 680 Citation Latitude", operators=ops) == ("Cessna 680 Citation Latitude", True)   # a registration
    assert br.label_of(float("nan"), float("nan"), float("nan"), operators=ops) == ("Type not known", True)
    assert br.label_of("ACA123", icao_hex="ACA123", operators=ops) == ("Type not known", True)      # never its own address
    assert br.label_of("N12", "N12345", operators=ops) == ("Type not known", True)                  # nor a name that is a registration
    # a registration that looks like a flight number: its own, or anyone's in the table, with or without the dash
    assert br.label_of("RPC3345", "AIRBUS A-320", "A320", "RP-C3345", operators=ops) == ("Airbus A-320", True)
    assert br.label_of("RPC3345", "AIRBUS A-320", "A320", None, operators=ops, registrations={"RPC3345"}) == ("Airbus A-320", True)
    assert br.label_of("RPC3345", "AIRBUS A-320", "A320", None, operators=ops) == ("RPC3345", False)   # nothing says it is one


def test_operators():
    """The three letters must begin the flight numbers of two different aircraft; registrations do not count."""
    names = {"A00001": ("UAL123", "N12345", "B738", None, None), "A00002": ("UAL9 ", "N77012", "B772", None, None),
             "A00003": ("RPC3345", None, "A320", None, None),                   # a Philippine registration, heard once
             "A00004": ("CUT1234", "CU-T1234", "IL96", None, None), "A00005": ("CUT1299", "CU-T1299", "IL96", None, None),
             "A00006": ("UPA1234", None, None, None, None), "A00007": ("N787FM", "N787FM", "C172", None, None),
             "A00008": ("DAL40", None, "A359", None, None), "A00009": ("DAL40", None, "A359", None, None),   # one call sign, two aircraft
             "ACA123": ("ACA123", None, None, None, None), "A0000A": ("ACA77", None, None, None, None)}      # its own address: not counted
    assert br.operators_of(names) == {"UAL", "DAL"}
    assert br.registrations_of(names) == {"N12345", "N77012", "CUT1234", "CUT1299", "N787FM"}
    ops, regs = br.operators_of(names), br.registrations_of(names)
    shown = {ic: br.label_of(v[0], v[3], v[2], v[1], ic, ops, regs) for ic, v in names.items()}
    assert {ic for ic, (_, private) in shown.items() if not private} == {"A00001", "A00002", "A00008", "A00009"}
    assert shown["A00003"] == ("A320", True) and shown["A00004"] == ("IL96", True) and shown["A00006"] == ("Type not known", True)


def test_check_private():
    """The last check before writing: it stops a leak, and does not stop a model that looks like an address."""
    def row(label, private=True, type_code=None, model=None):
        return {"label": label, "type": type_code, "model": model, "private": private}
    br.check_private({"aircraft": [row("UAL123", False, "B738", "Boeing 737-800"), row("Cessna 172 Skyhawk", True, "C172")]}, NAMES)
    for bad in (row("N787FM"), row("Cessna", model="built as N787FM"), row("Cessna", model="N-787FM"),
                row("N787FM", False), row("UAL123", False, "A00002"),       # a type that is an address
                row("BAW26E", False),                                        # only one BAW in the table
                row("UALX", False), {**row("Cessna"), "icao_hex": "x"}):
        with pytest.raises(ValueError):
            br.check_private({"aircraft": [bad]}, NAMES)
    # '767300' is a model and could be some other aircraft's address: not a leak, and it used to be refused
    names = {**NAMES, "767300": ("SIA1", None, None, None, None)}
    plane = row("Boeing 767300", True, "B763", "Boeing 767300")
    br.check_private({"aircraft": [plane]}, names)
    br.check_private({"aircraft": [plane]}, names, ["A00002"])
    with pytest.raises(ValueError):                     # but an aircraft's own address in its own row is one
        br.check_private({"aircraft": [plane]}, names, ["767300"])
    with pytest.raises(ValueError):                     # and so is its own registration
        br.check_private({"aircraft": [row("Boeing", model="Boeing N12345")]}, NAMES, ["A00001"])
    with pytest.raises(ValueError):                     # a call sign that is its own address
        br.check_private({"aircraft": [row("UAL123", False)]}, {**NAMES, "UAL123": ("UAL123", None, None, None, None)}, ["UAL123"])


def test_chance():
    assert br.chance(CHART, [0.0, 0.05, 0.25, 0.4, 0.4001, 0.9]) == [0.0, 0.1, 0.5, 0.8, None, None]
    real = br.read_chart()
    assert br.chance(real, [real["x_max"]])[0] is not None and br.chance(real, [real["x_max"] + 1e-6]) == [None]


def test_outcome():
    o = br.options(850.0)
    sec = np.arange(0, 1000)
    far, level = np.full(1000, 5.0), np.zeros(1000)
    assert br.outcome(100, 150, sec, far, level, 1000.0, 2000, o) == ("did_not", None, None)
    assert br.outcome(100, 150, sec, far, level, 1000.0, 449, o) == ("unknown", None, "recording_ends")        # the recording ends first
    assert br.outcome(100, 150, sec, far, level, 1000.0, 450, o) == ("did_not", None, None)
    close = far.copy()
    close[300:320] = 0.5
    assert br.outcome(100, 150, sec, close, level, 1000.0, 2000, o) == ("came_close", 300, None)
    assert br.outcome(100, 150, sec, close, level + 900, 1000.0, 2000, o) == ("did_not", None, None)  # 900 ft apart: not inside
    assert br.outcome(100, 150, sec, close, level, 1000.0, 310, o) == ("came_close", 300, None)     # seen before it ends
    assert br.outcome(0, 0, sec, close, level, 1000.0, 2000, o) == ("came_close", 300, None)       # the last second that counts
    assert br.outcome(0, 0, sec[1:], close[:-1], level[1:], 1000.0, 2000, o) == ("did_not", None, None)  # 301 s after: too late
    assert br.outcome(299, 310, sec, close, level, 1000.0, 2000, o) == ("came_close", 300, None)    # one second of warning is a forecast
    # the warning began with the pair inside: not a forecast
    assert br.outcome(300, 310, sec, close, level, 1000.0, 2000, o) == ("already_close", 300, "seen")
    assert br.outcome(305, 310, sec, close, level, 1000.0, 2000, o) == ("already_close", 305, "seen")
    assert br.outcome(319, 319, sec, close, level, 1000.0, 2000, o) == ("already_close", 319, "seen")
    assert br.outcome(320, 330, sec, close, level, 1000.0, 2000, o) == ("did_not", None, None)       # it had just left
    # not seen at the first second: "estimated" only if the engine had it inside and it was inside when next seen
    hole = (sec < 295) | (sec > 302)
    assert br.outcome(298, 310, sec[hole], close[hole], level[hole], 1000.0, 2000, o, True) == ("already_close", 303, "estimated")
    assert br.outcome(298, 310, sec[hole], close[hole], level[hole], 1000.0, 2000, o, False) == ("came_close", 303, None)
    assert br.outcome(290, 310, sec[hole], close[hole], level[hole], 1000.0, 2000, o, True) == ("came_close", 303, None)   # seen outside first
    assert br.outcome(100, 150, sec, far, level, 1000.0, 2000, o, True) == ("did_not", None, None)   # the engine was wrong: still a false warning
    lost = sec < 200                                                                           # track lost 1.5 NM apart
    assert br.outcome(100, 150, sec[lost], np.full(200, 1.5), level[lost], 1000.0, 2000, o) == ("unknown", None, "not_seen")
    gap = (sec < 200) | (sec > 205)                                                            # 5 s unseen, 5 NM apart
    assert br.outcome(100, 150, sec[gap], far[gap], level[gap], 1000.0, 2000, o) == ("did_not", None, None)


def test_stretches():
    assert br.stretches([]) == [] and br.stretches([7]) == [[7, 7]]
    assert br.stretches([3, 4, 5, 7, 9, 10]) == [[3, 5], [7, 7], [9, 10]]      # a second not seen inside ends a stretch


def steady(lat, lon, alt=3000.0, seconds=900):
    """A track with a position every second, standing still."""
    return (np.arange(T0, T0 + seconds, dtype=np.int64) * NS, np.tile([lat, lon, alt], (seconds, 1)))


def warned_row(a, b, start, last, dist):
    """One warning as run_engine returns it, on from `start` to `last`; `dist` is the engine's own distance at the start."""
    t = np.arange(T0 + start, T0 + last + 1, 5)
    n = len(t)
    return {"pair": (a, b), "start": T0 + start, "end": T0 + last + 5, "ended": True, "last": T0 + last, "t": t,
            "p": np.full(n, 0.3), "ttc": np.full(n, 60.0), "miss_nm": np.full(n, 0.5), "miss_ft": np.zeros(n),
            "dist": np.r_[dist, np.full(n - 1, 0.5)], "dz": np.zeros(n)}


def test_already_close_and_warned_before():
    """A warning that begins with the pair inside is `already_close`, and does not make a close approach `warned`."""
    o = br.options(850.0)
    P = {f"{x:06X}": steady(41.0 + k // 2, -88.0) for k, x in enumerate((A, B, C, 0xA00004, 0xA00005, 0xA00006))}   # pairs 60 NM apart
    for x in (B, 0xA00004, 0xA00006):                # the second of each pair: 5 NM north, but 0.5 NM from 300 s to 400 s
        t, p = P[f"{x:06X}"]
        p[:, 0] += 5 / 60
        p[300:401, 0] -= 4.5 / 60
    pairs = [(A, B), (C, 0xA00004), (0xA00005, 0xA00006)]
    d = pd.DataFrame({"icao1": [f"{a:06X}" for a, _ in pairs], "icao2": [f"{b:06X}" for _, b in pairs],
                      "t_s": T0 + 250, "t_enter_s": 50.0, "entered": True})      # the harness: each entered at 300 s
    warned = [warned_row(A, B, 200, 250, 5.0),                   # began outside, entered 100 s later
              warned_row(A, B, 320, 340, 0.5),                   # began inside
              warned_row(C, 0xA00004, 310, 330, 0.5),            # this pair was only ever warned from inside
              warned_row(0xA00005, 0xA00006, 100, 120, 5.0)]     # began outside, 200 s before the entry
    r = br.assemble(warned, {"positions": 0, "evaluations": 0, "ms": []}, P, {}, d, o, T0, T0 + 900, {}, CHART, 0.10,
                    airports_of=lambda view: [])
    w = {(x["a"], x["start"]): x for x in r["warnings"]}
    assert [(x["outcome"], x["already_why"], x["enter"], x["lead_s"]) for x in (w[0, 200], w[0, 320], w[2, 310], w[4, 100])] == [
        ("came_close", None, 300, 100), ("already_close", "seen", 320, None), ("already_close", "seen", 310, None),
        ("came_close", None, 300, 200)]
    assert w[0, 200]["inside"] == [[300, 400]] and w[0, 320]["inside"] == [[320, 400]] and w[2, 310]["inside"] == [[310, 400]]
    assert [(c["a"], c["enter"], c["exit"], c["inside"], c["warned_before"], c["lead_s"]) for c in r["close"]] == [
        (0, 300, 400, [[300, 400]], True, 100), (2, 300, 400, [[300, 400]], False, None), (4, 300, 400, [[300, 400]], True, 200)]
    s = r["summary"]
    assert (s["close_approaches"], s["warned_before"], s["median_lead_s"]) == (3, 2, 150.0)
    assert (s["warnings_came_close"], s["warnings_already_close"], s["already_seen"], s["already_estimated"]) == (2, 2, 2, 0)
    # of a pair: came close beats already close
    assert (s["warning_pairs"], s["pairs_came_close"], s["pairs_already_close"], s["pairs_unknown"], s["pairs_did_not"]) == (3, 2, 1, 0, 0)
    assert all(a["label"] == "Type not known" and a["private"] for a in r["aircraft"])


def test_nothing_heard(tmp_path):
    """A recording with no aircraft still gives a whole file."""
    o = br.options(850.0)
    r = br.assemble([], {"positions": 0, "evaluations": 0, "ms": []}, {}, {}, br.truth({}, {}, {}, AIRPORTS, o), o, T0, T0 + 60,
                    {}, CHART, 0.10, airports_of=lambda view: [])
    assert r["aircraft"] == r["warnings"] == r["close"] == [] and r["meta"]["duration_s"] == 60
    s = r["summary"]
    assert (s["aircraft"], s["warnings"], s["close_approaches"], s["median_lead_s"], s["eval_ms_median"]) == (0, 0, 0, None, None)
    assert all(s[f"pairs_{k}"] == s[f"warnings_{k}"] == 0 for k in br.OUTCOMES)
    br.write(r, tmp_path)
    assert json.loads((tmp_path / "replay.json").read_text())["meta"]["view"] == {"lat_min": 0.0, "lat_max": 0.0, "lon_min": 0.0, "lon_max": 0.0}


def test_close_events_merge():
    """Entries of a pair within 300 s of each other are one event, as forecast_check.entry_ids counts them."""
    o = br.options(850.0)
    sec, rng = np.arange(0, 2000), np.full(2000, 3.0)
    for a, b in ((100, 120), (200, 230), (900, 950)):
        rng[a:b + 1] = 0.4
    rng[210] = 0.2

    class Seen:
        def pair(self, a, b):
            return sec, rng, np.full(2000, 100.0), 1000.0

    d = pd.DataFrame({"icao1": "A00001", "icao2": "A00002", "t_s": [50, 60, 150, 700, 1500],
                      "t_enter_s": [50.0, 40.0, 50.0, 200.0, np.nan], "entered": [True, True, True, True, False]})
    assert br.close_events(d, Seen(), o) == [
        {"a": "A00001", "b": "A00002", "enter": 100, "exit": 230, "inside": [[100, 120], [200, 230]],
         "min_dist_nm": 0.2, "dz_at_min_ft": 100.0},
        {"a": "A00001", "b": "A00002", "enter": 900, "exit": 950, "inside": [[900, 950]],
         "min_dist_nm": 0.4, "dz_at_min_ft": 100.0}]
    assert br.close_events(d[~d.entered].reset_index(drop=True), Seen(), o) == []


def test_track_samples():
    """The last position of each 5 s step in which the aircraft was heard; silent steps are left out."""
    t = np.array([1.0, 3.0, 4.5, 21.0, 26.0]) * NS + T0 * NS
    p = np.column_stack([41 + np.arange(5) * 0.01, np.full(5, -88.0), [1000, 1010, 1040, 1100, 1200]])
    g, lat, lon, alt, trk = br.track_samples(t.astype(np.int64), p, None, T0, T0 + 100)
    assert (g - T0).tolist() == [5, 25, 30] and lat.tolist() == [41.02, 41.03, 41.04] and alt.tolist() == [1040, 1100, 1200]
    assert np.isnan(trk[0]) and trk[1:].tolist() == [0.0, 0.0]      # north, from the sample before
    vel = (np.array([T0 * NS + 24 * NS]), np.array([[200.0, 77.0, 0.0]]))
    assert br.track_samples(t.astype(np.int64), p, vel, T0, T0 + 100)[4][1:].tolist() == [77.0, 77.0]
