# Does an aircraft's position tell us its beam?

The beamformer ([beamforming.md](../beamforming.md)) adds the two antennas'
signals with 8 fixed phase steps, called beams 0 to 7, and lets the decoder keep
whichever works. It never asks where the aircraft is. Professor Lariviere asked
for the reverse: a view from the lab, looking at the horizon, with the angle
that beamforming predicts for each aircraft.

**Answer: yes. Aircraft in the same direction give the same phase between the
antennas, and a two-antenna model fitted on half of the aircraft puts the other
half in the right beam 52% of the time, against 12.5% by chance.**

![View from the lab: predicted and measured beams](../img/report/sky_view.png)

*Stripes: the beam the fitted geometry predicts for that part of the sky. Dots:
aircraft at their ADS-B position, coloured and numbered by the beam measured
from the raw samples. A white ring marks an aircraft that was not used to fit
the geometry.*

## The idea in plain words

A radio wave reaches one antenna a moment before the other. How much earlier
depends on the direction it comes from. That small delay is the *phase*, a
number from 0 to 360 degrees. Adding the two signals after undoing the delay
makes the aircraft's signal stronger; each of the 8 beams undoes one particular
delay. So if direction decides the delay, then position decides the beam.

## What was done

The recording is the Dec 14 clip: 288 seconds, both antennas' raw samples.

1. **Direction.** For each ADS-B message of an aircraft with a known position,
   the compass direction and the angle above the horizon, seen from the
   receiver.
2. **Phase.** From the raw samples of both antennas during the 120 microseconds
   of that message, the phase of one antenna against the other. This uses
   nothing from the position.
3. **One value per aircraft per 4 seconds**, kept only if at least 4 messages
   agree with each other.
4. **Fit and test.** The phase a pair of antennas would give is fitted on every
   second aircraft (ordered by address) and scored on the others.

That gave 40,021 measured messages from 74 aircraft, of which 23,410 had a clear
signal on both antennas, and 1,325 steady phases from 52 aircraft.

## Result

| Check | Measured | By chance |
|---|---|---|
| Different aircraft within 0.1° of each other: phase gap (median, 1,527 pairs) | 7.4° | 90° |
| Test aircraft: error of the predicted phase (median) | 20.5° | 90° |
| Test aircraft in the predicted beam | 52% | 12.5% |
| Test aircraft in the predicted beam or the next one | 91% | 37.5% |
| How well one geometry fits all phases (0 to 1) | 0.66 | 0.18 with the phases shuffled |

The first row needs no model at all: it only says that two different aircraft
in the same place in the sky look the same to the antennas.

The fit puts the antennas **3.9 m apart, which is 14 wavelengths**, on a line
running roughly north-north-west to south-south-east. Because they are so many
wavelengths apart, the phase turns very fast with direction: up to about 90° of
phase for 1° of compass direction. That is why the stripes are narrow, and why
the 8 beams repeat many times across the sky.

In the video the running count is taken every second instead of every 4
seconds, and reads 52% and 85%.

## Limits

- **The geometry is fitted, not measured.** Nobody has measured the antennas
  with a tape. Fitted on three other halves of the aircraft, the spacing came
  out between 3.7 and 3.9 m. Knowing the real spacing would settle it.
- **One clip of 288 seconds.** Almost all aircraft were to the west and less
  than 5° above the horizon.
- **Two antennas give one angle, not a direction.** Many directions share one
  phase, which is what the stripes show. A third antenna off the line would
  give a second angle.
- **Half of the test aircraft are one beam off or more.** Reflections from the
  building and the window, and the simple flat model, are the likely reasons.
  Neither was tested.
- **It predicts the beam; it does not yet use it.** Steering one beam at a
  known aircraft, and decoding only that, has not been tried.

## Run it again

```bash
python3 tools/beam_direction.py measure PARQUET RX1 RX2 --receiver LAT,LON,HEIGHT_M --start TIME -o phases.csv
python3 tools/beam_direction.py fit phases.csv
python3 tools/beam_direction.py film phases.csv -o sky_view.mp4
```

The receiver's position is given on the command line and is not written to any
output. Labels in the film are airline flight numbers or the kind of aircraft,
never a registration.
