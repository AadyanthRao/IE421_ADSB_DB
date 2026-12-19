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
`--threshold` (default 0.10), `--vertical-ft` (default 850), `--title`,
`--warnings-csv` (also write the warnings as `live/live_warnings.py` does; that
file holds addresses).

## What the page shows

| Part | What it is |
|---|---|
| Map | Every aircraft heard at that moment, pointing where it is going, with its last 60 s. Amber: a warning is active for the pair. Red: the pair was seen within 1 NM and 850 ft in the last 5 s. |
| Warnings active now | One row per warned pair, highest chance first: the chance, the time to the predicted closest point, and the engine's distance and height gap. |
| Selected pair | The pair's score, chance, distance and height gap over the run of warnings, and a status line that says only what is known at the time on the clock. |
| Scoreboard | Close approaches, how many were warned beforehand and how far ahead, and how the warned pairs turned out. "So far" follows the clock. |
| Timeline | Where warnings start (by how they turned out over the whole recording), how many are active, and where close approaches happen. |
| How well does this work? | The fair-test result, what the page cannot tell you, what the words mean, and the facts of this run. |
| Summary | A link to `summary.html` beside the page, with the same data file. |

Keys: space plays and pauses, ← → step 5 s, `[` and `]` jump to the previous
and next warning, Esc clears the selection.

### Links to a moment

`monitor.html?data=PATH/replay.js&t=4975&pair=140-225` opens at 4,975 s after
the start of the recording with that pair selected and centred. `pair` is two
aircraft indices in either order. The page selects the pair's warning that is
on at `t`; if none is, the one nearest in time. If the pair was never warned,
it centres on the two aircraft and rings them. `&w=495` selects warning 495
(and goes to its start if there is no `t`). Without `t`, `pair` picks the
pair's first warning. `window.monitor.link()` in the console gives the link for
what is on screen.

## How to read it

Everything the page says about a pair is a function of the time on the clock.

- **Chance** is the engine's score read off the chart in
  `results/calibration_autopilot.json`, which was fitted on two November days.
  Above the highest score that chart covers, the page says "high (off the
  chart)" instead of a number.
- **Seen** means the harness's observed track (`forecast_check.observed_track`):
  the reported positions, joined second by second between two reports no more
  than 10 s apart. Nothing is carried forward past the last report.
- **Close now** means the pair was seen inside 1 NM and 850 ft at some second
  of the 5 s up to the step on the clock. A step stands for those 5 s, as an
  aircraft's position on the map does. The seconds come from the close
  approaches and from every warning (`inside` in the file). The engine's own
  distance is never used for this: it is carried forward from each aircraft's
  last position, and the list says "estimated" when one of the two was not
  heard in those 5 s. A pair that was never warned and never "entered" (inside
  when both were first heard) is not marked.
- **Came close** means a warning began while the pair was outside, and the
  pair was then seen inside, no later than 300 s after the warning's last
  moment at or above the warning line. The page says so only from the second
  the pair was seen inside.
- **Already close when warned** means the pair was inside when the warning
  began, so the warning was not a forecast. It is its own state, not a hit and
  not a false warning. Either the pair was seen inside at the warning's first
  second, or it was not seen at that second, the engine's carried-forward
  positions put it inside, and it was inside when next seen (the page says
  which).
- **Did not come close** means it was certainly not inside in that time.
  **Outcome not known** means the data cannot say: the recording ended first,
  or one aircraft stopped being received (often because it landed), or there
  was a gap in reception during which the pair could have been inside. It is
  the harness's own rule, and it is not counted as a hit or as a false warning.
  The page says either of these only once it can be known: 300 s after the
  last warned moment, or at the end of the recording. Until then it says
  "Warning ended N s ago. Outcome not decided yet."
- **A pair** with several warnings counts once in the scoreboard: came close if
  any of its warnings did, else already close if any was, else not known if
  any is, else did not. In "So far" a pair is "not yet decided" until that can
  be said. The status line of a selected pair is about one run of its warnings
  (warnings no more than 120 s apart), by the same rules.
- **Warned beforehand**: a warning that began while the pair was outside
  started before the close approach and was on within 300 s before it. The lead
  is counted from the start of the earliest such warning, so a warning that
  stays on for a long time can give a lead above 300 s (8 of the 171 on Dec 9,
  the longest 356 s).
- **Close does not mean unsafe.** The data cannot show whether any rule was
  broken. Training aircraft in the circuit and landings on parallel runways
  come within these limits routinely.

## Privacy

The replay file contains no radio address and no registration, and not the
receiver's position. An aircraft is shown by its call sign only if all of
these hold:

- the call sign has the airline shape: three letters, then a digit, then up to
  four more letters or digits;
- it is not shaped like a US registration, is not a registration in
  `types.csv` (compared without dashes), and is not the aircraft's own address;
- its three letters begin the airline-shaped call signs of at least two
  different aircraft in the recording's aircraft table. An operator has several
  flights; a foreign registration that only looks like a flight number rarely
  shares its first three letters with another aircraft. Without `--types` this
  is the only guard against such a registration.

Every other aircraft is shown by its model or type code only, or as "Type not
known". The field `private` in the file means just that: shown by type, not by
call sign. It says nothing about who owns the aircraft, and an airliner whose
operator was heard only once has it too. Some business operators' call signs
repeat the digits of the registration; those that pass the rule above are
shown.

Before writing, the builder checks every aircraft row again and refuses to
write the file if a label that is a call sign fails the rule above; if a
label, type or model holds a word shaped like a US registration or equal to a
registration in `types.csv`; if a type code equals an address; or if any word
of a row equals that aircraft's own address or registration. A model name is
not compared with other aircraft's addresses ("767300" is both a model and a
possible address). `tests/test_monitor_replay.py` checks all of this.

## Checked on Dec 9, 2026 (14:20 to 17:35 UTC, first antenna)

- The warnings are the 1,839 that `live/live_warnings.py` writes for the same
  recording; the CSV written from the same run is byte-identical.
- The 187 close approaches from 152 pairs are the same events, to the second,
  as the fair test's (`docs/fair-test-result.md`).
- Of the 1,839 warnings, 353 came close, 112 began with the pair already close
  (84 seen, 28 estimated), 205 did not, and for 1,169 the outcome is not known.
- Of the 745 warned pairs, 143 came close, 21 were only ever warned when
  already close, 101 did not, and for 480 the outcome is not known. Every one
  of the 143 has a close-approach event.
- 171 of the 187 close approaches were warned beforehand, a median of 99 s
  ahead. Counting warnings that began with the pair already inside would give
  176 and 105 s; they are not counted. The fair test also reports 171 for this
  model, by a different measure (rows at a matched warning level), so the two
  are not the same count.
- 41 aircraft whose call sign has the airline shape are shown by type only,
  because no other aircraft shared its first three letters.
- At every 5 s step the page's lists, its close-now marks and every scoreboard
  cell were recounted from `replay.json` by separate code, and the status line
  of 364 warnings was checked at 5,655 moments: no differences.
- Each update of all pairs took 14 ms (median).

Dec 9 is a day the fair test has used. The monitor shows what the system does
on it; it is not a new test.

## Live: what the page does

`monitor/live_replay.py` writes the same file while a recording is still
growing, with `meta.live` true. The page then reads the file again every 5 s,
keeps the selection and the map view, and follows the newest moment until the
clock is moved back; "Back to live" (or the End key) follows again. The header
shows "LIVE · data to HH:MM:SS UTC · N s behind" from `meta.data_until_utc`
and `meta.behind_s`, and "No new data for N s" once the file has not changed
for 15 s. A file that is not whole is skipped, and the last whole one stays on
screen. A warning marked `unknown_why: "too_soon"` reads "Outcome not decided
yet" and its pair stays under "not yet decided".

## Record a video

```bash
node --experimental-websocket monitor/record_video.mjs SHOTS.json OUT.mp4 --data OUT_DIR/replay.js
```

It opens the page in headless Chrome in capture mode, where each frame is a
pure function of the time, the selected pair and the view, and pipes the frames
to ffmpeg. `SHOTS.json` is described at the top of the script. The transport in
the video shows the real speed of each moving shot, `(to - from) / seconds`,
worked out by the recorder ("533× real time"); a speed written in the shots
file is not used. Chrome, ffmpeg and the temporary profile are cleaned up
however the run ends, and a failure exits with a non-zero status. Needs Google
Chrome, ffmpeg and Node 21 or later; nothing is downloaded.

## Live: how to run it, and its limits

`live_replay.py` follows a running receiver chain instead of a finished
recording. It reads the folder that `live/pi_ingest.py` writes, feeds the same
engine, and rewrites the data file every few seconds; the page re-reads it and
shows "LIVE", the time of the newest data and how far behind it is.

```bash
python monitor/live_replay.py --follow OUT --airports FAACIFP18 -o OUT_DIR
```

Checked on 15 minutes of a Nov 19 recording played at real speed with 5 s
periods: its 44 warnings equal those of `live/live_warnings.py --follow` on the
same folder; the file was never read half-written in 96 reads; the picture was
a median 3.2 s behind the newest report when written (about 7 s when read).

Limits to know:

- The picture is always at least one period plus conversion time behind, and
  positions are lost at each period boundary (5 s periods keep about 65%).
- An outcome reads "not decided yet" until five minutes of later data exist.
- Only the last 30 minutes are kept. A warning that began before that leaves
  the file, and a close approach early in the window can show as not warned
  because its warning is older than the window.
- It has not been run for many hours at real speed, and not against the lab's
  receiver.

## Files

| File | What it is |
|---|---|
| `build_replay.py` | Runs the engine over a recording and writes `replay.json` and `replay.js`. |
| `monitor.html` | The page. One file, no network. |
| `summary.html` | The whole recording on one page, from the same data file. |
| `live_replay.py` | Keeps the same data file up to date from a running receiver (see its docstring). |
| `record_video.mjs` | Frame-exact video of the page. |
| `make_fixture.py` | A small made-up `replay.js` for working on the page without data. |
