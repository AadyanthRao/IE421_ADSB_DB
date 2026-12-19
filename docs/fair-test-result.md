# The fair test: result and how far to trust it

The fair test asks whether the warning model still works on recordings it has
never seen. The plan was fixed and posted to the team before anything was
scored, and it was scored once. This page gives the result and its limits.

**In one line:** using the aircraft's broadcast autopilot data cut false
warnings from 39.1% to 25.5% on a new recording. The two other questions were
not proven. The test is one morning of mostly routine traffic, so it confirms
the direction of the gain, not its size.

## What was fixed in advance

| | |
|---|---|
| Code | commit `44aefa1`, fingerprint `40ba3acae5fe9825` |
| Recordings | Dec 8 and Dec 9, 2026 (Dec 14 left out: at 288 s it is shorter than the 300 s look-ahead, so it could never produce a false warning) |
| Main result | first antenna (rx1) |
| Second result | the two antennas merged (rx1 + rx2) |
| Danger volume | 1 NM and 850 ft |
| Warning line | score of 0.10 |
| Questions | `autopilot` against `current`; `roads` against `autopilot`; 850 ft against 1,000 ft |

The plan files, the commit they were made at and the unedited output are in
[`results/fair_test_dec/`](../results/fair_test_dec/).

## Result

Main result, first antenna: 1,418,247 predictions, 187 close approaches.

| Question | False warnings, old | False warnings, new | Difference (95% interval) | Verdict |
|---|---|---|---|---|
| `autopilot` against `current` | 39.1% | 25.5% | −13.6 points (−19.7 to −7.9) | better |
| `roads` against `autopilot` | 33.7% | 33.7% | −0.1 (−2.1 to +2.0) | not proven |
| 850 ft against 1,000 ft | 37.6% | 36.6% | −1.0 (−3.1 to +0.8) | not proven |

Each row compares two versions at the same share of dangerous moments caught,
set by the older version at the 0.10 line. That is why the "old" figure differs
from row to row. `autopilot` warned before 171 of the 187 close approaches. In
all three rows the count of close approaches warned agrees with the verdict.

Second result, both antennas merged: 1,707,960 predictions, 190 close
approaches, the same three verdicts. `autopilot` against `current` is 44.7% to
29.8%, a difference of −14.9 points (−21.5 to −8.7).

## Reproduced

Sahil reran both plans on a second computer, from the same converted tables and
the same commit. The output is identical to Aadyanth's in every digit, for both
antennas. The airports file has the same SHA-256 on both computers.

## How far to trust it

1. **It is one morning, not two days.** The Dec 8 recording is 19.5 minutes long
   and contains no close approach. All 187 come from Dec 9 between 14:20 and
   17:35 UTC (3 h 15 min).
2. **The gain holds in every hour.** Split by hour, the difference for
   `autopilot` against `current` is −27, −23, −9 and −12 points. The interval
   excludes zero in the first three hours and just includes it in the last
   (−22.9 to +0.5).
3. **The traffic is mostly routine.** The 187 close approaches come from 152
   pairs of aircraft. In 115 pairs both are light aircraft, mostly Cessna 172s,
   and most are near two training airports at about 1,000 to 1,800 ft: circuit
   training. All 11 pairs of two large aircraft are on the approach to O'Hare,
   about 0.9 NM apart at nearly the same height, which is the pattern of
   landings on parallel runways. So this test mostly asks whether the model
   anticipates ordinary close traffic, not whether it catches rare conflicts.
4. **The intervals are probably too narrow.** They are made by resampling
   pairs as if the 152 pairs were independent. They are not: 138 aircraft make
   up those pairs, some appear in up to 9 of them, and all share one morning's
   weather and runway use. Measured afterwards
   ([studies/interval-units.md](studies/interval-units.md)): drawing aircraft
   instead of pairs gives −25.0 to −3.3, about twice as wide and still below
   zero.
5. **The percentages cannot be compared with November's.** Close approaches
   were much more frequent here (187 in 3.25 hours, against 133 and 229 on the
   two November tuning days), so a warning is more likely to come true whatever
   the model does. 25.5% here and 62.4% on Nov 21 to 24 describe different
   traffic, not an improvement.
6. **The table by aircraft size is a description, not a test.** It is printed
   with the result and is in the output files, but no question was asked of it.

## What it settles and what it leaves open

- **Settled:** the gain from autopilot data was not an artefact of tuning on
  November. It appears on a recording made with a different radio, three weeks
  later, that nobody had scored.
- **Open:** learned routes (`roads`) and the choice between 850 ft and 1,000 ft.
  Both differences are about one point and inside the noise.
- **Next:** repeat on a full day and a night from the same receiver. That would
  show whether the gain holds outside daytime training traffic, and would allow
  intervals that respect the dependence between pairs.

## Dec 8 and Dec 9 are now used

They have been scored. Do not tune on them, and do not present a later score on
them as a fresh test. `verify/fresh_test.py` refuses to score the same plan
twice; to reproduce the numbers, copy the plan file, point its paths at your
copies of the tables, and run `score` at commit `44aefa1`.
