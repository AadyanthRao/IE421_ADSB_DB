#!/usr/bin/env python3
"""Close-approach warnings as they would appear live, with risk/live_engine.py.

    python3 live/live_warnings.py PARQUET_DIR --airports FAACIFP18 -o warnings.csv
                                  [--from 2026-11-20T18:00Z --until 2026-11-20T20:00Z] [--speed 1]
    python3 live/live_warnings.py --follow ~/adsb_live --airports FAACIFP18 -o warnings.csv

The first form replays a converted recording, as fast as possible or at --speed times
real time. The second follows live/pi_ingest.py: it starts with the newest period in
OUT/parquet that is completely converted and goes on with each new one, until Ctrl-C.

Prints a line when a warning starts and when it ends, writes one CSV row per warning
when it ends, and at the end reports how long the calculation took.

Limits of --follow: pi_ingest.py writes a period only when it is over. With its default of
one hour, warnings come up to an hour late; with --rotate-seconds 10 some 10 s plus the
conversion. For warnings without delay the converter would have to hand over each message
as it is decoded, which beast2parquet cannot do yet.

A replay takes one thing from the whole recording: which addresses are not aircraft
addresses (aircraft.non_icao). The tables do not keep that mark per message.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time

import numpy as np
import pandas as pd
import pyarrow.dataset as ds

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "risk"))
import collision_risk as cr  # noqa: E402
import ground  # noqa: E402
import live_engine  # noqa: E402

POSITION, VELOCITY, AUTOPILOT = 0, 1, 2
TABLES = [("airborne_position", ["lat", "lon", "alt_ft", "alt_gnss"]), ("velocity", ["gs_kt", "track_deg", "vrate_fpm"]),
          ("target_state", ["selected_alt_ft", "baro_setting_hpa", "selected_heading_deg", "lnav"])]
COLUMNS = ["hex1", "hex2", "start", "end", "ended", "probability", "seconds", "distance_nm", "height_ft",
           "top_time", "top_probability", "top_seconds", "top_distance_nm", "top_height_ft"]


def reports(pqdir: str, t_from=None, t_until=None, chunk_s: float = 300.0):
    """The reports of a converted recording in time order: (time ns, kind, address, rebroadcast, values).
    Reads a few minutes at a time."""
    first, last = cr.time_span(pqdir)
    t0 = max(first, cr._utc(t_from)) if t_from else first
    end = min(last + pd.Timedelta(1, "s"), cr._utc(t_until)) if t_until else last + pd.Timedelta(1, "s")
    ac = cr.load_aircraft(pqdir)
    not_aircraft = ac.icao[ac.non_icao | (ac.icao >= cr.FIRST_UNASSIGNED_ICAO)].to_numpy()
    messages, *tables = (ds.dataset(os.path.join(pqdir, f"{n}.parquet")) for n in ("messages", *(n for n, _ in TABLES)))
    f = ds.field
    while t0 < end:
        t1 = min(t0 + pd.Timedelta(chunk_s, "s"), end)
        m = messages.to_table(columns=["msg_id", "t", "icao", "df"], filter=f("df").isin([17, 18])
                              & (f("t") >= cr._ts(t0)) & (f("t") < cr._ts(t1))).to_pandas().dropna(subset=["icao"])
        t0 = t1
        m = m[~m.icao.isin(not_aircraft)]
        if m.empty:
            continue
        m["t"] = m.t.astype("datetime64[ns, UTC]").astype("int64")
        parts = []
        for kind, (table, (_, cols)) in enumerate(zip(tables, TABLES)):
            d = table.to_table(columns=["msg_id", *cols], filter=(f("msg_id") >= int(m.msg_id.min()))
                               & (f("msg_id") <= int(m.msg_id.max()))).to_pandas().merge(m, on="msg_id")
            if kind == POSITION:            # GNSS height is no pressure altitude: not usable, but still an own position
                d.loc[d.alt_gnss, "alt_ft"] = np.nan
                d["alt_gnss"] = np.nan
            if kind == VELOCITY:            # as in collision_risk.load_tracks
                d = d.dropna(subset=["gs_kt", "track_deg"]).fillna({"vrate_fpm": 0})
            if kind == AUTOPILOT:
                d = d[d.df == 17].assign(lnav=lambda x: x.lnav.map({True: 1.0, False: 0.0}))
            parts.append(pd.DataFrame(d[cols].to_numpy(float, na_value=np.nan)).reindex(columns=range(4)).assign(
                t=d.t.to_numpy(), kind=kind, icao=d.icao.to_numpy("int64"), again=d.df.to_numpy() == 18))
        d = pd.concat(parts).sort_values(["t", "kind"], kind="stable")
        yield from zip(d.t.tolist(), d.kind.tolist(), d.icao.tolist(), d.again.tolist(), d[[0, 1, 2, 3]].to_numpy().tolist())


def give(engine, kind, t, icao, again, v):
    """Hand one report to the engine."""
    if kind == POSITION:
        engine.position(t, icao, v[0], v[1], v[2], again)
    elif kind == VELOCITY:
        engine.velocity(t, icao, v[0], v[1], v[2], again)
    else:
        engine.autopilot(t, icao, *v)


def finished_periods(out: str) -> list:
    """Folders written by pi_ingest.py that are complete, oldest first. It converts one period at a time and
    then notes it in state.json, so everything up to last_period is done, except failed conversions."""
    try:
        with open(os.path.join(out, "state.json")) as f:
            state = json.load(f)
    except FileNotFoundError:
        return []
    failed = {name.split("_")[0] for name in state.get("failed_conversions", {})}
    stamps = sorted(os.listdir(os.path.join(out, "parquet"))) if state.get("last_period") else []
    return [os.path.join(out, "parquet", s) for s in stamps if s <= state["last_period"] and s not in failed]


def follow(out: str, poll_s: float = 1.0):
    """Reports of the newest finished period and of each later one, for ever."""
    done = None
    while True:
        new = [p for p in finished_periods(out) if done is None or p > done]
        for p in new[-1:] if done is None else new:
            yield from reports(p)
            done = p
        if not new:
            time.sleep(poll_s)


def clock(t: int) -> str:
    return pd.Timestamp(t, tz="UTC").strftime("%Y-%m-%dT%H:%M:%SZ")


class Output:
    """Warnings on the screen and in a CSV file."""

    def __init__(self, path: str):
        self.file = open(path, "w", newline="")
        self.csv = csv.writer(self.file)
        self.csv.writerow(COLUMNS)
        self.count, self.pairs = 0, set()

    def started(self, w):
        v = w["first"]
        print(f"{clock(w['start'])} START {w['pair'][0]:06X} {w['pair'][1]:06X}  {v['probability']:.0%}: closest in "
              f"{v['seconds']:.0f} s, {v['distance_nm']:.1f} NM and {v['height_ft']:.0f} ft apart", flush=True)

    def ended(self, w, now=None):
        """now=None: the recording is over while the warning is still on."""
        a, b = (f"{x:06X}" for x in w["pair"])
        if now:
            print(f"{clock(now)} END   {a} {b}  highest {w['top']['probability']:.0%}", flush=True)
        self.count += 1
        self.pairs.add(w["pair"])
        self.csv.writerow([a, b, clock(w["start"]), clock(now or w["last"]), bool(now), *_rounded(w["first"]),
                           clock(w["top_time"]), *_rounded(w["top"])])
        self.file.flush()


def _rounded(v):
    return round(v["probability"], 4), round(v["seconds"]), round(v["distance_nm"], 2), round(v["height_ft"])


class Times:
    """Durations, counted in steps of 1% so that memory stays the same however long it runs."""

    def __init__(self):
        self.count, self.n, self.max = np.zeros(3000, int).tolist(), 0, 0.0

    def add(self, seconds: float):
        self.count[min(max(int(np.log(max(seconds, 1e-9) / 1e-9) / 0.01), 0), 2999)] += 1
        self.n += 1
        self.max = max(self.max, seconds)

    def at(self, share: float) -> float:
        k = int(np.searchsorted(np.cumsum(self.count), share * self.n))
        return min(1e-9 * float(np.exp((k + 1) * 0.01)), self.max)

    def __str__(self):
        return (f"median {self.at(.5) * 1e3:.3g} ms, p99 {self.at(.99) * 1e3:.3g} ms, max {self.max * 1e3:.3g} ms"
                if self.n else "none")


def run(stream, engine, warnings, out, speed=None):
    """Feed the stream to the engine. Returns the timing report."""
    per_report, per_evaluation = Times(), Times()
    aircraft, pairs = [0, 0], [0, 0]        # sum, most
    began = first = None
    try:
        for t, kind, icao, again, v in stream:
            if speed:
                if first is None:
                    began, first = time.monotonic(), t
                time.sleep(max(0.0, began + (t - first) / 1e9 / speed - time.monotonic()))
            for moment in engine.moments_before(t):
                a = time.perf_counter()
                found = engine.evaluate(moment)
                started, ended = warnings.update(moment, found)
                per_evaluation.add(time.perf_counter() - a)
                for total, n in ((aircraft, found["aircraft"]), (pairs, len(found["probability"]))):
                    total[0], total[1] = total[0] + n, max(total[1], n)
                for w in ended:
                    out.ended(w, moment)
                for w in started:
                    out.started(w)
            a = time.perf_counter()
            give(engine, kind, t, icao, again, v)
            per_report.add(time.perf_counter() - a)
    except KeyboardInterrupt:
        pass
    for w in warnings.active.values():
        out.ended(w)
    out.file.close()
    n = max(per_evaluation.n, 1)
    return (f"{per_report.n:,} reports: {per_report}\n{per_evaluation.n:,} evaluations, one every "
            f"{live_engine.STEP_S} s: {per_evaluation}\naircraft per evaluation: mean {aircraft[0] / n:.0f}, most {aircraft[1]}; "
            f"pairs: mean {pairs[0] / n:.0f}, most {pairs[1]}\n{out.count} warnings of {len(out.pairs)} pairs; "
            f"{engine.late} reports arrived out of order and were ignored")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("parquet_dir", nargs="?", help="a converted recording to replay")
    ap.add_argument("--follow", metavar="OUT", help="the --out folder of a running live/pi_ingest.py")
    ap.add_argument("--airports", required=True, metavar="CIFP", help="the FAA's coded procedures file, FAACIFP18")
    ap.add_argument("-o", "--out", required=True, help="CSV file for the warnings")
    ap.add_argument("--threshold", type=float, default=0.10, help="warn from this probability on (default 0.10)")
    ap.add_argument("--vertical-ft", type=float, default=850.0, help="height of the danger volume (default 850)")
    ap.add_argument("--speed", type=float, help="times real time (default: as fast as possible)")
    ap.add_argument("--from", dest="t_from", help="ISO time, e.g. 2026-11-20T18:00Z")
    ap.add_argument("--until", dest="t_until")
    a = ap.parse_args()
    if bool(a.parquet_dir) == bool(a.follow):
        ap.error("give either PARQUET_DIR or --follow OUT")
    stream = follow(a.follow) if a.follow else reports(a.parquet_dir, a.t_from, a.t_until)
    engine = live_engine.Engine(live_engine.load_settings(), ground.read_airports(a.airports), a.vertical_ft)
    print(run(stream, engine, live_engine.Warnings(a.threshold), Output(a.out), a.speed), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
