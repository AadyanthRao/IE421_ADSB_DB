# Did the camera move during the clip?

The video check aligns the camera once per clip. Prof. Lariviere warned that in a
newer recording the camera may have been bumped, and suggested re-aligning about
every 30 s. Two questions for the clip we have (Dec 14, 288 s): did it move, and
what should a re-alignment use?

**Answer: it did not move (under 2 pixels), and a re-alignment must come from
fixed lights, not from the aircraft.**

## Movement, from the fixed lights

A frame every 30 s was compared with the first frame by phase correlation, which
locks onto the fixed lights of the skyline. No aircraft are used, so the video
check stays independent of the radio.

| Time | Right | Down |
|---|---|---|
| 30 s | 0.0 px | 0.1 px |
| 60 s | 0.1 px | -2.0 px |
| 90 s | 0.1 px | -1.6 px |
| 120 s | 0.1 px | -1.1 px |
| 150 s | 0.1 px | -0.3 px |
| 180 s | 0.1 px | -0.5 px |
| 210 s | 0.0 px | -0.8 px |
| 240 s | 0.1 px | -0.1 px |
| 270 s | 0.1 px | 0.0 px |

The largest shift is 2.0 pixels, which is 0.04 degrees. The six matches have
errors of 0.07 to 0.89 degrees, so the movement is not what limits them. The left
and right halves of the picture move together within about 1 pixel, so there is no
visible roll.

## Why not re-align from the aircraft?

It would be circular (the camera would be fitted to the thing it is meant to
check), and it is also worse. Correcting each track in each 30 s window with the
mean offset of the other tracks in that window raised the median error from 0.13
to 0.35 degrees, because a nearby aircraft's offset is mostly its own position
and timing error, not the camera's. For aircraft more than 3 NM away the offset
changed by only 2 to 3 pixels across the clip, which agrees with the fixed lights.

## What this does not show

- One night clip. A clip where the camera really was bumped has not been tried.
- A shift and a roll are measured, not a change of zoom.
- The scripts are not in the repo yet (no new tools before the fair test).
