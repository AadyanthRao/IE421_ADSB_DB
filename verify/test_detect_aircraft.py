"""Synthetic checks independent of any flight or radio recording."""

import csv
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import detect_aircraft as detector  # noqa: E402
import score_detections as score  # noqa: E402


class DetectorTests(unittest.TestCase):
    def test_exact_utc_and_centers(self):
        times = [1_000_000_001, 1_037_456_789, 1_070_000_000]
        track = [(0, 10, 20, 80), (2, 14, 24, 80)]
        rows = detector.rows([track], times)
        self.assertEqual(rows[1], ("1970-01-01T00:00:01.037456789Z", 24.5, 44.5, "T1", False))
        self.assertEqual([row[4] for row in rows], [True, False, True])
        self.assertEqual(len(rows), 3)

    def test_overlapping_tracks_keep_independent_observed_flags(self):
        tracks = [[(0, 1, 1, 80), (2, 3, 3, 80)], [(1, 5, 5, 80), (2, 6, 6, 80)]]
        rows = detector.rows(tracks, [123, 234, 345])
        middle = {r[3]: r[4] for r in rows if r[0] == detector.utc(234)}
        self.assertEqual(middle, {"T1": False, "T2": True})
        self.assertEqual(sum(1 for row in rows if row[4]), 4)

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


class FalsePositiveTests(unittest.TestCase):
    """Brief events in a longer clip can escape the whole-clip fixed-light mask."""

    def detect(self, positions):
        points = [[] if x is None else [(x, 100, 90)] for x in positions]
        return detector.detect(points + [[] for _ in range(1000)], 20)

    def test_dark_gap_cannot_turn_two_beacons_into_travel(self):
        positions = [100] * 30 + [None] * 40 + [115] * 30
        self.assertEqual(self.detect(positions), [])

    def test_mixed_lights_from_images(self):
        def images():
            for i in range(600):
                frame = np.full((160, 320), 40, np.uint8)
                if i < 30 or 70 <= i < 100:
                    x = 50 if i < 30 else 65
                    frame[29:32, x-1:x+2] = 220
                if i < 140 and i % 20 < 8:
                    x = 120 + 9 * (i // 20)
                    frame[59:62, x-1:x+2] = 220
                if i < 158:
                    x = round(70 + 9 * np.sin(i * np.pi / 20))
                    frame[89:92, x-1:x+2] = 220
                if i < 180 and i % 20 < 6:
                    frame[124:127, 269-i:272-i] = 220
                yield frame

        tracks = detector.detect(detector.extract(images(), 600), 20)
        self.assertEqual(len(tracks), 1)
        self.assertEqual([(i, x, y) for i, x, y, _ in tracks[0]],
                         [(i, 270-i, 125) for i in range(180) if i % 20 < 6])

    def test_repeated_sway(self):
        positions = [100 + 9 * np.sin(i * np.pi / 20) for i in range(158)]
        self.assertEqual(self.detect(positions), [])

    def test_ordered_lamps_vs_blinking_motion(self):
        # The centers of both sequences move nine pixels per second. Only
        # the second light actually travels while it is visible.
        lamps = [100 + 9 * (i // 20) if i % 20 < 8 else None for i in range(140)]
        moving = [100 + 9 * i / 20 if i % 20 < 8 else None for i in range(140)]
        self.assertEqual(self.detect(lamps), [])
        self.assertEqual(len(self.detect(moving)), 1)

    def test_interrupted_motion_and_slow_drift(self):
        positions = [100 + i / 2 if i < 30 or i >= 70 else None for i in range(100)]
        self.assertEqual(len(self.detect(positions)), 1)
        self.assertEqual(len(self.detect([100 + i / 20 for i in range(200)])), 1)

    def test_single_turn_is_not_repeated_sway(self):
        positions = [100 + 40 * np.cos(2 * np.pi * i / 200) for i in range(200)]
        self.assertEqual(len(self.detect(positions)), 1)

    def test_raw_peaks_reveal_returns_outside_a_short_fragment(self):
        positions = [100 + 10 * np.sin(i * np.pi / 20) for i in range(200)]
        fragment = [(i, positions[i], 100, 90) for i in range(81, 114)]
        points = [[(x, 100, 90)] for x in positions]
        self.assertTrue(detector.repeated_sweeps(fragment, points, 20))
        # Simultaneous steady lights at both ends do not count as crossings.
        self.assertFalse(detector.repeated_sweeps(fragment, [[(90, 100, 90), (110, 100, 90)]] * 200, 20))


class TrackQualityTests(unittest.TestCase):
    def setUp(self):
        self.times = [1_800_000_000_000_000_000 + i * 50_000_000 for i in range(301)]
        self.steady = [(i, 200 + i, 180, 80) for i in range(301)]

    def quality(self, track):
        return detector.track_quality(track, self.times, "T2")

    def test_bright_continuous_track(self):
        result = self.quality(self.steady)
        self.assertEqual(result["confidence_score"], 100)
        self.assertEqual(result["quality"], "high")
        self.assertEqual(result["track_id"], "T2")
        self.assertEqual(result["duration_s"], 15)
        self.assertEqual(result["max_gap_s"], 0)
        self.assertEqual(result["observed_fraction"], 1)
        self.assertEqual(result["flash_interval_cv"], "")
        self.assertLess(self.quality(self.steady[:50])["confidence_score"], 100)
        dim = [(i, x, y, 12) for i, x, y, _ in self.steady]
        self.assertLess(self.quality(dim)["confidence_score"], 100)

    def test_interpolation_is_not_evidence(self):
        track = self.steady[:100] + self.steady[140:]
        result = self.quality(track)
        self.assertEqual(result["observed_frames"], 261)
        self.assertEqual(result["interpolated_frames"], 40)
        self.assertEqual(result["max_gap_s"], 2.05)
        self.assertEqual(result["motion_max_px"], 0)
        self.assertLess(result["confidence_score"], 100)
        self.assertEqual(len(detector.rows([track], self.times)), 301)

    def test_flash_regularity_at_equal_coverage(self):
        def bursts(starts):
            return [self.steady[i] for start in starts for i in range(start, start+5)]

        regular = self.quality(bursts([0, 40, 80, 120, 160, 200]))
        variable = self.quality(bursts([0, 40, 60, 120, 160, 200]))
        self.assertEqual(regular["flash_interval_cv"], 0)
        self.assertGreater(variable["flash_interval_cv"], 0)
        self.assertGreater(regular["confidence_score"], variable["confidence_score"])
        self.assertEqual(regular["quality"], "medium")

    def test_gap_uses_actual_timestamps(self):
        track = self.steady[:100] + self.steady[101:]
        self.times[101:] = [t + 400_000_000 for t in self.times[101:]]
        result = self.quality(track)
        self.assertEqual(result["max_gap_s"], 0.5)
        self.assertEqual(result["duration_s"], 15.4)
        self.assertEqual(result["flash_interval_cv"], "")
        self.assertEqual(result["motion_max_px"], 0)

    def test_jump_in_full_resolution_pixels(self):
        track = self.steady.copy()
        track[150] = (150, 350, 190, 80)
        result = self.quality(track)
        self.assertEqual(result["motion_max_px"], 20)
        self.assertEqual(result["motion_p90_px"], 0)
        self.assertLess(result["confidence_score"], 100)

    def test_sparse_erratic_track(self):
        track = [(i, 200 + i, 180 + 10 * (-1)**i, 12) for i in range(0, 301, 5)]
        result = self.quality(track)
        self.assertEqual(result["quality"], "low")
        self.assertGreaterEqual(result["confidence_score"], 0)

    def test_empty_clip_writes_both_headers(self):
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "scene.mp4"
            video.with_suffix(".csv").write_text("serial,ffmpeg_unix_ns\n1,0\n2,50000000\n")
            output = Path(tmp) / "detections.csv"
            images = [np.zeros((320, 640), dtype=np.uint8)] * 2
            with patch.object(sys, "argv", ["detect", str(video), "-o", str(output)]), \
                    patch.object(detector, "frames", return_value=images), patch("sys.stdout", new=io.StringIO()):
                detector.main()
            self.assertEqual(output.read_text().splitlines(), ["utc_time,u,v,track_id,observed"])
            report = Path(tmp) / "track_quality.csv"
            self.assertEqual(report.read_text().splitlines(), [",".join(detector.QUALITY_FIELDS)])

    def test_custom_report_matches_detection_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "scene.mp4"
            stamp_rows = [f"{i},{t}" for i, t in enumerate(self.times, 1)]
            video.with_suffix(".csv").write_text("serial,ffmpeg_unix_ns\n" + "\n".join(stamp_rows))
            output = Path(tmp) / "positions.csv"
            report = Path(tmp) / "scene_quality.csv"
            argv = ["detect", str(video), "-o", str(output), "--quality-output", str(report)]
            points = [[(200 + i, 180, 80), (900 - i, 70, 40)] for i in range(len(self.times))]
            with patch.object(sys, "argv", argv), patch.object(detector, "extract", return_value=points), \
                    patch("sys.stdout", new=io.StringIO()):
                detector.main()
            with output.open() as file:
                rows = list(csv.DictReader(file))
            with report.open() as file:
                summaries = list(csv.DictReader(file))
            self.assertEqual([s["track_id"] for s in summaries], ["T1", "T2"])
            for summary in summaries:
                count = sum(row["track_id"] == summary["track_id"] for row in rows)
                observed = sum(r["track_id"] == summary["track_id"] and r["observed"] == "True" for r in rows)
                self.assertEqual(observed, int(summary["observed_frames"]))
                self.assertEqual(count, int(summary["observed_frames"]) + int(summary["interpolated_frames"]))
            self.assertFalse((Path(tmp) / "track_quality.csv").exists())

    def test_quality_output_cannot_replace_inputs_or_detections(self):
        for path in ("input.mp4", "input.csv", "detections.csv"):
            with self.subTest(path=path), patch("sys.stderr", new=io.StringIO()) as stderr, \
                    patch.object(sys, "argv", ["detect", "input.mp4", "--quality-output", path]), \
                    self.assertRaises(SystemExit) as error:
                detector.main()
            self.assertEqual(error.exception.code, 2)
            self.assertIn("output", stderr.getvalue())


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
