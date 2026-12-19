# Step 0: what are autopilot's false alarms? (Nov 19)

Step 0 of the fair-test plan (TEAM_STATUS.md; debate verdict of Dec 18). It
decides which one rule, if any, may become the 4th fair-test question. It uses
Nov 19 only, a tuning day. Nothing here reads December.

```bash
python3 tools/step0_score.py ~/data/real/pq ~/step0work ~/faa/FAACIFP18        # ~10 min, resumable
python3 tools/step0_breakdown.py ~/data/real/pq ~/step0work ~/faa/FAACIFP18    # ~8 min the first time
```

The rules (operating point, clusters, the classes and their two orders, gate (i),
the swept-volume checks) are written at the top of `tools/step0_breakdown.py` and
`tools/pair_classes.py`. The result is in `results/step0_nov19.txt` (counts only).

**Rules adjusted after review.** Most rules were set before counting, from the
debate verdict. Two were changed after the first run, when review found them
wrong or missing: the "final" label (it now needs both aircraft heading for the
runway) and what check 1 does when its tercile cuts tie. The conclusion is the
same either way (finals 12 or 1 of 139 clusters; check 1 fails under every
tie-break), but the rules were not all frozen before counting.

## Result

- Autopilot at >= 0.10 on Nov 19: 3,289 alarm rows, 1,560 false (47.4%), in
  **139 false-alarm clusters**.
- Largest class: **general aviation** (49 clusters first under the main order,
  112 with a GA aircraft at all; 91 are GA-GA). Under the alternative order,
  near the boundary (49) ties GA. Finals: 1 (both aircraft on a final, tracking
  towards the runway). Departure x arrival at O'Hare/Midway: 0 (17 clusters
  have both aircraft near them, but none with one climbing and one
  descending). Level-off: 22 / 8.
- 23 clusters hold a pair that entered at another time that day; in 5 it
  enters within 900 s of the alarm, so those are early warnings more than
  nuisance alarms. A "false alarm" here is a row whose own 300 s outcome was
  "did not enter".
- **Gate (i) fails**: finals are not the largest class and are far below 25%.
  The ORD/MDW geometry rule does not go forward.
- **Swept-volume S fails check 1.** As frozen, the terciles of predicted
  lingering are not defined: 31,616 of the 41,012 rows with risk > 0.002 linger
  0 steps, so both cuts are 0. The debate didn't say what a tie means; counting
  it as FAIL was decided after seeing the data, so the report also runs four
  tie-breaks (split at the tie, with two populations; rank terciles; only rows
  that linger). **All four fail**: every interval includes 0. Checks 2 and 3
  pass (rank correlation 0.79; false share 47.4% -> 41.1% at autopilot's catch,
  interval [-10.9, +0.04] points).
- **Branch: empty.** By the plan the 4th slot stays empty. This needs to be
  written into the plan with a timestamp before Nov 20 is scored.

Things the team should know:

- S's 6-point cut on Nov 19 looks interesting, but the pre-registered check that
  says *why* it should work failed, and its interval touches 0. Adding it anyway
  would be choosing a rule after seeing the tuning numbers.
- Most false alarms involve GA, mostly GA-GA. The debate retired a GA-pattern
  rule because `drop_low` removes most GA traffic at airports; these clusters
  are what is left after that rule.
- GA here is judged by callsign. Sahil checked it with the aircraft-size table
  (`tools/aircraft_types.py`, by registration type) instead, which is the better
  source: 3,076 of the 3,289 alarm rows have no large aircraft in the pair, and
  the 54 alarm rows between two large aircraft are 93% false. Same picture.
- **For the report: swept-volume S is the top idea for future work.** It cut the
  false-alarm share from 47.4% to 41.1% on Nov 19 at the same catch, and it only
  failed check 1, whose terciles turned out to be undefined on this data. It
  stays out of the fair test, because adding it now would mean choosing a rule
  after seeing the tuning numbers.
- The labels in `tools/pair_classes.py` are the descriptive strata the plan asks
  for (airline in pair, adjacent finals, near boundary, GA-GA). "Airline" leaves
  out business-jet operators (NetJets, Flexjet ...); Canadian and military
  callsigns are neither airline nor GA.

## Review

Sahil re-ran Step 0 from scratch on his copy of Nov 19: identical output.
A reviewer agent also recomputed every number (clusters with independent code, the
labels, S against autopilot at rho = 0, checks 2 and 3) and found nothing that
changes the branch. Fixed after review: finals must track towards the runway
(was 12, mostly departures and crossings; now 1); business jets are not
airlines; the check 1 tie rule is stated with its tie-breaks; early-warning
clusters are counted; ties for the largest class are printed; the S cache is
checked against its rows and settings; both scripts take PARQUET_DIR WORK_DIR.
