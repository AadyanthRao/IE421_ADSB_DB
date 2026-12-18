# Step 0: what are autopilot's false alarms? (Nov 19)

Step 0 of the fair-test plan (TEAM_STATUS.md; debate verdict of Dec 18). It
decides which one rule, if any, may become the 4th fair-test question. It uses
Nov 19 only, a tuning day. Nothing here reads December.

```bash
python3 tools/step0_score.py ~/data/real/pq ~/step0work ~/faa/FAACIFP18        # ~10 min, resumable
python3 tools/step0_breakdown.py ~/step0work ~/data/real/pq ~/faa/FAACIFP18    # ~8 min the first time
```

The rules (operating point, clusters, the classes and their two orders, gate (i),
the swept-volume checks) are written at the top of `tools/step0_breakdown.py` and
`tools/pair_classes.py`. The result is in `results/step0_nov19.txt` (counts only).

## Result

- Autopilot at >= 0.10 on Nov 19: 3,289 alarm rows, 1,560 false (47.4%), in
  **139 false-alarm clusters**.
- Largest class: **general aviation** (49 clusters first under the main order,
  112 with a GA aircraft at all; 91 are GA-GA). Under the alternative order,
  near the boundary (49) ties GA. Finals: 12 (main) / 1 (alt). Departure x
  arrival at O'Hare/Midway: 0. Level-off: 20 / 8.
- **Gate (i) fails**: finals are not the largest class and are far below 25%.
  The ORD/MDW geometry rule does not go forward.
- **Swept-volume S fails check 1.** As frozen, the terciles of predicted
  lingering are not defined: 31,616 of the 41,012 rows with risk > 0.002 linger
  0 steps, so both cuts are 0. A variant on rows with lingering > 0 (not frozen,
  shown only for the team) also fails: the interval includes 0. Checks 2 and 3
  pass (rank correlation 0.79; false share 47.4% -> 41.1% at autopilot's catch,
  interval [-10.9, +0.0] points).
- **Branch: empty.** By the plan the 4th slot stays empty. This needs to be
  written into the plan with a timestamp before Nov 20 is scored.

Things the team should know:

- S's 6-point cut on Nov 19 looks interesting, but the pre-registered check that
  says *why* it should work failed, and its interval touches 0. Adding it anyway
  would be choosing a rule after seeing the tuning numbers.
- Most false alarms involve GA, mostly GA-GA. The debate retired a GA-pattern
  rule because `drop_low` removes most GA traffic at airports; these clusters
  are what is left after that rule.
- The labels in `tools/pair_classes.py` are the descriptive strata the plan asks
  for (airline in pair, adjacent finals, near boundary, GA-GA).
