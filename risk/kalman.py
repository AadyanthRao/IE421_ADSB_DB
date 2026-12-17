"""Kalman filter for one aircraft's ADS-B reports, and where it will be next.

A Kalman filter repeats three steps for every message: predict where the
aircraft should be by now, compare that with what the message says, and settle
in between, weighted by how far each can be trusted. Besides the best estimate
it keeps the size of its likely error.

Three small filters run side by side:

    horizontal   position and velocity (east and north share one error, as both
                 axes have the same noise)
    heading      heading and turn rate; the turn rate is expected to die out
    vertical     altitude and climb rate

Looking ahead, the aircraft keeps its speed, finishes its present turn
(`turn_s`) and its present climb (`climb_s`) gradually, and the likely error
grows with time. Aircraft that have been turning or changing speed lately get a
faster growing error than steady ones (`busy`).

Units: seconds, NM, knots, feet, ft/min, degrees.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

NM_PER_DEG_LAT = 60.0


@dataclass
class Settings:
    # how far single reports can be trusted (1 sigma)
    pos_nm: float = 0.03
    vel_kt: float = 2.0
    head_deg: float = 1.0
    alt_ft: float = 20.0
    climb_fpm: float = 80.0
    # how much an aircraft may really change between reports
    accel: float = 1.5        # kt per sqrt(s)
    turn_change: float = 0.3  # deg/s per sqrt(s)
    climb_change: float = 150.0  # ft/min per sqrt(s)
    turn_memory_s: float = 20.0
    # looking ahead
    turn_s: float = 15.0      # 0: no turning, fly straight
    climb_s: float = 1e9      # 1e9: keeps climbing
    extra_nm: float = 0.0     # constant extra position error of a pair, NM per axis
    grow_kt: float = 2.0      # velocity drift of a steady aircraft, kt per sqrt(s)
    grow_busy: float = 0.0    # extra per unit of `busy`
    grow_fpm: float = 60.0    # climb-rate drift, ft/min per sqrt(s)
    grow_fpm_busy: float = 0.0
    busy_memory_s: float = 60.0


DEFAULTS = Settings()


# columns of a filtered state
COLS = ("lat", "lon", "vn", "ve", "pp", "pv", "vv", "head", "turn", "alt", "climb", "zz", "zc", "cc", "busy", "busy_z")


def _wrap(a):
    return (a + 180.0) % 360.0 - 180.0


class Filter:
    """The filter of one aircraft, one report at a time. `run` uses it on whole tracks, live_engine.py on a stream."""

    def __init__(self, s: Settings = DEFAULTS):
        self.s = s
        self.noise = ((s.accel / 3600) ** 2, s.turn_change ** 2, s.climb_change ** 2,
                      s.pos_nm ** 2, (s.vel_kt / 3600) ** 2, s.head_deg ** 2, s.alt_ft ** 2, s.climb_fpm ** 2)
        self.last = None   # time of the latest report used; None: nothing yet
        self.memory = None

    def step(self, now, kd, z):
        """Take in one report at `now` (s), not earlier than the one before. kd 0: z = lat, lon, alt_ft;
        kd 1: z = speed_kt, track_deg, climb_fpm. Returns the new state (COLS), or None if there is none yet."""
        s, last = self.s, self.last
        qv, qt, qc, rp, rv, rh, ra, rc = self.noise
        if last is not None:
            (lat, lon, vn, ve, pp, pv, vv, head, hh, ht, tt, turn, alt, climb, zz, zc, cc, busy, busy_z,
             heading_known) = self.memory
        if last is None or now - last > 120.0:  # first report, or silent too long to trust the old state
            if kd == 1:
                return None
            lat, lon, alt = z
            vn = ve = turn = climb = 0.0
            pp, pv, vv = rp, 0.0, (300 / 3600) ** 2  # speed unknown
            zz, zc, cc = ra, 0.0, 1500.0 ** 2
            head, hh, ht, tt = 0.0, 1e6, 0.0, 1.0
            busy = busy_z = 0.0
            heading_known = False
        else:
            dt = now - last
            if dt > 0:
                # predict
                f = math.exp(-dt / s.turn_memory_s)
                a = math.radians(turn * dt)
                c, n = math.cos(a), math.sin(a)
                vn0, ve0 = vn, ve
                vn, ve = vn0 * c - ve0 * n, vn0 * n + ve0 * c
                lat += (vn0 + vn) / 2 * dt / NM_PER_DEG_LAT
                lon += (ve0 + ve) / 2 * dt / (NM_PER_DEG_LAT * math.cos(math.radians(lat)))
                pp += 2 * dt * pv + dt * dt * vv + qv * dt ** 3 / 3
                pv += dt * vv + qv * dt * dt / 2
                vv += qv * dt
                head += turn * dt
                hh += 2 * dt * ht + dt * dt * tt + qt * dt ** 3 / 3
                ht = f * (ht + dt * tt) + qt * dt * dt / 2
                tt = f * f * tt + qt * dt
                turn *= f
                alt += climb * dt / 60
                zz += 2 * dt / 60 * zc + (dt / 60) ** 2 * cc + qc * dt ** 3 / 3 / 3600
                zc += dt / 60 * cc + qc * dt * dt / 2 / 60
                cc += qc * dt
                g = math.exp(-dt / s.busy_memory_s)
                busy *= g
                busy_z *= g
            if kd == 0:
                coslat = math.cos(math.radians(lat))
                en, ee, ez = (z[0] - lat) * 60, (z[1] - lon) * 60 * coslat, z[2] - alt
                S = pp + rp
                kp, kv = pp / S, pv / S
                lat += kp * en / 60
                lon += kp * ee / (60 * coslat)
                vn += kv * en
                ve += kv * ee
                pp, pv, vv = pp * (1 - kp), pv * (1 - kp), vv - kv * pv
                S = zz + ra
                kz, kc = zz / S, zc / S
                alt += kz * ez
                climb += kc * ez
                zz, zc, cc = zz * (1 - kz), zc * (1 - kz), cc - kc * zc
            else:
                r = math.radians(z[1])
                en, ee = z[0] * math.cos(r) / 3600 - vn, z[0] * math.sin(r) / 3600 - ve
                S = vv + rv
                kp, kv = pv / S, vv / S
                lat += kp * en / 60
                lon += kp * ee / (60 * math.cos(math.radians(lat)))
                vn += kv * en
                ve += kv * ee
                pp, pv, vv = pp - kp * pv, pv * (1 - kv), vv * (1 - kv)
                if heading_known:
                    eh = _wrap(z[1] - head)
                    S = hh + rh
                    k1, k2 = hh / S, ht / S
                    head += k1 * eh
                    turn += k2 * eh
                    hh, ht, tt = hh * (1 - k1), ht * (1 - k1), tt - k2 * ht
                else:
                    head, hh, ht, tt, turn, heading_known = z[1], rh, 0.0, 1.0, 0.0, True
                ec = z[2] - climb
                S = cc + rc
                kz, kc = zc / S, cc / S
                alt += kz * ec
                climb += kc * ec
                zz, zc, cc = zz - kz * zc, zc * (1 - kc), cc * (1 - kc)
                # recent manoeuvring: sideways acceleration (kt/s) and climb-rate surprise
                busy = max(busy, abs(math.radians(turn)) * math.hypot(vn, ve) * 3600)
                busy_z = max(busy_z, min(abs(ec), 2000.0) / 1000)
        self.last = now
        self.memory = (lat, lon, vn, ve, pp, pv, vv, head, hh, ht, tt, turn, alt, climb, zz, zc, cc, busy, busy_z,
                       heading_known)
        return (lat, lon, vn * 3600, ve * 3600, pp, pv * 3600, vv * 3600 ** 2, head, turn, alt, climb, zz, zc, cc,
                busy, busy_z)


def run(t_pos, pos, t_vel, vel, s: Settings = DEFAULTS):
    """Filter one aircraft. Times in seconds, sorted. pos: lat, lon, alt_ft; vel: speed_kt, track_deg,
    climb_fpm. Returns (times, states), one row per report, each from that report and earlier ones only."""
    t = np.concatenate([t_pos, t_vel])
    kind = np.concatenate([np.zeros(len(t_pos), int), np.ones(len(t_vel), int)])
    data = np.vstack([np.asarray(pos, float).reshape(-1, 3), np.asarray(vel, float).reshape(-1, 3)])
    order = np.lexsort((kind, t))
    T, K, Z = t[order].tolist(), kind[order].tolist(), data[order].tolist()
    out = np.full((len(T), len(COLS)), np.nan)
    f = Filter(s)
    for k, (now, kd, z) in enumerate(zip(T, K, Z)):
        state = f.step(now, kd, z)
        if state is not None:
            out[k] = state
    return np.array(T), out


def ahead(st: np.ndarray, t, s: Settings = DEFAULTS):
    """Where aircraft in states `st` (n rows) are after t seconds (broadcastable to n, or n x m with
    st[:, None, :]). Returns dict: north, east (NM from the state's position), alt_ft, and the
    likely error: var_h (NM^2 per axis), var_v (ft^2)."""
    c = {k: st[..., i] for i, k in enumerate(COLS)}
    t = np.asarray(t, float)
    h = t / 3600.0
    if s.turn_s > 0:
        # the turn dies out: total heading change turn * tau * (1 - e^(-t/tau)). The path is the
        # straight line at the final heading minus what is lost while turning (small-step sum).
        steps = 8
        u = (np.arange(steps) + 0.5) / steps
        T = t[..., None] * u
        a = np.radians(c["turn"][..., None] * s.turn_s * (1 - np.exp(-T / s.turn_s)))
        ca, sa = np.cos(a).mean(-1), np.sin(a).mean(-1)
        north, east = (c["vn"] * ca - c["ve"] * sa) * h, (c["vn"] * sa + c["ve"] * ca) * h
    else:
        north, east = c["vn"] * h, c["ve"] * h
    climb_t = s.climb_s * (1 - np.exp(-t / s.climb_s)) if s.climb_s < 1e8 else t
    alt = c["alt"] + c["climb"] * climb_t / 60
    g = s.grow_kt ** 2 + (s.grow_busy * c["busy"]) ** 2
    var_h = s.extra_nm ** 2 / 2 + c["pp"] + 2 * h * c["pv"] + h * h * c["vv"] + g * t ** 3 / 3 / 3600 ** 2
    gz = s.grow_fpm ** 2 + (s.grow_fpm_busy * c["busy_z"]) ** 2
    m = t / 60.0
    var_v = c["zz"] + 2 * m * c["zc"] + m * m * c["cc"] + gz * t ** 3 / 3 / 3600
    return {"north": north, "east": east, "alt_ft": alt, "var_h": var_h, "var_v": var_v}
