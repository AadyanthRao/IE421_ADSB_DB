# User guide

How to set up, run and read the output of each part of the project. The
[README](../README.md) has the short version; this page has the details that
used to live there. For how the pieces fit together see
[architecture.md](architecture.md); for every column see
[data-dictionary.md](data-dictionary.md).

## Setup on Windows (WSL)

Group 19's decoder uses GCC/Clang features (`__int128`), so build it in
**WSL** (Ubuntu inside Windows). Native MSVC won't work. One-time setup:

1. Click **Start**, type `PowerShell`, right-click **Windows PowerShell** →
   **Run as administrator**.
2. Run `wsl --install -d Ubuntu`. When it finishes, **restart** the computer.
3. After the restart an **Ubuntu** window opens on its own (or Start → type
   `Ubuntu` → Enter). Pick a username and password when it asks.
4. In that Ubuntu window, paste each line and press Enter:
   ```bash
   sudo apt update && sudo apt install -y build-essential cmake git python3-venv postgresql
   python3 -m venv ~/adsb-venv && source ~/adsb-venv/bin/activate
   pip install pyarrow pandas scipy psycopg2-binary pytest
   sudo service postgresql start
   sudo -u postgres createuser -s $USER && createdb adsb
   ```
   Your Windows folders appear in Ubuntu under `/mnt/c/Users/<your Windows user name>/`.

Each new Ubuntu window afterwards:
`source ~/adsb-venv/bin/activate && sudo service postgresql start`.

On plain Linux, steps 4 onwards are the same.

## Get the code, build, test

```bash
git clone --recursive https://github.com/AadyanthRao/IE421_ADSB_DB.git
cd IE421_ADSB_DB
git submodule update --init        # fetches external/ (only needed if you cloned without --recursive)
cmake -S converter -B converter/build
cmake --build converter/build -j
python3 -m pytest -q tests
```

- Create `converter/build` inside WSL, not from Windows.
- If CMake can't find pyarrow, activate the venv first, or add
  `-DPython3_EXECUTABLE=$(which python3)`.
- If the Group 19 sources are somewhere else, pass
  `-DG19_CORE=<path to IE421-G19-ADSB>/core`.
- The tests build a scripted 10-minute capture with known answers
  (`converter/tests/make_encounter.cpp`) and check decoding, ranking, the
  camera geometry and the live path against it. They need the build.

## Convert, load, rank: the whole archive in one command

```bash
export ADSB_DSN=postgresql:///adsb
tools/run_pipeline.sh ../adsb/20261119093600_beast_binary.tar.bz2 ~/out_full
```

- It streams the capture straight out of the archive, so nothing is extracted
  to disk.
- Order: build, convert, load into PostgreSQL, then rank. A ranking failure
  can't undo the first two.
- The archive is **gzip, despite the `.bz2` name**; `tar` detects that.
- Expect a few minutes to convert and roughly 15-20 minutes to load into
  PostgreSQL for several days of traffic.
- Keep `OUT_DIR` inside WSL's own disk (`~/...`), not `/mnt/c`: it's much
  faster.
- Options: add `--no-db` (after the input, or after `OUT_DIR`) to skip PostgreSQL. Environment:
  `ADSB_DSN` (default `postgresql://postgres@localhost/postgres`),
  `LOAD_ARGS` (extra loader options, e.g. `"--exclude-df 0,4,11,16"`),
  `G19_CORE` (where Group 19's `core/` is, default the submodule).

## Step by step

```bash
converter/build/beast2parquet capture.dat -o out/            # start time read from the file name
tar -xOf capture.tar.bz2 | converter/build/beast2parquet - -o out/ --start 2026-11-19T09:36:00-06:00
python3 db/load_parquet.py out/ --init --dsn postgresql:///adsb [--exclude-df 0,4,11,16]
python3 risk/collision_risk.py out/ --top 20                 # -> out/risk_pairs.csv
psql adsb -f db/queries.sql
```

**Converter options** (`converter/build/beast2parquet --help` lists them all):

| Option | What it does |
|---|---|
| `--start TIME` | UTC time of the first frame, ISO 8601 with `Z` or `+hh:mm` (fractional seconds allowed). Default: the file name's `YYYYMMDDhhmmss` at `--utc-offset`. |
| `--utc-offset H` | Offset of the file-name time from UTC (default -6, US Central standard time). |
| `--hours H` / `--from H` | Convert only H hours / skip the first H hours. |
| `--receiver LAT,LON` | Receiver position, used for surface positions (default: estimated from traffic). |
| `--id-offset N` | First `msg_id` is N+1, to append another capture to the same database. The converter prints the value to use next. |
| `--fix-single-bit` | Repair DF17/18 frames one bit away from a valid CRC. |
| `--raw` | Also store each frame's bytes (`messages.raw`). |
| `--ticks` | Also store the receiver's 12 MHz counter (`messages.ticks`), for multilateration. |
| `--force` | Replace the tables of an output directory that already has some; without it the converter refuses. `run_pipeline.sh` passes it. |
| `--stats-json FILE` | Also write the summary's numbers as JSON. |
| `--rows-per-group N` | Parquet row-group size (default 1,000,000). |

**Loader options** (`python3 db/load_parquet.py --help`): `--init` creates or
upgrades the schema (safe to repeat), `--reset` drops and recreates it
(deletes all loaded data), `--replace` loads a capture again that is already
there, `--dry-run` only reports, `--exclude-df L` skips those downlink formats
(the Parquet files keep everything), `--no-raw`, `--no-post-load`, `--note TEXT`.

`db/queries.sql` has example queries: tracks, traffic per hour, emergencies
and more.

## How positions are resolved

Aircraft report positions in an encoded form (CPR) that needs either an
even/odd pair of reports or a nearby reference point. For each aircraft,
`beast2parquet`:

1. **Pairs** an even and an odd report less than 10 s apart (25 s on the
   ground) to get an exact position (`pos_method = global`).
2. Otherwise **decodes relative to** the aircraft's own last position, if
   it's under 10 min old (`local`).
3. **Rejects** any fix implying more than 1,500 kt from the previous one
   (`rejected`), and starts that aircraft over.

Surface positions need a rough reference to pick the right quadrant. They use
`--receiver`, or a receiver position estimated from the first 500 paired
airborne fixes.

Short replies whose address comes from parity rather than a checked CRC
(DF0/4/5/16/20/21, and DF24) are kept only for aircraft confirmed by a
CRC-checked frame in the last 60 s. Otherwise corrupted replies would create
phantom aircraft. The reasoning is in
[architecture.md](architecture.md#position-resolution-cpr).

## How collision risk is ranked

Every 5 s, `risk/collision_risk.py`:

1. **Advances** each aircraft's last position and velocity to that moment.
2. **Finds pairs** within 40 NM and 6,000 ft of each other.
3. **Projects both straight ahead** and computes the closest point of
   approach within the next 5 minutes: time, horizontal miss and vertical
   miss.
4. **Converts that into the probability** of coming within **1 NM and
   1,000 ft**. The uncertainty grows with look-ahead time, because aircraft
   turn and level off.
5. **Keeps each pair's riskiest moment,** plus the closest the pair
   *actually* came in the recorded tracks.

Pairs that stay inside the volume for more than 60 s in one meeting are
labelled `sustained` (formation flight, the same traffic pattern) and ranked
below real `encounter`s. A pair outside the volume for more than 60 s
(`--meeting-gap-s`) starts a new meeting.

**What the real data taught us** (all are now defaults):

- **Drop non-ICAO addresses.** Rebroadcasts of an aircraft under a stand-in
  address (TIS-B / ADS-R) look like the same aircraft twice at 0 NM.
  Rebroadcasts under a normal address are dropped too when that aircraft
  broadcasts its own position; aircraft heard only through rebroadcasts are
  kept. Test signals on addresses no country uses are dropped
  (`--include-non-icao` keeps all of these).
- **Raise the altitude floor.** Altitudes are pressure altitudes: they equal the
  height above sea level only when the air pressure is 1013.25 hPa, and are off
  by about 27 ft per hPa otherwise. Chicago-area airports sit at 600-800 ft
  above sea level, so a 500 ft floor still lets runway traffic in. The default floor is 1,500 ft (`--min-alt-ft`), applied
  to each aircraft's position at that moment.
- **Expect light aircraft near small airports to dominate the top of the
  list.** That's real proximity, but for traffic that is often in visual
  contact or under ATC control. Raise `--min-alt-ft` (e.g. 10000) to look at
  airliner-altitude traffic only.

All thresholds and uncertainties are command-line options (`--radius-nm`,
`--vertical-ft`, `--horizon`, `--sigma-*`, `--chunk-hours`, `--from` /
`--until`). Output: `PARQUET_DIR/risk_pairs.csv` (one row per pair, ranked)
and `PARQUET_DIR/risk_events.parquet` (every pair and time step evaluated);
`-o PREFIX` changes the prefix. The columns of `risk_pairs.csv` are explained
in [`results/README.md`](../results/README.md). How often the predictions come
true, and what would improve them, is in
[`verify/README.md`](../verify/README.md) and
[`verify/KALMAN.md`](../verify/KALMAN.md).

## Encounter viewer

```bash
python3 tools/encounter_map.py ~/out_full --top 15 -o encounters.html
```

This makes one offline HTML page. It lists the top-ranked encounters (read
from `PARQUET_DIR/risk_pairs.csv`, or `--pairs FILE`) and shows a plan view
and an altitude profile for each, with a slider that moves both aircraft
together. `--window S` sets how many seconds before and after the riskiest
moment are drawn (default 180). No map tiles are used, so it opens anywhere
without a network connection. An example is in
[`results/encounters_first26h.html`](../results/encounters_first26h.html).

## Checking ADS-B against cameras

Describe each camera in a JSON file (copy
[`camera/example_camera.json`](../camera/example_camera.json)): where the lens
is, which way it points, the image size and the field of view. Then:

```bash
# Before mounting: which directions from this spot see the most aircraft big enough to show up
python3 camera/camera_check.py survey ~/out_full --camera cam.json

# Where each aircraft should appear in the image, frame by frame (to label footage)
python3 camera/camera_check.py predict ~/out_full --camera cam.json --from 2026-11-20T18:00Z --until 2026-11-20T18:10Z -o pred.csv

# Fix the camera's pointing from a few aircraft you identified by hand (matches.csv: t,icao_hex,u,v)
python3 camera/camera_check.py calibrate ~/out_full --camera cam.json --matches matches.csv -o cam_cal.json

# Compare detections from footage (det.csv: t,u,v) with ADS-B: matched / unidentified / missing
python3 camera/camera_check.py verify ~/out_full --camera cam_cal.json --detections det.csv -o report.csv
```

`verify` gives three results:

- **Matched:** the error is converted from pixels to metres at the aircraft's
  range.
- **Unidentified:** seen by the camera with no ADS-B. That's an aircraft not
  broadcasting, or something that isn't an aircraft.
- **Missing:** ADS-B says it should be in view and big enough to see, but
  nothing was detected. That's cloud or an obstruction, or a false ADS-B
  report.

**Heights:** ADS-B altitude is barometric. Where the aircraft reports its
GNSS-minus-baro difference (`velocity.gnss_baro_diff_ft`), it's added to get
true height. Otherwise pass the local altimeter setting with `--qnh`.

**Two cameras:** `camera_model.triangulate` turns two cameras' sightings of
the same aircraft into a position that doesn't depend on ADS-B at all.

Not built yet: finding aircraft in the images. Any detector that writes
`t,u,v` rows plugs in.

## Live data from the Pi

```bash
python3 live/pi_ingest.py --host raspberrypi.local --out ~/adsb_live --dsn postgresql:///adsb --exclude-df 0,4,11,16
```

It connects to the Pi's Beast feed (port 30005, already served by
dump1090/readsb). Each hour (`--rotate-seconds`) it archives the raw bytes to
`OUT/raw/`, converts them into `OUT/parquet/<stamp>/`, and appends them to
PostgreSQL, continuing `msg_id` across hours and restarts (`OUT/state.json`).
Pass `--receiver LAT,LON` with the antenna's position for surface positions.

To try it without the Pi, run `python3 tools/fake_pi.py capture.dat --speed 60`
in one window and point `--host localhost --max-clock-error 0` at it (0 because
the replay runs faster than real time).
[`live/TRANSFER_OPTIONS.md`](../live/TRANSFER_OPTIONS.md) compares this with
the alternatives. The short version: the feed averages 8 KB/s, so bandwidth is
never the issue, but losing data and clock sync are.

### Close-approach warnings

```bash
python3 live/live_warnings.py out/ --airports FAACIFP18 -o warnings.csv                 # replay, as fast as possible
python3 live/live_warnings.py --follow ~/adsb_live --airports FAACIFP18 -o warnings.csv # follow a running pi_ingest.py
```

Every 5 s it estimates, for each pair within 40 NM, how likely the two are to come
within 1 NM and 850 ft in the next 5 minutes. From 10% on (`--threshold`) it prints a
warning, and another line when that is over; each warning is one row in the CSV file.
`FAACIFP18` is the FAA's coded procedures file, used for the airports' heights. This is
the `autopilot` version of [`verify/KALMAN.md`](../verify/KALMAN.md), not the
straight-line model of `collision_risk.py`.

- **Most warnings are false.** See [how many](../verify/KALMAN.md#live).
- **Delay.** `pi_ingest.py` hands over a period only when it is over: with the default
  of an hour, warnings come up to an hour late. Use `--rotate-seconds 10` there for some
  10 s plus the conversion. Warnings without delay need a converter that passes on each
  message as it is decoded; it cannot do that yet.
- A pair near the threshold can start and end several times.

## Checking against pyModeS

`tools/compare_pymodes.py` compares the converter's output field by field with
the professor's pyModeS-to-JSON script (`pymodesDecode.py`) on the same
frames. The steps are in the script's header: cut a slice of the capture, run
the professor's script on it, convert the same slice with `--ticks` (frames
are matched on address, DF and time), then compare. The results on the real
capture are in the [README](../README.md#results-on-the-real-capture).

## Known limits

- **The start time is assumed from the file name.** `20261119093600` is read
  as US Central (UTC-6), which matches Group 19's reading of the same capture.
  If the Pi logs in UTC, pass `--start 2026-11-19T09:36:00Z`.
- **The PostgreSQL and ranking timings were measured on the first 26.5 h.**
  The full archive (123.4 h) has been converted, but its load and ranking
  times have not been recorded here.
- **Camera positions and the Pi's address are example values**
  (`camera/example_camera.json`, `raspberrypi.local`) until the real ones are
  known.
- **No aircraft detector yet** for the camera footage; `verify` needs one.
