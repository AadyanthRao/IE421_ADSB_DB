#!/usr/bin/env python3
"""Inventory the professor's recordings, convert the ADS-B ones, write recordings.csv.

    # 1. what is there (fast: reads only the first bytes of each file, nothing is decoded)
    python3 tools/recordings.py scan DATA_DIR [-o recordings_scan.csv]

    # 2. convert every ADS-B recording that starts after a date, one Parquet folder each,
    #    then write recordings.csv (times, gaps, message and aircraft counts, errors)
    python3 tools/recordings.py convert DATA_DIR --out WORK_DIR [--after 2026-11-25T00:00-06:00]
                                        [--only TEXT] [--dry-run] [--db]

DATA_DIR is only read: files are opened read-only, archives are read in place
(zip members are streamed into the converter through a named pipe, tar
archives are streamed by tools/run_pipeline.sh), and nothing is written next
to them. Files still downloading (*.crdownload, *.part, *.tmp) or modified in
the last --settle-minutes are skipped and listed as "incomplete".

Conversion uses tools/run_pipeline.sh with --no-rank, so no collision-risk
ranking or scoring is run on these recordings: they are the unseen test for
verify/fresh_test.py. PostgreSQL loading is off unless --db.

Recognised by content, not just by name:
  adsb-beast     Mode-S Beast bytes (0x1A, type '1'/'2'/'3', 6-byte counter, signal, frame)
  radio-samples  raw receiver samples (IQ: .iq .cu8 .cs8 .cs16 .cf32 .sigmf-data, or .raw/.bin
                 that is not Beast). beast2parquet cannot read these: they need a demodulator
                 first (Group 19's or Group 09's); they are listed, not converted
  video          MP4/MOV (start and length from the file's own header), MKV, AVI
  other          anything else

Times: a recording's name starts with its local start time, either
20261119093600_... or 20261214T192114.916818175_..., read as US Central
(--utc-offset, default -6). For ADS-B, start, end and gaps in recordings.csv
come from the decoded messages themselves; gaps are silences of more than
--gap-s (default 60) seconds with no message at all.

recordings.csv has no coordinates: the receiver is named by the label in the
file name (rx1, rx2, ...), so the file can be shared without giving away the
lab's location. Keep it and the Parquet folders out of git all the same.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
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

INCOMPLETE_SUFFIXES = (".crdownload", ".part", ".partial", ".tmp", ".download")
IQ_SUFFIXES = (".iq", ".cu8", ".cs8", ".cs16", ".cf32", ".sigmf-data", ".raw", ".bin", ".dat")
VIDEO_SUFFIXES = (".mp4", ".mov", ".m4v", ".mkv", ".avi", ".mts")
TAR_SUFFIXES = (".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz")
NAME_TIME = re.compile(r"^(\d{4})(\d{2})(\d{2})T?(\d{2})(\d{2})(\d{2})(\.\d+)?")
RECEIVER = re.compile(r"(?i)(?:^|[_\-./ ])((?:rx|receiver|antenna|ant)[_-]?\d+)(?=$|[_\-./ ])")
BEAST_LEN = {0x31: 2, 0x32: 7, 0x33: 14}


# ---------------------------------------------------------------------------
# What a recording is
# ---------------------------------------------------------------------------

@dataclass
class Recording:
    source: str                    # path, or "archive.zip!member/path"
    kind: str                      # adsb-beast, radio-samples, video, other, incomplete
    size_bytes: int
    receiver: str = ""
    container: str = ""            # zip, tar or "" for a plain file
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
    notes: list[str] = field(default_factory=list)

    @property
    def member(self) -> str:
        return self.source.split("!", 1)[1] if "!" in self.source else ""

    @property
    def path(self) -> str:
        return self.source.split("!", 1)[0]


def name_time(name: str, utc_offset_h: float) -> dt.datetime | None:
    """Start time encoded at the beginning of a file name, as UTC."""
    m = NAME_TIME.match(os.path.basename(name))
    if not m:
        return None
    y, mo, d, h, mi, s = (int(g) for g in m.groups()[:6])
    frac = m.group(7) or ""
    try:
        t = dt.datetime(y, mo, d, h, mi, s)
    except ValueError:
        return None
    us = int((frac[1:] + "000000")[:6]) if frac else 0
    return (t + dt.timedelta(microseconds=us) - dt.timedelta(hours=utc_offset_h)).replace(tzinfo=dt.timezone.utc)


def receiver_label(*names: str) -> str:
    for n in names:
        m = RECEIVER.search(n)
        if m:
            return m.group(1).lower().replace("_", "").replace("-", "")
    return ""


def iso(t: dt.datetime | None) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")[:-4] + "Z" if t else ""


# ---------------------------------------------------------------------------
# Sniffing file contents
# ---------------------------------------------------------------------------

def looks_like_beast(head: bytes, need: int = 20) -> bool:
    """At least `need` consecutive well-formed Beast frames from the first sync."""
    i = head.find(b"\x1a")
    while i != -1 and i < len(head) - 2:
        if head[i + 1] in BEAST_LEN:
            n, j = 0, i
            while j < len(head) - 1 and head[j] == 0x1A and head[j + 1] in BEAST_LEN:
                want = 7 + BEAST_LEN[head[j + 1]]
                j += 2
                got = 0
                while j < len(head) and got < want:
                    if head[j] == 0x1A:
                        if j + 1 < len(head) and head[j + 1] == 0x1A:
                            j += 1
                        else:
                            break
                    got += 1
                    j += 1
                if got < want:
                    break
                n += 1
                if n >= need:
                    return True
            if j >= len(head) - 1 and n >= 3:
                return True  # a short file that is Beast all the way
        i = head.find(b"\x1a", i + 1)
    return False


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
    if low.endswith(IQ_SUFFIXES):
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
                out.append(scan_tar(p, a))
            else:
                out.append(scan_file(p, st.st_size, a))
    return out


def _with_name_time(r: Recording, a, *names: str) -> Recording:
    for n in names:
        t = name_time(n, a.utc_offset)
        if t:
            r.name_start_utc = iso(t)
            break
    r.receiver = receiver_label(*names)
    return r


def scan_file(p: str, size: int, a) -> Recording:
    with open(p, "rb") as f:
        head = f.read(65536)
    r = _with_name_time(Recording(p, sniff(head, p), size), a, os.path.basename(p))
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
            src = f"{p}!{info.filename}"
            with zf.open(info) as f:
                head = f.read(65536)
            r = _with_name_time(Recording(src, sniff(head, info.filename), info.file_size, container="zip"),
                                a, os.path.basename(info.filename), os.path.basename(p))
            r.receiver = receiver_label(info.filename, os.path.basename(p))
            if r.kind == "video" and head[4:8] == b"ftyp":
                if info.compress_type != zipfile.ZIP_STORED:
                    r.notes.append("video is compressed inside the zip: reading its header means "
                                   "decompressing it, so its times are left out; unzip it to get them")
                else:
                    with zf.open(info) as f:
                        video_times(r, *mp4_times(f, info.file_size))
            out.append(r)
    return out


def scan_tar(p: str, a) -> Recording:
    """A tar archive is taken as one recording: its first file (as with the
    professor's 20261119093600_beast_binary.tar.bz2). Listing further members
    would mean decompressing the whole archive."""
    size = os.path.getsize(p)
    try:
        with tarfile.open(p, mode="r|*") as tf:
            for m in tf:
                if m.isfile():
                    f = tf.extractfile(m)
                    head = f.read(65536) if f else b""
                    r = _with_name_time(Recording(p, sniff(head, m.name), size, container="tar"),
                                        a, os.path.basename(p), os.path.basename(m.name))
                    r.receiver = receiver_label(m.name, os.path.basename(p))
                    r.notes.append(f"first member {m.name}")
                    return r
    except (tarfile.TarError, OSError, EOFError) as e:
        return Recording(p, "other", size, container="tar", status=f"unreadable tar: {e}")
    return Recording(p, "other", size, container="tar", status="empty tar")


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

def out_name(r: Recording) -> str:
    base = os.path.basename(r.member or r.path)
    stem = re.sub(r"(\.tar)?\.[A-Za-z0-9]+$", "", base)
    if r.container == "zip":
        z = os.path.splitext(os.path.basename(r.path))[0]
        prefix = z if not NAME_TIME.match(stem) else ""
        stem = f"{prefix}__{stem}" if prefix else stem
    return re.sub(r"[^A-Za-z0-9._-]+", "_", stem)


def stream_member(zpath: str, member: str, fifo: str, err: list) -> None:
    try:
        with zipfile.ZipFile(zpath) as zf, zf.open(member) as src, open(fifo, "wb") as dst:
            shutil.copyfileobj(src, dst, 1 << 20)
    except BrokenPipeError:
        err.append("converter stopped reading")
    except Exception as e:  # reported in recordings.csv, the batch goes on
        err.append(f"{type(e).__name__}: {e}")


def convert_one(r: Recording, work: str, a) -> None:
    out = os.path.join(work, out_name(r))
    r.out_dir = out
    flags = ["--no-rank"] + ([] if a.db else ["--no-db"])
    env = dict(os.environ, UTC_OFFSET=str(a.utc_offset))
    log_path = out + ".log"
    if r.container == "zip":
        tmp = tempfile.mkdtemp(prefix="rec_")
        # the pipe carries the name the start time is read from
        tname = os.path.basename(r.member)
        if not NAME_TIME.match(tname):
            tname = os.path.splitext(os.path.basename(r.path))[0] + "_" + tname
        fifo = os.path.join(tmp, tname)
        os.mkfifo(fifo)
        err: list = []
        th = threading.Thread(target=stream_member, args=(r.path, r.member, fifo, err), daemon=True)
        th.start()
        cmd = [PIPELINE, fifo, out] + flags
    else:
        tmp, err, th = None, [], None
        cmd = [PIPELINE, r.path, out] + flags
    with open(log_path, "w") as log:
        rc = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, env=env).returncode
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
    r.n_messages = d["messages_written"]
    r.n_positions = s["positions"]["airborne"]["total"] - s["positions"]["airborne"]["unresolved"] \
        - s["positions"]["airborne"]["rejected"]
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
    r.start_utc, r.end_utc = iso(utc(first)), iso(utc(prev))
    r.duration_s = round((prev - first) / 1e9, 1)
    r.n_gaps = len(gaps)
    r.gaps_over_limit = "; ".join(f"{utc(x):%H:%M:%S}-{utc(y):%H:%M:%S}Z ({(y - x) / 1e9:.0f} s)" for x, y in gaps)
    if r.name_start_utc and s["start"]["source"] != "file_name":
        r.notes.append("start time not taken from the name")


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

COLUMNS = ["source", "kind", "container", "receiver", "size_bytes", "name_start_utc", "start_utc", "end_utc",
           "duration_s", "n_gaps", "gaps_over_limit", "n_messages", "n_aircraft", "n_positions", "errors",
           "status", "out_dir", "notes"]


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
        print(f"  {r.kind:<13} {r.size_bytes / 1e9:8.2f} GB  {when:<24} {r.receiver:<6} "
              f"{os.path.basename(r.member or r.path)}{extra}  {r.status}")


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
    s = sub.choices["scan"]
    s.add_argument("-o", "--csv", default=None)
    s = sub.choices["convert"]
    s.add_argument("--out", required=True, help="work folder for the Parquet output (not inside DATA_DIR)")
    s.add_argument("--after", default="2026-11-25T00:00-06:00",
                   help="convert ADS-B recordings starting at or after this time (default: after Nov 24, 2026)")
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
    after = dt.datetime.fromisoformat(a.after.replace("Z", "+00:00"))
    todo = []
    for r in rows:
        if r.kind != "adsb-beast" or r.status:
            continue
        if a.only and a.only not in r.source:
            r.status = "not selected (--only)"
            continue
        if not r.name_start_utc:
            r.status = "skipped: no start time in the name"
            continue
        if dt.datetime.fromisoformat(r.name_start_utc.replace("Z", "+00:00")) < after:
            r.status = f"skipped: starts before {a.after}"
            continue
        todo.append(r)
    for r in rows:
        if r.kind == "radio-samples" and not r.status:
            r.status = "not converted: raw radio samples need a demodulator first"
        elif r.kind == "video" and not r.status:
            r.status = "listed (video is not converted)"
    print(f"{len(todo)} ADS-B recording(s) to convert into {work}")
    for i, r in enumerate(todo, 1):
        print(f"[{i}/{len(todo)}] {os.path.basename(r.member or r.path)} ...", flush=True)
        if a.dry_run:
            r.status = "would convert"
            r.out_dir = os.path.join(work, out_name(r))
            continue
        t0 = time.time()
        convert_one(r, work, a)
        print(f"    {r.status} in {time.time() - t0:.0f} s"
              + (f": {r.n_messages:,} messages, {r.n_aircraft:,} aircraft, errors: {r.errors}" if r.n_messages is not None else ""))
    path = a.csv or os.path.join(work, "recordings.csv")
    write_csv(rows, path, data_dir)
    show(rows)
    print(f"-> {path}")
    return 0 if all(not r.status.startswith("failed") for r in todo) else 1


if __name__ == "__main__":
    sys.exit(main())
