#!/usr/bin/env python3
"""Beamform the two antennas' raw samples (rx1 + rx2) before decoding.

The professor's Pluto+ records two channels from one radio, so their samples are
taken at the same instants with one local oscillator: they are phase-coherent. A
signal that reaches both antennas can then be added in phase, gaining up to 3 dB of
signal-to-noise, so weak messages that neither antenna decodes alone get decoded.
tools/merge_receivers.py only merges what each antenna decoded on its own.

    python3 tools/beamform.py check   RX1 RX2 [--seconds 4]
    python3 tools/beamform.py decode  RX1 RX2 -o OUT.beast [--beams 8] [--no-singles] [--fix] [--beam-all-frames]
    python3 tools/beamform.py compare RX1 RX2 [--fix] [--control] [--seconds S]
    python3 tools/beamform.py convert DATA_DIR --out WORK [--beams 8] [--fix] [--skip-existing] [--dry-run]
                                      [--ignore-length] [--beam-all-frames]

RX1, RX2: raw IQ of the same recording (cs16 for the Pluto+'s .dat/.sc16, or cu8, cs8,
cf32 with --format), sample rate --rate (default 2.4e6).

How it decodes (settled after a first exploratory count on three Dec 9 slices, counting
messages only, as TEAM_STATUS.md allows; not pre-registered; docs/beamforming.md):

  - The two channels are scaled to the same noise level (median |sample| over the nonzero
    samples of the first second that has enough of them), then combined into --beams fixed
    beams, beam k = (rx1 + e^(2*pi*j*k/B) rx2) / sqrt(2). An aircraft's phase difference
    between the antennas depends on its direction, so each aircraft is close to one beam
    (at most 22.5 deg off with 8 beams, a loss of 0.17 dB). A level ratio outside 1/4..4
    is reported: something is wrong with one channel.
  - rx1 and rx2 are also decoded on their own (unless --no-singles): an aircraft one
    antenna barely hears gets only the other antenna's noise from a beam.
  - Every stream goes through Group 09's adsb-demod, streamed in 1 s chunks (the whole
    recording is never in memory). --fix turns on its 1-bit error correction; the
    pipeline (tools/recordings.py) runs it without, and so does this by default.
  - The decodes are united: a frame is dropped if a frame with the same bytes was
    already kept within 20 microseconds (240 ticks). Streams are taken in priority
    order rx1, rx2, then the beams, so a message rx1 heard keeps rx1's copy. One
    aircraft cannot send the same frame twice within 20 us (a frame lasts 56-120 us).
  - From the beams only ADS-B frames (DF17/18, with a full 24-bit parity check) are
    kept; every frame type comes from rx1 and rx2 alone. Ten decoders mean ten chances
    for a short reply with weaker checks (DF11) to pass by luck, and such a frame also
    lets that address's unchecked replies through the converter. --beam-all-frames
    keeps every type from the beams too.
  - Times are adsb-demod's 12 MHz sample counter, the same for every stream (they all
    count rx1's samples), so the output is one Beast stream on rx1's clock.

convert finds rx1/rx2 pairs among the raw recordings in DATA_DIR the way
tools/recordings.py scan does (same name time, same file name apart from rx1/rx2, also
inside zip and tar archives), beamforms each pair into a Parquet folder (receiver label
"bf") and writes WORK/recordings_bf.csv, which tools/join_recordings.py joins into one
folder per day (JOINED/20261209_bf). The uploads are only read. Nothing is ranked or
scored: decoding and counting only, which TEAM_STATUS.md allows on December.

check prints whether the two channels are sample-aligned and phase-coherent. compare
decodes rx1, rx2 and the beams separately and prints how many ADS-B messages each way
gets. --control repeats the beams with rx2 delayed 1 s, which destroys the coherence;
a message both antennas heard then turns up twice, 1 s apart, so the copy 1 s after a
kept one is dropped. "rx1 + rx2 + control beams" is then the like-for-like comparison
with the default: what is left over the merge comes from decoding many times, not from
beamforming.
"""

from __future__ import annotations

import argparse
import bisect
import collections
import errno
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import recordings as rec  # noqa: E402

BYTES = {"cs16": 4, "cu8": 2, "cs8": 2, "cf32": 8}
TOL_TICKS = 240                     # 20 us at 12 MHz
BEAST_LEN = {0x31: 2, 0x32: 7, 0x33: 14}
LABEL = "bf"


# --------------------------------------------------------------------------- samples

def to_complex(buf: bytes, fmt: str) -> np.ndarray:
    """Interleaved I/Q bytes -> complex64 (whole samples only), scaled as adsb-demod scales its own
    inputs, so rx1 fed back to it as cf32 decodes to the same frames, signal levels included
    (tested for cs16, cs8 and cu8; cu8 may differ in the last bit of a float)."""
    n = len(buf) // BYTES[fmt]
    if fmt == "cs16":
        a = np.frombuffer(buf, np.int16, 2 * n).astype(np.float32) / np.float32(32768)
    elif fmt == "cs8":
        a = np.frombuffer(buf, np.int8, 2 * n).astype(np.float32) / np.float32(128)
    elif fmt == "cu8":
        a = (np.frombuffer(buf, np.uint8, 2 * n).astype(np.float32) - np.float32(127.5)) / np.float32(127.5)
    else:
        a = np.frombuffer(buf, np.float32, 2 * n)
    return (a[0::2] + 1j * a[1::2]).astype(np.complex64)


def read_exact(f, n: int) -> bytes:
    """Up to n bytes, looping over short reads (pipes and archive members return less)."""
    out = bytearray()
    while len(out) < n:
        b = f.read(n - len(out))
        if not b:
            break
        out += b
    return bytes(out)


def noise_level(x: np.ndarray) -> float | None:
    """Median |sample| over the nonzero samples, or None when fewer than half are nonzero (a
    silent or padded stretch says nothing about the channel's level)."""
    nz = np.abs(x[x != 0])
    if len(nz) < max(1, len(x) // 2):
        return None
    return float(np.median(nz)) or None


# --------------------------------------------------------------------------- Beast frames

@dataclass(frozen=True, slots=True)
class Frame:
    ticks: int
    signal: int
    typ: int
    msg: bytes


def read_beast(path: str, keep=None) -> list[Frame]:
    """Every well-formed frame of a Beast file (0x1A escapes undone), or only those `keep` accepts."""
    b = open(path, "rb").read()
    out, i, n = [], 0, len(b)
    while i < n - 1:
        if b[i] != 0x1A or b[i + 1] not in BEAST_LEN:
            i += 1
            continue
        typ, want = b[i + 1], 7 + BEAST_LEN[b[i + 1]]
        j, body = i + 2, bytearray()
        ok = True
        while len(body) < want:
            if j >= n:
                ok = False
                break
            if b[j] == 0x1A:
                if j + 1 < n and b[j + 1] == 0x1A:
                    j += 1
                else:
                    ok = False
                    break
            body.append(b[j])
            j += 1
        if not ok:
            i += 1
            continue
        fr = Frame(int.from_bytes(body[:6], "big"), body[6], typ, bytes(body[7:]))
        if keep is None or keep(fr):
            out.append(fr)
        i = j
    return out


def write_beast(frames, path: str) -> None:
    with open(path, "wb") as f:
        for fr in frames:
            body = fr.ticks.to_bytes(6, "big") + bytes([fr.signal]) + fr.msg
            f.write(bytes([0x1A, fr.typ]) + body.replace(b"\x1a", b"\x1a\x1a"))


def union(streams: list[list[Frame]], tol: int = TOL_TICKS) -> list[Frame]:
    """Frames of several decodes of the same samples, each once: a frame is dropped when a frame
    with the same bytes was already kept within `tol` ticks. Earlier streams win. Time order."""
    kept: dict[tuple, list[int]] = {}
    out: list[Frame] = []
    for frames in streams:
        for fr in frames:
            key = (fr.typ, fr.msg)
            ts = kept.setdefault(key, [])
            k = bisect.bisect_left(ts, fr.ticks - tol)
            if k < len(ts) and ts[k] <= fr.ticks + tol:
                continue
            bisect.insort(ts, fr.ticks)
            out.append(fr)
    out.sort(key=lambda f: f.ticks)
    return out


def drop_shifted(frames: list[Frame], shift: int, tol: int = TOL_TICKS) -> list[Frame]:
    """Drop a frame when the same bytes were kept `shift` ticks earlier (within tol): the copy a
    delayed channel adds of a message the other channel already gave. Time order in and out."""
    seen: dict[tuple, list[int]] = {}
    out = []
    for fr in frames:
        key = (fr.typ, fr.msg)
        ts = seen.setdefault(key, [])
        k = bisect.bisect_left(ts, fr.ticks - shift - tol)
        if k < len(ts) and ts[k] <= fr.ticks - shift + tol:
            continue
        ts.append(fr.ticks)
        out.append(fr)
    return out


def is_adsb(f: Frame) -> bool:
    return f.typ == 0x33 and (f.msg[0] >> 3) in (17, 18)


def adsb(frames) -> list[Frame]:
    """DF 17/18 (ADS-B extended squitter) frames."""
    return [f for f in frames if is_adsb(f)]


def counts(frames) -> tuple[int, int]:
    """ADS-B messages, and aircraft with at least 5 of them."""
    a = adsb(frames)
    ac = collections.Counter(f.msg[1:4] for f in a)
    return len(a), sum(v >= 5 for v in ac.values())


# --------------------------------------------------------------------------- streaming the beams

def stream_names(beams: int, singles: bool) -> list[str]:
    return (["rx1", "rx2"] if singles else []) + [f"beam{k}" for k in range(beams)]


def _drain(q: queue.Queue) -> None:
    while q.get() is not None:
        pass


def _writer(fifo: str, proc, q: queue.Queue, make, err: list) -> None:
    """Write one stream into its adsb-demod's FIFO. On any failure, keep emptying the queue so
    the reader of the recording never blocks on a dead stream."""
    name = os.path.basename(fifo)
    while True:  # opening a FIFO blocks until its reader opens it: poll, so a dead adsb-demod can't hang us
        try:
            fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
            break
        except OSError as e:
            if e.errno != errno.ENXIO:
                err.append(f"{name}: {e}")
                return _drain(q)
            if proc.poll() is not None:
                err.append(f"{name}: adsb-demod exited before reading")
                return _drain(q)
            time.sleep(0.02)
    os.set_blocking(fd, True)
    try:
        with os.fdopen(fd, "wb") as f:
            while (item := q.get()) is not None:
                f.write(make(*item).tobytes())
        return
    except BrokenPipeError:
        err.append(f"{name}: adsb-demod stopped reading")
    except Exception as e:  # reported by the caller
        err.append(f"{name}: {type(e).__name__}: {e}")
    _drain(q)


def _count_rest(f, bps: int) -> int:
    n = 0
    while b := f.read(1 << 26):
        n += len(b)
    return n // bps


def decode_streams(src1, src2, fmt: str, rate: float, demod: str, workdir: str, beams: int = 8,
                   singles: bool = True, fix: bool = False, delay2_s: float = 0.0,
                   seconds: float | None = None, chunk_s: float = 1.0) -> dict:
    """Feed rx1, rx2 and the beams to one adsb-demod each, in step, about 1 s at a time.

    src1, src2: binary streams of the two channels. Returns the per-stream Beast files and
    what was read. delay2_s delays rx2 by that much (the incoherent control)."""
    names = stream_names(beams, singles)
    bps = BYTES[fmt]
    chunk = max(1, int(round(chunk_s * rate)))
    limit = int(round(seconds * rate)) if seconds else None
    weights = {f"beam{k}": np.complex64(np.exp(2j * np.pi * k / beams)) for k in range(beams)}
    root2 = np.float32(1 / np.sqrt(2))

    def maker(name):
        if name == "rx1":
            return lambda x1, x2: x1
        if name == "rx2":
            return lambda x1, x2: x2
        w = weights[name]
        return lambda x1, x2: (x1 + w * x2) * root2

    procs, threads, queues, err, beasts = [], [], [], [], {}
    n1 = n2 = None
    done = unlevelled = 0
    left = {"rx1": 0, "rx2": 0}
    try:
        for name in names:
            fifo = os.path.join(workdir, f"{name}.cf32")
            os.mkfifo(fifo)
            beasts[name] = os.path.join(workdir, f"{name}.beast")
            cmd = [demod, fifo, "--format", "cf32", "--rate", f"{rate:g}", "--beast", beasts[name], "--quiet"]
            p = subprocess.Popen(cmd + (["--fix"] if fix else []), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            procs.append(p)
            q = queue.Queue(maxsize=2)
            th = threading.Thread(target=_writer, args=(fifo, p, q, maker(name), err), daemon=True)
            th.start()
            queues.append(q)
            threads.append(th)
        pending2 = np.zeros(int(round(delay2_s * rate)), np.complex64)
        while limit is None or done < limit:
            want = chunk if limit is None else min(chunk, limit - done)
            x1 = to_complex(read_exact(src1, want * bps), fmt)
            raw2 = to_complex(read_exact(src2, max(want - len(pending2), 0) * bps), fmt)
            if n2 is None and len(raw2):
                n2 = noise_level(raw2)
            x2 = np.concatenate([pending2, raw2]) if len(pending2) else raw2
            n = min(len(x1), len(x2))
            if n:
                if n1 is None:
                    n1 = noise_level(x1[:n])
                if n1 is None or n2 is None:
                    unlevelled += n
                scale = np.float32(n1 / n2) if n1 and n2 else np.float32(1)
                xa, xb = x1[:n], x2[:n] * scale
                for q in queues:
                    q.put((xa, xb))
                done += n
            pending2 = x2[n:]
            if len(x1) < want or len(x2) < want:   # a channel ended
                if limit is None:
                    left = {"rx1": len(x1) - n + _count_rest(src1, bps),
                            "rx2": len(x2) - n + _count_rest(src2, bps)}
                break
            if err:
                break
    finally:
        for q in queues:
            q.put(None)
        for th in threads:
            th.join()
        for p in procs:
            p.wait()
    bad = [f"{name}: adsb-demod exit {p.returncode}: {p.stderr.read().decode(errors='replace').strip()[-200:]}"
           for name, p in zip(names, procs) if p.returncode != 0]
    if err or bad:
        raise RuntimeError("; ".join(err + bad))
    warnings = []
    if unlevelled:
        warnings.append(f"first {unlevelled / rate:.1f} s combined unscaled: a channel was mostly zeros")
    if n1 is None or n2 is None:
        warnings.append("a channel never had a usable level: beams are not balanced")
    elif not 0.25 <= n1 / n2 <= 4:
        warnings.append(f"noise levels differ {n1 / n2:.2f}x between rx1 and rx2: check the channels")
    return {"beasts": beasts, "samples": done, "seconds": done / rate, "noise_rx1": n1, "noise_rx2": n2,
            "unmatched_samples": left, "warnings": warnings}


def beamform_pair(open1, open2, fmt, rate, demod, out_beast, beams=8, singles=True, fix=False,
                  seconds=None, beam_all_frames=False) -> dict:
    """Decode one rx1/rx2 pair into one Beast file. open1/open2: callables returning streams."""
    work = tempfile.mkdtemp(prefix="beam_")
    try:
        with open1() as s1, open2() as s2:
            info = decode_streams(s1, s2, fmt, rate, demod, work, beams, singles, fix, seconds=seconds)
        names = stream_names(beams, singles)
        frames = [read_beast(info["beasts"][n], None if beam_all_frames or n in ("rx1", "rx2") else is_adsb)
                  for n in names]
        u = union(frames)
        write_beast(u, out_beast)
        info["frames"] = {n: len(f) for n, f in zip(names, frames)}
        info["frames_out"] = len(u)
        del info["beasts"]
        return info
    finally:
        shutil.rmtree(work, ignore_errors=True)


# --------------------------------------------------------------------------- check

def check(p1, p2, fmt, rate, seconds) -> dict:
    n = int(seconds * rate)
    with open(p1, "rb") as a, open(p2, "rb") as b:
        x1 = to_complex(read_exact(a, n * BYTES[fmt]), fmt)
        x2 = to_complex(read_exact(b, n * BYTES[fmt]), fmt)
    m = min(len(x1), len(x2))
    x1, x2 = x1[:m], x2[:m]
    n1, n2 = noise_level(x1), noise_level(x2)
    e1, e2 = np.abs(x1) - n1, np.abs(x2) - n2
    lags = list(range(-8, 9))
    cc = [float(np.dot(e1[20:-20], np.roll(e2, k)[20:-20])) for k in lags]
    strong = (np.abs(x1) > 8 * n1) & (np.abs(x2) > 8 * n2)
    idx = np.flatnonzero(strong)
    bursts = [b for b in np.split(idx, np.flatnonzero(np.diff(idx) > 10) + 1) if len(b) >= 20]
    wobble, phase = [], []
    for b in bursts:
        d = np.angle(x1[b] * np.conj(x2[b]))
        mean = np.angle(np.exp(1j * d).mean())
        wobble.append(float(np.degrees(np.abs(np.angle(np.exp(1j * (d - mean))))).mean()))
        phase.append(float(np.degrees(mean) % 360))
    return {"seconds": m / rate, "noise_rx1": n1, "noise_rx2": n2, "lag_samples": lags[int(np.argmax(cc))],
            "bursts": len(bursts), "phase_wobble_deg": float(np.median(wobble)) if wobble else None,
            "amplitude_rx2_over_rx1": float(np.median(np.abs(x2[strong]) / np.abs(x1[strong]))) if strong.any() else None,
            "phase_histogram_30deg": np.histogram(phase, bins=12, range=(0, 360))[0].tolist()}


# --------------------------------------------------------------------------- compare

def compare(p1, p2, fmt, rate, demod, beams, fix, control, seconds) -> dict:
    res, singles = {}, {}
    for tag, delay in (("coherent", 0.0), ("control", 1.0)) if control else (("coherent", 0.0),):
        work = tempfile.mkdtemp(prefix="beamcmp_")
        try:
            with open(p1, "rb") as a, open(p2, "rb") as b:
                info = decode_streams(a, b, fmt, rate, demod, work, beams, True, fix, delay2_s=delay, seconds=seconds)
            f = {n: read_beast(p) for n, p in info["beasts"].items()}
        finally:
            shutil.rmtree(work, ignore_errors=True)
        bnames = [f"beam{k}" for k in range(beams)]
        if tag == "coherent":
            res["seconds"] = info["seconds"]
            res["rx1"] = counts(f["rx1"])
            res["rx2"] = counts(f["rx2"])
            res["merge rx1+rx2"] = counts(union([f["rx1"], f["rx2"]]))
            res[f"{beams} beams"] = counts(union([f[n] for n in bnames]))
            res[f"{beams} beams + rx1 + rx2 (decode default)"] = counts(union([f["rx1"], f["rx2"]] + [f[n] for n in bnames]))
        else:
            shift = int(round(delay * 12e6))
            res[f"{beams} beams, rx2 delayed 1 s (control)"] = counts(
                drop_shifted(union([f[n] for n in bnames]), shift))
            res["rx1 + rx2 + control beams (like-for-like)"] = counts(
                drop_shifted(union([singles["rx1"], singles["rx2"]] + [f[n] for n in bnames]), shift))
        singles = {"rx1": f["rx1"], "rx2": f["rx2"]}
    return res


# --------------------------------------------------------------------------- convert

def _name_key(r: "rec.Recording") -> str:
    """The file name with its receiver token (rx1, rx_1, RX-2, ...) taken out."""
    return rec.RECEIVER.sub(lambda m: m.group(0).replace(m.group(1), "#"), r.basename).lower()


def _where(r: "rec.Recording") -> str:
    return r.path if r.container else os.path.dirname(r.path)


def pairs(rows):
    """(rx1, rx2) pairs of the same recording, and (row, reason) for raw rows left out.

    Same name time and the same name apart from the receiver token; rx1 and rx2 may sit in
    different folders or archives. When there are copies, the two in the same folder or
    archive are paired; anything still ambiguous is left out and reported."""
    groups: dict = {}
    skipped = []
    for r in rows:
        if r.kind != "radio-samples":
            continue
        rx = r.receiver.lower()
        if rx not in ("rx1", "rx2"):
            skipped.append((r, f"receiver '{r.receiver or '?'}' is not rx1 or rx2"))
        elif not r.iq_format:
            skipped.append((r, "unknown sample format"))
        elif r.name_ns is None:
            skipped.append((r, "no time in the name"))
        else:
            groups.setdefault((_name_key(r), r.name_ns), {"rx1": [], "rx2": []})[rx].append(r)
    out = []
    for (_name, _ns), g in sorted(groups.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        ones, twos = g["rx1"], g["rx2"]
        if len(ones) > 1 or len(twos) > 1:   # copies: keep the pairs that share a folder or archive
            ones2 = [a for a in ones if any(_where(a) == _where(b) for b in twos)]
            twos2 = [b for b in twos if any(_where(a) == _where(b) for a in ones)]
            if len(ones2) == 1 and len(twos2) == 1:
                skipped += [(r, f"another copy was paired ({ones2[0].source} + {twos2[0].source})")
                            for r in ones + twos if r not in (ones2[0], twos2[0])]
                ones, twos = ones2, twos2
            else:
                for r in ones + twos:
                    others = "; ".join(x.source for x in ones + twos if x is not r)
                    skipped.append((r, f"ambiguous: other copies of this recording at {others} "
                                       "(keep one copy, or pick one with --only)"))
                continue
        if not ones or not twos:
            skipped += [(r, "no partner") for r in ones + twos]
        elif ones[0].iq_format != twos[0].iq_format:
            skipped += [(r, "partner has another sample format") for r in (ones[0], twos[0])]
        else:
            out.append((ones[0], twos[0]))
    return out, skipped


def convert(a) -> int:
    demod = rec.find_demod(a.demod)
    if not demod:
        print("needs Group 09's adsb-demod (see docs/new-recordings.md) or --demod", file=sys.stderr)
        return 2
    data = os.path.abspath(a.data_dir)
    work = os.path.abspath(a.out)
    if work == data or work.startswith(data + os.sep):
        print("--out must be outside DATA_DIR: the uploads are only read", file=sys.stderr)
        return 2
    rows = rec.scan(data, a)
    cutoff = int(rec.dt.datetime.fromisoformat(a.after).timestamp() * 1e9)
    rows = [r for r in rows if r.kind == "radio-samples" and (not a.only or a.only in r.source)
            and (r.name_ns is None or r.name_ns >= cutoff)]
    todo, skipped = pairs(rows)
    for r1, r2 in list(todo):   # the length check recordings.py convert makes
        bad = [r for r in (r1, r2) if not r.rate_ok]
        if bad:
            todo.remove((r1, r2))
            skipped += [(r, "length disagrees with the reference (see recordings.py scan; --ignore-length)") for r in bad]
    for r, why in skipped:
        print(f"  left out: {r.receiver or '?':<4} {r.source}: {why}", file=sys.stderr)
    print(f"{len(todo)} rx1/rx2 pairs to beamform ({a.beams} beams{' + rx1 + rx2' if not a.no_singles else ''}"
          f"{', 1-bit fix' if a.fix else ''})")
    if a.dry_run:
        for r1, r2 in todo:
            print(f"  {r1.name_start_utc}  {r1.basename}  +  {r2.basename}")
        return 0
    os.makedirs(work, exist_ok=True)
    taken: set = set()
    out_rows = []
    for k, (r1, r2) in enumerate(todo, 1):
        stem = re.sub(r"(?i)rx1(?=$|[_\-./ ])", LABEL, rec.out_name(r1, taken))
        out = os.path.join(work, stem)
        row = rec.Recording(r1.source, "radio-samples", r1.size_bytes + r2.size_bytes, receiver=LABEL,
                            container=r1.container, name_start_utc=r1.name_start_utc, iq_format=r1.iq_format,
                            name_ns=r1.name_ns)
        row.notes.append(f"beamformed: {r1.basename} + {r2.basename}, {a.beams} beams"
                         f"{' + rx1 + rx2' if not a.no_singles else ''}{', 1-bit fix' if a.fix else ''}")
        row.out_dir = out
        out_rows.append(row)
        if a.skip_existing and os.path.exists(os.path.join(out, "conversion_stats.json")):
            row.status = "converted"
            rec.summarise(row, out, a)
            print(f"[{k}/{len(todo)}] {stem}: already done")
            continue
        beast = out + ".beast"
        log_path = out + ".log"
        try:
            info = beamform_pair(lambda r=r1: rec.open_source(r), lambda r=r2: rec.open_source(r), r1.iq_format,
                                 a.iq_rate, demod, beast, a.beams, not a.no_singles, a.fix,
                                 beam_all_frames=a.beam_all_frames)
        except Exception as e:  # the batch goes on; the row says what happened
            row.status = f"failed (beamforming: {e})"
            print(f"[{k}/{len(todo)}] {stem}: {row.status}", file=sys.stderr)
            continue
        if any(info["unmatched_samples"].values()):
            row.notes.append(f"channels differ in length: {info['unmatched_samples']} samples left over")
        row.notes += info["warnings"]
        if info["noise_rx1"] and info["noise_rx2"]:
            row.notes.append(f"noise levels rx1 {info['noise_rx1']:.3g}, rx2 {info['noise_rx2']:.3g}")
        with open(beast, "rb") as f:
            c = rec.first_counter(f.read(65536))
        env = dict(os.environ, UTC_OFFSET=str(a.utc_offset))
        start_ns = r1.name_ns
        if c is not None and c < rec.CLOCK_FROM_ZERO_S * 12e6:
            start_ns += round(c * 1e9 / 12e6)
        env["START"] = rec.iso_ns(start_ns)
        with open(log_path, "w") as log:
            log.write(json.dumps(info) + "\n")
            log.write(f"$ START={env['START']} {rec.PIPELINE} {beast} {out} --no-rank --no-db\n")
            log.flush()
            rc = subprocess.run([rec.PIPELINE, beast, out, "--no-rank", "--no-db"], stdout=log,
                                stderr=subprocess.STDOUT, env=env).returncode
        if rc != 0:
            row.status = f"failed (exit {rc}); see {log_path}"
        else:
            row.status = "converted"
            rec.summarise(row, out, a)
        alone = info["frames"].get("rx1")
        print(f"[{k}/{len(todo)}] {stem}: {row.status}, {row.n_messages or 0:,} messages, "
              f"{info['frames_out']:,} frames united" + (f" ({alone:,} from rx1 alone)" if alone is not None else "")
              + ("; " + "; ".join(info["warnings"]) if info["warnings"] else ""))
    csv_path = a.csv or os.path.join(work, "recordings_bf.csv")
    rec.write_csv(out_rows, csv_path, data)
    print(f"wrote {csv_path}: join with  python3 tools/join_recordings.py {csv_path} --out JOINED_DIR")
    return 0 if all(r.status == "converted" for r in out_rows) else 1


# --------------------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("check", "decode", "compare"):
        s = sub.add_parser(name)
        s.add_argument("rx1")
        s.add_argument("rx2")
        s.add_argument("--format", default="cs16", choices=sorted(BYTES))
        s.add_argument("--rate", type=float, default=2.4e6)
    sub.choices["check"].add_argument("--seconds", type=float, default=4.0)
    for name in ("decode", "compare", "convert"):
        s = sub.choices.get(name) or sub.add_parser(name)
        if name == "convert":
            s.add_argument("data_dir")
            s.add_argument("--out", required=True, help="work folder (not inside DATA_DIR)")
            s.add_argument("--csv", default=None, help="default: OUT/recordings_bf.csv")
            s.add_argument("--after", default="2026-11-25T00:00-06:00", help="only recordings named from this time on")
            s.add_argument("--only", default=None, help="only recordings whose path contains this text")
            s.add_argument("--skip-existing", action="store_true", help="keep pieces already converted in OUT")
            s.add_argument("--dry-run", action="store_true")
            s.add_argument("--utc-offset", type=float, default=-6.0)
            s.add_argument("--settle-minutes", type=float, default=5.0)
            s.add_argument("--gap-s", type=float, default=60.0)
            s.add_argument("--iq-rate", type=float, default=2.4e6)
            s.add_argument("--ignore-length", action="store_true")
        s.add_argument("--beams", type=int, default=8)
        s.add_argument("--fix", action="store_true", help="adsb-demod 1-bit error correction (the pipeline runs without)")
        s.add_argument("--demod", default=None, help="Group 09's adsb-demod (default: the submodule build)")
    sub.choices["decode"].add_argument("-o", "--out", required=True)
    sub.choices["decode"].add_argument("--no-singles", action="store_true", help="beams only, not rx1 and rx2 alone")
    for name in ("decode", "convert"):
        sub.choices[name].add_argument("--beam-all-frames", action="store_true",
                                       help="keep every frame type from the beams, not only DF17/18")
    sub.choices["decode"].add_argument("--seconds", type=float, default=None)
    sub.choices["convert"].add_argument("--no-singles", action="store_true")
    sub.choices["compare"].add_argument("--control", action="store_true", help="also the incoherent control")
    sub.choices["compare"].add_argument("--seconds", type=float, default=None)
    sub.choices["compare"].add_argument("--json", default=None, help="also write the counts here")
    a = ap.parse_args()
    if getattr(a, "beams", 1) < 1:
        ap.error("--beams must be at least 1")
    if a.cmd == "check":
        r = check(a.rx1, a.rx2, a.format, a.rate, a.seconds)
        print(json.dumps(r, indent=1))
        coherent = r["lag_samples"] == 0 and r["phase_wobble_deg"] is not None and r["phase_wobble_deg"] < 30
        print("coherent and aligned: beamforming applies" if coherent else
              "NOT coherent or not aligned: beamforming would not help (check the pairing)")
        return 0 if coherent else 1
    if a.cmd == "convert":
        return convert(a)
    demod = rec.find_demod(a.demod)
    if not demod:
        print("needs Group 09's adsb-demod (see docs/new-recordings.md) or --demod", file=sys.stderr)
        return 2
    if a.cmd == "decode":
        info = beamform_pair(lambda: open(a.rx1, "rb"), lambda: open(a.rx2, "rb"), a.format, a.rate, demod, a.out,
                             a.beams, not a.no_singles, a.fix, a.seconds, a.beam_all_frames)
        print(json.dumps(info, indent=1))
        return 0
    r = compare(a.rx1, a.rx2, a.format, a.rate, demod, a.beams, a.fix, a.control, a.seconds)
    base = r["rx1"]
    print(f"{r['seconds']:.1f} s; ADS-B (DF17/18) messages and aircraft with >= 5, against rx1 alone"
          f"{'; 1-bit fix' if a.fix else ''}")
    for k, (m, ac) in ((k, v) for k, v in r.items() if k != "seconds"):
        print(f"  {k:<44}{m:>9,} ({m / max(base[0], 1) - 1:+6.1%}){ac:>6} ({ac / max(base[1], 1) - 1:+6.1%})")
    if a.json:
        json.dump(r, open(a.json, "w"), indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
