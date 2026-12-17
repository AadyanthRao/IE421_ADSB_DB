"""Close-approach warnings from a live stream of ADS-B reports.

The `autopilot` version of verify/KALMAN.md with the 850 ft height limit and the rule
for low aircraft (ground.py), one report at a time. Filter, autopilot rules and pair
probability are the same functions as in the evaluation, so the numbers are the same;
verify/live_equality.py checks that.

    engine = Engine(load_settings(), ground.read_airports("FAACIFP18"))
    for each report, in time order:
        for moment in engine.moments_before(t):      # every 5 s
            pairs = engine.evaluate(moment)
        engine.position(t, icao, lat, lon, alt_ft)   # or .velocity(...), .autopilot(...)

Only reports up to the moment itself are used. Times are whole nanoseconds (UTC). What is
kept per aircraft has a fixed size. Of an aircraft not heard for 10 minutes only the last
selected altitude and heading are kept, for a day: after a pause a different setting counts
as a change, as in the evaluation.

Rebroadcasts (TIS-B, ADS-R: `rebroadcast=True`) are used only for aircraft that have not
sent a position of their own so far. With the first own position the rebroadcast track is
dropped and the aircraft starts over.
"""

from __future__ import annotations

import json
import math
import os
from collections import deque

import numpy as np

import autopilot
import ground
import kalman
import pair_risk

NS = 1_000_000_000
STEP_S = 5
MAX_AGE_NS = 20 * NS                 # older positions and velocities are not used
SEARCH_NM, SEARCH_FT = 40.0, 6000.0  # only pairs this close are looked at
MAX_SPEED_KT, SLACK_NM = 1500.0, 0.5  # a fix further away than this allows is an error
FORGET_NS = 600 * NS
DAY_NS = 86400 * NS
SETTINGS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "verify", "kalman_settings.json")


def load_settings(path: str = SETTINGS) -> dict:
    with open(path) as f:
        return json.load(f)["autopilot"]


class Aircraft:
    """What is remembered about one aircraft."""

    def __init__(self):
        self.heard = 0                      # time of the latest report of any kind
        self.velocity = None                # time, (speed, track, climb), from a rebroadcast
        self.changes = deque(maxlen=200)    # autopilot settings, only rows where altitude or heading changed
        self.settings = None                # and the latest row: time, (altitude, pressure, heading, navigation mode)
        self.start_track()

    def start_track(self):
        self.own = False                    # the track comes from its own positions, not from a rebroadcast
        self.fixes = deque()                # accepted positions of the last 35 s: time, lat, lon, altitude
        self.previous = None                # latest position, accepted or not: time, lat, lon, accepted
        self.filter = self.state = self.zero = None


class Engine:
    def __init__(self, settings: dict, airports: np.ndarray, vertical_ft: float = 850.0):
        own = dict(settings)
        self.trust = {k: own.pop(k) for k in ("follow_alt", "follow_head", "hold_fpm")}
        self.s = kalman.Settings(**own)
        self.airports, self.vertical_ft = airports, vertical_ft
        self.aircraft: dict[int, Aircraft] = {}
        self.own: dict[int, int] = {}       # address: when it last sent a position of its own
        self.past: dict[int, tuple] = {}    # aircraft no longer heard: time, last selected altitude, last heading
        self.pressure: dict = {}            # (address, 5-minute step): time, [selected altitude, pressure setting]
        self.correction = (None, 0.0)       # step it was worked out for, feet
        self.next = None                    # next moment to evaluate, in steps of STEP_S
        self.late = 0                       # reports older than one already used: ignored

    # --- reports in -----------------------------------------------------------

    def _heard(self, t, icao) -> Aircraft:
        a = self.aircraft.get(icao)
        if a is None:
            a = self.aircraft[icao] = Aircraft()
            if icao in self.past:
                before, alt, heading = self.past.pop(icao)
                a.changes.append((before, (alt, np.nan, heading, np.nan)))
        a.heard = max(a.heard, t)
        return a

    def _late(self, t, a, latest) -> bool:
        """Is this report no newer than the latest of its kind, or older than what the filter has seen?"""
        if (latest is not None and t <= latest[0]) or (a.filter is not None and (t - a.zero) / NS < a.filter.last):
            self.late += 1
            return True
        return False

    def position(self, t: int, icao: int, lat, lon, alt_ft, rebroadcast: bool = False):
        """lat, lon or alt_ft may be NaN: a position message that could not be decoded still shows who sends its own."""
        if rebroadcast and icao in self.own:
            return
        if not rebroadcast:
            self.own[icao] = t
        if lat != lat or lon != lon or alt_ft != alt_ft:  # NaN
            return
        a = self._heard(t, icao)
        if not rebroadcast and not a.own:
            a.start_track()                 # what a rebroadcast told until now no longer counts
            a.own = True
            if a.velocity is not None and a.velocity[2]:
                a.velocity = None
        if self._late(t, a, a.previous):
            return
        good = True
        if a.previous is not None and a.previous[3]:  # right after a removed fix: start over
            t0, lat0, lon0, _ = a.previous
            d = math.hypot((lat - lat0) * 60, (lon - lon0) * 60 * math.cos(math.radians(lat)))
            good = d <= SLACK_NM + MAX_SPEED_KT * (t - t0) / 1e9 / 3600
        a.previous = (t, lat, lon, good)
        if not good:
            return
        a.fixes.append((t, lat, lon, alt_ft))
        while a.fixes[0][0] < t - 35 * NS:
            a.fixes.popleft()
        if a.filter is None:
            a.filter, a.zero = kalman.Filter(self.s), t
        a.state = a.filter.step((t - a.zero) / NS, 0, (lat, lon, alt_ft))

    def velocity(self, t: int, icao: int, speed_kt, track_deg, climb_fpm, rebroadcast: bool = False):
        if rebroadcast and icao in self.own:
            return
        a = self._heard(t, icao)
        if self._late(t, a, a.velocity):
            return
        a.velocity = (t, (speed_kt, track_deg, climb_fpm), rebroadcast)
        if a.filter is not None:            # None while silent for too long: the next position starts it again
            a.state = a.filter.step((t - a.zero) / NS, 1, a.velocity[1]) or a.state

    def autopilot(self, t: int, icao: int, alt_ft, hpa, heading, navigation):
        """Settings sent by the aircraft; NaN where a value is missing."""
        a = self._heard(t, icao)
        if a.settings is not None and t <= a.settings[0]:
            self.late += 1
            return
        row = (t, (alt_ft, hpa, heading, navigation))
        if a.settings is None or not _same(alt_ft, a.settings[1][0]) or not _same(heading, a.settings[1][2]):
            a.changes.append(row)
        a.settings = row
        if ground.pressure_usable(alt_ft, hpa):
            self.pressure.setdefault((icao, t // (ground.PRESSURE_STEP_S * NS)), row)

    # --- warnings out ---------------------------------------------------------

    def moments_before(self, t: int):
        """The evaluation moments that are over once a report of time t arrives."""
        if self.next is None:
            self.next = -(-t // (STEP_S * NS)) * STEP_S * NS
        while self.next < t:
            yield self.next
            self.next += STEP_S * NS

    def evaluate(self, now: int) -> dict:
        """All pairs within 40 NM and 6,000 ft at time `now`, as arrays: icao1, icao2, probability, seconds (to the
        closest point), distance_nm and height_ft (there). Also the number of aircraft with a fresh position."""
        if now // NS % 60 == 0:
            self._forget(now)
        ids, raw = self._fresh(now)
        i, j = _near(raw)
        used, rows = np.unique(np.r_[i, j], return_inverse=True)  # only aircraft in some pair
        i, j = rows[:len(i)], rows[len(i):]
        ids, craft = ids[used], [self.aircraft[k] for k in ids[used].tolist()]
        if len(i):
            last = np.array([a.fixes[-1][1:] for a in craft])
            h, nm = ground.above_ground(self.airports, *last.T, self._correction(now))
            keep = ~ground.left_out(h[i], nm[i], h[j], nm[j])
            i, j = i[keep], j[keep]
        out = np.zeros((0, 4))
        if len(i):
            st = np.array([a.state for a in craft])
            age = np.array([(now - a.zero) / NS - a.filter.last for a in craft])
            plans = np.vstack([_plan(a, now, st[k:k + 1]) for k, a in enumerate(craft)])
            out = pair_risk.outlook_with_plans(st, age, i, j, self.s, plans, **self.trust, vertical_ft=self.vertical_ft)
        return {"icao1": ids[i], "icao2": ids[j], "probability": out[:, 0], "seconds": out[:, 1],
                "distance_nm": out[:, 2], "height_ft": out[:, 3], "aircraft": len(raw)}

    def _fresh(self, now):
        """Aircraft with a fresh position and a velocity: addresses, and lat, lon, altitude carried forward to `now`.
        Used only to choose pairs; same rule as verify/forecast_check.states."""
        ids, rows = [], []
        for icao in sorted(self.aircraft):
            a = self.aircraft[icao]
            if not a.fixes or now - a.fixes[-1][0] > MAX_AGE_NS:
                continue
            if a.velocity is not None and now - a.velocity[0] <= MAX_AGE_NS:
                v = a.velocity[1]
            else:
                v = _velocity_from_fixes(a.fixes)
            if v is not None:
                ids.append(icao)
                rows.append((*a.fixes[-1], *v))
        if not rows:
            return np.zeros(0, int), np.zeros((0, 3))
        t = np.array([r[0] for r in rows])
        lat, lon, alt, speed, track, climb = np.array([r[1:] for r in rows], float).T
        age = (now - t) / 1e9
        lat = lat + speed * np.cos(np.radians(track)) * (age / 3600) / 60
        lon = lon + speed * np.sin(np.radians(track)) * (age / 3600) / (60 * np.cos(np.radians(lat)))
        return np.array(ids), np.column_stack([lat, lon, alt + climb * age / 60])

    def _correction(self, now) -> float:
        """Pressure correction (ft), worked out again every 5 minutes."""
        step = now // NS // ground.PRESSURE_STEP_S
        if self.correction[0] != step:
            oldest = step - ground.PRESSURE_S // ground.PRESSURE_STEP_S
            self.pressure = {k: v for k, v in self.pressure.items() if k[1] >= oldest}
            sent = {k: (np.array([t]), np.array([v])) for k, (t, v) in self.pressure.items()}
            self.correction = (step, float(ground.pressure_correction(sent, [now // NS])[0]))
        return self.correction[1]

    def _forget(self, now):
        for icao in [k for k, a in self.aircraft.items() if now - a.heard > FORGET_NS]:
            a = self.aircraft.pop(icao)
            if a.changes:
                self.past[icao] = (a.heard, *(next((r[1][c] for r in reversed(a.changes) if r[1][c] == r[1][c]), np.nan)
                                              for c in (0, 2)))  # the latest that is not missing
        self.past = {k: v for k, v in self.past.items() if now - v[0] <= DAY_NS}
        self.own = {k: t for k, t in self.own.items() if now - t <= DAY_NS}


class Warnings:
    """Which pairs are warned about: from the first evaluation at or above the threshold to the first below it."""

    def __init__(self, threshold: float = 0.10):
        self.threshold = threshold
        self.active: dict = {}

    def update(self, now: int, pairs: dict):
        """Returns the warnings that start and those that end now. self.active: all current ones, with the
        latest values and those at the highest probability so far."""
        before, self.active, started = self.active, {}, []
        for k in np.flatnonzero(pairs["probability"] >= self.threshold).tolist():
            pair = int(pairs["icao1"][k]), int(pairs["icao2"][k])
            values = {n: float(pairs[n][k]) for n in ("probability", "seconds", "distance_nm", "height_ft")}
            w = before.pop(pair, None)
            if w is None:
                w = {"pair": pair, "start": now, "first": values, "top": values, "top_time": now}
                started.append(w)
            elif values["probability"] > w["top"]["probability"]:
                w["top"], w["top_time"] = values, now
            w["now"] = values
            w["last"] = now                 # latest moment at or above the threshold
            self.active[pair] = w
        return started, list(before.values())


def _same(a, b) -> bool:
    return a == b or (a != a and b != b)    # NaN and NaN: both missing


def _near(raw):
    """Pairs (rows i < j) within the search distance."""
    i, j = np.triu_indices(len(raw), 1)
    if not len(i):
        return i, j
    lat, lon, alt = raw.T
    close = np.abs(alt[i] - alt[j]) <= SEARCH_FT
    i, j = i[close], j[close]
    x = 60 * np.cos(np.radians(lat.mean()))
    close = np.hypot((lon[j] - lon[i]) * x, (lat[j] - lat[i]) * 60) <= SEARCH_NM
    return i[close], j[close]


def _velocity_from_fixes(fixes):
    """Speed, track and climb rate from an earlier fix: 5 s older if there is one, else 2 s, else 0.5 s (then level)."""
    t, lat, lon, alt = fixes[-1]
    for span in (5.0, 2.0, 0.5):
        for t0, lat0, lon0, alt0 in reversed(fixes):
            if t0 <= t - int(span * NS):
                if t - t0 > 30 * NS:
                    break
                dt = (t - t0) / 1e9
                dn, de = (lat - lat0) * 60, (lon - lon0) * 60 * math.cos(math.radians(lat))
                return (math.hypot(dn, de) / dt * 3600, math.degrees(math.atan2(de, dn)) % 360,
                        (alt - alt0) / dt * 60 if span >= 2 else 0.0)
    return None


def _plan(a: Aircraft, now, st):
    """What the autopilot settings say now."""
    if a.settings is None or now - a.settings[0] > autopilot.STALE_S * NS:
        return np.array([[0.0, np.nan, np.nan]])
    rows = list(a.changes)
    if rows[-1][0] != a.settings[0]:
        rows.append(a.settings)
    return autopilot.plan(np.array([r[0] for r in rows]), np.array([r[1] for r in rows], float), np.array([now]), st)
