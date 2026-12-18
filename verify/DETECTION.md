# Night aircraft detection

Run from the repository root with Python 3.12+, NumPy from the project requirements, and FFmpeg on PATH.
Keep the frame CSV beside the MP4 with the same basename. Use the output path for **your own** predictions.
Keep any reference CSV in a separate location.

```sh
python verify/detect_aircraft.py ../IE421-video/20261214T192114.916818175_android.mp4 -o ../IE421-video/detections.csv
```

Use `--timestamps PATH` for a differently named frame CSV, or `--ffmpeg PATH` for an FFmpeg executable outside PATH.
The detector reads one video and its timestamps. No camera calibration, radio input, reference positions or target count are required.

## Process a folder of night recordings

Point the batch command at a folder containing only recordings approved for analysis.
It searches subfolders for MP4s and expects a matching `.csv` beside each video.
Use a separate, empty output directory on the first run.

```sh
python verify/batch_video.py ../IE421-video -o ../IE421-video-batch --dry-run
python verify/batch_video.py ../IE421-video -o ../IE421-video-batch
```

The optional dry run checks CSV structure, frame numbering, timestamp order and the
availability of previous results. It writes nothing and cannot detect a broken video
or check its frame count. Hidden names, linked directories, prior batch folders,
`annotated.mp4` and `annotated_preview.mp4` are skipped.

Open `index.html` in the output folder for links to individual reports. The same
summary is available as `batch_summary.csv`. Each recording has its own directory
with both `detections.csv` and `detections_pts.csv`, track quality, timing audit and offline report.
The batch verifies both detection files before reusing a completed result. Track IDs start
over for each clip. Timing marked **review** indicates frames to inspect. A **failed**
row gives the error and the batch continues with the next recording. If FFmpeg prints
an unreadable embedded clock, the timing audit retries once from the beginning.
Repeated parse errors and clock mismatches fail the recording. The command
returns a nonzero exit code if any recording fails. No reference comparison runs.

- Add `--annotate` to render a review MP4 for every clip. The renderer requirements
  and `--encoder` option below apply. Both commands accept `--ffmpeg PATH`.
- Repeat the same command after an interruption. Completed clips are reused when
  the original path, video size and modification time, timestamp CSV, pipeline code,
  FFmpeg path and rendering options still match. The batch verifies small output files
  by SHA-256 and annotated videos by size and modification time.
- Use `--force` if a video was replaced without changing its size or modification time,
  or after updating FFmpeg in place. The batch keeps older and incomplete result
  folders and refreshes the index and summary after each clip.

Run `python verify/test_batch_video.py -v` for the batch tests.

## Create an annotated review video

The optional renderer needs Pillow 10.1+ and FFmpeg with an H.264 encoder. From the repository root:

```sh
python -m pip install "Pillow>=10.1"
python verify/detect_aircraft.py ../IE421-video/20261214T192114.916818175_android.mp4 \
  -o ../IE421-video/detections.csv --annotated-video ../IE421-video/annotated.mp4
```

This regenerates the CSVs and creates a silent 1920×1080 MP4. By default it uses `libx264`.
For FFmpeg with NVIDIA hardware encoding, add `--encoder h264_nvenc`. Leave out
`--annotated-video` to run the original CSV-only workflow without Pillow.
Both encoders use quality-based compression so file size varies with scene detail.
To share a short excerpt at full review quality, copy the video stream without encoding again.
For example, the following extracts about 25 seconds starting near 2 minutes 37 seconds.
The actual cut can shift to a nearby keyframe.

```sh
ffmpeg -ss 157 -i ../IE421-video/annotated.mp4 -t 25 -map 0:v:0 -c:v copy -movflags +faststart ../IE421-video/annotated_preview.mp4
```

- **Solid rings** mark direct sightings. **Dashed rings** mark estimates between sightings.
  The renderer uses the same `observed` flag as the detection CSV.
- Each label gives a track ID and its quality score out of 100. Green, amber and red indicate
  high, medium and low quality. A low score is a prompt for review.
- Fading trails show up to four seconds of recent positions, including interpolated ones.
  Up to four magnified crops show the underlying pixels before annotation. During a gap
  the crop may show only sky. The crop is omitted if it would cover an active light.
- The top bar shows CSV time in UTC to milliseconds. Exact nanosecond timestamps associate
  detections with frames before display rounding. The footer gives the one-based frame number.

The renderer converts full-resolution coordinates to half-resolution pixel centers and preserves
frame order. Playback uses a constant rate derived from the source presentation span, so irregular
intervals may play at a slightly different speed. The original video and frame CSV remain the
timing reference. The renderer expects one timed video packet per frame and checks frame counts
before replacing the requested MP4. The CSVs remain available if encoding fails.

```sh
python verify/test_annotate_video.py -v
```

## Output

The frame CSV must have one-based consecutive `serial` and strictly increasing `ffmpeg_unix_ns`.
The command checks that the decoded frame count agrees before writing the output.
Each row contains `utc_time,u,v,track_id,observed` with UTC from the corresponding frame, full-size pixel coordinates
measured from the upper left, and an ID such as `T1` local to that clip. IDs need not agree across different detectors.
The final column is `True` for a directly detected light and `False` for a position filled between two sightings.
This describes the source of a position, not whether the light is a confirmed aircraft.
With Python's CSV reader, use `row["observed"] == "True"` to select sightings. Both strings are nonempty.
The quality report checks the flags against per-track totals. Older files with four columns remain readable.
Rerun the detector to recover the flags for older recordings.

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

## Check frame timing

Run this independent check from the repo root. Omit `--detections` to audit a recording before detection.

```sh
python verify/audit_video_timing.py ../IE421-video/20261214T192114.916818175_android.mp4 --detections ../IE421-video/detections.csv
python verify/test_audit_video_timing.py -v
```

The audit decodes the first video stream with FFmpeg's `showinfo` filter. It checks presentation
timestamps (PTS), CSV frame serials and the FFmpeg and optional FFplay timestamps. Where available,
it compares each embedded `HostFrameClock01` record with the CSV in decoded frame order.
It leaves the original timestamps, detections and track scores unchanged.

The command writes two files beside the video. Use a separate `--output-dir` per recording to
keep previous reports. The detector's `--timestamps` and `--ffmpeg` options also work here.

- `timing_summary.json` gives frame counts, interval and offset statistics, flag counts and status.
- `timing_issues.csv` lists each flagged frame once. The one-based frame number identifies the end
  of the interval. Multiple flags or track IDs use a vertical bar as the separator.

The nominal interval is the median positive video interval. A **gap** exceeds 1.5 times that
interval and a **burst** is shorter than half. Both are review flags. A host timestamp gap
alone cannot establish that an image was dropped. These thresholds assume roughly steady frame
rates. Variable-rate recordings can trigger flags during normal operation.

`ffmpeg_elapsed_minus_video_ms` compares elapsed time since the first row with elapsed video PTS.
Startup buffering can shift the median substantially. `ffplay_minus_ffmpeg_ms` is the signed
difference between the two timestamps on the same row. An offset outlier differs from its own
clip median by more than one nominal interval. For clips of at least 30 seconds and ten frames,
the trend is a line fitted to ten successive block medians in milliseconds per minute.
These measurements cannot establish the camera's exposure time or absolute synchronization to radio.

With `--detections`, exact detector UTC strings associate flagged frames with tracks. The JSON
counts affected rows per track, including interpolated positions. `ffmpeg_elapsed_outliers` is the
subset whose elapsed FFmpeg time departs from the usual relationship to the video timeline.
Do not supply a rounded reference CSV for this step.

Status `ok` or `review` exits 0. Count mismatches, broken serials, repeated or backward timestamps
and embedded record mismatches produce `error` and exit 1. In this case the audit skips offset
estimates and track association. Malformed inputs and command failures exit 2.

### Compare original CSV times with video presentation times

The batch command creates both files automatically. For one recording, run the detector first,
then use the audit's optional export. Use a separate results folder for each clip.

```sh
clip=../IE421-video/20261214T192114.916818175_android
out=../IE421-video-phase3
mkdir -p "$out"
python verify/detect_aircraft.py "$clip.mp4" -o "$out/detections.csv"
python verify/audit_video_timing.py "$clip.mp4" --detections "$out/detections.csv" --output-dir "$out" --export-pts
python verify/video_report.py "$clip.csv" --results-dir "$out"
```

- `detections.csv` retains the original frame CSV times. Use this file for the timing audit and
  the report. The tracker, interpolation, quality scores and annotated video use the original workflow.
- `detections_pts.csv` uses CSV-anchored presentation timestamps (PTS) in `utc_time`. It preserves
  every position, ID and observation flag, and adds `csv_utc_time` and the one-based `frame`.
  The same frame gets the same time across tracks. An older input lacking flags stays unflagged.
- `timing_summary.json` includes `pts_alignment` with the estimated UTC of frame one and absolute
  changes over all video frames. The timing flags continue to describe the original clocks.

For each frame, subtract the first decoded PTS and round the elapsed time to nanoseconds.
Estimate UTC at frame one from the median of `ffmpeg_unix_ns - elapsed_ns` over **all** frames,
including frames without tracks. For an even count, take the midpoint rounded down to an integer
nanosecond. Add that single origin to each elapsed time. This preserves variable frame intervals
and limits the influence of startup buffering. Epoch values stay in integer nanoseconds.

An alignment error prevents a new PTS export. Always check the command exit status before
using results from an existing directory. A previous successful export may still be present.
The alternative timeline assumes a constant clock offset. It cannot correct clock drift or establish
the absolute exposure time. Compare both exports using the same reference and matching settings
before drawing conclusions about radio agreement. No radio data enters either export.

## Review track quality

The detector writes `track_quality.csv` beside the detections. For multiple videos in one
directory, give each run a different `--quality-output PATH` and `-o PATH` to avoid overwriting reports.
Join the two files on `track_id` within a clip. Only the original light sightings contribute evidence.
The detections file includes interpolated positions and lacks contrast measurements,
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

## Generate the quality report

After detection, run this command from the repository root. It reads the original frame CSV
and the detector outputs without decoding the MP4 again.

```sh
python verify/video_report.py ../IE421-video/20261214T192114.916818175_android.csv
```

Open `video_quality.html` in a browser with JavaScript enabled. The report contains its own
data and works offline. Select **Print / Save PDF** for a static copy. If `annotated.mp4` is
beside the report, select a track ID or an outlier frame range to seek to it. The player uses
the frame number and the review video's constant playback rate. `annotated_preview.mp4` is a
separate link because it covers only part of the recording.

The same command writes `video_quality.json` for further analysis. Both reports are replaced
on each run. They default to the directory containing the frame CSV. Use `--results-dir DIR`
to read the detector outputs from another directory and write both reports there.
Keep each recording's results in a separate directory.

- Required files are `detections.csv` and `track_quality.csv`. Track rows are ordered by
  increasing quality. A frame with multiple tracks contributes one active frame and one
  position per track. The direct sighting percentage uses all positions as its denominator.
- Run the timing audit first to include `timing_summary.json` and `timing_issues.csv`.
  Supply both or neither. The report checks counts and exact timestamps before associating
  timing flags with detections. A failed alignment check disables timing comparisons.
- Add `--reference /path/to/independent/detections.csv` to include the one-to-one comparison
  below. Without a reference, the report leaves accuracy unverified.

Run `python verify/test_video_report.py -v` for the report checks.

## Check against an independent reference

```sh
python verify/score_detections.py /path/to/sahil/detections.csv ../IE421-video/detections.csv
python verify/test_detect_aircraft.py -v
```

The scorer reads `utc_time,u,v,track_id` from both CSVs and ignores additional columns. Both
timing exports can be scored. Filter a separate copy first for an observed-only comparison.
The scorer pairs a reference time with the nearest unused predicted
time within 20 ms in chronological order. A pair of tracks is eligible if at least three paired frames
are within 20 full-resolution pixels and those hits cover both 20% of all reference rows for that aircraft
and 50% of paired frames. Use `--ms` and `--radius` to vary the time and distance tolerances.

The scorer finds a maximum number of one-to-one track matches and reports unmatched predictions
as false tracks relative to the reference. The typical error is the median Euclidean distance over
all time-paired frames of matched tracks, including distances beyond the threshold.
An unmatched prediction merits review because the reference may be incomplete.
