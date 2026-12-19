"""Synthetic checks for long-recording track continuity and review sampling."""
import csv

import pytest

pytest.importorskip("av")
pytest.importorskip("cv2")

from camera.daytime_batch import atomic_json, match_overlapping, spatial_link, stitch  # noqa: E402


def test_stitch_retains_identity_and_core_rows(tmp_path):
    sec = 1_000_000_000
    a = [[i * sec, 100 + i, 200, True] for i in range(8, 15)]
    b = [[i * sec, 101 + i, 200, True] for i in range(9, 17)]
    other = [[i * sec, 600, 200 + i, True] for i in range(12, 17)]
    assert match_overlapping({"T1": a}, {"T4": b, "T5": other}) == {"T4": "T1"}
    atomic_json(tmp_path / "window_0000.json", {
        "start": 0, "end": 12, "core_frames": 12, "first": 0, "last": 11 * sec,
        "tracks": {"T1": a},
    })
    atomic_json(tmp_path / "window_0001.json", {
        "start": 12, "end": 20, "core_frames": 8, "first": 12 * sec, "last": 19 * sec,
        "tracks": {"T4": b, "T5": other},
    })
    summary = stitch(tmp_path, 2)
    assert summary == {"decoded_frames": 20, "tracks": 2, "rows": 14, "observed_rows": 14, "flagged_frames": 0}
    with (tmp_path / "detections.csv").open(newline="") as file:
        rows = list(csv.DictReader(file))
    first = [row for row in rows if row["track_id"] == "T1"]
    assert len(first) == 9
    assert [row["video_time_s"] for row in first] == [f"{i}.000000000" for i in range(8, 17)]


def test_review_samples_only_observed_rows():
    pytest.importorskip("PIL.Image")
    from camera.daytime_track_review import sample_rows

    rows = [{"observed": value, "frame": i} for i, value in enumerate(["True", "False", "True", "True"])]
    assert [row["frame"] for row in sample_rows(rows)] == [0, 2, 3]


def test_review_summary_requires_every_track(tmp_path):
    pytest.importorskip("PIL.Image")
    from camera.daytime_track_review import summarize_review

    detections = tmp_path / "detections.csv"
    labels = tmp_path / "labels.csv"
    detections.write_text("track_id,observed\nT1,True\nT2,True\nT3,True\n", encoding="utf-8")
    labels.write_text("track_id,visual_label\nT1,aircraft\nT2,uncertain\n", encoding="utf-8")
    with pytest.raises(ValueError, match="incomplete"):
        summarize_review(detections, labels)
    with labels.open("a", encoding="utf-8") as file:
        file.write("T3,non_aircraft\n")
    assert summarize_review(detections, labels) == {
        "tracks": 3, "aircraft": 1, "non_aircraft": 1, "uncertain": 1,
        "visually_confirmed_fraction": 1 / 3,
    }


def test_spatial_link_matches_existing_assignments():
    import numpy as np
    from verify.detect_aircraft import link, moving

    rng = np.random.default_rng(21)
    points = []
    for i in range(160):
        lights = [(float(x), float(y), 24) for x, y in rng.uniform(0, 256, (40, 2))]
        if i % 23 < 19:
            lights.append((20 + i * .7, 120 + i * .1, 50))
        if i % 31 < 20:
            lights.append((200 - i * .8, 80 - i * .1, 40))
        points.append(lights)
    assert spatial_link(points, 30) == link(points, 30)
    assert spatial_link(iter(points), 30, accepted_only=True) == [track for track in link(points, 30) if moving(track, 30)]
