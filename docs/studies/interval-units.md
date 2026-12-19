# Is the fair test's interval too narrow?

The fair test ([fair-test-result.md](../fair-test-result.md)) says `autopilot`
gives 13.6 points fewer false warnings than `current`, with a 95% interval of
−19.7 to −7.9. That interval comes from drawing the 152 **pairs** again and
again, as if each pair were separate from the others. They are not: 138
aircraft make up those pairs, some are in up to 9 of them, and all of it is one
morning. Limit 4 of the result page said the interval was "probably too
narrow". This note measures by how much.

**Answer: about twice too narrow, and the verdict still holds.** Drawing
aircraft instead of pairs widens the interval from 12 to about 22 points. It
still lies entirely below zero.

## What was done

The same scored predictions and the same comparison as the test
(`kalman_compare.false_share`, both models catching the same share of the
dangerous moments). Only the thing drawn with replacement changes:

- **Pair**: what the test did.
- **Aircraft**: each aircraft is drawn, and a prediction counts as often as
  its two aircraft were drawn (the product). One busy trainer then moves all
  of its pairs together.
- **Block of time**: the morning is cut into blocks of 10, 20 or 30 minutes
  and whole blocks are drawn. This keeps together things that happen at the
  same time.
- **Leave one aircraft out**: the difference is computed again 138 times, each
  time without one of the aircraft that had a close approach.

2,000 draws each, seed 5.

## Result

Difference in false warnings, `autopilot` minus `current`, in points.

| Unit drawn | First antenna | Both antennas |
|---|---|---|
| Point value | −13.6 | −14.9 |
| Pair (as the test did) | −20.4 to −7.6 | −21.2 to −8.6 |
| Aircraft | **−25.0 to −3.3** | **−27.1 to −3.3** |
| Time, 10 min blocks (23) | −21.5 to −7.6 | −22.6 to −8.7 |
| Time, 20 min blocks (12) | −22.6 to −6.6 | −24.5 to −8.3 |
| Time, 30 min blocks (10) | −22.5 to −7.4 | −24.7 to −8.6 |
| Leave one aircraft out | −15.1 to −12.0 | −16.5 to −12.9 |

Drawing aircraft, 0.6% of the draws came out at zero or above, on both
antenna choices. Drawing pairs or blocks, none did.

The pair row is not exactly the test's −19.7 to −7.9 because the test used 500
draws and this uses 2,000. The two agree to within a point.

## What it means

- **The verdict "better" stands** under every unit tried. No single aircraft
  carries it: without any one of them the difference stays between −15.1 and
  −12.0.
- **The size is less certain than the test's interval says.** The honest
  statement is "somewhere between 3 and 25 points fewer false warnings on this
  morning", not "between 8 and 20".
- **The two "not proven" verdicts are untouched.** Their intervals already
  contained zero, and a wider interval cannot turn that into a proof.
- **None of this fixes the larger limit**: it is one morning. No way of
  drawing from one morning says what another morning would give.

## Limits of this note

- Blocks of 20 or 30 minutes leave only 12 or 10 units, so those rows are
  rough.
- Drawing aircraft with a product weight is one reasonable way to handle pairs
  that share an aircraft. It is not the only one.
- This is extra analysis on days the test has already used. It does not change
  the test's plan, its verdicts or its fingerprint (`40ba3acae5fe9825`).

## Run it again

```bash
python verify/interval_units.py plan_dec_rx1_scored.pkl 2000
```

The file is what `verify/fresh_test.py score` keeps for the plan. It takes
about three minutes.
