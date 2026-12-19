"""Detect moving daylight objects in a short fixed-camera video interval."""
from __future__ import annotations

import argparse
import csv
from datetime import datetime
from fractions import Fraction
from pathlib import Path
import sys

import av
import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from verify.detect_aircraft import link, moving, utc  # noqa: E402


def frames(video, start, end):
    """Decode original pixels and presentation times relative to the first frame."""
    with av.open(str(video)) as container:
        stream = container.streams.video[0]
        origin = next(container.decode(stream)).pts
        container.seek(origin + int(start / stream.time_base), stream=stream)
        for frame in container.decode(stream):
            elapsed = (frame.pts - origin) * stream.time_base
            if elapsed >= end:
                break
            if elapsed >= start:
                yield round(elapsed * 1_000_000_000), frame


def candidates(gray, background, sky_height, max_candidates=None):
    """Find compact changes against a temporal median, including dark silhouettes."""
    sky = gray[:sky_height]
    delta = cv2.absdiff(sky, background)
    mask = np.uint8(delta >= 15) * 255
    _, _, stats, centers = cv2.connectedComponentsWithStats(mask, 8)
    accepted = np.flatnonzero((stats[:, 4] >= 3) & (stats[:, 4] <= 400)
                              & (stats[:, 2] <= 80) & (stats[:, 3] <= 40))
    accepted = accepted[accepted != 0]
    if max_candidates is not None and len(accepted) > max_candidates:
        return None
    points = []
    for i in accepted:
        x, y, w, h, _ = stats[i]
        u, v = centers[i]
        points.append((u, v, int(delta[y:y+h, x:x+w].max())))
    return points


def detection_rows(tracks, times, anchor_ns=None):
    """Match the night CSV convention, using native pixel centers and actual PTS."""
    result = []
    for number, track in enumerate(tracks, 1):
        indices, u, v, _ = np.asarray(track).T
        sightings = set(indices)
        for i in range(int(indices[0]), int(indices[-1]) + 1):
            stamp = utc(anchor_ns + times[i]) if anchor_ns is not None else f"{times[i]/1e9:.9f}"
            result.append((stamp, round(float(np.interp(i, indices, u)), 2),
                           round(float(np.interp(i, indices, v)), 2), f"T{number}", i in sightings))
    return sorted(result, key=lambda row: row[0] if anchor_ns is not None else float(row[0]))


def render_preview(video, preview, start, end, tracks, times, anchor=None, enhanced=False):
    from camera.daytime_overlay import DaytimeOverlay
    from PIL import Image

    fps = (len(times) - 1) * 1e9 / (times[-1] - times[0])
    by_time = {}
    for row in detection_rows(tracks, times):
        by_time.setdefault(round(float(row[0]) * 1e9), []).append(row)
    overlay = DaytimeOverlay(tracks, fps, len(times), enhanced=enhanced)
    with av.open(str(preview), mode="w", options={"movflags": "+faststart"}) as output:
        stream = output.add_stream("libx264", rate=Fraction(fps).limit_denominator(100000))
        stream.codec_context.width, stream.codec_context.height = 1920, 1080
        stream.codec_context.pix_fmt = "yuv420p"
        stream.codec_context.options = {"crf": "18", "preset": "fast"}
        for index, (ns, frame) in enumerate(frames(video, start, end)):
            source = Image.fromarray(frame.to_ndarray(format="rgb24"))
            stamp = utc(anchor + ns) if anchor is not None else f"{ns/1e9:.9f}"
            image = overlay.draw(source, index, stamp, by_time.get(ns, []), anchor is not None)
            annotated = av.VideoFrame.from_ndarray(np.asarray(image), format="rgb24")
            output.mux(stream.encode(annotated))
        output.mux(stream.encode())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("--start", type=float, required=True)
    parser.add_argument("--duration", type=float, required=True)
    parser.add_argument("--sky-height", type=int, required=True, help="Sky ROI bottom in native pixels")
    parser.add_argument("--first-frame-utc", help="Verified UTC at the first presented frame of original MP4")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--preview", type=Path)
    args = parser.parse_args()
    if args.start < 0 or args.duration <= 0 or args.sky_height <= 0:
        parser.error("invalid clip or sky ROI")
    anchor = None
    if args.first_frame_utc:
        dt = datetime.fromisoformat(args.first_frame_utc.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            parser.error("UTC anchor must include timezone")
        epoch = datetime.fromisoformat("1970-01-01T00:00:00+00:00")
        delta = dt - epoch
        anchor = ((delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds) * 1000
    outputs = [args.output.resolve()]
    if args.preview:
        outputs.append(args.preview.resolve())
    if args.video.resolve() in outputs or len(outputs) != len(set(outputs)):
        parser.error("video, CSV and preview must be separate paths")
    end = args.start + args.duration
    background_samples = []
    last = -1e20
    for ns, frame in frames(args.video, args.start, end):
        if args.sky_height > frame.height:
            parser.error("sky ROI exceeds frame height")
        if ns - last >= 1e9:
            background_samples.append(frame.to_ndarray(format="gray")[:args.sky_height])
            last = ns
    if len(background_samples) < 2:
        parser.error("need at least two background samples")
    background = np.median(background_samples, axis=0).astype(np.uint8)
    times, points = [], []
    for ns, frame in frames(args.video, args.start, end):
        times.append(ns)
        points.append(candidates(frame.to_ndarray(format="gray"), background, args.sky_height))
    if len(times) < 2 or any(a >= b for a, b in zip(times, times[1:])):
        parser.error("need strictly increasing frame presentation timestamps")
    fps = (len(times)-1)*1e9/(times[-1]-times[0])
    tracks = [track for track in link(points, fps) if moving(track, fps)]
    rows = detection_rows(tracks, times, anchor)
    with args.output.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(("utc_time" if anchor is not None else "video_time_s", "u", "v", "track_id", "observed"))
        writer.writerows(rows)
    print(f"{len(times)} frames, {len(tracks)} tracks, {len(rows)} rows", flush=True)
    if args.preview:
        render_preview(args.video, args.preview, args.start, end, tracks, times, anchor)


if __name__ == "__main__":
    main()
