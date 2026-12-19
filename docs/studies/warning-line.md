# Where should the warning line sit?

A warning is raised when the `autopilot` risk is 0.10 or more. That number was
never chosen from data. The calibration ([calibration.md](../calibration.md))
shows a score of 0.10 really means about a 1 in 4 chance, so the line is lower
than its name suggests. So: what does moving it cost and buy?

**Answer: on the tuning days, a line near 0.20 removes more than half of the
nuisance warnings and keeps 95% of the real ones, at the cost of about 30 s of
lead time.** The picture is the same on each day separately. It is a reason to
choose the line on purpose before the fair test is frozen, not a result.

## How it was counted

- Nov 19 and Nov 20 only (the tuning days), current settings (850 ft, low pairs
  left out), one prediction every 5 s.
- **Warned:** close approaches with at least one warning in the 5 minutes before.
- **Nuisance pairs:** pairs that were warned on a day and never came inside the
  danger volume that day.
- **False rows:** share of warning rows where the pair stayed out for the whole
  next 5 minutes.
- **Lead:** time from the first warning to the close approach.

## Result: Nov 19 + Nov 20, 362 close approaches

| Line | Warned | Warned with 30 s or more | Nuisance pairs | False rows | Median lead |
|---|---|---|---|---|---|
| 0.05 | 339 | 308 | 1,028 | 63% | 135 s |
| **0.10 (today)** | **327** | **292** | **531** | **50%** | **115 s** |
| 0.12 | 322 | 285 | 421 | 46% | 112 s |
| 0.14 | 320 | 282 | 351 | 42% | 104 s |
| 0.16 | 319 | 272 | 294 | 39% | 98 s |
| 0.20 | 310 | 257 | 218 | 32% | 84 s |
| 0.25 | 294 | 234 | 144 | 25% | 70 s |
| 0.30 | 261 | 180 | 81 | 16% | 48 s |
| 0.40 | 92 | 60 | 17 | 11% | 38 s |

Going from 0.10 to 0.20 drops 59% of the nuisance pairs and loses 17 of the 327
warned close approaches (5%). There is no sharp corner in the curve; the real
warnings start to fall away quickly above 0.25.

## Does it hold from one day to the other?

A rule stated in words: *the highest line that still warns at least 95% of the
close approaches that 0.10 warns.*

| Chosen on | Line | Applied to | Warned kept | Nuisance pairs | False rows | Median lead |
|---|---|---|---|---|---|---|
| Nov 19 | 0.20 | Nov 20 | 196 of 207 (95%) | 333 to 136 (59% fewer) | 51% to 34% | 115 to 84 s |
| Nov 20 | 0.19 | Nov 19 | 114 of 120 (95%) | 198 to 90 (55% fewer) | 47% to 31% | 116 to 94 s |

Nov 21 to 24 look the same (0.20: 94% kept, 61% fewer nuisance pairs), but those
days have been scored many times, so they are description only.

## What this does not show

- **The cost is larger if lead time matters.** Counting only warnings that come
  at least 30 s ahead, 0.20 keeps 257 of 292 (88%), not 95%.
- **The 95% rule was written after seeing the table.** It is one reasonable
  rule, not the only one, and it was not fixed in advance.
- **Tuning days only.** Nothing here was run on December.
- **It changes the fair test if adopted.** The three questions compare models at
  the 0.10 operating point, and the rehearsals were run there. Moving the line
  means new rehearsals and a new fingerprint, so it has to be decided before
  `fresh_test.py choose` or left for after.
- **Waiting instead of raising the line is worse.** Requiring the score to stay
  above 0.10 for 5 or 10 s removes about as many nuisance pairs as lines at 0.13
  or 0.16, but misses 16 to 28 more close approaches.

## Options for the team

1. Keep 0.10 for the fair test, and report 0.20 afterwards as a tuned setting.
2. Keep 0.10 as the tested line and add 0.20 to the plan as a second, named
   operating point before freezing.
3. Move the line to 0.20 for everything.

Option 2 costs the least and hides nothing.
