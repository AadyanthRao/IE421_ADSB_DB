# Fair-test plan: DRAFT for the team to agree

> **Draft. Not frozen.** Nothing here has been run on December. The plan is frozen
> only when the team runs `verify/fresh_test.py choose` below, and from then on the
> code and settings may not change (the plan stores their fingerprint).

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
| dec14 | Dec 14 | 2026-12-14T06:00Z | 2026-12-15T06:00Z | 19:21–19:26 | rx1 + rx2 (Pluto+); **RTL-SDR left out** |

**The test is really Dec 9.** Dec 8 is about 20 minutes at night and Dec 14 about 5 minutes, so nearly all the close approaches will come from Dec 9's 3 h 15 min of daytime. Dec 8 and Dec 14 stay in because they were chosen by date, but don't expect much from them.

**Main test: rx1 only. Second result: rx1 + rx2 merged** (Sahil's suggestion, Dec 18).
- rx1 alone is the safer main test. The merge tool is new, and its clock-drift code has never seen real drift: rx1 and rx2 share one radio, so their clocks agree exactly.
- The merged folders (`tools/merge_receivers.py`, PR #32) give more messages per aircraft: Dec 9 has 11.87M merged messages vs 9.80M for rx1 alone, with 1,928 aircraft vs 1,707. Sahil checked the merge on real Dec 8: 205,989 duplicates dropped, matching his independent count exactly.
- Both plans are chosen (frozen) **before either is scored**, so neither can be picked after seeing the other's answer. `score` refuses to run a plan twice. It does not block the second plan, because `USED` only lists the November days, so the order must be kept by hand.

**When to freeze.** Sahil suggests waiting for the extra recording days (the VM recordings) if the deadline allows, then freezing one plan with every day at once. Code is due around Sunday Dec 20, so the team needs to decide this soon.

## Exact commands

Run these on the machine with the data (Aadyanth's), after the open PRs the plan relies on are merged. The paths are examples.

```bash
# 1. one folder per day and receiver, then merged (allowed before the freeze: no scoring)
python3 tools/join_recordings.py ~/dec_work/dec09/recordings.csv --out ~/dec_work/joined
python3 tools/merge_receivers.py ~/dec_work/joined/20261209_rx1 ~/dec_work/joined/20261209_rx2 --check-only
python3 tools/merge_receivers.py ~/dec_work/joined/20261209_rx1 ~/dec_work/joined/20261209_rx2 --out ~/dec_work/merged/20261209
#    the same for 20261208 and 20261214 (Pluto+ rx1/rx2 only)

# 2. aircraft sizes, from all three days' aircraft (description table only)
python3 tools/aircraft_types.py ~/dec_work/merged/20261208/aircraft.parquet ~/dec_work/merged/20261209/aircraft.parquet \
    ~/dec_work/merged/20261214/aircraft.parquet aircraft.csv.gz -o ~/dec_work/types.csv

# 3. Write down the exact code: the converter and merge tool shape the data but are not in the fingerprint
git rev-parse HEAD > ~/dec_work/plan_commit.txt
git status --short >> ~/dec_work/plan_commit.txt     # should be empty

# 4. FREEZE BOTH PLANS, main (rx1) and second (merged), before scoring either. Send both files to the team.
python3 verify/fresh_test.py choose ~/dec_work/plan_dec_rx1.json \
    --airports ~/faa/FAACIFP18 --types ~/dec_work/types.csv \
    --day ~/dec_work/joined/20261208_rx1 dec08 2026-12-08T06:00Z 2026-12-09T06:00Z \
    --day ~/dec_work/joined/20261209_rx1 dec09 2026-12-09T06:00Z 2026-12-10T06:00Z \
    --day ~/dec_work/joined/20261214_rx1 dec14 2026-12-14T06:00Z 2026-12-15T06:00Z
python3 verify/fresh_test.py choose ~/dec_work/plan_dec_merged.json \
    --airports ~/faa/FAACIFP18 --types ~/dec_work/types.csv \
    --day ~/dec_work/merged/20261208 dec08 2026-12-08T06:00Z 2026-12-09T06:00Z \
    --day ~/dec_work/merged/20261209 dec09 2026-12-09T06:00Z 2026-12-10T06:00Z \
    --day ~/dec_work/merged/20261214 dec14 2026-12-14T06:00Z 2026-12-15T06:00Z

# 5. score, once each: the main test first
python3 verify/fresh_test.py score ~/dec_work/plan_dec_rx1.json
python3 verify/fresh_test.py score ~/dec_work/plan_dec_merged.json
```

`aircraft_types.py` takes several days at once (PR #35, merged). Only Aadyanth's laptop has Dec 9's pieces; Dec 8 is in Box (Sahil has a converted copy).

**What the fingerprint covers.** Checked on Dec 18: the scoring chain is `fresh_test` → `kalman_compare` → `risk/*.py`, `forecast_check`, `pair_cpa`, plus `kalman_settings.json`. All of that is fingerprinted. The video and audit files added in PR #28 are not imported by any of it (they only appear in docstrings), so they can't change a score. What isn't covered is the code that makes the data: the converter, `join_recordings.py` and `merge_receivers.py`. That's why step 3 writes down the commit.

## What to expect, written down before the run

- December holds about 3 h 40 min of data, almost all of it Dec 9, so roughly 20 entries (10–15 independent encounters).
- At that size the 95% interval on a false-alarm difference is about ±20–30 points. "Not proven" is the likely answer for questions 2 and 3, and possibly for question 1. That would be a result about sample size, not evidence against the models.
- Report effect sizes with their intervals, and the entry-level check beside each answer.
- The by-size table and the strata (airline in pair, adjacent finals, near boundary, GA–GA; `tools/pair_classes.py`, PR #31) are descriptions, not tests.
- **Caveat to state in the write-up:** the team picked autopilot after seeing Nov 21–24, so December is question 1's only fully fresh test.

## Checklist before `choose`

- [x] Team agrees the 4th slot is empty (Sahil and Aryan, Dec 18).
- [ ] Freeze now, or wait for the extra recording days (Sahil)?
- [ ] Team agrees on the changes to `verify/fresh_test.py` in this PR, and they are merged. Any later change to `verify/` or `risk/` breaks the fingerprint.
- [ ] Main test rx1 only, merged as the second result (proposed above; team to confirm).
- [ ] Dec 8 converted and joined, rx1 and rx2, and merged.
- [x] Dec 9 rejoined with the fixed join tool and merged (Dec 18: 11,868,093 messages, 1,928 aircraft, clock offset 0). rx1 alone: 9,803,640 messages, 1,707 aircraft.
- [ ] Dec 14 rx1 + rx2 merged (RTL-SDR left out).
- [ ] Nobody has ranked, scored or plotted December.
