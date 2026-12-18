"""Synthetic tests for the independent video timing audit."""

import csv
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_video_timing as timing  # noqa: E402


class VideoTimingTests(unittest.TestCase):
    def setUp(self):
        self.pts = np.arange(101) * 40.0
        start = 1_800_000_000_000_000_001
        self.rows = [(i+1, start + i*40_000_000, start + i*40_000_000 + 700_001) for i in range(101)]

    def run_audit(self, rows=None, pts=None, clocks=None):
        pts = self.pts if pts is None else pts
        return timing.audit(self.rows if rows is None else rows, pts,
                            [None] * len(pts) if clocks is None else clocks)

    def test_median_anchor_preserves_nanoseconds_and_variable_frame_intervals(self):
        epoch = 1_800_000_000_000_000_001
        elapsed = [0, 30_000_000, 60_000_000, 100_000_000, 140_000_000]
        # A first-frame clock error must not shift the whole video.
        pts = 725.25 + np.array(elapsed) / 1e6
        rows = [(i+1, epoch + dt + noise) for i, (dt, noise) in
                enumerate(zip(elapsed, [-800_000_000, 0, 0, 0, 1_000_000]))]
        aligned, stats = timing.anchor_pts(rows, pts)
        self.assertEqual(aligned, [epoch + dt for dt in elapsed])
        self.assertEqual(stats["first_utc"], timing.utc(epoch))
        self.assertEqual(stats["max_abs_shift_ms"], 800)
        self.assertEqual(stats["max_abs_shift_frame"], 1)
        self.assertEqual(stats["median_abs_shift_ms"], 0)

    def test_even_anchor_never_converts_absolute_epoch_to_float(self):
        start = 1_800_000_000_000_000_001
        times, _ = timing.anchor_pts([(1, start), (2, start+33_333_335)], np.array([0., 1000/30]))
        self.assertEqual(times, [start+1, start+33_333_334])

    def test_invalid_video_clock_cannot_be_anchored(self):
        rows = [(1, 100), (2, 200)]
        for pts in ([1], [1, 1], [2, 1], [1, np.nan], [0, 1e-8]):
            with self.subTest(pts=pts), self.assertRaises(ValueError):
                timing.anchor_pts(rows, np.array(pts))

    def test_pts_export_preserves_exact_source_rows_and_shared_frames(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = self.rows[:3]
            pts = np.array([80., 120., 161.])
            (root / "clip.csv").write_text("serial,ffmpeg_unix_ns\n" +
                                           "".join(f"{i},{t}\n" for i, t, _ in rows))
            detections = root / "detections.csv"
            stamp = timing.utc(rows[-1][1])
            raw = (f"utc_time,u,v,track_id,observed\n{stamp},2.00,3,T1,False\n"
                   f"{stamp},4,5,T2,True\n")
            detections.write_text(raw)
            argv = ["audit", str(root / "clip.mp4"), "--detections", str(detections), "--export-pts"]
            with patch.object(sys, "argv", argv), patch("sys.stdout", new=io.StringIO()), \
                    patch.object(timing, "read_video", return_value=(pts, [None]*3)):
                self.assertEqual(timing.main(), 0)
            self.assertEqual(detections.read_text(), raw)
            with (root / "detections_pts.csv").open(newline="") as stream:
                adjusted = list(csv.DictReader(stream))
            self.assertEqual(len(adjusted), 2)
            self.assertEqual(adjusted[0]["u"], "2.00")
            self.assertEqual([r["observed"] for r in adjusted], ["False", "True"])
            for record in adjusted:
                self.assertEqual(record["frame"], "3")
                self.assertEqual(record["csv_utc_time"], stamp)
                self.assertEqual(record["utc_time"], timing.utc(rows[-1][1] + 1_000_000))
            alignment = json.loads((root / "timing_summary.json").read_text())["pts_alignment"]
            self.assertEqual(alignment["max_abs_shift_ms"], 1.)

    def test_export_cannot_invent_sightings_for_legacy_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "detections.csv"
            header = "utc_time,u,v,track_id"
            stamp = timing.utc(self.rows[0][1])
            aligned, _ = timing.anchor_pts(self.rows, self.pts)
            path.write_text(header + "\n")
            empty = timing.attach_tracks({}, [], self.rows, path, aligned)
            self.assertEqual(empty, [[*header.split(","), "csv_utc_time", "frame"]])
            path.write_text(f"{header}\n{stamp},1,2,T1\n")
            result = timing.attach_tracks({}, [], self.rows, path, aligned)
            self.assertEqual(result[0], empty[0])
            self.assertEqual(result[1], [stamp, "1", "2", "T1", stamp, 1])
            path.write_text(f"{header},observed\n{stamp},1,2,T1,unknown\n")
            with self.assertRaisesRegex(ValueError, "invalid observed"):
                timing.attach_tracks({}, [], self.rows, path, aligned)

    def test_bad_alignment_does_not_export_or_clobber_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "clip.csv").write_text("serial,ffmpeg_unix_ns\n1,1000\n2,2000\n")
            output = root / "detections_pts.csv"
            detections = root / "detections.csv"
            detections.write_text("utc_time,u,v,track_id,observed\n")
            argv = ["audit", str(root / "clip.mp4"), "--export-pts", "--detections", str(detections)]
            with patch.object(sys, "argv", argv), patch("sys.stdout", new=io.StringIO()), \
                    patch.object(timing, "read_video", return_value=(self.pts, [None]*len(self.pts))):
                self.assertEqual(timing.main(), 1)
            self.assertFalse(output.exists())
            output.write_text("original")
            argv[-1] = str(output)
            with patch.object(sys, "argv", argv), patch("sys.stderr", new=io.StringIO()), \
                    self.assertRaises(SystemExit):
                timing.main()
            self.assertEqual(output.read_text(), "original")

    def test_clean_with_constant_offset(self):
        report, issues = self.run_audit(clocks=self.rows)
        self.assertEqual(issues, [])
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["embedded_records"], 101)
        offset = report["offsets"]["ffplay_minus_ffmpeg"]
        self.assertEqual(offset["median_ms"], 0.700001)
        self.assertIsNone(offset["trend_ms_per_minute"])

    def test_optional_clock(self):
        report, issues = self.run_audit([row[:2] for row in self.rows], clocks=self.rows)
        self.assertEqual(issues, [])
        self.assertNotIn("ffplay", report["intervals"])
        self.assertEqual(report["embedded_records"], 101)

    def test_host_stall_and_recovery_without_video_gap(self):
        i, stamp, play = self.rows[50]
        self.rows[50] = (i, stamp + 30_000_000, play)
        report, issues = self.run_audit()
        self.assertEqual(report["status"], "review")
        self.assertEqual(report["flag_counts"], {"ffmpeg_gap": 1, "ffmpeg_burst": 1})
        self.assertEqual([r["frame"] for r in issues], [51, 52])
        self.assertEqual(issues[0]["video_interval_ms"], 40)
        self.assertEqual(issues[0]["ffmpeg_interval_ms"], 70)

    def test_video_gap_and_offset_outlier(self):
        self.pts[80:] += 80
        report, issues = self.run_audit()
        self.assertEqual(report["flag_counts"]["video_gap"], 1)
        self.assertEqual(report["flag_counts"]["ffmpeg_elapsed_minus_video_outlier"], 21)
        self.assertEqual(issues[0]["frame"], 81)

    def test_serial_damage_and_misalignment(self):
        for delta, label in [(1, "gap"), (-1, "duplicate"), (-2, "backward")]:
            rows = self.rows.copy()
            rows[5] = (6 + delta, *rows[5][1:])
            report, _ = self.run_audit(rows)
            self.assertIn(f"serial_{label}", report["error_types"])
            self.assertEqual(report["offsets"], {})
        self.assertIn("missing_csv_row", self.run_audit(self.rows[:-1])[0]["error_types"])
        self.assertIn("missing_video_frame", self.run_audit(pts=self.pts[:-1])[0]["error_types"])

    def test_duplicate_and_backward_clocks(self):
        _, stamp, play = self.rows[40]
        self.rows[41] = (42, stamp, play - 1)
        self.pts[41] = self.pts[40]
        report, _ = self.run_audit()
        self.assertEqual(report["status"], "error")
        self.assertEqual(report["error_types"], ["ffmpeg_duplicate", "ffplay_backward", "video_duplicate"])

    def test_embedded_clock_mismatch_and_missing_data(self):
        clocks = self.rows.copy()
        s, a, b = clocks[7]
        clocks[7] = (s, a+1, b)
        clocks[8] = None
        report, issues = self.run_audit(clocks=clocks)
        self.assertEqual(report["embedded_records"], 100)
        self.assertEqual(report["error_types"], ["embedded_mismatch"])
        self.assertEqual([r["flags"] for r in issues], ["embedded_mismatch", "missing_embedded_clock"])

    def test_rate_estimate_uses_medians(self):
        pts = np.arange(3001) * 40.0
        rows = [(i+1, i*40_000_000, i*40_004_000) for i in range(len(pts))]
        rows[100] = (101, rows[100][1], rows[100][2] + 30_000_000)
        report, _ = self.run_audit(rows, pts)
        self.assertAlmostEqual(report["offsets"]["ffplay_minus_ffmpeg"]["trend_ms_per_minute"], 6, places=2)

    def test_showinfo_frame_association(self):
        lines = [
            "config in time_base: 1/90000, frame_rate: 25/1",
            "n: 0 pts: 0 pts_time:0",
            "side data UUID=00000000-0000-0000-0000-000000000000",
            "User Data=ff",
            "n: 1 pts: 3600 pts_time:0.04",
            "side data UUID=486f7374-4672-616d-6543-6c6f636b3031",
            "User Data=" + b"0002,0040,0050".hex(),
        ]
        pts, clocks = timing.parse_frames("[Parsed_showinfo_0 @ 123] " + line for line in lines)
        self.assertEqual(list(pts), [0, 40])
        self.assertEqual(clocks, [None, (2, 40, 50)])

    def test_damaged_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.csv"
            for data in ("serial,time\n1,5", "serial,ffmpeg_unix_ns\n1,5", "serial,ffmpeg_unix_ns\n1,5\n2,"):
                path.write_text(data)
                with self.assertRaises(ValueError):
                    timing.read_csv(path)

    def test_shared_anomaly_uses_exact_frame_time(self):
        self.pts[80:] += 80
        report, issues = self.run_audit()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "detections.csv"
            stamp = timing.utc(self.rows[80][1])
            path.write_text(f"utc_time,track_id\n{stamp},T1\n{stamp},T2\n")
            timing.attach_tracks(report, issues, self.rows, path)
            self.assertEqual(issues[0]["track_ids"], "T1|T2")
            self.assertEqual(report["tracks"]["T1"]["ffmpeg_elapsed_outliers"], 1)
            self.assertEqual(report["tracks"]["T2"]["flagged"], 1)
            self.assertEqual(report["flagged_frames"], 21)
            for data in (f"{stamp},T1\n{stamp},T1", f"{timing.utc(self.rows[80][1]+1)},T1"):
                path.write_text(f"utc_time,track_id\n{data}\n")
                with self.assertRaises(ValueError):
                    timing.attach_tracks(report, [], self.rows, path)

    def test_missing_showinfo_frame(self):
        with self.assertRaisesRegex(ValueError, "incomplete"):
            timing.parse_frames(["showinfo config in time_base: 1/90000", "showinfo n: 1 pts: 0"])

    def test_garbled_clock_is_never_silently_skipped(self):
        for data in ("303Output #0", b"1,2".hex()):
            lines = ["showinfo config in time_base: 1/90000", "showinfo n: 0 pts: 0",
                     "showinfo n: 1 pts: 3600", "showinfo UUID=" + timing.CLOCK_UUID,
                     "showinfo User Data=" + data]
            with self.assertRaisesRegex(timing.ClockParseError, "frame 2"):
                timing.parse_frames(lines)

    def test_retry_clock_parse_once_from_start(self):
        bad = timing.ClockParseError("incomplete record")
        good = (self.pts, self.rows)
        with patch.object(timing, "_read_video_once", side_effect=[bad, good]) as read, \
                patch("sys.stdout", new=io.StringIO()) as output:
            self.assertIs(timing.read_video("clip.mp4", "ffmpeg"), good)
            self.assertEqual(read.call_count, 2)
            self.assertIn("Retrying", output.getvalue())

    def test_missing_clock_payload_triggers_retry(self):
        lines = ["showinfo config in time_base: 1/90000",
                 "showinfo n: 0 pts: 0", "showinfo n: 1 pts: 3600",
                 "showinfo UUID=" + timing.CLOCK_UUID]
        for tail in ([], ["showinfo n: 2 pts: 7200"], ["showinfo UUID=other"]):
            with self.assertRaisesRegex(timing.ClockParseError, "frame 2"):
                timing.parse_frames(lines + tail)

    def test_clock_retry_is_bounded_and_other_errors_are_immediate(self):
        for error, count in ((timing.ClockParseError("bad clock"), 2), (ValueError("bad video"), 1)):
            with patch.object(timing, "_read_video_once", side_effect=error) as read, \
                    patch("sys.stdout", new=io.StringIO()), self.assertRaisesRegex(ValueError, str(error)):
                timing.read_video("clip.mp4", "ffmpeg")
            self.assertEqual(read.call_count, count)

    def test_reports_cannot_replace_inputs(self):
        argv = ["audit", "clip.mp4", "--timestamps", "timing_issues.csv"]
        with patch.object(sys, "argv", argv), patch("sys.stderr", new=io.StringIO()) as stderr, \
                self.assertRaises(SystemExit):
            timing.main()
        self.assertIn("overwrite an input", stderr.getvalue())

    def test_cli_reports_error_without_modifying_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path = folder / "video.csv"
            source = "serial,ffmpeg_unix_ns\n1,1000\n3,1001\n"
            path.write_text(source)
            args = ["audit", str(folder / "video.mp4")]
            with patch.object(sys, "argv", args), patch("sys.stdout", new=io.StringIO()), \
                    patch.object(timing, "read_video", return_value=(np.array([0, 40]), [None, None])):
                self.assertEqual(timing.main(), 1)
            self.assertEqual(path.read_text(), source)
            self.assertEqual(json.loads((folder / "timing_summary.json").read_text())["status"], "error")
            with (folder / "timing_issues.csv").open() as file:
                self.assertIn("serial_gap", next(csv.DictReader(file))["flags"])


if __name__ == "__main__":
    unittest.main()
