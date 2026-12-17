# Checking ADS-B positions against video

Question: when the radio says an aircraft is somewhere, does a camera see it
there? Tested on the professor's recording of 14 December 2026, 19:21 Central:
288 s of 4K night video from the lab window, with raw 1090 MHz radio from three
receivers at the same time.

## Method

Three pieces of work were done separately, each without seeing the others:

1. **Radio.** All three recordings decoded: 135 aircraft, 130 with positions.
2. **Video.** Moving lights in the sky, from the pictures alone: 6. Not fully
   automatic: code proposed 43 candidate tracks, an AI agent looked at the
   pictures, chose the 6 and marked their rough paths, and code then measured
   each one frame by frame. It was done without any radio data.
3. **Camera.** Position, heading, tilt and field of view worked out from
   buildings only. Points left out of the fit land 0.19 degrees (rms) away.

`video_match.py` then turns each aircraft's radio position into a direction from
the camera and compares it with each light. Nothing is fitted to the aircraft.
The pass rules (top of the script) were fixed before the camera result existed,
and the first run was not followed by any change to them.

## Result

All six lights match, each to a different aircraft.

| Light | Aircraft | Distance | Median error | Next best aircraft | Error after timing correction |
|---|---|---|---|---|---|
| T1 | N145MC, helicopter | 0.4 NM | 1.40 deg | 13.5 deg | 0.89 deg |
| T2 | SWA4365 | 5.6 NM | 0.38 deg | 2.7 deg | 0.09 deg |
| T3 | SWA1072 | 8.6 NM | 0.13 deg | 6.5 deg | 0.14 deg |
| T4 | N4174L, helicopter | 1.7 NM | 0.49 deg | 5.9 deg | 0.26 deg |
| T5 | SWA1601 | 5.8 NM | 0.34 deg | 9.1 deg | 0.09 deg |
| T6 | SKW5269 | 4.0 NM | 0.88 deg | 19.0 deg | 0.30 deg |

- **Timing.** The start of the radio recording is only known from its file name.
  Five tracks separately fit best with the radio 0.55 to 0.95 s later. The last
  column uses, for each track, the offset found from the *other* tracks
  (0.6 to 0.7 s). Those errors are 12 to 38 m at the aircraft.
- **Control.** Shifting the radio by 10 s raises the error of those five tracks
  to between 4 and 16 degrees, and by 30 s to more than 12.
- **Nothing nearby was missed.** Apart from T3, five aircraft within 7 NM
  should have crossed the visible sky for 10 s or more, and all five were
  seen. The 25 others were 9 NM or farther away and not seen; the sky was cloudy.
- **The video corrected one guess.** The video step called T4 a likely
  airplane. The radio says it is a helicopter.

## Limits

- One clip of less than five minutes, six aircraft.
- T1 passed the 1.5 degree rule narrowly before the timing correction. At 0.4 NM
  an altitude error of 40 ft is already about 1 degree.
- T3 hardly moves, so its match rests on direction alone and says nothing about
  timing.
- The rules were fixed in advance, but by the same person who had already seen
  that T1 and N145MC both turn around at about the same time.
- The camera step's held-out points were not fully independent: some were looked
  at while it was being tuned.
- One camera gives a direction, not a distance.

## How to run

```bash
python3 verify/video_match.py camera.json positions.csv detections.csv -o OUT
python3 verify/test_video_match.py    # 7 tests, no recording needed
```

The recordings, pictures and camera file are not in the repository.
