"""Synthetic checks independent of any flight or radio recording."""

import csv
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import detect_aircraft as detector  # noqa: E402
import score_detections as score  # noqa: E402


class DetectorTests(unittest.TestCase):
    def test_exact_utc_and_centers(self):
        times = [1_000_000_001, 1_037_456_789, 1_070_000_000]
        track = [(0, 10, 20, 80), (2, 14, 24, 80)]
        rows = detector.rows([track], times)
        self.assertEqual(rows[1], ("1970-01-01T00:00:01.037456789Z", 24.5, 44.5, "T1"))
        self.assertEqual(len(rows), 3)

    def test_reject_broken_alignment(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "frames.csv"
            for row in ("3,200", "2,100", "2,50"):
                path.write_text(f"serial,ffmpeg_unix_ns\n1,100\n{row}\n")
                with self.assertRaises(ValueError):
                    detector.read_times(path)
            path.write_text("serial,ffmpeg_unix_ns,ffplay_unix_ns\n01,100,101\n02,200,201\n")
            self.assertEqual(detector.read_times(path), [100, 200])
        with self.assertRaisesRegex(ValueError, "decoded 0 frames"):
            detector.extract([], 2)

    def test_night_sky(self):
        # A steady light, a blinking aircraft, a fixed beacon, a moving car
        # among textured buildings, and a broad bright patch.
        rng = np.random.default_rng(12)
        background = np.full((320, 640), 40, dtype=np.uint8)
        background[208:] = rng.integers(0, 180, size=(112, 640), dtype=np.uint8)

        def images():
            for i in range(160):
                image = background.copy()
                image[70:73, 40+i:43+i] = 230
                if i % 20 < 6:
                    image[90:93, 560-i:563-i] = 200
                image[150:153, 250:253] = 220
                image[280:283, 100+i:103+i] = 255
                image[110:135, 360+i:400+i] = 90
                yield image

        points = detector.extract(images(), 160)
        tracks = detector.detect(points, 20)
        self.assertEqual(len(tracks), 2)
        rows = detector.rows(tracks, list(range(160)))
        self.assertEqual(len(rows), 160 + 146)
        self.assertEqual(len({(row[0], row[3]) for row in rows}), len(rows))
        self.assertEqual({row[3] for row in rows}, {"T1", "T2"})
        self.assertEqual(rows[0][1:3], (82.5, 142.5))

    def test_static_and_short_lights(self):
        points = [[(50 + i % 2, 60, 155)] for i in range(120)]
        for i in range(8):
            points[i].append((200 + i * 2, 20, 90))
        self.assertEqual(detector.detect(points, 20), [])

    def test_short_clip_still_suppresses_rooftops(self):
        points = [[(120 + i % 2, 70, 80), (130, 70, 85)] for i in range(110)]
        self.assertFalse(any(detector.remove_fixed(points, 25)))

    def test_turn_and_strobe_gap(self):
        points = []
        for i in range(250):
            angle = np.pi * i / 249
            lights = [(300 - 90 * np.sin(angle), 220 - 90 * np.cos(angle), 90)]
            if not 70 <= i < 130:
                lights.append((820 - i, 480, 70))
            points.append(lights)
        tracks = detector.detect(points, 25)
        self.assertEqual(len(tracks), 2)
        self.assertEqual([len(t) for t in tracks], [250, 190])
        self.assertEqual(len(detector.rows(tracks, list(range(250)))), 500)

    def test_gap_over_three_seconds_splits_tracks(self):
        points = [[(100 + i, 100, 90)] if i < 80 or i >= 160 else [] for i in range(240)]
        self.assertEqual(len(detector.detect(points, 25)), 2)


class ScoringTests(unittest.TestCase):
    def test_nearest_distinct_frames(self):
        truth = [(0, 0, 0), (1, 1, 1), (1.001, 1, 1)]
        predicted = [(0.010, 3, 4), (0.998, 4, 5)]
        self.assertEqual(score.distances(truth, predicted, 0.02), [5, 5])

    def test_one_to_one_and_unmatched(self):
        ref = [(i, i, 100) for i in range(10)]
        pred = [(i, i+3, 104) for i in range(10)]
        far = [(i, i+400, 200) for i in range(10)]
        matches = score.compare({"a": ref}, {"copy": pred, "duplicate": pred, "other": far})
        self.assertEqual(len(matches), 1)
        self.assertEqual(next(iter(matches.values()))[1], [5] * 10)
        self.assertEqual(score.compare({"a": ref}, {"b": pred[:2]}), {})
        self.assertEqual(score.compare({"a": ref}, {}), {})
        self.assertEqual(len(score.compare({"a": ref, "b": ref}, {"p": pred})), 1)

    def test_read_shuffled_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lights.csv"
            with path.open("w", newline="") as file:
                writer = csv.writer(file)
                writer.writerow(["utc_time", "u", "v", "track_id"])
                for i in [1, 0]:
                    writer.writerow([f"1970-01-01T00:00:0{i}.000Z", 10, i, "a"])
            self.assertEqual(score.read_tracks(path), {"a": [(0, 10, 0), (1, 10, 1)]})


if __name__ == "__main__":
    unittest.main()
