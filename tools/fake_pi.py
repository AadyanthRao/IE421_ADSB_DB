#!/usr/bin/env python3
"""Pretend to be the Raspberry Pi: serve a recorded Beast file on TCP, paced
by its own 12 MHz timestamps, the way dump1090 / readsb serve port 30005.

    python3 tools/fake_pi.py CAPTURE.dat [--port 30005] [--speed 1] [--loop]

Point live/pi_ingest.py at it (--host localhost) to test the live path
without the Pi. --speed 60 replays an hour a minute; give pi_ingest.py
--max-clock-error 0 then, as the capture's clock runs faster than the computer's.
"""

import argparse
import socket
import sys
import threading
import time


def frames(data: bytes):
    """Yield (timestamp_ticks, encoded_frame_bytes) from a Beast stream."""
    lens = {0x31: 2, 0x32: 7, 0x33: 14, 0x34: 2}
    i, n = 0, len(data)
    while i < n - 1:
        if data[i] != 0x1A or data[i + 1] not in lens:
            i += 1
            continue
        start = i
        need = 6 + 1 + lens[data[i + 1]]
        i += 2
        raw = bytearray()
        while i < n and len(raw) < need:
            b = data[i]
            if b == 0x1A:
                if i + 1 < n and data[i + 1] == 0x1A:
                    i += 1
                else:
                    break  # unescaped 0x1A: a new frame started early (corrupt)
            raw.append(b)
            i += 1
        if len(raw) == need:
            yield int.from_bytes(raw[:6], "big"), data[start:i]


def serve(conn: socket.socket, data: bytes, speed: float, loop: bool) -> None:
    try:
        while True:
            t0_wall = time.monotonic()
            t0_tick = None
            batch = bytearray()
            for ts, fr in frames(data):
                if t0_tick is None:
                    t0_tick = ts
                due = (ts - t0_tick) / 12e6 / speed
                wait = due - (time.monotonic() - t0_wall)
                if wait > 0.005:
                    if batch:
                        conn.sendall(batch)
                        batch.clear()
                    time.sleep(wait)
                batch += fr
            if batch:
                conn.sendall(batch)
            if not loop:
                break
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("capture")
    ap.add_argument("--port", type=int, default=30005)
    ap.add_argument("--speed", type=float, default=1.0)
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--once", action="store_true", help="serve one client, then exit")
    a = ap.parse_args()
    data = open(a.capture, "rb").read()
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", a.port))
    srv.listen()
    print(f"serving {a.capture} on 127.0.0.1:{a.port} at {a.speed:g}x", flush=True)
    while True:
        conn, _ = srv.accept()
        t = threading.Thread(target=serve, args=(conn, data, a.speed, a.loop), daemon=True)
        t.start()
        if a.once:
            t.join()
            return 0


if __name__ == "__main__":
    sys.exit(main())
