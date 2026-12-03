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
     professor's example) and written one JSON object per line, in stream
     order.

Scope and limits (deliberate):
  - Only 112-bit frames whose address is in the clear are extracted: DF17
    (ADS-B), DF18 (TIS-B / ADS-R) and DF19. Short frames and replies whose
    address is hidden in the parity field (DF0/4/5/16/20/21) are skipped;
    they carry no position.
  - Frames that fail the CRC are dropped and counted, never repaired.
  - Times: the 6-byte counter ticks at 12 MHz and does not start at zero.
    The first frame is taken as the recording start (--start, UTC) and
    elapsed ticks are added. The default start reads the file name
    20261119093600 as US Central, the same convention as the group's
    converter. If that assumption is wrong every time shifts by the same
    amount; separations between aircraft are unaffected.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from typing import BinaryIO, Iterator

ESC = 0x1A
LONG = 0x33
FRAME_BYTES = 6 + 1 + 14  # counter + signal + message, after un-escaping
MAX_FRAME_ON_WIRE = 2 + 2 * FRAME_BYTES  # header + every byte escaped
OVERLAP = 2 * MAX_FRAME_ON_WIRE  # bytes carried between chunks
TICK_HZ = 12_000_000
COUNTER_MOD = 1 << 48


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
    """If a long frame starts at buf[s], return its 21 un-escaped bytes, else None.

    A 0x1A that is the second half of an escaped pair is data, not a frame
    start. It is one exactly when an odd number of 0x1A bytes sit directly
    before it. (An even run, e.g. the previous frame ending in an escaped
    0x1A, leaves buf[s] as a genuine start.)
    """
    if s < 0 or s + 1 >= len(buf) or buf[s] != ESC or buf[s + 1] != LONG:
        return None
    k = s
    while k > 0 and buf[k - 1] == ESC:
        k -= 1
    if (s - k) % 2 == 1:
        return None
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


def scan_stream(stream: BinaryIO, targets: set[bytes], chunk_size: int = 8 << 20,
                until_s: float | None = None, stats: dict | None = None) -> Iterator[tuple[float, int, bytes]]:
    """Yield (elapsed_seconds, signal, 14-byte message) for every long frame
    addressed to one of `targets`, in stream order, each exactly once.

    elapsed_seconds is measured from the first frame in the stream.
    """
    stats = stats if stats is not None else {}
    stats.update(bytes=0, frames=0)
    tail = b""
    base = 0  # absolute stream offset of buf[0]
    last_emitted = -1  # absolute offset of the last frame start yielded
    ticks0 = None

    while True:
        chunk = stream.read(chunk_size)
        if not chunk:
            break
        buf = tail + chunk
        stats["bytes"] += len(chunk)

        now = first_ticks(buf)
        if ticks0 is None:
            ticks0 = now
        if now is not None and until_s is not None:
            if ((now - ticks0) % COUNTER_MOD) / TICK_HZ > until_s:
                break

        hits = {}
        for key in targets:
            pos = buf.find(key)
            while pos != -1:
                # The address is 1 byte into the message, and the message follows a
                # 2-byte header plus 7 counter/signal bytes: 10 bytes back if none
                # of those 7 were escaped, up to 17 back if all were.
                for s in range(pos - 10, pos - 18, -1):
                    raw = frame_at(buf, s)
                    if raw and raw[8:11] == key:
                        hits[base + s] = raw
                        break
                pos = buf.find(key, pos + 1)

        for off in sorted(hits):
            if off <= last_emitted:
                continue  # already yielded from the previous chunk's overlap
            last_emitted = off
            raw = hits[off]
            elapsed = ((int.from_bytes(raw[:6], "big") - ticks0) % COUNTER_MOD) / TICK_HZ
            stats["frames"] += 1
            yield elapsed, raw[6], raw[7:]

        tail = buf[-OVERLAP:]
        base += len(buf) - len(tail)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--icao", required=True, help="comma-separated hex addresses, e.g. A356F4,A7EE38")
    ap.add_argument("--start", default="2026-11-19T15:36:00+00:00",
                    help="UTC time of the first frame (file name 20261119093600 read as US Central)")
    ap.add_argument("--until-hours", type=float, default=None, help="stop this many hours into the recording")
    ap.add_argument("-o", "--out", required=True)
    a = ap.parse_args()

    from pyModeS import PipeDecoder  # imported here so the scanner can be tested without it

    names = [x.strip().upper() for x in a.icao.split(",") if x.strip()]
    for x in names:
        if len(x) != 6:
            ap.error(f"ICAO address must be 6 hex digits: {x!r}")
        if "1A" in (x[0:2], x[2:4], x[4:6]):
            ap.error(f"{x}: addresses containing byte 1A are escaped on the wire and not supported")
    targets = {bytes.fromhex(x) for x in names}
    t_start = dt.datetime.fromisoformat(a.start)
    if t_start.tzinfo is None:
        ap.error("--start needs an explicit UTC offset, e.g. 2026-11-19T15:36:00+00:00")

    decoder = PipeDecoder()
    stats: dict = {}
    until_s = a.until_hours * 3600 if a.until_hours is not None else None
    written = bad_crc = failed = 0

    with open(a.out, "w") as out:
        for elapsed, signal, msg in scan_stream(sys.stdin.buffer, targets, until_s=until_s, stats=stats):
            hex_msg = msg.hex().upper()
            try:
                res = dict(decoder.decode(hex_msg, timestamp=elapsed))
            except Exception as e:
                failed += 1
                res = {"error": f"{type(e).__name__}: {e}"}
            if res.get("crc_valid") is False:
                bad_crc += 1  # address bytes matched inside a corrupted frame
                continue
            res["raw"] = hex_msg
            res["elapsed_s"] = round(elapsed, 6)
            res["t_utc"] = (t_start + dt.timedelta(seconds=elapsed)).isoformat()
            res["rssi"] = signal
            out.write(json.dumps(res, default=str) + "\n")
            written += 1

    print(f"read {stats.get('bytes', 0) / 1e6:.0f} MB; matched {stats.get('frames', 0)} frames; "
          f"wrote {written}; dropped {bad_crc} bad CRC; {failed} decode errors -> {a.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
