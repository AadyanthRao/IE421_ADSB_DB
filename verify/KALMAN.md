# Does a Kalman filter predict close approaches better?

Short answer: a basic one does not reduce false alarms, and modelling turns may
help a little. **Using the autopilot settings that aircraft broadcast does help:
62% false alarms instead of 71%.** Learning from where earlier aircraft went is
a trade: slightly better overall (61%), worse for the most confident warnings.
`risk/collision_risk.py` is unchanged.

## What was compared

Every version scored the same 5.8 million predictions and was checked against
the same outcomes (`forecast_check.py` describes both).

| Version | Prediction |
|---|---|
| current | latest report, straight line, same error growth for every aircraft |
| retuned | the same with its four error sizes tuned. A control: without it, a gain from tuning could pass for a gain from filtering |
| kalman | Kalman filter (`risk/kalman.py`), straight line |
| kalman+ | the same, finishes the present turn and climb gradually, and is less sure about aircraft that have just been manoeuvring |
| autopilot | kalman+, and aircraft go to the altitude and heading selected on their autopilot (`risk/autopilot.py`; suggested by Prof. Lariviere) |
| roads | autopilot, and aircraft tend to go where up to 5 earlier ones went from the same place, height, direction and speed (`risk/roads.py`) |

Tuned on Nov 19 and 20 only, then scored once on Nov 21 to 24 (352 entries into
the 1 NM / 1,000 ft volume). The main score was chosen before that: the share
of alarms that are false when every version catches as many of the danger
samples as the current one does at 10%.

## Result on the four unseen days

| Version | False alarms | Difference (95% interval) | Entries warned | Median warning |
|---|---|---|---|---|
| current | 70.7% | | 259 of 352 | 123 s |
| retuned | 74.7% | +4.0 (+0.2 to +6.8) | 286 | 118 s |
| kalman | 71.6% | +0.9 (-2.7 to +3.9) | 279 | 117 s |
| kalman+ | 68.1% | -2.5 (-5.4 to +0.0) | 272 | 118 s |
| **autopilot** | **62.4%** | **-8.2 (-11.5 to -4.8)** | 271 | 116 s |
| roads | 60.5% | -10.2 (-13.5 to -7.3) | 281 | 125 s |

- **Filtering alone changes nothing.** The predicted position is as good or bad
  as before (tuning days, two minutes ahead: 0.30 NM median either way). ADS-B
  already sends precise position and velocity, so there is little noise to remove.
- **Turning helps a little, not certainly.** The interval just touches zero. By
  day, it was better on three and worse on one (Nov 23, 72% against 71%).
- Secondary checks, not chosen in advance as the main score: at the current
  model's 1% threshold 85% against 90% false, at 50% 32% against 37%. Both
  intervals exclude zero.
- **Its percentages are too low when risk is high:** where kalman+ says 35%,
  71% entered. The current model is better there (40% said, 35% entered).
  Tuning for the rare entries made every tuned version too cautious at the top.

What limits the prediction is mostly what the pilot does next, which no filter
of past reports can know. The autopilot settings tell part of it.

## The autopilot settings

Most aircraft (89% on Nov 20) send their selected altitude and often their
heading, about once a second. On the tuning days:

- Level aircraft whose selected altitude had changed within 15 s: 91% had moved
  towards it two minutes later.
- After a new heading, predicting a turn to it was 5 degrees off a minute later
  (median), against 34 for keeping the old course (airliners and others that do
  not report a navigation mode).
- A heading set long ago is mostly not followed, so it is ignored.

On the four test days:

- Better than the current model on each day: by 8, 11, 7 and 4 points (the last,
  Nov 24, is within the margin of error).
- Against kalman+: -5.6 points (-7.6 to -3.7). The altitude alone gives -4.2,
  the heading alone -1.0.
- At the current model's 50% threshold 23% against 37% false, at 1% 83% against 90%.
- Its percentages are still too low when risk is high (37% said, 73% entered).

**How independent is this test?** The rules and settings come from Nov 19 and 20
only, but the four days had been scored once before, for the versions above. The
nights between them had never been scored: there it has 73% false alarms against
75%, -1.9 points (-8.5 to +4.3). That agrees in direction but proves nothing, as
those nights have only 29 entries.

## Limits

- Nov 23 had been used before to test the current model, though not to tune
  anything here. Nov 22 has only 19 entries.
- About a third of predictions have no usable outcome (reception gaps).
- In about one in five real entries neither aircraft sends autopilot settings.
- The Kalman versions judge a pair at its most dangerous moment, the current one
  at its closest horizontal moment. Part of any difference may come from that.

## Roads: published and learned

Prof. Lariviere pointed out that aircraft fly along fixed 3D roads. Two ways to
use that, compared on the tuning days by where an aircraft is 5 minutes later:

- **Published FAA routes** (CIFP, Oct 29 2026; arrivals, approaches, airways).
  Not used. Where no earlier aircraft had passed, following them was worse than
  the autopilot version (median error 3.2 NM against 2.6 on arrivals, 2.9
  against 2.1 on approaches).
- **Learned from earlier aircraft.** For airliners below 10,000 ft with at least 3
  to learn from (half of the moments) the median error falls from 6.3 to 1.8 NM,
  and in height from about 2,900 to 500 ft. Private aircraft seldom repeat a path:
  7% of their moments below 10,000 ft had 3.

As warnings, on the four test days:

- Against the autopilot version, at the share of danger samples that one catches
  at 10%: 63.4% false against 66.0%, -2.5 points (-5.1 to -0.5). Nearly all of it
  comes from Nov 21; the other three days are within the margin of error.
- With a low bar (74% of danger samples caught): 86% against 89%, better.
- **With a high bar (15% caught): 37% against 27%, clearly worse.** For few but
  confident warnings the autopilot version is the better one.
- On the nights: 70% against 73%, within the margin of error (29 entries).

These four days have now been scored for six versions, so a gain this small needs
a new recording to be confirmed.

No version uses anything after the moment of prediction: with all later data
deleted, 11,701 predictions at 24 moments came out identical. One exception is
shared by all versions: which aircraft send their own position (and so need no
rebroadcast) is read from the whole recording.

## How to run

```bash
python3 verify/recheck.py versions   # no peeking, the four days with details, the nights
```

## Danger line and low aircraft

Two changes to what counts, not to how aircraft are predicted. Both are options
(`--vertical-ft 850 --airports FAACIFP18`) of `kalman_compare.py` and
`risk/collision_risk.py`; the defaults are unchanged.

**850 ft instead of 1,000.** Altitude is sent in 25 ft steps, so two airliners
properly 1,000 ft apart show 975 now and then. Of 141 times that two large
aircraft were inside 1 NM and 1,000 ft, 136 never went below 950 ft. An autopilot
may wander about 65 ft, so normal spacing can shrink to about 845 ft as reported.

**Height above the ground instead of 1,500 ft pressure altitude** (`risk/ground.py`).
A pair is left out when both are within 5 NM of an airport and under 1,000 ft
above it, or when one is on the ground. These values were chosen in advance.

`autopilot` version, Nov 21 to 24. Not fresh days (scored before), but nothing
here was tuned on them. Same outcomes (850 ft), same share of dangers caught:

| 1,500 ft cutoff kept | warns at 1,000 ft | warns at 850 ft |
|---|---|---|
| false warnings | 74.1% | 66.6% (difference -10.0 to -5.5) |
| warned pairs of two large aircraft | 189 | 102 |
| entries warned, of 284 | 228 | 232 |

With the new height rule the checked pairs that really got close go from 269 to
494; those with a helicopter from 10 to 61, a large aircraft and a helicopter from
2 to 10. Warned pairs go up as well (949 to 1,396). The share of false warnings
falls to 50.7%, but that is a different and easier set of dangers: do not compare
it with the numbers above.

Limits: "close" is not "unsafe". Parallel landings at O'Hare and aircraft that see
each other still count. Helicopters are predicted like airplanes. The ground is
taken as the height of the nearest airport, fine near Chicago, not in hills.

## Live

`risk/live_engine.py` runs the `autopilot` version with both changes above on one report
at a time, `live/live_warnings.py` is the command. Filter, autopilot rules and pair
probability are the same functions as here. `verify/live_equality.py` compares the two on
Nov 20, 18:00 to 20:00 UTC (a tuning day; this is about equality, not quality):

- Given the same reports: the same 952,225 predictions, largest difference in probability 2.4e-10.
- Finding out by itself who sends their own position, which the evaluation reads from the
  whole recording: 318 more predictions, about aircraft heard through a rebroadcast
  before their own first position. None reached 10%. All others are equal.

**How many warnings at the default threshold of 10% are false?** Not measured at exactly
that setting. The tables above compare versions at equal catch, so each has its own
threshold. The nearest figures for `autopilot` on Nov 21 to 24: 62.4% false (1,000 ft,
1,500 ft floor; its threshold there was 12%), 66.6% (850 ft, same floor) and 50.7% (850 ft
and the new height rule, an easier set of dangers). Expect more than half to be false.
They count predictions, one per pair every 5 s, not warnings; leave out pairs without a
usable outcome and pairs already inside the volume. Live, both kinds are warned about.

In a replay the mark "not an aircraft address" still comes from the whole recording, as
the tables do not keep it per message.

## Tried and dropped: a movement model for helicopters

Helicopters circle, so "keeps going" is wrong for them. A model in which the
present velocity fades, quickly when the last two minutes were spent circling,
was fitted on Nov 19 and 20 and run once on Nov 21 to 24. Circling helicopters:
median error 0.78 to 0.30 NM. Flying straight: 0.15 to 0.21 NM, worse. For
helicopters not in the tuning days the gain was not clear.

It did not improve the warnings: 36.5% false instead of 35.9% at the same catch
(difference -7.9 to +6.7 points, 78 entries). So helicopters are still predicted
like airplanes. Worth another look with more recordings.

## The fair test on new recordings

`verify/fresh_test.py`: first `choose` the days, before looking at them, then
`score` them once. It refuses days already used, a second scoring, and code that
changed in between.

**Run on Dec 19** on Dec 8 + Dec 9: `autopilot` is better than `current` (false
warnings 39.1% to 25.5%, difference −13.6 points, 95% interval −19.7 to −7.9);
`roads` against `autopilot` and 850 ft against 1,000 ft are not proven. Result,
limits and how to reproduce: [`docs/fair-test-result.md`](../docs/fair-test-result.md).
