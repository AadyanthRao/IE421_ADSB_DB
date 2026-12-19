"""Run the baseline daytime detector over a full recording with resumable windows."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import csv
from fractions import Fraction
import gzip
import json
import math
from pathlib import Path
import sys

import av
import cv2
import numpy as np
from scipy.spatial import cKDTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from camera.daytime_detect import candidates, detection_rows  # noqa: E402
from verify.detect_aircraft import moving  # noqa: E402

NANOSECONDS = 1_000_000_000
OVERLAP_S = 6
DETECTION_FIELDS = ("video_time_s", "u", "v", "track_id", "observed")
TRACK_FIELDS = ("track_id", "start_s", "end_s", "n_detections", "n_rows", "observed_fraction")


def source_info(video):
    with av.open(str(video)) as container:
        stream = container.streams.video[0]
        first = next(container.decode(stream))
        if stream.duration is None or first.pts is None:
            raise ValueError("video needs presentation timestamps and duration")
        duration = float(stream.duration * stream.time_base)
        return {"size": video.stat().st_size, "mtime_ns": video.stat().st_mtime_ns,
                "duration_s": duration, "frames": stream.frames, "width": first.width,
                "height": first.height, "first_pts": first.pts,
                "time_base": str(stream.time_base), "metadata": container.metadata}


def open_stream(container):
    stream = container.streams.video[0]
    stream.codec_context.thread_count = 2
    stream.thread_type = "AUTO"
    return stream


def background_sample(video, info, start, end, height):
    """Sample one decoded native sky image per second without a second full decode."""
    samples = []
    origin = info["first_pts"]
    with av.open(str(video)) as container:
        stream = open_stream(container)
        for second in range(math.ceil(start), math.ceil(end)):
            target = origin + math.ceil(Fraction(second) / stream.time_base)
            container.seek(target, stream=stream)
            for frame in container.decode(stream):
                if frame.pts is not None and frame.pts >= target:
                    elapsed = (frame.pts - origin) * stream.time_base
                    if elapsed < end:
                        samples.append(frame.to_ndarray(format="gray")[:height].copy())
                    break
    if not samples:
        raise ValueError(f"no background samples between {start} and {end}")
    return np.median(samples, axis=0).astype(np.uint8)


def decode_window(video, info, start, end, height, background, max_candidates):
    origin = info["first_pts"]
    with av.open(str(video)) as container:
        stream = open_stream(container)
        container.seek(origin + int(Fraction(start) / stream.time_base), stream=stream)
        for frame in container.decode(stream):
            if frame.pts is None:
                raise ValueError("missing frame PTS")
            elapsed = (frame.pts - origin) * stream.time_base
            if elapsed >= end:
                break
            if elapsed >= start:
                yield round(elapsed * NANOSECONDS), candidates(
                    frame.to_ndarray(format="gray"), background, height, max_candidates)


def atomic_json(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    temp.replace(path)


def spatial_link(points, fps, accepted_only=False):
    """Apply the night/day linker rules, indexing dense candidate sets spatially.

    Motion prediction, the exact radius check, assignment costs, tie ordering,
    and track expiry mirror ``verify.detect_aircraft.link``. The index avoids
    testing candidates outside each predicted radius on dense cloud frames.
    """
    tracks, active = [], []
    serial = 0
    fits = {}

    def retire(number, track):
        fits.pop(number, None)
        if not accepted_only or moving(track, fps):
            tracks.append((number, track))

    for i, lights in enumerate(points):
        remaining = []
        for number, track in active:
            if i - track[-1][0] <= 3.0 * fps:
                remaining.append((number, track))
            else:
                retire(number, track)
        active = remaining
        if not lights:
            continue
        predicted, radii = [], []
        for number, track in active:
            last, x, y, _ = track[-1]
            gap = i - last
            radius = 5 + 60 * min(gap / fps, 1.3)
            if gap == 1 and len(track) > 1:
                prev, a, b, _ = track[-min(len(track), 7)]
                x += (x - a) / (last - prev)
                y += (y - b) / (last - prev)
            elif gap > 1:
                if number not in fits:
                    recent = [p for p in track[-round(2 * fps):] if p[0] >= last - 2 * fps]
                    fits[number] = None
                    if last - recent[0][0] > 0.4 * fps:
                        frames, u, v, _ = np.array(recent).T
                        dt = frames - frames.mean()
                        rate = dt / (dt @ dt)
                        fits[number] = frames.mean(), u.mean(), v.mean(), rate @ u, rate @ v
                fit = fits[number]
                if fit is not None:
                    mean_frame, mean_u, mean_v, rate_u, rate_v = fit
                    x = mean_u + rate_u * (i - mean_frame)
                    y = mean_v + rate_v * (i - mean_frame)
                    radius = 7 + 10 * gap / fps
            predicted.append((x, y))
            radii.append(radius)
        options = []
        if active and len(lights) >= 32:
            tree = cKDTree(np.asarray(lights)[:, :2])
            neighbors = tree.query_ball_point(predicted, np.nextafter(radii, np.inf), return_sorted=False)
        else:
            neighbors = [range(len(lights))] * len(active)
        for k, ((_, track), (x, y), radius, nearby) in enumerate(zip(active, predicted, radii, neighbors)):
            gap = i - track[-1][0]
            for j in nearby:
                u, v, _ = lights[j]
                error = math.hypot(u - x, v - y)
                if error <= radius:
                    options.append((error + gap * 0.2 + (3 if len(track) < 4 else 0), k, j))
        used_tracks, used_lights = set(), set()
        for _, k, j in sorted(options):
            if k not in used_tracks and j not in used_lights:
                number, track = active[k]
                track.append((i, *lights[j]))
                fits.pop(number, None)
                used_tracks.add(k)
                used_lights.add(j)
        for j, light in enumerate(lights):
            if j not in used_lights:
                track = [(i, *light)]
                active.append((serial, track))
                serial += 1
    for number, track in active:
        retire(number, track)
    return [track for _, track in sorted(tracks)]


def cache_candidates(video, info, start, end, height, path, max_candidates):
    """Write a compressed checkpoint before linking so dense windows can resume cheaply."""
    time_path = path.with_suffix(".times.json")
    if path.exists() and time_path.exists():
        return json.loads(time_path.read_text(encoding="utf-8"))
    background = background_sample(video, info, start, end, height)
    temp = path.with_suffix(".tmp")
    times, rejected = [], []
    with gzip.open(temp, "wt", encoding="utf-8", compresslevel=1) as file:
        for ns, points in decode_window(video, info, start, end, height, background, max_candidates):
            times.append(ns)
            if points is None:
                rejected.append(ns)
                points = []
            file.write(json.dumps(points, separators=(",", ":")) + "\n")
    if len(times) < 2 or any(a >= b for a, b in zip(times, times[1:])):
        raise ValueError(f"invalid decoded timeline in {start}–{end}")
    temp.replace(path)
    data = {"times": times, "rejected": rejected}
    atomic_json(time_path, data)
    return data


def cached_points(path):
    with gzip.open(path, "rt", encoding="utf-8") as file:
        for line in file:
            yield [tuple(point) for point in json.loads(line)]


def process_window(video, info, index, core_start, core_end, height, directory, max_candidates):
    cv2.setNumThreads(1)
    path = directory / f"window_{index:04d}.json"
    if path.exists():
        return index
    start = max(0, core_start - OVERLAP_S)
    end = min(info["duration_s"] + 1, core_end + OVERLAP_S)
    cache = directory / f"candidates_{index:04d}.gz"
    cached = cache_candidates(video, info, start, end, height, cache, max_candidates)
    times, rejected = cached["times"], cached["rejected"]
    print(f"Window {index+1}: decoded {len(times)} frames, flagged {len(rejected)}, linking", flush=True)
    fps = (len(times) - 1) * NANOSECONDS / (times[-1] - times[0])
    tracks = spatial_link(cached_points(cache), fps, accepted_only=True)
    rows = detection_rows(tracks, times)
    grouped = {}
    for stamp, u, v, name, observed in rows:
        seconds, fraction = stamp.split(".")
        ns = int(seconds) * NANOSECONDS + int(fraction)
        grouped.setdefault(name, []).append([ns, u, v, observed])
    core_times = [ns for ns in times if core_start * NANOSECONDS <= ns < core_end * NANOSECONDS]
    core_rejected = [ns for ns in rejected if core_start * NANOSECONDS <= ns < core_end * NANOSECONDS]
    atomic_json(path, {"index": index, "start": core_start, "end": core_end,
                       "core_frames": len(core_times), "first": core_times[0] if core_times else None,
                       "last": core_times[-1] if core_times else None, "tracks": grouped,
                       "rejected": core_rejected})
    cache.unlink(missing_ok=True)
    cache.with_suffix(".times.json").unlink(missing_ok=True)
    return index


def match_overlapping(previous, current, limit_px=8):
    """Match local tracks one-to-one using coincident directly observed source frames."""
    choices = []
    old = {name: {r[0]: r[1:3] for r in rows if r[3]} for name, rows in previous.items()}
    new = {name: {r[0]: r[1:3] for r in rows if r[3]} for name, rows in current.items()}
    for a, first in old.items():
        for b, second in new.items():
            common = first.keys() & second.keys()
            if len(common) < 3:
                continue
            errors = [math.dist(first[t], second[t]) for t in common]
            median = float(np.median(errors))
            if median <= limit_px and np.percentile(errors, 90) <= 2 * limit_px:
                choices.append((median, -len(common), a, b))
    pairs, used = {}, set()
    for _, _, a, b in sorted(choices):
        if a not in used and b not in pairs:
            pairs[b] = a
            used.add(a)
    return pairs


def format_time(ns):
    seconds, fraction = divmod(ns, NANOSECONDS)
    return f"{seconds}.{fraction:09d}"


def stitch(directory, count):
    """Export core rows only, retaining identities across overlapping windows."""
    previous, identities = {}, {}
    tracks = {}
    total_frames, last = 0, None
    rejected = []
    for index in range(count):
        data = json.loads((directory / f"window_{index:04d}.json").read_text(encoding="utf-8"))
        if data["first"] is not None:
            if last is not None and data["first"] <= last:
                raise ValueError("overlapping or unordered core frames")
            last = data["last"]
        total_frames += data["core_frames"]
        rejected.extend(data.get("rejected", []))
        current = data["tracks"]
        matched = match_overlapping(previous, current)
        next_ids = {}
        for local, rows in current.items():
            core = [row for row in rows if data["start"] * NANOSECONDS <= row[0] < data["end"] * NANOSECONDS]
            global_id = identities.get(matched.get(local))
            if global_id is None and core:
                global_id = f"T{len(tracks) + 1}"
                tracks[global_id] = []
            if global_id is not None:
                tracks[global_id].extend(core)
                next_ids[local] = global_id
        previous, identities = current, next_ids
    with (directory / "detections.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(DETECTION_FIELDS)
        rows = [(ns, u, v, name, observed) for name, detections in tracks.items()
                for ns, u, v, observed in detections]
        writer.writerows((format_time(ns), u, v, name, observed) for ns, u, v, name, observed in sorted(rows))
    with (directory / "tracks.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(TRACK_FIELDS)
        for name, detections in tracks.items():
            observed = sum(row[3] for row in detections)
            writer.writerow((name, format_time(detections[0][0]), format_time(detections[-1][0]),
                             observed, len(detections), round(observed / len(detections), 4)))
    with (directory / "flagged_frames.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(("video_time_s", "reason"))
        writer.writerows((format_time(ns), "excessive candidate components") for ns in rejected)
    return {"decoded_frames": total_frames, "tracks": len(tracks), "rows": len(rows),
            "observed_rows": sum(row[4] for row in rows), "flagged_frames": len(rejected)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("--sky-height", type=int, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--chunk-seconds", type=int, default=120)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--max-frame-candidates", type=int, default=300,
                        help="flag frames with more candidates as unreliable; 0 disables the quality gate")
    parser.add_argument("--end", type=float, help="optional end time for a short pipeline check")
    args = parser.parse_args()
    if args.chunk_seconds < 20 or args.workers < 1 or args.sky_height < 1 or args.max_frame_candidates < 0:
        parser.error("invalid chunk size, worker count or sky height")
    info = source_info(args.video)
    if args.sky_height > info["height"]:
        parser.error("sky ROI exceeds frame height")
    end = info["duration_s"] + 1 if args.end is None else min(args.end, info["duration_s"] + 1)
    if end <= 0:
        parser.error("end time must be positive")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    manifest = {"source": info, "sky_height": args.sky_height, "chunk_seconds": args.chunk_seconds,
                "overlap_seconds": OVERLAP_S, "end": end, "detector": "baseline-v1-quality-gate",
                "max_frame_candidates": args.max_frame_candidates}
    manifest_path = args.output_dir / "manifest.json"
    if manifest_path.exists():
        if json.loads(manifest_path.read_text(encoding="utf-8")) != manifest:
            parser.error("checkpoint settings differ; choose a new output directory")
    else:
        atomic_json(manifest_path, manifest)
    count = math.ceil(end / args.chunk_seconds)
    complete = sum((args.output_dir / f"window_{i:04d}.json").exists() for i in range(count))
    print(f"{count} windows; {complete} already completed; source duration {info['duration_s']:.3f}s", flush=True)
    with ProcessPoolExecutor(max_workers=args.workers) as executor:
        tasks = [executor.submit(process_window, args.video, info, i, i * args.chunk_seconds,
                                 min(end, (i + 1) * args.chunk_seconds), args.sky_height, args.output_dir,
                                 args.max_frame_candidates or None)
                 for i in range(count) if not (args.output_dir / f"window_{i:04d}.json").exists()]
        for future in as_completed(tasks):
            index = future.result()
            complete += 1
            print(f"Completed window {index + 1}/{count} ({complete} total)", flush=True)
    summary = stitch(args.output_dir, count)
    if args.end is None and info["frames"] and summary["decoded_frames"] != info["frames"]:
        raise ValueError(f"decoded {summary['decoded_frames']} frames, expected {info['frames']}")
    atomic_json(args.output_dir / "summary.json", summary)
    print(summary, flush=True)


if __name__ == "__main__":
    main()
