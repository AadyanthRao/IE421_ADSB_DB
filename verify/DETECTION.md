# Night aircraft detection

Run from the repository root with Python 3.12+, NumPy from the project requirements, and FFmpeg on PATH.
Keep the frame CSV beside the MP4 with the same basename. Use the output path for **your own** predictions.
Keep any reference CSV in a separate location.

```sh
python verify/detect_aircraft.py ../IE421-video/20261214T192114.916818175_android.mp4 -o ../IE421-video/detections.csv
```

Use `--timestamps PATH` for a differently named frame CSV, or `--ffmpeg PATH` for an FFmpeg executable outside PATH.
The detector reads one video and its timestamps. No camera calibration, radio input, reference positions or target count are required.

## Output

The frame CSV must have one-based consecutive `serial` and strictly increasing `ffmpeg_unix_ns`.
The command checks that the decoded frame count agrees before writing the output.
Each row contains `utc_time,u,v,track_id` with UTC from the corresponding frame, full-size pixel coordinates
measured from the upper left, and an ID such as `T1` local to that clip. IDs need not agree across different detectors.

FFmpeg supplies half-resolution luma for every frame. The detector estimates the skyline from persistent spatial
texture in the first frame, checks local contrast and uses a brightness-weighted centroid for each light.
It counts how often each neighborhood lights up to remove fixed lights, including those that flicker.
It predicts motion between observations and assigns each light at most once per frame. Tracks must persist
for at least 1.5 seconds with at least 20 sightings, show substantial motion and pass contrast and continuity checks.

Every frame between a track's first and last sightings gets a row. Positions between flashes are **estimates**
interpolated by frame index across linked gaps of up to three seconds at the clip's average frame rate.
UTC always comes directly from the frame CSV. The console shows the frame range and observed count for each ID.

This is a moving-light detector for fixed, landscape 3840×2160 night recordings with a visible skyline.
It ignores the top 5% to avoid overlays. Dim, stationary, overlapping or obscured aircraft may be missed.
A moving reflection or a car above an incorrectly estimated skyline can still produce a false track.
Daylight and moving cameras are outside the tested use case.

## Check against an independent reference

```sh
python verify/score_detections.py /path/to/sahil/detections.csv ../IE421-video/detections.csv
python verify/test_detect_aircraft.py -v
```

Both CSVs use the same four columns. The scorer pairs a reference time with the nearest unused predicted
time within 20 ms in chronological order. A pair of tracks is eligible if at least three paired frames
are within 20 full-resolution pixels and those hits cover both 20% of all reference rows for that aircraft
and 50% of paired frames. Use `--ms` and `--radius` to vary the time and distance tolerances.

The scorer finds a maximum number of one-to-one track matches and reports unmatched predictions
as false tracks relative to the reference. The typical error is the median Euclidean distance over
all time-paired frames of matched tracks, including distances beyond the threshold.
An unmatched prediction merits review because the reference may be incomplete.
