-- Example queries against the adsb schema. Run with:
--   psql "$ADSB_DSN" -f db/queries.sql        (or paste one at a time)
SET search_path = adsb, public;

-- 1. What's loaded
SELECT capture_id, source_file, start_time, end_time, last_msg_id - first_msg_id + 1 AS messages
FROM capture ORDER BY capture_id;

-- 2. Traffic per hour (local Chicago time)
SELECT date_trunc('hour', t AT TIME ZONE 'America/Chicago') AS hour_local,
       count(*) AS messages, count(DISTINCT icao) AS aircraft
FROM messages GROUP BY 1 ORDER BY 1;

-- 3. Busiest aircraft
SELECT icao_hex, callsign, category, n_messages, n_positions, first_seen, last_seen
FROM aircraft ORDER BY n_messages DESC LIMIT 20;

-- 4. One aircraft's track (replace the callsign)
SELECT t, lat, lon, alt_ft, pos_method
FROM positions WHERE callsign = 'SWA2897' ORDER BY t;

-- 5. Track with the nearest velocity report joined in (within 2 s)
SELECT p.t, p.icao_hex, p.lat, p.lon, p.alt_ft, v.gs_kt, v.track_deg, v.vrate_fpm
FROM positions p
LEFT JOIN LATERAL (
  SELECT gs_kt, track_deg, vrate_fpm FROM velocities v
  WHERE v.icao = p.icao AND v.t BETWEEN p.t - interval '2 s' AND p.t + interval '2 s'
  ORDER BY abs(extract(epoch FROM v.t - p.t)) LIMIT 1) v ON true
WHERE p.icao_hex = 'AB627C'
ORDER BY p.t LIMIT 200;

-- 6. Everything within 10 NM of Midway (41.786, -87.752) below 5000 ft in one hour
SELECT t, icao_hex, callsign, lat, lon, alt_ft
FROM positions
WHERE lat BETWEEN 41.786 - 10/60.0 AND 41.786 + 10/60.0
  AND lon BETWEEN -87.752 - 10/(60.0*cos(radians(41.786))) AND -87.752 + 10/(60.0*cos(radians(41.786)))
  AND alt_ft < 5000
  AND t >= '2026-11-19 22:00Z' AND t < '2026-11-19 23:00Z'
ORDER BY t;

-- 7. Emergency squawks (7500 hijack, 7600 radio failure, 7700 emergency)
SELECT m.t, a.icao_hex, a.callsign, e.squawk, e.emergency
FROM emergency_status e JOIN messages m USING (msg_id) JOIN aircraft a ON a.icao = m.icao
WHERE e.squawk IN (7500, 7600, 7700) OR e.emergency > 0
ORDER BY m.t;

-- 8. Callsign sessions (flights)
SELECT * FROM flights ORDER BY first_seen LIMIT 50;

-- 9. Position-decoding quality
SELECT pos_method, count(*), round(100.0 * count(*) / sum(count(*)) OVER (), 2) AS pct
FROM airborne_position GROUP BY 1 ORDER BY 2 DESC;

-- 10. Signal strength vs. distance from the receiver (receiver at 41.552, -88.063, estimated)
SELECT width_bucket(60 * sqrt(power(lat - 41.552, 2) + power((lon + 88.063) * cos(radians(41.552)), 2)), 0, 250, 25) * 10 AS range_nm_bucket,
       round(avg(20 * log(greatest(signal, 1) / 255.0))::numeric, 1) AS avg_dbfs, count(*)
FROM positions GROUP BY 1 ORDER BY 1;

-- 11. Table sizes
SELECT relname, pg_size_pretty(pg_total_relation_size(c.oid)) AS total, reltuples::bigint AS rows
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'adsb' AND c.relkind = 'r'
ORDER BY pg_total_relation_size(c.oid) DESC;

-- 12. Per capture: aircraft and messages received (capture_aircraft keeps each
--     capture's own aircraft rows; aircraft holds the totals over all captures)
SELECT c.capture_id, c.start_time, c.end_time, count(*) AS aircraft, sum(ca.n_messages) AS messages_received
FROM capture c JOIN capture_aircraft ca USING (capture_id)
GROUP BY c.capture_id ORDER BY c.capture_id;

-- 13. Schema version (applied migrations)
SELECT version, name, applied_at FROM schema_version ORDER BY version;
