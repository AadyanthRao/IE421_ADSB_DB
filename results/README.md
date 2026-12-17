Results from the first 380 MB of the professor's archive (Nov 19 09:36 to Nov 20 12:09 Central, 26.5 h):

- conversion_log_first26h.txt   beast2parquet's summary (counts, position decoding, table sizes)
- risk_top200_first26h.csv      the 200 highest-ranked aircraft pairs from risk/collision_risk.py
                                (default settings: 1 NM / 1000 ft volume, 5 min look-ahead, >= 1500 ft pressure altitude)

Columns: risk = probability of coming within the volume; kind = encounter / sustained / predicted only;
t = moment of highest risk (UTC); t_cpa_s, d_cpa_nm, dz_cpa_ft = predicted closest approach;
min_range_nm, dz_at_min_range_ft = closest the pair actually came in the recorded tracks;
time_inside_s = seconds the pair spent inside the volume.
- encounters_first26h.html     the top 15 encounters from that ranking, viewable offline (open in any browser)
