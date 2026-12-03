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
    (ADS-B) and DF18 (TIS-B / ADS-R). Short frames and replies whose
    address is hidden in the parity field (DF0/4/5/16/20/21) are skipped;
    they carry no position.
  - Frames that fail the CRC are dropped and counted, never repaired.
  - Positions on the ground are not resolved (pyModeS needs a reference point
    for surface messages and none is given). Airborne positions only.
  - If the clock counter ever runs backwards (receiver restart inside one
    file) those frames are skipped and counted; split the file there instead.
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
ADDRESS_IN_CLEAR = (17, 18)  # downlink formats whose bytes 1..3 are the aircraft address
COMPACT_FIELDS = ("icao", "t_utc", "elapsed_s", "latitude", "longitude", "altitude",
                  "groundspeed", "track", "vertical_rate", "callsign")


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
    stats.update(bytes=0, frames=0, backwards=0)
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
            ahead = (now - ticks0) % COUNTER_MOD
            if ahead <= COUNTER_MOD // 2 and ahead / TICK_HZ > until_s:
                break

        hits = {}
        for key in targets:
            # an address containing 0x1A appears on the wire with that byte doubled
            needle = key.replace(b"\x1a", b"\x1a\x1a")
            pos = buf.find(needle)
            while pos != -1:
                # The address is 1 byte into the message, and the message follows a
                # 2-byte header plus 7 counter/signal bytes: 10 bytes back if none
                # of those 7 were escaped, up to 17 back if all were.
                for s in range(pos - 10, pos - 18, -1):
                    raw = frame_at(buf, s)
                    if raw and raw[8:11] == key and (raw[7] >> 3) in ADDRESS_IN_CLEAR:
                        hits[base + s] = raw
                        break
                pos = buf.find(needle, pos + 1)

        for off in sorted(hits):
            if off <= last_emitted:
                continue  # already yielded from the previous chunk's overlap
            last_emitted = off
            raw = hits[off]
            delta = (int.from_bytes(raw[:6], "big") - ticks0) % COUNTER_MOD
            if delta > COUNTER_MOD // 2:
                stats["backwards"] += 1  # earlier than the first frame: counter restarted
                continue
            elapsed = delta / TICK_HZ
            stats["frames"] += 1
            yield elapsed, raw[6], raw[7:]

        tail = buf[-OVERLAP:]
        base += len(buf) - len(tail)


def decode_frames(frames, decoder, hold_s: float, counts: dict | None = None):
    """Decode (elapsed, signal, message) frames with a pyModeS PipeDecoder and
    yield one dict per message, in order.

    Getting every position, each at its own time, takes some care, because
    PipeDecoder changes result objects after it has returned them:

    1. It does not trust the first positions of an aircraft until three agree.
       Until then it returns no latitude/longitude, and later goes back and
       fills them into the objects it already handed out. A caller that copies
       or writes each result at once (as the course's example script does)
       never sees those positions.
    2. When an even and an odd message are solved as a pair, it writes the one
       solved position, which is where the aircraft was at the LATER message,
       into both objects. For the earlier message that position is wrong by
       however far the aircraft flew in between, and it overwrites a correct
       position if the earlier message already had one.

    So each result is copied immediately (that copy holds the position decoded
    for that message's own time), and the original object is kept for `hold_s`
    seconds of stream time in case a position is filled in late. A late
    position is accepted unless the same aircraft's next position message
    carries the identical latitude and longitude, which marks this message as
    the earlier half of a pair. `decoder.flush()` at the end releases whatever
    is still waiting.
    """
    from collections import deque

    counts = counts if counts is not None else {}
    for k in ("bad_crc", "failed", "unresolved", "filled_late", "earlier_half"):
        counts.setdefault(k, 0)
    held: deque = deque()  # items: [elapsed, signal, hex, live object, immediate copy]
    by_icao: dict = {}     # icao -> deque of held position-message items, in order

    def position_of(item):
        """Final (lat, lon) for an item: its own-time copy if it had one, else whatever was filled in late."""
        live, snap = item[3], item[4]
        if snap.get("latitude") is not None:
            return snap["latitude"], snap.get("longitude")
        if live.get("latitude") is not None:
            return live["latitude"], live.get("longitude")
        return None

    def finish(item):
        elapsed, signal, hex_msg, live, snap = item
        out = snap
        if snap.get("cpr_lat") is not None:
            queue = by_icao.get(snap.get("icao"))
            if queue and queue[0] is item:
                queue.popleft()
            if snap.get("latitude") is None and live.get("latitude") is not None:
                nxt = position_of(queue[0]) if queue else None
                if nxt == (live["latitude"], live.get("longitude")):
                    counts["earlier_half"] += 1  # the pair's position belongs to the later message
                else:
                    out["latitude"], out["longitude"] = live["latitude"], live.get("longitude")
                    counts["filled_late"] += 1
            if out.get("latitude") is None:
                counts["unresolved"] += 1
        out["raw"] = hex_msg
        out["elapsed_s"] = round(elapsed, 6)
        out["rssi"] = signal
        return out

    for elapsed, signal, msg in frames:
        hex_msg = msg.hex().upper()
        try:
            live = decoder.decode(hex_msg, timestamp=elapsed)
        except Exception as e:
            counts["failed"] += 1
            live = {"error": f"{type(e).__name__}: {e}"}
        if live.get("crc_valid") is False:
            counts["bad_crc"] += 1  # address bytes matched inside a corrupted frame
            continue
        item = [elapsed, signal, hex_msg, live, dict(live)]
        held.append(item)
        if item[4].get("cpr_lat") is not None:
            by_icao.setdefault(item[4].get("icao"), deque()).append(item)
        while held and elapsed - held[0][0] > hold_s:
            yield finish(held.popleft())
    decoder.flush()
    while held:
        yield finish(held.popleft())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--icao", default="", help="comma-separated hex addresses, e.g. A356F4,A7EE38")
    ap.add_argument("--start", default="2026-11-19T15:36:00+00:00",
                    help="UTC time of the first frame (file name 20261119093600 read as US Central)")
    ap.add_argument("--until-hours", type=float, default=None, help="stop this many hours into the recording")
    ap.add_argument("--icao-file", default=None, help="file with one hex address per line (added to --icao)")
    ap.add_argument("--compact", action="store_true",
                    help="keep only position / velocity / callsign messages and only the fields "
                         "pair_cpa.py and audit_pairs.py read (about 5x smaller output)")
    ap.add_argument("--local-ref-s", type=float, default=30.0,
                    help="how old an aircraft's last position may be and still be used as the reference "
                         "for decoding a single position message (pyModeS default 30; the group's "
                         "converter allows 600)")
    ap.add_argument("-o", "--out", required=True)
    a = ap.parse_args()

    from pyModeS import PipeDecoder  # imported here so the scanner can be tested without it

    names = [x.strip().upper() for x in a.icao.split(",") if x.strip()]
    if a.icao_file:
        with open(a.icao_file) as f:
            names += [line.strip().upper() for line in f if line.strip()]
    names = sorted(set(names))
    if not names:
        ap.error("give at least one address with --icao or --icao-file")
    for x in names:
        if len(x) != 6:
            ap.error(f"ICAO address must be 6 hex digits: {x!r}")
        try:
            bytes.fromhex(x)
        except ValueError:
            ap.error(f"not a hex address: {x!r}")
    targets = {bytes.fromhex(x) for x in names}
    t_start = dt.datetime.fromisoformat(a.start)
    if t_start.tzinfo is None:
        ap.error("--start needs an explicit UTC offset, e.g. 2026-11-19T15:36:00+00:00")

    hold_s = max(300.0, a.local_ref_s)
    decoder = PipeDecoder(local_ref_window=a.local_ref_s, eviction_ttl=hold_s)
    stats: dict = {}
    counts: dict = {}
    until_s = a.until_hours * 3600 if a.until_hours is not None else None
    written = 0

    with open(a.out, "w") as out:
        frames = scan_stream(sys.stdin.buffer, targets, until_s=until_s, stats=stats)
        for res in decode_frames(frames, decoder, hold_s, counts):
            res["t_utc"] = (t_start + dt.timedelta(seconds=res["elapsed_s"])).isoformat()
            if a.compact:
                if not any(res.get(k) is not None for k in ("latitude", "groundspeed", "callsign")):
                    continue
                res = {k: res[k] for k in COMPACT_FIELDS if res.get(k) is not None}
            out.write(json.dumps(res, default=str) + "\n")
            written += 1
    bad_crc, failed, unresolved = counts["bad_crc"], counts["failed"], counts["unresolved"]

    print(f"read {stats.get('bytes', 0) / 1e6:.0f} MB; matched {stats.get('frames', 0)} frames; "
          f"wrote {written}; dropped {bad_crc} bad CRC; {failed} decode errors; "
          f"{unresolved} position messages without a resolved lat/lon; "
          f"{counts['filled_late']} positions recovered late; "
          f"{stats.get('backwards', 0)} skipped for a backwards clock -> {a.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
