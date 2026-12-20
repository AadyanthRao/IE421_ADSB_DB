# Documentation index

This is the index of the project's documentation. Start with the
[project README](../README.md) for what the project is and a quick start.

## Overview

| Page | What it covers |
|---|---|
| [architecture.md](architecture.md) | The system on one page: data-flow and schema diagrams, and why each design choice was made (Parquet vs PostgreSQL, normalization, `msg_id`, time handling, CPR resolution, Address/Parity filtering, decoder reuse, chunked risk processing). |
| [data-dictionary.md](data-dictionary.md) | Every table and column (Parquet and PostgreSQL): type, units, nullability, which message fills it; the views, the enum, indexes. |
| [REPORT.md](REPORT.md) | The final report: question, data, method, results, limits and what is left. |
| [`monitor/README.md`](../monitor/README.md) | The Close-Approach Monitor: replay a recording through the live warning engine and play it back on one offline page, with a scoreboard counted from the run. |
| [fair-test-result.md](fair-test-result.md) | The fair test on unseen December recordings: the frozen plan, the result, and how far to trust it. |
| [user-guide.md](user-guide.md) | Setup on WSL, running each part (convert, load, rank, encounter viewer, camera check, live ingest), and known limits. |

## Components

For daytime sky clips, see [daytime aircraft detection](daytime-detection.md).

| Page | What it covers |
|---|---|
| [converter.md](converter.md) | `beast2parquet` reference: options, output tables, safe output, exit codes, stats JSON, C++ tests. |
| [database.md](database.md) | The PostgreSQL database: schema, loading and re-loading safely, migrations, example queries, sizing. |
| [user-guide.md, collision risk](user-guide.md#how-collision-risk-is-ranked) | How the ranking works. |
| [`verify/README.md`](../verify/README.md) | How the ranking was checked; also [video](../verify/VIDEO_MATCH.md) and [better predictions](../verify/KALMAN.md). |
| [user-guide.md, live data](user-guide.md#live-data-from-the-pi) | Pulling the Raspberry Pi's live feed into Parquet and PostgreSQL. |
| [dump1090-persistent-logging.md](dump1090-persistent-logging.md) | Saving everything the Pi receives, on the Pi. |
| [qa-report.md](qa-report.md) | Capture quality report: reception gaps, coverage by bearing, decode health. |
| [new-recordings.md](new-recordings.md) | Getting the December recordings ready without scoring them: `recordings.csv`, `run_pipeline.sh --no-rank`, and `airports.csv` from FAA data. |
| [routes.md](routes.md) | Published arrival routes and approaches near Chicago from FAA data (`routes.csv`), and how closely Nov 19–20 traffic follows them. |
| [beamforming.md](beamforming.md) | Adding the Pluto+'s two coherent channels in phase before decoding (`tools/beamform.py`): how it works, the counts on three days (23-26% over the merge), and the incoherent control that shows the gain comes from coherence. |
| [`live/TRANSFER_OPTIONS.md`](../live/TRANSFER_OPTIONS.md) | Pi-to-computer transfer options compared, with measured data rates. |
| [`results/README.md`](../results/README.md) | The saved results from the real capture and the columns of `risk_pairs.csv`. |

## Studies

Short notes on questions that came up, each with its numbers and its limits.

| Page | Question |
|---|---|
| [studies/altitudes.md](studies/altitudes.md) | Pressure altitude against GNSS height: which one the warnings compare, and whether the choice changes which pairs are close. |
| [studies/parallel-landings.md](studies/parallel-landings.md) | Can normal side-by-side landings at O'Hare be left out of the warnings? (No.) |
| [studies/second-antenna.md](studies/second-antenna.md) | What the second antenna of the Dec 8 recording adds: messages, positions, gaps. Counts only. |
| [studies/alarms-by-size.md](studies/alarms-by-size.md) | Which aircraft the warnings are about: large aircraft against the rest, Nov 19 to 24. |
| [studies/live-full-day.md](studies/live-full-day.md) | The live engine over all of Nov 19: speed, lead time before close approaches, and how much the warnings flicker. |
| [studies/warning-line.md](studies/warning-line.md) | Where the warning line should sit: what raising it from 0.10 costs and buys, on the tuning days. |
| [studies/live-delay.md](studies/live-delay.md) | How late the live warnings are in the chain as built, for periods of 2 to 30 s, and what short periods cost. |
| [studies/camera-movement.md](studies/camera-movement.md) | Whether the camera moved during the Dec 14 clip, and what a re-alignment every 30 s should use. |
| [studies/interval-units.md](studies/interval-units.md) | Is the fair test's interval too narrow? Drawing aircraft instead of pairs makes it about twice as wide; the verdict holds. |
| [studies/beam-direction.md](studies/beam-direction.md) | Does an aircraft's position tell us its beam? The view from the lab with predicted and measured beams. |

## Contributing

| Page | What it covers |
|---|---|
| [development.md](development.md) | Developer setup, make targets, tests, linting and formatting, CI. |
| [`CONTRIBUTING.md`](../CONTRIBUTING.md) | Branches, pull requests, tests, commit messages. |
| [`CHANGELOG.md`](../CHANGELOG.md) | What changed in each version. |
