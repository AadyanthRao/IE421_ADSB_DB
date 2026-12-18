"""Batch orchestration tests with tiny synthetic inputs and a stub for the video pipeline."""

from contextlib import redirect_stdout
import csv
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import batch_video as batch  # noqa: E402


def fake_pipeline(video, stamps, folder, ffmpeg, encoder):
    for name in batch.BASE_FILES:
        (folder / name).write_bytes(b"fixture")
    if encoder:
        (folder / "annotated.mp4").write_bytes(b"rendered")
    report = {"frame_count": 2, "tracks": [], "observed": 0, "interpolated": 0,
              "timing": {"status": "review", "active_outliers": 0}}
    (folder / "video_quality.json").write_text(json.dumps(report), encoding="utf-8")


class BatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name).resolve() / "inputs"
        self.root = self.source / "results"
        self.video = self.clip("night.mp4")
        self.pipeline = self.enterContext(patch.object(batch, "process", side_effect=fake_pipeline))
        self.enterContext(redirect_stdout(io.StringIO()))

    def clip(self, name):
        path = self.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"clip")
        path.with_suffix(".csv").write_text("serial,ffmpeg_unix_ns\n1,100\n2,200\n", encoding="utf-8")
        return path

    def process(self, **options):
        return batch.batch(self.source, self.root, "ffmpeg", **options)

    def test_nested_same_name_and_generated_files(self):
        self.clip("sub/night.mp4")
        self.clip("other/NIGHT.MP4")
        for name in ("annotated.mp4", "sub/annotated_preview.mp4", ".hidden.mp4", ".hidden/x.mp4",
                     "pending.mp4.part", "archive/prior.mp4"):
            self.clip(name)
        (self.source / "archive/.ie421-batch").touch()
        rows = self.process()
        self.assertEqual([r["recording"] for r in rows], ["night.mp4", "other/NIGHT.MP4", "sub/night.mp4"])
        self.assertEqual(len({r["report"] for r in rows}), 3)
        self.clip("results/already.mp4")
        self.assertEqual([r["status"] for r in self.process()], ["cached"] * 3)
        self.assertEqual(self.pipeline.call_count, 3)

    def test_preflight_checks_missing_serial_and_optional_clock_without_writing(self):
        self.clip("a.mp4").with_suffix(".csv").unlink()
        self.clip("b.mp4").with_suffix(".csv").write_text("serial,ffmpeg_unix_ns\n1,100\n3,200\n")
        self.clip("c.mp4").with_suffix(".csv").write_text("serial,ffmpeg_unix_ns,ffplay_unix_ns\n1,1,x\n2,2,y\n")
        self.clip("d.mp4").with_suffix(".csv").write_text("serial,ffmpeg_unix_ns\n1,200\n2,200\n")
        rows = self.process(dry_run=True)
        self.assertEqual([r["status"] for r in rows], ["failed"] * 4 + ["ready"])
        self.assertFalse(self.root.exists())
        self.pipeline.assert_not_called()

    def test_resume_and_force_keep_original(self):
        first = self.process()[0]
        self.assertEqual(first["timing"], "review")
        self.assertEqual(first["tracks"], 0)
        self.assertEqual(self.process(dry_run=True)[0]["status"], "cached")
        second = self.process(force=True)[0]
        self.assertNotEqual(first["report"], second["report"])
        self.assertTrue((self.root / first["report"]).is_file())
        self.assertEqual(self.process()[0]["report"], second["report"])
        self.assertEqual(self.pipeline.call_count, 2)

    def test_source_changes_reprocess(self):
        reports = [self.process()[0]["report"]]
        self.video.with_suffix(".csv").write_text("serial,ffmpeg_unix_ns\n1,100\n2,201\n")
        reports.append(self.process()[0]["report"])
        self.video.write_bytes(b"longer video")
        reports.append(self.process()[0]["report"])
        self.assertEqual(len(set(reports)), 3)

    def test_modified_output_and_invalid_manifest(self):
        for filename in ("detections.csv", "detections_pts.csv", "complete.json", "video_quality.json"):
            row = self.process()[0]
            path = (self.root / row["report"]).with_name(filename)
            path.write_bytes(b"changed")
            self.assertEqual(self.process()[0]["status"], "processed")
            self.assertEqual(path.read_bytes(), b"changed")

    def test_annotation_is_optional_and_verified(self):
        self.process()
        row = self.process(encoder="libx264")[0]
        self.assertEqual(row["status"], "processed")
        self.assertEqual(self.process(encoder="libx264")[0]["status"], "cached")
        (self.root / row["report"]).with_name("annotated.mp4").unlink()
        self.assertEqual(self.process(encoder="libx264")[0]["status"], "processed")
        self.assertEqual(self.process(encoder="h264_nvenc")[0]["status"], "processed")
        self.assertEqual(self.process()[0]["status"], "cached")

    def test_failed_clip_continues_and_only_retries_failure(self):
        self.clip("a.mp4")

        def fail_first(video, *args):
            if video.name == "a.mp4":
                raise ValueError("decode error")
            fake_pipeline(video, *args)

        self.pipeline.side_effect = fail_first
        rows = self.process()
        self.assertEqual([r["status"] for r in rows], ["failed", "processed"])
        self.assertIn("decode error", (self.root / "index.html").read_text(encoding="utf-8"))
        self.assertEqual(len(list(self.root.glob("*/complete.json"))), 1)
        self.pipeline.side_effect = fake_pipeline
        self.assertEqual([r["status"] for r in self.process()], ["processed", "cached"])

    def test_input_changed_mid_run_never_cached(self):
        def mutate(*args):
            fake_pipeline(*args)
            self.video.write_bytes(b"downloading")

        self.pipeline.side_effect = mutate
        self.assertIn("changed during run", self.process()[0]["error"])
        self.assertFalse(list(self.root.glob("*/complete.json")))
        self.pipeline.side_effect = fake_pipeline
        self.assertEqual(self.process()[0]["status"], "processed")

    def test_interrupt_leaves_previous_result_reusable(self):
        self.clip("second.mp4")

        def interrupt(video, *args):
            if video.name == "second.mp4":
                raise KeyboardInterrupt()
            fake_pipeline(video, *args)

        self.pipeline.side_effect = interrupt
        with self.assertRaises(KeyboardInterrupt):
            self.process()
        self.assertTrue((self.root / "index.html").is_file())
        self.pipeline.side_effect = fake_pipeline
        self.assertEqual([r["status"] for r in self.process()], ["cached", "processed"])

    def test_protect_inputs_and_unrelated_files(self):
        self.root.mkdir()
        index = self.root / "index.html"
        index.write_text("keep")
        for target in (self.source, self.source.parent, self.root):
            with self.assertRaises(ValueError):
                batch.batch(self.source, target, "ffmpeg")
        self.assertEqual(index.read_text(), "keep")
        self.pipeline.assert_not_called()

    def test_dry_run_exit_code_and_empty_source(self):
        self.video.unlink()
        with self.assertRaisesRegex(ValueError, "no source MP4"):
            self.process(dry_run=True)
        self.clip("valid.mp4")
        with patch.object(sys, "argv", ["batch_video.py", str(self.source), "-o", str(self.root), "--dry-run"]):
            self.assertEqual(batch.main(), 0)
            (self.source / "no_times.mp4").touch()
            self.assertEqual(batch.main(), 1)
        self.assertFalse(self.root.exists())

    def test_escape_names_and_errors(self):
        self.root.mkdir()
        batch.write_index(self.root, [{"recording": "=A&B.mp4", "status": "processed",
                                      "report": "=A&B #1/video_quality.html"},
                                     {"recording": "bad.mp4", "status": "failed", "error": "+<script>"}])
        html = (self.root / "index.html").read_text(encoding="utf-8")
        self.assertIn("=A&amp;B.mp4", html)
        self.assertIn("%3DA%26B%20%231/video_quality.html", html)
        self.assertNotIn("<script>", html)
        with (self.root / "batch_summary.csv").open(encoding="utf-8", newline="") as stream:
            good, bad = csv.DictReader(stream)
        self.assertEqual(good["recording"], "'=A&B.mp4")
        self.assertTrue(good["report"].startswith("./"))
        self.assertEqual(bad["error"], "'+<script>")


class PipelineTests(unittest.TestCase):
    def test_audit_failure_reports_reason_and_skips_quality_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            summary = {"status": "error", "error_types": ["embedded_mismatch"]}
            (folder / "timing_summary.json").write_text(json.dumps(summary))
            with patch.object(batch, "run_step", side_effect=[None, ValueError("exit code 1")]), \
                    patch.object(batch.video_report, "build") as build:
                with self.assertRaisesRegex(ValueError, "embedded_mismatch"):
                    batch.process(folder / "night.mp4", folder / "night.csv", folder, "ffmpeg", None)
                build.assert_not_called()


if __name__ == "__main__":
    unittest.main()
