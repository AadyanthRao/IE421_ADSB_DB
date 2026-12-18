#!/usr/bin/env python3
"""Process a directory of fixed-camera 4K night clips, one recording at a time."""

import argparse
import csv
import hashlib
from html import escape
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.parse import quote

if __package__:
    from . import audit_video_timing, detect_aircraft, video_report
else:
    import audit_video_timing
    import detect_aircraft
    import video_report


HERE = Path(__file__).resolve().parent
BASE_FILES = ("detections.csv", "detections_pts.csv", "track_quality.csv", "timing_summary.json", "timing_issues.csv",
              "video_quality.html", "video_quality.json")
GENERATED = {"annotated.mp4", "annotated_preview.mp4"}
FIELDS = ("recording", "status", "frames", "tracks", "observed", "interpolated",
          "timing", "active_outliers", "report", "error")


def discover(source, output):
    """Collect MP4s without walking previous results or following directory links."""
    def fail(error):
        raise error

    for parent, dirs, names in os.walk(source, onerror=fail):
        directory = Path(parent)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (directory / d).is_symlink()
                         and not (directory / d).is_junction() and directory / d != output
                         and not (directory / d / ".ie421-batch").is_file())
        for name in sorted(names):
            path = directory / name
            if (path.suffix.lower() == ".mp4" and name.lower() not in GENERATED
                    and not name.startswith(".") and not path.is_symlink()):
                yield path


def timestamps_for(video):
    expected = video.with_suffix(".csv")
    if not expected.is_file():
        raise ValueError(f"missing timestamp file {expected.name}")
    if expected.is_symlink():
        raise ValueError("timestamp file is a symbolic link")
    audit_video_timing.read_csv(expected)
    detect_aircraft.read_times(expected)
    return expected


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def identity(video, stamps, relative, ffmpeg, encoder):
    # Avoid reading multi-GB videos just to resume. Hash the small frame CSV and pipeline code.
    stat = video.stat()
    code = ["batch_video.py", "detect_aircraft.py", "audit_video_timing.py", "video_report.py", "video_report.html"]
    if encoder:
        code.append("annotate_video.py")
    return {
        "recording": relative, "location": hashlib.sha256(os.fsencode(video)).hexdigest(),
        "bytes": stat.st_size, "modified_ns": stat.st_mtime_ns,
        "timestamps": digest(stamps), "ffmpeg": ffmpeg, "encoder": encoder,
        "code": {name: digest(HERE / name) for name in code},
    }


def artifacts(folder, encoder):
    files = {name: digest(folder / name) for name in BASE_FILES}
    if encoder:
        stat = (folder / "annotated.mp4").stat()
        files["annotated.mp4"] = [stat.st_size, stat.st_mtime_ns]
    return files


def result_folder(root, stem, key, force):
    """Never replace an earlier or incomplete run. Only reuse verified results."""
    token = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:12]
    prefix = f"{stem[:48]}-{token}"
    index = 0
    hit = None
    while True:
        folder = root / (prefix if not index else f"{prefix}-{index}")
        if not folder.exists() and not folder.is_symlink():
            return (hit, True) if hit else (folder, False)
        index += 1
        if force or not folder.is_dir() or folder.is_symlink() or folder.is_junction():
            continue
        try:
            done = json.loads((folder / "complete.json").read_text(encoding="utf-8"))
            if done["source"] == key and done["outputs"] == artifacts(folder, key["encoder"]):
                hit = folder
        except (OSError, ValueError, TypeError, KeyError):
            continue


def run_step(script, args):
    cmd = [sys.executable, "-u", str(HERE / script), *map(str, args)]
    result = subprocess.run(cmd, stderr=subprocess.PIPE, text=True, errors="replace")
    if result.returncode:
        detail = result.stderr.strip() or f"exit code {result.returncode}"
        raise ValueError(f"{script}: {detail[-1200:]}")


def process(video, stamps, folder, ffmpeg, encoder):
    """Run the same commands used for a single clip, keeping track IDs local to that clip."""
    common = [video, "--timestamps", stamps, "--ffmpeg", ffmpeg]
    detections = folder / "detections.csv"
    render = ["--annotated-video", folder / "annotated.mp4", "--encoder", encoder] if encoder else []
    run_step("detect_aircraft.py", [*common, "-o", detections, *render])
    try:
        run_step("audit_video_timing.py", [*common, "--output-dir", folder, "--detections", detections, "--export-pts"])
    except ValueError as exc:
        summary = folder / "timing_summary.json"
        if summary.is_file():
            errors = json.loads(summary.read_text(encoding="utf-8"))["error_types"]
            raise ValueError(f"timing audit failed: {', '.join(errors)} ({folder.name})") from exc
        raise
    report = video_report.build(stamps, folder)
    video_report.write_reports(report, folder)


def publish(path, content):
    """Keep the previous complete index if a write fails."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
    try:
        tmp.write_text(content, encoding="utf-8", newline="")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def write_index(output, rows):
    table = io.StringIO()
    writer = csv.DictWriter(table, fieldnames=FIELDS)
    writer.writeheader()
    html = []
    for row in rows:
        # Avoid spreadsheet formulas in filenames or diagnostic messages.
        safe = dict(row)
        if safe.get("report"):
            safe["report"] = "./" + safe["report"]
        for key in ("recording", "error"):
            if safe.get(key, "").lstrip().startswith(("=", "+", "-", "@")):
                safe[key] = "'" + safe[key]
        writer.writerow(safe)
        name = escape(row["recording"])
        if row.get("report"):
            name = f'<a href="{quote(row["report"])}">{name}</a>'
        detail = escape(row.get("error", ""))
        cells = "".join(f"<td>{escape(str(row.get(k, '—')))}</td>" for k in FIELDS[1:-2])
        html.append(f"<tr><td>{name}</td>{cells}<td>{detail}</td></tr>")
    failed = sum(r["status"] == "failed" for r in rows)
    page = f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>IE421 · Recording review</title>
<style>body{{font:15px/1.5 system-ui;margin:4%;color:#152d42}}table{{border-collapse:collapse;width:100%}}
th,td{{padding:12px;border-bottom:1px solid #dae4e9;text-align:right}}th{{background:#102b40;color:white}}
td:first-child,td:last-child,th:first-child{{text-align:left;overflow-wrap:anywhere}}
a{{color:#00695c}}td:last-child{{color:#a53232}}div{{overflow:auto}}</style>
<h1>Night recording review</h1><p>{len(rows)} recordings · {failed} failed · <a href="batch_summary.csv">CSV summary</a></p>
<p>Select a recording for its quality report. Track IDs restart in each video.
Outliers count frames with active tracks and unusual elapsed FFmpeg timing.</p>
<div><table><thead><tr><th>Recording</th><th>Run</th><th>Frames</th><th>Tracks</th><th>Observed</th>
<th>Interpolated</th><th>Timing</th><th>Outliers</th><th>Error</th></tr></thead>
<tbody>{''.join(html)}</tbody></table></div></html>"""
    publish(output / "batch_summary.csv", table.getvalue())
    publish(output / "index.html", page)


def batch(source, output, ffmpeg, encoder=None, *, dry_run=False, force=False):
    source, output = source.resolve(), output.resolve()
    if not source.is_dir() or source == output or output in source.parents:
        raise ValueError("use an existing input directory and a separate output directory outside its ancestors")
    videos = list(discover(source, output))
    if not videos:
        raise ValueError("no source MP4 recordings found")
    if output.exists() and any(output.iterdir()) and not (output / ".ie421-batch").is_file():
        raise ValueError("choose an empty or existing IE421 batch output folder")
    if not dry_run:
        output.mkdir(parents=True, exist_ok=True)
        (output / ".ie421-batch").touch(exist_ok=True)

    rows = []
    for i, video in enumerate(videos, 1):
        relative = video.relative_to(source).as_posix()
        print(f"[{i}/{len(videos)}] {relative}", flush=True)
        row = {"recording": relative}
        try:
            stamps = timestamps_for(video)
            key = identity(video, stamps, relative, ffmpeg, encoder)
            folder, cached = result_folder(output, video.stem, key, force)
            if dry_run:
                row["status"] = "cached" if cached else "ready"
            else:
                if not cached:
                    folder.mkdir()
                    process(video, stamps, folder, ffmpeg, encoder)
                    if key != identity(video, stamps, relative, ffmpeg, encoder):
                        raise ValueError("source or processing code changed during run, retry this recording")
                    state = {"source": key, "outputs": artifacts(folder, encoder)}
                    publish(folder / "complete.json", json.dumps(state, indent=2))
                report = json.loads((folder / "video_quality.json").read_text(encoding="utf-8"))
                row.update(status="cached" if cached else "processed", frames=report["frame_count"],
                           tracks=len(report["tracks"]), observed=report["observed"],
                           interpolated=report["interpolated"], timing=report["timing"]["status"],
                           active_outliers=report["timing"]["active_outliers"],
                           report=(folder / "video_quality.html").relative_to(output).as_posix())
        except (OSError, ValueError, KeyError, TypeError, OverflowError, csv.Error) as exc:
            row.update(status="failed", error=str(exc))
        rows.append(row)
        print(row["status"], row.get("error", ""), flush=True)
        if not dry_run:
            write_index(output, rows)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("-o", "--output-dir", type=Path, required=True)
    parser.add_argument("--ffmpeg", default=os.environ.get("FFMPEG", "ffmpeg"))
    parser.add_argument("--annotate", action="store_true", help="also render each annotated.mp4")
    parser.add_argument("--encoder", default="libx264")
    parser.add_argument("--dry-run", action="store_true", help="check pairs and cache without writing or decoding")
    parser.add_argument("--force", action="store_true", help="create a fresh run even if cached")
    args = parser.parse_args()
    try:
        rows = batch(args.source, args.output_dir, args.ffmpeg, args.encoder if args.annotate else None,
                     dry_run=args.dry_run, force=args.force)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if not args.dry_run:
        print(args.output_dir / "index.html")
    return int(any(row["status"] == "failed" for row in rows))


if __name__ == "__main__":
    raise SystemExit(main())
