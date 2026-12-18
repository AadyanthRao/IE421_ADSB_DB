# Calibration: what autopilot's number really means

`tools/calibrate.py` builds a conversion chart from tuning days only (Nov 19–20):
when autopilot says *x*, how often did such pairs really enter the volume within
300 s? It is for showing probabilities. Ranking and the fair test use the raw
score, and the chart keeps that order except for ties.

```bash
python3 tools/step0_score.py ~/data/pq ~/work/nov19 ~/faa/FAACIFP18                # once per day
python3 tools/step0_score.py ~/data/pq ~/work/nov20 ~/faa/FAACIFP18 --day nov20
python3 tools/calibrate.py ~/work/nov19 ~/work/nov20 --holdout nov20               # check, then fit both
```

`--holdout nov20` first judges Nov 20 with the chart fitted on Nov 19 alone (no
refitting), then saves the chart fitted on both days. The result is in
`results/calibration_autopilot.txt` and `.json`.

## Result

Autopilot's numbers run low: for scores from 0.05 up to about 0.5, pairs entered
about 2.3 times as often as the score said, and more below 0.05. With Nov 19 and
the part of Nov 20 on hand, that is about 230 entries between 177 pairs, so the
chart is coarse.

**It carries over to a day it hasn't seen.** Sahil applied the Nov 19 chart to
the whole of Nov 20 without refitting:

| Raw score | Chart from Nov 19 says | Nov 20 really |
|---|---|---|
| ~7% | 17% | 16% |
| ~14% | 34% | 32% |
| ~25% | 61% | 52% (the one bin that is a bit high) |
| ~36% | 84% | 84% |

The same check on the part of Nov 20 in our local copy (14:00–18:00Z,
`calibrate.py ... --holdout nov20`):

| Raw score bin | Chart from Nov 19 | Nov 20 (14–18Z) really |
|---|---|---|
| 0.05–0.10 | 17% | 18% |
| 0.10–0.20 | 34% | 33% |
| 0.20–0.30 | 61% | 48% |
| 0.30–0.50 | 84% | 74% |

Both agree up to 0.2, and both find 0.2–0.3 too high. Above 0.3 the full day
matched and the morning alone came out lower. So the shape carries over, and
the top bins swing by about ±10 points from day to day.

**The saved chart uses Nov 19 and Nov 20 14:00–18:00Z only** (our local data
ends at 18:09Z). Refit with the whole of Nov 20 when it is available:
`step0_score.py ... --day nov20`, then `calibrate.py nov19_dir nov20_dir --holdout nov20`.

## Read before using it

1. **Part of the gap is by design.** The score is the chance of being inside the
   volume at one moment (the closest predicted 5 s step). "Entered" means being
   inside at *any* moment in the next 300 s. A pair that stays close for a while
   gets many chances, so entering happens more often than a one-moment score
   says, even when that score is right about the moment.
2. **The chart belongs to these settings:** `verify/kalman_settings.json`, 850 ft,
   and low pairs left out (`risk/ground.py`). Sahil found the gap was only about
   1.5× with the older settings, and on Nov 22 (a quiet day, 10 entering pairs)
   the chart overstated. Refit whenever the settings change, and don't treat
   it as exact on a single day.
3. **Above the highest score it was fitted on (`x_max`, about 0.50), it is
   unknown.** `calibrated()` returns NaN there, and the JSON says so.
4. **Rows vs pairs.** Each row is one 5 s prediction, so a pair that lingers
   counts many times. The table's "per pair" column counts each pair once per
   bin. In the 0.1–0.2 bin that gives 28% vs 34% (Sahil: 26% vs 32%), a bit
   lower, and no single pair drives the shares.

## Review

- A reviewer agent checked the fit against scikit-learn (equal to 3e-16) and the
  cross-fit against splits by time, by alternating hours and by aircraft (same
  or bigger gains). It also caught the guard that let Nov 21–24 through, the top
  of the chart resting on 6 pairs, and the "about 2×" wording. All fixed.
- Sahil reviewed the logic and ran the different-day check above. His notes are
  points 1–4.
