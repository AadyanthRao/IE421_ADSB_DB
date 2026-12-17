# verify/ — independent check of the collision-risk ranking

These scripts re-check `risk/collision_risk.py`'s output using a different
decoder (pyModeS) reading the same raw recording, and label each ranked pair
so normal traffic can be separated from pairs worth a human look.

Nothing here changes the pipeline. Data stays outside the repository.

A separate check compares radio positions with what a camera saw:
[VIDEO_MATCH.md](VIDEO_MATCH.md).

Better predictions with a Kalman filter and the autopilot settings aircraft
broadcast: [KALMAN.md](KALMAN.md).

The checks we repeat are one command each, see `recheck.py --help`:

```bash
python3 verify/recheck.py tests            # every Python-only test
python3 verify/recheck.py ranking NAME     # re-rank, audit the top 200, show what changed
python3 verify/recheck.py kalman           # score the prediction versions
```

## How to run

```bash
# 1. the aircraft that appear in a ranking
python3 -c "import csv;s=set();[s.update((r['hex1'].upper(),r['hex2'].upper())) for r in csv.DictReader(open('results/risk_top200_first26h.csv'))];print('\n'.join(sorted(s)))" > ../IE421_data/top200_icao.txt

# 2. their tracks, straight from the archive (nothing is unpacked; about 3 minutes)
unzip -p adsb.zip 'adsb/*.tar.bz2' | tar -xzOf - | \
  python3 verify/extract_tracks.py --icao-file ../IE421_data/top200_icao.txt \
      --compact --local-ref-s 600 --until-hours 26.6 -o ../IE421_data/top200_tracks.jsonl

# 3. check and label every pair (about 5 seconds)
python3 verify/audit_pairs.py results/risk_top200_first26h.csv \
    ../IE421_data/top200_tracks.jsonl -o ../IE421_data/audit_top200.csv

# closest approach for a few aircraft, second by second
python3 verify/pair_cpa.py tracks.jsonl --from 2026-11-20T16:52:30Z --until 2026-11-20T16:55:30Z

# how often do the model's predictions come true? (writes calibration tables)
python3 verify/forecast_check.py --help

# tests (54; no recording needed)
for t in verify/test_*.py; do python3 "$t"; done
```

Needs `pyModeS` (3.7), `numpy`, `pandas`.

One test (`test_positions_keep_their_own_time`) reads `verify/testdata_A3EED2.txt`,
29 seconds of one aircraft's raw messages cut from the recording. It is kept
out of git like all other data and the test is skipped without it. To
recreate it, extract `A3EED2` without `--compact` and write the `elapsed_s`
and `raw` of each position message between 17:31:45 and 17:32:14 UTC on
Nov 20, one pair per line.

## Results: top 200 pairs, first 26.5 hours

### Does an independent decoder reproduce the ranking?

Compared at the moment the ranking calls the closest (`t_min_range`):

| Outcome | Pairs | Meaning |
|---|---|---|
| agrees | 123 | Range within 0.1 NM and vertical gap within 150 ft |
| ranking dead-reckoned | 58 | No position report within 10 s of that moment. The ranking carried a report up to 20 s old forward in a straight line, so its "closest the pair actually came" figure is an extrapolation there, not a measurement |
| cannot check | 15 | Too little track data |
| no position in tracks | 3 | The ranking has a position where pyModeS resolves none (ranks 105, 121, 198) |
| disagrees: vertical | 1 | Rank 69, see below |

Where both decoders have fresh positions they agree in every case but one.

### What the 200 pairs are

| Label | Pairs | Of which ranked "encounter" |
|---|---|---|
| never close (never inside 1 NM and 1,000 ft in the tracks) | 104 | 20 |
| vertical 500 ft (never under ~500 ft apart while within 1 NM) | 30 | 29 |
| airfield traffic (both low, within 5 NM of the same small airfield) | 23 | 20 |
| no data | 15 | 5 |
| vertical 1,000 ft | 12 | 12 |
| unexplained | 10 | 10 |
| parallel approach (O'Hare) | 4 | 4 |
| close pass (inside 0.25 NM and 500 ft at the same second) | 2 | 2 |

- 117 of the 200 pairs are two private aircraft; 47 are two airline-style
  callsigns. No airline pair is a close pass.
- The 2 close passes are one event: N61US crossing 250 ft beneath a
  two-aircraft formation (N314PB, N968DK) near DeKalb at 16:54:04 UTC on
  Nov 20, about 130 ft and 190 ft horizontally. Confirmed by both decoders.
- 20 pairs the ranking calls encounters were never inside the alert volume in
  the independently decoded tracks. Most of these rest on dead-reckoned
  positions.

## Results after the ranking fixes: full recording, top 200 pairs

Findings 4, 6, 7, 8 and 9 below are now fixed in `risk/collision_risk.py`, with
tests in `tests/test_ranking_rules.py`. The same
recording, ranked and audited again:

| Check | Before | After |
|---|---|---|
| agrees | 130 | 139 |
| ranking dead-reckoned | 61 | 56 |
| cannot check | 7 | 5 |
| disagrees: range | 2 | 0 |

- 186 of the 200 pairs stay in the top 200. The false rank 2 drops to rank
  1,383 and is "predicted only".
- 17 of the 49 "sustained" pairs become encounters.
- 12 close-pass pairs, which are 11 events. Two are new to the list: N499DR /
  EJA504 (rank 29) and N225SF / N3262L (rank 47).
- A 13th pair is just outside, at rank 207: N537JB / N911ZP, 0.25 NM and 450 ft
  at 03:02:09 UTC Nov 22. The ranking has it at 1.14 NM because of a reception
  gap. A cut-off at 200 can miss real close passes.
- Labels: vertical 500 ft 82, airfield traffic 43, unexplained 27, never close
  28, close pass 12, no data 5, vertical 1,000 ft 2, parallel approach 1.

### The close passes and the 27 "unexplained" pairs, one by one

Ranks are those of the fixed ranking. The explanations are our reading of the
tracks. We have no air traffic control or pilot information, so none of this
says a rule was broken or that anything was dangerous.

- All 13 close-pass pairs (with rank 207) hold up in the aircraft's own reports. Seven are near
  DuPage airport. Rank 1 was within about 0.06 NM on both sides of a 30 s
  silence from N685MC, so a planned join-up or an overtake would also fit.

| Likely explanation of the 27 | Pairs |
|---|---|
| Ordinary crossing or opposite-direction pass | 10 |
| One or both manoeuvring, probably practice | 7 |
| Similar height, one changed course or height near the pass, reason unknown | 6 |
| Overtaking on the same route | 2 |
| Helicopters or the Chicago lakefront route | 2 |

Most worth a human look:

- **Rank 4, N1486X / N9250C**, 16:36:21 UTC Nov 24: 0.28 NM and 50 ft, fully
  received. N9250C turned left by about 50 to 60 degrees just before.
- **Rank 97, N2441D / N8398L**, 17:25:55 UTC Nov 24: opposite directions, both
  reporting 2,400 ft, 0.68 NM. N2441D turned right and then back to its heading.
- **Ranks 133 and 168** were still closing when one aircraft was not received,
  so the true closest point is unknown.

Ten of the 27 have their closest point at the edge of a reception gap.

The next section describes the ranking before the fixes.

## Results before the fixes: full recording (123.4 hours), top 200 pairs

Converted and ranked with `main` at `5d6e626`: 171,778,734 messages, 11,031
aircraft, 441,819 pairs. Restricted to the first 26.5 hours, the same run
reproduces all 200 published pairs.

| Check | Pairs | | Label | Pairs |
|---|---|---|---|---|
| agrees | 130 | | vertical 500 ft | 77 |
| ranking dead-reckoned | 61 | | airfield traffic | 48 |
| cannot check | 7 | | never close | 28 |
| disagrees: range (ranks 2, 170) | 2 | | unexplained | 24 |
| | | | close pass | 13 |
| | | | no data | 7 |
| | | | vertical 1,000 ft | 2 |
| | | | parallel approach | 1 |

- **Rank 1, N28230 / N685MC**, near DeKalb, 21:10:57 UTC on Nov 20: about
  160 to 190 ft apart horizontally and 75 ft vertically, both at about
  1,700 ft. N685MC was not received for the 30 s before, so they may have been
  closer.
- **Rank 2, N5270G / N6180X, is false.** N5270G's own reports (DF17) never come
  within 1 NM. The "close" positions are DF18 rebroadcasts under its address
  that follow N6180X (see finding 6).
- Without rank 2 there are 12 close-pass pairs, which are 11 events. Most are
  within 2 NM of DuPage airport. We have no air traffic control or
  visual-contact information, so none of this says a rule was broken.

### The 10 "unexplained" pairs of the first 26.5 hours

- Ranks 21, 51, 53 and 55 look like ordinary crossing or practice traffic.
- Rank 91 (EDV4901 / SWA459): EDV4901 descended to 525 ft (pressure altitude)
  approaching Midway as SWA459 took off, climbed away, and landed about 14
  minutes later. Consistent with a go-around; the reason is not in this data.
- Ranks 3, 20, 29 and 42 have their closest point at the edge of a reception
  gap, so the true minimum is unknown.
- Rank 63: both aircraft manoeuvring, probably training.

## Do the predictions come true?

`forecast_check.py` repeats the model's prediction every 5 s using only earlier
data, then looks at what the two aircraft did. With the ranking fixes:
462,464 usable predictions, 5,018 pairs, 110 entries into the 1 NM / 1,000 ft
volume.

| Alarm when risk is at least | Alarms correct | Same number of alarms from current distance alone |
|---|---|---|
| 10% | 47% | 27% |
| 50% | 65% | 40% |
| 90% | 77% | 17% |

- At a 10% threshold 90 of 110 entries were flagged beforehand, by a median of
  110 s.
- Very high probabilities are too high: where it says 96% on average, 77%
  entered (95% interval 62 to 90%, 43 pairs).
- Straight-line prediction fades quickly: the median horizontal error is
  0.07 NM at 30 s, 0.25 at 60 s, 0.87 at 120 s and 3.4 at 300 s.
- **These are aircraft the model itself ranked high**, so the rates do not
  describe all traffic. 18% of predictions had no usable outcome because of
  reception gaps and are left out.

### The same test on all traffic

To remove that selection, the test was repeated on every aircraft received from
08:00 to 20:00 Central on Nov 23 (2,631 aircraft; positions from the group's own
converter): 1,765,964 usable predictions, 39,464 pairs, 86 entries.

| Predicted | Entered | 95% interval | Pairs |
|---|---|---|---|
| 7% | 11% | 7 to 15% | 570 |
| 14% | 19% | 13 to 25% | 379 |
| 24% | 27% | 19 to 36% | 214 |
| 40% | 34% | 24 to 44% | 166 |
| 58% | 53% | 42 to 65% | 102 |
| 79% | 72% | 55 to 84% | 51 |
| 96% | 85% | 67 to 98% | 24 |

- From 14% up, every interval contains the predicted value: no clear sign of
  over- or under-confidence on ordinary traffic. The 7% row is borderline, a
  little too low. The top rows rest on few pairs.
- Below 1% it is too low: where it says 0.4% on average, 1.5% entered (0.9 to
  2.1%, 2,268 pairs). 47 of the 85 pairs that entered had at some point been
  given less than 0.1%, so a low figure minutes ahead is not an all-clear.
- Compared with a simple alarm using current distance *and* height, set to
  alarm equally often, the model's alarms are right 29% against 15% of the time
  at a 10% threshold, and 62% against 32% at 50%.
- At 10%, 66 of 86 entries were flagged beforehand, by a median of 144 s.
- 29% of predictions had no usable outcome because of reception gaps. If none
  of those pairs entered, the true rates are lower (96% predicted would be 74%).
- One 12-hour window on one day.

## Things found along the way

1. **The course's example pyModeS script loses positions.** pyModeS's
   `PipeDecoder` withholds an aircraft's first positions until three agree,
   then fills latitude/longitude into result objects it already returned. The
   example script writes each result immediately, so it never sees them.
   Reproduced with two real messages in `test_extract_tracks.py`. This is very
   likely the "positions pyModeS leaves blank" noted in the top-level README.
2. **Keeping pyModeS's result objects instead is worse.** When it solves an
   even/odd pair it writes the one position (valid for the later message)
   into both, overwriting the earlier message's own position: 64% of
   positions came out as exact repeats of their neighbour. `extract_tracks.py`
   copies each result at once and accepts a late position only for the later
   message of a pair.
3. **`min_range_nm` is not purely "actual".** The top-level README describes it
   as the closest the pair actually came, with no prediction. It is computed
   from positions dead-reckoned up to 20 s (`--max-age`), which is where 58 of
   200 figures come from.
4. **Rank 69, altitude: the minimum-altitude filter made positions stale (fixed).** At
   17:32:10 UTC on Nov 20 the ranking has N35213 (A3EED2) at 1,358 ft; the
   converter and pyModeS both have 1,200 ft. `collision_risk.py` removes
   positions below 1,500 ft *before* picking each aircraft's latest one, so it
   used a 19 s old report at 1,500 ft and carried it down. Picking the latest
   position first and applying the floor afterwards gives 1,200 ft. This
   affects 11 of the full recording's top 200.
5. **Two bugs in these scripts, found by review and fixed:** frames following
   one that ended in an escaped `0x1A` were dropped (0.37% of messages), and
   the "do not interpolate across gaps" guard was disabled by a time-unit
   mismatch.
6. **Rebroadcast positions under a real address (fixed).** The ranking drops aircraft
   flagged non-ICAO, but DF18 messages can also carry an ordinary aircraft's
   address. That created rank 2 of the full recording. Using DF17 only changes
   10 of its 200 labels (one to "never close", nine to "no data").
7. **"Sustained" added up time over the whole recording (fixed).** Two aircraft that
   meet briefly on several days can pass 60 s in total and drop to the bottom
   of the list. 15 of 49 sustained pairs never exceeded 60 s in one stretch.
8. **Climb rate, speed and track from two close reports (fixed).** Without a
   recent velocity message the ranking used the last two positions, which can be
   0.5 s apart. One 25 ft altitude step then looked like about 2,900 ft/min and
   put one aircraft of the old rank 175 about 200 ft off. It now measures over at
   least 5 s, or 2 s if there is no more history; with less, the aircraft is
   taken as level. Checked on 446,000 positions of aircraft that do report their
   velocity (two separate hours), typical (rms) climb error falls from 745 and
   848 to 198 and 231 ft/min. Old rank 175 drops out of the top 200. The
   prediction results above are almost unchanged.
9. **Ground test signals (fixed).** FAA303 and FAA304 sent one fixed position at
   60,000 ft for 10 s. No country is assigned those addresses. The old code
   skipped them only by accident, because their reports were too close together
   to give a speed; fixing finding 8 put them at rank 1. Addresses from F08000 up
   are now dropped. These two are the only ones in the recording.

## Limits

- Only the top 200 pairs of each ranking are audited.
- Recording start time is taken from the file name read as US Central. If it
  is UTC, every clock time shifts by 6 hours; separations do not change.
- Airport positions are a small built-in table of approximate coordinates,
  used only with radii of 5 NM or more.
- Airborne positions only. pyModeS leaves 41,563 of about 930,000 position
  messages for these aircraft unresolved (mostly single messages with no
  recent reference), which is why some pairs cannot be checked.
- Labels are rules of thumb with thresholds on the command line. "Unexplained"
  means no rule fired, not that anything unsafe happened.
