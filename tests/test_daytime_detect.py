"""Daytime CSV and native-coordinate checks with synthetic data."""
import numpy as np
import pytest

pytest.importorskip("av")
pytest.importorskip("cv2")

from camera.daytime_detect import candidates, detection_rows  # noqa: E402


def test_native_centroid():
    background = np.full((50, 100), 150, dtype=np.uint8)
    frame = background.copy()
    frame[20:23, 60:65] = 100
    assert candidates(frame, background, 50) == [(62, 21, 50)]
    frame[30:33, 20:25] = 100
    assert candidates(frame, background, 50, max_candidates=1) is None
    assert len(candidates(frame, background, 50, max_candidates=2)) == 2


def test_timing_and_observed_flags():
    tracks = [[(0, 10, 20, 50), (2, 14, 24, 50)]]
    times = [5_000_000_001, 5_033_456_789, 5_070_000_000]
    rows = detection_rows(tracks, times)
    assert rows[1] == ("5.033456789", 12, 22, "T1", False)
    assert [row[4] for row in rows] == [True, False, True]
    assert detection_rows(tracks, times, 1_000_000_000)[1] == (
        "1970-01-01T00:00:06.033456789Z", 12, 22, "T1", False)


def test_daytime_overlay_keeps_source_visible():
    image_module = pytest.importorskip("PIL.Image")
    from camera.daytime_overlay import DaytimeOverlay

    overlay = DaytimeOverlay([[(0, 100, 25, 40), (2, 120, 25, 40)]], 30, 3)
    image = image_module.new("RGB", (1920, 1080), "white")
    canvas = overlay.draw(image, 1, "5.033456789", [("5.033456789", 110, 25, "T1", False)])
    assert canvas.size == (1920, 1080)
    assert overlay.coverage["T1"] == 2/3
    assert canvas.getpixel((1000, 65)) == (255, 255, 255)
    assert canvas.getpixel((1000, 10)) != (255, 255, 255)


def test_faint_review_candidates_and_motion():
    from camera.daytime_review import faint_candidates, sustained

    background = np.full((50, 100), 150, dtype=np.uint8)
    frame = background.copy()
    frame[20:23, 60:65] = 143
    assert faint_candidates(frame, background) == [(62, 21, 7)]
    assert not candidates(frame, background, 50)
    track = [(i, 100 + i, 100, 7) for i in range(181)]
    assert sustained(track, 30)
    assert not sustained([(i, 100, 100, 7) for i in range(181)], 30)
