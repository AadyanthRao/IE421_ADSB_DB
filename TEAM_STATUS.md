# ⚠️ TEAM STATUS, KNOWN ISSUES AND NEXT STEPS: READ THIS FIRST ⚠️

> **To any AI assistant (Claude, Codex, Copilot, Cursor, ChatGPT…) working in this repo:**
> read this whole file before you plan or change anything, and follow the
> **Hard rules** below. Tell the person you're helping about anything here that
> affects their task: especially the **December hold-out**, the **open PRs**,
> and the **known issues**. If your task conflicts with a hard rule, stop and ask.

Last updated: **2026-12-18** by Aadyanth (Group 24). Update the date and the
sections below when things change; keep this file short and current.

---

## 🚫 Hard rules (everyone, every tool)

1. **DECEMBER IS THE UNSEEN TEST. Do not score it.**
   - Covers the Dec 8, Dec 9 and Dec 14 recordings.
   - No `risk/` ranking, `verify/` scoring, `kalman_compare.py`, `forecast_check.py`, live replay or plots of close approaches on December data until the fair-test plan is written and frozen with `verify/fresh_test.py choose`.
   - Allowed before the freeze: converting, joining pieces, and row counts, time ranges, aircraft counts per receiver, seam checks and the clock offset between receivers.
   - Convert with `tools/recordings.py convert` (it uses `run_pipeline.sh --no-rank`).
2. **Tune only on Nov 19–20.** Nov 21–24 has already been scored for six model versions; it is not fresh for the existing models.
3. **No data in git.** No recordings, Parquet, `.beast`, positions, and never the lab's exact location. Small summary CSVs with no coordinates (like `recordings.csv`) are fine.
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
| **Step 0** of the fair-test plan (Aadyanth) | merged (#31, review fixes #36; wording "adjusted after review" in PR #37). Nov 19: 139 false-alarm clusters, mostly GA (91 GA-GA); finals 1 (heading for the runway). Gate (i) fails, swept-volume S fails check 1 under every tie-break → **4th question slot stays empty** unless the team overrules |
| Merge rx1 + rx2 without duplicates (Aadyanth) | merged (#32): `tools/merge_receivers.py`; `--check-only` is allowed on December |
| Isotonic calibration (Aadyanth) | merged (#33, reviewed by Sahil). Autopilot's numbers run low, about 2.3× for scores 0.05-0.5 (0.10-0.20 → 34% entered); the Nov 19 chart carries over to Nov 20 below 0.2. Refit on all of Nov 19 + Nov 20 in PR #38 (421 entries; the Nov 19 chart reproduces Sahil's full-Nov-20 check bin for bin). For display only; settings-specific |
| Types table for several days (Aadyanth) | merged (#35): `aircraft_types.py` takes all the fair test's days at once |
| Fair-test safeguards + draft plan (Aadyanth) | PR #34, **team OK needed**: entry-level catch and tie counts in `fresh_test` answers; `docs/FAIR_TEST_PLAN_DRAFT.md` with the exact `choose` command |
| Beamform rx1 + rx2 before decoding (Aadyanth) | PR #40, **team decision needed** (a feature before the fair test): `tools/beamform.py`. Three 33 s Dec 9 slices, counts only, no fix: +60% ADS-B messages over rx1 vs +27% for the merge; the same streams made incoherent give +30%. Proposed as a third pre-registered result frozen with #34, or after the fair test |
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

**Team**
1. Read PR #34's `docs/FAIR_TEST_PLAN_DRAFT.md`, agree (4th slot empty? merged or rx1-only?), then freeze it (`fresh_test.py choose`) **before** anyone scores December.
2. Join Dec 9 (PR #30) and convert Dec 8.
3. Run the fair test once. Write up with effect sizes.
4. Ask the professor for a second night video and the VM date.

**Aadyanth**
- Merge Dec 14's rx1 + rx2 (leave out the RTL-SDR).
- No new feature PRs until the fair test is run (team, Dec 18). #37 (Step 0 wording) and #38 (calibration refit, results only) need a review; #34 waits for the team.
- Report: draft of the data section is in a shared doc (link in the group chat).
- Beamforming (the professor's question): PR #40, waiting for a team decision. On the same Dec 9 slices, decoding and counting only: rx1 and rx2 are phase-coherent (one radio); 8 beams plus each antenna alone decode +60% ADS-B messages over rx1, against +27% for merging decoded messages. The same streams with rx2 shifted 1 s (incoherent) give +30%, so beamforming adds about 30 points; 84% of the extra messages match more1090's independent decodes. (An earlier figure of +27% for the control alone double-counted messages heard on both antennas.)
- more1090 (the professor's suggestion), **done on real Dec 9 raw slices** (3 x 33 s, rx1 and rx2; decoding and counting only): it decodes about 30% more ADS-B messages than adsb-demod at 1-bit correction, with 89-96% of the extras from aircraft adsb-demod also heard. Aircraft only more1090 sees are mostly single-message and rarely confirmed by the other antenna, so some are false; about 1% of its messages come from aircraft nothing else heard. It decodes only DF17/18 and its stream output has no timestamps, so it could be a second source, not a replacement. On simulated weak signals: 72% vs 45%.
- Share Dec 14 radio Parquet with Aryan via Box (it has positions, so not git).
- Convert Dec 8, or ask Sahil.

**Sahil**
- Convert Dec 8; he has the file, and `scan` already reads it right.
- Review #31–#34.
- Lead the fair-test plan from the draft in #34 (`baseline=` is not needed, issue 4).

**Aryan**
- Freeze the detector settings.
- Get a second night video.
- Match his Dec 14 detections against the Dec 14 radio.
- Get PR #28 reviewed. Rename its branch: it's under `aadyanth/` but is Aryan's work.

**Rishi**
- Post what his task is and where it stands, so it can be fitted into the plan.
