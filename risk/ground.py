"""Height above the ground, and which low aircraft to leave out of the warnings.

ADS-B altitudes are pressure altitudes: on a high-pressure day an aircraft on
the runway at Midway (620 ft above sea level) reports about 300 ft. So

    height = reported altitude + pressure correction - height of the nearest airport

The correction comes from the pressure setting that low aircraft broadcast with
their autopilot settings (median of the last half hour, 27.5 ft per hPa). The
nearest airport stands in for the ground, which is nearly flat around Chicago;
in hills this would need a terrain map.

An aircraft is "at an airport" when it is close to one and low: parked, taking
off, landing or in the circuit. Two aircraft are left out together only if both
are at an airport. A helicopter passing under an airliner is therefore checked
at any height, and so is an aircraft crossing the approach of another one.
"""

from __future__ import annotations

import numpy as np

NS = 1_000_000_000
FT_PER_HPA = 27.5
NEAR_NM, LOW_FT = 5.0, 1000.0     # "at an airport"
ON_GROUND_FT = 150.0              # this low away from any airport: parked or on a pad
PRESSURE_S, PRESSURE_STEP_S = 1800, 300


def read_airports(path) -> np.ndarray:
    """Airports in the FAA's coded procedures file (CIFP, ARINC 424): rows lat, lon, elevation in ft."""
    out = []
    with open(path, encoding="latin-1") as f:
        for r in f:
            if r[:1] == "S" and r[4:5] == "P" and r[12:13] == "A" and r[21:22] in "01":
                try:
                    lat, lon = (sign * (int(s[:-6]) + int(s[-6:-4]) / 60 + int(s[-4:]) / 360000)
                                for s, sign in ((r[33:41], 1 if r[32] == "N" else -1), (r[42:51], 1 if r[41] == "E" else -1)))
                    out.append((lat, lon, float(r[56:61])))
                except ValueError:
                    continue                          # a field is blank
    return np.array(out).reshape(-1, 3)


def pressure_usable(selected_alt_ft, hpa):
    return (hpa > 950) & (hpa < 1060) & (selected_alt_ft < 10000)  # higher up 1013.25 is set by rule


def pressure_correction(targets, when_s) -> np.ndarray:
    """Feet to add to a pressure altitude at each time (s), from settings sent before it. 0 if none.
    targets: {icao: (times ns, [selected altitude, pressure setting hPa, ...])}, as autopilot.plan reads."""
    t, p = [np.zeros(0, np.int64)], [np.zeros(0)]
    for times, v in targets.values():
        use = pressure_usable(v[:, 0], v[:, 1])
        # one value per aircraft and step, so that nobody counts a hundred times
        _, first = np.unique(times[use] // (PRESSURE_STEP_S * NS), return_index=True)
        t.append(times[use][first])
        p.append(v[use, 1][first])
    t, p = np.concatenate(t) // NS, np.concatenate(p)
    order = np.argsort(t, kind="stable")
    t, p = t[order], p[order]
    step = np.asarray(when_s) // PRESSURE_STEP_S
    out = np.zeros(len(step))
    for s in np.unique(step):                         # up to the start of the step: nothing from later
        a, b = np.searchsorted(t, [s * PRESSURE_STEP_S - PRESSURE_S, s * PRESSURE_STEP_S])
        if b > a:
            out[step == s] = (np.median(p[a:b]) - 1013.25) * FT_PER_HPA
    return out


def above_ground(airports, lat, lon, alt_ft, correction_ft):
    """(height above the nearest airport in ft, distance to it in NM)."""
    from scipy.spatial import cKDTree
    k = np.cos(np.radians(np.mean(airports[:, 0]) if not len(lat) else np.nanmean(lat)))
    near, n = cKDTree(np.column_stack([airports[:, 0] * 60, airports[:, 1] * 60 * k])).query(
        np.column_stack([np.nan_to_num(lat) * 60, np.nan_to_num(lon) * 60 * k]))
    return alt_ft + correction_ft - airports[n, 2], near


def at_airport(height_ft, airport_nm, near_nm=NEAR_NM, low_ft=LOW_FT) -> np.ndarray:
    return (airport_nm < near_nm) & (height_ft < low_ft)


def left_out(h1, nm1, h2, nm2, near_nm=NEAR_NM, low_ft=LOW_FT) -> np.ndarray:
    """Pairs not to warn about: both at an airport, or either on the ground."""
    on_ground = (h1 < ON_GROUND_FT) | (h2 < ON_GROUND_FT)
    return on_ground | (at_airport(h1, nm1, near_nm, low_ft) & at_airport(h2, nm2, near_nm, low_ft))
