-- Migration 0002: per-capture aircraft summaries.
--
-- aircraft holds totals over every capture loaded. Those totals cannot be
-- recomputed from messages alone: non_icao is not stored per message, and with
-- --exclude-df the counts include messages that were never loaded. Keeping
-- each capture's own aircraft rows (exactly beast2parquet's aircraft.parquet)
-- lets the loader rebuild aircraft rows exactly when a capture is replaced,
-- instead of trying to subtract it (min/max cannot be subtracted).

SET search_path = adsb, public;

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

-- Backfill. With a single capture loaded, aircraft is exactly that capture's
-- summary. With several, the per-capture split is unknown: the combined rows
-- are attributed to the first capture, which keeps every total correct; the
-- loader refuses to --replace a capture loaded before this migration when
-- more than one such capture exists (it compares capture.loaded_at with the
-- time this migration was applied).
INSERT INTO capture_aircraft
SELECT (SELECT min(capture_id) FROM capture), a.icao, a.icao_hex, a.first_seen, a.last_seen,
       a.n_messages, a.n_positions, a.callsign, a.category, a.adsb_version, a.non_icao
FROM aircraft a
WHERE EXISTS (SELECT 1 FROM capture)
  AND NOT EXISTS (SELECT 1 FROM capture_aircraft);
