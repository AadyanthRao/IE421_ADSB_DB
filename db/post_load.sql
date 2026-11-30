-- Run after bulk loading (load_parquet.py does this unless --no-post-load).
-- Foreign keys and secondary indexes are built once over the loaded data,
-- which is much faster than maintaining them row by row during COPY.
-- Safe to run again: everything is IF NOT EXISTS / guarded.

SET search_path = adsb, public;
SET maintenance_work_mem = '1GB';

-- messages -> aircraft
DO $$ BEGIN
  ALTER TABLE messages ADD CONSTRAINT messages_icao_fk FOREIGN KEY (icao) REFERENCES aircraft (icao);
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

-- every per-kind table -> messages (1:1 on msg_id)
DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['identification', 'airborne_position', 'surface_position', 'velocity',
                           'altitude_reply', 'identity_reply', 'all_call', 'emergency_status',
                           'operational_status', 'target_state', 'comm_b', 'mode_ac'] LOOP
    BEGIN
      EXECUTE format('ALTER TABLE %I ADD CONSTRAINT %I FOREIGN KEY (msg_id) REFERENCES messages (msg_id)',
                     t, t || '_msg_fk');
    EXCEPTION WHEN duplicate_object THEN NULL;
    END;
  END LOOP;
END $$;

-- Rows arrive in time order, so a BRIN index on time is tiny (a few hundred
-- kB for a day) and still lets "between 10:00 and 11:00" skip everything else.
CREATE INDEX IF NOT EXISTS messages_t_brin ON messages USING brin (t);
-- "everything from one aircraft, in time order"
CREATE INDEX IF NOT EXISTS messages_icao_t ON messages (icao, t);
-- positions by place (for "what was near CMI")
CREATE INDEX IF NOT EXISTS airborne_position_latlon ON airborne_position (lat, lon) WHERE lat IS NOT NULL;

ANALYZE;
