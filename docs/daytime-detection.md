# Daytime aircraft detection

The two example clips and their track files are in `camera/examples/`. The commands below write to `out_daytime/`, which is not tracked.

The short-clip detector in `camera/daytime_detect.py` uses compact changes
against a temporal median of the sky and reuses the night track linker and
motion filter. It operates in original video pixels and requires a fixed camera.
Install optional dependencies with `python -m pip install av opencv-python-headless Pillow`.

```powershell
python camera/daytime_detect.py VIDEO.mp4 --start 5 --duration 30 --sky-height 720 --output out_daytime/preview.csv --preview out_daytime/annotated.mp4
```

`--start` and `--duration` are in seconds. Set `--sky-height` to the bottom of
the unobstructed sky region in original pixels. Create the output directory
before running. The preview CSV uses `video_time_s,u,v,track_id,observed`;
times are decoded presentation timestamps measured from the first presented
frame of the original MP4. Supply `--first-frame-utc` with a verified,
timezone-qualified UTC timestamp for that frame to obtain the standard
`utc_time,u,v,track_id,observed` format. The detector does not derive absolute
time from filenames or MP4 metadata. `u` is rightward and `v` downward, and
`observed` distinguishes actual detections from interpolation between sightings.

The annotated preview uses the shared nighttime drawing style, with a time bar,
active track count, motion trails, observed/interpolated rings and 4× crops of
original pixels. Its label percentage is the fraction of frames in that track
with direct detections, rather than a classification probability. The preview
shows relative source time until a verified UTC anchor is provided. Preview
coordinates are scaled to fit between the top and bottom bars; the CSV remains
in original video pixels.

The temporal background and motion filter can miss faint or slow aircraft
and admit other moving sky objects. Short clips are intended for review;
the detector accumulates each clip's detections in memory, with IDs local to
a run. Share full recordings and coordinates privately. Team-approved short
annotated excerpts and their associated pixel-detection CSVs may be committed
under the exception in `TEAM_STATUS.md`.

## Exploratory faint tracks

`camera/daytime_review.py` adds a separate, more sensitive review pass with
local contrast subtraction and a sustained-motion requirement. It can recover
faint moving features that the baseline detector misses. Its preview is labeled
exploratory and uses contrast-enhanced detail crops. The CSV remains video-relative
and aircraft identity and type require independent verification.

```powershell
python camera/daytime_review.py VIDEO.mp4 --start 1938 --duration 27 --sky-height 720 --output out_daytime/dec9_1938s_opposite_exploratory.csv --preview out_daytime/dec9_1938s_opposite_exploratory.mp4
```

Share full detection exports, review videos, and source footage privately.
The repository includes reproducible code and team-approved short examples.

## Full-recording detection

The baseline detector can process continuous footage in overlapping windows,
using native-resolution frames and video-relative timestamps. It assigns
consistent track IDs across window boundaries using coincident observed
positions. Per-window checkpoints permit restarting an interrupted run using
the same directory and settings. A spatial index limits candidate comparisons
to the existing linker's search radius; motion, assignment and acceptance rules
are the same as in the baseline detector.

```powershell
python camera/daytime_batch.py VIDEO.mp4 --sky-height 720 --output-dir out_daytime/full_dec9 --chunk-seconds 120 --workers 4 --max-frame-candidates 300
python camera/daytime_track_review.py VIDEO.mp4 out_daytime/full_dec9/detections.csv --output-dir out_daytime/full_dec9/review
```

The batch also has an explicit quality gate for scene-wide noise bursts. Frames
with over `--max-frame-candidates` compact background-change components are
decoded and flagged, but their candidates are withheld from the linker. They are
listed in `flagged_frames.csv` and counted in the summary; interpolation, if any,
still has `observed=False`. Use `--max-frame-candidates 0` to disable the gate
(dense noise can be extremely expensive). Select the settings before the run
and use a separate output directory when changing them.

The batch exports `detections.csv`, `tracks.csv`, and `summary.json` with frame,
track, detection, observed-row and flagged-frame counts. The review command makes contact sheets
using three directly observed source frames per track, with original and locally
contrast-enhanced crops. Record each visual label in `review_labels.csv`.
Use `aircraft`, `non_aircraft`, or `uncertain`, then run the review command
with `--labels out_daytime/full_dec9/review/review_labels.csv` to validate that
every track has one label and write `review_summary.json`.
The review measures the visual plausibility of returned tracks; recall and radio
identity require independent evidence. Full-video data and derived coordinates
should be kept in the ignored output directory and shared privately.

## December 9 full-recording baseline result

All 353,522 frames of the 3 h 17 min 4 s recording were decoded in 99
overlapping windows. The quality gate withheld candidates in 7,696 frames
(2.18%). The detector returned 1,864 tracks and 1,799,594 rows, including
1,170,578 directly observed positions.

Visual review of three observed source-frame samples per track yielded:

| Visual label | Tracks |
| --- | ---: |
| Aircraft | 52 |
| Non-aircraft | 1,749 |
| Uncertain | 63 |
| Total | 1,864 |

The conservative visually confirmed fraction is 2.79%. Cloud features,
contrails, image noise and frame borders account for many false positives.
The labels are an AI-assisted visual review of returned tracks. Track
fragmentation is possible, and aircraft recall and identity remain unmeasured.
The frame-quality gate was introduced after the ungated attempt proved
computationally impractical on dense noise; the gated run restarted from the
beginning. This is a camera baseline evaluation, separate from the frozen
December close-approach fair test.

The private full export uses the first decoded presentation timestamp as zero.
Its verified source range is 0 to 11824.118674 seconds; all rows are in original
1920 x 1080 pixel coordinates. The aircraft-only review export contains 99,681
rows. Exact UTC alignment still requires confirmation of the recorder's
capture epoch semantics.
