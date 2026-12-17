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

### Rejecting false motion

The detector checks the original sightings before filling gaps or computing confidence.
It rejects three common patterns in fixed-camera footage.

- **Switches between fixed lights.** If a dark gap divides a track into just two tight groups of
  sightings, the straight line between them could be entirely due to interpolation.
- **Lights flashing in sequence.** The tracker compares travel within each visible burst to the
  speed suggested by neighboring bursts. It rejects a track if at least three bursts appear
  stationary and they account for at least 80% of the bursts with enough data to measure motion.
- **Repeated sweeps.** A light that moves back and forth over the same small area can look like
  an aircraft for part of a cycle. The detector checks the distance traveled across half-second
  groups and looks for four crossings between opposite ends within ten seconds. For the crossing
  check it also examines the original peaks up to six seconds before and after the track, since
  filtering out persistent lights can split a repeated movement into fragments.

These rules allow a single U-turn and intermittent strobes. They can miss an aircraft visible
in just two short flashes or one that repeatedly retraces the same path. A low quality score
alone never excludes a track. No radio or landmark information enters these checks.

### Frame coverage and limitations

Every frame between a track's first and last sightings gets a row. Positions between flashes are **estimates**
interpolated by frame index across linked gaps of up to three seconds at the clip's average frame rate.
UTC always comes directly from the frame CSV. The console shows the frame range and observed count for each ID.

This is a moving-light detector for fixed, landscape 3840×2160 night recordings with a visible skyline.
It ignores the top 5% to avoid overlays. Dim, stationary, overlapping or obscured aircraft may be missed.
A moving reflection or a car above an incorrectly estimated skyline can still produce a false track.
Daylight and moving cameras are outside the tested use case.

## Review track quality

The same command also writes `track_quality.csv` beside the detections. For multiple videos in one
directory, give each run a different `--quality-output PATH` and `-o PATH` to avoid overwriting reports.
Join the two files on `track_id` within a clip. Only the original light sightings contribute evidence.
The four-column detections file includes interpolated positions and lacks contrast measurements,
so generating the report requires rerunning the detector on the original video.

Sort by `confidence_score` ascending to review the weakest tracks first. This is a heuristic
measure of tracking quality on a 0–100 scale. It cannot establish whether a light belongs to an
aircraft. A reflection moving smoothly could score highly, and a real aircraft seen only between
clouds could score poorly. No score changes a track's ID or removes any detections.

Each component scales linearly from zero to full credit and is clipped to that range.
The score is 100 times the weighted mean of the available components, rounded to one decimal.
The initial review bands are **high** (80 or more), **medium** (55 to below 80) and **low** (below 55).
These thresholds and weights have not been calibrated against labeled footage.

| Evidence | Weight | Zero credit | Full credit |
| --- | ---: | --- | --- |
| Duration between first and last sightings | 15 | 0 s | 10 s |
| Direct sightings as a fraction of all frames in the track | 25 | 0 | 1 |
| Median brightness above the local surroundings, in 8-bit luma levels | 15 | 8 | 60 |
| 90th percentile of local motion errors | 15 | 8 px | 0 px |
| Largest local motion error | 10 | 24 px | 0 px |
| Longest interval spanning missing frames | 10 | 3 s | 0 s |
| Variation in time between flash bursts, when available | 10 | 1 | 0 |

For motion, predict each interior sighting from its neighbors by linear interpolation at the
corresponding frame index. The distance to the actual sighting is measured in full-resolution
pixels. This measures local consistency, which differs from error against a reference.

The timing measures use the frame CSV. `max_gap_s` measures elapsed time between sightings
with at least one missing frame between them. A gap of at least 0.2 s starts a new burst.
`flash_interval_cv` is the population standard deviation of the intervals between those burst
starts divided by their mean. With fewer than three complete intervals the field is blank
and the other six weights are normalized to sum to 100%. Steady lights can earn full credit.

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
