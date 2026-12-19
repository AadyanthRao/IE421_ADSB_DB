Results from the first 380 MB of the professor's archive (Nov 19 09:36 to Nov 20 12:09 Central, 26.5 h):

- conversion_log_first26h.txt   beast2parquet's summary (counts, position decoding, table sizes)
- risk_top200_first26h.csv      the 200 highest-ranked aircraft pairs from risk/collision_risk.py
                                (default settings: 1 NM / 1000 ft volume, 5 min look-ahead, >= 1500 ft pressure altitude)

Columns: risk = probability of coming within the volume; kind = encounter / sustained / predicted only;
t = moment of highest risk (UTC); t_cpa_s, d_cpa_nm, dz_cpa_ft = predicted closest approach;
min_range_nm, dz_at_min_range_ft = closest the pair actually came in the recorded tracks;
time_inside_s = seconds the pair spent inside the volume.
- encounters_first26h.html     the top 15 encounters from that ranking, viewable offline (open in any browser)

Airports near Chicago, from the FAA NASR airport database, cycle effective 2026-11-26
(rebuild for a newer cycle with tools/airports.py; see docs/new-recordings.md):

- airports.csv    every operational airport, heliport, seaplane base, gliderport and ultralight
                  field within 60 NM of the Chicago city centre (258): codes, name, position,
                  elevation (ft), distance and bearing from the centre, magnetic variation,
                  tower, and each runway's true direction ("04L/22R 039/219; ...")
- runways.csv     one row per runway end (524): true and magnetic heading, where the heading
                  came from (faa / ends / number), length, width, surface, end position and elevation

Published routes near Chicago, from the FAA CIFP edition 2612 (effective 2026-11-26;
rebuild with tools/routes.py; see docs/routes.md):

- routes.csv      4,053 legs of 225 arrival routes, departure routes and approaches at the
                  30 airports that have any (of the 157 airports within 60 NM): fix, position,
                  kind of leg, altitude and speed limits, in flying order (draw through
                  on_path fixes only)
- airways.csv     102 airway fixes of 35 airways within 60 NM
- routes.geojson  every route branch as a line (GitHub shows it as a map)
- routes_check_nov19-20.txt  how closely Nov 19-20 arrivals and departures at O'Hare and
                  Midway follow them, by distance from the airport, next to chance (points
                  spread evenly over each ring) (tools/routes_check.py)

The fair test on unseen recordings (Dec 8 + Dec 9, scored once on Dec 19; see docs/fair-test-result.md):

- fair_test_dec/plan_dec_rx1.json, plan_dec_merged.json   the frozen plans (first antenna; both antennas merged)
- fair_test_dec/plan_commit.txt                           the commit the plans were made at, and the airports file's SHA-256
- fair_test_dec/score_rx1.txt, score_merged.txt           the output of `verify/fresh_test.py score`, unedited
- fair_test_dec/plan_dec_*_answers.csv                    one row per question, full precision
- fair_test_dec/plan_dec_*_by_size.csv                    warnings by aircraft size (a description, not a test)
