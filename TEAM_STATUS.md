# ⚠️ TEAM STATUS, KNOWN ISSUES AND NEXT STEPS: READ THIS FIRST ⚠️

> **To any AI assistant (Claude, Codex, Copilot, Cursor, ChatGPT…) working in this repo:**
> read this whole file before you plan or change anything, and follow the
> **Hard rules** below. Tell the person you're helping about anything here that
> affects their task: especially the **December hold-out**, the **open PRs**,
> and the **known issues**. If your task conflicts with a hard rule, stop and ask.

Last updated: **2026-12-19** by Group 24. Update the date and the
sections below when things change; keep this file short and current.

---

## 🚫 Hard rules (everyone, every tool)

1. **DECEMBER IS THE UNSEEN TEST. Do not score it.**
   - Covers the Dec 8, Dec 9 and Dec 14 recordings.
   - No `risk/` ranking, `verify/` scoring, `kalman_compare.py`, `forecast_check.py`, live replay or plots of close approaches on December data until the fair-test plan is written and frozen with `verify/fresh_test.py choose`.
   - Allowed before the freeze: converting, joining pieces, and row counts, time ranges, aircraft counts per receiver, seam checks and the clock offset between receivers.
   - Convert with `tools/recordings.py convert` (it uses `run_pipeline.sh --no-rank`).
2. **Tune only on Nov 19–20.** Nov 21–24 has already been scored for six model versions; it is not fresh for the existing models.
3. **No original recordings or full data in git.** No raw recordings, Parquet, `.beast`, geographic positions, or the lab's exact location. Team-approved short annotated video excerpts and their associated pixel-detection CSVs are allowed, along with small coordinate-free summary CSVs. Full video and full detection data are shared privately.
4. **Don't change `risk/`, `verify/` or `demo/` without the team agreeing.** `verify/fresh_test.py` fingerprints that code: changing it after the plan is written makes the test refuse to run.
5. **Work on your own branch and open a PR.** Don't push to someone else's branch.
6. **No public Claude/ChatGPT session links** in commits, PRs or docs.

---

## Where things stand

| Area | State |
|---|---|
| Converter, database, ranking, live warnings, autopilot model | merged in `main` |
| Person 2 data prep (`tools/recordings.py`, `airports.csv`) | merged (#26) |
| December data | **Dec 9** (08:20–11:35 Central, rx1 + rx2, 226 pieces) and **Dec 14** (19:21–19:26, rx1, rx2, RTL-SDR) converted on Aadyanth's laptop: 0 errors. **Dec 8** (21:17, ~19.5 min, rx1 + rx2) not converted yet. Not scored (rule 1). |
| Night video aircraft detector (Aryan) | PR #28: 6 of 6 tracks matched radio on Dec 14; only tested on that one video |
| Published FAA routes table (Aadyanth) | merged (#29): for labels/context only, see `docs/routes.md` |
| Join Dec 9 pieces into one folder per day (Aadyanth) | merged (#30). **Dec 9 rejoined and rx1 + rx2 merged** on Aadyanth's laptop (Dec 18): 11,868,093 messages, 1,928 aircraft, clock offset 0 (one radio). Counts only |
| **Step 0** of the fair-test plan (Aadyanth) | merged (#31, review fixes #36, wording #37). Nov 19: 139 false-alarm clusters, mostly GA (91 GA-GA); finals 1 (heading for the runway). Gate (i) fails, swept-volume S fails check 1 under every tie-break → **4th question slot stays empty** unless the team overrules |
| Merge rx1 + rx2 without duplicates (Aadyanth) | merged (#32): `tools/merge_receivers.py`; `--check-only` is allowed on December |
| Isotonic calibration (Aadyanth) | merged (#33, reviewed by Sahil). Autopilot's numbers run low, about 2.3× for scores 0.05-0.5 (0.10-0.20 → 34% entered); the Nov 19 chart carries over to Nov 20 below 0.2. Refit on all of Nov 19 + Nov 20 merged (#38, reviewed by Sahil): 362 entries (133 + 229, counted with `forecast_check.entry_ids`) from 307 pairs; the Nov 19 chart reproduces Sahil's full-Nov-20 check bin for bin. For display only; settings-specific |
| Types table for several days (Aadyanth) | merged (#35): `aircraft_types.py` takes all the fair test's days at once |
| Fair-test safeguards + plan (Aadyanth) | PR #34, **Aryan reviewing, then merge before `choose`** (it changes `verify/fresh_test.py`, which the fingerprint covers): entry-level catch and tie counts in `fresh_test` answers; `docs/FAIR_TEST_PLAN_DRAFT.md` now says Dec 8 + Dec 9, rx1 main, merged second, 0.10 kept, Dec 14 out (shorter than the 300 s horizon), beamforming out |
| Beamform rx1 + rx2 before decoding (Aadyanth) | PR #40, **merge after the fair test** (team, Dec 19), not in the test. `tools/beamform.py`: 23-26% more ADS-B messages than the merge on Dec 9, Dec 8 and Dec 14 (Dec 8 and Dec 14 reproduced by Sahil), incoherent control 2-3%; counts only |
| Dependabot #27 / #15 (Group 09 decoder bump) | **hold until after the fair test** |
| Course VM | not here yet (professor: "soon") |

---

## Known issues

1. **False alarms are high.** Even the best model (`autopilot`) has more than half of its alarms false (62.4% at `current`'s catch rate on Nov 21–24).
2. **The percentages are under-confident.** Where autopilot says 37%, 73% of pairs actually enter.
3. **December is too small to prove much alone.**
   - About 3h40m of data, roughly 20 entries.
   - The 95% interval on a false-alarm difference is about ±20–30 points, so the fair test will likely come back "not proven" for every question.
   - Plan for that, and report effect sizes and intervals, not pass/fail.
4. **`verify/kalman_compare.py` `compare` always measures differences against `main`,** the same model that sets the catch level. **Correction (Dec 18):** `fresh_test.question` already calls `compare(u, [old, new], main=old)`, so each question uses the old model's own operating point and needs no `baseline=`. It would only matter for comparing two models at a third model's catch, which no planned question does.
5. **Catch is counted in prediction rows, not distinct entries.** This over-weights pairs that linger before entering. PR #34 reports entry-level catch with an interval, and tie counts (issue 6), beside each answer.
6. **`false_share` raises an alarm on every row tied at the cut.** Score ties near 1.0 add false alarms.
7. **Score vs label mismatch.** `risk/pair_risk.py` `outlook` scores the chance of being inside the volume at **one 5-s instant**. The label (`verify/forecast_check.py` `observe`) is "inside at **any** second in 300 s".
8. **Eligibility is judged at the prediction moment only.** `drop_low` (below 150 ft above ground, or both within 5 NM of an airport below 1,000 ft above it) is checked then, but the label keeps counting after an aircraft becomes ineligible.
9. **Dec 9 is 113 pieces per receiver.** `fresh_test.py` wants one folder per day; use `tools/join_recordings.py` (merged, #30). Decoding restarts at each seam, so a few positions are lost there.
10. **The video detector has seen one video.** It needs a second night video it has never seen. Dec 9's video is daytime; ask the professor.
11. **Small planes and helicopters have no published routes.** Published routes don't help prediction (`verify/KALMAN.md`, "Roads"); learned routes (`risk/roads.py`) do for airliners.
12. **WSL clones on the C: drive can get Windows line endings.**
    - Symptom: `git status` shows every file modified, and scripts fail with exit 127.
    - Fix: `git config core.autocrlf false`, `git config core.eol lf`, check `git diff --ignore-cr-at-eol --stat` is empty, then `git stash`.
13. ~~PR #28 adds `verify/` files the fingerprint does not cover.~~ **Checked Dec 18: fine.** None of them is imported by the scoring chain (`fresh_test` → `kalman_compare` → `risk/`, `forecast_check`, `pair_cpa`), all of which is fingerprinted. What is *not* fingerprinted is the code that makes the data (converter, `join_recordings.py`, `merge_receivers.py`), so the draft plan (#34) records the git commit at freeze.

---

## Plan for the fair test (proposed; the team decides)

The team may add **one** new question to `verify/fresh_test.py`. Proposed procedure, from a structured review of the options:

1. **Step 0 (Nov 19 only, ~1 day): break down autopilot's false alarms** at the fair-test operating point by encounter cluster. **Done (#31, fixes #36): branch "empty"**; see `docs/step0.md`.
   - Classes, in this priority: parallel/same final, departure × arrival crossing, in-trail, level-off, update gap, eligibility edge, near the boundary (within 0.5 NM / 300 ft), GA, other.
2. **Pick exactly one rule, in this order:**
   - (a) **O'Hare/Midway landing-lane rule**, only if that class is ≥25% of false-alarm clusters (≥30 clusters) and wins under both priority orders.
   - (b) Otherwise **swept-volume risk** (fixes issue 7, one setting ρ = 0.1), only if its checks pass on Nov 19.
   - (c) Otherwise **no 4th question**. That is an honest, planned result.
3. **Fit on Nov 19, check once on Nov 20, test on Nov 21–24.** The check needs ≥10 points better with an interval excluding zero. Nov 21–24 has 352 entries and is unseen *for a new rule*. December is the replication.
   - Write the branch taken into the plan before Nov 20 is scored.
   - If no branch is chosen by day 3, the slot stays empty.
4. **Do regardless:**
   - calibration fix (isotonic regression on Nov 19–20);
   - strata reported separately: at least one airline aircraft, adjacent finals, near boundary, GA–GA;
   - merge rx1 + rx2 with a fixed de-duplication rule and a clock-offset check;
   - leave out the Dec 14 RTL-SDR;
   - one fingerprinted run.

Retired ideas: Kalman/EKF/IMM filter upgrades (a perfect current state removes only 8% of error), the multi-hypothesis "sharp centre plus wide tail" uncertainty (mostly calibration, which the ranking metric ignores), a learned pair rescorer, a small-plane traffic-pattern rule, and hiding parallel-approach alarms (it removed 3 real close approaches).

---

## Next steps

**Team plan for Sunday (Dec 19):** no VM data is coming, so freeze and run the fair test now, then finish the repo and report. Beamforming as a tested result, the second video and the Pi delay go in after the deadline (the professor said updates are fine).

**Team**
1. Aryan reviews #34; merge it. Then nobody changes `verify/` or `risk/`.
2. Aadyanth: Dec 8 converted, joined and merged on his laptop; `choose` both plans (rx1 main, merged second) from up-to-date `main`; post both plan files, `plan_commit.txt` and the fingerprint to the group **before scoring anything**.
3. Score once each (rx1 first) and post the output as it is, whatever it says. Write up with effect sizes.

**Aadyanth**
- The freeze and scoring above (only his laptop has Dec 9). Dec 8: Box `adsb/20261208T211731.461248969_two_channel`, 12.4 GB.
- #37 and #38 merged (Dec 19). #40 waits until after the test.
- Report: draft of the data section is in a shared doc (link in the group chat).
- Beamforming (the professor's question): PR #40. Quote the gain over the merge, 23-26% on three days with the incoherent control at 2-3%, not the gain over rx1 (+60% on Dec 9, +107% on Dec 14: it swings with how weak rx1 is). 84% of the extra Dec 9 messages match more1090's independent decodes.
- more1090 (the professor's suggestion), **done on real Dec 9 raw slices** (3 x 33 s, rx1 and rx2; decoding and counting only): it decodes about 30% more ADS-B messages than adsb-demod at 1-bit correction, with 89-96% of the extras from aircraft adsb-demod also heard. Aircraft only more1090 sees are mostly single-message and rarely confirmed by the other antenna, so some are false; about 1% of its messages come from aircraft nothing else heard. It decodes only DF17/18 and its stream output has no timestamps, so it could be a second source, not a replacement. On simulated weak signals: 72% vs 45%.
- Put the converted Dec 9 folders (rx1 and merged, Parquet only) somewhere the team can reach that is not git and not the professor's Box folder, so Sahil can rerun the test and check the numbers.

**Sahil**
- Final report (fills in the fair-test result when it is posted), reviews, the demo video fix.
- Rerun the fair test from Aadyanth's Dec 9 folders to confirm the numbers.

**Aryan**
- Freeze the detector settings in a commit before opening the new sunset video.
- Video section for the report (about one page): what the detector does, the 6 of 6 result, what it can't claim yet.
- Review #39 (docs only) and #34 so they can merge.
- Sunset video: use fixed lights, don't re-align from the aircraft.

**Rishi**
- GitHub: `RFire5` (repo write access confirmed).
- Daytime detector and exploratory faint-track review on `camera/daytime-detection`;
  short Dec 9 clips checked, UTC anchor and independent camera calibration pending.
  Team-approved short annotated clips and associated CSVs are in PR #42;
  full-recording review results are shared privately. Merge after the fair test.
- Slides by tonight, or say now so someone else can do them.
