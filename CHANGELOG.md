# Changelog

All notable changes to this project are documented here. The format is based
on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions
follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html). Versions
0.1.0 and 0.2.0 correspond to commits on `main`; they are not tagged.

## [Unreleased]

### Changed
- Repository tidy-up: a new root README, a README in every code folder, `make demo`
  (the monitor on made-up traffic, no recording needed), `.env.example`, a fuller
  `.gitignore`. The example daytime clips moved from `out_daytime/` to
  `camera/examples/`. No code behaviour changed.

### Added
- `tools/beam_direction.py` and `docs/studies/beam-direction.md`: the phase between
  the two antennas measured per message and compared with the aircraft's
  direction. A geometry fitted on half of the aircraft puts the other half in the
  right beam 52% of the time (12.5% by chance).
- `docs/REPORT.md` now opens with a one-minute summary and describes the monitor,
  the wider fair-test interval and the beam result.
- `verify/interval_units.py` and `docs/studies/interval-units.md`: the fair test's
  interval redrawn by aircraft and by block of time. By aircraft it is about
  twice as wide (−25.0 to −3.3 against −19.7 to −7.9) and still below zero.
- `monitor/`: the Close-Approach Monitor. `build_replay.py` runs a recording
  through the live warning engine and the harness's own outcome functions and
  writes one file; `monitor.html` plays it back offline (map, active warnings
  with a calibrated chance, a pair's history, a scoreboard counted from the run,
  the fair-test evidence); `record_video.mjs` makes a frame-exact video. No
  address or registration is written. On Dec 9 its warnings are byte-identical
  to `live/live_warnings.py` and its 187 close approaches are the fair test's.
- `monitor/live_replay.py`: live mode for the monitor. Follows the folder
  `live/pi_ingest.py` writes and rewrites the page's data file every few seconds.
- `monitor/summary.html`: a one-page summary of a replay (lead-time histogram,
  outcomes, how often a stated chance came true, activity through the recording,
  closest approaches), every number counted in the browser from the same file.
  The monitor now separates warnings that began with the pair already close
  from warnings that came true, and never states an outcome before it is known.
- The fair test was run once on unseen Dec 8 + Dec 9 recordings (plan frozen at
  `44aefa1`, fingerprint `40ba3acae5fe9825`): `autopilot` beats `current` (false
  warnings 39.1% to 25.5%); `roads` and the 850 ft limit are not proven. Plans
  and unedited output in `results/fair_test_dec/`, result and limits in
  `docs/fair-test-result.md`, reproduced on a second computer.
- `docs/REPORT.md`: the final report.
- `verify/fresh_test.py` answers also report entry-level catch (new minus old,
  500 pair resamples, seed 5), whether it agrees with the row verdict, and rows
  tied at each cut. Draft plan: `docs/FAIR_TEST_PLAN_DRAFT.md`. Needs team OK.
- `camera/daytime_detect.py`: short daylight sky clip detection with native
  pixel coordinates, shared track linking and explicit first-frame UTC input;
  `camera/daytime_review.py` provides a separate exploratory faint-track pass.
- `camera/daytime_batch.py` adds resumable full-recording detection with track
  IDs stitched across windows; `camera/daytime_track_review.py` exports
  source-frame contact sheets for visual validation.
- `tools/beamform.py` and `docs/beamforming.md`: beamform the Pluto+'s two
  coherent channels before decoding (8 fixed beams plus each antenna alone, through
  Group 09's adsb-demod, united with each frame once). `check`, `decode`, `compare`,
  and `convert`, which writes `recordings_bf.csv` for `join_recordings.py`. 23-26%
  more ADS-B messages than merging the decoded antennas on Dec 9, Dec 8 and Dec 14
  (counts only, no fix; Dec 8 and Dec 14 reproduced by Sahil), with the same streams
  made incoherent at 2-3% (`results/beamforming_dec09.txt`). Not in the fair test.
- Calibration refitted on all of Nov 19 and Nov 20 (362 entries, 307 pairs;
  still about 2.3x). The Nov 19 chart applied to all of Nov 20 matches Sahil's
  independent check bin for bin.
- `docs/step0.md`: Step 0 rules marked "adjusted after review" where they were
  (finals, check 1 ties); Sahil's aircraft-size check; swept-volume S noted as
  the top future idea for the report.
- `tools/calibrate.py` and `docs/calibration.md`: isotonic calibration of a
  risk column on the tuning days (Nov 19-20 only), cross-fitted by pair halves,
  top block pooled to at least 20 pairs, "unknown" above the fitted range,
  `--holdout DAY` to judge a day with the other days' chart. Autopilot's numbers
  run low (about 2.3x for scores 0.05-0.5, more below); the Nov 19 chart carries
  over to Nov 20. Fitted on Nov 19 and Nov 20 14:00-18:00Z (local data). Part of the gap is by design (one moment vs any moment in
  300 s), and the chart belongs to the current settings.
  `tools/step0_score.py --day nov20` scores the second tuning day.
- `tools/aircraft_types.py` takes several `aircraft.parquet` files (the fair
  test's days) and writes one row per aircraft.
- Step 0 review fixes: finals must track towards the runway (12 -> 1 cluster),
  business-jet operators are not airlines, the check 1 tie rule is stated with
  four tie-breaks (all fail), early-warning clusters counted. Branch still empty.
- `tools/merge_receivers.py`: merges the two antennas' Parquet folders of one
  recording into one, without duplicates. Follows the clock offset between the
  receivers every 60 s (refuses over 1 s unless `--shift`), pairs each rx2
  message with at most one rx1 message of the same content within tens of
  microseconds, renumbers `msg_id` and recounts `aircraft`. `--check-only`
  writes nothing.
- Study notes in `docs/studies/`: pressure altitude against GNSS height
  (`altitudes.md`), parallel landings at O'Hare (`parallel-landings.md`), what
  the second antenna of Dec 8 adds (`second-antenna.md`, counts only), and
  warnings by aircraft size over Nov 19 to 24 (`alarms-by-size.md`: 94% of
  warnings involve no large aircraft; for two large aircraft 87% are false),
  and the live engine over a whole day (`live-full-day.md`: 10.5 ms per
  evaluation, 89% of close approaches warned, a median of 106 s before).
- `docs/studies/warning-line.md`: sweep of the warning line on Nov 19-20. A line
  near 0.20 drops 59% of the pairs warned that never came inside and keeps 95%
  of the warned close approaches, for about 30 s less lead. Tuning days only.
- `docs/studies/live-delay.md`: the live chain is late by about one period plus
  half a second (2.3 s at 2 s periods, 10.2 s at 10 s), and short periods lose
  positions (38% located at 2 s). `docs/studies/camera-movement.md`: the Dec 14
  camera moved under 2 pixels; re-alignment must use fixed lights.
- Step 0 of the fair-test plan on Nov 19: `tools/pair_classes.py` (encounter
  labels and the descriptive strata), `tools/step0_score.py` (chunked scoring),
  `tools/step0_breakdown.py` (false-alarm clusters, gate (i), swept-volume
  checks), `results/step0_nov19.txt`, `docs/step0.md`. Result: gate (i) fails,
  S fails check 1, so the 4th slot stays empty.
- `tools/join_recordings.py`: joins the Parquet folders of consecutive
  recording pieces (Dec 9: 113 per receiver) into one folder per day and
  receiver, renumbering `msg_id` and merging `aircraft`, with seam checks.
  Tables empty in every piece are still written; seams over 60 s are refused
  unless `--allow-gaps`; radio rows that were not converted are reported;
  existing output folders are refused up front unless `--skip-existing`.
- `tools/recordings.py`: inventory of an upload folder (sorts Beast, raw
  samples, video and unfinished downloads by content, reads inside zips without
  extracting) and batch conversion of the ADS-B recordings after a date into
  one Parquet folder each, with `recordings.csv` (times, gaps over 60 s,
  messages, aircraft, errors). Raw IQ (`.sc16` from the professor's Pluto+)
  is demodulated with Group 09's `adsb-demod` first; start times come from the
  name plus the demodulator's counter offset. No ranking, no coordinates.
  Archives are read in place, nested too (a `.tar.gz` inside Box's zip, Dec 8).
  The IQ format comes from the samples themselves (16-bit Pluto+, 8-bit RTL-SDR,
  Dec 14) and the rate is checked against the name's end time, a video with the
  same start time, or the archive's file time.
- `tools/routes.py`: published arrival routes (STARs), departure routes and
  approaches at the 30 airports within 60 NM that have any, and nearby
  airways, from the FAA CIFP (`routes.csv`, `airways.csv`, `routes.geojson`
  in `results/`). `tools/routes_check.py` measures how closely recorded
  traffic follows them, next to chance: on Nov 19–20, 92% of O'Hare arrivals
  seen 25–60 NM out have a median distance under 1 NM from one arrival route
  (`docs/routes.md`).
- `tools/airports.py`: airports, heliports and runway directions within 60 NM
  of Chicago from the FAA NASR airport database (`airports.csv`,
  `runways.csv`, committed in `results/` for cycle 2026-11-26), with a CIFP
  cross-check.
- `tools/run_pipeline.sh --no-rank`, saved `conversion_stats.json`, flags in
  any order, `START` to set the first message's time.
- `beast2parquet` and `run_pipeline.sh` read start times from names like
  `20261214T192114.916818175_...` (fraction kept); such files were converted
  with times from 1970 before.

- Architecture overview with data-flow and schema diagrams
  (`docs/architecture.md`), a column-level data dictionary
  (`docs/data-dictionary.md`), a user guide (`docs/user-guide.md`) and a
  documentation index (`docs/README.md`).
- `CONTRIBUTING.md`, this changelog, pull request and issue templates, and
  Dependabot configuration for pip, GitHub Actions and git submodules.
- #1 CI, linting and developer tooling: GitHub Actions workflow, ruff and
  pytest configuration, requirements files, Makefile, pre-commit,
  `docs/development.md`.
- #2 Capture quality report: reception gaps, coverage by bearing, decode
  health (`tools/qa_report.py`, `docs/qa-report.md`).
- #3 beast2parquet hardening: safer output, machine-readable stats, C++ unit
  and robustness tests (`docs/converter.md`).
- #4 Database: safe re-runs, schema versioning with migrations, loader tests
  (`docs/database.md`).
- #7, #8, #9 Live ingest: files rotate between frames; confirmed addresses and
  the receiver's clock carry over between them; failed conversions are listed
  in `state.json`; `live/CAPTURE_INTAKE.md`.
- #6 `verify/`: the ranking checked with another decoder, its predictions with
  what happened next, and positions with night video.
- #10, #11, #12 Prediction experiments: Kalman filter, broadcast autopilot
  settings, paths of earlier aircraft (`verify/KALMAN.md`). The ranking does
  not use them.
- Close-approach warnings from a stream of reports with the best tested model:
  `live/live_warnings.py` (replay, or follow `pi_ingest.py`), `risk/live_engine.py`;
  `verify/live_equality.py` checks that it equals the evaluation.

### Changed

- The warning code skips position reports that carry GNSS height: they were
  compared with pressure altitudes (about 0.01% of reports). The 1,500 ft
  floor was described as above sea level; it is a pressure altitude.
- README restructured into a short landing page; the long sections moved to
  `docs/user-guide.md`.
- #6 Collision ranking: rebroadcast (DF18) reports of an aircraft that sends its
  own position are dropped, the altitude floor applies at each moment,
  `sustained` counts one meeting, and climb rates are no longer taken from two
  reports half a second apart.

## [0.2.0] - 2026-11-30

Commit `d059c65`.

### Added

- Camera cross-check (`camera/`): camera model (WGS-84 to ECEF to ENU to
  pixel, pixel rays, two-camera triangulation) and `camera_check.py` with
  `survey`, `predict`, `calibrate` and `verify`.
- Live ingest from the Raspberry Pi (`live/pi_ingest.py`): Beast feed on port
  30005, hourly raw archive, conversion to Parquet and load into PostgreSQL
  with continuous `msg_id`; `live/TRANSFER_OPTIONS.md` compares transfer
  approaches with measured data rates.
- `tools/encounter_map.py`, an offline HTML viewer of the top-ranked
  encounters, and `tools/fake_pi.py`, which replays a capture on TCP like the
  Pi.
- Group 09's decoder (`external/IE421-G19-ADSB`) and dump1090-fa
  (`external/dump1090-fa`, reference only) as git submodules; CMake prefers
  the submodule.
- Tests for camera geometry, calibration, verification and triangulation,
  and for live ingest (16 tests in total).

### Changed

- `risk/collision_risk.py` processes the recording in time chunks
  (`--chunk-hours`, default 3 h), keeping memory around 1 GB for any capture
  length with identical results; `states_on_grid` accepts arbitrary times.
- `beast2parquet --start` accepts fractional seconds.
- `tools/run_pipeline.sh` loads into PostgreSQL before ranking, and a ranking
  failure is no longer fatal.

## [0.1.0] - 2026-11-30

Commit `4fdff31`. Initial version.

### Added

- `beast2parquet` (C++): Beast capture to normalized Parquet tables, built on
  Group 09's decoder, with per-aircraft CPR position resolution and
  Address/Parity filtering.
- Normalized PostgreSQL schema (`db/schema.sql`), post-load foreign keys and
  indexes (`db/post_load.sql`), a COPY-based loader (`db/load_parquet.py`)
  and example queries (`db/queries.sql`).
- Collision-risk ranking by closest point of approach
  (`risk/collision_risk.py`).
- `tools/run_pipeline.sh` (end to end) and `tools/compare_pymodes.py`
  (field-by-field check against pyModeS).
- Results from the first 26.5 h of the real capture in `results/`.
- Pipeline tests against a scripted capture.

[Unreleased]: https://github.com/AadyanthRao/IE421_ADSB_DB/compare/d059c65...HEAD
[0.2.0]: https://github.com/AadyanthRao/IE421_ADSB_DB/compare/4fdff31...d059c65
[0.1.0]: https://github.com/AadyanthRao/IE421_ADSB_DB/commit/4fdff31
