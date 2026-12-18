#!/usr/bin/env python3
"""Compare two independent video detection CSVs using one-to-one track matches."""

import argparse
import csv
from datetime import datetime
import math
from statistics import median


def read_tracks(path):
    tracks = {}
    with open(path, newline="", encoding="utf-8-sig") as file:
        for row in csv.DictReader(file):
            stamp = datetime.fromisoformat(row["utc_time"].strip().replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                raise ValueError("expected an explicit UTC offset")
            name = row["track_id"].strip()
            x, y = float(row["u"]), float(row["v"])
            if not name or not (0 <= x < 3840 and 0 <= y < 2160):
                raise ValueError("invalid track ID or pixel coordinates")
            tracks.setdefault(name, []).append((stamp.timestamp(), x, y))
    for name, track in tracks.items():
        track.sort()
        if len({p[0] for p in track}) != len(track):
            raise ValueError(f"repeated time in track {name}")
    return tracks


def distances(reference, predicted, tolerance):
    """Pair by nearest timestamp, without counting any frame twice."""
    errors = []
    j = 0
    for t, x, y in reference:
        while j + 1 < len(predicted) and abs(predicted[j+1][0] - t) < abs(predicted[j][0] - t):
            j += 1
        if j == len(predicted):
            break
        stamp, u, v = predicted[j]
        if abs(stamp - t) <= tolerance:
            errors.append(math.hypot(u - x, v - y))
            j += 1
    return errors


def compare(reference, predicted, radius=20, tolerance=0.020):
    """Maximum number of distinct reference tracks recovered, preferring smaller errors."""
    candidates = {}
    for ref, truth in reference.items():
        candidates[ref] = []
        for name, track in predicted.items():
            errors = distances(truth, track, tolerance)
            hits = sum(e <= radius for e in errors)
            if hits >= max(3, 0.2 * len(truth), 0.5 * len(errors)):
                candidates[ref].append((median(errors), name, errors))
        candidates[ref].sort()

    assigned = {}

    def assign(ref, visited):
        for _, name, errors in candidates[ref]:
            if name in visited:
                continue
            visited.add(name)
            if name not in assigned or assign(assigned[name][0], visited):
                assigned[name] = (ref, errors)
                return True
        return False

    for ref in sorted(reference, key=lambda key: len(candidates[key])):
        assign(ref, set())
    return assigned


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference")
    parser.add_argument("predictions")
    parser.add_argument("--radius", type=float, default=20, help="pixel tolerance (default 20)")
    parser.add_argument("--ms", type=float, default=20, help="time tolerance in ms (default 20)")
    args = parser.parse_args()
    reference = read_tracks(args.reference)
    predicted = read_tracks(args.predictions)
    if not reference:
        parser.error("empty reference CSV")
    assigned = compare(reference, predicted, args.radius, args.ms / 1000)
    print(f"Found {len(assigned)}/{len(reference)} reference tracks")
    unmatched = sorted(predicted.keys() - assigned.keys())
    print(f"False tracks vs reference: {len(unmatched)} ({', '.join(unmatched) or 'none'})")
    all_errors = []
    for name, (ref, errors) in sorted(assigned.items()):
        print(f"{name} -> {ref}: {len(errors)} paired frames, median {median(errors):.2f} px")
        all_errors.extend(errors)
    typical = f"{median(all_errors):.2f} px" if all_errors else "unavailable"
    print(f"Median error over paired frames: {typical}")


if __name__ == "__main__":
    main()
