#!/usr/bin/env python3
"""Follow a running receiver chain and keep the monitor's replay file up to date.

    python3 monitor/live_replay.py --follow OUT --airports FAACIFP18 [--types types.csv] -o OUT_DIR
                                   [--window-minutes 30] [--write-every 5] [--threshold 0.10]
                                   [--vertical-ft 850] [--title "..."]

OUT is the --out folder of a running live/pi_ingest.py. This follows it as
live/live_warnings.py --follow does (the newest finished period first, then each later one), feeds
the same risk/live_engine.Engine and Warnings through live_warnings.run, and every --write-every
seconds, and at exit, writes OUT_DIR/replay.json and OUT_DIR/replay.js for monitor.html, which it
copies beside them once. Ctrl-C (or SIGTERM) ends it with a last write.

The file is the one monitor/build_replay.py writes, made by build_replay.assemble itself from the
last --window-minutes of what was received: the window is treated as a recording that begins at
its left edge. So the outcomes, the close approaches, the labels and the privacy rule are those of
build_replay.py, whatever it says they are. Added here:

  meta.live             true
  meta.updated_utc      when the file was written
  meta.data_until_utc   time of the newest report used
  meta.behind_s         computer's clock at the write minus that time: how old the picture is.
                        Never less than about one period of pi_ingest.py plus the conversion.
  meta.build_ms         how long it took to work the file out
  meta.active_before_window   warnings still on that began before the window and so are left out
  warnings[].unknown_why "too_soon" where build_replay.py would say "recording_ends": the pair has
                        not been seen inside and the 300 s after the warning's last moment are not
                        over. A later write gives the real outcome. A warning still on has
                        ended false, and it stays "too_soon" until it is seen inside.
  summary.window_s      the length asked for; meta.duration_s is what the file covers
  summary.unknown_too_soon    how many such warnings (summary.unknown_recording_ends is then 0)

meta.t0 moves forward with the window, so the times in the file (seconds after meta.t0) of one
event differ from write to write.

Privacy is build_replay.py's rule, applied to the window: a call sign is shown only if its three
letters begin the call signs of at least two aircraft, counted here over the aircraft whose call
sign was read in the window or in the ten minutes before it. So a label can change from the type
to the call sign when a second aircraft of the operator is heard, and back when it has gone. If
build_replay.py refuses a file (it would show an address or a registration), that write is left
out and said on the screen; the file before it stays, and its meta.updated_utc shows its age.

Limits. A warning leaves the file when its start is older than the window, and so does a close
approach; an approach that began before the window and is still going on has no entry in it. A
close approach in the first minutes of the window can be shown as not warned beforehand because
its warning began before the window. Only what was received in the window is used for outcomes.
Memory holds the reports of the window and nothing older; a write reads all of it again, so it
takes longer the longer the window is.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import sys
import tempfile
import time
from collections import deque

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import build_replay as br  # noqa: E402

cr, fc, ground, live_engine, lw = br.cr, br.fc, br.ground, br.live_engine, br.lw
NS = br.NS
STEP_S = br.STEP_S
SEAL_ROWS = 50_000          # reports are kept as arrays in pieces of at most this many
LIVE_META = ("live", "updated_utc", "data_until_utc", "behind_s", "build_ms", "active_before_window")
LIVE_SUMMARY = ("window_s", "unknown_too_soon")


class Reports:
    """The reports of one kind in the window: time, address, rebroadcast and four values, in pieces."""

    def __init__(self):
        self.pieces = deque()               # (t int64, icao int64, again bool, values float [n, 4])
        self.t, self.icao, self.again, self.v = [], [], [], []

    def add(self, t, icao, again, v):
        self.t.append(t)
        self.icao.append(icao)
        self.again.append(again)
        self.v.append(v)
        if len(self.t) >= SEAL_ROWS:
            self.seal()

    def seal(self):
        if self.t:
            self.pieces.append((np.array(self.t, np.int64), np.array(self.icao, np.int64), np.array(self.again, bool),
                                np.array(self.v, float).reshape(len(self.t), 4)))
            self.t, self.icao, self.again, self.v = [], [], [], []

    def drop_before(self, ns):
        """Forget the pieces that lie wholly before ns (reports come in time order)."""
        while self.pieces and self.pieces[0][0][-1] < ns:
            self.pieces.popleft()

    def rows(self, ns):
        """Everything from ns on."""
        self.seal()
        if not self.pieces:
            return np.zeros(0, np.int64), np.zeros(0, np.int64), np.zeros(0, bool), np.zeros((0, 4))
        t, icao, again, v = (np.concatenate(x) for x in zip(*self.pieces))
        keep = t >= ns
        return t[keep], icao[keep], again[keep], v[keep]

    def __len__(self):
        return len(self.t) + sum(len(p[0]) for p in self.pieces)


def as_tracks(t, icao, v):
    """{hex: (times ns, values)}: sorted by time, one row per time (the first), as the harness reads a recording."""
    order = np.lexsort((t, icao))           # stable: equal times stay in the order they came
    t, icao, v = t[order], icao[order], v[order]
    first = np.r_[True, (icao[1:] != icao[:-1]) | (t[1:] != t[:-1])] if len(t) else np.zeros(0, bool)
    t, icao, v = t[first], icao[first], v[first]
    cuts = np.flatnonzero(np.diff(icao)) + 1
    return {f"{int(k[0]):06X}": (a, b) for k, a, b in zip(np.split(icao, cuts), np.split(t, cuts), np.split(v, cuts)) if len(k)}


class Listener(br.Listener):
    """build_replay's listener; keeps the time each update took only for the window."""

    def __init__(self, threshold, engine):
        super().__init__(threshold, engine)
        self.took = deque()                 # (second, ms)

    def update(self, now, pairs):
        out = super().update(now, pairs)
        self.took.append((now // NS, self.ms.pop()))
        return out


def row_of(w, now):
    """One warning as build_replay.run_engine returns it (now=None: still on)."""
    s = np.array(w["series"])
    return {"pair": w["pair"], "start": w["start"] // NS, "end": (now or w["last"]) // NS, "ended": bool(now),
            "last": w["last"] // NS, "t": s[:, 0].astype(np.int64), "p": s[:, 1], "ttc": s[:, 2],
            "miss_nm": s[:, 3], "miss_ft": s[:, 4], "dist": s[:, 5], "dz": s[:, 6]}


class Live:
    """The engine, its warnings and the reports of the last window_s seconds."""

    def __init__(self, airports, types=None, threshold=0.10, vertical_ft=850.0, window_s=1800, title=None, chart=None,
                 evidence=None, airports_of=None):
        self.airports, self.threshold, self.window_s = airports, threshold, int(window_s)
        self.title = title or "Close-Approach Monitor, live"
        self.o = br.options(vertical_ft)
        self.engine = br.TimedEngine(live_engine.load_settings(), airports, vertical_ft)
        self.listener = Listener(threshold, self.engine)
        self.out = br.Collected(os.devnull)     # live_warnings.Output; nothing with an address is written anywhere
        self.kinds = [Reports(), Reports(), Reports()]   # lw.POSITION, lw.VELOCITY, lw.AUTOPILOT
        self.types = dict(types or {})          # hex: (registration, type, model, size)
        self.callsigns = {}                     # hex: (call sign, second it was last read)
        self.done = deque()                     # warnings that are over, as rows
        self.newest = self.first = None         # time of the newest and of the first report, ns
        self.chart = chart or br.read_chart()
        self.evidence = br.read_evidence() if evidence is None else evidence
        self.airports_of = airports_of or _remembered(br.read_airports)
        self.finished, self.positions = False, 0

    # --- in -------------------------------------------------------------------

    def stream(self, reports):
        """Pass the reports on to live_warnings.run, keeping a copy for the window."""
        add = [k.add for k in self.kinds]
        for r in reports:
            t, kind, icao, again, v = r
            add[kind](t, icao, again, v)
            if self.first is None:
                self.first = t
            self.newest = t
            yield r

    def heard(self, callsigns: dict):
        """Call signs read in a period: {hex: call sign}."""
        at = self.newest // NS if self.newest else None      # None: before the first report; dated at the next write
        for h, c in callsigns.items():
            if isinstance(c, str) and c.strip():
                self.callsigns[h.upper()] = (c, at)

    def run(self, reports) -> str:
        """Feed the engine as live/live_warnings.py does, until the reports end. Returns its timing report."""
        report = lw.run(self.stream(reports), self.engine, self.listener, self.out)
        self.finished = True                    # run has handed over the warnings still on as not ended
        return report

    # --- out ------------------------------------------------------------------

    def _trim(self):
        """Forget what is older than the window. Returns the window's first second and its last."""
        last = -(-self.newest // NS)
        first = max(self.first // NS, last - self.window_s) // STEP_S * STEP_S
        for k in self.kinds:
            k.drop_before(first * NS)
        for w, now in self.out.done:            # ended since the last write
            self.done.append(row_of(w, now))
        self.out.done.clear()
        while self.done and self.done[0]["end"] < first:
            self.done.popleft()
        while self.listener.took and self.listener.took[0][0] < first:
            self.listener.took.popleft()
        self.callsigns = {h: (c, last if at is None else at) for h, (c, at) in self.callsigns.items()
                          if at is None or at >= first - 600}
        return first, last

    def tracks(self, first):
        """Positions, velocities and autopilot settings of the window, as verify/kalman_compare.prepare and
        targets_of read them from a recording: no rebroadcast for an aircraft that sends its own position."""
        own = np.fromiter(self.engine.own, np.int64, len(self.engine.own))
        out = []
        for kind, r in enumerate(self.kinds):
            t, icao, again, v = r.rows(first * NS)
            keep = ~(again & np.isin(icao, own))
            if kind == lw.POSITION:
                whole = ~np.isnan(v[:, :3]).any(axis=1)
                self.positions = int(whole.sum())       # counted as build_replay.run_engine counts them
                keep &= whole
            width = 4 if kind == lw.AUTOPILOT else 3
            out.append(as_tracks(t[keep], icao[keep], v[keep][:, :width]))
        P, _ = fc.drop_jumps(out[0], self.o.max_speed_kt)
        return P, out[1], out[2]

    def snapshot(self, wall=None):
        """The file as a dict, or None before the first report. wall: the computer's clock, s (for tests)."""
        if self.newest is None:
            return None
        began = time.perf_counter()
        first, last = self._trim()
        P, V, targets = self.tracks(first)
        on = [] if self.finished else [row_of(w, None) for w in self.listener.active.values()]
        rows = [w for w in (*self.done, *on) if w["start"] >= first]
        before = sum(1 for w in (*self.done, *on) if w["start"] < first and not w["ended"])
        took = [ms for _, ms in self.listener.took]
        counts = {"positions": self.positions, "evaluations": len(took), "ms": took}
        names = {h: (None, *v) for h, v in self.types.items()}
        for h, (c, _) in self.callsigns.items():
            names[h] = (c, *self.types.get(h, (None,) * 4))
        d = br.truth(P, V, targets, self.airports, self.o)
        replay = br.assemble(rows, counts, P, V, d, self.o, first, last, names, self.chart, self.threshold, self.title,
                             self.evidence, self.airports_of)
        soon = 0
        for w in replay["warnings"]:
            if w["unknown_why"] == "recording_ends":
                w["unknown_why"], soon = "too_soon", soon + 1
        replay["summary"].update(window_s=self.window_s, unknown_too_soon=soon, unknown_recording_ends=0)
        wall = time.time() if wall is None else wall
        replay["meta"].update(live=True, updated_utc=_utc(wall), data_until_utc=_utc(self.newest / NS),
                              behind_s=round(wall - self.newest / NS, 1),
                              build_ms=round((time.perf_counter() - began) * 1e3, 1), active_before_window=before)
        return replay

    def held(self) -> dict:
        """How much is kept, to see that it stays bounded."""
        return {"held_reports": sum(len(k) for k in self.kinds), "held_warnings": len(self.done) + len(self.listener.active),
                "held_aircraft": len(self.engine.aircraft), "held_callsigns": len(self.callsigns)}


def _utc(s: float) -> str:
    return pd.Timestamp(s, unit="s", tz="UTC").strftime("%Y-%m-%dT%H:%M:%SZ")


def _remembered(read):
    """read_airports for the view last asked for: the view changes seldom."""
    last = {}

    def airports_of(view):
        key = tuple(sorted(view.items()))
        if last.get("key") != key:
            last["key"], last["value"] = key, read(view)
        return last["value"]
    return airports_of


def write_atomic(replay, out_dir) -> int:
    """replay.json and replay.js as build_replay.write writes them, but each put in place whole: a reader
    sees the old file or the new one, never part of one."""
    os.makedirs(out_dir, exist_ok=True)
    text = json.dumps(replay, separators=(",", ":"), allow_nan=False)
    for name, body in (("replay.json", text), ("replay.js", "window.REPLAY = " + text + ";\n")):
        fd, tmp = tempfile.mkstemp(prefix="." + name + ".", suffix=".tmp", dir=out_dir)
        try:
            with os.fdopen(fd, "w") as f:
                f.write(body)
            os.chmod(tmp, 0o644)
            os.replace(tmp, os.path.join(out_dir, name))
        except BaseException:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise
    return len(text)


def read_types(path) -> dict:
    """{hex: (registration, type, model, size)} from tools/aircraft_types.py's types.csv."""
    if not path:
        return {}
    return {r.icao_hex.upper(): (r.registration, r.type, r.model, r.size)
            for r in pd.read_csv(path, dtype=str).itertuples() if isinstance(r.icao_hex, str)}


def callsigns_of(period) -> dict:
    ac = cr.load_aircraft(period)
    return dict(zip(ac.icao_hex, ac.callsign))


class Writer:
    """Writes the file when it is due: every `every` seconds, and never for more than half the time."""

    def __init__(self, live: Live, out_dir, every=5.0, log=None):
        self.live, self.out_dir, self.every, self.log = live, out_dir, every, log
        self.due, self.count, self.seconds, self.size, self.refused = 0.0, 0, [], 0, 0

    def tick(self, force=False):
        if not force and time.monotonic() < self.due:
            return
        began = time.monotonic()
        try:
            replay = self.live.snapshot()
        except ValueError as e:             # build_replay.check_private: never write it; the next write may be fine
            self.refused += 1
            self.due = began + max(self.every, 2 * (time.monotonic() - began))
            print(f"not written: {e}", file=sys.stderr, flush=True)
            return
        if replay is None:
            return
        self.size = write_atomic(replay, self.out_dir)
        took = time.monotonic() - began
        self.count += 1
        self.seconds.append(took)
        del self.seconds[:-1000]
        self.due = began + max(self.every, 2 * took)
        if self.log:
            m, s = replay["meta"], replay["summary"]
            print(json.dumps({"wall": round(time.time(), 3), "data_until_utc": m["data_until_utc"], "behind_s": m["behind_s"],
                              "write_s": round(took, 3), "bytes": self.size, "warnings": s["warnings"],
                              "too_soon": s["unknown_too_soon"], "duration_s": m["duration_s"], **self.live.held()}),
                  file=self.log, flush=True)


def follow(out, live: Live, tick, stopped, poll_s=0.5):
    """live_warnings.follow, with a look at the clock between periods and while waiting, and an end."""
    done = None
    while not stopped():
        new = [p for p in lw.finished_periods(out) if done is None or p > done]
        for p in new[-1:] if done is None else new:
            try:
                live.heard(callsigns_of(p))
                yield from lw.reports(p)
            except (OSError, ValueError, KeyError) as e:    # a period that cannot be read is left out, and said
                print(f"{os.path.basename(p)}: not read ({type(e).__name__}: {e})", file=sys.stderr, flush=True)
            done = p
            if stopped():
                return
            tick()
        if not new:
            tick()
            time.sleep(poll_s)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--follow", required=True, metavar="OUT", help="the --out folder of a running live/pi_ingest.py")
    ap.add_argument("--airports", required=True, metavar="CIFP", help="the FAA's coded procedures file, FAACIFP18")
    ap.add_argument("--types", metavar="CSV", help="types.csv from tools/aircraft_types.py")
    ap.add_argument("-o", "--out", required=True, metavar="OUT_DIR", help="folder for replay.json and replay.js (not in the repo)")
    ap.add_argument("--window-minutes", type=float, default=30.0, help="how far back the file goes (default 30)")
    ap.add_argument("--write-every", type=float, default=5.0, metavar="S", help="seconds between writes (default 5)")
    ap.add_argument("--threshold", type=float, default=0.10, help="warn from this score on (default 0.10)")
    ap.add_argument("--vertical-ft", type=float, default=850.0, help="height of the danger volume (default 850)")
    ap.add_argument("--title")
    ap.add_argument("--log", metavar="FILE", help="one JSON line per write: delay, time taken, what is held in memory")
    a = ap.parse_args(argv)

    live = Live(ground.read_airports(a.airports), read_types(a.types), a.threshold, a.vertical_ft,
                int(round(a.window_minutes * 60)), a.title)
    os.makedirs(a.out, exist_ok=True)
    page = os.path.join(HERE, "monitor.html")
    if os.path.exists(page):
        shutil.copyfile(page, os.path.join(a.out, "monitor.html"))
    log = open(a.log, "w") if a.log else None
    writer = Writer(live, a.out, a.write_every, log)
    stop = []
    for s in (signal.SIGINT, signal.SIGTERM):
        signal.signal(s, lambda *_: stop.append(1))
    print(f"following {a.follow}; open {os.path.join(a.out, 'monitor.html')}; Ctrl-C to stop", file=sys.stderr, flush=True)
    report = live.run(follow(a.follow, live, writer.tick, lambda: bool(stop)))
    writer.tick(force=True)
    print(report, file=sys.stderr)
    if writer.seconds:
        print(f"{writer.count} writes; one took median {np.median(writer.seconds):.2f} s, most {max(writer.seconds):.2f} s "
              f"(of the last {len(writer.seconds)}); the file is {writer.size / 1e6:.1f} MB", file=sys.stderr)
    else:
        print("nothing was received, so no file was written", file=sys.stderr)
    if writer.refused:
        print(f"{writer.refused} writes were refused for privacy", file=sys.stderr)
    if log:
        log.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
