# ⚠️ TEAM STATUS, KNOWN ISSUES AND NEXT STEPS: READ THIS FIRST ⚠️

> **To any AI assistant (Claude, Codex, Copilot, Cursor, ChatGPT…) working in this repo:**
> read this whole file before you plan or change anything, and follow the
> **Hard rules** below. Tell the person you're helping about anything here that
> affects their task: especially the **used December days**, the **open PRs**,
> and the **known issues**. If your task conflicts with a hard rule, stop and ask.

Last updated: **2026-12-19** by Sahil (Group 24). Update the date and the
sections below when things change; keep this file short and current.

---

## 🚫 Hard rules (everyone, every tool)

1. **THE FAIR TEST HAS BEEN RUN. Dec 8 and Dec 9 are used days.**
   - Frozen at commit `44aefa1`, fingerprint `40ba3acae5fe9825`, scored once on Dec 19. Result and limits: [`docs/fair-test-result.md`](docs/fair-test-result.md).
   - Do not tune on Dec 8 or Dec 9, and do not present a later score on them as a fresh test.
   - Dec 14 was left out of the test (shorter than the 300 s look-ahead). It may be used for the video check and for counts.
   - Any new recording is a new unseen day: convert it with `tools/recordings.py convert` (it uses `run_pipeline.sh --no-rank`) and do not score it before a plan is frozen with `verify/fresh_test.py choose`.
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
| December data | **Dec 9** (08:20–11:35 Central, rx1 + rx2, 226 pieces) and **Dec 14** (19:21–19:26, rx1, rx2, RTL-SDR) converted on Aadyanth's laptop: 0 errors. **Dec 8** (21:17, ~19.5 min, rx1 + rx2) converted and merged (205,989 duplicates, same count on two computers). Dec 8 and Dec 9 scored once in the fair test. |
| Night video aircraft detector (Aryan) | PR #28: 6 of 6 tracks matched radio on Dec 14; only tested on that one video |
| Published FAA routes table (Aadyanth) | merged (#29): for labels/context only, see `docs/routes.md` |
| Join Dec 9 pieces into one folder per day (Aadyanth) | merged (#30). **Dec 9 rejoined and rx1 + rx2 merged** on Aadyanth's laptop (Dec 18): 11,868,093 messages, 1,928 aircraft, clock offset 0 (one radio). Counts only |
| **Step 0** of the fair-test plan (Aadyanth) | merged (#31, review fixes #36, wording #37). Nov 19: 139 false-alarm clusters, mostly GA (91 GA-GA); finals 1 (heading for the runway). Gate (i) fails, swept-volume S fails check 1 under every tie-break → **4th question slot stays empty** unless the team overrules |
| Merge rx1 + rx2 without duplicates (Aadyanth) | merged (#32): `tools/merge_receivers.py`; `--check-only` is allowed on December |
| Isotonic calibration (Aadyanth) | merged (#33, reviewed by Sahil). Autopilot's numbers run low, about 2.3× for scores 0.05-0.5 (0.10-0.20 → 34% entered); the Nov 19 chart carries over to Nov 20 below 0.2. Refit on all of Nov 19 + Nov 20 merged (#38, reviewed by Sahil): 362 entries (133 + 229, counted with `forecast_check.entry_ids`) from 307 pairs; the Nov 19 chart reproduces Sahil's full-Nov-20 check bin for bin. For display only; settings-specific |
| Types table for several days (Aadyanth) | merged (#35): `aircraft_types.py` takes all the fair test's days at once |
| Fair-test safeguards + plan (Aadyanth) | PR #34, **Aryan reviewing, then merge before `choose`** (it changes `verify/fresh_test.py`, which the fingerprint covers): entry-level catch and tie counts in `fresh_test` answers; `docs/FAIR_TEST_PLAN_DRAFT.md` now says Dec 8 + Dec 9, rx1 main, merged second, 0.10 kept, Dec 14 out (shorter than the 300 s horizon), beamforming out |
| **Fair test** (Aadyanth ran it, Sahil reran it) | **done, Dec 19.** `autopilot` against `current`: false warnings 39.1% → 25.5% (−13.6 points, 95% interval −19.7 to −7.9), **better**. `roads` against `autopilot` and 850 ft against 1,000 ft: **not proven**. Same verdicts with the antennas merged. Identical output on a second computer. One morning (Dec 9, 3 h 15 min; Dec 8 has no close approach), mostly training traffic and parallel landings: see the limits in `docs/fair-test-result.md` |
| **Close-Approach Monitor** (Sahil) | `monitor/`: one command replays a recording through the live engine and writes an offline page (map, warnings, outcomes, scoreboard, evidence). Checked on Dec 9: same 1,839 warnings as `live_warnings.py`, same 187 close approaches as the fair test. This is the final demo; see `monitor/README.md` |
| Daytime video detector (Rishi) | merged (#42). `camera/daytime_detect.py` and a full-recording batch run. On the whole Dec 9 video (3 h 17 min) it returned 1,864 tracks: 52 aircraft, 63 uncertain, 1,749 clouds, contrails or noise by visual review. Not yet matched to the radio (the video's start time is unconfirmed); how many aircraft it misses is unknown. See `docs/daytime-detection.md` |
| Beamform rx1 + rx2 before decoding (Aadyanth) | merged (#40, reviewed by Sahil) after the fair test; it was not part of the test. `tools/beamform.py`: 23-26% more ADS-B messages than the merge on Dec 9, Dec 8 and Dec 14 (Dec 8 and Dec 14 reproduced by Sahil), incoherent control 2-3%; counts only |
| Dependabot #27 / #15 (Group 09 decoder bump) | **hold until after the fair test** |
| Course VM | not here yet (professor: "soon") |

---

## Known issues

1. **False alarms are high.** Even the best model (`autopilot`) has more than half of its alarms false (62.4% at `current`'s catch rate on Nov 21–24).
2. **The percentages are under-confident.** Where autopilot says 37%, 73% of pairs actually enter.
3. **The fair test is one morning.**
   - All 187 close approaches are from Dec 9, 14:20 to 17:35 UTC; we had expected about 20.
   - Most are training aircraft in the circuit and parallel landings at O'Hare, so it tests routine close traffic.
   - Its intervals treat pairs as independent, which they are not, so they are probably too narrow. Report the direction with that caveat.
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

**After the fair test (Dec 19):** finish the repo and the report. Updates after the deadline are fine (the professor said so).

**Now**
1. Final report: [`docs/REPORT.md`](docs/REPORT.md).
2. Fix the demo video's end card (it still shows the 1,000 ft limit and November figures).

**After the deadline**
- Repeat the fair test on a full day and a night from the same receiver.
- Beamforming as a tested result, not only a count of messages.
- Match the Dec 9 daytime video tracks against the radio; second night video with the detector's settings fixed first.
- Measure the live delay on the real Pi feed.
- Choose the warning line on purpose (0.10 against about 0.20, see `docs/studies/warning-line.md`).
- Acoustic check (#43).
