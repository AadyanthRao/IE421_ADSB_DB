> ## ⚠️ Team status, known issues and next steps: read [`TEAM_STATUS.md`](TEAM_STATUS.md) first
> **The fair test has been run: see [`docs/fair-test-result.md`](docs/fair-test-result.md).** Dec 8 and Dec 9 are now used days. AI assistants: also see [`AGENTS.md`](AGENTS.md).

# IE 421 ADS-B historical database

IE 421 (High-Frequency Trading), University of Illinois Urbana-Champaign,
**Group 24**. Professor: David Lariviere.

Turns raw ADS-B recordings (Mode S "Beast" bytes from a receiver, such as the
professor's `20261119093600_beast_binary.tar.bz2`, or the live feed from our
Raspberry Pi) into compact **Parquet tables** and a **normalized PostgreSQL
database**, then **ranks the aircraft pairs most at risk of colliding** and
**checks ADS-B positions against window cameras**. The converter,
`beast2parquet`, is C++ and replaces the professor's pyModeS-to-JSON script.

```
recorded capture ────────────────────┐
Pi, port 30005 ─► live/pi_ingest.py ─┴─► beast2parquet ─► Parquet ─┬─► load_parquet.py ─► PostgreSQL
                                                                   ├─► collision_risk.py ─► risk_pairs.csv ─► encounter viewer
                                                                   └─► camera_check.py (with a camera JSON)
```

See [docs/architecture.md](docs/architecture.md) for the full picture.

**To see it working,** build the [Close-Approach Monitor](monitor/README.md): one command replays a
recording through the live warning engine and opens an offline page with the map, the
warnings, what happened after each one, and a scoreboard.

## Results on the real capture

We tested on the first 380 MB of the compressed archive. That decompresses to
752 MB of Beast data and covers **26.5 hours** (Nov 19 09:36 to Nov 20 12:09
Central).

| | pyModeS → JSON (professor's script) | beast2parquet → Parquet |
|---|---|---|
| 20 MB test slice | 243 MB JSON, 41 s | **12.6 MB**, under 1 s |
| 752 MB (26.5 h) | ≈ 9 GB JSON (extrapolated), ≈ 25 min | **362 MB**, 30 s |
| Size vs. raw input | ≈ 12× bigger | ≈ 0.5× (and fully decoded) |

- **41.0 M messages, 5,148 aircraft.** The receiver position estimated from
  traffic is 41.55 N, 88.06 W (southwest Chicago suburbs).
- **Airborne positions:** 4.38 M. Of these, 94.7% were resolved from an
  even/odd pair, 4.7% from the aircraft's previous position, 0.6% couldn't be
  resolved yet, and 253 were rejected by a speed sanity check.
- **Compared field by field with pyModeS** on the same 1.08 M frames
  (`tools/compare_pymodes.py`): callsigns, latitude/longitude, ground speed,
  track, vertical rate, altitude replies and squawks agree **100%**. Airborne
  altitude agrees on 127,081 of 127,082. We also resolve 4,049 positions
  pyModeS leaves blank.
- **PostgreSQL:** everything (41 M messages plus their per-type rows) loads in
  about 4 min, plus 3 min to build foreign keys and indexes, for **7.9 GB**.
  With `--exclude-df 0,4,11,16` (skipping the 28 M short radar replies that
  carry no position; they stay in Parquet) it is 12.9 M messages, 96 s + 52 s,
  **2.8 GB**. The Parquet files are the compact archive; PostgreSQL is for
  querying.
- **Collision ranking** over all 26.5 h runs in about a minute: 3.9 M airborne
  positions, 1.1 M aircraft states on a 5 s grid, 122 k pairs evaluated, with
  memory around 1 GB whatever the capture length.

**Full archive** (run on WSL): 3.15 GB of Beast data, **123.4 hours** (Nov 19
09:36 to Nov 24 13:00 Central). That's 171.8 M messages and 11,031 aircraft,
turned into 1.51 GB of Parquet in 77 s. There were 18.5 M airborne positions,
99.4% of them located.

Saved outputs (conversion log, top-200 ranking, encounter viewer) are in
[`results/`](results/README.md).

## Quick start

Build on Linux or in **WSL** on Windows (Group 09's decoder needs GCC/Clang;
MSVC won't work). Click-by-click WSL setup is in the
[user guide](docs/user-guide.md#setup-on-windows-wsl). In short, in Ubuntu:

```bash
sudo apt update && sudo apt install -y build-essential cmake git python3-venv postgresql
python3 -m venv ~/adsb-venv && source ~/adsb-venv/bin/activate
pip install pyarrow pandas scipy psycopg2-binary pytest
sudo service postgresql start
sudo -u postgres createuser -s $USER && createdb adsb
```

Get the code, build, test:

```bash
git clone --recursive https://github.com/AadyanthRao/IE421_ADSB_DB.git
cd IE421_ADSB_DB
cmake -S converter -B converter/build
cmake --build converter/build -j
python3 -m pytest -q tests
```

Run everything (convert, load into PostgreSQL, rank) on the archive, streamed
without extracting it:

```bash
export ADSB_DSN=postgresql:///adsb
tools/run_pipeline.sh ../adsb/20261119093600_beast_binary.tar.bz2 ~/out_full
python3 tools/encounter_map.py ~/out_full --top 15 -o encounters.html
```

Or step by step:

```bash
converter/build/beast2parquet capture.dat -o out/            # start time read from the file name
python3 db/load_parquet.py out/ --init --dsn postgresql:///adsb [--exclude-df 0,4,11,16]
python3 risk/collision_risk.py out/ --top 20                 # -> out/risk_pairs.csv
psql adsb -f db/queries.sql
```

The camera check (`camera/camera_check.py`) and the live Pi ingest
(`live/pi_ingest.py`) are described in the
[user guide](docs/user-guide.md).

## Documentation

The [documentation index](docs/README.md) lists every page. The main ones:

- [Architecture](docs/architecture.md): data flow, schema diagram, design decisions.
- [Data dictionary](docs/data-dictionary.md): every table and column.
- [User guide](docs/user-guide.md): setup, running each part, how positions
  are resolved, how risk is ranked, camera check, live ingest, encounter
  viewer, known limits.
- Component pages: [converter](docs/converter.md), [database](docs/database.md),
  [QA report](docs/qa-report.md), [development](docs/development.md).
- Checks of the ranking against another decoder, against what happened next and
  against video: [verify/](verify/README.md).
- [Contributing](CONTRIBUTING.md) and the [changelog](CHANGELOG.md).

## Layout

```
external/      git submodules: IE421-G19-ADSB (decoder we build against), dump1090-fa (reference)
converter/     C++: beast2parquet (+ make_encounter, a scripted test capture)
db/            schema.sql, post_load.sql, load_parquet.py (Parquet -> PostgreSQL), queries.sql
risk/          collision_risk.py: closest-point-of-approach risk ranking; live_engine.py: warnings from
               a stream of reports (kalman.py, autopilot.py, pair_risk.py, ground.py); roads.py: an
               experiment (verify/KALMAN.md)
camera/        camera_model.py (geometry), camera_check.py (survey / predict / calibrate / verify)
live/          pi_ingest.py (Pi feed -> hourly archive -> Parquet -> PostgreSQL), live_warnings.py, TRANSFER_OPTIONS.md
tools/         run_pipeline.sh, compare_pymodes.py, encounter_map.py, fake_pi.py
verify/        checks of the ranking, its predictions and the positions
tests/         pytest suite (decoding vs. truth, ranking, camera, live ingest)
results/       saved outputs from the real capture
docs/          documentation (start at docs/README.md)
```

## Credits

- **IE 421 Group 09**: the Beast framing, the 12 MHz counter handling and the
  Mode S / ADS-B decoder (including the even/odd position math) are theirs,
  from [github.com/ryan-air/IE421-G19-ADSB](https://github.com/ryan-air/IE421-G19-ADSB)
  (`core/`). `beast2parquet` compiles four of their source files (`crc24`,
  `altitude`, `cpr`, `decoder`) and their header-only `BeastImporter`; the
  test generator also uses their `encoder.cpp`. Their repository is a git
  submodule (`external/IE421-G19-ADSB`), pinned to the commit we tested
  against. The repository's name and its license notice still say Group 19,
  after an earlier team.
- **FlightAware [dump1090-fa](https://github.com/flightaware/dump1090)**: a
  second submodule (`external/dump1090-fa`), not built; a reference decoder
  for cross-checking, and the kind of decoder that serves the Pi's Beast feed.
- **[pyModeS](https://github.com/junzis/pyModeS)**: the decoder behind the
  professor's reference script (`pymodesDecode.py`), whose output
  `tools/compare_pymodes.py` uses to validate our decoded fields.

Everything else is ours: per-aircraft position resolution, Address/Parity
filtering, the Parquet and PostgreSQL schemas, the loader, the collision-risk
model, the camera check and the live ingest.

## Status and roadmap

Working: conversion, PostgreSQL loading, collision-risk ranking, encounter
viewer, camera geometry / calibration / verification, live ingest from the
Pi (tested against a replayed capture).

Next:

- an aircraft detector for the camera footage, which feeds
  `camera_check.py verify`;
- the real camera positions and the Pi's address, to replace the example
  values;
- confirming the capture's time zone: the start time is read from the file
  name as US Central (UTC-6); pass `--start ...Z` if the recorder logged UTC.

What changed recently is in the [changelog](CHANGELOG.md#unreleased).
