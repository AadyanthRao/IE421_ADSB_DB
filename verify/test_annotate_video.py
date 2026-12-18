"""Review video tests. The drawing and timing checks do not require an installed encoder."""

import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import pytest

pytest.importorskip("PIL", reason="the review video needs Pillow (requirements-dev.txt)")
from PIL import Image  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import annotate_video as video  # noqa: E402
import detect_aircraft as detector  # noqa: E402


class AnnotationTests(unittest.TestCase):
    def setUp(self):
        self.info = [{"track_id": "T1", "quality": "high", "confidence_score": 88.5}]
        self.stamp = "2026-12-15T01:23:43.346789123Z"

    def test_original_observations_and_exact_timestamps(self):
        # All three display timestamps round down to the same millisecond.
        times = [1_000_000_001, 1_000_000_101, 1_000_000_201]
        tracks = [[(0, 140, 150, 80), (2, 160, 130, 80)]]
        rows = detector.rows(tracks, times)
        frames = video.index_frames(list(map(detector.utc, times)), rows)
        self.assertEqual(frames, [{"T1": (140, 150, True)}, {"T1": (150, 140, False)}, {"T1": (160, 130, True)}])

    def test_ring_does_not_cover_target_and_estimate_is_distinct(self):
        images = []
        for observed in (True, False):
            overlay = video.Overlay(self.info, 25, 100)
            image = Image.new("RGB", (1920, 1080))
            image.putpixel((330, 440), (255, 255, 255))
            overlay.draw(image, 0, self.stamp, {"T1": (330, 440, observed)})
            self.assertEqual(image.getpixel((330, 440)), (255, 255, 255))
            images.append(image.crop((311, 421, 350, 460)).tobytes())
        self.assertNotEqual(images[0], images[1])

    def test_trail_length_and_disappearance(self):
        overlay = video.Overlay(self.info, 2, 10)
        for i in range(10):
            image = Image.new("RGB", (1920, 1080))
            overlay.draw(image, i, self.stamp, {"T1": (300 + 10*i, 350, True)})
        self.assertEqual(len(overlay.trails["T1"]), 8)
        self.assertEqual(image.getpixel((390, 350)), (0, 0, 0))
        self.assertNotEqual(image.getpixel((350, 350)), (0, 0, 0))
        empty = Image.new("RGB", (1920, 1080))
        overlay.draw(empty, 10, self.stamp, {})
        self.assertFalse(overlay.trails)
        self.assertEqual(empty.getpixel((350, 350)), (0, 0, 0))

    def test_labels_choose_open_side_and_stay_on_screen(self):
        for x, y in ((0, 0), (1919, 0), (0, 1079), (1919, 1079)):
            left, top, right, bottom = video.label_box(x, y, [])
            self.assertTrue(0 <= left < right < 1920)
            self.assertTrue(54 < top < bottom < 1005)
        occupied = [(520, 420, 720, 600)]
        self.assertLess(video.label_box(500, 500, occupied)[2], 520)

    def test_edge_detail_keeps_light_centered(self):
        image = Image.new("RGB", (1920, 1080))
        image.putpixel((2, 300), (255, 255, 255))
        crop = video.inset(image, 2, 300)
        self.assertEqual(crop.size, (264, 150))
        self.assertEqual(crop.getpixel((133, 76)), (255, 255, 255))

    def test_presentation_rate_handles_reordered_packets(self):
        packet_info = "#tb 0: 1/1000\n0,0,100,40\n0,40,180,40\n0,80,140,40\n"
        result = subprocess.CompletedProcess([], 0, stdout=packet_info)
        with patch.object(video.subprocess, "run", return_value=result):
            self.assertEqual(video.frame_rate("ffmpeg", "clip.mp4", 3), 25)
            with self.assertRaisesRegex(ValueError, "one timed video packet"):
                video.frame_rate("ffmpeg", "clip.mp4", 4)

    def test_output_cannot_overwrite_source_or_csv(self):
        for output in ("clip.mp4", "clip.csv", "detections.csv", "track_quality.csv"):
            args = ["detect", "clip.mp4", "--annotated-video", output]
            with patch.object(sys, "argv", args), patch("sys.stderr", new=io.StringIO()) as stderr, \
                    self.assertRaises(SystemExit):
                detector.main()
            self.assertIn("output", stderr.getvalue())

    def test_truncated_input_preserves_previous_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "test.mp4"
            output.write_bytes(b"prior output")
            with patch.object(video, "frame_rate", return_value=25), patch.object(video.subprocess, "Popen") as popen:
                popen.return_value.__enter__.return_value.stdout = io.BytesIO(b"short")
                with self.assertRaisesRegex(ValueError, "truncated video frame"):
                    video.render("test.mp4", output, "ffmpeg", "libx264", [self.stamp], [], [])
                # A private temporary directory would leave a restricted ACL on Windows.
                staged = Path(popen.call_args_list[1].args[0][-1])
                self.assertEqual(staged.parent, output.parent)
                self.assertNotEqual(staged, output)
                self.assertFalse(staged.exists())
            self.assertEqual(output.read_bytes(), b"prior output")

    def test_quality_modes(self):
        cpu = video.encoder_options("libx264")
        gpu = video.encoder_options("h264_nvenc")
        self.assertIn("-crf", cpu)
        self.assertIn("-cq", gpu)
        self.assertEqual(gpu[gpu.index("-b:v") + 1], "0")
        self.assertNotIn("-cq", video.encoder_options("h264_mf"))


if __name__ == "__main__":
    unittest.main()
