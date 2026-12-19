# How late are the live warnings?

[live-full-day.md](live-full-day.md) showed that the computing is fast (about 10 ms
for all pairs). It left open how long a message takes to become a warning in the
chain as built: feed, `live/pi_ingest.py`, conversion, `live/live_warnings.py --follow`.

**Answer: about one period plus half a second.** The delay is set by how the data
is handed over, not by the computing. Short periods give a short delay but lose
positions.

## How it was measured

- A small server sent 15 minutes of the Nov 19 recording over a local network
  connection at the speed it was recorded, standing in for the Pi's Beast port.
- Four copies of `pi_ingest.py` read it at once, with periods of 2, 5, 10 and 30 s,
  each followed by `live_warnings.py --follow`.
- `pi_ingest.py` sets the data clock from the computer's clock, so the delay of a
  warning is the time it was printed minus the time of the data it belongs to.
- Reference: the same bytes converted in one piece and replayed.

## Result

| Period | Delay, median | Delay, worst | Positions located | Pairs warned (of 25) |
|---|---|---|---|---|
| 2 s | 2.3 s | 3.1 s | 18,235 (38%) | 22 |
| 5 s | 5.6 s | 6.1 s | 31,551 (65%) | 22 |
| 10 s | 10.2 s | 11.1 s | 38,460 (79%) | 22 |
| 30 s | 20.3 s | 31.0 s | 44,225 (91%) | 23 |
| whole stream at once | not live | | 48,489 (100%) | 25 |

- **Delay.** Against a median lead of 106 s before a close approach, 2 to 10 s is
  affordable. The default period of one hour is not.
- **Positions.** A position needs an even and an odd message, and the pairing
  starts again in every period. With 2 s periods most positions are never located.
- **Warnings.** They hardly changed here: no pair was warned that the reference
  did not warn, and 2 or 3 of its 25 were missed.

## What this does not show

- One 15-minute sample with 25 warned pairs. The small loss of warnings may not
  hold on a busier or sparser sky.
- One computer. The radio, the decoder on a real Raspberry Pi and a real network
  are not in it.
- The server and the timing scripts are not in the repo yet (no new tools before
  the fair test).

## What to change

Keep the position pairing across periods in the converter, or hand each message
over as it is decoded. Either removes the trade between delay and positions.
