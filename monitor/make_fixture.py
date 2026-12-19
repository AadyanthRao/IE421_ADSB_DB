#!/usr/bin/env python3
"""Write a small SYNTHETIC replay.js for developing monitor.html.

Nothing in the output is real: aircraft, tracks, warnings and the
"evidence" rows are all invented, with a fixed seed, in the same shape as
the file monitor/build_replay.py writes from a real recording. The title
says so, and so should any screenshot made from it.

    python monitor/make_fixture.py --out /path/outside/repo/replay.js
    python monitor/make_fixture.py --out big/replay.js --aircraft 1700 --minutes 195 \
        --warnings 400 --close 190          # realistic size, for timing the page

Standard library only.
"""
import argparse
import datetime
import json
import math
import os
import random

STEP = 5
THRESHOLD = 0.10
DANGER_NM = 1.0
DANGER_FT = 850
HORIZON = 300
CAL_X_MAX = 0.499          # above this raw score the calibrated chance is unknown (null)
T0 = 1733670000            # 2024-12-08 15:00:00 UTC
VIEW = {"lat_min": 41.20, "lat_max": 42.70, "lon_min": -88.95, "lon_max": -86.85}
COS = math.cos(math.radians(41.95))

AIRPORTS = [
    ("ORD", "Chicago O'Hare", 41.9786, -87.9048, True, [(41.9837, -87.9330, 41.9840, -87.8840),
                                                         (41.9690, -87.9270, 41.9694, -87.8800),
                                                         (41.9950, -87.9200, 41.9655, -87.8830),
                                                         (42.0027, -87.9270, 42.0029, -87.8900)]),
    ("MDW", "Chicago Midway", 41.7860, -87.7524, True, [(41.7930, -87.7610, 41.7800, -87.7430),
                                                        (41.7800, -87.7610, 41.7925, -87.7440)]),
    ("PWK", "Chicago Executive", 42.1142, -87.9015, False, [(42.1200, -87.9080, 42.1080, -87.8950)]),
    ("DPA", "DuPage", 41.9078, -88.2486, False, [(41.9150, -88.2600, 41.9010, -88.2380),
                                                 (41.9080, -88.2620, 41.9080, -88.2350)]),
    ("GYY", "Gary/Chicago", 41.6163, -87.4128, False, [(41.6230, -87.4260, 41.6100, -87.4000)]),
    ("LOT", "Lewis University", 41.6073, -88.0962, False, [(41.6080, -88.1080, 41.6070, -88.0850)]),
    ("ARR", "Aurora Municipal", 41.7719, -88.4757, False, [(41.7790, -88.4850, 41.7650, -88.4670)]),
    ("UGN", "Waukegan", 42.4222, -87.8679, False, [(42.4290, -87.8760, 42.4160, -87.8600)]),
]

# (size, type code, model, speed kt range, altitude ft range, weight in the mix)
KINDS = [
    ("large", "B738", "Boeing 737-800", (230, 430), (4000, 36000), 22),
    ("large", "A320", "Airbus A320", (230, 430), (4000, 36000), 16),
    ("large", "B77W", "Boeing 777-300ER", (250, 470), (6000, 38000), 4),
    ("medium", "E75L", "Embraer 175", (210, 400), (3000, 32000), 14),
    ("medium", "CRJ7", "Bombardier CRJ-700", (210, 400), (3000, 32000), 9),
    ("medium", "C56X", "Cessna Citation Excel", (200, 380), (3000, 34000), 5),
    ("light", "C172", "Cessna 172", (85, 125), (1500, 5500), 12),
    ("light", "PA28", "Piper Cherokee", (90, 130), (1500, 6000), 7),
    ("light", "SR22", "Cirrus SR22", (120, 175), (2000, 9000), 5),
    ("helicopter", "EC35", "Airbus EC135", (60, 120), (600, 2200), 3),
    ("helicopter", "B407", "Bell 407", (60, 120), (600, 2200), 2),
    ("other", "BE20", "Beechcraft King Air", (160, 260), (3000, 22000), 3),
    ("unknown", "", "", (100, 300), (2000, 20000), 2),
]
AIRLINES = ["UAL", "AAL", "SWA", "DAL", "SKW", "ENY", "RPA", "FDX", "UPS", "JBU", "ASA", "NKS"]


def nm_between(lat1, lon1, lat2, lon2):
    dy = (lat2 - lat1) * 60.0
    dx = (lon2 - lon1) * 60.0 * math.cos(math.radians((lat1 + lat2) / 2))
    return math.hypot(dx, dy)


def move(lat, lon, trk_deg, nm):
    r = math.radians(trk_deg)
    return lat + nm * math.cos(r) / 60.0, lon + nm * math.sin(r) / (60.0 * COS)


class Maker:
    def __init__(self, seed, n_aircraft, minutes, n_warn, n_close):
        self.rng = random.Random(seed)
        self.duration = minutes * 60
        self.n_aircraft = n_aircraft
        self.n_warn = n_warn
        self.n_close = n_close
        self.aircraft = []
        self.warnings = []
        self.close = []
        self.used_labels = set()

    # ---- aircraft -----------------------------------------------------------
    def kind(self, want=None):
        pool = [k for k in KINDS if want is None or k[0] in want]
        return self.rng.choices(pool, weights=[k[5] for k in pool])[0]

    def label_for(self, kind):
        """(label, private) as build_replay.label_of gives them: an airline flight number, or else the model
        or type with `private` true, which means only "labelled with its type, not a call sign"."""
        rng = self.rng
        size, code, model = kind[0], kind[1], kind[2]
        if size in ("large", "medium") and code != "C56X" and rng.random() > 0.03:
            for _ in range(100):
                lab = rng.choice(AIRLINES) + str(rng.randint(10, 4999))
                if lab not in self.used_labels:
                    break
            self.used_labels.add(lab)
            return lab, False
        return (model or code or "Type not known"), True

    def add_track(self, kind, t_start, t_end, lat, lon, trk, kt, alt, vs_fpm=0.0, turn=0.0,
                  t_ref=None, gaps=True):
        """Fly from (lat, lon) at time t_ref (default t_start) along trk; keep samples in [t_start, t_end]
        that fall inside the recording. Returns the aircraft index, or None if nothing was heard."""
        rng = self.rng
        if t_ref is None:
            t_ref = t_start
        t_start = max(0, int(math.ceil(t_start / STEP)) * STEP)
        t_end = min(self.duration, int(t_end // STEP) * STEP)
        if t_end - t_start < 4 * STEP:
            return None
        # walk from the reference point backwards to t_start (straight), then forwards
        la, lo = move(lat, lon, trk, kt * (t_start - t_ref) / 3600.0)
        al = alt + vs_fpm * (t_start - t_ref) / 60.0
        gap_from = gap_to = -1
        if gaps and rng.random() < 0.18:
            gap_from = rng.randrange(t_start, t_end, STEP)
            gap_to = gap_from + rng.choice([10, 15, 20, 40, 60, 90])
        ts, lats, lons, alts, trks = [], [], [], [], []
        heading = trk
        for t in range(t_start, t_end + 1, STEP):
            heard = not (gap_from <= t < gap_to) and not (gaps and rng.random() < 0.015)
            if heard or t == t_start:
                ts.append(t)
                lats.append(round(la, 5))
                lons.append(round(lo, 5))
                alts.append(int(round(max(0, al) / 25.0) * 25))
                # now and then the direction of travel is missing, as in real data
                trks.append(None if gaps and rng.random() < 0.004 else int(round(heading)) % 360)
            heading = (heading + turn * STEP) % 360
            la, lo = move(la, lo, heading, kt * STEP / 3600.0)
            al += vs_fpm * STEP / 60.0
        label, private = self.label_for(kind)
        self.aircraft.append({"label": label, "type": kind[1], "model": kind[2], "size": kind[0],
                              "private": private, "t": ts, "lat": lats, "lon": lons, "alt": alts, "trk": trks})
        return len(self.aircraft) - 1

    def ambient(self, n):
        rng = self.rng
        made = 0
        while made < n:
            kind = self.kind()
            dwell = rng.randint(5 * 60, 40 * 60)
            t_start = rng.randint(-dwell + 60, self.duration - 60)
            lat = rng.uniform(VIEW["lat_min"] + 0.1, VIEW["lat_max"] - 0.1)
            lon = rng.uniform(VIEW["lon_min"] + 0.1, VIEW["lon_max"] - 0.1)
            kt = rng.uniform(*kind[3])
            alt = rng.uniform(*kind[4])
            vs = rng.choice([0, 0, 0, rng.uniform(-1500, 1500)])
            turn = rng.choice([0, 0, 0, rng.uniform(-0.6, 0.6)])
            idx = self.add_track(kind, t_start, t_start + dwell, lat, lon, rng.uniform(0, 360), kt, alt, vs, turn)
            if idx is not None:
                made += 1

    # ---- scripted pairs -----------------------------------------------------
    def sample_at(self, idx, t):
        ac = self.aircraft[idx]
        # tracks are short; a dict per aircraft is fine for a fixture
        m = ac.get("_at")
        if m is None:
            m = ac["_at"] = {tt: i for i, tt in enumerate(ac["t"])}
        i = m.get(t)
        if i is None:
            return None
        return ac["lat"][i], ac["lon"][i], ac["alt"][i]

    def pair(self, tc, miss_nm, dz_ft, lose_b_at=None):
        """Two aircraft whose closest point is at time tc, miss_nm apart and dz_ft apart in height."""
        rng = self.rng
        low = rng.random() < 0.55
        ka = self.kind(("light", "helicopter", "other") if low else ("large", "medium"))
        kb = self.kind(("light", "helicopter", "medium") if low else ("large", "medium"))
        lat = rng.uniform(VIEW["lat_min"] + 0.35, VIEW["lat_max"] - 0.35)
        lon = rng.uniform(VIEW["lon_min"] + 0.45, VIEW["lon_max"] - 0.45)
        ha = rng.uniform(0, 360)
        hb = (ha + rng.choice([-1, 1]) * rng.uniform(35, 170)) % 360
        kta = rng.uniform(*ka[3]) * (0.75 if not low else 1.0)
        ktb = rng.uniform(*kb[3]) * (0.75 if not low else 1.0)
        alt = rng.uniform(1800, 4500) if low else rng.uniform(5000, 14000)
        vs_b = rng.choice([0, 0, rng.uniform(-600, 600)])
        off_trk = rng.uniform(0, 360)
        latb, lonb = move(lat, lon, off_trk, miss_nm)
        before, after = rng.randint(420, 700), rng.randint(200, 420)
        a = self.add_track(ka, tc - before, tc + after, lat, lon, ha, kta, alt, 0.0, 0.0, t_ref=tc, gaps=False)
        b_end = tc + after if lose_b_at is None else lose_b_at
        b = self.add_track(kb, tc - before, b_end, latb, lonb, hb, ktb, alt + dz_ft, vs_b, 0.0, t_ref=tc, gaps=False)
        if a is None or b is None:
            return None
        return a, b

    def series(self, a, b, t_from, t_to):
        out = []
        for t in range(t_from, t_to + 1, STEP):
            sa, sb = self.sample_at(a, t), self.sample_at(b, t)
            if sa is None or sb is None:
                continue
            out.append((t, nm_between(sa[0], sa[1], sb[0], sb[1]), abs(sa[2] - sb[2])))
        return out

    def danger_span(self, a, b, t_from, t_to):
        inside = [(t, d, dz) for t, d, dz in self.series(a, b, t_from, t_to) if d < DANGER_NM and dz < DANGER_FT]
        if not inside:
            return None
        enter = inside[0][0]
        exit_ = enter
        best = inside[0]
        for t, d, dz in inside:
            if t - exit_ > STEP * 2:
                break
            exit_ = t
            if d < best[1]:
                best = (t, d, dz)
        return enter, exit_, best[1], best[2]

    def stretches(self, a, b, t_from, t_to):
        """[[first, last], ...] of the samples from t_from to t_to at which the pair is inside, joined while
        one follows the other a step later (the fixture has a position only every STEP seconds)."""
        out = []
        for t, d, dz in self.series(a, b, t_from, t_to):
            if d < DANGER_NM and dz < DANGER_FT:
                if out and t - out[-1][1] == STEP:
                    out[-1][1] = t
                else:
                    out.append([t, t])
        return out

    def add_warning(self, a, b, start, end, tc, peak, outcome, enter, why=None):
        rng = self.rng
        rows = self.series(a, b, start, end)
        if len(rows) < 3:
            return False
        t, p, chance, ttc, dist, dz, miss_nm, miss_ft = [], [], [], [], [], [], [], []
        d_min = min(r[1] for r in self.series(a, b, start, min(self.duration, tc + 60)) or rows)
        life = max(1, rows[-1][0] - rows[0][0])
        wobble = 0.0
        for tt, d, z in rows:
            x = (tt - rows[0][0]) / life
            if outcome == "did_not":
                shape = math.sin(math.pi * min(1.0, x * 1.05)) ** 0.8      # rises, then falls away
            else:
                shape = x ** 0.7                                            # keeps rising
            wobble = 0.7 * wobble + rng.uniform(-0.02, 0.02)
            score = min(0.985, max(THRESHOLD + 0.002, THRESHOLD + (peak - THRESHOLD) * shape + wobble))
            t.append(tt)
            p.append(round(score, 4))
            chance.append(None if score > CAL_X_MAX else round(0.95 * score ** 1.25, 4))
            ttc.append(max(0, tc - tt))
            dist.append(round(d, 3))
            dz.append(int(z))
            miss_nm.append(round(max(0.0, d_min + (d - d_min) * rng.uniform(0.0, 0.2)), 2))
            miss_ft.append(int(max(0, z + rng.uniform(-60, 60))))
        still_on = t[-1] >= self.duration
        self.warnings.append({"a": a, "b": b, "start": t[0], "end": t[-1] if still_on else t[-1] + STEP,
                              "ended": not still_on, "t": t, "p": p, "chance": chance,
                              "ttc": ttc, "dist": dist, "dz": dz, "miss_nm": miss_nm, "miss_ft": miss_ft,
                              "outcome": outcome, "unknown_why": why if outcome == "unknown" else None,
                              "already_why": "seen" if outcome == "already_close" else None,
                              "enter": enter, "lead_s": (enter - t[0]) if outcome == "came_close" else None,
                              "inside": []})
        return True

    def scripted(self):
        rng = self.rng
        n_close_warned = max(1, round(self.n_close * 0.8))
        n_unknown = max(2, round(self.n_warn * 0.10))
        n_did_not = max(1, self.n_warn - n_close_warned - n_unknown)
        n_unwarned = max(1, self.n_close - n_close_warned)
        lo, hi = 330, self.duration - 330

        made = 0
        while made < n_close_warned:                       # warned, then came close
            tc = rng.randrange(lo, hi, STEP)
            pr = self.pair(tc, rng.uniform(0.15, 0.8), rng.choice([-1, 1]) * rng.uniform(0, 600))
            if pr is None:
                continue
            a, b = pr
            span = self.danger_span(a, b, tc - 300, tc + 200)
            if span is None:
                continue
            enter, exit_, dmin, dzmin = span
            start = max(0, enter - rng.randrange(40, 285, STEP))
            end = min(self.duration, enter + rng.choice([0, 5, 10, 20]))
            if not self.add_warning(a, b, start, end, tc, rng.uniform(0.35, 0.95), "came_close", enter):
                continue
            w = self.warnings[-1]
            w["inside"] = self.stretches(a, b, enter, min(exit_, w["t"][-1] + HORIZON))
            self.close.append({"a": a, "b": b, "enter": enter, "exit": exit_, "inside": self.stretches(a, b, enter, exit_),
                               "min_dist_nm": round(dmin, 3),
                               "dz_at_min_ft": int(dzmin), "warned_before": w["start"] < enter,
                               "lead_s": (enter - w["start"]) if w["start"] < enter else None})
            made += 1

        made = 0
        while made < n_did_not:                            # warned, did not come close
            tc = rng.randrange(lo, hi, STEP)
            if rng.random() < 0.5:
                pr = self.pair(tc, rng.uniform(1.4, 4.0), rng.choice([-1, 1]) * rng.uniform(0, 700))
            else:
                pr = self.pair(tc, rng.uniform(0.2, 2.5), rng.choice([-1, 1]) * rng.uniform(1000, 2400))
            if pr is None:
                continue
            a, b = pr
            if self.danger_span(a, b, tc - 400, tc + 300) is not None:
                continue
            start = tc - rng.randrange(120, 300, STEP)
            end = tc - rng.randrange(-20, 80, STEP)
            if self.add_warning(a, b, max(0, start), min(self.duration, end), tc, rng.uniform(0.14, 0.62), "did_not", None):
                made += 1

        made = 0
        while made < n_unknown:                            # track lost, or the recording ended
            if made % 2 == 0:
                tc = rng.randrange(lo, hi, STEP)
                lost = tc - rng.randrange(40, 120, STEP)
                pr = self.pair(tc, rng.uniform(0.2, 1.5), rng.uniform(-500, 500), lose_b_at=lost)
                start, end = tc - rng.randrange(180, 290, STEP), lost
            else:
                tc = self.duration + rng.randrange(20, 200, STEP)
                pr = self.pair(tc, rng.uniform(0.2, 1.5), rng.uniform(-500, 500))
                start, end = tc - rng.randrange(220, 295, STEP), self.duration
            if pr is None:
                continue
            a, b = pr
            if self.danger_span(a, b, max(0, start), min(self.duration, end)) is not None:
                continue
            if self.add_warning(a, b, max(0, start), min(self.duration, end), tc, rng.uniform(0.2, 0.7), "unknown", None,
                                why="not_seen" if made % 2 == 0 else "recording_ends"):
                made += 1

        made = 0
        while made < n_unwarned:                           # came close with no warning beforehand
            tc = rng.randrange(lo, hi, STEP)
            pr = self.pair(tc, rng.uniform(0.3, 0.9), rng.uniform(-700, 700))
            if pr is None:
                continue
            a, b = pr
            span = self.danger_span(a, b, tc - 300, tc + 200)
            if span is None:
                continue
            self.close.append({"a": a, "b": b, "enter": span[0], "exit": span[1], "inside": self.stretches(a, b, span[0], span[1]),
                               "min_dist_nm": round(span[2], 3),
                               "dz_at_min_ft": int(span[3]), "warned_before": False, "lead_s": None})
            made += 1
            # every second one gets a warning that begins only once the pair is inside: "already_close".
            # It does not make the close approach "warned beforehand".
            if made % 2 == 1 and self.stretches(a, b, span[0], span[1])[0][1] >= span[0] + STEP:
                start = span[0] + STEP
                if self.add_warning(a, b, start, min(self.duration, start + 20), tc, rng.uniform(0.5, 0.95), "already_close", start):
                    self.warnings[-1]["inside"] = self.stretches(a, b, start, span[1])

    # ---- output -------------------------------------------------------------
    def build(self):
        self.scripted()
        self.ambient(max(0, self.n_aircraft - len(self.aircraft)))
        # shuffle aircraft order so scripted pairs are not all at the front
        order = list(range(len(self.aircraft)))
        self.rng.shuffle(order)
        new_index = {old: new for new, old in enumerate(order)}
        aircraft = [self.aircraft[old] for old in order]
        for ac in aircraft:
            ac.pop("_at", None)
        for row in self.warnings + self.close:
            row["a"], row["b"] = new_index[row["a"]], new_index[row["b"]]
        self.warnings.sort(key=lambda w: (w["start"], w["a"], w["b"]))
        self.close.sort(key=lambda c: (c["enter"], c["a"], c["b"]))

        pair_outcome = {}
        rank = {"came_close": 4, "already_close": 3, "unknown": 2, "did_not": 1}
        for w in self.warnings:
            key = (min(w["a"], w["b"]), max(w["a"], w["b"]))
            if rank[w["outcome"]] > rank.get(pair_outcome.get(key), 0):
                pair_outcome[key] = w["outcome"]
        leads = sorted(c["lead_s"] for c in self.close if c["warned_before"] and c["lead_s"] is not None)
        median = None
        if leads:
            m = len(leads) // 2
            median = leads[m] if len(leads) % 2 else (leads[m - 1] + leads[m]) / 2
        positions = sum(len(ac["t"]) for ac in aircraft)
        outcomes = list(pair_outcome.values())
        summary = {
            "aircraft": len(aircraft), "positions": positions, "evaluations": positions * 3,
            "eval_ms_median": 1.8, "eval_ms_max": 11.4,
            "close_approaches": len(self.close),
            "warned_before": sum(1 for c in self.close if c["warned_before"]),
            "median_lead_s": median,
            "warnings": len(self.warnings), "warning_pairs": len(pair_outcome),
            **{f"pairs_{k}": outcomes.count(k) for k in rank},
            **{f"warnings_{k}": sum(w["outcome"] == k for w in self.warnings) for k in rank},
            **{f"unknown_{k}": sum(w["unknown_why"] == k for w in self.warnings) for k in ("recording_ends", "not_seen")},
            **{f"already_{k}": sum(w["already_why"] == k for w in self.warnings) for k in ("seen", "estimated")},
        }

        def iso(epoch):
            return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        return {
            "meta": {"title": "Close-Approach Monitor (SYNTHETIC FIXTURE, not a real recording)",
                     "recording_utc": [iso(T0), iso(T0 + self.duration)], "t0": T0,
                     "duration_s": self.duration, "step_s": STEP, "threshold": THRESHOLD,
                     "danger": {"nm": DANGER_NM, "ft": DANGER_FT}, "horizon_s": HORIZON, "model": "autopilot",
                     "view": VIEW, "merge_s": 300.0, "max_gap_s": 30, "generated_utc": "2024-12-19T00:00:00Z", "commit": "fixture"},
            "airports": [{"id": i, "name": n, "lat": la, "lon": lo, "major": mj, "kind": "airport", "runways": [list(r) for r in rw]}
                         for i, n, la, lo, mj, rw in AIRPORTS],
            "aircraft": aircraft,
            "warnings": self.warnings,
            "close": self.close,
            "summary": summary,
            # invented numbers in the shape of verify/fresh_test.py rows
            "evidence": {"fair_test": [
                {"new": "autopilot", "old": "current", "false_old": 0.5, "false_new": 0.3, "difference": -0.2,
                 "low": -0.27, "high": -0.13, "verdict": "better", "entries_warned": 90, "of": 100},
                {"new": "roads", "old": "autopilot", "false_old": 0.4, "false_new": 0.39, "difference": -0.01,
                 "low": -0.03, "high": 0.01, "verdict": "not proven", "entries_warned": 95, "of": 100},
                {"new": "autopilot", "old": "autopilot at 1,000 ft", "false_old": 0.43, "false_new": 0.42,
                 "difference": -0.01, "low": -0.03, "high": 0.01, "verdict": "not proven",
                 "entries_warned": 94, "of": 100},
            ]},
        }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, help="path of the replay.js to write (keep it outside the repo)")
    ap.add_argument("--aircraft", type=int, default=150)
    ap.add_argument("--minutes", type=int, default=30)
    ap.add_argument("--warnings", type=int, default=25)
    ap.add_argument("--close", type=int, default=10)
    ap.add_argument("--seed", type=int, default=421)
    args = ap.parse_args()

    data = Maker(args.seed, args.aircraft, args.minutes, args.warnings, args.close).build()
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w") as f:
        f.write("window.REPLAY = ")
        json.dump(data, f, separators=(",", ":"))
        f.write(";\n")
    s = data["summary"]
    print(f"{args.out}: {os.path.getsize(args.out) / 1e6:.2f} MB, {s['aircraft']} aircraft, {s['positions']} positions, "
          f"{s['warnings']} warnings; pairs: {s['pairs_came_close']} came close, {s['pairs_already_close']} already close, "
          f"{s['pairs_did_not']} did not, {s['pairs_unknown']} unknown; {s['close_approaches']} close approaches")


if __name__ == "__main__":
    main()
