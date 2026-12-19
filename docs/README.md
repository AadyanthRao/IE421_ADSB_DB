# Documentation index

This is the index of the project's documentation. Start with the
[project README](../README.md) for what the project is and a quick start.

## Overview

| Page | What it covers |
|---|---|
| [architecture.md](architecture.md) | The system on one page: data-flow and schema diagrams, and why each design choice was made (Parquet vs PostgreSQL, normalization, `msg_id`, time handling, CPR resolution, Address/Parity filtering, decoder reuse, chunked risk processing). |
| [data-dictionary.md](data-dictionary.md) | Every table and column (Parquet and PostgreSQL): type, units, nullability, which message fills it; the views, the enum, indexes. |
| [user-guide.md](user-guide.md) | Setup on WSL, running each part (convert, load, rank, encounter viewer, camera check, live ingest), and known limits. |

## Components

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

## Contributing

| Page | What it covers |
|---|---|
| [development.md](development.md) | Developer setup, make targets, tests, linting and formatting, CI. |
| [`CONTRIBUTING.md`](../CONTRIBUTING.md) | Branches, pull requests, tests, commit messages. |
| [`CHANGELOG.md`](../CHANGELOG.md) | What changed in each version. |
