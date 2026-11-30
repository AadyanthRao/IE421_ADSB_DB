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
| [collision-risk.md](collision-risk.md) | The collision-risk model and ranking in depth. |
| [live-ingest.md](live-ingest.md) | Pulling the Raspberry Pi's live feed into Parquet and PostgreSQL. |
| [qa-report.md](qa-report.md) | Capture quality report: reception gaps, coverage by bearing, decode health. |
| [`live/TRANSFER_OPTIONS.md`](../live/TRANSFER_OPTIONS.md) | Pi-to-computer transfer options compared, with measured data rates. |
| [`results/README.md`](../results/README.md) | The saved results from the real capture and the columns of `risk_pairs.csv`. |

## Contributing

| Page | What it covers |
|---|---|
| [development.md](development.md) | Developer setup, make targets, tests, linting and formatting, CI. |
| [`CONTRIBUTING.md`](../CONTRIBUTING.md) | Branches, pull requests, tests, commit messages. |
| [`CHANGELOG.md`](../CHANGELOG.md) | What changed in each version. |

> Some pages listed here are added by pull requests that are still open
> (`converter.md`, `database.md`, `qa-report.md`, `development.md`,
> `collision-risk.md`, `live-ingest.md`). Their links work once those pull
> requests are merged.
