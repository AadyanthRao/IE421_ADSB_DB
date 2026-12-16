# IE 421 ADS-B historical database

Turns the professor's raw ADS-B capture (`20261119093600_beast_binary.tar.bz2`) into:

1. **Parquet tables** via a C++ converter (`converter/`, the `beast2parquet` tool). It replaces the pyModeS-to-JSON script.
2. **A normalized PostgreSQL schema** with a loader (`db/`).
3. **A ranked list of the aircraft pairs most at risk of colliding** (`risk/`).

> **Credit.** The Beast framing, the 12 MHz counter handling and the Mode S / ADS-B decoder (including the even/odd position math) are **IE 421 Group 19's**, from [github.com/ryan-air/IE421-G19-ADSB](https://github.com/ryan-air/IE421-G19-ADSB) (`core/`). `beast2parquet` compiles four of their source files (`crc24`, `altitude`, `cpr`, `decoder`) and their header-only `BeastImporter`. The test generator also uses their `encoder.cpp`. Everything else here is ours: per-aircraft position resolution, Address/Parity filtering, the Parquet and Postgres schemas, the loader and the collision-risk model. Their repo is a git submodule (`external/IE421-G19-ADSB`), pinned to the commit we tested against. FlightAware's [dump1090-fa](https://github.com/flightaware/dump1090) is a second submodule (`external/dump1090-fa`). It isn't built; it's a reference decoder for cross-checking.

## Results on the real capture

We tested on the first 380 MB of the compressed archive. That decompresses to 752 MB of Beast data and covers **26.5 hours** (Nov 19 09:36 to Nov 20 12:09 Central). So the full archive spans several days, not one.

| | pyModeS → JSON (professor's script) | beast2parquet → Parquet |
|---|---|---|
| 20 MB test slice | 243 MB JSON, 41 s | **12.6 MB**, under 1 s |
| 752 MB (26.5 h) | ≈ 9 GB JSON (extrapolated), ≈ 25 min | **362 MB**, 30 s |
| Size vs. raw input | ≈ 12× bigger | ≈ 0.5× (and fully decoded) |

- **41.0 M messages, 5,148 aircraft.** The receiver position estimated from traffic is 41.55 N, 88.06 W (southwest Chicago suburbs).
- **Airborne positions:** 4.38 M. Of these, 94.7% were resolved from an even/odd pair, 4.7% from the aircraft's previous position, 0.6% couldn't be resolved yet, and 253 were rejected by a speed sanity check.
- **Compared field by field with pyModeS** on the same 1.08 M frames (`tools/compare_pymodes.py`): callsigns, latitude/longitude, ground speed, track, vertical rate, altitude replies and squawks agree **100%**. Airborne altitude agrees on 127,081 of 127,082. We also resolve 4,049 positions pyModeS leaves blank.
- **Postgres:**
  - **Everything:** 41 M messages plus their per-type rows load in about 4 min, plus 3 min to build foreign keys and indexes. That comes to **7.9 GB** in Postgres. Each row costs a fixed ~24 bytes of overhead per table, plus index space.
  - **Positions-relevant only:** with `--exclude-df 0,4,11,16`, the 28 M short radar replies that carry no position are skipped (they stay in Parquet). That leaves 12.9 M messages, loading in 96 s + 52 s, for **2.8 GB**.
  - The Parquet files are the compact archive; Postgres is for querying.
- **Collision ranking** over all 26.5 h runs in about a minute: 3.9 M airborne positions, 1.1 M aircraft states on a 5 s grid, 122 k pairs evaluated. It works through the recording 3 hours at a time (`--chunk-hours`), so memory stays around 1 GB whatever the capture length.

**Full archive** (run on WSL): 3.15 GB of Beast data, **123.4 hours** (Nov 19 09:36 to Nov 24 13:00 Central). That's 171.8 M messages and 11,031 aircraft, turned into 1.51 GB of Parquet in 77 s. There were 18.5 M airborne positions, 99.4% of them located.

## Layout

```
external/             git submodules: IE421-G19-ADSB (decoder we build against), dump1090-fa (reference)
converter/            C++: beast2parquet (+ make_encounter, a scripted test capture)
db/schema.sql         normalized schema (tables, enums, views)
db/post_load.sql      foreign keys, BRIN + B-tree indexes, ANALYZE (run after bulk load)
db/load_parquet.py    Parquet directory -> PostgreSQL via COPY
db/queries.sql        example queries (tracks, traffic per hour, emergencies, ...)
risk/collision_risk.py  closest-point-of-approach risk ranking over the tracks
camera/camera_model.py  camera geometry: WGS-84 -> ECEF -> ENU -> pixel, pixel rays, two-camera triangulation
camera/camera_check.py  survey / predict / calibrate / verify: check ADS-B against window cameras
camera/example_camera.json  camera description to copy and edit
live/pi_ingest.py       pull the Pi's live Beast feed: hourly archive -> Parquet -> Postgres
live/TRANSFER_OPTIONS.md  Pi -> computer transfer options compared, with measured data rates
tools/run_pipeline.sh   build + convert + load + rank, end to end
tools/compare_pymodes.py  field-by-field check against the professor's pyModeS script
tools/encounter_map.py  self-contained HTML viewer of the top-ranked encounters
tools/fake_pi.py        serve a recorded capture on TCP like the Pi does (for testing live ingest)
tests/                  16 tests: decoding vs. truth, ranking, camera geometry / calibration /
                        verification / triangulation, live ingest without loss
```

## The schema (one primary key, one table per message type)

```
aircraft (icao PK) ◄── messages (msg_id PK, t, icao, df, tc, signal, ...)
                            ▲  1:1 on msg_id
   ┌──────────────┬─────────┼───────────┬──────────────┬──────────────┐
identification  airborne_position  surface_position  velocity  altitude_reply ...
(callsign)      (alt, cpr, lat/lon)  (gs, lat/lon)   (gs, trk, vr) (alt, ground)
   + identity_reply, all_call, emergency_status, operational_status,
     target_state, comm_b, mode_ac        capture (provenance per loaded file)
```

- `messages` holds only what every frame has in common. Each per-type table holds only that type's fields and shares `msg_id`. Time, address and signal strength are stored once per message, never repeated.
- **Views** `positions`, `velocities` and `flights` do the common joins.
- The **raw frame bytes** and the **receiver's 12 MHz counter** are opt-in (`--raw`, `--ticks`): one is already fully decoded, the other is already in `t` at nanosecond resolution. Turn `--ticks` on for multilateration across receivers.
- **Not stored at all:** values that follow from `df`, namely frame length (56 or 112 bits) and whether the address came from parity rather than a checked CRC.
- **Indexes:** BRIN on `t` (rows arrive in time order, so a day's index is tiny), plus B-tree indexes on `(icao, t)` and on `(lat, lon)`.

## Running it on Windows (WSL)

Group 19's decoder uses GCC/Clang features (`__int128`), so build it in **WSL** (Ubuntu inside Windows). Native MSVC won't work. One-time setup:

1. Click **Start**, type `PowerShell`, right-click **Windows PowerShell** → **Run as administrator**.
2. Run `wsl --install -d Ubuntu`. When it finishes, **restart** the computer.
3. After the restart an **Ubuntu** window opens on its own (or Start → type `Ubuntu` → Enter). Pick a username and password when it asks.
4. In that Ubuntu window, paste each line and press Enter:
   ```bash
   sudo apt update && sudo apt install -y build-essential cmake python3-venv postgresql
   python3 -m venv ~/adsb-venv && source ~/adsb-venv/bin/activate
   pip install pyarrow pandas scipy psycopg2-binary pytest
   sudo service postgresql start
   sudo -u postgres createuser -s $USER && createdb adsb
   ```
   Your Windows folder appears in Ubuntu as `/mnt/c/Users/aadya/...`.

Each new Ubuntu window afterwards: `source ~/adsb-venv/bin/activate && sudo service postgresql start`.

### Get the code

```bash
git clone --recursive <repo URL> IE421_ADSB_DB
cd IE421_ADSB_DB
```

### Build and test

```bash
cd /mnt/c/Users/aadya/Downloads/Academics/MSAE/IE421/Playground_11292026/IE421_ADSB_DB
git submodule update --init        # fetches external/ (skip if you cloned with --recursive)
cmake -S converter -B converter/build
cmake --build converter/build -j
python3 -m pytest -q tests          # 16 passed
```

`converter/build` must be created inside WSL. If CMake can't find pyarrow, activate the venv first, or add `-DPython3_EXECUTABLE=$(which python3)`.

### Convert, rank, load: the whole archive in one command

```bash
export ADSB_DSN=postgresql:///adsb
tools/run_pipeline.sh ../adsb/20261119093600_beast_binary.tar.bz2 ~/out_full
```

This streams the capture straight out of the archive, so nothing is extracted to disk. It runs in this order: convert, load into Postgres, then rank. A ranking failure can't undo the first two. The archive is **gzip, despite the `.bz2` name**; `tar` detects that. Expect a few minutes to convert and roughly 15–20 minutes to load into Postgres for several days of traffic. Keep `OUT_DIR` inside WSL's own disk (`~/...`), not `/mnt/c`: it's much faster.

Or step by step:

```bash
converter/build/beast2parquet capture.dat -o out/            # start time read from the file name
tar -xOf capture.tar.bz2 | converter/build/beast2parquet - -o out/ --start 2026-11-19T09:36:00-06:00
python3 db/load_parquet.py out/ --init --dsn postgresql:///adsb [--exclude-df 0,4,11,16]
python3 risk/collision_risk.py out/ --top 20                 # -> out/risk_pairs.csv
psql adsb -f db/queries.sql
```

Useful converter options: `--hours H` / `--from H` (convert a window), `--receiver LAT,LON`, `--id-offset N` (append another capture to the same database; the converter prints the value to use), `--fix-single-bit`, `--raw`, `--ticks`.

## How positions are resolved

Aircraft report positions in an encoded form (CPR) that needs either an even/odd pair of reports or a nearby reference point. For each aircraft, `beast2parquet`:

1. **Pairs** an even and an odd report less than 10 s apart (25 s on the ground) to get an exact position (`pos_method = global`).
2. Otherwise **decodes relative to** the aircraft's own last position, if it's under 10 min old (`local`).
3. **Rejects** any fix implying more than 1,500 kt from the previous one (`rejected`), and starts that aircraft over.

Surface positions need a rough reference to pick the right quadrant. They use `--receiver`, or a receiver position estimated from the first 500 paired airborne fixes.

Short replies whose address comes from parity rather than a checked CRC (DF0/4/5/16/20/21) are kept only for aircraft confirmed by a CRC-checked frame in the last 60 s. Otherwise corrupted replies would create phantom aircraft.

## How collision risk is ranked

Every 5 s, `collision_risk.py`:

1. **Advances** each aircraft's last position and velocity to that moment.
2. **Finds pairs** within 40 NM and 6,000 ft of each other.
3. **Projects both straight ahead** and computes the closest point of approach within the next 5 minutes: time, horizontal miss and vertical miss.
4. **Converts that into the probability** of coming within **1 NM and 1,000 ft**. The uncertainty grows with look-ahead time, because aircraft turn and level off.
5. **Keeps each pair's riskiest moment,** plus the closest the pair *actually* came in the recorded tracks.

Pairs that stay inside the volume for more than 60 s in one meeting are labelled `sustained` (formation flight, the same traffic pattern) and ranked below real `encounter`s.

**What the real data taught us** (all are now defaults):

- **Drop non-ICAO addresses.** Rebroadcasts of an aircraft under a stand-in address (TIS-B / ADS-R) look like the same aircraft twice at 0 NM. Rebroadcasts under a normal address are dropped too when that aircraft broadcasts its own position; aircraft heard only through rebroadcasts are kept.
- **Raise the altitude floor.** Altitudes are above sea level, and Chicago-area airports sit at 600–800 ft, so a 500 ft floor still lets runway traffic in. The default floor is 1,500 ft (`--min-alt-ft`), applied to each aircraft's position at that moment.
- **Expect light aircraft near small airports to dominate the top of the list.** That's real proximity, but for traffic that is often in visual contact or under ATC control. Raise `--min-alt-ft` (e.g. 10000) to look at airliner-altitude traffic only.

All thresholds and uncertainties are command-line options (`--radius-nm`, `--vertical-ft`, `--horizon`, `--sigma-*`).

## Checking ADS-B against cameras (`camera/`)

Describe each camera in a JSON file (copy `camera/example_camera.json`): where the lens is, which way it points, the image size and the field of view. Then:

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

- **Matched:** the error is converted from pixels to metres at the aircraft's range.
- **Unidentified:** seen by the camera with no ADS-B. That's an aircraft not broadcasting, or something that isn't an aircraft.
- **Missing:** ADS-B says it should be in view and big enough to see, but nothing was detected. That's cloud or an obstruction, or a false ADS-B report.

**Heights:** ADS-B altitude is barometric. Where the aircraft reports its GNSS-minus-baro difference, it's added to get true height. Otherwise pass the local altimeter setting with `--qnh`.

**Two cameras:** `camera_model.triangulate` turns two cameras' sightings of the same aircraft into a position that doesn't depend on ADS-B at all.

Not built yet: finding aircraft in the images. Any detector that writes `t,u,v` rows plugs in.

## Live data from the Pi (`live/`)

```bash
python3 live/pi_ingest.py --host raspberrypi.local --out ~/adsb_live --dsn postgresql:///adsb --exclude-df 0,4,11,16
```

It connects to the Pi's Beast feed (port 30005, already served by dump1090/readsb). Each hour it archives the raw bytes, converts them, and appends them to Postgres, continuing msg_id across hours and restarts.

To try it without the Pi, run `python3 tools/fake_pi.py capture.dat --speed 60` in one window and point `--host localhost` at it. `live/TRANSFER_OPTIONS.md` compares this with the alternatives. The short version: the feed averages 8 KB/s, so bandwidth is never the issue, but losing data and clock sync are.

## Encounter viewer

```bash
python3 tools/encounter_map.py ~/out_full --top 15 -o encounters.html
```

This makes one offline HTML page. It lists the top-ranked encounters and shows a plan view and an altitude profile for each, with a slider that moves both aircraft together.

## Known limits and next steps

- **Untested on the full archive.** It was only run on the first 380 MB. The converter streams, so size isn't a concern, but run `tools/run_pipeline.sh` on the full file to get the whole picture.
- **The start time is assumed from the file name.** `20261119093600` is read as US Central (UTC−6), which matches Group 19's reading of the same capture. If the Pi logs in UTC, pass `--start 2026-11-19T09:36:00Z`.
- **Next pieces:**
  - an aircraft detector for the camera footage, which feeds `camera_check.py verify`;
  - the real camera positions and the Pi's address, to replace the example values.
