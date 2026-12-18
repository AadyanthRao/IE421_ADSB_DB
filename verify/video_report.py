#!/usr/bin/env python3
"""Build an offline HTML review and JSON summary from one recording's existing outputs."""

import argparse
from collections import Counter, defaultdict
import csv
import json
import math
from pathlib import Path
from statistics import median

if __package__:
    from . import detect_aircraft, score_detections
else:
    import detect_aircraft
    import score_detections


OUTLIER = "ffmpeg_elapsed_minus_video_outlier"


def csv_rows(path, required):
    with path.open(newline="", encoding="utf-8-sig") as source:
        reader = csv.DictReader(source)
        missing = set(required) - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"{path.name} missing columns: {', '.join(sorted(missing))}")
        yield from reader


def read_candidates(folder, times):
    indices = {detect_aircraft.utc(t): i for i, t in enumerate(times, 1)}
    frames = defaultdict(set)
    sightings = Counter()
    for row in csv_rows(folder / "detections.csv", ["utc_time", "track_id", "u", "v"]):
        name = row["track_id"]
        index = indices.get(row["utc_time"])
        if not name or not index or index in frames[name]:
            raise ValueError("invalid ID, duplicate detection or time outside the frame CSV")
        if not (0 <= float(row["u"]) < 3840 and 0 <= float(row["v"]) < 2160):
            raise ValueError(f"invalid 4K coordinates for {name}")
        frames[name].add(index)
        if "observed" in row:
            if row["observed"] not in ("True", "False"):
                raise ValueError(f"invalid observed flag for {name}")
            sightings[name] += int(row["observed"] == "True")

    tracks = {}
    fields = ["track_id", "observed_frames", "interpolated_frames", "confidence_score", "quality", "max_gap_s"]
    for row in csv_rows(folder / "track_quality.csv", fields):
        name = row["track_id"]
        if name in tracks or name not in frames:
            raise ValueError(f"duplicate or unknown quality track {name}")
        first, last = min(frames[name]), max(frames[name])
        observed, estimated = int(row["observed_frames"]), int(row["interpolated_frames"])
        if name in sightings and sightings[name] != observed:
            raise ValueError(f"observed flags disagree with track quality for {name}")
        if (observed < 1 or estimated < 0 or observed + estimated != len(frames[name])
                or last - first + 1 != len(frames[name])):
            raise ValueError(f"inconsistent coverage for {name}")
        score, gap = float(row["confidence_score"]), float(row["max_gap_s"])
        if not 0 <= score <= 100 or row["quality"] not in ("low", "medium", "high") or not math.isfinite(gap) or gap < 0:
            raise ValueError(f"invalid score, quality or gap for {name}")
        tracks[name] = {
            "id": name, "first": first, "last": last, "score": score, "quality": row["quality"],
            "observed": observed, "interpolated": estimated, "max_gap_s": gap,
        }
    if tracks.keys() != frames.keys():
        raise ValueError("missing track quality rows")
    return tracks, frames


def timing_report(folder, times, frames, tracks):
    summary, details = folder / "timing_summary.json", folder / "timing_issues.csv"
    if not summary.exists() and not details.exists():
        return None
    if not summary.is_file() or not details.is_file():
        raise ValueError("incomplete timing audit, supply both timing files or neither")
    audit = json.loads(summary.read_text(encoding="utf-8"))
    if audit["status"] == "error":
        return {"status": "error", "errors": audit["error_types"]}
    if audit["video_frames"] != len(times) or audit["csv_rows"] != len(times):
        raise ValueError("timing audit frame count differs from timestamp CSV")

    flagged, outliers, counts = set(), set(), Counter()
    for row in csv_rows(details, ["frame", "ffmpeg_unix_ns", "flags"]):
        i = int(row["frame"])
        if i in flagged or not 1 <= i <= len(times) or int(row["ffmpeg_unix_ns"]) != times[i-1]:
            raise ValueError("duplicate or misaligned timing issue")
        flagged.add(i)
        labels = row["flags"].split("|")
        counts.update(labels)
        if OUTLIER in labels:
            outliers.add(i)
    if len(flagged) != audit["flagged_frames"] or dict(counts) != audit["flag_counts"]:
        raise ValueError("timing issue counts differ from timing summary")

    active = set()
    for name, indices in frames.items():
        active.update(indices)
        tracks[name].update(flagged=len(indices & flagged), outliers=len(indices & outliers))
        if "tracks" in audit:
            old = audit["tracks"].get(name)
            if not old or (old["rows"], old["flagged"], old["ffmpeg_elapsed_outliers"]) != (
                    len(indices), tracks[name]["flagged"], tracks[name]["outliers"]):
                raise ValueError("timing audit used different detections")
    if "tracks" in audit and audit["tracks"].keys() != frames.keys():
        raise ValueError("timing audit track IDs differ from detections")

    # Count each frame once even when two tracks overlap. Split runs at ID changes.
    runs = []
    for i in sorted(outliers):
        names = sorted(name for name, indices in frames.items() if i in indices)
        if runs and runs[-1]["last"] == i - 1 and runs[-1]["tracks"] == names:
            runs[-1]["last"] = i
        else:
            runs.append({"first": i, "last": i, "tracks": names, "utc": detect_aircraft.utc(times[i-1])})
    return {
        "status": audit["status"], "flagged": len(flagged), "active_flagged": len(active & flagged),
        "outliers": len(outliers), "active_outliers": len(active & outliers), "runs": runs,
        "embedded_records": audit["embedded_records"], "nominal_ms": audit["nominal_interval_ms"],
        "max_interval_ms": audit["intervals"]["ffmpeg"]["max_ms"],
        "max_interval_frame": audit["intervals"]["ffmpeg"]["max_ending_frame"],
        "trend_ms_per_min": audit["offsets"]["ffmpeg_elapsed_minus_video"]["trend_ms_per_minute"],
        "pts_alignment": audit.get("pts_alignment") if (folder / "detections_pts.csv").is_file() else None,
    }


def compare(reference, predicted):
    if reference.samefile(predicted):
        raise ValueError("choose an independent reference, not the predictions file")
    truth, candidates = map(score_detections.read_tracks, (reference, predicted))
    if not truth:
        raise ValueError("empty reference")
    matches = score_detections.compare(truth, candidates)
    errors = [e for _, values in matches.values() for e in values]
    return {
        "found": len(matches), "total": len(truth), "unmatched": sorted(candidates.keys() - matches.keys()),
        "missed": sorted(truth.keys() - {ref for ref, _ in matches.values()}),
        "median_error_px": round(median(errors), 2) if errors else None,
        "matches": {name: ref for name, (ref, _) in matches.items()},
    }


def build(timestamps, folder, reference=None):
    times = detect_aircraft.read_times(timestamps)
    tracks, frames = read_candidates(folder, times)
    timing = timing_report(folder, times, frames, tracks)
    return {
        "source": timestamps.name, "start": detect_aircraft.utc(times[0]), "end": detect_aircraft.utc(times[-1]),
        "frame_count": len(times), "active_frames": len(set().union(*frames.values())),
        "observed": sum(t["observed"] for t in tracks.values()),
        "interpolated": sum(t["interpolated"] for t in tracks.values()),
        "tracks": sorted(tracks.values(), key=lambda t: t["score"]),
        "timing": timing, "reference": compare(reference, folder / "detections.csv") if reference else None,
        "video": (folder / "annotated.mp4").is_file(), "preview": (folder / "annotated_preview.mp4").is_file(),
    }


def write_reports(report, folder):
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    payload = json.dumps(report, indent=2, allow_nan=False)
    # Prevent file names and track IDs from closing the data element.
    html = template.replace("__REPORT_JSON__", payload.replace("<", r"\u003c"))
    (folder / "video_quality.json").write_text(payload + "\n", encoding="utf-8")
    (folder / "video_quality.html").write_text(html, encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("timestamps", type=Path, help="original frame CSV")
    parser.add_argument("--results-dir", type=Path, help="default: directory of the frame CSV")
    parser.add_argument("--reference", type=Path, help="optional independent detections CSV")
    args = parser.parse_args()
    folder = args.results_dir or args.timestamps.parent
    outputs = [folder / name for name in ("video_quality.json", "video_quality.html")]
    inputs = [args.timestamps, args.reference, *folder.glob("*.csv"), folder / "timing_summary.json"]
    if any(path.is_symlink() or any(p and path.exists() and p.exists() and path.samefile(p) for p in inputs)
           for path in outputs):
        parser.error("report path would overwrite an input or symbolic link")
    try:
        report = build(args.timestamps, folder, args.reference)
        write_reports(report, folder)
    except (ValueError, OSError, KeyError, TypeError, OverflowError) as exc:
        parser.error(str(exc))
    print(f"{len(report['tracks'])} tracks, {report['frame_count']} frames")
    print(*outputs, sep="\n")


if __name__ == "__main__":
    main()
