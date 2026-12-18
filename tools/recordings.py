#!/usr/bin/env python3
"""Inventory the professor's recordings, convert the radio ones, write recordings.csv.

    # 1. what is there (fast: reads only the first bytes of each file, nothing is decoded)
    python3 tools/recordings.py scan DATA_DIR [-o recordings_scan.csv]

    # 2. convert every radio recording that starts after a date, one Parquet folder each,
    #    then write recordings.csv (times, gaps, message and aircraft counts, errors)
    python3 tools/recordings.py convert DATA_DIR --out WORK_DIR [--after 2026-11-25T00:00-06:00]
                                        [--demod PATH] [--only TEXT] [--dry-run] [--db]

DATA_DIR is only read: files are opened read-only, archives are read in place
(zip members are streamed through a named pipe, tar archives by
tools/run_pipeline.sh), and nothing is written next to them. Files still
downloading (*.crdownload, *.part, *.tmp) or modified in the last
--settle-minutes are skipped and listed as "incomplete".

Conversion uses tools/run_pipeline.sh with --no-rank, so no collision-risk
ranking or scoring is run on these recordings: they are the unseen test for
verify/fresh_test.py. PostgreSQL loading is off unless --db.

Recognised by content, not just by name:
  adsb-beast     Mode-S Beast bytes (0x1A, type '1'/'2'/'3', 6-byte counter, signal, frame),
                 what dump1090 / readsb / Group 09's adsb-demod write
  radio-samples  raw receiver samples (IQ). The professor's SDR (a Pluto+) records
                 rxN_YYYYMMDD_HHMMSS.sc16: signed 16-bit I and Q at 2.4 MS/s. Also .cs16,
                 .sc16q11, .cu8, .cs8, .cf32, and the December pieces named
                 <recording start>_<piece start>_<piece end>_rxN.dat, whose format
                 follows from their size and span (1 GB in 104.17 s: 4 bytes per sample,
                 so cs16 at 2.4 MS/s). These are demodulated with Group 09's
                 adsb-demod (built from the external/IE421-G19-ADSB submodule, see
                 docs/new-recordings.md) into Beast, then converted like any other.
                 Without adsb-demod they are listed, with their length, and not converted.
  video          MP4/MOV (length and creation time from the file's own header), MKV, AVI
  other          anything else

Times: a recording's name carries its local start time, as
20261119093600_..., 20261214T192114.916818175_... or rx2_20261130_192146...,
or, with three times, the piece's start and end are the last two (see name_span);
read as US Central (--utc-offset, default -6). That is the time of the
recording's first sample. A Beast file whose 12 MHz counter starts near zero
(adsb-demod and readsb count from the first sample) gets its first message at
that time plus the counter's offset; a receiver's own Beast output (counter
running since power-on) gets the name time for its first message. For radio
recordings, start, end and gaps in recordings.csv come from the decoded
messages; gaps are silences of more than --gap-s (default 60) seconds with no
message at all.

recordings.csv has no coordinates: the receiver is named by the label in the
file name (rx1, rx2, ...), so the file can be shared without giving away the
lab's location. The Parquet folders and stats files do contain positions:
keep them out of git.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import zipfile
from dataclasses import asdict, dataclass, field

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PIPELINE = os.path.join(ROOT, "tools", "run_pipeline.sh")
DEMOD_CANDIDATES = [
    os.path.join(ROOT, "external", "IE421-G19-ADSB", "core", "build", "release", "tools", "adsb-demod"),
    os.path.join(ROOT, "external", "IE421-G19-ADSB", "core", "build", "tools", "adsb-demod"),
]

INCOMPLETE_SUFFIXES = (".crdownload", ".part", ".partial", ".tmp", ".download")
# raw IQ: extension -> (adsb-demod --format, bytes per complex sample). SC16Q11 is stored in
# signed 16-bit words, so the cs16 reader takes it unchanged (the scale does not matter to a
# detector that compares levels; Group 09 use the same fallback).
IQ_FORMATS = {".sc16": ("cs16", 4), ".sc16q11": ("cs16", 4), ".cs16": ("cs16", 4), ".ci16": ("cs16", 4),
              ".cu8": ("cu8", 2), ".cs8": ("cs8", 2), ".cf32": ("cf32", 8)}
MAYBE_IQ_SUFFIXES = (".iq", ".raw", ".bin", ".dat", ".sigmf-data")
VIDEO_SUFFIXES = (".mp4", ".mov", ".m4v", ".mkv", ".avi", ".mts")
TAR_SUFFIXES = (".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")
NAME_TIME = re.compile(r"(?<!\d)(\d{4})(\d{2})(\d{2})[T_]?(\d{2})(\d{2})(\d{2})(\.\d+)?(?!\d)")
RECEIVER = re.compile(r"(?i)(?:^|[_\-./ ])((?:rx|receiver|antenna|ant|rtlsdr|rtl)[_-]?\d+)(?=$|[_\-./ ])")
BEAST_LEN = {0x31: 2, 0x32: 7, 0x33: 14}
CLOCK_FROM_ZERO_S = 60.0  # a first counter value below this is taken as "counted from the first sample"
BYTES_PER_SAMPLE = {"cs16": 4, "cu8": 2, "cs8": 2, "cf32": 8}


# ---------------------------------------------------------------------------
# What a recording is
# ---------------------------------------------------------------------------

@dataclass
class Recording:
    source: str                    # path, "archive.zip!member/path", or "a.zip!b.tar.gz!member" (nested)
    kind: str                      # adsb-beast, radio-samples, video, other, incomplete
    size_bytes: int
    receiver: str = ""
    container: str = ""            # "" for a plain file, else the chain: zip, tar or zip/tar
    name_start_utc: str = ""       # start time read from the name
    start_utc: str = ""
    end_utc: str = ""
    duration_s: float | None = None
    gaps_over_limit: str = ""
    n_gaps: int | None = None
    n_messages: int | None = None
    n_aircraft: int | None = None
    n_positions: int | None = None
    errors: str = ""
    status: str = ""
    out_dir: str = ""
    iq_format: str = ""
    notes: list[str] = field(default_factory=list)
    name_ns: int | None = None     # name time as UTC ns (not written)
    content_fmt: str = ""          # IQ format the samples themselves look like (not written)
    ref_s: float | None = None     # independent length to check the sample rate against (not written)
    ref_from: str = ""
    rate_ok: bool = True

    @property
    def member(self) -> str:
        return self.source.split("!", 1)[1] if "!" in self.source else ""

    @property
    def path(self) -> str:
        return self.source.split("!", 1)[0]

    @property
    def basename(self) -> str:
        return os.path.basename(self.source.split("!")[-1])


def name_times(name: str, utc_offset_h: float) -> list[int]:
    """Every date-time in a file name, as UTC nanoseconds since 1970 (fraction kept to the ns)."""
    out = []
    for m in NAME_TIME.finditer(os.path.basename(name)):
        y, mo, d, h, mi, s = (int(g) for g in m.groups()[:6])
        try:
            t = dt.datetime(y, mo, d, h, mi, s, tzinfo=dt.timezone.utc)
        except ValueError:
            continue
        frac = (m.group(7) or ".")[1:]
        ns = int((frac + "000000000")[:9]) if frac else 0
        out.append(int(t.timestamp()) * 1_000_000_000 + ns - round(utc_offset_h * 3600) * 1_000_000_000)
    return out


def name_span(name: str, utc_offset_h: float) -> tuple[int | None, int | None]:
    """(start, end) in UTC ns from a file name; end None if the name gives only a start.

    One time: the start. Two, the second later: start and end. Three or more, as in the
    professor's split recordings (20261209T082030.8_20261209T102859.1_20261209T103043.3_rx1.dat:
    whole recording started, this piece starts, this piece ends): the last two."""
    t = name_times(name, utc_offset_h)
    if len(t) >= 3 and t[-1] > t[-2] >= t[0]:
        return t[-2], t[-1]
    if len(t) == 2 and t[1] > t[0]:
        return t[0], t[1]
    return (t[0], None) if t else (None, None)


def name_ns(name: str, utc_offset_h: float) -> int | None:
    """Start time in a file name, as UTC nanoseconds since 1970 (see name_span)."""
    return name_span(name, utc_offset_h)[0]


def name_time(name: str, utc_offset_h: float) -> dt.datetime | None:
    ns = name_ns(name, utc_offset_h)
    return None if ns is None else dt.datetime.fromtimestamp(ns // 1000 / 1e6, dt.timezone.utc)


def receiver_label(*names: str) -> str:
    for n in names:
        m = RECEIVER.search(n)
        if m:
            return m.group(1).lower().replace("_", "").replace("-", "")
    return ""


def iso(t: dt.datetime | None) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z" if t else ""


def iso_ns(ns: int) -> str:
    """Full-precision UTC time for beast2parquet --start."""
    s, frac = divmod(ns, 1_000_000_000)
    return dt.datetime.fromtimestamp(s, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + f".{frac:09d}Z"


def iso_of_ns(ns: int) -> str:
    return iso(dt.datetime.fromtimestamp(ns // 1000 / 1e6, dt.timezone.utc))


# ---------------------------------------------------------------------------
# Sniffing file contents
# ---------------------------------------------------------------------------

def beast_frames(head: bytes):
    """Yield (counter, frame end offset) for consecutive well-formed Beast frames from the first sync."""
    i = head.find(b"\x1a")
    while i != -1 and i < len(head) - 1 and head[i + 1] not in BEAST_LEN:
        i = head.find(b"\x1a", i + 1)
    j = i
    while j != -1 and j < len(head) - 1 and head[j] == 0x1A and head[j + 1] in BEAST_LEN:
        want = 7 + BEAST_LEN[head[j + 1]]
        j += 2
        body = bytearray()
        while j < len(head) and len(body) < want:
            if head[j] == 0x1A:
                if j + 1 < len(head) and head[j + 1] == 0x1A:
                    j += 1
                else:
                    return
            body.append(head[j])
            j += 1
        if len(body) < want:
            return
        yield int.from_bytes(body[:6], "big"), j


def looks_like_beast(head: bytes, need: int = 20) -> bool:
    """At least `need` consecutive well-formed Beast frames (fewer if the file is that short)."""
    n, last_end = 0, 0
    for _, frame_end in beast_frames(head):
        n, last_end = n + 1, frame_end
        if n >= need:
            return True
    return n >= 3 and last_end >= len(head) - 1


def first_counter(head: bytes) -> int | None:
    return next((c for c, _ in beast_frames(head)), None)


def iq_content(head: bytes) -> str:
    """The IQ format the samples look like, or "" if they don't say clearly.

    cs16: 16-bit words well inside full scale whose high bytes vary far less than their
          low bytes (the Pluto+ ADC is 12-bit: -2048..2047). 8-bit samples read as 16-bit
          fail this: their high byte is a sample too, as busy as the low one.
    cf32: finite floats of modest size.
    cu8 / cs8: 8-bit samples crowd round 127 (unsigned) or round 0 (signed);
    read the wrong way they pile up at both ends instead."""
    import numpy as np

    b = head[4096:] if len(head) >= 16384 else head
    if len(b) < 4096:
        return ""
    v = np.frombuffer(b[: len(b) // 2 * 2], "<i2").astype(np.int32)
    lo = np.frombuffer(b[0: len(b) // 2 * 2: 2], "i1").astype(float).std()
    hi = np.frombuffer(b[1: len(b) // 2 * 2: 2], "i1").astype(float).std()
    if np.mean(np.abs(v) <= 16384) > 0.999 and v.std() > 1 and hi < 0.5 * lo:
        return "cs16"
    with np.errstate(all="ignore"):
        f = np.frombuffer(b[: len(b) // 4 * 4], "<f4")
        if np.all(np.isfinite(f)) and np.mean(np.abs(f) < 4) > 0.999 and f.std() > 1e-6:
            return "cf32"
    su = np.frombuffer(b, "u1").astype(float).std()
    si = np.frombuffer(b, "i1").astype(float).std()
    if min(su, si) < 40 and abs(su - si) > 20:
        return "cu8" if su < si else "cs8"
    return ""


def iq_format(name: str) -> tuple[str, int] | None:
    low = name.lower()
    for ext, f in IQ_FORMATS.items():
        if low.endswith(ext):
            return f
    return None


def sniff(head: bytes, name: str) -> str:
    low = name.lower()
    if looks_like_beast(head):
        return "adsb-beast"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return "video"
    if head[:4] == b"\x1a\x45\xdf\xa3" or (head[:4] == b"RIFF" and head[8:11] == b"AVI"):
        return "video"
    if low.endswith(VIDEO_SUFFIXES):
        return "video"
    if iq_format(low) or low.endswith(MAYBE_IQ_SUFFIXES):
        return "radio-samples"
    return "other"


def mp4_times(f, size: int):
    """(creation time UTC, duration s) from an MP4/MOV 'moov/mvhd' box, reading only box
    headers (works on a zip member opened in place). None where not found."""
    def boxes(start, end):
        pos = start
        while pos + 8 <= end:
            f.seek(pos)
            hdr = f.read(16)
            if len(hdr) < 8:
                return
            n, typ = struct.unpack(">I4s", hdr[:8])
            hl = 8
            if n == 1:
                n = struct.unpack(">Q", hdr[8:16])[0]
                hl = 16
            elif n == 0:
                n = end - pos
            if n < hl:
                return
            yield typ, pos + hl, pos + n
            pos += n

    for typ, a, b in boxes(0, size):
        if typ != b"moov":
            continue
        for t2, a2, _ in boxes(a, b):
            if t2 != b"mvhd":
                continue
            f.seek(a2)
            d = f.read(32)
            if d[0] == 1:
                ctime, _, scale, dur = struct.unpack(">QQIQ", d[4:32])
            else:
                ctime, _, scale, dur = struct.unpack(">IIII", d[4:20])
            created = None
            if ctime:  # seconds since 1904-01-01 UTC (some cameras write local time here)
                created = dt.datetime(1904, 1, 1, tzinfo=dt.timezone.utc) + dt.timedelta(seconds=ctime)
            return created, (dur / scale if scale else None)
    return None, None


def ffprobe_times(path: str):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", path],
                           capture_output=True, text=True, timeout=60)
        fmt = json.loads(r.stdout or "{}").get("format", {})
        dur = float(fmt["duration"]) if "duration" in fmt else None
        ct = fmt.get("tags", {}).get("creation_time")
        created = dt.datetime.fromisoformat(ct.replace("Z", "+00:00")) if ct else None
        return created, dur
    except (OSError, ValueError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return None, None


# ---------------------------------------------------------------------------
# Scan
# ---------------------------------------------------------------------------

def still_downloading(path: str, settle_s: float) -> bool:
    if path.lower().endswith(INCOMPLETE_SUFFIXES):
        return True
    return time.time() - os.stat(path).st_mtime < settle_s


def scan(data_dir: str, a) -> list[Recording]:
    out: list[Recording] = []
    for dirpath, dirnames, files in os.walk(data_dir):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for fn in sorted(files):
            p = os.path.join(dirpath, fn)
            try:
                st = os.stat(p)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            if still_downloading(p, a.settle_minutes * 60):
                out.append(Recording(p, "incomplete", st.st_size, status="skipped: still downloading"))
                continue
            low = fn.lower()
            if low.endswith(".zip"):
                out += scan_zip(p, a)
            elif low.endswith(TAR_SUFFIXES):
                with open(p, "rb") as f:
                    out += scan_tar(f, p, "tar", st.st_size, a, [fn])
            else:
                out.append(scan_file(p, st.st_size, a))
    link_videos(out)
    for r in out:
        if r.kind == "radio-samples":
            settle_iq(r, a)
    return out


def is_tar(name: str, head: bytes) -> bool:
    return (name.lower().endswith(TAR_SUFFIXES) or head[:2] == b"\x1f\x8b" or head[:3] == b"BZh"
            or head[:6] == b"\xfd7zXZ\x00" or head[257:262] == b"ustar")


def describe(r: Recording, head: bytes, a, *names: str) -> Recording:
    """Fill the name time, receiver and, for raw samples, format and length."""
    end_ns = None
    for n in names:
        ns, end_ns = name_span(n, a.utc_offset)
        if ns is not None:
            r.name_ns, r.name_start_utc = ns, iso_of_ns(ns)
            break
    r.receiver = receiver_label(*names)
    if r.kind == "adsb-beast":
        c = first_counter(head)
        if c is not None and c < CLOCK_FROM_ZERO_S * 12e6:
            r.notes.append(f"counter starts at {c / 12e6:.6f} s: counted from the first sample")
    if r.kind == "radio-samples":
        r.content_fmt = iq_content(head)
        if end_ns is not None:
            r.ref_s, r.ref_from = (end_ns - r.name_ns) / 1e9, "the name's end time"
    return r


def settle_iq(r: Recording, a) -> None:
    """Format and length of raw samples, once every reference length is known.

    Format: from the samples themselves when they say clearly, else from the
    extension, else from size / reference length. Sample rate: --iq-rate, checked
    against the reference length (the name's end time, a video with the same start
    time, or the archive's file time) when there is one."""
    ext = iq_format(r.basename)
    fmt = r.content_fmt or (ext[0] if ext else "")
    if r.content_fmt and ext and ext[0] != r.content_fmt:
        r.notes.append(f"extension says {ext[0]} but the samples look like {r.content_fmt}: using {r.content_fmt}")
    elif r.content_fmt:
        r.notes.append(f"samples look like {r.content_fmt}")
    if not fmt and r.ref_s:
        per = r.size_bytes / (r.ref_s * a.iq_rate)
        fmt = next((f for f, n in (("cs16", 4), ("cf32", 8)) if abs(per / n - 1) <= 0.005), "")
        if fmt:
            r.notes.append(f"format from size and {r.ref_from} ({r.ref_s:.3f} s): {per:.3f} bytes per sample")
    if not fmt:
        r.notes.append("raw samples of unknown format (the samples, the extension and the size don't say)")
        return
    r.iq_format = fmt
    n = r.size_bytes // BYTES_PER_SAMPLE[fmt]
    dur = n / a.iq_rate
    r.duration_s = round(dur, 3)
    if r.name_ns is not None:
        r.start_utc = r.name_start_utc
        r.end_utc = iso_of_ns(r.name_ns + int(dur * 1e9))
    r.notes.append(f"{fmt} at {a.iq_rate / 1e6:g} MS/s: {n:,} samples, {dur:.2f} s")
    if r.ref_s:
        tol = 0.005 if r.ref_from == "the name's end time" else 0.03
        off = dur / r.ref_s - 1
        if abs(off) <= tol:
            r.notes.append(f"length agrees with {r.ref_from} ({r.ref_s:.2f} s) to {abs(off):.2%}")
        else:
            r.rate_ok = a.ignore_length
            r.notes.append(f"length disagrees with {r.ref_from} ({r.ref_s:.2f} s) by {off:+.1%}: the rate may be "
                           f"{n / r.ref_s / 1e6:.4g} MS/s, not {a.iq_rate / 1e6:g} (--iq-rate), or the two "
                           "lengths differ (--ignore-length)")
    else:
        r.notes.append("no end time, video or archive time to check the sample rate against")


def link_videos(rows: list[Recording]) -> None:
    """Raw samples with no end time in their name take the length of a video that
    starts at the same time (same name time, to the nanosecond), as on Dec 14."""
    vids = {v.name_ns: v for v in rows if v.kind == "video" and v.name_ns is not None and v.duration_s}
    for r in rows:
        if r.kind == "radio-samples" and r.ref_s is None and r.name_ns in vids:
            v = vids[r.name_ns]
            r.ref_s, r.ref_from = v.duration_s, f"the video {v.basename}"


def scan_file(p: str, size: int, a) -> Recording:
    with open(p, "rb") as f:
        head = f.read(65536)
    r = describe(Recording(p, sniff(head, p), size), head, a, os.path.basename(p))
    if r.kind == "video":
        created, dur = None, None
        if head[4:8] == b"ftyp":
            with open(p, "rb") as f:
                created, dur = mp4_times(f, size)
        if created is None and dur is None:
            created, dur = ffprobe_times(p)
        video_times(r, created, dur)
    return r


def scan_zip(p: str, a) -> list[Recording]:
    out = []
    try:
        zf = zipfile.ZipFile(p)
    except zipfile.BadZipFile as e:
        return [Recording(p, "other", os.path.getsize(p), container="zip", status=f"unreadable zip: {e}")]
    with zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            with zf.open(info) as f:
                head = f.read(65536)
            if is_tar(info.filename, head):  # e.g. Box's zip of a folder holding a .tar.gz (Dec 8)
                with zf.open(info) as f:
                    out += scan_tar(f, f"{p}!{info.filename}", "zip/tar", info.file_size, a,
                                    [os.path.basename(info.filename), os.path.basename(p)])
                continue
            r = Recording(f"{p}!{info.filename}", sniff(head, info.filename), info.file_size, container="zip")
            describe(r, head, a, os.path.basename(info.filename), os.path.basename(p))
            r.receiver = receiver_label(info.filename, os.path.basename(p))
            if r.kind == "video" and head[4:8] == b"ftyp":
                if info.compress_type != zipfile.ZIP_STORED and info.file_size > 4e9:
                    r.notes.append("video is compressed inside the zip and over 4 GB: its times are left "
                                   "out (reading its header means decompressing it); unzip it to get them")
                else:
                    with zf.open(info) as f:
                        video_times(r, *mp4_times(f, info.file_size))
            out.append(r)
    return out


def scan_tar(fileobj, src: str, container: str, size: int, a, outer: list[str]) -> list[Recording]:
    """One row per file in a tar archive (plain, gzip, bzip2 or xz), read as a stream:
    listing it means decompressing it once. A member's file time, if the archive kept
    it, is when the recording stopped: a check on the sample rate."""
    out = []
    try:
        with tarfile.open(fileobj=fileobj, mode="r|*") as tf:
            for m in tf:
                if not m.isfile():
                    continue
                f = tf.extractfile(m)
                head = f.read(65536) if f else b""
                r = Recording(f"{src}!{m.name}", sniff(head, m.name), m.size, container=container)
                describe(r, head, a, os.path.basename(m.name), *outer)
                r.receiver = receiver_label(m.name, *outer)
                if r.kind == "radio-samples" and r.ref_s is None and r.name_ns is not None and m.mtime:
                    span = m.mtime - r.name_ns / 1e9
                    if 0 < span < 2 * 86400:
                        r.ref_s, r.ref_from = span, "the archive's file time"
                out.append(r)
    except (tarfile.TarError, OSError, EOFError, zipfile.BadZipFile) as e:
        out.append(Recording(src, "other", size, container=container, status=f"unreadable tar: {e}"))
    if not out:
        out.append(Recording(src, "other", size, container=container, status="empty tar"))
    return out


def video_times(r: Recording, created, dur) -> None:
    if dur:
        r.duration_s = round(dur, 3)
    if created:
        r.notes.append(f"video header creation time {iso(created)}")
    # The file name is the documented start time; the header time is reported
    # beside it because cameras and phones disagree on whether it is UTC.
    start = r.name_start_utc or (iso(created) if created else "")
    if start:
        r.start_utc = start
        if dur:
            t0 = dt.datetime.fromisoformat(start.replace("Z", "+00:00"))
            r.end_utc = iso(t0 + dt.timedelta(seconds=dur))
    if created and r.name_start_utc:
        diff = (created - dt.datetime.fromisoformat(r.name_start_utc.replace("Z", "+00:00"))).total_seconds()
        if abs(diff) > 120:
            r.notes.append(f"header time differs from the name by {diff / 3600:+.2f} h")


# ---------------------------------------------------------------------------
# Convert
# ---------------------------------------------------------------------------

def out_name(r: Recording, taken: set) -> str:
    """A folder name for the recording's Parquet, unique within the run (two
    of the professor's archives share a basename)."""
    stem = re.sub(r"(\.tar)?\.[A-Za-z0-9-]+$", "", r.basename)
    if r.container:
        z = re.sub(r"(\.tar)?\.[A-Za-z0-9]+$", "", os.path.basename(r.path))
        stem = stem if NAME_TIME.search(stem) else f"{z}__{stem}"
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem)
    if stem in taken:
        stem = f"{stem}__{hashlib.sha1(r.source.encode()).hexdigest()[:8]}"
    taken.add(stem)
    return stem


class _Chain:
    """A stream inside nested archives; closing it closes every layer."""

    def __init__(self, layers):
        self.layers, self.f = layers, layers[-1]

    def read(self, n=-1):
        return self.f.read(n)

    def close(self):
        for x in reversed(self.layers):
            try:
                x.close()
            except Exception:
                pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def open_source(r: Recording):
    """A readable binary stream of the recording, wherever it sits (zip, tar, tar in zip)."""
    parts = r.source.split("!")
    layers = [open(parts[0], "rb")]
    for kind, name in zip(r.container.split("/") if r.container else [], parts[1:]):
        if kind == "zip":
            zf = zipfile.ZipFile(layers[-1])
            layers += [zf, zf.open(name)]
        else:
            tf = tarfile.open(fileobj=layers[-1], mode="r|*")
            layers.append(tf)
            for m in tf:
                if m.name == name:
                    layers.append(tf.extractfile(m))
                    break
            else:
                _Chain(layers).close()
                raise FileNotFoundError(f"{name} not in {parts[0]}")
    return _Chain(layers)


def feed_fifo(r: Recording, fifo: str, err: list) -> None:
    try:
        with open_source(r) as src, open(fifo, "wb") as dst:
            shutil.copyfileobj(src, dst, 1 << 20)
    except BrokenPipeError:
        err.append("reader stopped early")
    except Exception as e:  # reported in recordings.csv, the batch goes on
        err.append(f"{type(e).__name__}: {e}")


def find_demod(path: str | None) -> str | None:
    for p in ([path] if path else DEMOD_CANDIDATES):
        if p and os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


def demodulate(r: Recording, beast_path: str, log, demod: str, a) -> str | None:
    """Raw samples -> Beast with Group 09's adsb-demod, streamed. Returns an error or None."""
    err: list = []
    th = None
    if r.container:
        tmp = tempfile.mkdtemp(prefix="iq_")
        src = os.path.join(tmp, "samples")
        os.mkfifo(src)
        th = threading.Thread(target=feed_fifo, args=(r, src, err), daemon=True)
        th.start()
    else:
        tmp, src = None, r.path
    cmd = [demod, src, "--format", r.iq_format, "--rate", f"{a.iq_rate:g}", "--beast", beast_path]
    log.write("$ " + " ".join(cmd) + "\n")
    log.flush()
    rc = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT).returncode
    if th:
        th.join(timeout=30)
        shutil.rmtree(tmp, ignore_errors=True)
    if rc != 0 or err:
        return f"adsb-demod exit {rc}" + (f"; {'; '.join(err)}" if err else "")
    return None


def convert_one(r: Recording, work: str, taken: set, demod: str | None, a) -> None:
    out = os.path.join(work, out_name(r, taken))
    r.out_dir = out
    flags = ["--no-rank"] + ([] if a.db else ["--no-db"])
    env = dict(os.environ, UTC_OFFSET=str(a.utc_offset))
    log_path = out + ".log"
    tmp, err, th = None, [], None
    with open(log_path, "w") as log:
        if r.kind == "radio-samples":
            beast = out + ".beast"
            e = demodulate(r, beast, log, demod, a)
            if e:
                r.status = f"failed ({e}); see {log_path}"
                return
            r.notes.append(f"demodulated with adsb-demod ({os.path.getsize(beast):,} bytes of Beast kept beside the folder)")
            src = beast
            with open(beast, "rb") as f:
                head = f.read(65536)
        elif r.container:
            tmp = tempfile.mkdtemp(prefix="rec_")
            src = os.path.join(tmp, "capture.beast")
            os.mkfifo(src)
            th = threading.Thread(target=feed_fifo, args=(r, src, err), daemon=True)
            th.start()
            with open_source(r) as f:
                head = f.read(65536)
        else:
            src = r.path
            with open(src, "rb") as f:
                head = f.read(65536)
        # The UTC time of the first frame, for beast2parquet --start
        c = first_counter(head)
        start_ns = r.name_ns
        if start_ns is not None and c is not None and c < CLOCK_FROM_ZERO_S * 12e6:
            start_ns += round(c * 1e9 / 12e6)
        if start_ns is not None:
            env["START"] = iso_ns(start_ns)
        log.write(f"$ START={env.get('START', '')} {PIPELINE} {src} {out} {' '.join(flags)}\n")
        log.flush()
        rc = subprocess.run([PIPELINE, src, out] + flags, stdout=log, stderr=subprocess.STDOUT, env=env).returncode
    if th:
        th.join(timeout=30)
        shutil.rmtree(tmp, ignore_errors=True)
    if rc != 0 or err:
        r.status = f"failed (exit {rc}{'; ' + '; '.join(err) if err else ''}); see {log_path}"
        return
    r.status = "converted"
    summarise(r, out, a)


def summarise(r: Recording, out: str, a) -> None:
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    with open(os.path.join(out, "conversion_stats.json")) as f:
        s = json.load(f)
    d, p, c, fr = s["decode"], s["parser"], s["counter"], s["frames"]
    air = s["positions"]["airborne"]
    r.n_messages = d["messages_written"]
    r.n_positions = air["total"] - air["unresolved"] - air["rejected"]
    errs = {"bad CRC": d["bad_crc"], "bad length": d["bad_length"], "unknown DF": d["unknown_df"],
            "truncated frames": p["truncated"], "bad frame types": p["bad_type"],
            "skipped bytes": p["skipped_bytes"], "counter resets": c["resets"],
            "out-of-order frames": c["out_of_order"]}
    r.errors = "; ".join(f"{k} {v:,}" for k, v in errs.items() if v) or "none"
    if fr["total"] == 0:
        r.notes.append("no Beast frames decoded")
    r.n_aircraft = pq.ParquetFile(os.path.join(out, "aircraft.parquet")).metadata.num_rows

    # start, end and silences straight from the message times (one row group at a time)
    limit_ns = int(a.gap_s * 1e9)
    gaps, first, prev = [], None, None
    pf = pq.ParquetFile(os.path.join(out, "messages.parquet"))
    for g in range(pf.num_row_groups):
        t = pc.cast(pf.read_row_group(g, columns=["t"]).column(0), "int64").to_numpy()
        if len(t) == 0:
            continue
        if first is None:
            first = int(t[0])
        if prev is not None and t[0] - prev > limit_ns:
            gaps.append((prev, int(t[0])))
        dts = t[1:] - t[:-1]
        for i in (dts > limit_ns).nonzero()[0]:
            gaps.append((int(t[i]), int(t[i + 1])))
        prev = int(t[-1])
    if first is None:
        return
    utc = lambda ns: dt.datetime.fromtimestamp(ns / 1e9, dt.timezone.utc)  # noqa: E731
    r.start_utc, r.end_utc = iso_of_ns(first), iso_of_ns(prev)
    r.duration_s = round((prev - first) / 1e9, 1)
    r.n_gaps = len(gaps)
    r.gaps_over_limit = "; ".join(f"{utc(x):%H:%M:%S}-{utc(y):%H:%M:%S}Z ({(y - x) / 1e9:.0f} s)" for x, y in gaps)


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

COLUMNS = ["source", "kind", "container", "receiver", "size_bytes", "iq_format", "name_start_utc", "start_utc",
           "end_utc", "duration_s", "n_gaps", "gaps_over_limit", "n_messages", "n_aircraft", "n_positions",
           "errors", "status", "out_dir", "notes"]


def write_csv(rows: list[Recording], path: str, data_dir: str) -> None:
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        for r in rows:
            d = asdict(r)
            d["source"] = os.path.relpath(r.path, data_dir) + (f"!{r.member}" if r.member else "")
            d["notes"] = " | ".join(r.notes)
            w.writerow({k: d.get(k, "") for k in COLUMNS})


def show(rows: list[Recording]) -> None:
    for r in rows:
        when = r.start_utc or r.name_start_utc or "?"
        extra = f" {r.n_messages:,} msgs, {r.n_aircraft:,} aircraft, gaps {r.n_gaps}" if r.n_messages is not None else ""
        print(f"  {r.kind:<13} {r.size_bytes / 1e9:8.2f} GB  {when:<24} {r.receiver:<6} {r.basename}{extra}  {r.status}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("scan", "convert"):
        s = sub.add_parser(name)
        s.add_argument("data_dir")
        s.add_argument("--utc-offset", type=float, default=-6.0, help="hours; file-name times are local (default Central)")
        s.add_argument("--settle-minutes", type=float, default=5.0,
                       help="skip files changed more recently than this (still downloading)")
        s.add_argument("--gap-s", type=float, default=60.0)
        s.add_argument("--iq-rate", type=float, default=2.4e6, help="sample rate of raw IQ recordings (default 2.4e6)")
        s.add_argument("--ignore-length", action="store_true",
                       help="convert raw samples even when their length disagrees with the video or archive time")
    s = sub.choices["scan"]
    s.add_argument("-o", "--csv", default=None)
    s = sub.choices["convert"]
    s.add_argument("--out", required=True, help="work folder for the Parquet output (not inside DATA_DIR)")
    s.add_argument("--after", default="2026-11-25T00:00-06:00",
                   help="convert recordings starting at or after this time (default: after Nov 24, 2026)")
    s.add_argument("--demod", default=None,
                   help="Group 09's adsb-demod, for raw IQ (default: the build in external/IE421-G19-ADSB/core/build)")
    s.add_argument("--only", default=None, help="only recordings whose path contains this text")
    s.add_argument("--dry-run", action="store_true", help="say what would be converted, convert nothing")
    s.add_argument("--db", action="store_true", help="also load each recording into PostgreSQL (off by default)")
    s.add_argument("--csv", default=None, help="default: OUT/recordings.csv")
    a = ap.parse_args()

    data_dir = os.path.abspath(a.data_dir)
    rows = scan(data_dir, a)
    if a.cmd == "scan":
        show(rows)
        if a.csv:
            write_csv(rows, a.csv, data_dir)
            print(f"-> {a.csv}")
        return 0

    work = os.path.abspath(a.out)
    if os.path.commonpath([work, data_dir]) == data_dir:
        print(f"--out {work} is inside the data folder; choose a folder outside it", file=sys.stderr)
        return 2
    os.makedirs(work, exist_ok=True)
    after_ns = int(dt.datetime.fromisoformat(a.after.replace("Z", "+00:00")).timestamp() * 1e9)
    demod = find_demod(a.demod)
    if a.demod and not demod:
        print(f"--demod {a.demod} is not an executable file", file=sys.stderr)
        return 2
    todo = []
    for r in rows:
        if r.kind not in ("adsb-beast", "radio-samples") or r.status:
            continue
        if a.only and a.only not in r.source:
            r.status = "not selected (--only)"
        elif r.name_ns is None:
            r.status = "skipped: no start time in the name"
        elif r.name_ns < after_ns:
            r.status = f"skipped: starts before {a.after}"
        elif r.kind == "radio-samples" and not r.iq_format:
            r.status = "not converted: raw samples of unknown format"
        elif r.kind == "radio-samples" and not r.rate_ok:
            r.status = "not converted: length disagrees with the reference (see notes)"
        elif r.kind == "radio-samples" and not demod:
            r.status = "not converted: needs Group 09's adsb-demod (see docs/new-recordings.md, or --demod)"
        else:
            todo.append(r)
    for r in rows:
        if r.kind == "video" and not r.status:
            r.status = "listed (video is not converted)"
    print(f"{len(todo)} radio recording(s) to convert into {work}" + (f" (demodulator: {demod})" if demod else ""))
    taken: set = set()
    for i, r in enumerate(todo, 1):
        print(f"[{i}/{len(todo)}] {r.basename} ...", flush=True)
        if a.dry_run:
            r.status = "would convert" + (" (demodulate first)" if r.kind == "radio-samples" else "")
            r.out_dir = os.path.join(work, out_name(r, taken))
            continue
        t0 = time.time()
        convert_one(r, work, taken, demod, a)
        print(f"    {r.status} in {time.time() - t0:.0f} s"
              + (f": {r.n_messages:,} messages, {r.n_aircraft:,} aircraft, errors: {r.errors}" if r.n_messages is not None else ""))
    path = a.csv or os.path.join(work, "recordings.csv")
    write_csv(rows, path, data_dir)
    show(rows)
    print(f"-> {path}")
    return 0 if all(not r.status.startswith("failed") for r in todo) else 1


if __name__ == "__main__":
    sys.exit(main())
