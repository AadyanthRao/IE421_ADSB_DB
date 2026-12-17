# beast2parquet

`converter/build/beast2parquet` turns a recorded Mode-S Beast byte stream
(12 MHz receiver counter) into one Parquet file per table, ready for
`db/load_parquet.py` or for pandas / pyarrow / DuckDB.

```
beast2parquet IN|- -o OUTDIR [options]
```

Build (from the project root; `G19_CORE` can be left out when the
`external/IE421-G19-ADSB` submodule is checked out):

```
cmake -S converter -B converter/build -DG19_CORE=<IE421-G19-ADSB clone>/core
cmake --build converter/build -j
```

## Options

| Option | Meaning |
|---|---|
| `IN` | Beast byte stream file, or `-` for stdin (`tar -xOf capture.tar.bz2 \| beast2parquet - ...`). |
| `-o`, `--out DIR` | Output directory. Created if missing (parents too). See [Safe output](#safe-output). |
| `--force` | Replace the tables of a `DIR` that already holds `.parquet` files. Without it such a `DIR` is refused (exit 1) before any input is read. |
| `--stats-json FILE` | Also write every number of the end-of-run summary to `FILE` as JSON (schema below). Written after the tables are in place, through a temporary file and a rename. |
| `--start TIME` | UTC time of the first frame: ISO 8601 with a zone, fixed field widths, e.g. `2026-11-19T09:36:00-06:00`, `2026-11-19T15:36:00Z`, `2026-11-19T15:36:00.25Z` (fraction to the nanosecond). Impossible dates or times (`2026-02-29`, `24:00`, offset `+24:00`) are rejected. |
| `--utc-offset H` | Default `-6`. Without `--start`, the start time is the leading `YYYYMMDDhhmmss` of the input file name read as local time at this offset. With neither, timestamps count from 1970-01-01T00:00:00Z. |
| `--receiver LAT,LON` | Receiver position, used as the reference for surface positions. Default: the median of the first 500 globally decoded airborne positions. |
| `--from H` | Skip the first `H` hours of the input (`H` >= 0). |
| `--hours H` | Convert only `H` hours, starting at `--from` (`H` <= 0 means everything). |
| `--id-offset N` | The first `msg_id` is `N+1` (to load several captures into one database). `N` is a whole number >= 0. |
| `--ap-state FILE` | For consecutive files of one receiver connection (`live/pi_ingest.py`): read the receiver's clock and the addresses confirmed in the last 60 s from the previous file, and write them for the next. |
| `--max-clock-error S` | With `--ap-state`: go by `--start` instead of the carried clock when they are more than `S` seconds apart. Default `0`: never. `live/pi_ingest.py` passes 0.5. |
| `--rows-per-group N` | Parquet row group size, default 1000000 (values below 1000 become 1000). |
| `--fix-single-bit` | Repair DF17/18 frames one bit away from a valid CRC. |
| `--raw` | Also store each frame's raw bytes (`messages.raw`). |
| `--ticks` | Also store the receiver's raw 12 MHz counter (`messages.ticks`). |
| `--version` | Print `beast2parquet <version>` (e.g. `beast2parquet 1.1.0`) and exit 0. The version is `project(... VERSION ...)` in `converter/CMakeLists.txt`. |
| `-h`, `--help` | Print the help and exit 0. |

## Output tables

One file per table, `DIR/<table>.parquet`. Every table but `aircraft` is
keyed by `msg_id` (1:1 with a row of `messages`); the columns match
`db/schema.sql` one to one, see there for each column.

| Table | Rows |
|---|---|
| `messages` | Every frame kept: `msg_id`, `t` (UTC ns), `ticks`, `icao`, `df`, `tc`, `signal`, `corrected`, `raw`. |
| `identification` | DF17/18 TC 1-4: callsign, emitter category. |
| `airborne_position` | DF17/18 TC 9-18, 20-22: altitude, CPR fields, decoded lat/lon and how (`global`, `local`, `none`, `rejected`). |
| `surface_position` | DF17/18 TC 5-8. |
| `velocity` | DF17/18 TC 19. |
| `altitude_reply` | DF0/4/16/20. |
| `identity_reply` | DF5/21 (squawk). |
| `all_call` | DF11. |
| `emergency_status` | DF17/18 TC 28. |
| `operational_status` | DF17/18 TC 31. |
| `target_state` | DF17/18 TC 29. |
| `comm_b` | DF20/21 Comm-B payload. |
| `mode_ac` | Beast type `1` (Mode A/C, no address). |
| `aircraft` | One row per 24-bit address: first/last seen, message and position counts, last callsign, category, ADS-B version. |

All 14 files are always written, also when a table (or the whole input) is
empty.

## Safe output

A dataset in `DIR` is either complete or not there:

* Tables are written into a hidden staging directory and moved into `DIR`
  only after every table has been closed without error.
  * `DIR` does not exist: staging is `.<DIR name>.beast2parquet-partial-<pid>`
    next to it, renamed to `DIR` in one step at the end.
  * `DIR` exists: staging is `DIR/.beast2parquet-partial-<pid>`; at the end
    each table file is renamed into `DIR` (each rename is atomic and replaces
    the old table of the same name). Other files in `DIR` are left alone.
* On a write error (disk full, file size limit...), a read error on the
  input, or SIGINT / SIGTERM (Ctrl-C), the staging directory is removed and
  `DIR` is left as it was. A second Ctrl-C kills at once.
* Only a hard kill (SIGKILL, a crash, or a second Ctrl-C) can leave a
  `*.beast2parquet-partial-*` directory behind. It never looks like a
  dataset (hidden, and not `DIR`) and can be deleted.
* `DIR` already holding `.parquet` files is refused unless `--force`.

The printed summary (stdout) is unchanged from earlier versions and is still
printed after the tables are in place; `live/pi_ingest.py` reads
`decode: N messages written` and `--id-offset N` from it.

## Exit status

| Code | Meaning |
|---|---|
| 0 | Success: all tables are in `DIR` (and `--stats-json` written). |
| 1 | Error, with a message on stderr: bad option or value, unreadable input, `DIR` not a directory or already holding `.parquet` files without `--force`, read or write error. Nothing was written to `DIR`. One exception: if only writing the summary to stdout or the `--stats-json` file fails, the message says so and the tables in `DIR` are complete. |
| 128+N | Interrupted by signal N (130 for SIGINT, 143 for SIGTERM). Nothing was written to `DIR`. |

## Stats JSON (`--stats-json`)

Schema version 1. Every count is an integer; the field `schema` changes only
on incompatible changes. Example (the scripted 600 s capture,
`--start 2026-11-19T15:36:00Z`, tables shortened):

```json
{
  "schema": 1,
  "beast2parquet_version": "1.1.0",
  "run": {"started_utc": "2026-11-30T07:38:40Z", "elapsed_s": 0.026},
  "input": {"path": "enc.beast", "bytes": 532381},
  "start": {"time_utc": "2026-11-19T15:36:00Z", "ns": 1795102560000000000, "source": "option"},
  "frames": {"total": 25241, "mode_ac": 0, "mode_s_short": 7001, "mode_s_long": 18240,
             "status_skipped": 0, "outside_window": 0, "traffic_hours": 0.166667},
  "parser": {"truncated": 0, "bad_type": 0, "skipped_bytes": 0},
  "counter": {"wraps": 0, "resets": 0, "out_of_order": 0},
  "decode": {"messages_written": 25240, "bad_crc": 0, "bad_length": 0, "unknown_df": 0,
             "ap_unconfirmed_dropped": 1},
  "positions": {"airborne": {"total": 8400, "global": 8389, "local": 4, "unresolved": 7, "rejected": 0},
                "surface": {"total": 600, "located": 564}},
  "receiver": {"lat": 40.039215, "lon": -87.752991, "estimated": true},
  "msg_id": {"first": 1, "last": 25240, "next_id_offset": 25240},
  "out_dir": "pq",
  "tables": {"messages": {"rows": 25240, "bytes": 10226}, "...": {},
             "aircraft": {"rows": 8, "bytes": 3321}},
  "parquet_bytes": 158256
}
```

| Field | Meaning |
|---|---|
| `schema`, `beast2parquet_version` | Report schema version; converter version (`--version`). |
| `run.started_utc`, `run.elapsed_s` | Wall-clock start of the run (UTC, seconds); conversion time in seconds. |
| `input.path`, `input.bytes` | `IN` as given (`-` for stdin); bytes read. |
| `start.time_utc`, `start.ns`, `start.source` | UTC time of the first frame (`null` with no start time), as ns since the epoch, and where it came from: `option` (`--start`), `file_name`, or `none`. |
| `frames.*` | Beast frames parsed: `total` = `mode_ac` + `mode_s_short` + `mode_s_long` + `status_skipped` + `outside_window`, where the first three count converted frames by type and `outside_window` counts frames outside `--from` / `--hours`; `traffic_hours` = time from the first to the last converted frame. |
| `parser.*` | Framing problems: truncated frames, unknown frame types, bytes skipped to resynchronise. |
| `counter.*` | 12 MHz counter wraps, resets, and small backward steps (reordering). |
| `decode.messages_written` | Rows of `messages` (= `tables.messages.rows`). |
| `decode.bad_crc`, `bad_length`, `unknown_df`, `ap_unconfirmed_dropped` | Frames dropped: CRC failure, wrong length, unknown downlink format, Address/Parity frame from an aircraft not confirmed by a CRC-checked frame in the last 60 s. |
| `positions.airborne.*` | `total` = rows of `airborne_position` = `global` + `local` + `unresolved`; `rejected` = fixes dropped by the speed check (counted in `unresolved` too). |
| `positions.surface.*` | `total` = rows of `surface_position`; `located` = rows with lat/lon. |
| `receiver` | `{lat, lon, estimated}` (`estimated`: true if not given with `--receiver`), or `null` when unknown. |
| `msg_id.first`, `msg_id.last` | Range of `msg_id` written (`null` when nothing was written). |
| `msg_id.next_id_offset` | `--id-offset` for the next capture loaded into the same database. |
| `out_dir` | `-o` as given. |
| `tables.<name>.rows`, `tables.<name>.bytes` | Rows and file size of each of the 14 tables. |
| `parquet_bytes` | Sum of the table file sizes. |

## Tests

C++ unit tests of the pure helpers (`converter/src/util.hpp`: ISO 8601 and
file-name time parsing, `days_from_civil`, squawk / category / callsign /
address formatting, `distance_nm`, JSON escaping), built with the converter
and registered with CTest:

```
ctest --test-dir converter/build --output-on-failure
# or directly: converter/build/test_util   ->  "87 checks, 0 failed"
```

Command-line tests (empty, garbage and truncated input, stdin, `--stats-json`
against the Parquet row counts, `--force` and refusal to overwrite, nothing
left behind after a read error or Ctrl-C, `--version`) are in
`tests/test_converter.py` and run with the rest of the suite:

```
python3 -m pytest -q tests
```

## Sanitizer build

`-DADSB_SANITIZE=ON` builds everything with
`-fsanitize=address,undefined,float-cast-overflow` (GCC leaves
float-cast-overflow out of `undefined`) and makes UBSan errors fatal. Use a
separate build directory:

```
cmake -S converter -B converter/build/asan -DADSB_SANITIZE=ON -DCMAKE_BUILD_TYPE=RelWithDebInfo \
      -DG19_CORE=<IE421-G19-ADSB clone>/core
cmake --build converter/build/asan -j
ctest --test-dir converter/build/asan
converter/build/asan/beast2parquet capture.dat -o /tmp/pq_asan
head -c 1000000 /dev/urandom | converter/build/asan/beast2parquet - -o /tmp/pq_rand
```

A clean run prints the usual summary and nothing from AddressSanitizer,
LeakSanitizer or `runtime error:`. Arrow and Parquet come from the pyarrow
wheel and are not instrumented; the sanitizers cover the converter, the
Group 19 decoder sources it builds, and their calls into Arrow.
