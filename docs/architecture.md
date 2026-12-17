# Architecture

The system turns Mode S "Beast" bytes (a recorded capture, or the live feed
from the Raspberry Pi) into decoded, normalized tables, and then answers three
questions from them: what happened (SQL over PostgreSQL), which aircraft pairs
came closest to colliding (`risk/`), and whether ADS-B agrees with what a
camera sees (`camera/`).

This page is the one-page overview: the pieces, how data moves between them,
and why each design choice was made. Column-level detail is in the
[data dictionary](data-dictionary.md); the other pages are listed in the
[documentation index](README.md).

## Data flow

```mermaid
flowchart LR
    subgraph sources["Sources"]
        pi["Raspberry Pi receiver<br/>dump1090-fa / readsb<br/>Beast on TCP port 30005"]
        cap["Recorded capture<br/>YYYYMMDDhhmmss_beast_binary.dat<br/>(or the .tar.bz2 archive, streamed)"]
    end

    live["live/pi_ingest.py<br/>hourly raw archive"]
    b2p["converter: beast2parquet (C++)<br/>Group 19 framing + decoder<br/>CPR resolution, Address/Parity filter"]
    pq[("Parquet tables<br/>one file per table<br/>(the archive)")]
    load["db/load_parquet.py<br/>COPY, then post_load.sql"]
    pg[("PostgreSQL<br/>schema adsb<br/>(for queries)")]
    risk["risk/collision_risk.py<br/>CPA risk, chunked"]
    csv["risk_pairs.csv<br/>risk_events.parquet"]
    viewer["tools/encounter_map.py<br/>offline HTML viewer"]
    camjson["camera JSON<br/>(+ matches / detections CSV)"]
    camchk["camera/camera_check.py<br/>survey / predict / calibrate / verify"]
    camout["predictions, calibrated camera,<br/>verify report (CSV / JSON)"]

    pi -- "TCP 30005" --> live
    live -- "closed period file" --> b2p
    live -- "--dsn: per period" --> load
    cap --> b2p
    b2p --> pq
    pq --> load --> pg
    pq --> risk --> csv
    csv --> viewer
    pq --> viewer
    pq --> camchk
    camjson --> camchk --> camout
```

| Stage | Code | Input | Output |
|---|---|---|---|
| Live capture | `live/pi_ingest.py` | Beast bytes from `HOST:30005` | `OUT/raw/<UTC stamp>_beast.dat` per period (hourly by default), then `OUT/parquet/<stamp>/`, then PostgreSQL with `--dsn` |
| Convert | `converter/src/beast2parquet.cpp` | a Beast file or stdin | 14 Parquet files (13 message tables + `aircraft`) and a summary on stdout |
| Load | `db/load_parquet.py`, `db/schema.sql`, `db/post_load.sql` | a Parquet directory | rows in schema `adsb`, one `capture` row, then foreign keys, indexes and `ANALYZE` |
| Rank | `risk/collision_risk.py` | a Parquet directory | `PREFIX_pairs.csv` (ranked pairs) and `PREFIX_events.parquet` (every pair and time step evaluated); `PREFIX` defaults to `PARQUET_DIR/risk` |
| View | `tools/encounter_map.py` | a Parquet directory and its `risk_pairs.csv` | one self-contained HTML page |
| Camera check | `camera/camera_check.py`, `camera/camera_model.py` | a Parquet directory and a camera JSON | CSV / JSON (see the [user guide](user-guide.md#checking-ads-b-against-cameras)) |
| End to end | `tools/run_pipeline.sh` | a capture or its archive | build, convert, load, rank (in that order) |

The risk ranking, the viewer and the camera check read **Parquet, not
PostgreSQL**, so they work without a database at all.

## Schema

```mermaid
erDiagram
    aircraft ||--o{ messages : "icao (NULL for Mode A/C)"
    messages ||--o| identification : msg_id
    messages ||--o| airborne_position : msg_id
    messages ||--o| surface_position : msg_id
    messages ||--o| velocity : msg_id
    messages ||--o| altitude_reply : msg_id
    messages ||--o| identity_reply : msg_id
    messages ||--o| all_call : msg_id
    messages ||--o| emergency_status : msg_id
    messages ||--o| operational_status : msg_id
    messages ||--o| target_state : msg_id
    messages ||--o| comm_b : msg_id
    messages ||--o| mode_ac : msg_id
    capture ||..|{ messages : "first_msg_id..last_msg_id"
    capture ||--o{ capture_aircraft : capture_id
    aircraft ||--o{ capture_aircraft : icao

    aircraft {
        integer icao PK
        char icao_hex UK
        timestamptz first_seen
        timestamptz last_seen
        bigint n_messages
        bigint n_positions
        varchar callsign
        char category
        smallint adsb_version
        boolean non_icao
    }
    messages {
        bigint msg_id PK
        timestamptz t
        bigint ticks "opt-in"
        integer icao FK
        smallint df
        smallint tc
        smallint signal
        boolean corrected
        bytea raw "opt-in"
    }
    capture {
        smallserial capture_id PK
        text source_file
        bigint first_msg_id
        bigint last_msg_id
        timestamptz start_time
        timestamptz end_time
    }
    airborne_position {
        bigint msg_id PK
        integer alt_ft
        integer cpr_lat
        integer cpr_lon
        double lat
        double lon
        pos_method pos_method
    }
    surface_position {
        bigint msg_id PK
        real gs_kt
        double lat
        double lon
        pos_method pos_method
    }
    velocity {
        bigint msg_id PK
        smallint subtype
        real gs_kt
        real track_deg
        integer vrate_fpm
    }
    identification {
        bigint msg_id PK
        varchar callsign
        char category
    }
```

Only the main columns of each table are drawn; the
[data dictionary](data-dictionary.md) lists all of them, including the eight
tables the diagram shows only as relationships (`altitude_reply`,
`identity_reply`, `all_call`, `emergency_status`, `operational_status`,
`target_state`, `comm_b`, `mode_ac`).

- Each per-kind table holds **at most one row per message** (its primary key
  is `msg_id`, also a foreign key to `messages`). A message usually has a row
  in exactly one of them. The exceptions: a DF20 or DF21 reply has a row in
  `altitude_reply` or `identity_reply` **and** one in `comm_b`; a DF24 frame,
  an ADS-B type code with no table (TC 0, 23-27, 30) or a TC 28/29/31 frame
  the decoder could not decode has a row in `messages` only.
- `capture` is provenance. It is not joined by a foreign key; it records the
  `msg_id` range each loaded directory occupies.
- Foreign keys and secondary indexes are added by `db/post_load.sql` **after**
  the bulk load (see [below](#loading-bulk-first-constraints-after)).
- Views `positions`, `velocities` and `flights` do the common joins.

## Design decisions

### Parquet is the archive, PostgreSQL is for queries

`beast2parquet` writes one Parquet file per table (zstd-compressed columns,
row groups of 1,000,000 rows by default). Those files are the complete,
compact record; PostgreSQL is a query layer loaded from them and can be
rebuilt at any time.

Why: on the first 26.5 h of the real capture the Parquet output is **362 MB**
(about half the raw Beast input, and fully decoded), while the same data in
PostgreSQL is **7.9 GB**, because every row pays a fixed per-row overhead in
each table plus index space. Loading with `--exclude-df 0,4,11,16` (skipping
the short replies that carry no position) brings PostgreSQL down to 2.8 GB;
the skipped rows remain in Parquet. Columnar files also let the analysis
scripts read only the columns and row groups they need, with no server.

The raw frame bytes (`messages.raw`, `--raw`) and the receiver's 12 MHz
counter (`messages.ticks`, `--ticks`) are **off by default**: the bytes are
already fully decoded into the other columns, and the counter is already in
`t` at nanosecond resolution. `--ticks` exists for multilateration across
receivers.

### Normalization: store each fact once

`messages` holds only what every frame has: when (`t`), from whom (`icao`),
what kind (`df`, `tc`), how strong (`signal`), and whether a bit was repaired
(`corrected`). Each kind of message has its own table with only that kind's
fields. A position row therefore does not repeat the time or the address;
they are one join away, and the views do that join.

Not stored at all, because they follow from `df`:

- **frame length**: 56 bits for `df < 16`, 112 bits otherwise (Mode A/C rows
  have `df` NULL);
- **address source**: for DF0, 4, 5, 16, 20, 21 and 24 the address is
  recovered from the parity field (Address/Parity) rather than checked by CRC.

`aircraft` holds one row per 24-bit address with per-aircraft summaries
(first/last seen, counts, latest callsign, category, ADS-B version), so
"who was there" does not need a scan of `messages`.

### `msg_id` is the single key

Every frame that is kept gets a `msg_id`, assigned sequentially in input order
starting at `--id-offset + 1` (`uint64` in Parquet, `bigint` in PostgreSQL).
It is the primary key of `messages` and of every per-kind table, so any join
is an equality on one integer column.

Because the receiver's time never runs backwards in the converter's output
(see the next section), **`msg_id` increases with time**. Two parts of the
code rely on that: `collision_risk.load_tracks` turns a time window into a
`msg_id` range and reads only the overlapping row groups of every table, and
the loader's `--exclude-df` keeps a bitmap over the `msg_id` range.

Several captures share one database by giving each a disjoint range:
`beast2parquet` prints `msg_id range: A..B (next capture: --id-offset B)`, and
`live/pi_ingest.py` keeps the next offset in `OUT/state.json` so the numbering
continues across periods and restarts.

### Time: 12 MHz counter to UTC

A Beast frame carries a 48-bit timestamp from the receiver's 12 MHz counter,
not a wall-clock time. Group 19's `BeastImporter` unwraps it into nanoseconds
(`rx_ns = ticks * 10^9 / 12*10^6`, rounded down) and handles the irregular
cases:

- a 48-bit wrap continues exactly;
- a small backwards step (frames written slightly out of order) keeps the
  previous time, so time never runs backwards (counted as "out of order");
- a larger backwards step (the receiver's decoder restarted) continues 1 ms
  after the previous frame, because the real outage length is unknown
  (counted as "resets").

The converter then sets `t = start + (rx_ns - rx_ns of the first frame)`. The
start time comes from, in order:

1. `--start` (ISO 8601 with `Z` or `+hh:mm`, fractional seconds allowed);
2. otherwise the leading `YYYYMMDDhhmmss` of the input file name, read as
   local time at `--utc-offset` (default **-6 h, US Central standard time**);
3. otherwise the Unix epoch, so `t` is simply time since the first frame.

The file-name rule is an **assumption**: `20261119093600` is read as
2026-11-19 09:36:00 Central, which matches Group 19's reading of the same
capture. If the recording machine logged in UTC, pass
`--start 2026-11-19T09:36:00Z`. `tools/run_pipeline.sh` applies the same
Central-time rule when it streams an archive (stdin has no file name), and
`live/pi_ingest.py` passes `--start` from the computer's UTC clock at the
first byte of each period (keep it NTP-synced). It is used for the first
period of a connection, and later when the receiver's clock is more than
0.5 s away from it.

Parquet keeps `t` in nanoseconds; PostgreSQL `timestamptz` keeps
microseconds, so the loader truncates.

### Position resolution (CPR)

Positions are sent in Compact Position Reporting form: a 17-bit latitude and
longitude fraction within a zone, which needs either an even/odd pair of
reports or a nearby reference to become a latitude/longitude. The per-frame
CPR math (`cpr_global_*`, `cpr_local_*`) is Group 19's; the per-aircraft
state that decides which to use is in `beast2parquet`:

1. **Global**: pair the report with the aircraft's most recent report of the
   other parity if it is at most **10 s** old (25 s for surface positions).
2. **Local**: otherwise decode relative to the aircraft's last accepted
   position if it is at most **10 min** old (airborne reports only use an
   airborne reference).
3. **Rejected**: if the result implies more than **1,500 kt plus 3 NM** of
   slack from the last accepted position, the fix is dropped and the stored
   position forgotten, so the next even/odd pair starts afresh.
4. Otherwise the position stays NULL (`none`) until a pair arrives.

The method is recorded per row in `pos_method` (enum `global`, `local`,
`none`, `rejected`), and the received CPR fractions are kept (`cpr_odd`,
`cpr_lat`, `cpr_lon`), so any position can be re-derived. Surface positions
also need a reference to pick the right quadrant: the aircraft's own last
position, or the receiver position (`--receiver LAT,LON`, or the median of
the first 500 globally decoded airborne fixes).

On the first 26.5 h of the real capture this resolved 94.7% of airborne
positions globally and 4.7% locally; 0.6% were unresolved and 253 rejected.

### Address/Parity filtering

Most short replies (DF0, 4, 5, 16, 20, 21, 24) do not carry a checkable
CRC: the address is XORed into the parity field, so any corrupted reply still
"decodes" to some address. Keeping them all would create phantom aircraft.
`beast2parquet` keeps such a frame only if the same address sent a
**CRC-checked** frame (DF11, 17 or 18) in the previous **60 s**; the rest are
counted in the summary ("Address/Parity from unconfirmed aircraft dropped").
A DF11 reply counts as CRC-checked when its parity matches except for the
interrogator code overlaid on the low 7 bits, as Group 19's decoder checks it.

### Reusing Group 19's decoder

The Beast framing, the counter unwrapping, the CRC, altitude and CPR code and
the Mode S / ADS-B field decoder are IE 421 Group 19's
([ryan-air/IE421-G19-ADSB](https://github.com/ryan-air/IE421-G19-ADSB),
`core/`). Their repository is a git submodule at `external/IE421-G19-ADSB`,
pinned to the commit tested against. `converter/CMakeLists.txt` compiles only
four of their sources (`crc24`, `altitude`, `cpr`, `decoder`) plus the
header-only `BeastImporter`, so their full real-time pipeline and its
dependencies are not needed; the test-capture generator `make_encounter`
also uses their `encoder.cpp`.

Why: their decoder was already tested against the same capture, and reusing
it lets this project concentrate on what turns per-frame decoding into a
database: per-aircraft position state, Address/Parity filtering, the schemas,
the loader and the analyses. FlightAware's
[dump1090-fa](https://github.com/flightaware/dump1090) is a second submodule
(`external/dump1090-fa`), not built, kept as a reference decoder. The decoded
fields were also checked against pyModeS (`tools/compare_pymodes.py`).

### Loading: bulk first, constraints after

`db/load_parquet.py` streams each table in record batches of 500,000 rows
through `COPY ... FROM STDIN` (CSV), so memory stays flat whatever the
capture size. Foreign keys, the BRIN index on `messages.t`, the B-tree on
`(icao, t)` and the partial index on airborne `(lat, lon)` are built once by
`db/post_load.sql` afterwards, which is much faster than maintaining them row
by row. Rows arrive in time order, so the BRIN index on time stays tiny.
Each capture's own aircraft rows are kept in `capture_aircraft` and the
`aircraft` totals rebuilt from them, so captures with consecutive
`--id-offset` values can share a database and be replaced one by one. See
[database.md](database.md).

### Collision risk: chunked processing

Every 5 s of the recording (`--step`), `collision_risk.py` dead-reckons each
aircraft's latest position (no older than 20 s) to that instant, finds pairs
within 40 NM and 6,000 ft with a k-d tree, projects both aircraft in straight
lines to the closest point of approach within 5 minutes, and converts the
predicted miss into the probability of coming within 1 NM and 1,000 ft, with
uncertainty that grows with look-ahead time. Each pair keeps its riskiest
moment, the closest range seen on the grid and the time spent inside the
volume; pairs inside for more than 60 s in one meeting are labelled
`sustained` and ranked below `encounter`s.

The recording is processed **3 hours at a time** (`--chunk-hours`), each
chunk read with a short overlap of history (`--max-age` + 30 s) so the first
time steps of a chunk see the same state as an unchunked run. Only the
per-pair summaries are carried between chunks, and the per-step events are
appended to `PREFIX_events.parquet` as they are produced. Memory therefore
stays around 1 GB whatever the capture length (26.5 h ranked in about a
minute). The model, its parameters and the lessons from the real data are
described in the [user guide](user-guide.md#how-collision-risk-is-ranked);
how well it predicts is in [verify/](../verify/README.md).

### Live ingest reuses the batch path

`live/pi_ingest.py` does not decode anything itself. It appends the Pi's
bytes to a raw file per period (the raw archive is the master copy), and when
a period closes, runs the same `beast2parquet` and `load_parquet.py` on it in
a background thread, so receiving never pauses. A reconnect starts a new
period, because the receiver's counter may have reset. Files rotate between
frames, and periods of one connection share the addresses confirmed in the
last 60 s and the receiver's clock (`--ap-state`). See the
[user guide](user-guide.md#live-data-from-the-pi) and
[`live/TRANSFER_OPTIONS.md`](../live/TRANSFER_OPTIONS.md).
