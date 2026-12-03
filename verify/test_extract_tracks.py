"""Tests for verify/extract_tracks.py using hand-built Beast streams.

Run with either:
    python3 -m pytest verify/test_extract_tracks.py
    python3 verify/test_extract_tracks.py

No recording and no pyModeS needed: the frames are synthetic, and every test
is repeated at many chunk sizes so frames land on every possible chunk
boundary.
"""

from __future__ import annotations

import io
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from extract_tracks import TICK_HZ, frame_at, scan_stream  # noqa: E402

ICAO = bytes.fromhex("A356F4")
OTHER = bytes.fromhex("ABCDEF")


def esc(b: bytes) -> bytes:
    return b.replace(b"\x1a", b"\x1a\x1a")


def long_frame(ticks: int, signal: int, msg: bytes) -> bytes:
    assert len(msg) == 14
    return b"\x1a\x33" + esc(ticks.to_bytes(6, "big") + bytes([signal]) + msg)


def short_frame(ticks: int, signal: int, msg: bytes) -> bytes:
    assert len(msg) == 7
    return b"\x1a\x32" + esc(ticks.to_bytes(6, "big") + bytes([signal]) + msg)


def msg_for(icao: bytes, body: bytes) -> bytes:
    assert len(body) == 10
    return b"\x8d" + icao + body


def run(stream: bytes, chunk: int, targets=(ICAO,), until_s=None):
    return list(scan_stream(io.BytesIO(stream), set(targets), chunk_size=chunk, until_s=until_s))


CHUNKS = list(range(1, 130)) + [1000, 1 << 20]


def test_plain_frame_found_once_at_every_chunk_size():
    m = msg_for(ICAO, bytes(range(10)))
    stream = long_frame(1000, 7, msg_for(OTHER, bytes(10))) + long_frame(1000 + TICK_HZ, 42, m)
    for c in CHUNKS:
        assert run(stream, c) == [(1.0, 42, m)], c


def test_escapes_in_counter_signal_and_message():
    m = msg_for(ICAO, b"\x1a\x00\x1a\x1a\x05\x06\x07\x08\x09\x1a")
    ticks = int.from_bytes(b"\x00\x1a\x1a\x00\x1a\x1a", "big")
    stream = long_frame(ticks, 0x1A, m)
    for c in CHUNKS:
        got = run(stream, c)
        assert got == [(0.0, 0x1A, m)], c


def test_frame_after_one_ending_in_escaped_1a_is_kept():
    # previous frame ends "... 1A 1A", then "1A 33": an even run before the start
    prev = long_frame(5, 1, msg_for(OTHER, bytes(9) + b"\x1a"))
    m = msg_for(ICAO, bytes(10))
    stream = prev + long_frame(5 + 2 * TICK_HZ, 9, m)
    for c in CHUNKS:
        assert run(stream, c) == [(2.0, 9, m)], c


def test_escaped_1a_followed_by_33_is_not_a_frame_start():
    # data bytes "1A 33 <counter-like bytes> 8D A3 56 F4" inside another aircraft's
    # message must not be mistaken for a frame addressed to ICAO
    body = b"\x1a\x33\x00\x00\x00\x00\x00\x00\x00\x00"
    decoy = long_frame(77, 3, msg_for(OTHER, body))
    assert frame_at(decoy, decoy.find(b"\x1a\x1a\x33") + 1) is None
    for c in CHUNKS:
        assert run(decoy, c) == [], c


def test_address_bytes_in_payload_of_other_aircraft_ignored():
    m_other = msg_for(OTHER, b"\x00\x00" + ICAO + bytes(5))
    for c in CHUNKS:
        assert run(long_frame(1, 1, m_other), c) == [], c


def test_addresses_containing_1a_are_found():
    for icao in (bytes.fromhex("A3D41A"), bytes.fromhex("1AA91A"), bytes.fromhex("1A1A1A"), bytes.fromhex("A81A63")):
        m = msg_for(icao, b"\x1a" + bytes(8) + b"\x1a")
        stream = long_frame(3, 0x1A, msg_for(OTHER, bytes(10))) + long_frame(3 + TICK_HZ, 5, m)
        for c in CHUNKS:
            assert run(stream, c, targets=(icao,)) == [(1.0, 5, m)], (icao.hex(), c)


def test_only_adsb_formats_are_taken():
    # same three bytes in position 1..3 of a DF20 reply (address is in the parity there)
    df20 = b"\xa0" + ICAO + bytes(10)
    df18 = b"\x90" + ICAO + bytes(10)
    stream = long_frame(1, 1, df20) + long_frame(1 + TICK_HZ, 2, df18)
    for c in CHUNKS:
        assert run(stream, c) == [(1.0, 2, df18)], c


def test_clock_running_backwards_is_skipped_and_counted():
    m = msg_for(ICAO, bytes(10))
    stream = (long_frame(10 * TICK_HZ, 1, m) + long_frame(11 * TICK_HZ, 2, m)
              + long_frame(2 * TICK_HZ, 3, m) + long_frame(12 * TICK_HZ, 4, m))
    stats = {}
    got = list(scan_stream(io.BytesIO(stream), {ICAO}, chunk_size=1 << 16, stats=stats))
    assert got == [(0.0, 1, m), (1.0, 2, m), (2.0, 4, m)]
    assert stats["backwards"] == 1


EVEN = bytes.fromhex("8FAAC87B581153FDF68C5DF1EFAA")  # real pair, 0.43 s apart, one aircraft
ODD = bytes.fromhex("8FAAC87B58115786870924CC53D6")    # on approach to O'Hare at 2,325 ft
PAIR_ICAO = bytes.fromhex("AAC87B")


def _pair_stream():
    return long_frame(5 * TICK_HZ, 30, EVEN) + long_frame(5 * TICK_HZ + TICK_HZ * 43 // 100, 31, ODD)


def test_first_position_of_a_track_is_not_lost():
    """pyModeS holds a track's first position back and fills it in later; the
    extractor must still deliver it, and only on the later message of the pair."""
    try:
        from pyModeS import PipeDecoder
    except ImportError:
        return  # pyModeS not installed: nothing to check here
    from extract_tracks import decode_frames
    # what a write-as-you-go script sees: no position at all
    d = PipeDecoder()
    naive = [dict(d.decode(m.hex().upper(), timestamp=t)) for t, _, m in run(_pair_stream(), 1 << 16, targets=(PAIR_ICAO,))]
    assert all(r.get("latitude") is None for r in naive)

    counts = {}
    frames = scan_stream(io.BytesIO(_pair_stream()), {PAIR_ICAO})
    got = list(decode_frames(frames, PipeDecoder(), hold_s=300.0, counts=counts))
    assert [r["raw"] for r in got] == [EVEN.hex().upper(), ODD.hex().upper()]
    assert got[0].get("latitude") is None, "earlier half must not inherit the later message's position"
    assert abs(got[1]["latitude"] - 41.988) < 0.01 and abs(got[1]["longitude"] - (-87.76)) < 0.02, got[1]
    assert got[1]["altitude"] == 2325
    assert counts["filled_late"] == 1 and counts["earlier_half"] == 1 and counts["unresolved"] == 1


def test_positions_keep_their_own_time():
    """Feed a real stretch of one aircraft and check no two consecutive
    positions are identical (a repeat means one message was given another's position)."""
    try:
        from pyModeS import PipeDecoder
    except ImportError:
        return
    from extract_tracks import decode_frames
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, "testdata_A3EED2.txt")
    if not os.path.exists(path):
        return  # fixture is cut from the recording and kept out of git; see verify/README.md
    msgs = [line.split() for line in open(path) if line.strip()]
    frames = [(float(t), 0, bytes.fromhex(h)) for t, h in msgs]
    got = [r for r in decode_frames(iter(frames), PipeDecoder(), hold_s=300.0) if r.get("latitude") is not None]
    assert len(got) >= 40
    pos = [(r["latitude"], r["longitude"]) for r in got]
    assert all(a != b for a, b in zip(pos, pos[1:]))
    # the aircraft is flying north-east the whole time: latitude never goes backwards
    assert all(b[0] >= a[0] for a, b in zip(pos, pos[1:]))


def test_short_frames_and_truncated_tail_ignored():
    m = msg_for(ICAO, bytes(10))
    stream = short_frame(1, 1, b"\x5d" + ICAO + bytes(3)) + long_frame(1, 2, m) + long_frame(9, 9, m)[:15]
    for c in CHUNKS:
        assert run(stream, c) == [(0.0, 2, m)], c


def test_until_stops_and_order_is_stream_order():
    frames, want = b"", []
    for i in range(50):
        m = msg_for(ICAO, bytes([i]) * 10)
        frames += long_frame(100 + i * TICK_HZ, i, m)
        want.append((float(i), i, m))
    for c in (1, 7, 64, 4096):
        assert run(frames, c) == want, c
    # the stop is checked once per chunk against the oldest frame still buffered,
    # so it may overshoot by one chunk plus the overlap, never undershoot
    got = run(frames, 23, until_s=10.0)
    assert got == want[: len(got)] and 11 <= len(got) <= 17, len(got)


def test_random_streams_match_reference_parser():
    rng = random.Random(421)
    pool = [0x1A] * 6 + list(range(256))  # lots of bytes that need escaping
    for _ in range(40):
        stream, want, t = b"", [], rng.randrange(1 << 40)
        t0 = t
        for _ in range(rng.randrange(1, 30)):
            t += rng.randrange(1, TICK_HZ)
            icao = rng.choice([ICAO, OTHER])
            m = msg_for(icao, bytes(rng.choice(pool) for _ in range(10)))
            sig = rng.choice(pool)
            if rng.random() < 0.3:
                stream += short_frame(t, sig, bytes(rng.choice(pool) for _ in range(7)))
            stream += long_frame(t, sig, m)
            if icao == ICAO:
                want.append((t, sig, m))
        first = int.from_bytes(_first_long_ticks(stream), "big")
        want = [((tt - first) / TICK_HZ, s, m) for tt, s, m in want]
        for c in (1, 3, 17, 45, 64, 200, 1 << 16):
            assert run(stream, c) == want, c
        assert t0 >= 0


def _first_long_ticks(stream: bytes) -> bytes:
    """Reference: walk the stream frame by frame the slow, obvious way."""
    i = 0
    while i < len(stream):
        assert stream[i] == 0x1A
        kind, n = stream[i + 1], {0x32: 14, 0x33: 21}[stream[i + 1]]
        out, i = bytearray(), i + 2
        while len(out) < n:
            out.append(stream[i])
            i += 2 if stream[i] == 0x1A else 1
        if kind == 0x33:
            return bytes(out[:6])
    raise AssertionError("no long frame")


if __name__ == "__main__":
    tests = [(k, v) for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for name, fn in tests:
        fn()
        print("ok  ", name)
    print(f"{len(tests)} passed")
