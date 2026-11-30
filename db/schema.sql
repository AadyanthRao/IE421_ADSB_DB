-- IE 421 ADS-B historical database: normalized PostgreSQL schema.
--
-- Design
--   * messages holds exactly what every received frame has in common: when,
--     from whom, what kind, how strong. It has one row per frame and the
--     single primary key msg_id.
--   * Each kind of message has its own table holding only that kind's fields,
--     keyed by the same msg_id (1:1 with messages). Nothing is repeated across
--     tables: a position row does not carry the time or address again, they
--     are one join away (see the views at the bottom).
--   * aircraft has one row per 24-bit ICAO address; messages.icao refers to it.
--   * Columns match the Parquet files written by beast2parquet one to one.
--   * Foreign keys and secondary indexes are created by post_load.sql, after
--     bulk loading, which is several times faster than loading into indexed
--     tables.
--
-- This file is the readable reference for the current schema. Databases are
-- built and upgraded by the numbered files in db/migrations/ (applied by
-- db/migrate.py, or load_parquet.py --init); tests/test_db.py checks that the
-- migrations produce exactly the tables, columns and types defined here.
--
-- Units: altitudes in feet, speeds in knots, vertical rates in ft/min, angles
-- in degrees, times in UTC. Squawks are the four octal digits as an integer
-- (7700 means squawk 7700).

CREATE SCHEMA IF NOT EXISTS adsb;
SET search_path = adsb, public;

-- Applied migrations (db/migrations/NNNN_name.sql), maintained by db/migrate.py.
CREATE TABLE IF NOT EXISTS schema_version (
  version    integer     PRIMARY KEY,
  name       text        NOT NULL,
  applied_at timestamptz NOT NULL DEFAULT now()
);

DO $$ BEGIN
  -- how a CPR position became latitude / longitude:
  --   global   even + odd frame pair (unambiguous)
  --   local    one frame relative to the aircraft's previous position
  --   none     not resolvable yet (no pair, no recent position)
  --   rejected resolved, but implied an impossible speed
  CREATE TYPE pos_method AS ENUM ('global', 'local', 'none', 'rejected');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

-- One capture file loaded into the database (provenance).
CREATE TABLE IF NOT EXISTS capture (
  capture_id   smallserial PRIMARY KEY,
  source_file  text        NOT NULL,
  first_msg_id bigint      NOT NULL,
  last_msg_id  bigint      NOT NULL,
  start_time   timestamptz,
  end_time     timestamptz,
  receiver_lat double precision,
  receiver_lon double precision,
  loaded_at    timestamptz NOT NULL DEFAULT now(),
  notes        text
);

-- One row per aircraft (24-bit address).
CREATE TABLE IF NOT EXISTS aircraft (
  icao         integer     PRIMARY KEY,           -- 24-bit address as an integer
  icao_hex     char(6)     NOT NULL UNIQUE,       -- the same, as hex ('A1B2C3')
  first_seen   timestamptz NOT NULL,
  last_seen    timestamptz NOT NULL,
  n_messages   bigint      NOT NULL,
  n_positions  bigint      NOT NULL,
  callsign     varchar(8),                         -- most recent
  category     char(2),                            -- emitter category, e.g. 'A3'
  adsb_version smallint,                           -- 0 DO-260, 1 DO-260A, 2 DO-260B
  non_icao     boolean     NOT NULL                -- DF18 anonymous / non-ICAO address
);

-- Each capture's own aircraft rows (its aircraft.parquet). aircraft holds the
-- totals over all captures; the loader rebuilds them from here when a capture
-- is replaced (non_icao, and counts under --exclude-df, are not derivable from
-- messages).
CREATE TABLE IF NOT EXISTS capture_aircraft (
  capture_id   smallint    NOT NULL REFERENCES capture (capture_id) ON DELETE CASCADE,
  icao         integer     NOT NULL REFERENCES aircraft (icao) DEFERRABLE INITIALLY DEFERRED,
  icao_hex     char(6)     NOT NULL,
  first_seen   timestamptz NOT NULL,
  last_seen    timestamptz NOT NULL,
  n_messages   bigint      NOT NULL,
  n_positions  bigint      NOT NULL,
  callsign     varchar(8),
  category     char(2),
  adsb_version smallint,
  non_icao     boolean     NOT NULL,
  PRIMARY KEY (capture_id, icao)
);
-- (the aircraft key is checked at commit: the loader writes a capture's
-- summaries first and then rebuilds the aircraft rows from them)
CREATE INDEX IF NOT EXISTS capture_aircraft_icao ON capture_aircraft (icao);

-- Every frame kept (CRC-valid, or Address/Parity from a confirmed aircraft).
-- Not stored because they follow from df:
--   frame length   56 bits for df < 16, else 112 (Mode A/C rows have df NULL)
--   address source parity (not CRC-checked) for df IN (0, 4, 5, 16, 20, 21);
--                  such frames are kept only for aircraft confirmed by a
--                  CRC-checked frame in the previous 60 s
CREATE TABLE IF NOT EXISTS messages (
  msg_id      bigint      PRIMARY KEY,
  t           timestamptz NOT NULL,       -- receive time (UTC)
  ticks       bigint,                     -- receiver's raw 48-bit 12 MHz counter (beast2parquet --ticks; for TDOA / MLAT)
  icao        integer,                    -- NULL for Mode A/C
  df          smallint,                   -- downlink format (NULL for Mode A/C)
  tc          smallint,                   -- ADS-B type code (DF17/18)
  signal      smallint    NOT NULL,       -- Beast signal byte 0..255; dBFS = 20*log10(signal/255)
  corrected   boolean     NOT NULL,       -- one bit repaired (--fix-single-bit)
  raw         bytea                       -- the frame itself, 7 or 14 bytes (beast2parquet --raw)
);

-- DF17/18 TC 1-4
CREATE TABLE IF NOT EXISTS identification (
  msg_id   bigint PRIMARY KEY,
  callsign varchar(8),
  category char(2)
);

-- DF17/18 TC 9-18 (barometric altitude) and 20-22 (GNSS height)
CREATE TABLE IF NOT EXISTS airborne_position (
  msg_id     bigint     PRIMARY KEY,
  alt_ft     integer,
  alt_gnss   boolean    NOT NULL,
  cpr_odd    boolean    NOT NULL,
  cpr_lat    integer    NOT NULL,     -- 17-bit CPR fractions as received
  cpr_lon    integer    NOT NULL,
  lat        double precision,
  lon        double precision,
  pos_method pos_method NOT NULL,
  nic        smallint,                -- navigation integrity category
  nic_b      boolean    NOT NULL
);

-- DF17/18 TC 5-8
CREATE TABLE IF NOT EXISTS surface_position (
  msg_id     bigint     PRIMARY KEY,
  gs_kt      real,
  track_deg  real,
  cpr_odd    boolean    NOT NULL,
  cpr_lat    integer    NOT NULL,
  cpr_lon    integer    NOT NULL,
  lat        double precision,
  lon        double precision,
  pos_method pos_method NOT NULL
);

-- DF17/18 TC 19
CREATE TABLE IF NOT EXISTS velocity (
  msg_id            bigint   PRIMARY KEY,
  subtype           smallint NOT NULL,   -- 1-2 ground speed, 3-4 airspeed + heading
  gs_kt             real,
  track_deg         real,
  airspeed_kt       real,
  airspeed_true     boolean,             -- true: TAS, false: IAS
  heading_deg       real,
  vrate_fpm         integer,
  vrate_gnss        boolean,
  gnss_baro_diff_ft integer
);

-- DF0 / DF4 / DF16 / DF20 (altitude replies, air-air surveillance)
CREATE TABLE IF NOT EXISTS altitude_reply (
  msg_id        bigint   PRIMARY KEY,
  alt_ft        integer,
  on_ground     boolean,
  flight_status smallint NOT NULL
);

-- DF5 / DF21 (identity replies)
CREATE TABLE IF NOT EXISTS identity_reply (
  msg_id        bigint   PRIMARY KEY,
  squawk        smallint,
  on_ground     boolean,
  flight_status smallint NOT NULL
);

-- DF11 (all-call replies / acquisition squitters)
CREATE TABLE IF NOT EXISTS all_call (
  msg_id     bigint   PRIMARY KEY,
  capability smallint NOT NULL
);

-- DF17/18 TC 28 subtype 1
CREATE TABLE IF NOT EXISTS emergency_status (
  msg_id    bigint PRIMARY KEY,
  squawk    smallint,
  emergency smallint                     -- 0 none, 1 general, 2 medical, 3 fuel, 4 comms, 5 interference, 6 downed
);

-- DF17/18 TC 31
CREATE TABLE IF NOT EXISTS operational_status (
  msg_id             bigint   PRIMARY KEY,
  surface            boolean  NOT NULL,
  version            smallint NOT NULL,
  nac_p              smallint,
  sil                smallint,
  sil_per_sample     boolean,
  gva                smallint,
  nic_baro           boolean,
  nic_supplement_a   boolean,
  heading_true_north boolean
);

-- DF17/18 TC 29 subtype 1
CREATE TABLE IF NOT EXISTS target_state (
  msg_id               bigint   PRIMARY KEY,
  selected_alt_ft      integer,
  alt_from_fms         boolean,
  baro_setting_hpa     real,
  selected_heading_deg real,
  autopilot            boolean,
  vnav                 boolean,
  altitude_hold        boolean,
  approach             boolean,
  lnav                 boolean,
  tcas_operational     boolean  NOT NULL,
  nac_p                smallint NOT NULL,
  sil                  smallint NOT NULL
);

-- DF20 / DF21 Comm-B payload (register inferred; values only when unambiguous)
CREATE TABLE IF NOT EXISTS comm_b (
  msg_id             bigint  PRIMARY KEY,
  bds                varchar(3),          -- e.g. '6,0'; NULL if ambiguous
  candidates         integer NOT NULL,    -- bitmask of plausible registers
  callsign           varchar(8),
  mcp_alt_ft         integer,
  fms_alt_ft         integer,
  baro_setting_hpa   real,
  roll_deg           real,
  true_track_deg     real,
  gs_kt              real,
  track_rate_deg_s   real,
  tas_kt             real,
  mag_heading_deg    real,
  ias_kt             real,
  mach               real,
  baro_vrate_fpm     integer,
  inertial_vrate_fpm integer
);

-- Beast type '1' (Mode A/C replies; no address)
CREATE TABLE IF NOT EXISTS mode_ac (
  msg_id bigint PRIMARY KEY,
  code   char(4) NOT NULL
);

-- ---------------------------------------------------------------------------
-- Views: the joins people actually want.
-- ---------------------------------------------------------------------------

-- Located airborne positions with time, aircraft and signal.
CREATE OR REPLACE VIEW positions AS
SELECT m.msg_id, m.t, m.icao, a.icao_hex, a.callsign, p.lat, p.lon, p.alt_ft, p.alt_gnss,
       p.pos_method, p.nic, m.signal
FROM airborne_position p
JOIN messages m USING (msg_id)
JOIN aircraft a ON a.icao = m.icao
WHERE p.lat IS NOT NULL;

-- Velocity reports with time and aircraft.
CREATE OR REPLACE VIEW velocities AS
SELECT m.msg_id, m.t, m.icao, v.subtype, v.gs_kt, v.track_deg, v.airspeed_kt, v.airspeed_true,
       v.heading_deg, v.vrate_fpm
FROM velocity v
JOIN messages m USING (msg_id);

-- Callsign sessions: each (aircraft, callsign) with first / last time seen.
CREATE OR REPLACE VIEW flights AS
SELECT m.icao, a.icao_hex, i.callsign, min(m.t) AS first_seen, max(m.t) AS last_seen, count(*) AS n_ident
FROM identification i
JOIN messages m USING (msg_id)
JOIN aircraft a ON a.icao = m.icao
WHERE i.callsign IS NOT NULL
GROUP BY m.icao, a.icao_hex, i.callsign;
