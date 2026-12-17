"""What an aircraft is about to do, from the autopilot settings it broadcasts.

Most airliners and many private aircraft send a "target state" message (type
code 29) about once a second, with the altitude and heading selected on the
autopilot panel. That tells us about a level-off, a climb or a turn before it
shows in the track. `plan` reads the settings; `ahead` predicts the path that
follows them, on top of the filtered state from kalman.py.

Rules, from how aircraft in the recording behaved on Nov 19 and 20:

    altitude   climbing or descending towards the selected altitude: stop there.
               At it: stay. Level, with the setting changed in the last minute:
               go there. (Changed within 15 s: 91% had moved towards it 2 minutes
               later. Changed long ago: often not followed, so it is ignored.)
    heading    followed if changed in the last 40 s, or if the aircraft is
               turning towards it now. Otherwise ignored: in navigation mode the
               heading knob is not connected, and it differs from the track for hours.

The selected altitude refers to the local air pressure, reported altitudes to
standard pressure; below 18,000 ft the difference is corrected with the
pressure setting sent in the same message (median error when level: 14 ft
instead of 316 ft). The selected heading is magnetic and knows no wind; the
track is true. Their median difference here is -3.8 degrees.
"""

from __future__ import annotations

import numpy as np

import kalman

NS = 1_000_000_000
STALE_S = 15.0           # settings older than this are not used
ALT_CHANGE_S = 60.0
HEAD_CHANGE_S = 40.0
TRACK_MINUS_HEADING = -3.8
BEGIN_FPM, BEGIN_DELAY_S = 1200.0, 8.0
NONE, STOP_AT, GO_TO, STAY = 0, 1, 2, 3


def plan(t_ns, settings, when_ns, st):
    """Settings in force at each time. settings: selected altitude (ft), pressure setting (hPa),
    selected heading (deg), navigation mode engaged (1, 0 or NaN). `st`: filtered states then.
    Returns (n x 3): altitude rule, target pressure altitude (ft), degrees still to turn (NaN: none)."""
    n = len(when_ns)
    out = np.column_stack([np.zeros(n), np.full(n, np.nan), np.full(n, np.nan)])
    if not len(t_ns):
        return out
    k = np.searchsorted(t_ns, when_ns, side="right") - 1
    ok = (k >= 0) & (when_ns - t_ns[np.maximum(k, 0)] <= STALE_S * NS)
    k = np.maximum(k, 0)

    def since_change(v, tol):
        """Seconds since the setting last changed; infinite if no change was seen."""
        have = np.flatnonzero(~np.isnan(v))
        if len(have) < 2:
            return np.full(n, np.inf)
        at = t_ns[have[1:]][np.abs(np.diff(v[have])) > tol]
        if not len(at):
            return np.full(n, np.inf)
        j = np.searchsorted(at, when_ns, side="right") - 1
        return np.where(j >= 0, (when_ns - at[np.maximum(j, 0)]) / NS, np.inf)

    c = {name: st[:, i] for i, name in enumerate(kalman.COLS)}
    alt, hpa, head, nav = settings[k].T
    target = alt + np.where(alt < 18000, (1013.25 - np.where(np.isnan(hpa), 1013.25, hpa)) * 27.5, 0.0)
    gap = target - c["alt"]
    good = ok & ~np.isnan(gap) & (alt > 0)
    moving = np.abs(c["climb"]) > 300
    fresh = since_change(settings[:, 0], 50) < ALT_CHANGE_S
    mode = np.select([good & (np.abs(gap) < 150) & ~moving, good & moving & (gap * c["climb"] > 0), good & fresh],
                     [STAY, STOP_AT, GO_TO], NONE)
    out[:, 0] = mode
    out[mode != NONE, 1] = target[mode != NONE]
    track = np.degrees(np.arctan2(c["ve"], c["vn"]))
    turn = (head + TRACK_MINUS_HEADING - track + 180) % 360 - 180
    h = settings[:, 2].copy()
    known = ~np.isnan(h)
    h[known] = np.degrees(np.unwrap(np.radians(h[known])))  # 359 to 1 is a change of 2
    follows = (since_change(h, 2) < HEAD_CHANGE_S) | ((np.abs(c["turn"]) > 0.7) & (turn * c["turn"] > 0))
    use = ok & ~np.isnan(turn) & (nav != 1) & follows & (np.abs(turn) < 170)
    out[use, 2] = turn[use]
    return out


def ahead(st, plans, t, s: kalman.Settings, hold_fpm: float):
    """Like kalman.ahead, but following the plan where there is one. `hold_fpm`: climb-rate drift
    (ft/min per sqrt(s)) of an aircraft that follows its altitude setting."""
    r = kalman.ahead(st, t, s)
    t = np.broadcast_to(np.asarray(t, float), r["north"].shape)
    c = {name: np.broadcast_to(st[..., i], t.shape) for i, name in enumerate(kalman.COLS)}
    mode, target, turn = (np.broadcast_to(plans[..., i], t.shape) for i in range(3))
    # vertical
    gap = target - c["alt"]
    moved = np.where(mode == GO_TO, np.sign(gap) * BEGIN_FPM * np.maximum(t - BEGIN_DELAY_S, 0) / 60, c["climb"] * t / 60)
    path = np.where(mode == STAY, target, c["alt"] + np.sign(gap) * np.minimum(np.abs(gap), np.abs(moved)))
    on = mode != NONE
    m = t / 60
    held = c["zz"] + hold_fpm ** 2 * t ** 3 / 3 / 3600
    still_moving = held + 2 * m * c["zc"] + m * m * (c["cc"] + 300.0 ** 2)  # when it gets there depends on the rate
    r["alt_ft"] = np.where(on, path, r["alt_ft"])
    r["var_v"] = np.where(on, np.where((mode == STAY) | (np.abs(moved) >= np.abs(gap)), held, still_moving), r["var_v"])
    # horizontal: a turn at the usual bank, then straight
    on = ~np.isnan(turn)
    speed = np.maximum(np.hypot(c["vn"], c["ve"]), 1.0)
    rate = np.radians(np.minimum(3.0, 500.0 / speed)) * np.where(turn >= 0, 1.0, -1.0)  # about 25 degrees of bank
    full = np.abs(np.radians(np.where(on, turn, 0.0)) / rate)
    a0, T = np.arctan2(c["ve"], c["vn"]), np.minimum(t, full)
    v = speed / 3600
    a1 = a0 + rate * T
    north = v / rate * (np.sin(a1) - np.sin(a0)) + v * (t - T) * np.cos(a1)
    east = v / rate * (np.cos(a0) - np.cos(a1)) + v * (t - T) * np.sin(a1)
    r["north"], r["east"] = np.where(on, north, r["north"]), np.where(on, east, r["east"])
    return r
