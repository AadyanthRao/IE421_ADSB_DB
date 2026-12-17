# Does a Kalman filter predict close approaches better?

Short answer: a basic one does not reduce false alarms. One that also models
turns may help a little. `risk/collision_risk.py` is unchanged.

## What was compared

Every version scored the same 5.8 million predictions and was checked against
the same outcomes (`forecast_check.py` describes both).

| Version | Prediction |
|---|---|
| current | latest report, straight line, same error growth for every aircraft |
| retuned | the same with its four error sizes tuned. A control: without it, a gain from tuning could pass for a gain from filtering |
| kalman | Kalman filter (`risk/kalman.py`), straight line |
| kalman+ | the same, finishes the present turn and climb gradually, and is less sure about aircraft that have just been manoeuvring |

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
of past reports can know. Flight plans, usual routes or airport patterns would
add information that a better filter cannot.

## Limits

- Nov 23 had been used before to test the current model, though not to tune
  anything here. Nov 22 has only 19 entries.
- About a third of predictions have no usable outcome (reception gaps).
- The Kalman versions judge a pair at its most dangerous moment, the current one
  at its closest horizontal moment. Part of any difference may come from that.

## How to run

```bash
python3 verify/recheck.py kalman
```
