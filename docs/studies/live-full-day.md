# The live warnings over a whole day

`live/live_warnings.py` replayed all of Nov 19 (15:36Z to 02:00Z) through the
live engine, as fast as it would go. Nov 19 is a tuning day: this describes, it
does not test. Settings: `autopilot`, warn from 10%, 850 ft, low pairs left out.

## Speed

| | |
|---|---|
| Reports taken in | 4,632,334 |
| Time per report | median 0.003 ms, worst 0.47 ms |
| Evaluations of all pairs (one every 5 s) | 7,488 |
| Time per evaluation | median 10.5 ms, 99% under 14.2 ms, worst 29.6 ms |
| Aircraft per evaluation | mean 77, most 112 |
| Pairs per evaluation | mean 426, most 1,180 |
| Whole day | 1 min 43 s on a laptop |

Computing is not the obstacle to warning live.

## Lead time

Of the 133 close approaches of the day, **119 (89%) had a live warning in the 5
minutes before**. The first warning came a median of 106 s before (middle half:
52 to 161 s); 89% of those had at least 30 s, 70% at least a minute. (Two more were
warned only at the moment they came inside, which is not counted as beforehand.)

## Flicker

- 1,816 warnings for 878 pairs. 29% last a single evaluation (5 s); 54% last 15 s
  or less.
- 46% of pairs are warned about more than once, up to 18 times.
- Joining a pair's warnings that are under 30 s apart leaves 1,275 episodes.

| Episode | Count | False |
|---|---|---|
| Outcome unknown | 840 | |
| Outcome known | 435 | 59% |
| ... lasting 5 s or less | 79 | 85% |
| ... lasting 6 to 25 s | 114 | 68% |
| ... lasting 30 s or more | 242 | 47% |

A warning that persists is much more often right than one that appears once.
Holding a warning back until it has lasted a few evaluations would remove many
false ones, at the cost of lead time. That is an idea, not a result: it was seen
on a tuning day and has not been tested.

## Limits

- **Two thirds of the episodes have no known outcome**, mostly because an
  aircraft was not received for the full 5 minutes afterwards. The false shares
  above are for the third that has one.
- Counted by episode, 59% are false; counted by prediction row (as the
  evaluation does) 47%. Rows count a long true warning many times.
- This is a replay of a finished recording. The delay from antenna to warning is
  not measured; `live/pi_ingest.py` hands data over in periods, and the engine has
  not run on a real Pi.
