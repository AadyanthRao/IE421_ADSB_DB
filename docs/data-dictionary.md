# Data dictionary

Every table and column that `beast2parquet` writes to Parquet and that
`db/schema.sql` defines in PostgreSQL (schema `adsb`), with types, units,
nullability and which message fills it. The Parquet files and the PostgreSQL
tables have the same columns in the same order; the table name is the Parquet
file name (`messages` is `messages.parquet`). `capture`, `capture_aircraft` and
`schema_version` exist only in PostgreSQL. For the reasoning behind the layout see
[architecture.md](architecture.md).

**Conventions**

- **Units:** altitudes in feet, speeds in knots, vertical rates in ft/min,
  angles in degrees (tracks and headings clockwise from north, `[0, 360)`),
  latitude and longitude in degrees (WGS-84), times in UTC.
- **Null** column: `no` means the column is `NOT NULL` in PostgreSQL and
  non-nullable in the Parquet schema; `yes` means it can be NULL, and the
  meaning says when.
- **DF** is the Mode S downlink format, **TC** the ADS-B type code (first five
  bits of the 56-bit ME field of a DF17/18 extended squitter).
- **Types:** Parquet `uint64` / `uint8` columns are loaded into PostgreSQL
  `bigint` / `smallint`. Parquet `timestamp[ns, UTC]` becomes `timestamptz`,
  which keeps microseconds (the loader truncates the nanoseconds). Parquet
  `string` squawks (four octal digits, `'7700'`) become PostgreSQL
  `smallint` with the same digits (`7700`); leading zeros are lost
  (`'0123'` loads as `123`).

**Contents:** [messages](#messages) · [aircraft](#aircraft) ·
[capture](#capture) · [capture_aircraft](#capture_aircraft) ·
[schema_version](#schema_version) · [identification](#identification) ·
[airborne_position](#airborne_position) ·
[surface_position](#surface_position) · [velocity](#velocity) ·
[altitude_reply](#altitude_reply) · [identity_reply](#identity_reply) ·
[all_call](#all_call) · [emergency_status](#emergency_status) ·
[operational_status](#operational_status) · [target_state](#target_state) ·
[comm_b](#comm_b) · [mode_ac](#mode_ac) · [Enum `pos_method`](#enum-pos_method) ·
[Views](#views) · [Which table a message lands in](#which-table-a-message-lands-in) ·
[Derived, not stored](#derived-not-stored) · [Indexes and keys](#indexes-and-keys)

## messages

One row per kept frame: every CRC-valid frame, every Mode A/C reply, and
Address/Parity frames from aircraft confirmed by a CRC-checked frame in the
previous 60 s. Rows are in receive order; `msg_id` increases with `t`.

| Column | PostgreSQL | Parquet | Null | Units | Meaning |
|---|---|---|---|---|---|
| `msg_id` | `bigint` PK | `uint64` | no | | Sequential id in input order, starting at `--id-offset + 1`. Primary key here and in every per-kind table. |
| `t` | `timestamptz` | `timestamp[ns, UTC]` | no | UTC | Receive time: start time plus the receiver's 12 MHz counter since the first frame (see [architecture](architecture.md#time-12-mhz-counter-to-utc)). |
| `ticks` | `bigint` | `int64` | yes | 1/12 µs | The frame's raw 48-bit 12 MHz counter. NULL unless converted with `--ticks`. |
| `icao` | `integer` FK | `int32` | yes | | 24-bit address as an integer. CRC-checked for DF11/17/18; recovered from parity for DF0/4/5/16/20/21/24. NULL for Mode A/C. |
| `df` | `smallint` | `int16` | yes | | Downlink format (0, 4, 5, 11, 16, 17, 18, 20, 21, 24). NULL for Mode A/C. |
| `tc` | `smallint` | `int16` | yes | | ADS-B type code, 0-31. Set for DF17/18 only, NULL otherwise. |
| `signal` | `smallint` | `uint8` | no | 0-255 | Beast signal-level byte. dBFS = 20·log10(signal / 255). |
| `corrected` | `boolean` | `bool` | no | | True when one bit was repaired to pass the CRC (`--fix-single-bit`, DF17/18 only). |
| `raw` | `bytea` | `binary` | yes | | The frame as received: 7 or 14 bytes (2 for Mode A/C). NULL unless converted with `--raw`; `load_parquet.py --no-raw` also leaves it NULL. |

## aircraft

One row per 24-bit address that has at least one kept message. Written by
`beast2parquet` at the end of a conversion. In PostgreSQL the rows are totals
over all captures, rebuilt by `load_parquet.py` from
[capture_aircraft](#capture_aircraft) (earliest `first_seen`, latest
`last_seen`, counts added).

| Column | PostgreSQL | Parquet | Null | Units | Meaning |
|---|---|---|---|---|---|
| `icao` | `integer` PK | `int32` | no | | 24-bit address as an integer. |
| `icao_hex` | `char(6)` UNIQUE | `string` | no | | The same address as six upper-case hex digits (`'A1B2C3'`). |
| `first_seen` | `timestamptz` | `timestamp[ns, UTC]` | no | UTC | `t` of the first kept message from this address. |
| `last_seen` | `timestamptz` | `timestamp[ns, UTC]` | no | UTC | `t` of the last kept message. |
| `n_messages` | `bigint` | `int64` | no | count | Kept messages from this address (all DFs; `--exclude-df` at load time does not change it). |
| `n_positions` | `bigint` | `int64` | no | count | Airborne and surface positions located (`pos_method` `global` or `local`). |
| `callsign` | `varchar(8)` | `string` | yes | | Most recent non-empty callsign from TC 1-4 identification, trailing spaces removed. NULL if none was received. When merging captures the loader keeps the one from the capture seen later. |
| `category` | `char(2)` | `string` | yes | | Most recent emitter category from TC 1-4, set letter plus number (`'A3'`: set A, category 3). NULL if none was received. |
| `adsb_version` | `smallint` | `int16` | yes | | ADS-B version from the most recent TC 31: 0 DO-260, 1 DO-260A, 2 DO-260B. NULL if none was received. |
| `non_icao` | `boolean` | `bool` | no | | True if any DF18 frame flagged the address as non-ICAO (CF 1 or 5, or IMF = 1 for CF 2/6): an anonymous, TIS-B or ADS-R track number rather than an aircraft's own address. `collision_risk.py` drops these by default. |

## capture

PostgreSQL only: one row per Parquet directory loaded (provenance). Written by
`load_parquet.py` after the data rows. Not joined by a foreign key; the
`msg_id` range ties it to `messages`.

| Column | PostgreSQL | Null | Meaning |
|---|---|---|---|
| `capture_id` | `smallserial` PK | no | Sequential id. |
| `source_file` | `text` | no | Absolute path of the Parquet directory that was loaded. |
| `first_msg_id` | `bigint` | no | Smallest `msg_id` of the Parquet directory, also with `--exclude-df`. |
| `last_msg_id` | `bigint` | no | Largest `msg_id` of the Parquet directory. |
| `start_time` | `timestamptz` | yes | Earliest `t` in the range. |
| `end_time` | `timestamptz` | yes | Latest `t` in the range. |
| `receiver_lat` | `double precision` | yes | Receiver latitude. Not filled by the current loader (always NULL). |
| `receiver_lon` | `double precision` | yes | Receiver longitude. Not filled by the current loader (always NULL). |
| `loaded_at` | `timestamptz` | no | When the load ran (default `now()`). |
| `notes` | `text` | yes | `load_parquet.py --note`. `tools/run_pipeline.sh` passes the capture name; `live/pi_ingest.py` passes `live <stamp>`. |

## capture_aircraft

PostgreSQL only: the `aircraft.parquet` rows of each loaded capture. They are
kept because the totals in `aircraft` cannot be recomputed from `messages`
(`non_icao` is not stored per message, and `--exclude-df` leaves messages
out). Primary key `(capture_id, icao)`.

| Column | PostgreSQL | Null | Meaning |
|---|---|---|---|
| `capture_id` | `smallint` FK | no | The capture; its rows go when the capture is deleted. |
| `icao` | `integer` FK | no | The aircraft. |
| `icao_hex`, `first_seen`, `last_seen`, `n_messages`, `n_positions`, `callsign`, `category`, `adsb_version`, `non_icao` | as in [aircraft](#aircraft) | as in aircraft | The same values, for this capture alone. |

## schema_version

PostgreSQL only: the migrations in `db/migrations/` applied to this database,
written by `db/migrate.py` and `load_parquet.py --init`.

| Column | PostgreSQL | Null | Meaning |
|---|---|---|---|
| `version` | `integer` PK | no | Migration number (`0002_capture_aircraft.sql` is 2). |
| `name` | `text` | no | Its name (`capture_aircraft`). |
| `applied_at` | `timestamptz` | no | When it was applied (default `now()`). |

## identification

Filled by **DF17/18 TC 1-4** (aircraft identification and category).

| Column | PostgreSQL | Parquet | Null | Units | Meaning |
|---|---|---|---|---|---|
| `msg_id` | `bigint` PK, FK | `uint64` | no | | See [messages](#messages). |
| `callsign` | `varchar(8)` | `string` | yes | | Callsign / flight number, trailing spaces removed. NULL if empty. |
| `category` | `char(2)` | `string` | yes | | Emitter category, set letter (A-D, from TC 4-1) plus number (`'A3'`). NULL when the category field is 0. |

## airborne_position

Filled by **DF17/18 TC 9-18** (barometric altitude) and **TC 20-22** (GNSS
height). How `lat`/`lon` are resolved is described in
[architecture](architecture.md#position-resolution-cpr).

| Column | PostgreSQL | Parquet | Null | Units | Meaning |
|---|---|---|---|---|---|
| `msg_id` | `bigint` PK, FK | `uint64` | no | | See [messages](#messages). |
| `alt_ft` | `integer` | `int32` | yes | ft | Barometric altitude (TC 9-18) or GNSS height (TC 20-22). NULL when the frame carries none. |
| `alt_gnss` | `boolean` | `bool` | no | | True when `alt_ft` is GNSS height (TC 20-22), false for barometric. |
| `cpr_odd` | `boolean` | `bool` | no | | CPR format: true odd, false even. |
| `cpr_lat` | `integer` | `int32` | no | 1/2^17 of a zone | 17-bit CPR latitude fraction as received (0-131071). |
| `cpr_lon` | `integer` | `int32` | no | 1/2^17 of a zone | 17-bit CPR longitude fraction as received. |
| `lat` | `double precision` | `double` | yes | deg | Resolved latitude. NULL unless `pos_method` is `global` or `local`. |
| `lon` | `double precision` | `double` | yes | deg | Resolved longitude. NULL unless `pos_method` is `global` or `local`. |
| `pos_method` | `pos_method` | `string` | no | | How the position was resolved: see [Enum `pos_method`](#enum-pos_method). |
| `nic` | `smallint` | `int16` | yes | 0-11 | Navigation Integrity Category from the type code, the aircraft's ADS-B version (0 until a TC 31 is seen) and `nic_b` (NIC supplements A and C taken as 0). NULL when it works out as 0 (unknown). |
| `nic_b` | `boolean` | `bool` | no | | NIC supplement-B bit of this frame. |

## surface_position

Filled by **DF17/18 TC 5-8** (surface position).

| Column | PostgreSQL | Parquet | Null | Units | Meaning |
|---|---|---|---|---|---|
| `msg_id` | `bigint` PK, FK | `uint64` | no | | See [messages](#messages). |
| `gs_kt` | `real` | `float` | yes | kt | Ground speed from the movement field. NULL when not available. |
| `track_deg` | `real` | `float` | yes | deg | Ground track. NULL when the track-valid bit is off. |
| `cpr_odd` | `boolean` | `bool` | no | | CPR format: true odd, false even. |
| `cpr_lat` | `integer` | `int32` | no | 1/2^17 of a zone | 17-bit CPR latitude fraction as received. |
| `cpr_lon` | `integer` | `int32` | no | 1/2^17 of a zone | 17-bit CPR longitude fraction as received. |
| `lat` | `double precision` | `double` | yes | deg | Resolved latitude. NULL unless `pos_method` is `global` or `local`. |
| `lon` | `double precision` | `double` | yes | deg | Resolved longitude. NULL unless `pos_method` is `global` or `local`. |
| `pos_method` | `pos_method` | `string` | no | | See [Enum `pos_method`](#enum-pos_method). Global decoding of a surface pair also needs a reference (the aircraft's last position or the receiver position). |

## velocity

Filled by **DF17/18 TC 19** (airborne velocity). Subtypes 1-2 give ground
speed and track; subtypes 3-4 give airspeed and heading.

| Column | PostgreSQL | Parquet | Null | Units | Meaning |
|---|---|---|---|---|---|
| `msg_id` | `bigint` PK, FK | `uint64` | no | | See [messages](#messages). |
| `subtype` | `smallint` | `int16` | no | | 1-2 ground speed (2 = supersonic scale), 3-4 airspeed and heading. |
| `gs_kt` | `real` | `float` | yes | kt | Ground speed (subtypes 1-2). |
| `track_deg` | `real` | `float` | yes | deg | True track over the ground (subtypes 1-2). |
| `airspeed_kt` | `real` | `float` | yes | kt | Airspeed (subtypes 3-4). |
| `airspeed_true` | `boolean` | `bool` | yes | | True: `airspeed_kt` is TAS; false: IAS. NULL when there is no airspeed. |
| `heading_deg` | `real` | `float` | yes | deg | Magnetic heading (subtypes 3-4). |
| `vrate_fpm` | `integer` | `int32` | yes | ft/min | Vertical rate, positive up. |
| `vrate_gnss` | `boolean` | `bool` | yes | | True: `vrate_fpm` is from GNSS; false: barometric. NULL exactly when `vrate_fpm` is NULL. |
| `gnss_baro_diff_ft` | `integer` | `int32` | yes | ft | GNSS height minus barometric altitude. Used by `camera_check.py` to turn barometric altitude into geometric height. |

## altitude_reply

Filled by **DF0** (short air-air surveillance), **DF4** (surveillance
altitude reply), **DF16** (long air-air surveillance) and **DF20** (Comm-B
altitude reply; its MB field also goes to [comm_b](#comm_b)). All are
Address/Parity frames.

| Column | PostgreSQL | Parquet | Null | Units | Meaning |
|---|---|---|---|---|---|
| `msg_id` | `bigint` PK, FK | `uint64` | no | | See [messages](#messages). |
| `alt_ft` | `integer` | `int32` | yes | ft | Barometric altitude from the 13-bit AC field. NULL when absent or not decodable. |
| `on_ground` | `boolean` | `bool` | yes | | True when the reply says "on ground" (FS 1 or 3 for DF4/20, VS bit for DF0/16); otherwise NULL, never false, because many transponders report "airborne" while parked. |
| `flight_status` | `smallint` | `int16` | no | | FS field, 0-7 (DF4/20: alert, SPI, air/ground). Always 0 for DF0/16, which have no FS field. |

## identity_reply

Filled by **DF5** (surveillance identity reply) and **DF21** (Comm-B
identity reply; its MB field also goes to [comm_b](#comm_b)). Address/Parity
frames.

| Column | PostgreSQL | Parquet | Null | Units | Meaning |
|---|---|---|---|---|---|
| `msg_id` | `bigint` PK, FK | `uint64` | no | | See [messages](#messages). |
| `squawk` | `smallint` | `string` | yes | | Mode A code, four octal digits (`'7700'` in Parquet, `7700` in PostgreSQL). |
| `on_ground` | `boolean` | `bool` | yes | | True when FS is 1 or 3 (on ground); otherwise NULL, never false (as in [altitude_reply](#altitude_reply)). |
| `flight_status` | `smallint` | `int16` | no | | FS field, 0-7. |

## all_call

Filled by **DF11** (all-call reply / acquisition squitter). CRC-checked
(parity may carry an interrogator code in its low 7 bits).

| Column | PostgreSQL | Parquet | Null | Units | Meaning |
|---|---|---|---|---|---|
| `msg_id` | `bigint` PK, FK | `uint64` | no | | See [messages](#messages). |
| `capability` | `smallint` | `int16` | no | | CA field, 0-7 (transponder level and air/ground state). |

## emergency_status

Filled by **DF17/18 TC 28 subtype 1** (emergency / priority status), when the
frame carries a squawk or an emergency state.

| Column | PostgreSQL | Parquet | Null | Units | Meaning |
|---|---|---|---|---|---|
| `msg_id` | `bigint` PK, FK | `uint64` | no | | See [messages](#messages). |
| `squawk` | `smallint` | `string` | yes | | Mode A code, four octal digits (as in [identity_reply](#identity_reply)). |
| `emergency` | `smallint` | `int16` | yes | | 0 none, 1 general, 2 medical, 3 minimum fuel, 4 no communications, 5 unlawful interference, 6 downed aircraft. |

## operational_status

Filled by **DF17/18 TC 31** (aircraft operational status). For version 0
(DO-260) every column after `version` is NULL.

| Column | PostgreSQL | Parquet | Null | Units | Meaning |
|---|---|---|---|---|---|
| `msg_id` | `bigint` PK, FK | `uint64` | no | | See [messages](#messages). |
| `surface` | `boolean` | `bool` | no | | True for the surface subtype (1), false for airborne (0). |
| `version` | `smallint` | `int16` | no | | ADS-B version: 0 DO-260, 1 DO-260A, 2 DO-260B. |
| `nac_p` | `smallint` | `int16` | yes | 0-11 | Navigation Accuracy Category for position (version ≥ 1). |
| `sil` | `smallint` | `int16` | yes | 0-3 | Source Integrity Level (version ≥ 1). |
| `sil_per_sample` | `boolean` | `bool` | yes | | SIL supplement: true per sample, false per hour (version 2). |
| `gva` | `smallint` | `int16` | yes | 0-3 | Geometric Vertical Accuracy (version 2, airborne). |
| `nic_baro` | `boolean` | `bool` | yes | | Barometric altitude cross-checked (version ≥ 1, airborne). |
| `nic_supplement_a` | `boolean` | `bool` | yes | | NIC supplement-A (version ≥ 1). |
| `heading_true_north` | `boolean` | `bool` | yes | | Horizontal reference direction: true north (true) or magnetic (false) (version ≥ 1). |

## target_state

Filled by **DF17/18 TC 29 subtype 1** (target state and status, DO-260B).

| Column | PostgreSQL | Parquet | Null | Units | Meaning |
|---|---|---|---|---|---|
| `msg_id` | `bigint` PK, FK | `uint64` | no | | See [messages](#messages). |
| `selected_alt_ft` | `integer` | `int32` | yes | ft | Selected altitude. NULL when not provided. |
| `alt_from_fms` | `boolean` | `bool` | yes | | True: selected altitude from the FMS; false: MCP/FCU. NULL exactly when `selected_alt_ft` is NULL. |
| `baro_setting_hpa` | `real` | `float` | yes | hPa | Barometric pressure setting. |
| `selected_heading_deg` | `real` | `float` | yes | deg | Selected heading. |
| `autopilot` | `boolean` | `bool` | yes | | Autopilot engaged. The five mode flags are NULL together when the mode bits are not valid. |
| `vnav` | `boolean` | `bool` | yes | | VNAV mode engaged. |
| `altitude_hold` | `boolean` | `bool` | yes | | Altitude hold mode engaged. |
| `approach` | `boolean` | `bool` | yes | | Approach mode engaged. |
| `lnav` | `boolean` | `bool` | yes | | LNAV mode engaged. |
| `tcas_operational` | `boolean` | `bool` | no | | TCAS/ACAS operational. |
| `nac_p` | `smallint` | `int16` | no | 0-11 | Navigation Accuracy Category for position. |
| `sil` | `smallint` | `int16` | no | 0-3 | Source Integrity Level. |

## comm_b

Filled by **DF20** and **DF21** (one row per kept DF20/21 reply, next to its
[altitude_reply](#altitude_reply) or [identity_reply](#identity_reply) row).
The register (BDS) is not transmitted with a Comm-B reply, so it is inferred:
every register whose format rules the 56-bit MB field satisfies is a
candidate, and values are decoded **only when exactly one candidate
remains**. Otherwise `bds` and all value columns are NULL.

| Column | PostgreSQL | Parquet | Null | Units | Meaning |
|---|---|---|---|---|---|
| `msg_id` | `bigint` PK, FK | `uint64` | no | | See [messages](#messages). |
| `bds` | `varchar(3)` | `string` | yes | | Inferred register, e.g. `'6,0'`. NULL when ambiguous or none fits. |
| `candidates` | `integer` | `int32` | no | bitmask | Plausible registers: bit 0 BDS 1,0; bit 1 1,7; bit 2 2,0; bit 3 3,0; bit 4 4,0; bit 5 5,0; bit 6 6,0. |
| `callsign` | `varchar(8)` | `string` | yes | | Aircraft identification (BDS 2,0). |
| `mcp_alt_ft` | `integer` | `int32` | yes | ft | MCP/FCU selected altitude (BDS 4,0). |
| `fms_alt_ft` | `integer` | `int32` | yes | ft | FMS selected altitude (BDS 4,0). |
| `baro_setting_hpa` | `real` | `float` | yes | hPa | Barometric pressure setting (BDS 4,0). |
| `roll_deg` | `real` | `float` | yes | deg | Roll angle, positive right wing down (BDS 5,0). |
| `true_track_deg` | `real` | `float` | yes | deg | True track angle (BDS 5,0). |
| `gs_kt` | `real` | `float` | yes | kt | Ground speed (BDS 5,0). |
| `track_rate_deg_s` | `real` | `float` | yes | deg/s | Track angle rate (BDS 5,0). |
| `tas_kt` | `real` | `float` | yes | kt | True airspeed (BDS 5,0). |
| `mag_heading_deg` | `real` | `float` | yes | deg | Magnetic heading (BDS 6,0). |
| `ias_kt` | `real` | `float` | yes | kt | Indicated airspeed (BDS 6,0). |
| `mach` | `real` | `float` | yes | Mach | Mach number (BDS 6,0). |
| `baro_vrate_fpm` | `integer` | `int32` | yes | ft/min | Barometric altitude rate (BDS 6,0). |
| `inertial_vrate_fpm` | `integer` | `int32` | yes | ft/min | Inertial vertical velocity (BDS 6,0). |

## mode_ac

Filled by Beast frame type `'1'` (Mode A/C replies). These have no address,
so `messages.icao`, `df` and `tc` are NULL for them.

| Column | PostgreSQL | Parquet | Null | Units | Meaning |
|---|---|---|---|---|---|
| `msg_id` | `bigint` PK, FK | `uint64` | no | | See [messages](#messages). |
| `code` | `char(4)` | `string` | no | | The reply's two bytes as four hex digits, as the receiver encodes them (for a Mode A reply normally the four octal digits, e.g. `'1200'`). |

## Enum `pos_method`

PostgreSQL type `adsb.pos_method`; a `string` with the same values in Parquet.

| Value | Meaning | `lat`/`lon` |
|---|---|---|
| `global` | Resolved from an even + odd pair of the same aircraft (at most 10 s apart airborne, 25 s on the surface). Unambiguous. | set |
| `local` | Resolved from one frame relative to the aircraft's last accepted position (at most 10 min old). | set |
| `none` | Not resolvable yet: no recent pair and no recent position (or no CPR field). | NULL |
| `rejected` | Resolved, but implied more than 1,500 kt (plus 3 NM slack) from the last accepted position; dropped, and the aircraft's stored position forgotten. | NULL |

## Views

Defined in `db/schema.sql`.

**`positions`**: located airborne positions with time, aircraft and signal
(`airborne_position` ⋈ `messages` ⋈ `aircraft`, `WHERE lat IS NOT NULL`).

| Column | From |
|---|---|
| `msg_id`, `t`, `icao`, `signal` | `messages` |
| `icao_hex`, `callsign` | `aircraft` (the aircraft's latest callsign, not the one at time `t`) |
| `lat`, `lon`, `alt_ft`, `alt_gnss`, `pos_method`, `nic` | `airborne_position` |

**`velocities`**: velocity reports with time and aircraft
(`velocity` ⋈ `messages`).

| Column | From |
|---|---|
| `msg_id`, `t`, `icao` | `messages` |
| `subtype`, `gs_kt`, `track_deg`, `airspeed_kt`, `airspeed_true`, `heading_deg`, `vrate_fpm` | `velocity` |

**`flights`**: one row per (aircraft, callsign) seen in TC 1-4
identification, with the first and last time that callsign was received.

| Column | Meaning |
|---|---|
| `icao`, `icao_hex` | The aircraft. |
| `callsign` | A callsign it broadcast (non-NULL). |
| `first_seen`, `last_seen` | `min(t)` and `max(t)` of the identification messages with that callsign. |
| `n_ident` | Number of identification messages with that callsign. |

## Which table a message lands in

| Frame | `messages` | Per-kind table(s) |
|---|---|---|
| Mode A/C (Beast type `'1'`) | yes, `icao`/`df`/`tc` NULL | `mode_ac` |
| DF0, DF16 | yes | `altitude_reply` |
| DF4 | yes | `altitude_reply` |
| DF20 | yes | `altitude_reply` + `comm_b` |
| DF5 | yes | `identity_reply` |
| DF21 | yes | `identity_reply` + `comm_b` |
| DF11 | yes | `all_call` |
| DF17/18 TC 1-4 | yes | `identification` |
| DF17/18 TC 5-8 | yes | `surface_position` |
| DF17/18 TC 9-18, 20-22 | yes | `airborne_position` |
| DF17/18 TC 19 | yes | `velocity` |
| DF17/18 TC 28/1 with squawk or emergency | yes | `emergency_status` |
| DF17/18 TC 29/1 | yes | `target_state` |
| DF17/18 TC 31 | yes | `operational_status` |
| DF24, DF17/18 TC 0, 23-27, 30, or an undecodable TC 28/29/31 | yes | none |
| Bad CRC, bad length, unknown DF, or Address/Parity from an unconfirmed address | no (counted in the converter's summary) | none |

`load_parquet.py --exclude-df L` skips the listed DFs in `messages` **and**
their rows in every per-kind table; the Parquet files keep everything.

## Derived, not stored

| Quantity | How to get it |
|---|---|
| Frame length | 56 bits when `df < 16`, 112 bits otherwise (Mode A/C rows have `df` NULL). |
| Address source | Parity (Address/Parity, not CRC-checked) for `df IN (0, 4, 5, 16, 20, 21, 24)`; CRC-checked for DF11, 17, 18. The comment in `db/schema.sql` lists the same set without DF24. |
| Signal in dBFS | `20 * log10(signal / 255.0)`. |
| Time, address, signal of a per-kind row | Join `messages` on `msg_id` (or use the views). |
| Receiver clock at nanosecond resolution | `t` (Parquet) already carries it; `ticks` only with `--ticks`. |

## Indexes and keys

Created by `db/post_load.sql` after loading (`capture_aircraft` has its keys, and
an index on `icao`, from the start):

| Object | Definition | Purpose |
|---|---|---|
| `messages_icao_fk` | `messages.icao` → `aircraft.icao` | integrity |
| `<table>_msg_fk` | each per-kind table's `msg_id` → `messages.msg_id` | integrity (1:1) |
| `messages_t_brin` | BRIN on `messages (t)` | time windows; tiny because rows arrive in time order |
| `messages_icao_t` | B-tree on `messages (icao, t)` | one aircraft's messages in time order |
| `airborne_position_latlon` | B-tree on `airborne_position (lat, lon) WHERE lat IS NOT NULL` | positions by place |
