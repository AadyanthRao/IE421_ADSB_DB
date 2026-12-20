# camera/ — checking the radio against a camera

A camera at the same window sees the aircraft the radio hears. These tools
place radio positions in the camera's picture, and find aircraft in video.

| File | What it does |
|---|---|
| `camera_model.py` | Camera geometry: where a point in the sky lands in the picture. |
| `camera_check.py` | Survey, predict, calibrate and verify: compare radio positions with what a camera sees. |
| `example_camera.json` | An example camera description. The real camera's position is not published. |
| `daytime_detect.py` | Finds small dark moving shapes in a short piece of daytime video. |
| `daytime_batch.py` | Runs the detector over a whole recording in resumable pieces. |
| `daytime_review.py`, `daytime_track_review.py` | Make contact sheets for looking at what the detector found. |
| `daytime_overlay.py` | Draws the review overlay used for the example clips. |
| `examples/` | Two short annotated clips from Dec 9 with their track files. |

The night detector and the matching of video to radio are in
[verify/](../verify/README.md) (`detect_aircraft.py`, `video_match.py`).

Method and results: [docs/daytime-detection.md](../docs/daytime-detection.md),
[verify/VIDEO_MATCH.md](../verify/VIDEO_MATCH.md). In daylight only about 3%
of what the detector finds is an aircraft, and those tracks have not yet been
matched to the radio.
