"""Make local contact sheets for reviewing every automatically detected track."""
from __future__ import annotations

import argparse
import csv
from collections import defaultdict
import json
from pathlib import Path
import sys

import av
import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from camera.daytime_batch import NANOSECONDS, open_stream, source_info  # noqa: E402

ROWS_PER_PAGE = 6
CELL_WIDTH, CELL_HEIGHT = 210, 125


def sample_rows(rows):
    observed = [row for row in rows if row["observed"] == "True"]
    if not observed:
        raise ValueError("track has no observed positions")
    return [observed[round((len(observed) - 1) * fraction)] for fraction in (.15, .5, .85)]


def read_tracks(path):
    with path.open(newline="", encoding="utf-8") as file:
        tracks = defaultdict(list)
        for row in csv.DictReader(file):
            tracks[row["track_id"]].append(row)
    return sorted(tracks.items(), key=lambda item: int(item[0][1:]))


def crop_pair(container, stream, origin, row):
    seconds, fraction = row["video_time_s"].split(".")
    ns = int(seconds) * NANOSECONDS + int(fraction)
    target = origin + round(ns / NANOSECONDS / stream.time_base)
    container.seek(target, stream=stream)
    for frame in container.decode(stream):
        if frame.pts < target:
            continue
        if frame.pts != target:
            raise ValueError(f"source timestamp missing for {row['track_id']} at {row['video_time_s']}")
        image = Image.fromarray(frame.to_ndarray(format="rgb24"))
        x, y = round(float(row["u"])), round(float(row["v"]))
        crop = image.crop((x-42, y-25, x+42, y+25))
        gray = np.asarray(crop.convert("L"))
        local = gray.astype(np.int16) - cv2.GaussianBlur(gray, (0, 0), 3).astype(np.int16)
        contrast = Image.fromarray(np.uint8(np.clip(128 + local * 8, 0, 255))).convert("RGB")
        return [part.resize((CELL_WIDTH, CELL_HEIGHT), Image.Resampling.NEAREST) for part in (crop, contrast)]
    raise ValueError(f"source frame could not be decoded for {row['track_id']}")


def contact_sheets(video, detections, output):
    output.mkdir(parents=True, exist_ok=True)
    groups = read_tracks(detections)
    origin = source_info(video)["first_pts"]
    title_font = ImageFont.load_default(size=16)
    small_font = ImageFont.load_default(size=14)
    width = 6 * CELL_WIDTH
    row_height = CELL_HEIGHT + 48
    page_count = (len(groups) + ROWS_PER_PAGE - 1) // ROWS_PER_PAGE
    with av.open(str(video)) as container:
        stream = open_stream(container)
        for page in range(page_count):
            page_groups = groups[page * ROWS_PER_PAGE:(page + 1) * ROWS_PER_PAGE]
            canvas = Image.new("RGB", (width, 30 + row_height * len(page_groups)), (12, 20, 32))
            draw = ImageDraw.Draw(canvas)
            draw.text((10, 7), f"Track review | page {page+1}/{page_count} | original and locally enhanced pairs",
                      font=title_font, fill="white")
            for i, (name, rows) in enumerate(page_groups):
                y = 30 + i * row_height
                draw.text((10, y+2), f"{name} | {float(rows[0]['video_time_s']):.2f}–"
                          f"{float(rows[-1]['video_time_s']):.2f}s | {len(rows)} rows", font=title_font, fill="white")
                for j, row in enumerate(sample_rows(rows)):
                    for k, crop in enumerate(crop_pair(container, stream, origin, row)):
                        left = (j * 2 + k) * CELL_WIDTH
                        canvas.paste(crop, (left, y+23))
                        draw.text((left+4, y+CELL_HEIGHT+25),
                                  f"{float(row['video_time_s']):.2f}s | {'original' if k == 0 else 'enhanced'}",
                                  font=small_font, fill="white")
            canvas.save(output / f"review_{page+1:03d}.jpg", quality=94)
    print(f"Created {page_count} contact sheets for {len(groups)} tracks", flush=True)
    labels_path = output / "review_labels.csv"
    if not labels_path.exists():
        with labels_path.open("w", newline="", encoding="utf-8") as file:
            writer = csv.writer(file)
            writer.writerow(("track_id", "visual_label", "notes"))
            writer.writerows((name, "", "") for name, _ in groups)


def summarize_review(detections, labels):
    names = {name for name, _ in read_tracks(detections)}
    categories = {"aircraft": 0, "non_aircraft": 0, "uncertain": 0}
    seen = set()
    with labels.open(newline="", encoding="utf-8-sig") as file:
        for row in csv.DictReader(file):
            name, label = row["track_id"], row["visual_label"]
            if name not in names or name in seen or label not in categories:
                raise ValueError(f"invalid or duplicate visual review label: {name}, {label}")
            categories[label] += 1
            seen.add(name)
    if seen != names:
        raise ValueError(f"visual review incomplete: {len(names - seen)} tracks need labels")
    return {"tracks": len(names), **categories,
            "visually_confirmed_fraction": categories["aircraft"] / len(names) if names else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("detections", type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--labels", type=Path, help="validate completed labels and write the visual review summary")
    args = parser.parse_args()
    if args.labels:
        summary = summarize_review(args.detections, args.labels)
        args.output_dir.mkdir(parents=True, exist_ok=True)
        (args.output_dir / "review_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(summary)
    else:
        contact_sheets(args.video, args.detections, args.output_dir)


if __name__ == "__main__":
    main()
