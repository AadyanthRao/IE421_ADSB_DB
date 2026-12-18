#!/usr/bin/env python3
"""Detect moving aircraft lights in fixed 3840x2160 night video. See DETECTION.md."""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import math
import os
from pathlib import Path
import subprocess

import numpy as np


def read_times(path):
    """Frame serials are one-based. Keep all nine fractional digits."""
    times = []
    with open(path, newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        if not {"serial", "ffmpeg_unix_ns"}.issubset(reader.fieldnames or []):
            raise ValueError("expected serial and ffmpeg_unix_ns in the frame CSV")
        for serial, row in enumerate(reader, 1):
            if int(row["serial"]) != serial:
                raise ValueError(f"missing or out-of-order frame serial {serial}")
            ns = int(row["ffmpeg_unix_ns"])
            if times and ns <= times[-1]:
                raise ValueError(f"non-increasing timestamp at frame {serial}")
            times.append(ns)
    if len(times) < 2:
        raise ValueError("need at least two timestamped frames")
    return times


def utc(ns):
    seconds, fraction = divmod(ns, 1_000_000_000)
    date = datetime.fromtimestamp(seconds, timezone.utc)
    return f"{date:%Y-%m-%dT%H:%M:%S}.{fraction:09d}Z"


def frames(video, ffmpeg):
    """Stream half-resolution luma with one PGM header per frame, no resampling in time."""
    cmd = [ffmpeg, "-nostdin", "-loglevel", "error", "-xerror", "-i", str(video),
           "-map", "0:v:0", "-vf", "extractplanes=y,scale=iw/2:ih/2:flags=area",
           "-fps_mode", "passthrough", "-enc_time_base", "1:1000000",
           "-c:v", "pgm", "-pix_fmt", "gray", "-f", "image2pipe", "-"]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc:
        try:
            while header := proc.stdout.readline():
                size = proc.stdout.readline().split()
                if header.strip() != b"P5" or size != [b"1920", b"1080"] or proc.stdout.readline().strip() != b"255":
                    raise ValueError("expected 3840x2160 video decoded to half-size 8-bit gray")
                data = proc.stdout.read(1920 * 1080)
                if len(data) != 1920 * 1080:
                    raise ValueError("truncated frame from FFmpeg")
                yield np.frombuffer(data, dtype=np.uint8).reshape(1080, 1920)
            if proc.wait():
                raise ValueError(f"FFmpeg exited with code {proc.returncode}")
        finally:
            if proc.poll() is None:
                proc.kill()


def horizon(image):
    """Estimate the top of sustained city texture, smoothing over isolated lights."""
    h, w = image.shape
    cells = image.reshape(h // 8, 8, w // 32, 32)
    textured = cells.std(axis=(1, 3)) > 13
    dense = textured[:-2].astype(int) + textured[1:-1] + textured[2:] >= 2
    levels = np.arange(len(dense))[:, None] * 8
    edge = np.where(dense & (levels > h * 0.22), levels, h).min(axis=0)
    windows = np.lib.stride_tricks.sliding_window_view(np.pad(edge, 2, mode="reflect"), 5)
    return np.median(windows, axis=1).astype(int).repeat(32)


def peaks(frame, edge, threshold=8):
    """Find lights brighter than the surroundings in all four directions."""
    top = frame.shape[0] // 20  # avoid camera overlays
    radius = 7
    # The texture boundary is uncertain by about two tiles. In that band
    # admit only strong lights, then check their persistence across the clip.
    margin = 14
    im = frame[top-radius:int(edge.max())+margin+radius].astype(np.int16)
    mid = slice(radius, -radius)
    surround = np.maximum(im[:-2*radius, mid], im[2*radius:, mid])
    np.maximum(surround, im[mid, :-2*radius], out=surround)
    np.maximum(surround, im[mid, 2*radius:], out=surround)
    score = im[mid, mid] - surround
    y, x = np.divmod(np.flatnonzero(score >= threshold), score.shape[1])
    depth = y + top - edge[x + radius]
    keep = (depth < 0) | ((depth < margin) & (score[y, x] >= 35))
    y, x = y[keep], x[keep]
    found = []
    taken = np.zeros(frame.shape, dtype=bool)
    for i in np.argsort(-score[y, x]):
        u, v = int(x[i]) + radius, int(y[i]) + top
        if taken[v, u]:
            continue
        patch = frame[v-4:v+5, u-4:u+5].astype(float)
        weights = np.maximum(patch - np.median(patch), 0)
        total = weights.sum()
        if total < threshold:
            continue
        dx, dy = (weights.sum(axis=k) @ np.arange(-4, 5) / total for k in (0, 1))
        found.append((float(u + dx), float(v + dy), int(score[y[i], x[i]])))
        taken[max(0, v-8):v+9, max(0, u-8):u+9] = True
    return found


def extract(images, count):
    points = []
    for i, frame in enumerate(images):
        if i == 0:
            edge = horizon(frame)
        points.append(peaks(frame, edge))
    if len(points) != count:
        raise ValueError(f"decoded {len(points)} frames but found {count} timestamps")
    return points


def remove_fixed(points, fps):
    """Count distinct seconds in which each 5x5 neighborhood contains a light."""
    counts = np.zeros((1080, 1920), np.int32)
    last = np.full_like(counts, -1)
    step = max(1, round(fps))
    for i, lights in enumerate(points):
        for x, y, _ in lights:
            u, v = round(x), round(y)
            window = np.s_[v-2:v+3, u-2:u+3]
            counts[window] += last[window] != i // step
            last[window] = i // step
    seconds = len(points) / step
    # For short clips the five-second allowance could otherwise admit
    # every static city light. Cap it at 60% of the recording.
    limit = min(0.60 * seconds, max(0.15 * seconds, 5))
    return [[(x, y, s) for x, y, s in lights if counts[round(y), round(x)] <= limit] for lights in points]


def link(points, fps):
    """Assign each light to at most one track, extrapolating short-term motion."""
    tracks = []
    active = []
    for i, lights in enumerate(points):
        active = [t for t in active if i - t[-1][0] <= 3.0 * fps]
        if not lights:
            continue
        options = []
        for k, track in enumerate(active):
            last, x, y, _ = track[-1]
            gap = i - last
            radius = 5 + 60 * min(gap / fps, 1.3)
            if gap == 1 and len(track) > 1:
                prev, a, b, _ = track[-min(len(track), 7)]
                x += (x - a) / (last - prev)
                y += (y - b) / (last - prev)
            elif gap > 1:
                # Fit over a window of frames (multiple flashes for a strobe).
                recent = [p for p in track[-round(2 * fps):] if p[0] >= last - 2 * fps]
                if last - recent[0][0] > 0.4 * fps:
                    frames, u, v, _ = np.array(recent).T
                    dt = frames - frames.mean()
                    rate = dt / (dt @ dt)
                    x = u.mean() + (rate @ u) * (i - frames.mean())
                    y = v.mean() + (rate @ v) * (i - frames.mean())
                    radius = 7 + 10 * gap / fps
            for j, (u, v, _) in enumerate(lights):
                error = math.hypot(u - x, v - y)
                if error <= radius:
                    options.append((error + gap * 0.2 + (3 if len(track) < 4 else 0), k, j))
        used_tracks, used_lights = set(), set()
        for _, k, j in sorted(options):
            if k not in used_tracks and j not in used_lights:
                active[k].append((i, *lights[j]))
                used_tracks.add(k)
                used_lights.add(j)
        for j, light in enumerate(lights):
            if j not in used_lights:
                track = [(i, *light)]
                tracks.append(track)
                active.append(track)
    return tracks


def coherent_motion(frames, xy, fps, extent):
    """Check actual sightings for repeated oscillation and switches between fixed lights."""
    # Median positions in occupied half-seconds suppress centroid jitter.
    # A turn can double back, but repeated sweeps cover the same ground many times.
    bins = np.floor((frames - frames[0]) * 2 / fps)
    chunks = np.split(xy, np.flatnonzero(np.diff(bins)) + 1)
    centers = np.array([np.median(chunk, axis=0) for chunk in chunks])
    distances = np.linalg.norm(np.diff(centers, axis=0), axis=1)
    if np.maximum(distances - 1, 0).sum() > 4 * extent:
        return False

    # Interpolating a dark gap can make a switch between stationary lamps
    # look like steady travel. Check for motion *within* each visible burst.
    breaks = np.flatnonzero(np.diff(frames) >= max(2, 0.2 * fps)) + 1
    if not len(breaks):
        return True
    bursts = np.split(xy, breaks)
    if len(bursts) == 2:
        # Two compact clusters with no other observations along the path.
        if all(np.percentile(np.linalg.norm(b - np.median(b, axis=0), axis=1), 90) <= 2
               for b in bursts):
            return False

    # A row of lights flashing in succession can have a smooth overall
    # trajectory. Only veto it with repeated evidence that each light stays
    # still long enough for the apparent speed to predict measurable travel.
    stationary = 0
    measurable = 0
    spans = np.split(frames, breaks)
    for j, (burst, times) in enumerate(zip(bursts, spans)):
        if len(burst) < 5:
            continue
        left, right = max(0, j - 1), min(len(bursts) - 1, j + 1)
        delta = np.median(bursts[right], axis=0) - np.median(bursts[left], axis=0)
        speed = np.linalg.norm(delta) / (np.median(spans[right]) - np.median(spans[left]))
        if speed * (times[-1] - times[0]) < 3:
            continue
        measurable += 1
        if np.linalg.norm(np.ptp(np.percentile(burst, [10, 90], axis=0), axis=0)) < 1.5:
            stationary += 1
    return stationary < 3 or stationary < 0.8 * measurable


def moving(track, fps):
    """Require sustained, smooth travel beyond ordinary centroid and camera jitter."""
    span = track[-1][0] - track[0][0]
    if span < 1.5 * fps or len(track) < max(20, 0.1 * span):
        return False
    i, x, y, strength = np.array(track).T
    if strength.max() < 20:
        return False
    # Robust extent still permits a U-turn with nearby endpoints.
    extent = np.linalg.norm(np.ptp(np.percentile([x, y], [5, 95], axis=1), axis=0))
    if extent < 8:
        return False
    # A single jump between two static lights should not qualify as travel.
    steps = np.arange(i[0], i[-1] + 1, max(1, round(fps / 2)))
    path = np.array([np.interp(steps, i, coord) for coord in (x, y)])
    lengths = np.linalg.norm(np.diff(path, axis=1), axis=0)
    return lengths.max() < 0.6 * lengths.sum() and coherent_motion(i, np.column_stack((x, y)), fps, extent)


def repeated_sweeps(track, points, fps):
    """Check for rapid repeated returns, including peaks hidden by the fixed-light mask."""
    frames, x, y, _ = np.asarray(track).T
    xy = np.column_stack((x, y))
    axis = np.argmax(np.ptp(np.percentile(xy, [5, 95], axis=0), axis=0))
    order = np.argsort(xy[:, axis])
    n = max(1, len(track) // 5)
    a, b = (np.median(xy[group], axis=0).tolist() for group in (order[:n], order[-n:]))
    if math.dist(a, b) < 6:
        return False

    # Count a visit only when exactly one end is visible for consecutive frames.
    # Look just beyond the linked fragment because the mask can split an oscillation.
    pad = round(6 * fps)
    first = max(0, int(frames[0]) - pad)
    last = min(len(points), int(frames[-1]) + pad + 1)
    # Four traversals in ten seconds allow one ordinary U-turn.
    visits = []
    previous = None
    for i in range(first, last):
        near_a = any(abs(u - a[0]) <= 2 and abs(v - a[1]) <= 2 for u, v, _ in points[i])
        near_b = any(abs(u - b[0]) <= 2 and abs(v - b[1]) <= 2 for u, v, _ in points[i])
        side = near_a if near_a != near_b else None
        if side is not None and side == previous and (not visits or visits[-1][1] != side):
            visits.append((i, side))
            if len(visits) >= 5 and i - visits[-5][0] <= 10 * fps:
                if i >= frames[0] and visits[-5][0] <= frames[-1]:
                    return True
        previous = side
    return False


def detect(points, fps):
    tracks = link(remove_fixed(points, fps), fps)
    return [t for t in tracks if moving(t, fps) and not repeated_sweeps(t, points, fps)]


DETECTION_FIELDS = ("utc_time", "u", "v", "track_id", "observed")


def rows(tracks, times):
    """Interpolate only between linked sightings, then restore full-resolution pixel centers."""
    out = []
    for number, track in enumerate(tracks, 1):
        frames, x, y, _ = np.array(track).T
        sightings = {point[0] for point in track}
        indices = np.arange(int(frames[0]), int(frames[-1]) + 1)
        u = 2 * np.interp(indices, frames, x) + 0.5
        v = 2 * np.interp(indices, frames, y) + 0.5
        for i, a, b in zip(indices, u, v):
            out.append((utc(times[i]), round(a, 2), round(b, 2), f"T{number}", i in sightings))
    return sorted(out)


QUALITY_FIELDS = (
    "track_id", "confidence_score", "quality", "duration_s", "observed_frames",
    "interpolated_frames", "observed_fraction", "median_contrast", "max_gap_s",
    "motion_p90_px", "motion_max_px", "flash_interval_cv",
)


def track_quality(track, times, track_id):
    """Rank the evidence for a track using only original sightings. See DETECTION.md."""
    frames, x, y, contrast = np.asarray(track).T
    indices = frames.astype(int)
    span = indices[-1] - indices[0] + 1
    observed = len(track) / span
    t = np.array([times[i] - times[indices[0]] for i in indices]) / 1e9
    gaps = np.diff(indices) > 1
    max_gap = np.diff(t)[gaps].max(initial=0.0)
    signal = np.median(contrast)

    # Predict each interior sighting from its two neighbors. Use frame spacing
    # like the tracker, and report deviations in full-resolution pixels.
    fraction = np.diff(frames)[:-1] / (frames[2:] - frames[:-2])
    xy = np.array([x, y])
    predicted = xy[:, :-2] + fraction * (xy[:, 2:] - xy[:, :-2])
    errors = 2 * np.linalg.norm(xy[:, 1:-1] - predicted, axis=0)
    p90, worst = np.percentile(errors, [90, 100])

    # Repeated dark gaps separate flash bursts. Skip the potentially partial
    # first burst and omit this measure when there are too few intervals.
    starts = t[1:][gaps & (np.diff(t) >= 0.2)]
    intervals = np.diff(starts)
    flash_cv = intervals.std() / intervals.mean() if len(intervals) >= 3 else None

    # Weights describe review priorities, not a fitted probability model.
    components = [
        (15, t[-1] / 10),
        (25, observed),
        (15, (signal - 8) / (60 - 8)),
        (15, 1 - p90 / 8),
        (10, 1 - worst / 24),
        (10, 1 - max_gap / 3),
    ]
    if flash_cv is not None:
        components.append((10, 1 - flash_cv))
    weights, values = zip(*components)
    score = round(float(100 * np.average(np.clip(values, 0, 1), weights=weights)), 1)
    quality = "high" if score >= 80 else "medium" if score >= 55 else "low"
    return {
        "track_id": track_id, "confidence_score": score, "quality": quality,
        "duration_s": round(t[-1], 3), "observed_frames": len(track),
        "interpolated_frames": int(span) - len(track), "observed_fraction": round(observed, 4),
        "median_contrast": signal, "max_gap_s": round(max_gap, 3),
        "motion_p90_px": round(p90, 3), "motion_max_px": round(worst, 3),
        "flash_interval_cv": "" if flash_cv is None else round(flash_cv, 4),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("--timestamps", type=Path, help="default: video basename with .csv")
    parser.add_argument("-o", "--output", type=Path, default=Path("detections.csv"))
    parser.add_argument("--quality-output", type=Path, help="default: track_quality.csv beside detections")
    parser.add_argument("--ffmpeg", default=os.environ.get("FFMPEG", "ffmpeg"))
    parser.add_argument("--annotated-video", type=Path, help="also write a silent 1080p review MP4 (requires Pillow)")
    parser.add_argument("--encoder", default="libx264", help="FFmpeg H.264 encoder for the review MP4")
    args = parser.parse_args()
    timestamps = args.timestamps or args.video.with_suffix(".csv")
    quality_path = args.quality_output or args.output.with_name("track_quality.csv")
    outputs = {args.output.resolve(), quality_path.resolve()}
    if len(outputs) != 2:
        parser.error("detections and track quality require separate output paths")
    if args.annotated_video:
        if args.annotated_video.suffix.lower() != ".mp4" or args.annotated_video.resolve() in outputs:
            parser.error("annotated video requires a separate .mp4 output path")
        outputs.add(args.annotated_video.resolve())
    if outputs.intersection((args.video.resolve(), timestamps.resolve())):
        parser.error("output would overwrite an input")
    if args.annotated_video:
        try:
            if __package__:
                from .annotate_video import render
            else:
                from annotate_video import render
        except ModuleNotFoundError as exc:
            if exc.name != "PIL":
                raise
            parser.error("install the optional video renderer with python -m pip install 'Pillow>=10.1'")
    try:
        times = read_times(timestamps)
        fps = (len(times) - 1) * 1e9 / (times[-1] - times[0])
        points = extract(frames(args.video, args.ffmpeg), len(times))
        tracks = detect(points, fps)
        detections = rows(tracks, times)
        quality = [track_quality(track, times, f"T{k}") for k, track in enumerate(tracks, 1)]
        with args.output.open("w", newline="", encoding="utf-8") as file:
            writer = csv.writer(file)
            writer.writerow(DETECTION_FIELDS)
            writer.writerows(detections)
        with quality_path.open("w", newline="", encoding="utf-8") as file:
            report = csv.DictWriter(file, fieldnames=QUALITY_FIELDS)
            report.writeheader()
            report.writerows(quality)
        if args.annotated_video:
            print(f"CSVs written. Rendering {args.annotated_video}", flush=True)
            render(args.video, args.annotated_video, args.ffmpeg, args.encoder,
                   [utc(ns) for ns in times], detections, quality)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"{len(times)} frames, {len(tracks)} tracks, {len(detections)} rows in {args.output}")
    print(f"Track quality in {quality_path}")
    for track, info in zip(tracks, quality):
        print(f"{info['track_id']}: frames {track[0][0]+1}..{track[-1][0]+1}, {len(track)} observed, "
              f"{info['confidence_score']}/100 ({info['quality']})")


if __name__ == "__main__":
    main()
