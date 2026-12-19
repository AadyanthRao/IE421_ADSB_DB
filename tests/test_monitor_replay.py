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
         "A00003": (None, None, None, None, None)}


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
        assert {"a", "b", "start", "end", "t", "p", "chance", "ttc", "dist", "dz", "outcome", "enter", "lead_s"} <= set(w)
        assert len(w["t"]) == len(w["p"]) == len(w["chance"]) == len(w["ttc"]) == len(w["dist"]) == len(w["dz"])
        assert w["t"][0] == w["start"] and min(w["p"]) >= 0.10 - 5e-5
    for c in r["close"]:
        assert {"a", "b", "enter", "exit", "inside", "min_dist_nm", "dz_at_min_ft", "warned_before", "lead_s"} == set(c)
        assert c["inside"][0][0] == c["enter"] and c["inside"][-1][1] == c["exit"]
    assert {"aircraft", "positions", "evaluations", "eval_ms_median", "eval_ms_max", "close_approaches", "warned_before",
            "median_lead_s", "warnings", "warning_pairs", "pairs_came_close", "pairs_did_not", "pairs_unknown"} <= set(r["summary"])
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
    assert w["dist"][0] > w["dist"][-1] and w["dz"][0] == 0     # closing, at the same height
    s = r["summary"]
    assert (s["close_approaches"], s["warned_before"], s["median_lead_s"]) == (1, 1, c["lead_s"])
    assert s["warnings"] == len(r["warnings"]) == len(csv) and s["warning_pairs"] == 1 == s["pairs_came_close"]
    assert s["pairs_did_not"] == s["pairs_unknown"] == 0 and s["aircraft"] == 3
    assert s["warnings_came_close"] + s["warnings_did_not"] + s["warnings_unknown"] == s["warnings"]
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
    assert private == {"UAL123": False, "Cessna 172 Skyhawk": True, "Private aircraft": True}
    assert "receiver" not in text.lower()


def test_labels():
    assert br.label_of("AAL2137", "BOEING 737-800", "B738", "N917NN") == ("AAL2137", False)
    assert br.label_of("N5116J ", "PIPER PA-28-140/150/160/180", "P28A", "N5116J") == ("Piper PA-28-140/150/160/180", True)
    assert br.label_of("N787FM") == ("Private aircraft", True)
    assert br.label_of(None, None, "C172") == ("C172", True)
    assert br.label_of("CFOEG", "CESSNA 680 Citation Latitude") == ("Cessna 680 Citation Latitude", True)   # a registration
    assert br.label_of(float("nan"), float("nan"), float("nan")) == ("Private aircraft", True)
    assert br.label_of("ACA123", icao_hex="ACA123") == ("Private aircraft", True)       # never its own address
    assert br.label_of("N12", "N12345") == ("Private aircraft", True)                   # nor a name that is a registration
    with pytest.raises(ValueError):
        br.check_private({"aircraft": [{"label": "N787FM", "type": None, "model": None, "private": True}]}, {})
    with pytest.raises(ValueError):
        br.check_private({"aircraft": [{"label": "Cessna", "type": None, "model": "A00002", "private": True}]}, NAMES)
    with pytest.raises(ValueError):
        br.check_private({"aircraft": [{"label": "N787FM", "type": None, "model": None, "private": False}]}, NAMES)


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
    assert br.outcome(305, 310, sec, close, level, 1000.0, 2000, o) == ("came_close", 305, None)    # inside already
    lost = sec < 200                                                                           # track lost 1.5 NM apart
    assert br.outcome(100, 150, sec[lost], np.full(200, 1.5), level[lost], 1000.0, 2000, o) == ("unknown", None, "not_seen")
    gap = (sec < 200) | (sec > 205)                                                            # 5 s unseen, 5 NM apart
    assert br.outcome(100, 150, sec[gap], far[gap], level[gap], 1000.0, 2000, o) == ("did_not", None, None)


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
