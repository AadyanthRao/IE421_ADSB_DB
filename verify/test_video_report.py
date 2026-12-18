"""Offline video review checks using fabricated CSVs and no video decoder."""

import csv
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import video_report as report  # noqa: E402


class ReportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.times = [1_800_000_000_000_000_001 + i * 40_000_000 for i in range(9)]
        self.source = self.folder / "clip.csv"
        self.write("clip.csv", ["serial", "ffmpeg_unix_ns"], list(enumerate(self.times, 1)))
        self.rows = [[report.detect_aircraft.utc(self.times[i]), 100 + i, y, name]
                     for name, y, start in (("T1", 10, 0), ("T2", 40, 3)) for i in range(start, start + 5)]
        self.headers = ["utc_time", "u", "v", "track_id"]
        self.write("detections.csv", self.headers, self.rows)
        self.fields = ["track_id", "observed_frames", "interpolated_frames", "confidence_score", "quality", "max_gap_s"]
        self.quality = [["T1", 5, 0, 95, "high", 0], ["T2", 3, 2, 52, "low", 0.12]]
        self.write("track_quality.csv", self.fields, self.quality)

    def write(self, name, header, rows):
        with (self.folder / name).open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(header)
            writer.writerows(rows)

    def timing(self):
        audit = {"status": "review", "csv_rows": 9, "video_frames": 9, "embedded_records": 9,
                 "flagged_frames": 5, "flag_counts": {report.OUTLIER: 4, "ffplay_gap": 1},
                 "nominal_interval_ms": 40, "intervals": {"ffmpeg": {"max_ms": 85, "max_ending_frame": 4}},
                 "offsets": {"ffmpeg_elapsed_minus_video": {"trend_ms_per_minute": None}}}
        (self.folder / "timing_summary.json").write_text(json.dumps(audit))
        self.write("timing_issues.csv", ["frame", "ffmpeg_unix_ns", "flags"],
                   [[i, self.times[i-1], report.OUTLIER if i != 2 else "ffplay_gap"] for i in (2, 3, 4, 5, 9)])

    def build(self, ref=None):
        return report.build(self.source, self.folder, ref)

    def test_overlapping_tracks_count_once(self):
        self.timing()
        r = self.build()
        self.assertEqual((r["active_frames"], r["observed"], r["interpolated"]), (8, 8, 2))
        self.assertEqual(r["timing"]["active_flagged"], 4)
        self.assertEqual(r["timing"]["active_outliers"], 3)
        self.assertEqual([t["id"] for t in r["tracks"]], ["T2", "T1"])
        self.assertEqual([t["outliers"] for t in r["tracks"]], [2, 3])
        runs = r["timing"]["runs"]
        self.assertEqual([(s["first"], s["last"]) for s in runs], [(3, 3), (4, 5), (9, 9)])
        self.assertEqual(runs[1]["tracks"], ["T1", "T2"])
        self.assertEqual(runs[2]["tracks"], [])

    def test_observed_column_is_checked_against_quality(self):
        flagged = [row + [i < 8] for i, row in enumerate(self.rows)]
        self.write("detections.csv", self.headers + ["observed"], flagged)
        self.assertEqual(self.build()["observed"], 8)
        for value in ("", "1", "False"):
            flagged[0][-1] = value
            self.write("detections.csv", self.headers + ["observed"], flagged)
            with self.assertRaisesRegex(ValueError, "observed"):
                self.build()

    def test_optional_inputs(self):
        r = self.build()
        self.assertIsNone(r["timing"])
        self.assertIsNone(r["reference"])
        self.assertFalse(r["video"])
        self.assertNotIn("outliers", r["tracks"][0])

    def test_no_candidates(self):
        self.write("detections.csv", self.headers, [])
        self.write("track_quality.csv", self.fields, [])
        self.assertEqual(self.build()["active_frames"], 0)

    def test_reference_metrics(self):
        self.write("reference.csv", self.headers, [[t, x+3, y+4, "A"] for t, x, y, _ in self.rows[:5]])
        ref = self.build(self.folder / "reference.csv")["reference"]
        self.assertEqual(ref["matches"], {"T1": "A"})
        self.assertEqual(ref["unmatched"], ["T2"])
        self.assertEqual(ref["median_error_px"], 5)
        with self.assertRaises(ValueError):
            self.build(self.folder / "detections.csv")

    def test_no_reference_matches(self):
        self.write("reference.csv", self.headers, [[t, x+300, y, "Z"] for t, x, y, _ in self.rows[:5]])
        ref = self.build(self.folder / "reference.csv")["reference"]
        self.assertIsNone(ref["median_error_px"])
        self.assertEqual(ref["missed"], ["Z"])

    def test_inconsistent_detection_rows(self):
        for rows in (self.rows + self.rows[:1], self.rows[1:], [["bad", 0, 0, "T1"]], [["bad", -1, 0, "T1"]]):
            self.write("detections.csv", self.headers, rows)
            with self.assertRaises(ValueError):
                self.build()

    def test_invalid_quality_csv(self):
        for rows in (self.quality[:1], self.quality * 2, [["T1", 5, 0, "nan", "low", 0]]):
            self.write("track_quality.csv", self.fields, rows)
            with self.assertRaises(ValueError):
                self.build()

    def test_failed_timing_audit_disables_association(self):
        self.timing()
        (self.folder / "timing_summary.json").write_text('{"status":"error","error_types":["serial_gap"]}')
        r = self.build()
        self.assertEqual(r["timing"]["errors"], ["serial_gap"])
        self.assertNotIn("flagged", r["tracks"][0])

    def test_missing_or_misaligned_audit(self):
        self.timing()
        path = self.folder / "timing_issues.csv"
        path.write_text(path.read_text().replace(str(self.times[1]), str(self.times[1]+1)))
        with self.assertRaisesRegex(ValueError, "misaligned"):
            self.build()
        path.unlink()
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.build()

    def test_offline_report_embeds_identical_safe_data(self):
        self.timing()
        r = self.build()
        r["source"] = "</script><script>bad()</script>"
        report.write_reports(r, self.folder)
        page = (self.folder / "video_quality.html").read_text(encoding="utf-8")
        self.assertNotIn(r["source"], page)
        payload = page.split('id="data">')[1].split('</script>')[0]
        self.assertEqual(json.loads(payload), r)
        self.assertEqual(json.loads((self.folder / "video_quality.json").read_text()), r)


if __name__ == "__main__":
    unittest.main()
