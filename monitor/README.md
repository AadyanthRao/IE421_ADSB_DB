# Close-Approach Monitor

Replays a recording through the live warning engine and plays the result back
on one offline page: a map of the traffic, the warnings as they would have
appeared, what each pair then did, and a scoreboard counted from the run.

Nothing on the page is typed in. The warnings come from `risk/live_engine.py`,
driven exactly as `live/live_warnings.py` drives it. What happened afterwards
comes from the test harness's own functions in `verify/`.

## Run it

```bash
python3 monitor/build_replay.py PARQUET_DIR --airports FAACIFP18 --types types.csv -o OUT_DIR
open OUT_DIR/monitor.html
```

`PARQUET_DIR` is a converted recording (see `docs/user-guide.md`), `FAACIFP18`
is the FAA procedures file used for the airport rule, and `types.csv` comes from
`tools/aircraft_types.py`. A 3 h 15 min recording builds in about a minute and
gives a 6 MB file. Keep `OUT_DIR` outside the repository: it holds positions.

Options: `--from` / `--until` (ISO times) for part of a recording,
`--threshold` (default 0.10), `--vertical-ft` (default 850), `--title`.

## What the page shows

| Part | What it is |
|---|---|
| Map | Every aircraft heard at that moment, pointing where it is going, with its last 60 s. Amber: a warning is active for the pair. Red: the pair is within 1 NM and 850 ft now. |
| Warnings active now | One row per warned pair, highest chance first: the chance, the time to the predicted closest point, and the distance and height gap now. |
| Selected pair | The pair's chance, distance and height gap over the life of the warning, and how it turned out. |
| Scoreboard | Close approaches, how many were warned beforehand and how far ahead, and how the warned pairs turned out. "So far" follows the clock. |
| Timeline | Where warnings start (by how they turned out), how many are active, and where close approaches happen. |
| How well does this work? | The fair-test result, what the page cannot tell you, and the facts of this run. |

Keys: space plays and pauses, ← → step 5 s, `[` and `]` jump to the previous
and next warning.

## How to read it

- **Chance** is the engine's score read off the chart in
  `results/calibration_autopilot.json`, which was fitted on two November days.
  Above the highest score that chart covers, the page says "high (off the
  chart)" instead of a number.
- **Came close** means the pair was seen inside the volume within five minutes
  of a warned moment. **Did not come close** means it certainly was not.
- **Outcome not known** is common: for 480 of the 745 warned pairs on Dec 9.
  One aircraft stopped being received (often because it landed), or there was a
  gap in reception during which the pair could have been inside. It is the
  harness's own rule, and it is not counted as a hit or as a false warning.
- **Close does not mean unsafe.** The data cannot show whether any rule was
  broken. Training aircraft in the circuit and landings on parallel runways
  come within these limits routinely.
- **Close now** on the page means inside the limits at that moment. A pair that
  was already inside when both were first heard never "enters", so it has no
  close-approach event and is not in the scoreboard's count.

## Privacy

The replay file contains no radio address and no registration. An aircraft
with an airline-style call sign is shown by it; any other is shown by its type
only. The receiver's position is not written. The builder refuses to write a
file that would expose one, and `tests/test_monitor_replay.py` checks it.

## Checked on Dec 9, 2026 (14:20 to 17:35 UTC, first antenna)

- The warnings are the 1,839 that `live/live_warnings.py` writes for the same
  recording; the CSV written from the same run is byte-identical.
- The 187 close approaches from 152 pairs are the same events, to the second,
  as the fair test's (`docs/fair-test-result.md`).
- 176 of the 187 were warned beforehand, a median of 105 s ahead. The fair test
  reports 171: it compares two models at a matched level, while this is the
  live engine with its warning line at 0.10. The two are different measures.
- Each update of all pairs took 14 ms (median).

Dec 9 is a day the fair test has used. The monitor shows what the system does
on it; it is not a new test.

## Record a video

```bash
node --experimental-websocket monitor/record_video.mjs SHOTS.json OUT.mp4 --data OUT_DIR/replay.js
```

It opens the page in headless Chrome in capture mode, where each frame is a
pure function of the time, the selected pair and the view, and pipes the frames
to ffmpeg. `SHOTS.json` is described at the top of the script. Needs Google
Chrome, ffmpeg and Node 21 or later; nothing is downloaded.

## Files

| File | What it is |
|---|---|
| `build_replay.py` | Runs the engine over a recording and writes `replay.json` and `replay.js`. |
| `monitor.html` | The page. One file, no network. |
| `record_video.mjs` | Frame-exact video of the page. |
| `make_fixture.py` | A small made-up `replay.js` for working on the page without data. |
