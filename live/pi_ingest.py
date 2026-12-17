#!/usr/bin/env python3
"""Pull the live ADS-B feed from the Raspberry Pi into the database.

    python3 live/pi_ingest.py --host raspberrypi.local [--port 30005] --out ~/adsb_live
                              [--rotate-seconds 3600] [--dsn postgresql:///adsb] [--exclude-df 0,4,11,16]

The Pi's decoder (dump1090-fa or readsb) serves its raw output in Beast
format on TCP port 30005: the same bytes as the professor's capture. This
script connects to it and:

  1. appends every byte to an archive file, one per period
     (OUT/raw/YYYYMMDDhhmmss_beast.dat, UTC, rotated on clock boundaries:
     hourly by default, deferred until any in-progress frame ends); the raw
     archive is the master copy, everything
     else can be rebuilt from it;
  2. when a period ends, converts that file with beast2parquet into
     OUT/parquet/<stamp>/, continuing msg_id from the previous period;
  3. with --dsn, appends it to PostgreSQL with db/load_parquet.py.

Steps 2 and 3 run in a background thread, so receiving never pauses.
Reconnects with back-off if the Pi drops off the network; each reconnect
starts a new period. Ctrl-C closes the current period and processes it
before exiting. State (next msg_id) lives in OUT/state.json, so restarts
continue the numbering.
Failed conversions are listed under failed_conversions in OUT/state.json.

Caveats: a disconnect may leave an incomplete final frame. The first
conversion on each connection anchors the receiver clock to the computer's
clock (keep it NTP-synced). Later periods on the same connection keep that
anchor unless a conversion fails, or the two clocks are more than
--max-clock-error apart at the start of a period (the receiver's crystal
drifts, or its counter restarted while the connection stayed open): then the
computer's clock is used again. CPR pairing restarts each period, so the first
position of each aircraft in a period may be unresolved until its next
even/odd pair (a fraction of a second later).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import queue
import re
import signal
import socket
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
B2P = os.path.join(ROOT, "converter", "build", "beast2parquet")
LOADER = os.path.join(ROOT, "db", "load_parquet.py")


def log(msg: str) -> None:
    print(f"{dt.datetime.now().strftime('%H:%M:%S')} {msg}", flush=True)


class State:
    def __init__(self, path: str):
        self.path = path
        self.data = {"next_id_offset": 0, "periods": 0, "failed_conversions": {}}
        if os.path.exists(path):
            with open(path) as f:
                self.data.update(json.load(f))

    def save(self) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.data, f, indent=2)
        os.replace(tmp, self.path)


def processor(q: "queue.Queue", a: argparse.Namespace, state: State) -> None:
    """Convert (and load) closed period files, one at a time, in order."""
    ap_state = os.path.join(a.out, ".ap-confirmations")
    failed = state.data["failed_conversions"]
    converted = False
    while True:
        item = q.get()
        if item is None:
            return
        path, start, same_connection = item
        if not (same_connection and converted):
            try:
                os.unlink(ap_state)
            except FileNotFoundError:
                pass
        filename = os.path.basename(path)
        stamp = filename.split("_")[0]
        outdir = os.path.join(a.out, "parquet", stamp)
        cmd = [B2P, path, "-o", outdir, "--start", start.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z",
               "--id-offset", str(state.data["next_id_offset"]), "--ap-state", ap_state,
               "--max-clock-error", str(a.max_clock_error)]
        if a.receiver:
            cmd += ["--receiver", a.receiver]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True)
            returncode = r.returncode
            error = r.stderr.strip()[-300:]
        except OSError as exc:
            returncode = None
            error = str(exc)
        converted = returncode == 0
        if not converted:
            failed[filename] = {
                "start_utc": start.isoformat(),
                "returncode": returncode,
                "error": error or "converter exited without an error message",
            }
            state.save()
            log(f"!! beast2parquet failed on {path}: {failed[filename]['error']}")
            continue
        m = re.search(r"--id-offset (\d+)", r.stdout)
        n = re.search(r"decode: (\d+) messages written", r.stdout)
        if m:
            state.data["next_id_offset"] = int(m.group(1))
        state.data["periods"] += 1
        state.data["last_period"] = stamp
        failed.pop(filename, None)
        state.save()
        moved = re.search(r"^clock: (.+)$", r.stdout, re.M)
        if moved:
            log(f"receiver clock {moved.group(1)} ({filename})")
        log(f"converted {os.path.basename(path)}: {n.group(1) if n else '?'} messages -> {outdir}")
        if a.dsn:
            cmd = [sys.executable, LOADER, outdir, "--init", "--dsn", a.dsn, "--note", f"live {stamp}"]
            if a.exclude_df:
                cmd += ["--exclude-df", a.exclude_df]
            # post_load.sql is idempotent: after the first period it only adds
            # what is missing and refreshes statistics.
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode != 0:
                log(f"!! load failed for {stamp}: {r.stderr.strip()[-300:]}")
            else:
                log(f"loaded {stamp} into PostgreSQL")


def period_start(now: float, every: int) -> float:
    return now - (now % every)


class BeastBoundary:
    """Track Beast framing without changing the bytes written to the archive."""
    body_sizes = {ord("1"): 9, ord("2"): 14, ord("3"): 21, ord("4"): 21}

    def __init__(self):
        self.remaining = 0
        self.marker = False

    @property
    def at_boundary(self):
        return not self.remaining and not self.marker

    def feed(self, data, stop_after_frame=False):
        for end, byte in enumerate(data, 1):
            if self.marker:
                self.marker = False
                if self.remaining and byte == 0x1A:
                    self.remaining -= 1
                else:
                    self.remaining = self.body_sizes.get(byte, 0)
            elif byte == 0x1A:
                self.marker = True
                continue
            elif self.remaining:
                self.remaining -= 1
            else:
                continue
            if stop_after_frame and self.at_boundary:
                return end
        return len(data)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", required=True, help="the Pi's address, e.g. raspberrypi.local or 192.168.1.50")
    ap.add_argument("--port", type=int, default=30005, help="Beast output port (dump1090/readsb default 30005)")
    ap.add_argument("--out", required=True, help="directory for raw/, parquet/ and state.json")
    ap.add_argument("--rotate-seconds", type=int, default=3600, help="period length; files rotate on multiples of it")
    ap.add_argument("--dsn", default=None, help="also load each period into PostgreSQL")
    ap.add_argument("--exclude-df", default="", help="passed to the loader, e.g. 0,4,11,16")
    ap.add_argument("--receiver", default=None, help="LAT,LON of the Pi's antenna (for surface positions)")
    # 0.5 s is the time between an aircraft's position reports, so times stay good to
    # within one report. Delays on a home network are far below it and do not trip it.
    ap.add_argument("--max-clock-error", type=float, default=0.5, metavar="S",
                    help="go back to the computer's clock when the receiver's is more than S seconds off at the "
                         "start of a period (default 0.5; 0 = never, for replays faster than real time)")
    ap.add_argument("--max-seconds", type=float, default=None, help="stop after this long (for tests)")
    a = ap.parse_args()

    if not os.path.exists(B2P):
        print(f"{B2P} not found: build converter/ first", file=sys.stderr)
        return 1
    os.makedirs(os.path.join(a.out, "raw"), exist_ok=True)
    os.makedirs(os.path.join(a.out, "parquet"), exist_ok=True)
    state = State(os.path.join(a.out, "state.json"))
    q: queue.Queue = queue.Queue()
    worker = threading.Thread(target=processor, args=(q, a, state), daemon=True)
    worker.start()

    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    t_begin = time.time()

    f = None
    cur_path = cur_start = None
    cur_period = None
    nbytes = 0
    same_connection = False

    def close_period():
        nonlocal f, cur_path, nbytes, same_connection
        if f is None:
            return
        f.close()
        if nbytes > 0:
            log(f"closed {os.path.basename(cur_path)} ({nbytes / 1e6:.1f} MB)")
            q.put((cur_path, cur_start, same_connection))
            same_connection = True
        else:
            os.remove(cur_path)
        f, cur_path, nbytes = None, None, 0

    backoff = 1.0
    while not stop.is_set():
        if a.max_seconds and time.time() - t_begin > a.max_seconds:
            break
        try:
            sock = socket.create_connection((a.host, a.port), timeout=10)
        except OSError as e:
            log(f"cannot reach {a.host}:{a.port} ({e}); retrying in {backoff:.0f} s")
            stop.wait(backoff)
            backoff = min(backoff * 2, 60)
            continue
        log(f"connected to {a.host}:{a.port}")
        same_connection = False
        backoff = 1.0
        sock.settimeout(1.0)
        boundary = BeastBoundary()
        try:
            while not stop.is_set():
                now = time.time()
                if a.max_seconds and now - t_begin > a.max_seconds:
                    break
                try:
                    data = sock.recv(65536)
                except socket.timeout:
                    continue
                if not data:
                    log("the Pi closed the connection")
                    break
                received = time.time()
                p = period_start(received, a.rotate_seconds)
                if f is not None and p != cur_period:
                    if not boundary.at_boundary:
                        end = boundary.feed(data, stop_after_frame=True)
                        f.write(data[:end])
                        nbytes += end
                        data = data[end:]
                    if boundary.at_boundary:
                        close_period()
                        cur_period = None
                if not data:
                    continue
                if f is None:
                    cur_period = p
                    cur_start = dt.datetime.fromtimestamp(received, dt.timezone.utc)
                    stamp = cur_start.strftime("%Y%m%d%H%M%S")
                    cur_path = os.path.join(a.out, "raw", f"{stamp}_beast.dat")
                    n = 2
                    while os.path.exists(cur_path):  # a reconnect within the same second
                        cur_path = os.path.join(a.out, "raw", f"{stamp}x{n}_beast.dat")
                        n += 1
                    f = open(cur_path, "ab")
                f.write(data)
                nbytes += len(data)
                boundary.feed(data)
        except OSError as e:
            log(f"connection error: {e}")
        finally:
            sock.close()
            close_period()  # a reconnect starts a new period (the counter may have reset)
            cur_period = None

    close_period()
    log("finishing conversions...")
    q.put(None)
    worker.join()
    if state.data["failed_conversions"]:
        log(f"!! {len(state.data['failed_conversions'])} failed conversion(s); see {state.path}")
    log(f"done; next msg_id offset {state.data['next_id_offset']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
