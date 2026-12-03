#!/usr/bin/env python3
"""Pull every ADS-B message for a few aircraft out of a Beast recording.

Reads the raw Beast stream from standard input, so the 3 GB recording never
has to be unpacked to disk:

    unzip -p adsb.zip 'adsb/*.tar.bz2' | tar -xzOf - | \
        python3 verify/extract_tracks.py --icao A356F4,A7EE38,AD7A33 \
            --until-hours 26 -o ../IE421_data/rank1_tracks.jsonl

How it works, in plain terms:
  1. A Beast file is a long run of frames. Each long frame is
       0x1A 0x33 | 6-byte clock counter | 1-byte signal level | 14-byte message
     and any 0x1A byte inside a frame is written twice ("escaped").
  2. Bytes 2-4 of an ADS-B message are the aircraft's ICAO address. We search
     the stream for those three bytes (fast), then check that a valid frame
     really starts just before them.
  3. Matching messages are decoded with pyModeS (same library as the
     professor's example) and written one JSON object per line.

Times: the 6-byte counter ticks at 12 MHz and does not start at zero. We take
the first frame as the recording start (--start, UTC) and add the elapsed
ticks, which is the same convention the group's converter uses.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys

from pyModeS import PipeDecoder

ESC = 0x1A
LONG = 0x33
FRAME_BYTES = 6 + 1 + 14  # counter + signal + message, after un-escaping


def unescape(buf: bytes, start: int, want: int):
    """Read `want` un-escaped bytes from buf[start:]. Returns (bytes, end) or None."""
    out = bytearray()
    i, n = start, len(buf)
    while len(out) < want:
        if i >= n:
            return None
        b = buf[i]
        if b == ESC:
            if i + 1 >= n or buf[i + 1] != ESC:
                return None  # a lone 0x1A means a new frame started: not ours
            i += 2
        else:
            i += 1
        out.append(b)
    return bytes(out), i


def frame_at(buf: bytes, s: int):
    """If a long frame starts at buf[s], return its 21 un-escaped bytes."""
    if s < 0 or s + 1 >= len(buf) or buf[s] != ESC or buf[s + 1] != LONG:
        return None
    if s > 0 and buf[s - 1] == ESC:
        return None  # that 0x1A is an escaped data byte, not a frame start
    got = unescape(buf, s + 2, FRAME_BYTES)
    return got[0] if got else None


def first_ticks(buf: bytes):
    """Counter value of the first long frame found in buf (to know 'what time is it')."""
    i = buf.find(b"\x1a\x33")
    while i != -1:
        raw = frame_at(buf, i)
        if raw:
            return int.from_bytes(raw[:6], "big")
        i = buf.find(b"\x1a\x33", i + 1)
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--icao", required=True, help="comma-separated hex addresses, e.g. A356F4,A7EE38")
    ap.add_argument("--start", default="2026-11-19T15:36:00+00:00",
                    help="UTC time of the first frame (file name 20261119093600 read as US Central)")
    ap.add_argument("--until-hours", type=float, default=None, help="stop this many hours into the recording")
    ap.add_argument("-o", "--out", required=True)
    a = ap.parse_args()

    targets = {bytes.fromhex(x.strip()): x.strip().upper() for x in a.icao.split(",")}
    t_start = dt.datetime.fromisoformat(a.start)
    decoder = PipeDecoder()

    chunk_size, overlap = 8 << 20, 64
    tail = b""
    ticks0 = None
    seen = set()  # (ticks, message) pairs, so frames in the overlap are not counted twice
    n_out = 0
    read_bytes = 0
    stdin = sys.stdin.buffer

    with open(a.out, "w") as out:
        while True:
            chunk = stdin.read(chunk_size)
            if not chunk:
                break
            read_bytes += len(chunk)
            buf = tail + chunk

            now = first_ticks(buf)
            if ticks0 is None:
                ticks0 = now
            if now is not None and a.until_hours is not None:
                if (now - ticks0) / 12e6 / 3600 > a.until_hours:
                    break

            hits = []
            for key in targets:
                pos = buf.find(key)
                while pos != -1:
                    # the address sits 1 byte into the message; the frame header is
                    # 9 bytes before the message, more if the counter had escapes
                    for s in range(pos - 10, pos - 18, -1):
                        raw = frame_at(buf, s)
                        if raw and raw[8:11] == key:
                            hits.append(raw)
                            break
                    pos = buf.find(key, pos + 1)

            hits.sort(key=lambda r: r[:6])
            for raw in hits:
                ticks = int.from_bytes(raw[:6], "big")
                msg = raw[7:]
                if (ticks, msg) in seen:
                    continue
                seen.add((ticks, msg))
                elapsed = (ticks - ticks0) / 12e6
                try:
                    res = dict(decoder.decode(msg.hex().upper(), timestamp=elapsed))
                except Exception as e:  # keep going; record what failed
                    res = {"error": str(e)}
                if res.get("crc_valid") is False:
                    continue  # the three bytes matched by chance in a corrupted frame
                res["raw"] = msg.hex().upper()
                res["elapsed_s"] = round(elapsed, 6)
                res["t_utc"] = (t_start + dt.timedelta(seconds=elapsed)).isoformat()
                res["rssi"] = raw[6]
                out.write(json.dumps(res, default=str) + "\n")
                n_out += 1

            tail = buf[-overlap:]
            if len(seen) > 2_000_000:
                seen.clear()

    print(f"read {read_bytes / 1e6:.0f} MB, wrote {n_out} messages to {a.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
