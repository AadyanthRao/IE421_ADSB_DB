# Which aircraft are the warnings about?

Prof. Lariviere pointed out that it is mostly large aircraft that get into
trouble in the news. So: how much of what our warnings say is about large
aircraft?

**Answer: very little.** Over six days, 94% of warnings involve no large aircraft,
and 97% of the close approaches. The headline false-warning figures therefore
describe small-aircraft traffic. For two large aircraft the warnings are nearly
always false.

## How it was counted

- All six November days, daytime windows, `autopilot` risk of 10% or more is a
  warning. Danger: within 1 NM and 850 ft in the next 5 minutes, low pairs left
  out by `risk/ground.py`. These are the fair test's settings.
- Size from the type table (`tools/aircraft_types.py`): **large** is over
  75,000 lb (airliners, the biggest business jets). Everything else is
  light, medium or a helicopter.
- Nov 19 and 20 are the tuning days; Nov 21 to 24 have been scored before. This
  is a description of them, not a test, and nothing was tuned on it.

## Result, Nov 19 to 24

| Pair | Predictions | Close approaches | Of these warned | Warnings (rows) | Pairs warned | False |
|---|---|---|---|---|---|---|
| Both large | 2,003,128 | 4 | 4 | 414 | 117 | 87% |
| One large | 3,851,631 | 28 | 26 | 921 | 200 | 74% |
| Neither large | 6,332,161 | 903 | 837 | 20,539 | 1,536 | 46% |

A prediction is one pair at one moment, every 5 s. A close approach is one entry
into the danger volume.

- Pairs without a large aircraft are 52% of the predictions but 94% of the
  warnings and 97% of the close approaches.
- **Two large aircraft:** 117 pairs were warned about and 113 of them never came
  inside. All 4 real close approaches were warned.
- The same picture on the tuning days (97% false for two large, 48% for neither)
  and on Nov 21 to 24 (83% and 44%).
- Of the warnings without a large aircraft, 83% are two light aircraft; 10% have
  a helicopter.

Two large aircraft, day by day:

| Day | Warnings (rows) | Pairs | False |
|---|---|---|---|
| Nov 19 | 54 | 20 | 93% |
| Nov 20 | 69 | 23 | 100% |
| Nov 21 | 83 | 20 | 47% |
| Nov 22 | 77 | 24 | 100% |
| Nov 23 | 58 | 12 | 100% |
| Nov 24 | 73 | 18 | 93% |

Nov 21 differs because one pair that did come inside was warned about for a long
time. With 4 events in six days, one pair moves a day's figure this much.

## Reading

- **For airliners the system is a nuisance alarm today.** They are kept apart by
  air traffic control at spacings just outside our danger volume, and the model
  cannot yet tell "will pass at the normal spacing" from "will come closer".
  Earlier, with the 1,000 ft line, false warnings between two airliners typically passed
  about 1 NM and 1,000 ft apart.
- **For light aircraft about half the warnings are followed by a real close
  approach.** That is where the system says something useful, and also where
  nobody directs most of the traffic.
- A single false-warning figure for all traffic hides both facts. The fair test
  should report the three rows separately (its by-size table already does).

## Limits

- Four close approaches between two large aircraft in six days. The 87% is solid
  as "nearly always false"; it is not a measured rate of anything rarer.
- One receiver site. Low aircraft near O'Hare are poorly received, and those are
  mostly large.
- Size comes from the aircraft type where we have it, otherwise from the category
  the aircraft sends.
- Rows count a lingering pair many times; the pair columns count it once.
