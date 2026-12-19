"""Exploratory review of faint daytime silhouettes with video-relative timing."""
from __future__ import annotations

import argparse
import csv
from pathlib import Path
import sys

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from camera.daytime_detect import detection_rows, frames, render_preview  # noqa: E402
from verify.detect_aircraft import coherent_motion, link  # noqa: E402


def faint_candidates(gray, background):
    """Require both a background change and local dark contrast."""
    height, width = background.shape
    sky = gray[:height]
    residual = cv2.subtract(background, sky)
    local = cv2.subtract(cv2.GaussianBlur(sky, (0, 0), 3), sky)
    mask = np.uint8((residual >= 5) & (local >= 3)) * 255
    count, _, stats, centers = cv2.connectedComponentsWithStats(mask, 8)
    points = []
    for i in range(1, count):
        x, y, w, h, area = stats[i]
        if 2 <= area <= 240 and w <= 60 and h <= 30 and x > 12 and x+w < width-12 and y > 10 and y+h < height:
            u, v = centers[i]
            strength = int(residual[y:y+h, x:x+w].max())
            points.append((float(u), float(v), strength))
    return sorted(points, key=lambda point: point[2], reverse=True)[:150]


def sustained(track, fps):
    """Keep long, coherent tracks even when their image contrast is weak."""
    time, u, v, _ = np.asarray(track).T
    span = time[-1] - time[0]
    if span < 5 * fps or len(track) < .5 * (span + 1):
        return False
    xy = np.column_stack([u, v])
    extent = np.linalg.norm(xy[-1] - xy[0])
    if extent < 40:
        return False
    t = (time - time[0]) / fps
    fit = np.column_stack([np.polyval(np.polyfit(t, coord, 2), t) for coord in (u, v)])
    if np.percentile(np.linalg.norm(xy - fit, axis=1), 90) > 6:
        return False
    return coherent_motion(time, xy, fps, extent)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("--start", type=float, required=True)
    parser.add_argument("--duration", type=float, required=True)
    parser.add_argument("--sky-height", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--preview", type=Path)
    args = parser.parse_args()
    if args.start < 0 or args.duration <= 0 or args.sky_height <= 0:
        parser.error("invalid clip or sky ROI")
    paths = [args.video.resolve(), args.output.resolve()]
    if args.preview:
        paths.append(args.preview.resolve())
    if len(paths) != len(set(paths)):
        parser.error("video, CSV and preview must be separate paths")

    end = args.start + args.duration
    samples = []
    last = -1e20
    for ns, frame in frames(args.video, args.start, end):
        if args.sky_height > frame.height:
            parser.error("sky ROI exceeds frame height")
        if ns - last >= 1e9:
            samples.append(frame.to_ndarray(format="gray")[:args.sky_height])
            last = ns
    if len(samples) < 2:
        parser.error("need at least two background samples")
    background = np.median(samples, axis=0).astype(np.uint8)

    times, points = [], []
    for ns, frame in frames(args.video, args.start, end):
        times.append(ns)
        points.append(faint_candidates(frame.to_ndarray(format="gray"), background))
    if len(times) < 2 or any(a >= b for a, b in zip(times, times[1:])):
        parser.error("need strictly increasing frame presentation timestamps")
    fps = (len(times) - 1) * 1e9 / (times[-1] - times[0])
    tracks = [track for track in link(points, fps) if sustained(track, fps)]
    rows = detection_rows(tracks, times)
    with args.output.open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(("video_time_s", "u", "v", "track_id", "observed"))
        writer.writerows(rows)
    print(f"{len(times)} frames, {len(tracks)} exploratory tracks, {len(rows)} rows", flush=True)
    if args.preview:
        render_preview(args.video, args.preview, args.start, end, tracks, times, enhanced=True)


if __name__ == "__main__":
    main()
