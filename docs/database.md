# The PostgreSQL database

`beast2parquet` turns a Beast capture into one Parquet file per table.
`db/load_parquet.py` streams those files into a normalized PostgreSQL schema
(`adsb`). This page covers the schema, loading and re-loading, schema
migrations, example queries and sizing.

Files:

| file | what it is |
|---|---|
| `db/schema.sql` | readable reference for the current schema (tables, enum, views) |
| `db/migrations/NNNN_name.sql` | numbered migrations that build and upgrade databases |
| `db/migrate.py` | applies pending migrations (also run by `load_parquet.py --init`) |
| `db/load_parquet.py` | Parquet directory -> PostgreSQL via `COPY` |
| `db/post_load.sql` | foreign keys, secondary indexes, `ANALYZE` (run after loading) |
| `db/queries.sql` | example queries |

## Schema

Everything lives in the schema `adsb` (`SET search_path = adsb, public;`).

**Keys.** Every received frame gets a `msg_id` from `beast2parquet` (1, 2, 3, ...
or, with `--id-offset N`, N+1, N+2, ...). `messages` has one row per frame,
keyed by `msg_id`. Each kind of message has its own table holding only that
kind's fields, keyed by the same `msg_id` (1:1 with `messages`). Nothing is
repeated across tables: a position row does not carry the time or address,
they are one join away.

| table | key | one row per |
|---|---|---|
| `messages` | `msg_id` | frame: time, 12 MHz ticks, ICAO address, DF, TC, signal, corrected flag, raw bytes |
| `identification` | `msg_id` | DF17/18 TC 1-4: callsign, emitter category |
| `airborne_position` | `msg_id` | DF17/18 TC 9-18, 20-22: altitude, CPR fields, decoded lat/lon, how it was decoded (`pos_method`), NIC |
| `surface_position` | `msg_id` | DF17/18 TC 5-8: ground speed, track, CPR fields, lat/lon |
| `velocity` | `msg_id` | DF17/18 TC 19: ground speed / track or airspeed / heading, vertical rate |
| `altitude_reply` | `msg_id` | DF0/4/16/20: altitude, on-ground, flight status |
| `identity_reply` | `msg_id` | DF5/21: squawk, on-ground, flight status |
| `all_call` | `msg_id` | DF11: capability |
| `emergency_status` | `msg_id` | DF17/18 TC 28/1: squawk, emergency state |
| `operational_status` | `msg_id` | DF17/18 TC 31: ADS-B version, NACp, SIL, ... |
| `target_state` | `msg_id` | DF17/18 TC 29/1: selected altitude / heading, autopilot modes |
| `comm_b` | `msg_id` | DF20/21 Comm-B payload: inferred BDS register and its values |
| `mode_ac` | `msg_id` | Mode A/C reply (no address) |
| `aircraft` | `icao` | 24-bit address: first / last seen, message and position counts, latest callsign, category, ADS-B version, non-ICAO flag, totals over all loaded captures |
| `capture` | `capture_id` | loaded capture: source directory, msg_id range, time span, load time, notes |
| `capture_aircraft` | `(capture_id, icao)` | each capture's own aircraft rows (its `aircraft.parquet`); `aircraft` is rebuilt from these |
| `schema_version` | `version` | applied migration |

After loading, `post_load.sql` adds the foreign keys (`messages.icao ->
aircraft`, every per-kind table `-> messages`), a BRIN index on `messages.t`,
a B-tree on `messages (icao, t)` and one on `airborne_position (lat, lon)`.
Building them once after a bulk load is several times faster than maintaining
them during `COPY`.

**Views.**

| view | what |
|---|---|
| `positions` | located airborne positions with time, ICAO, callsign, altitude, signal |
| `velocities` | velocity reports with time and ICAO |
| `flights` | callsign sessions: each (aircraft, callsign) with first / last time and number of identification messages |

**Derivable, therefore not stored.**

- frame length: 56 bits for `df < 16`, else 112 (Mode A/C rows have `df` NULL);
- whether the address was CRC-checked: it is parity-derived for `df IN (0, 4,
  5, 16, 20, 21)`; such frames are kept only for aircraft confirmed by a
  CRC-checked frame in the previous 60 s;
- signal in dBFS: `20*log10(signal/255)`;
- the time, address and DF of a per-kind row: join `messages` on `msg_id`;
- a capture's message count: `count(*)` over its `msg_id` range (with
  `--exclude-df` fewer messages are stored than the range spans).

**Not derivable from the stored messages**, and therefore kept per capture in
`capture_aircraft`: the non-ICAO-address flag (it comes from DF18 control
field bits that are only in `raw`, which may be NULL), and, with
`--exclude-df`, the aircraft counts (`beast2parquet` counts every message,
including the ones the loader skips).

Units: feet, knots, ft/min, degrees, UTC. Squawks are the four octal digits as
an integer (7700 means squawk 7700).

## Loading

```sh
python3 db/load_parquet.py out/ --init --dsn postgresql://postgres@localhost/adsb [--exclude-df 0,4,11,16]
```

| option | effect |
|---|---|
| `--init` | create or upgrade the schema first (applies pending migrations; safe to repeat) |
| `--reset` | `DROP SCHEMA adsb CASCADE`, then create it: deletes all loaded data |
| `--replace` | if this capture is already loaded, delete it and load it again |
| `--dry-run` | report what would be loaded and whether it is already present; write nothing |
| `--exclude-df L` | skip messages with these downlink formats and their per-kind rows; `0,4,11,16` drops the short surveillance replies without positions (about 70 % of messages) |
| `--no-raw` | leave `messages.raw` NULL |
| `--no-post-load` | skip `post_load.sql` (run it later with `psql -f db/post_load.sql`) |
| `--note TEXT` | stored in `capture.notes` |

The DSN defaults to `$ADSB_DSN`. Without `--init`, a database whose schema
is missing or older than the loader is refused with a message saying so.

Output, one line per table with its rate, then a summary:

```
  aircraft                  5,148      0.3 s     20,069 rows/s
  messages             12,868,128     61.9 s    208,013 rows/s   (28,161,684 skipped: DF 0,4,11,16)
  ...
loaded in 106.4 s
capture 1: msg_id 1..41029812, 2026-11-19 15:36:00 .. 2026-11-20 18:09:43 UTC; 12,868,128 messages, 12,897,399 per-kind rows (242,169 rows/s); 5,148 aircraft (5,148 new)
post-load (foreign keys, indexes, ANALYZE) in 53.7 s
```

Tables that take longer than 15 s also print an interim line (`... rows/s`)
every 15 s.

**Several captures in one database.** Each capture needs its own msg_id
range. `beast2parquet` prints the offset for the next one
(`msg_id range: 1..25240 (next capture: --id-offset 25240)`); convert the next
capture with that `--id-offset` and load it the same way. `live/pi_ingest.py`
does this automatically for hourly files. Aircraft totals are rebuilt from
`capture_aircraft` (counts summed, first / last seen as min / max, callsign,
category and ADS-B version from the most recent capture that has one), so the
result does not depend on the order in which captures are loaded.

**Dry run.** `--dry-run` reads only Parquet metadata (and, with
`--exclude-df`, the `msg_id` / `df` columns to count what would be kept) and,
if the database is reachable, the existing captures, read-only:

```
dry run: nothing will be written
  source     /data/real/pq
  msg_id     1..41029812 (41,029,812 ids)
  time       2026-11-19 15:36:00 .. 2026-11-20 18:09:43 UTC (26.56 h)
  database   schema version 2 of 2
  status     already loaded as capture 1 (loaded 2026-11-30 01:41:52): would be skipped (use --replace to load it again)
  rows per table (after --exclude-df 0,4,11,16):
  aircraft                  5,148   (merged into aircraft)
  messages             12,868,128
  ...
```

## Re-loading safely

A capture is identified by its msg_id range. Before writing anything the
loader compares that range with the `capture` rows and the messages already
present:

| situation | default | with `--replace` |
|---|---|---|
| range not present | load | load |
| the same capture is loaded (the only capture overlapping the range, inside it, starting within the capture's time span) | skip, exit 0 | delete it from every table, reload |
| only part of this capture is loaded (e.g. converted with `--hours` before) | abort, exit 1, suggesting `--replace` | delete the part, load the whole |
| range overlaps a different capture, or messages no capture accounts for | abort, exit 1, suggesting the `--id-offset` to re-convert with | abort, exit 1 |

Loading the same directory twice is therefore harmless (`pi_ingest.py`
restarting mid-period, a pipeline re-run). A different `--exclude-df` on a
second run does not trigger a reload: use `--replace` for that.

**One transaction.** The delete of a replaced capture, the aircraft rebuild,
all `COPY`s and the `capture` row are one transaction, holding an advisory
lock so two loaders cannot interleave. Any failure (a bad file, a full disk,
Ctrl-C) leaves the data exactly as it was. Schema migrations (`--init`,
`--reset`) are committed separately, before the load.

**How `--replace` works.** It deletes the msg_id range from the per-kind
tables, then from `messages`, deletes the `capture` row (and with it the
capture's `capture_aircraft` rows), loads the capture again and rebuilds the
`aircraft` rows of every aircraft the old or new capture contained from the
remaining `capture_aircraft` rows. Aircraft that no capture contains any more
are deleted. Nothing is subtracted, so first / last seen and the latest
callsign come out exactly as in a fresh load.

Deleting a message makes PostgreSQL check all 12 per-kind foreign keys, about
75 microseconds a message. For ranges over one million msg_ids the loader
therefore drops the per-kind foreign keys inside the transaction and
`post_load.sql` adds them back afterwards (so do not skip post-load in that
case). Even so, replacing a large capture is slower than a fresh load, because
the indexes from `post_load.sql` are maintained during `COPY`, and the deleted
rows stay in the files until `VACUUM` (they are reused by later loads). For a
database holding a single capture, `--reset` is the faster way to reload it.

Captures loaded before migration 0002 have no `capture_aircraft` rows of
their own. Migration 0002 backfills them exactly when the database holds a
single capture; with several, the combined aircraft rows are attributed to the
first capture (totals stay right), and `--replace` of such a capture is
refused with a message suggesting `--reset`.

## Schema versions and migrations

`schema_version` records the applied migrations. `db/migrate.py` applies the
pending ones in numeric order, each in its own transaction together with its
`schema_version` row, under an advisory lock:

```sh
python3 db/migrate.py --dsn "$ADSB_DSN" --status   # schema version 1 of 2 / pending: 0002_capture_aircraft
python3 db/migrate.py --dsn "$ADSB_DSN"            # schema: applied migration 0002_capture_aircraft
```

`load_parquet.py --init` does the same before loading.

| version | file | change |
|---|---|---|
| 1 | `0001_initial.sql` | the schema as first released |
| 2 | `0002_capture_aircraft.sql` | `capture_aircraft` (per-capture aircraft summaries), with backfill |

A database created before versioning (by running the old `schema.sql`, or the
old loader's `--init`) has no `schema_version` table; `--init` adopts it:
0001 is written with `IF NOT EXISTS` and leaves it as it is, 0002 adds and
backfills `capture_aircraft`.

To change the schema: add `db/migrations/NNNN_what.sql` with the next number
(numbers must be consecutive), make the same change in `db/schema.sql`, and
run `python3 -m pytest -q -m db tests`. `test_migrations_match_schema_sql`
builds one fresh database from `schema.sql` and one from the migrations and
compares columns (names, order, types, nullability, defaults), constraints,
indexes, views and enum labels.

## Example queries

More in `db/queries.sql`.

```sql
SET search_path = adsb, public;

-- what is loaded
SELECT capture_id, source_file, start_time, end_time, first_msg_id, last_msg_id FROM capture ORDER BY capture_id;

-- traffic per hour (local Chicago time)
SELECT date_trunc('hour', t AT TIME ZONE 'America/Chicago') AS hour_local,
       count(*) AS messages, count(DISTINCT icao) AS aircraft
FROM messages GROUP BY 1 ORDER BY 1;

-- one aircraft's track
SELECT t, lat, lon, alt_ft, pos_method FROM positions WHERE callsign = 'SWA2897' ORDER BY t;

-- emergency squawks
SELECT m.t, a.icao_hex, a.callsign, e.squawk, e.emergency
FROM emergency_status e JOIN messages m USING (msg_id) JOIN aircraft a ON a.icao = m.icao
WHERE e.squawk IN (7500, 7600, 7700) OR e.emergency > 0 ORDER BY m.t;

-- callsign sessions
SELECT * FROM flights ORDER BY first_seen LIMIT 50;

-- aircraft and messages received per capture
SELECT c.capture_id, c.start_time, count(*) AS aircraft, sum(ca.n_messages) AS messages_received
FROM capture c JOIN capture_aircraft ca USING (capture_id) GROUP BY c.capture_id ORDER BY 1;
```

## Sizing

The professor's full 5-day capture holds 171.8 M messages. Measured on its
first 26.5 h (41.0 M messages, Chicago area):

| load | messages stored | time | database size |
|---|---|---|---|
| everything | 41 M | about 4 min load + 3 min post-load | 7.9 GB |
| `--exclude-df 0,4,11,16` | 12.9 M | 106 s load + 54 s post-load | 2.8 GB |

The `--exclude-df` row was re-measured for this page on a 2-CPU container
(PostgreSQL 16, default settings); the full-load row is from an earlier
measurement of the same slice. On the same data and machine:

- `--dry-run` (with `--exclude-df`, so it scans `msg_id` / `df`): 2.9 s;
- loading the same directory again (skipped): 1.9 s;
- `--replace` of the 12.9 M message capture: 6.4 min (20 s delete, 5.5 min
  reload into indexed tables, 51 s post-load); the database grew to 5.5 GB
  until `VACUUM`, which is why `--reset` is preferable for a single capture.

Scaled linearly, all 5 days are about 33 GB in full or about 12 GB with
`--exclude-df 0,4,11,16`.

## Tests

`tests/test_db.py` (pytest marker `db`) uses `$ADSB_TEST_DSN`, or
`postgresql://postgres@localhost/adsb_loader_test` (created if missing), and
skips cleanly when no server is reachable. It drops the `adsb` schema of that
database before every test, so never point it at a database you use. The
migration test also creates and drops `<dbname>_ref` and `<dbname>_mig`.

```sh
ADSB_TEST_DSN=postgresql://postgres@localhost/adsb_loader_test python3 -m pytest -q -m db tests
```
