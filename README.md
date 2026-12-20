# Close-Approach Monitor

**Warning before two aircraft come close, from a radio on a windowsill.**

Every aircraft broadcasts its position by radio (ADS-B). This project records
that traffic over Chicago, decodes it, and watches every pair of aircraft. When
two are likely to come within 1 nautical mile and 850 ft of each other in the
next five minutes, it raises a warning with a chance attached, and afterwards it
checks what really happened.

IE 421 (High-Frequency Trading), University of Illinois Urbana-Champaign, Fall
2026, Group 24. Professor David Lariviere.

![The monitor replaying one morning](docs/img/report/monitor.png)

## Results

One morning of traffic (December 9, 2026, 3 h 15 min, 1,185 aircraft):

| | |
|---|---|
| Pairs that came close | 187 |
| Warned beforehand | 171 (91%), a median of 99 s ahead |
| Time to check every pair once | 14 ms |
| False warnings against a straight-line method, on a recording the model had never seen | 25.5% against 39.1% |

Close does not mean unsafe, most warning outcomes cannot be known because
aircraft land or leave reception, and the test is one morning. The
**[final report](docs/REPORT.md)** explains the method, every result and its
limits.

## Try it in two minutes

No recording, receiver or C++ build is needed for this. It plays the monitor on
made-up traffic.

```bash
git clone --recursive https://github.com/AadyanthRao/IE421_ADSB_DB.git
cd IE421_ADSB_DB
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
make demo
```

Then open `out_demo/monitor.html` in a browser. Space plays and pauses, `]`
jumps to the next warning, and "Summary" opens the charts.

## How it works

```
radio recording ─┐
live receiver ───┴─► converter (C++) ─► Parquet tables ─┬─► risk models ─► live warning engine ─► monitor page
                                                        ├─► PostgreSQL (optional)
                                                        └─► checks: another decoder, a camera, a frozen test
```

1. **Decode.** `converter/` turns recorded radio bytes into tables: one row per message, with each aircraft's position resolved.
2. **Predict.** `risk/` estimates, every 5 seconds and for every pair, where each aircraft will be over the next five minutes. The best model uses the altitude and heading that aircraft broadcast from their autopilot.
3. **Warn.** `risk/live_engine.py` and `live/` run that on a stream and raise warnings.
4. **Show.** `monitor/` replays a recording through the same engine and writes one offline page.
5. **Check.** `verify/` compares the decoding with another decoder, the positions with video, and the models with each other in a test whose plan was fixed before the data was seen.

More detail: [docs/architecture.md](docs/architecture.md).

## Full setup

Needed for real recordings. Linux, macOS, or WSL on Windows (the decoder needs
GCC or Clang).

```bash
# Ubuntu
sudo apt update && sudo apt install -y build-essential cmake git python3-venv
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
make build      # the converter
make test       # the test suite
make lint
```

The converter uses the Arrow libraries that come with `pyarrow`, so no system
Arrow package is needed; build with the virtual environment active.
[docs/user-guide.md](docs/user-guide.md) has the click-by-click setup, including
Windows.

Run on a recording:

```bash
converter/build/beast2parquet capture.dat -o out/              # recording -> tables
python3 risk/collision_risk.py out/ --top 20                   # rank the closest pairs
python3 monitor/build_replay.py out/ --airports FAACIFP18 -o out_monitor/   # the monitor page
```

`FAACIFP18` is the FAA's free airport and route file (the "CIFP" download on
faa.gov). PostgreSQL is optional: see [db/](db/README.md). Optional settings
are listed in [.env.example](.env.example).

## Data

Recordings are not in the repository. They are large, and they belong to the
course. What the code expects:

- **Radio:** Mode S "Beast" recordings, or raw samples from a two-channel radio, as described in [docs/new-recordings.md](docs/new-recordings.md).
- **Reference data:** the FAA's airport and route file, and optionally the FAA aircraft registry for aircraft types.
- **Video:** fixed-camera clips from the same window, for the camera checks.

Saved outputs that the report quotes are in [results/](results/README.md),
including the unedited output of the fair test.

## Layout

```
converter/   C++: recordings to Parquet tables
risk/        the models, and the live warning engine
live/        reading a receiver's feed; warnings as they happen
monitor/     the product: replay page, summary page, live mode, video recorder
verify/      checks: other decoder, video, model comparison, the fair test
camera/      camera geometry and the daytime video detector
tools/       command-line helpers: recordings, beamforming, reference data, reports
db/          optional PostgreSQL schema and loader
tests/       the test suite
results/     saved outputs quoted in the report
docs/        the report, studies and guides (start at docs/README.md)
external/    git submodules: Group 09's decoder, dump1090-fa (reference only)
```

Each folder has its own README.

## Documentation

- **[Final report](docs/REPORT.md)**: start here.
- [Monitor](monitor/README.md): the product, how to run it, what it shows.
- [Fair test result](docs/fair-test-result.md): the plan, the verdicts, how to reproduce them, the limits.
- [Studies](docs/README.md): short notes that each answer one question.
- [User guide](docs/user-guide.md), [architecture](docs/architecture.md), [data dictionary](docs/data-dictionary.md).

## For contributors

Read [TEAM_STATUS.md](TEAM_STATUS.md) and [CONTRIBUTING.md](CONTRIBUTING.md)
first. One rule matters most: **the fair test has been run** (see
[docs/fair-test-result.md](docs/fair-test-result.md)). Dec 8 and Dec 9 are now
used days, and the files in `risk/` carry a published fingerprint. AI
assistants: see [AGENTS.md](AGENTS.md).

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

What changed recently is in the [changelog](CHANGELOG.md#unreleased).
