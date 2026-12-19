#!/usr/bin/env python3
"""Replay a recording through the live warning engine and write what a web page needs to play it back.

    python3 monitor/build_replay.py PARQUET_DIR --airports FAACIFP18 --types types.csv -o OUT_DIR
                                    [--from 2026-12-09T15:00Z --until 2026-12-09T16:00Z]
                                    [--threshold 0.10] [--vertical-ft 850] [--title "..."]

Writes OUT_DIR/replay.json and OUT_DIR/replay.js (the same object as `window.REPLAY = {...};`,
so the page also works when opened as a file), and copies monitor.html (and summary.html, if it
is there) beside them: open OUT_DIR/monitor.html. Nothing in them is typed in:

  warnings   live/live_warnings.run feeds live_warnings.reports to risk/live_engine.Engine and
             Warnings, exactly as live/live_warnings.py does; this file only listens. So the
             warnings are those live_warnings.py writes for the same window (--warnings-csv
             writes that very CSV, for comparing).
  close      what then happened, by the test harness's own definition and functions
             (verify/forecast_check.predict and observe, verify/kalman_compare.drop_low): a pair
             that was outside the danger volume (1 NM and --vertical-ft) at a 5 s moment, not left
             out as low at an airport (risk/ground.py), and seen inside within 300 s. Entry times
             of a pair no more than MERGE_S apart are one event (forecast_check.entry_ids).
  outcome    of a warning, in this order:
             "already_close"  the pair was already inside the volume when the warning began, so the
                              warning is not a forecast: it was seen inside at the warning's first
                              second (already_why "seen"); or it was not seen at that second, the
                              engine's own carried-forward positions put it inside (at or within both
                              limits, as the harness's "inside now"), and it was inside when next seen
                              (already_why "estimated").
             "came_close"     it was seen inside after the warning began and no later than 300 s after
                              the warning's last moment at or above the threshold. `enter` is the first
                              such second and lead_s = enter - start, always above 0. A warning that
                              stays on for a long time can so have a lead above 300 s.
             "did_not"        it was certainly not inside in that time.
             "unknown"        not knowable: the recording ends first ("recording_ends"), or the pair
                              was not seen at a moment when it could have been inside ("not_seen",
                              forecast_check.may_be_inside).
             Of a pair: came_close if any of its warnings came close, else already_close if any was,
             else unknown if any is, else did_not.
  warned     a close approach was `warned_before` if a warning for the pair that is not
             "already_close" (it began while the pair was outside) started before the entry and
             was on within 300 s before it. `lead_s` is the entry minus the start of the earliest
             such warning.
  chance     the raw score read off the chart in results/calibration_autopilot.json; null above
             the highest score the chart was fitted on.

Privacy: no address and no registration is written. An aircraft is labelled with its call sign
only if the call sign has the airline shape (three letters, then a digit and up to four more
letters or digits), is not shaped like a US registration, is not a registration in types.csv,
is not the aircraft's own address, and its three letters begin the airline-shaped call signs
of at least two different aircraft in the recording's aircraft table (an operator has several
flights; a foreign registration that merely looks like a flight number rarely shares its first
three letters with another aircraft). Any other aircraft has `private` true, which means only
"labelled with its type, not a call sign", and is labelled with its model or type code, or
"Type not known". The receiver's position is not written. Times are whole seconds after meta.t0.

Additions to the agreed layout, all from the same run: warnings[].miss_nm / miss_ft (the
separation the engine expects at the closest point; `dist` / `dz` are the separation now, from
the engine's own carried-forward positions), warnings[].ended (false: still on when the
recording ended), warnings[].unknown_why ("recording_ends" or "not_seen"), airports[].kind, meta.merge_s,
close[].inside (the stretches of consecutive seconds in which the pair was seen inside the
volume; an event can leave and come back within merge_s), warnings[].inside (the same, from the
warning's start to 300 s after its last moment at or above the threshold: it is how the page
knows a warned pair is inside now even when it has no close-approach event),
warnings[].already_why ("seen" or "estimated", for "already_close"), meta.max_gap_s,
summary.track_samples, summary.warnings_* and summary.pairs_* (by outcome, with already_close),
summary.unknown_* and summary.already_* (by reason).
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import shutil
import pickle
import re
import subprocess
import sys
import tempfile
import time

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, d) for d in ("live", "verify", "risk")]
import collision_risk as cr  # noqa: E402
import forecast_check as fc  # noqa: E402
import ground  # noqa: E402
import kalman_compare as kc  # noqa: E402
import live_engine  # noqa: E402
import live_warnings as lw  # noqa: E402

NS = 1_000_000_000
STEP_S = live_engine.STEP_S
MERGE_S = 300.0         # as the harness: kalman_compare.compare and fresh_test call entry_ids(d, 300.0)
MAX_GAP_S = 30          # the page must not draw a track across a longer silence
MIN_SAMPLES = 6
MAJOR_RUNWAY_FT = 6500
AIRLINE = re.compile(r"^[A-Z]{3}[0-9][0-9A-Z]{0,4}$")
N_NUMBER = re.compile(r"^N[1-9]([0-9]{0,4}|[0-9]{0,3}[A-Z]|[0-9]{0,2}[A-Z]{2})$")
RESULTS = os.path.join(ROOT, "results")
NO_NAME = "Type not known"      # the label of an aircraft with no call sign we show and no known type
OUTCOMES = ("came_close", "already_close", "unknown", "did_not")    # of a pair: the first that any of its warnings has


def options(vertical_ft: float):
    """The harness's options (verify/forecast_check.py defaults) as kalman_compare.prepare sets them."""
    o = fc.build_parser().parse_args(["x", "-o", "x"])
    o.vertical_ft, o.min_alt_ft = vertical_ft, -1e9
    return o


# --- the live engine ---------------------------------------------------------

class TimedEngine(live_engine.Engine):
    """The engine itself; only notes when an evaluation begins."""

    def evaluate(self, now):
        self.began = time.perf_counter()
        return super().evaluate(now)


class Listener(live_engine.Warnings):
    """The warnings themselves; also keeps the values of every moment a warning is on."""

    def __init__(self, threshold, engine):
        super().__init__(threshold)
        self.engine, self.ms = engine, []

    def update(self, now, pairs):
        started, ended = super().update(now, pairs)
        self.ms.append((time.perf_counter() - self.engine.began) * 1e3)  # evaluate + update, as live_warnings.run times it
        if self.active:
            ids, raw = self.engine._fresh(now)      # where the engine takes each aircraft to be now
            where = dict(zip(ids.tolist(), raw))
            for (a, b), w in self.active.items():
                (lat1, lon1, alt1), (lat2, lon2, alt2) = where[a], where[b]
                nm = float(np.hypot((lat2 - lat1) * 60, (lon2 - lon1) * 60 * np.cos(np.radians((lat1 + lat2) / 2))))
                w.setdefault("series", []).append((now // NS, *(w["now"][k] for k in (
                    "probability", "seconds", "distance_nm", "height_ft")), nm, abs(float(alt2 - alt1))))
        return started, ended


class Collected(lw.Output):
    """live_warnings.Output, silent on the screen; keeps each warning as it ends."""

    def __init__(self, path):
        super().__init__(path)
        self.done = []

    def started(self, w):
        pass

    def ended(self, w, now=None):
        with contextlib.redirect_stdout(io.StringIO()):
            super().ended(w, now)
        self.done.append((w, now))


def run_engine(stream, airports, threshold=0.10, vertical_ft=850.0, csv_path=None):
    """Feed the stream with live_warnings.run. Returns the warnings in the order of its CSV, and the counts."""
    count = {"positions": 0}

    def counted():
        for r in stream:
            if r[1] == lw.POSITION and r[4][0] == r[4][0] and r[4][1] == r[4][1] and r[4][2] == r[4][2]:
                count["positions"] += 1
            yield r

    tmp = None
    if csv_path is None:
        fd, tmp = tempfile.mkstemp(suffix=".csv")
        os.close(fd)
    try:
        engine = TimedEngine(live_engine.load_settings(), airports, vertical_ft)
        listener, out = Listener(threshold, engine), Collected(csv_path or tmp)
        report = lw.run(counted(), engine, listener, out)
    finally:
        if tmp:
            os.remove(tmp)
    rows = []
    for w, now in out.done:
        s = np.array(w["series"])
        rows.append({"pair": w["pair"], "start": w["start"] // NS, "end": (now or w["last"]) // NS, "ended": bool(now),
                     "last": w["last"] // NS, "t": s[:, 0].astype(np.int64), "p": s[:, 1], "ttc": s[:, 2],
                     "miss_nm": s[:, 3], "miss_ft": s[:, 4], "dist": s[:, 5], "dz": s[:, 6]})
    return rows, {"positions": count["positions"], "evaluations": len(listener.ms), "ms": listener.ms, "report": report}


# --- what then happened ------------------------------------------------------

def load_tracks(pqdir, t0, t1, o):
    """Positions and velocities as verify/kalman_compare.prepare reads them: {hex: (times ns, values)}."""
    pos, vel = cr.load_tracks(pqdir, t0, t1)
    if pos.empty:
        return {}, {}
    ac, own = cr.load_aircraft(pqdir), cr.df17_position_senders(pqdir)
    bad = set(ac.icao[ac.non_icao | (ac.icao >= cr.FIRST_UNASSIGNED_ICAO)])

    def tracks(d, cols):
        d = d[~d.icao.isin(bad) & ~((d.df == 18) & d.icao.isin(own))]
        d = d.assign(ns=d.t.astype("datetime64[ns, UTC]").astype("int64")).sort_values(["icao", "ns"], kind="stable")
        return {f"{k:06X}": (g.ns.to_numpy(), g[cols].to_numpy(float))
                for k, g in d.drop_duplicates(["icao", "ns"]).groupby("icao")}
    P, _ = fc.drop_jumps(tracks(pos, ["lat", "lon", "alt_ft"]), o.max_speed_kt)
    return P, tracks(vel, ["gs_kt", "track_deg", "vrate_fpm"])


def load_targets(pqdir, t0, t1):
    """Autopilot settings, read by verify/kalman_compare.targets_of (it wants a folder to keep them in)."""
    with tempfile.TemporaryDirectory() as work:
        with open(kc.targets_of((pqdir, work, "replay", t0, t1)), "rb") as f:   # our own file, just written
            return pickle.load(f)


def truth(P, V, targets, airports, o) -> pd.DataFrame:
    """The harness's predictions with a known outcome (verify/kalman_compare.prepare and load_day, in memory):
    one row per 5 s moment and pair, outside the volume then, not left out as low; `entered` within 300 s or not."""
    ev = fc.predict(P, V, o)
    if ev.empty:
        return pd.DataFrame({"icao1": [], "icao2": [], "t_s": [], "t_enter_s": [], "entered": np.zeros(0, bool)})
    ev = kc.drop_low(ev, P, targets, airports)
    ev = fc.observe(ev, P, V, o)
    d = ev[ev.group.isin(["entered", "stayed out"])].reset_index(drop=True)
    d["t_s"] = d.t_s.astype("int64")
    return d[["icao1", "icao2", "t_s", "t_enter_s", "entered"]]


class Seen:
    """Each pair's separation at the seconds both were seen, as forecast_check.observe works it out."""

    def __init__(self, P, V, o):
        self.P, self.V, self.o, self.one, self.two = P, V, o, {}, {}

    def track(self, ic):
        if ic not in self.one:
            self.one[ic] = (fc.observed_track(self.P[ic], self.o.max_gap) if ic in self.P and len(self.P[ic][0])
                            else (np.zeros(0, np.int64), np.zeros((0, 3))))
        return self.one[ic]

    def pair(self, a, b):
        """(seconds, distance NM, height difference ft, highest closing speed kt)."""
        if (a, b) not in self.two:
            (sa, A), (sb, B) = self.track(a), self.track(b)
            both, ia, ib = np.intersect1d(sa, sb, assume_unique=True, return_indices=True)
            A, B = A[ia], B[ib]
            n = (B[:, 0] - A[:, 0]) * fc.NM_PER_DEG_LAT
            e = (B[:, 1] - A[:, 1]) * fc.NM_PER_DEG_LAT * np.cos(np.radians((A[:, 0] + B[:, 0]) / 2))
            top = sum((self.V[x][1][:, 0].max() if x in self.V else 600.0) + self.o.speed_margin_kt for x in (a, b))
            self.two[a, b] = (both, np.hypot(n, e), B[:, 2] - A[:, 2], top)
        return self.two[a, b]


def inside(rng, dz, o):
    return (rng < o.radius_nm) & (np.abs(dz) < o.vertical_ft)


def stretches(seconds):
    """[[first, last], ...]: the runs of consecutive seconds in a sorted list of seconds."""
    s = np.asarray(seconds, dtype=np.int64)
    if not len(s):
        return []
    return [[int(x[0]), int(x[-1])] for x in np.split(s, np.flatnonzero(np.diff(s) > 1) + 1)]


def outcome(start, last, sec, rng, dz, closing_kt, data_end, o, engine_inside=False):
    """What followed a warning on from `start` to `last` (s). Returns (outcome, first second seen inside or None,
    why). `engine_inside`: the engine's own carried-forward positions put the pair inside at `start`.
    why, for "already_close": "seen" inside at `start`, or "estimated" (not seen at `start`, inside by the
    engine's positions, and inside when next seen). For "unknown": "recording_ends", or "not_seen" at a moment
    when the pair could have been inside."""
    until = last + int(o.horizon)
    hit = sec[inside(rng, dz, o) & (sec >= start) & (sec <= until)]
    if len(hit):
        enter = int(hit[0])
        if enter == start:
            return "already_close", enter, "seen"
        if engine_inside and not ((sec >= start) & (sec < enter)).any():
            return "already_close", enter, "estimated"
        return "came_close", enter, None
    if until > data_end:
        return "unknown", None, "recording_ends"
    if fc.may_be_inside(sec, rng, dz, start, until - start + 1, closing_kt, o).any():
        return "unknown", None, "not_seen"
    return "did_not", None, None


def close_events(d, seen: Seen, o, merge_s=MERGE_S):
    """The distinct entries of the harness: pair, entry, exit, and the closest point in between (hex strings, s)."""
    if not len(d) or not d.entered.any():
        return []
    e = d[d.entered].assign(at=lambda x: (x.t_s + x.t_enter_s).astype("int64"), event=fc.entry_ids(d, merge_s)[d.entered])
    g = e.groupby("event").agg(icao1=("icao1", "first"), icao2=("icao2", "first"), enter=("at", "min"), last=("at", "max"))
    g = g.sort_values(["icao1", "icao2", "enter"]).reset_index(drop=True)
    out = []
    for k, r in g.iterrows():
        sec, rng, dz, _ = seen.pair(r.icao1, r.icao2)
        ins = sec[inside(rng, dz, o)]
        same = k + 1 < len(g) and (g.icao1[k + 1], g.icao2[k + 1]) == (r.icao1, r.icao2)
        before = g.enter[k + 1] if same else np.inf
        i = int(np.searchsorted(ins, r["last"]))
        # it stays one event while it is seen inside again within merge_s, up to the pair's next event
        while i + 1 < len(ins) and ins[i + 1] - ins[i] <= merge_s and ins[i + 1] < before:
            i += 1
        leave = int(ins[i])
        m = (sec >= r.enter) & (sec <= leave)
        at = int(np.argmin(rng[m]))
        out.append({"a": r.icao1, "b": r.icao2, "enter": int(r.enter), "exit": leave,
                    "inside": stretches(ins[(ins >= r.enter) & (ins <= leave)]),     # when it was seen inside
                    "min_dist_nm": float(rng[m][at]), "dz_at_min_ft": float(abs(dz[m][at]))})
    return out


# --- what the page shows -----------------------------------------------------

def read_chart(path=None):
    with open(path or os.path.join(RESULTS, "calibration_autopilot.json")) as f:
        return json.load(f)


def chance(chart, p):
    """Raw scores to the share that came close at such a score; None above the chart's range."""
    p = np.asarray(p, float)
    c = np.interp(p, chart["x"], chart["y"])
    return [None if x > chart["x_max"] else round(float(y), 3) for x, y in zip(p, c)]


def plain_name(model, type_code):
    """'CESSNA 172 Skyhawk' -> 'Cessna 172 Skyhawk'; the type code if no name is known."""
    if isinstance(model, str) and model.strip():
        return " ".join(w.capitalize() if w.isalpha() and w.isupper() and len(w) > 2 else w for w in model.split())
    if isinstance(type_code, str) and type_code.strip():
        return type_code.strip()
    return NO_NAME


def squeeze(text) -> str:
    """'c-foeg ' -> 'CFOEG': letters and digits only, upper case; '' for anything that is not text."""
    return re.sub(r"[^A-Z0-9]", "", text.upper()) if isinstance(text, str) else ""


def flight_number(callsign) -> str:
    """The call sign if it has the airline shape and not that of a US registration, else ''."""
    c = callsign.strip().upper() if isinstance(callsign, str) else ""
    return c if AIRLINE.match(c) and not N_NUMBER.match(c) else ""


def registrations_of(names) -> set:
    """Every registration in the names table, without its dashes."""
    return {squeeze(r) for _, r, *_rest in names.values()} - {""}


def operators_of(names) -> set:
    """The three-letter beginnings shared by the airline-shaped call signs of at least two different aircraft.
    names: {hex: (call sign, registration, ...)}. A call sign that is a known registration does not count."""
    known, count = registrations_of(names), {}
    for ic, (callsign, *_rest) in names.items():
        c = flight_number(callsign)
        if c and c not in known and c != ic.upper():
            count[c[:3]] = count.get(c[:3], 0) + 1
    return {k for k, n in count.items() if n >= 2}


def label_of(callsign, model=None, type_code=None, registration=None, icao_hex=None, operators=frozenset(),
             registrations=frozenset()):
    """(label, private). The call sign is the label only if it is a flight number (flight_number), begins with
    one of `operators` (operators_of), and is neither one of `registrations`, nor this aircraft's own
    registration or address. Otherwise the label is the model or type, and `private` is True."""
    c = flight_number(callsign)
    own = {squeeze(x) for x in (registration, icao_hex)} - {""}
    if c and c[:3] in operators and c not in own and c not in registrations:
        return c, False
    name = plain_name(model, type_code)
    if N_NUMBER.match(name.upper()) or squeeze(name) in own or squeeze(name) in registrations:
        name = NO_NAME
    return name, True


def track_samples(t, p, vel, first_s, end_s, step_s=STEP_S):
    """One sample per step in which the aircraft was heard: its last position in that step, as reported.
    Returns (seconds, lat, lon, altitude, track) with track None where neither a velocity report of the
    last 20 s nor an earlier sample gives one."""
    g = np.arange(-(-max(first_s, int(t[0] // NS)) // step_s) * step_s, end_s + 1, step_s, dtype=np.int64)
    i = np.searchsorted(t, g * NS, side="right") - 1
    ok = (i >= 0) & (g * NS - t[np.maximum(i, 0)] < step_s * NS)
    g, i = g[ok], i[ok]
    lat, lon, alt = p[i].T
    trk = np.full(len(g), np.nan)
    if len(g) > 1:                              # from the sample before, if it is not too old
        dn = np.diff(lat) * 60
        de = np.diff(lon) * 60 * np.cos(np.radians(lat[1:]))
        moved = (np.diff(g) <= MAX_GAP_S) & (np.hypot(dn, de) > 0)
        trk[1:][moved] = np.degrees(np.arctan2(de, dn))[moved] % 360
    if vel is not None and len(g):
        tv, v = vel
        k = np.searchsorted(tv, g * NS, side="right") - 1
        fresh = (k >= 0) & (g * NS - tv[np.maximum(k, 0)] <= live_engine.MAX_AGE_NS)
        trk[fresh] = v[k[fresh], 1]
    return g, lat, lon, alt, trk


def read_airports(view, airports_csv=None, runways_csv=None):
    """Airports inside the view with their runways as lines. `major`: a tower and a runway of 6,500 ft or more (this includes Midway)."""
    a = pd.read_csv(airports_csv or os.path.join(RESULTS, "airports.csv"), dtype={"faa_id": str, "icao_id": str})
    r = pd.read_csv(runways_csv or os.path.join(RESULTS, "runways.csv"), dtype={"faa_id": str})
    a = a[a.lat.between(view["lat_min"], view["lat_max"]) & a.lon.between(view["lon_min"], view["lon_max"])]
    longest = r.groupby("faa_id").length_ft.max()
    r = r.dropna(subset=["end_lat", "end_lon"])
    lines = {}
    for (ident, _), g in r.groupby(["faa_id", "runway"]):
        if len(g) == 2:
            lines.setdefault(ident, []).append([round(float(x), 5) for x in (g.end_lat.iloc[0], g.end_lon.iloc[0],
                                                                             g.end_lat.iloc[1], g.end_lon.iloc[1])])
    return [{"id": x.icao_id if isinstance(x.icao_id, str) and x.icao_id else x.faa_id, "name": str(x["name"]),
             "lat": round(float(x.lat), 5), "lon": round(float(x.lon), 5),
             "major": bool(str(x.tower).startswith("ATCT") and longest.get(x.faa_id, 0) >= MAJOR_RUNWAY_FT),
             "kind": str(x.site_type), "runways": lines.get(x.faa_id, [])} for _, x in a.iterrows()]


def commit_of(root=ROOT):
    try:
        return subprocess.run(["git", "-C", root, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def clock(s) -> str:
    return pd.Timestamp(int(s), unit="s", tz="UTC").strftime("%Y-%m-%dT%H:%M:%SZ")


def assemble(warned, counts, P, V, d, o, t_first, t_last, names, chart, threshold, title=None, evidence=None,
             airports_of=read_airports):
    """The whole object. warned, counts: from run_engine. P, V: tracks. d: from truth(). t_first, t_last: the
    window in s. names: {hex: (call sign, registration, type, model, size)}."""
    t0 = t_first // STEP_S * STEP_S
    data_end = max((int(t[-1] // NS) for t, _ in P.values() if len(t)), default=t0)
    seen = Seen(P, V, o)
    horizon = int(o.horizon)

    close = close_events(d, seen, o)
    by_pair = {}
    ws = []
    for w in warned:
        a, b = (f"{x:06X}" for x in w["pair"])
        sec, rng, dz, closing = seen.pair(a, b)
        # the engine's own separation at the warning's first moment, by the harness's "inside now" rule
        engine_inside = bool(w["dist"][0] <= o.radius_nm and w["dz"][0] <= o.vertical_ft)
        what, enter, why = outcome(w["start"], w["last"], sec, rng, dz, closing, data_end, o, engine_inside)
        within = sec[inside(rng, dz, o) & (sec >= w["start"]) & (sec <= w["last"] + horizon)]
        ws.append({**w, "a": a, "b": b, "outcome": what, "enter": enter, "why": why, "inside": stretches(within)})
        by_pair.setdefault((a, b), []).append(ws[-1])
    for c in close:     # warned before: a warning that began while the pair was outside, started before the
        #                 entry and was on within 300 s before it
        starts = [w["start"] for w in by_pair.get((c["a"], c["b"]), ())
                  if w["outcome"] != "already_close" and w["start"] < c["enter"] <= w["last"] + horizon]
        c["warned_before"], c["lead_s"] = bool(starts), c["enter"] - min(starts) if starts else None

    # aircraft: all with enough samples, and every one in a warning or a close approach
    needed = {x for r in (*ws, *close) for x in (r["a"], r["b"])}
    aircraft, index, lats, lons = [], {}, [], []
    operators, registrations = operators_of(names), registrations_of(names)
    for ic in sorted(set(P) | needed):
        t, p = P.get(ic, (np.zeros(0, np.int64), np.zeros((0, 3))))
        g, lat, lon, alt, trk = (track_samples(t, p, V.get(ic), t0, t_last) if len(t) else (np.zeros(0, np.int64),) + (np.zeros(0),) * 4)
        if len(g) < MIN_SAMPLES and ic not in needed:
            continue
        callsign, registration, type_code, model, size = names.get(ic, (None,) * 5)
        label, private = label_of(callsign, model, type_code, registration, ic, operators, registrations)
        index[ic] = len(aircraft)
        aircraft.append({"label": label, "type": type_code if isinstance(type_code, str) else None,
                         "model": plain_name(model, None) if isinstance(model, str) and model.strip() else None,
                         "size": size if isinstance(size, str) else "unknown", "private": private,
                         "t": (g - t0).tolist(), "lat": np.round(lat, 4).tolist(), "lon": np.round(lon, 4).tolist(),
                         "alt": (np.round(alt / 25) * 25).astype(int).tolist(),
                         "trk": [None if x != x else int(round(x)) % 360 for x in trk.tolist()]})
        lats.append(lat)
        lons.append(lon)
    lat_all, lon_all = (np.concatenate(x) if x else np.zeros(0) for x in (lats, lons))
    if len(lat_all):    # the middle 90% of what was heard, on a round frame; the page can zoom out
        box = [*np.percentile(lat_all, [5, 95]), *np.percentile(lon_all, [5, 95])]
        view = {"lat_min": float(np.floor(box[0] * 4) / 4), "lat_max": float(np.ceil(box[1] * 4) / 4),
                "lon_min": float(np.floor(box[2] * 4) / 4), "lon_max": float(np.ceil(box[3] * 4) / 4)}
    else:
        view = {"lat_min": 0.0, "lat_max": 0.0, "lon_min": 0.0, "lon_max": 0.0}

    warnings = [{"a": index[w["a"]], "b": index[w["b"]], "start": w["start"] - t0, "end": w["end"] - t0, "ended": w["ended"],
                 "t": (w["t"] - t0).tolist(), "p": np.round(w["p"], 4).tolist(), "chance": chance(chart, w["p"]),
                 "ttc": np.round(w["ttc"]).astype(int).tolist(), "dist": np.round(w["dist"], 2).tolist(),
                 "dz": np.round(w["dz"]).astype(int).tolist(), "miss_nm": np.round(w["miss_nm"], 2).tolist(),
                 "miss_ft": np.round(w["miss_ft"]).astype(int).tolist(), "outcome": w["outcome"],
                 "unknown_why": w["why"] if w["outcome"] == "unknown" else None,
                 "already_why": w["why"] if w["outcome"] == "already_close" else None,
                 "enter": None if w["enter"] is None else w["enter"] - t0,
                 "lead_s": w["enter"] - w["start"] if w["outcome"] == "came_close" else None,
                 "inside": [[u - t0, v - t0] for u, v in w["inside"]]}
                for w in sorted(ws, key=lambda w: (w["start"], w["a"], w["b"]))]
    closes = [{"a": index[c["a"]], "b": index[c["b"]], "enter": c["enter"] - t0, "exit": c["exit"] - t0,
               "inside": [[u - t0, v - t0] for u, v in c["inside"]],
               "min_dist_nm": round(c["min_dist_nm"], 2), "dz_at_min_ft": int(round(c["dz_at_min_ft"])),
               "warned_before": c["warned_before"], "lead_s": c["lead_s"]}
              for c in sorted(close, key=lambda c: (c["enter"], c["a"], c["b"]))]

    # a pair came close if any of its warnings did; else it was already close if any was; else unknown if any is
    pairs = {k: {w["outcome"] for w in v} for k, v in by_pair.items()}
    kinds = [next(k for k in OUTCOMES if k in s) for s in pairs.values()]
    leads = [c["lead_s"] for c in closes if c["warned_before"]]
    ms = counts["ms"]
    summary = {"aircraft": len(aircraft), "positions": counts["positions"], "evaluations": counts["evaluations"],
               "eval_ms_median": round(float(np.median(ms)), 3) if ms else None,
               "eval_ms_max": round(float(np.max(ms)), 3) if ms else None,
               "close_approaches": len(closes), "warned_before": sum(c["warned_before"] for c in closes),
               "median_lead_s": float(np.median(leads)) if leads else None,
               "warnings": len(warnings), "warning_pairs": len(pairs),
               **{f"pairs_{k}": kinds.count(k) for k in OUTCOMES},
               "track_samples": int(len(lat_all)),
               **{f"warnings_{k}": sum(w["outcome"] == k for w in warnings) for k in OUTCOMES},
               **{f"unknown_{k}": sum(w["unknown_why"] == k for w in warnings) for k in ("recording_ends", "not_seen")},
               **{f"already_{k}": sum(w["already_why"] == k for w in warnings) for k in ("seen", "estimated")}}
    meta = {"title": title or f"Close-Approach Monitor, {clock(t_first)[:16].replace('T', ' ')} to {clock(t_last)[11:16]} UTC",
            "recording_utc": [clock(t_first), clock(t_last)], "t0": int(t0), "duration_s": int(t_last - t0),
            "step_s": STEP_S, "threshold": threshold, "danger": {"nm": o.radius_nm, "ft": o.vertical_ft},
            "horizon_s": horizon, "model": "autopilot", "view": view,
            "generated_utc": pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%dT%H:%M:%SZ"), "commit": commit_of(),
            "merge_s": MERGE_S, "max_gap_s": MAX_GAP_S}
    replay = {"meta": meta, "airports": airports_of(view), "aircraft": aircraft, "warnings": warnings, "close": closes,
              "summary": summary, "evidence": {"fair_test": evidence or []}}
    check_private(replay, names, sorted(index, key=index.get))
    return replay


def check_private(replay, names, hexes=None):
    """Stop rather than write an address or a registration. hexes: the address of each aircraft row, in order
    (never written); without it the rows cannot be compared with their own address and registration.

    A label that is a call sign must pass label_of's rule again. No label, type or model may hold a word
    shaped like a US registration or equal to a registration in `names`, or be one as a whole. An address is
    looked for only where it could leak: a call-sign label or a type equal to any address, and any word of a
    row's label, type or model equal to that aircraft's own address. (A model name is not compared with other
    aircraft's addresses: '767300' is a model and also somebody's address.)"""
    registrations, operators = registrations_of(names), operators_of(names)
    addresses = {ic.upper() for ic in names}
    for n, a in enumerate(replay["aircraft"]):
        if set(a) & {"icao", "hex", "icao_hex", "registration", "callsign"}:
            raise ValueError("an aircraft row has a field that names it")
        ic = hexes[n].upper() if hexes else None
        own = ({ic, squeeze(names.get(ic, (None, None))[1])} - {""}) if ic else set()
        if not a["private"]:
            c = a["label"]
            if flight_number(c) != c or c[:3] not in operators or c in registrations or c in addresses or c in own:
                raise ValueError(f"label {c!r} is not a call sign that may be shown")
        if squeeze(a["type"]) in addresses:
            raise ValueError(f"type {a['type']!r} is an address")
        for k in ("type", "model") if not a["private"] else ("label", "type", "model"):
            words = [*re.split(r"[^A-Z0-9]+", str(a[k] or "").upper()), squeeze(a[k])]
            for word in words:
                if N_NUMBER.match(word) or word in registrations or word in own:
                    raise ValueError(f"{k} {a[k]!r} would give away a registration or an address")


def read_names(pqdir, types_csv):
    """{hex: (call sign, registration, type, model, size)} from the recording's aircraft table and types.csv."""
    ac = cr.load_aircraft(pqdir)
    out = {h.upper(): (c if isinstance(c, str) else None, None, None, None, None) for h, c in zip(ac.icao_hex, ac.callsign)}
    if types_csv:
        for r in pd.read_csv(types_csv, dtype=str).itertuples():
            h = r.icao_hex.upper()
            out[h] = (out.get(h, (None,))[0], r.registration, r.type, r.model, r.size)
    return out


def read_evidence(path=None):
    path = path or os.path.join(RESULTS, "fair_test_dec", "plan_dec_rx1_answers.csv")
    if not os.path.exists(path):
        return []
    return json.loads(pd.read_csv(path).to_json(orient="records"))


def write(replay, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    text = json.dumps(replay, separators=(",", ":"), allow_nan=False)
    with open(os.path.join(out_dir, "replay.json"), "w") as f:
        f.write(text)
    with open(os.path.join(out_dir, "replay.js"), "w") as f:
        f.write("window.REPLAY = " + text + ";\n")
    return len(text)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("parquet_dir", help="a converted recording")
    ap.add_argument("--airports", required=True, metavar="CIFP", help="the FAA's coded procedures file, FAACIFP18")
    ap.add_argument("--types", metavar="CSV", help="types.csv from tools/aircraft_types.py")
    ap.add_argument("-o", "--out", required=True, metavar="OUT_DIR", help="folder for replay.json and replay.js (not in the repo)")
    ap.add_argument("--from", dest="t_from", help="ISO time, e.g. 2026-12-09T15:00Z")
    ap.add_argument("--until", dest="t_until")
    ap.add_argument("--threshold", type=float, default=0.10, help="warn from this score on (default 0.10)")
    ap.add_argument("--vertical-ft", type=float, default=850.0, help="height of the danger volume (default 850)")
    ap.add_argument("--title")
    ap.add_argument("--warnings-csv", metavar="CSV", help="also write the warnings as live/live_warnings.py does "
                    "(it holds addresses: keep it out of anything published)")
    a = ap.parse_args()

    first, last = cr.time_span(a.parquet_dir)       # the window, as live_warnings.reports cuts it
    t0 = max(first, cr._utc(a.t_from)) if a.t_from else first
    t1 = min(last + pd.Timedelta(1, "s"), cr._utc(a.t_until)) if a.t_until else last + pd.Timedelta(1, "s")
    o, airports = options(a.vertical_ft), ground.read_airports(a.airports)

    began = time.time()
    warned, counts = run_engine(lw.reports(a.parquet_dir, a.t_from, a.t_until), airports, a.threshold, a.vertical_ft,
                                a.warnings_csv)
    print(counts["report"], file=sys.stderr)
    print(f"engine: {time.time() - began:.0f} s", file=sys.stderr, flush=True)
    P, V = load_tracks(a.parquet_dir, t0, t1, o)
    d = truth(P, V, load_targets(a.parquet_dir, t0, t1), airports, o)
    print(f"outcomes: {time.time() - began:.0f} s", file=sys.stderr, flush=True)
    replay = assemble(warned, counts, P, V, d, o, int(t0.value // NS), int(-(-t1.value // NS)),
                      read_names(a.parquet_dir, a.types), read_chart(), a.threshold, a.title, read_evidence())
    size = write(replay, a.out)
    print(json.dumps(replay["summary"], indent=1))
    print(f"{a.out}/replay.json: {size / 1e6:.1f} MB", file=sys.stderr)
    here = os.path.dirname(os.path.abspath(__file__))
    for page in ("summary.html", "monitor.html"):       # the pages beside their data: open OUT_DIR/monitor.html
        if os.path.exists(os.path.join(here, page)):
            shutil.copyfile(os.path.join(here, page), os.path.join(a.out, page))
            print(f"open {os.path.join(a.out, page)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
