# Daytime aircraft detection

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
a run. Do not commit video, resulting coordinates or annotated previews.

## Exploratory faint tracks

`camera/daytime_review.py` adds a separate, more sensitive review pass with
local contrast subtraction and a sustained-motion requirement. It can recover
faint moving features that the baseline detector misses. Its preview is labeled
exploratory and uses contrast-enhanced detail crops. The CSV remains video-relative
and aircraft identity and type require independent verification.

```powershell
python camera/daytime_review.py VIDEO.mp4 --start 1938 --duration 27 --sky-height 720 --output out_daytime/dec9_1938s_opposite_exploratory.csv --preview out_daytime/dec9_1938s_opposite_exploratory.mp4
```

Share detection exports, review videos, and source footage privately. This
repository contains the reproducible code and documentation for teammates.
