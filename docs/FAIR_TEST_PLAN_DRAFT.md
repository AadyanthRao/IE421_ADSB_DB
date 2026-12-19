# Fair-test plan: DRAFT for the team to agree

> **Frozen and run on Dec 19** at commit `44aefa1`, fingerprint `40ba3acae5fe9825`.
> The result is in [`fair-test-result.md`](fair-test-result.md). The text below is the
> plan as it stood before the freeze, kept for the record.
>
> *Before the freeze this said:* Draft. Not frozen. Nothing here has been run on December. The plan is frozen
> only when the team runs `verify/fresh_test.py choose` below, and from then on the
> code and settings may not change (the plan stores their fingerprint).
>
> **Decided Dec 19 (team plan for Sunday):** freeze now with **Dec 8 + Dec 9**,
> rx1 as the main result and merged rx1 + rx2 as the second, no 4th question, the
> warning line kept at **0.10**, Dec 14 left out, beamforming left out.

## What is decided by evidence already

- **Step 0 (Nov 19, PRs #31 and #36): the 4th question slot stays empty.** Sahil and Aryan agreed (Dec 18).
  - O'Hare/Midway finals are 1 of 139 false-alarm clusters (12 before review required both aircraft to head for the runway), so gate (i) fails either way.
  - Swept-volume S fails check 1, so it doesn't go forward either.
  - The planned exit is "no 4th question", so the three existing questions stand as they are.
  - Branch taken: **empty**. Recorded 2026-12-18. *(Team: confirm, then keep this line in the frozen plan.)*
- With no 4th question there is no new rule to test on Nov 21–24, so the problem below doesn't come up. If the team overrules Step 0, it does:
  - `fresh_test.USED` blocks Nov 19–24.
  - A Nov 21–24 test of a new rule would then need its own fingerprinted script, or `--rehearsal`, which "proves nothing" by design.

## Changes to `verify/` in this PR (team OK needed)

Each answer of `fresh_test.py score` gains columns, while the existing verdicts are unchanged:

- **`entry_catch_diff`, `entry_low`, `entry_high`**: the share of distinct entries warned (new minus old).
  - Each version is taken at the cut matching old's row-level catch at 0.10.
  - Intervals use 500 pair resamples with seed 5.
  - Rows count a lingering pair many times; entries count it once.
- **`entry_check`**: reads "DISAGREES: not supported" if that interval points the opposite way to the row verdict.
- **`ties_old`, `ties_new`**: rows exactly at each version's cut. `false_share` raises an alarm on every tie, so many ties would inflate the false share.

Rehearsal on Nov 19 (a tuning day; proves nothing):

| Question | False alarms (old → new) | Entry difference | Entry check | Ties |
|---|---|---|---|---|
| autopilot vs current | 61.0% → 34.7% | −1.5 points [−6.5, +3.5] | agrees | 1 each |
| roads vs autopilot | 47.4% → 47.1% (not proven) | +2.3 [0.0, +5.1] | agrees | — |

Not added: the `baseline=` argument the debate asked for.
- `fresh_test.question` already calls `compare(u, [old, new], main=old)`, so every question uses the old version's own operating point (≥ 0.10).
- `baseline=` is only needed to compare two versions at a *third* version's catch, and no planned question does that.

## The days

The days are whole Central dates, chosen by date and not by what happened on them:

| Name | Central date | FROM (UTC) | UNTIL (UTC) | Recording | Receivers |
|---|---|---|---|---|---|
| dec08 | Dec 8 | 2026-12-08T06:00Z | 2026-12-09T06:00Z | ~21:17, ~20 min | rx1 + rx2 (Pluto+) |
| dec09 | Dec 9 | 2026-12-09T06:00Z | 2026-12-10T06:00Z | 08:20–11:35 | rx1 + rx2 (Pluto+) |

**The test is really Dec 9.** Dec 8 is about 20 minutes at night, so nearly all the close approaches will come from Dec 9's 3 h 15 min of daytime. Dec 8 stays in because it was chosen by date, but don't expect much from it.

**Dec 14 is left out by a rule, stated before scoring: a recording shorter than the 300 s horizon cannot be scored** (Sahil, #34 review).
- Dec 14's recording is 288 s.
- `forecast_check.observe` calls a row "stayed out" only if the pair could not have been inside at any second of its 300 s window. After an aircraft's last position every second counts as unseen (`observed_track` ends with an open gap). So every Dec 14 window runs past the end of the recording, and no Dec 14 row can be a false alarm.
- It could only add "entered" rows, which can only move the false-alarm share down. Leaving it out depends on its length, not on what happened in it.
- With Dec 14 out the expected count stays about the same, since nearly everything was coming from Dec 9.

**Main test: rx1 only. Second result: rx1 + rx2 merged** (Sahil's suggestion, Dec 18).
- rx1 alone is the safer main test. The merge tool is new, and its clock-drift code has never seen real drift: rx1 and rx2 share one radio, so their clocks agree exactly.
- The merged folders (`tools/merge_receivers.py`, PR #32) give more messages per aircraft: Dec 9 has 11.87M merged messages vs 9.80M for rx1 alone, with 1,928 aircraft vs 1,707. Sahil checked the merge on real Dec 8: 205,989 duplicates dropped, matching his independent count exactly.
- Both plans are chosen (frozen) **before either is scored**, so neither can be picked after seeing the other's answer. `score` refuses to run a plan twice. It does not block the second plan, because `USED` only lists the November days, so the order must be kept by hand.

**When to freeze: now** (team, Dec 19). The VM recordings are not coming, so the plan covers Dec 8 and Dec 9. Both plan files and the fingerprint go to the group chat before either is scored, and each is scored once.

**Warning line: 0.10, kept** (team, Dec 19). Each question compares two versions at the share of entries the old version catches at 0.10.
- Sahil showed on Nov 19–20 that 0.20 would remove 59% of the warned pairs that never came inside (531 to 218), lose 17 of 327 warned entries, and cost about 30 s of median lead (115 s to 84 s).
- That is tuning-day evidence, so the line could have been moved deliberately, but the team kept 0.10. It is the line every earlier result was reported at.
- No setting is changed right before the freeze.

**Beamforming is not in this test** (team, Dec 19). PR #40 (`tools/beamform.py`) is merged as a tool after the test. Sahil reproduced it on Dec 8 and Dec 14: 23–26% more ADS-B messages than the merge, with the incoherent control at 2–3%. A full Dec 9 run has not been done. rx1 and merged are enough for the pre-registered result, and a beamformed result can be reported later as an update, not as part of this fair test.

## Exact commands

Run these on the machine with the data (Aadyanth's), after this PR is merged, from an up-to-date `main` with nothing changed (`git status` empty). The paths are examples.

```bash
# 0. Dec 8: convert (Box: adsb/20261208T211731.461248969_two_channel/20261208T211731.461248969_rx1_and_rx2.tar.gz,
#    12.4 GB; read inside the archive, nothing extracted)
python3 tools/recordings.py convert ~/dec_work/dec08_raw --out ~/dec_work/dec08

# 1. one folder per day and receiver, then merged (allowed before the freeze: no scoring)
python3 tools/join_recordings.py ~/dec_work/dec08/recordings.csv --out ~/dec_work/joined
python3 tools/merge_receivers.py ~/dec_work/joined/20261208_rx1 ~/dec_work/joined/20261208_rx2 --check-only
python3 tools/merge_receivers.py ~/dec_work/joined/20261208_rx1 ~/dec_work/joined/20261208_rx2 --out ~/dec_work/merged/20261208
#    Dec 9 is already joined and merged (Dec 18; see the checklist)

# 2. aircraft sizes, from both days' aircraft (description table only)
python3 tools/aircraft_types.py ~/dec_work/merged/20261208/aircraft.parquet ~/dec_work/merged/20261209/aircraft.parquet \
    aircraft.csv.gz -o ~/dec_work/types.csv

# 3. Write down the exact code: the converter and merge tool shape the data but are not in the fingerprint
git rev-parse HEAD > ~/dec_work/plan_commit.txt
git status --short >> ~/dec_work/plan_commit.txt     # should be empty

# 4. FREEZE BOTH PLANS, main (rx1) and second (merged), before scoring either.
#    Post both .json files and plan_commit.txt to the group; the fingerprint is the "code" field.
python3 verify/fresh_test.py choose ~/dec_work/plan_dec_rx1.json \
    --airports ~/faa/FAACIFP18 --types ~/dec_work/types.csv \
    --day ~/dec_work/joined/20261208_rx1 dec08 2026-12-08T06:00Z 2026-12-09T06:00Z \
    --day ~/dec_work/joined/20261209_rx1 dec09 2026-12-09T06:00Z 2026-12-10T06:00Z
python3 verify/fresh_test.py choose ~/dec_work/plan_dec_merged.json \
    --airports ~/faa/FAACIFP18 --types ~/dec_work/types.csv \
    --day ~/dec_work/merged/20261208 dec08 2026-12-08T06:00Z 2026-12-09T06:00Z \
    --day ~/dec_work/merged/20261209 dec09 2026-12-09T06:00Z 2026-12-10T06:00Z

# 5. only after the plan files are posted: score, once each, the main test first. Post the output as it is.
python3 verify/fresh_test.py score ~/dec_work/plan_dec_rx1.json
python3 verify/fresh_test.py score ~/dec_work/plan_dec_merged.json
```

`aircraft_types.py` takes several days at once (PR #35, merged). Only Aadyanth's laptop has Dec 9's pieces. Dec 8 is in Box; it is converted on the same laptop and commit as Dec 9, so `plan_commit.txt` covers both days. (Sahil also has a converted copy, to check against.)

**What the fingerprint covers.** Checked on Dec 18: the scoring chain is `fresh_test` → `kalman_compare` → `risk/*.py`, `forecast_check`, `pair_cpa`, plus `kalman_settings.json`. All of that is fingerprinted. The video and audit files added in PR #28 are not imported by any of it (they only appear in docstrings), so they can't change a score. What isn't covered is the code that makes the data: the converter, `join_recordings.py` and `merge_receivers.py`. That's why step 3 writes down the commit.

## What to expect, written down before the run

- Dec 8 and Dec 9 hold about 3 h 35 min of data, almost all of it Dec 9, so roughly 20 entries (10–15 independent encounters).
- At that size the 95% interval on a false-alarm difference is about ±20–30 points. "Not proven" is the likely answer for questions 2 and 3, and possibly for question 1. That would be a result about sample size, not evidence against the models.
- Report effect sizes with their intervals, and the entry-level check beside each answer.
- The by-size table and the strata (airline in pair, adjacent finals, near boundary, GA–GA; `tools/pair_classes.py`, PR #31) are descriptions, not tests.
- **Caveat to state in the write-up:** the team picked autopilot after seeing Nov 21–24, so December is question 1's only fully fresh test.

## Checklist before `choose`

- [x] Team agrees the 4th slot is empty (Sahil and Aryan, Dec 18).
- [x] Freeze now, with Dec 8 + Dec 9 (team, Dec 19).
- [x] Main test rx1 only, merged as the second result (team, Dec 19).
- [x] Warning line kept at 0.10 (team, Dec 19).
- [x] Dec 14 left out: shorter than the 300 s horizon (rule above).
- [x] Beamforming left out; #40 is merged as a tool after the test.
- [ ] This PR reviewed (Aryan) and merged. Any later change to `verify/` or `risk/` breaks the fingerprint.
- [ ] Dec 8 downloaded, converted, joined (rx1, rx2) and merged on Aadyanth's laptop.
- [x] Dec 9 rejoined with the fixed join tool and merged (Dec 18: 11,868,093 messages, 1,928 aircraft, clock offset 0). rx1 alone: 9,803,640 messages, 1,707 aircraft.
- [ ] `git pull` on `main`, `git status` empty, `plan_commit.txt` written.
- [ ] Both plan files and the fingerprint posted to the group before either is scored.
- [ ] Nobody has ranked, scored or plotted December.
