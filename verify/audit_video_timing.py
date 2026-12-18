#!/usr/bin/env python3
"""Check a video against its frame CSV without modifying either input. See DETECTION.md."""

import argparse
from collections import Counter
import csv
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

import numpy as np

if __package__:
    from .detect_aircraft import utc
else:
    from detect_aircraft import utc


COLUMNS = ("serial", "ffmpeg_unix_ns", "ffplay_unix_ns")
CLOCK_UUID = b"HostFrameClock01".hex()


class ClockParseError(ValueError):
    """FFmpeg did not print a complete, valid embedded clock record."""


def read_csv(path):
    """Preserve row order, serial gaps and nanosecond precision for diagnosis."""
    with path.open(newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        if not set(COLUMNS[:2]).issubset(reader.fieldnames or []):
            raise ValueError("expected serial and ffmpeg_unix_ns in the frame CSV")
        fields = COLUMNS if COLUMNS[2] in reader.fieldnames else COLUMNS[:2]
        rows = []
        for row in reader:
            try:
                rows.append(tuple(int(row[k]) for k in fields))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"missing or invalid integer on CSV line {reader.line_num}") from exc
    if len(rows) < 2:
        raise ValueError("need at least two timestamp rows")
    return rows


def parse_frames(lines):
    """Read exact presentation ticks and optional Android clock records from FFmpeg showinfo."""
    pts, clocks = [], []
    base = None
    pending = False
    for line in lines:
        if "showinfo" not in line:
            continue
        if match := re.search(r"config in time_base:\s*(\d+)/(\d+)", line):
            num, den = map(int, match.groups())
            if not num or not den:
                raise ValueError("invalid video time base")
            base = num, den
        elif match := re.search(r"\bn:\s*(\d+)\s+pts:\s*(\S+)", line):
            if pending:
                raise ClockParseError(f"missing embedded clock payload at frame {len(pts)}")
            if base is None or int(match[1]) != len(pts):
                raise ValueError("incomplete FFmpeg frame sequence or missing time base")
            pts.append(int(match[2]) * base[0] * 1000 / base[1])
            clocks.append(None)
            pending = False
        elif "UUID=" in line:
            if pending:
                raise ClockParseError(f"missing embedded clock payload at frame {len(pts)}")
            pending = CLOCK_UUID in line.lower().replace("-", "")
        elif pending and "User Data=" in line:
            try:
                payload = bytes.fromhex(line.split("User Data=", 1)[1].strip())
            except ValueError as exc:
                raise ClockParseError(f"invalid embedded clock at frame {len(pts)}: {exc}") from exc
            if not clocks or not re.fullmatch(rb"\d+,\d+,\d+", payload):
                raise ClockParseError(f"invalid embedded HostFrameClock01 record at frame {len(pts)}")
            clocks[-1] = tuple(map(int, payload.split(b",")))
            pending = False
    if pending:
        raise ClockParseError(f"missing embedded clock payload at frame {len(pts)}")
    if len(pts) < 2:
        raise ValueError("FFmpeg did not provide enough frame presentation timestamps")
    return np.array(pts), clocks


def read_video(video, ffmpeg):
    # FFmpeg can interleave diagnostic text and showinfo's hex output on stderr.
    # Read again from frame one, never repair a timestamp or skip a damaged row.
    try:
        return _read_video_once(video, ffmpeg)
    except ClockParseError as exc:
        print(f"{exc}. Retrying the timing audit once.", flush=True)
        return _read_video_once(video, ffmpeg)


def _read_video_once(video, ffmpeg):
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-nostats", "-xerror", "-i", str(video),
           "-map", "0:v:0", "-vf", "showinfo=checksum=0", "-fps_mode", "passthrough", "-f", "null", "-"]
    with subprocess.Popen(cmd, stderr=subprocess.PIPE, text=True, errors="replace") as proc:
        try:
            result = parse_frames(proc.stderr)
            if proc.wait():
                raise ValueError(f"FFmpeg exited with code {proc.returncode}")
            return result
        finally:
            if proc.poll() is None:
                proc.kill()


def interval_stats(values, nominal, name, mark):
    dt = np.diff(values)
    for label, mask in (
        ("duplicate", dt == 0), ("backward", dt < 0),
        ("burst", (dt > 0) & (dt < 0.5 * nominal)), ("gap", dt > 1.5 * nominal),
    ):
        for j in np.flatnonzero(mask):
            mark(j + 1, f"{name}_{label}", label in ("duplicate", "backward"))
    return {
        "median_ms": round(float(np.median(dt)), 6),
        "p95_abs_deviation_from_nominal_ms": round(float(np.percentile(abs(dt - nominal), 95)), 6),
        "max_ms": round(float(dt.max()), 6),
        "max_ending_frame": int(dt.argmax()) + 2,
    }


def offset_stats(offset, pts):
    """Use median offsets in equal frame blocks to reduce sensitivity to buffering spikes."""
    result = {
        "median_ms": round(float(np.median(offset)), 6),
        "p95_absolute_ms": round(float(np.percentile(abs(offset), 95)), 6),
        "max_absolute_ms": round(float(np.max(abs(offset))), 6),
        "max_absolute_frame": int(np.argmax(abs(offset))) + 1,
        "trend_ms_per_minute": None,
    }
    if len(pts) >= 10 and pts[-1] - pts[0] >= 30_000:
        x, y = (np.array([np.median(block) for block in np.array_split(a, 10)]) for a in (pts, offset))
        slope = np.polyfit((x - x[0]) / 60000, y, 1)[0]
        result["trend_ms_per_minute"] = round(float(slope), 6)
    return result


def audit(rows, pts, clocks):
    flags = [[] for _ in range(max(len(rows), len(pts)))]
    errors = set()

    def mark(i, label, error=False):
        flags[i].append(label)
        if error:
            errors.add(label)

    positive = np.diff(pts)
    if not np.any(positive > 0):
        raise ValueError("video has no positive presentation intervals")
    nominal = float(np.median(positive[positive > 0]))
    serials = [r[0] for r in rows]
    for i, serial in enumerate(serials):
        previous = serials[i-1] if i else 0
        if serial != previous + 1:
            label = "gap" if serial > previous else "duplicate" if serial == previous else "backward"
            mark(i, f"serial_{label}", True)
    embedded = sum(c is not None for c in clocks)
    for i, clock in enumerate(clocks):
        if i >= len(rows):
            mark(i, "missing_csv_row", True)
        elif clock is not None and rows[i] != clock[:len(rows[i])]:
            mark(i, "embedded_mismatch", True)
        if embedded and clock is None:
            mark(i, "missing_embedded_clock")
    for i in range(len(pts), len(rows)):
        mark(i, "missing_video_frame", True)

    # Subtract integer epochs before converting to fractional milliseconds.
    host = np.array([(r[1] - rows[0][1]) / 1e6 for r in rows])
    streams = {"video": pts, "ffmpeg": host}
    if len(rows[0]) == 3:
        streams["ffplay"] = np.array([(r[2] - rows[0][2]) / 1e6 for r in rows])
    intervals = {k: interval_stats(v, nominal, k, mark) for k, v in streams.items()}
    offsets = {}
    if not errors:
        offsets["ffmpeg_elapsed_minus_video"] = host - (pts - pts[0])
        if "ffplay" in streams:
            offsets["ffplay_minus_ffmpeg"] = np.array([(r[2] - r[1]) / 1e6 for r in rows])
        for name, values in offsets.items():
            for i in np.flatnonzero(abs(values - np.median(values)) > nominal):
                mark(i, f"{name}_outlier")

    issues = []
    for i, labels in enumerate(flags):
        if not labels:
            continue
        entry = {"frame": i + 1, "flags": "|".join(labels)}
        if i < len(rows):
            entry.update(zip(COLUMNS, rows[i]))
        for name, values in streams.items():
            if 0 < i < len(values):
                entry[f"{name}_interval_ms"] = round(float(values[i] - values[i-1]), 6)
        for name, values in offsets.items():
            entry[f"{name}_ms"] = round(float(values[i]), 6)
        issues.append(entry)
    return {
        "status": "error" if errors else "review" if issues else "ok",
        "video_frames": len(pts), "csv_rows": len(rows), "embedded_records": embedded,
        "nominal_interval_ms": round(nominal, 6), "intervals": intervals,
        "offsets": {k: offset_stats(v, pts) for k, v in offsets.items()},
        "error_types": sorted(errors), "flagged_frames": len(issues),
        "flag_counts": dict(Counter(label for labels in flags for label in labels)),
    }, issues


def anchor_pts(rows, pts):
    """Align relative video time to the median CSV origin, keeping epoch math in integer ns."""
    if len(rows) != len(pts) or len(pts) < 2 or not np.all(np.isfinite(pts)):
        raise ValueError("expected one finite PTS per CSV row")
    elapsed = [round(float(ms - pts[0]) * 1_000_000) for ms in pts]
    if any(a >= b for a, b in zip(elapsed, elapsed[1:])):
        raise ValueError("video PTS must increase at nanosecond resolution")
    offsets = sorted(row[1] - delta for row, delta in zip(rows, elapsed))
    mid = len(offsets) // 2
    origin = (offsets[mid] + offsets[(len(offsets) - 1) // 2]) // 2
    aligned = [origin + delta for delta in elapsed]
    shifts = np.array([abs(stamp - row[1]) for stamp, row in zip(aligned, rows)]) / 1e6
    return aligned, {
        "method": "median_csv_minus_elapsed_pts",
        "first_utc": utc(origin),
        "median_abs_shift_ms": round(float(np.median(shifts)), 6),
        "p95_abs_shift_ms": round(float(np.percentile(shifts, 95)), 6),
        "max_abs_shift_ms": round(float(shifts.max()), 6),
        "max_abs_shift_frame": int(shifts.argmax()) + 1,
    }


def attach_tracks(report, issues, rows, detections, aligned=None):
    """Join the detector's exact UTC strings without rounding or nearest-time guesses."""
    frames = {utc(row[1]): i for i, row in enumerate(rows, 1)}
    affected = {issue["frame"]: issue for issue in issues}
    summaries = {}
    seen = set()
    exported = []
    with detections.open(newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        if not {"utc_time", "track_id"}.issubset(reader.fieldnames or []):
            raise ValueError("expected utc_time and track_id in the detections CSV")
        if aligned is not None:
            if not {"u", "v"}.issubset(reader.fieldnames) or {"csv_utc_time", "frame"} & set(reader.fieldnames):
                raise ValueError("PTS export requires original detector coordinates and timestamps")
            exported.append([*reader.fieldnames, "csv_utc_time", "frame"])
        for row in reader:
            frame = frames.get(row["utc_time"])
            name = row["track_id"]
            if not frame or not name or (name, frame) in seen:
                raise ValueError(f"unmatched timestamp, missing ID or duplicate on detections line {reader.line_num}")
            seen.add((name, frame))
            if aligned is not None:
                if None in row or None in row.values():
                    raise ValueError(f"invalid detection on line {reader.line_num}")
                if "observed" in row and row["observed"] not in ("True", "False"):
                    raise ValueError(f"invalid observed flag on line {reader.line_num}")
                original = row["utc_time"]
                row["utc_time"] = utc(aligned[frame-1])
                exported.append([*(row[k] for k in reader.fieldnames), original, frame])
            stats = summaries.setdefault(name, {"rows": 0, "flagged": 0, "ffmpeg_elapsed_outliers": 0})
            stats["rows"] += 1
            if frame in affected:
                issue = affected[frame]
                issue["track_ids"] = "|".join(filter(None, (issue.get("track_ids"), name)))
                stats["flagged"] += 1
                if "ffmpeg_elapsed_minus_video_outlier" in issue["flags"]:
                    stats["ffmpeg_elapsed_outliers"] += 1
    report["tracks"] = summaries
    return exported


def write_pts(path, exported):
    """Publish only complete exports after validating all joins."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
    try:
        with tmp.open("w", newline="", encoding="utf-8") as file:
            csv.writer(file).writerows(exported)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("--timestamps", type=Path, help="default: video basename with .csv")
    parser.add_argument("--detections", type=Path, help="optional detector CSV with exact frame timestamps")
    parser.add_argument("--export-pts", action="store_true",
                        help="also write detections_pts.csv with video PTS anchored to median CSV time")
    parser.add_argument("--output-dir", type=Path, help="default: video directory")
    parser.add_argument("--ffmpeg", default=os.environ.get("FFMPEG", "ffmpeg"))
    args = parser.parse_args()
    timestamps = args.timestamps or args.video.with_suffix(".csv")
    folder = args.output_dir or args.video.parent
    summary = folder / "timing_summary.json"
    details = folder / "timing_issues.csv"
    pts_output = folder / "detections_pts.csv"
    if args.export_pts and not args.detections:
        parser.error("--export-pts requires --detections")
    inputs = {p.resolve() for p in (args.video, timestamps, args.detections) if p}
    outputs = [summary, details] + ([pts_output] if args.export_pts else [])
    if any(p.is_symlink() or p.resolve() in inputs or
           (p.exists() and any(q.exists() and p.samefile(q) for q in inputs)) for p in outputs):
        parser.error("timing reports would overwrite an input")
    try:
        rows = read_csv(timestamps)
        pts, clocks = read_video(args.video, args.ffmpeg)
        report, issues = audit(rows, pts, clocks)
        exported = []
        if args.detections and not report["error_types"]:
            aligned = None
            if args.export_pts:
                aligned, report["pts_alignment"] = anchor_pts(rows, pts)
            exported = attach_tracks(report, issues, rows, args.detections, aligned)
        folder.mkdir(parents=True, exist_ok=True)
        fields = ["frame", "flags", "track_ids", *COLUMNS, "video_interval_ms", "ffmpeg_interval_ms",
                  "ffplay_interval_ms", "ffmpeg_elapsed_minus_video_ms", "ffplay_minus_ffmpeg_ms"]
        with details.open("w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=fields)
            writer.writeheader()
            writer.writerows(issues)
        if exported:
            write_pts(pts_output, exported)
            print(f"CSV-anchored video times in {pts_output}")
        summary.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"{report['status']}: {report['video_frames']} frames, {len(rows)} rows, {len(issues)} flagged frames")
    print(summary, details, sep="\n")
    return int(report["status"] == "error")


if __name__ == "__main__":
    raise SystemExit(main())
