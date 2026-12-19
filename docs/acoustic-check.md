# Checking ADS-B by ear

`tools/acoustic_check.py` checks ADS-B tracks against a sound recording. For each
aircraft that passed near the microphone, it predicts the Doppler pitch sweep the
microphone should have heard, then looks for that sweep in the recording.

- A track whose sweep is there is backed by sound.
- A track with no sound, or one far from where it says it was, is not.
- A track only a few hundred metres off can still match a real sweep. The sweep depends on when the aircraft passed, how close and how fast, more than on its exact line.

Future work, not part of the fair test.

## Why it works

An engine's tone rises while the aircraft comes toward you and falls as it leaves.
For example, a plane landing at 70 m/s in 5 °C air (sound at 334 m/s) shifts its tone
from about +27% to −17%. A 200 Hz hum slides from about 250 Hz down to 165 Hz.

- How far the pitch drops gives the speed.
- How quickly it drops gives how close the aircraft passed.

Geolocation videos run this backwards, searching all ADS-B flights for the one whose
sweep matches a clip of unknown place and time. Here the place and time are known, so
there is nothing to search. Each aircraft's sweep is predicted from where ADS-B says
it was, and either it is in the recording or it is not.

ADS-B carries no authentication, so a microphone is an independent check:

- A spoofed track makes no sound.
- A wrong position gives the wrong sweep, or the right sweep at the wrong time.

It sits beside the radio and the cameras as a third sensor.

## Recording

1. Stand where aircraft pass low: under an approach path, or past the end of a runway. Stay on public ground.
2. Use the phone's normal video or voice recorder. Turn location on for the camera app.
3. Start recording when you hear or see an aircraft coming. Stop about a minute after it has passed. Several such clips are better than one long one.
4. Hold still, don't talk, and shield the microphone from the wind (your body, a sleeve).
   If the phone has wind-noise reduction or voice isolation for recording, turn it off: it can remove steady tones.
5. Write down the air temperature (a weather app), and roughly where you stood.

Never commit a recording, its position or the results. Keep them where the team keeps data (Box), not in git.

## Running it

What the file itself says about time and place:
```bash
python3 tools/acoustic_check.py probe clip.mov
```

- **Start time.** Phones store a creation time; on iPhones `com.apple.quicktime.creationdate` is the start. Check it against the clock if you can.
- **A slightly wrong start is fine.** The check tries start times up to `--max-shift` seconds (default 2) either way and reports the one it needed as `shift_s`. `shift_s` > 0 means the sweep came later than predicted, i.e. the clip started that much before `--start`.
- **Position.** It comes from the location tag, or from a pin dropped in a map app.
- **Height.** `--ground-m` is the ground height above sea level in metres, from a topographic map.
  - `--geoid-m` is the geoid separation, about −30 m around St. Louis and Chicago.
  - Heights are compared above the WGS-84 ellipsoid, as in `camera/camera_model.py`, because ADS-B GNSS heights are ellipsoid heights.

The check, with our own converter's tables:
```bash
python3 tools/acoustic_check.py check clip.mov --start 2026-12-19T12:02:10-06:00 \
    --at LAT,LON --ground-m 160 --geoid-m -30 --temp-c 5 --parquet ~/dec_work/joined/20261209_rx1 \
    --csv heard.csv --png heard.png
```

For anywhere our receiver can't see (STL, say), cut adsb.lol's daily archive down to the place and time.
The archive is open data, one release per day: [globe_history_2026](https://github.com/adsblol/globe_history_2026/releases).
It is published the day after.

- Download that day's `planes-readsb-prod-0` release. Pass its tar parts in order; they are read as one stream and nothing is unpacked.
- `--ground-ft` is the airport's elevation. It keeps the points of aircraft on the ground, such as a takeoff roll.

```bash
python3 tools/adsblol_tracks.py v2026.12.19-planes-readsb-prod-0.tar.aa v2026.12.19-planes-readsb-prod-0.tar.ab \
    --at LAT,LON --radius-km 15 --from 2026-12-19T17:50Z --until 2026-12-19T18:20Z --ground-ft 618 -o tracks.csv
```

Or with a CSV of fixes from any other ADS-B source:
```bash
python3 tools/acoustic_check.py check clip.mov ... --tracks tracks.csv
```
The CSV columns are:

- `icao`, `t` (ISO time or unix seconds), `lat`, `lon`, and `alt_ft` (pressure altitude).
- Optionally `alt_geom_ft` (GNSS height), and `gs_kt`, `track_deg`, `vrate_fpm`.

ffmpeg reads phone files (`sudo apt install ffmpeg`); WAV is read directly. `--png` needs matplotlib.
A 3-minute clip with 4 aircraft nearby takes about 20 s and 0.3 GB.

## What it prints

One row per aircraft that came within `--max-range-m` (5 km):

| Column | Meaning |
|---|---|
| `cpa_utc`, `cpa_m`, `speed_ms` | When it was heard closest, its slant distance then, and its speed |
| `f0_hz` | The engine tone that fits best (the sweep is f0 times the Doppler ratio) |
| `shift_s` | Start-time correction the fit needed |
| `score`, `z` | Fit along the predicted curve, and how far above the same search on the recording slid in time |
| `verdict` | `heard` (z ≥ 5), `maybe` (3 ≤ z < 5), `not heard`, `can't judge: pitch hardly changes`, `not in the clip`, `too far`, `too little of it in the clip`, `clip too short to judge` |
| `note` | `shift at the limit` (the start may be off by more than `--max-shift`), `closest approach outside the clip`, `scored after removing …` |

The picture shows the spectrogram, averaged over 0.4 s so that faint sweeps show. Each
aircraft's predicted sweep is drawn as a pair of thin brackets: solid if heard, dotted if
not. They are brackets rather than one line, so that the sound between them stays visible.

## How it decides

1. **When the sound was made.** A sound heard at time t left the aircraft at t_e, when it was d(t_e) away: t − t_e = d(t_e)/c. This is solved for every frame.
   - The aircraft's motion at t_e sets the pitch: f0 · c / (c + v_r), where v_r is its speed away from the microphone.
   - Using its motion at t instead gives a different curve, not just a later one. A test checks this.
2. **Positions.** Positions are converted to metres east, north and up of the microphone, above the ellipsoid.
   - Each aircraft gets one GNSS-minus-pressure difference (its median), so its heights don't jump between references.
   - Aircraft without one use pressure altitude as sea level, after `--qnh-hpa`.
   - Between fixes, positions follow a curve matching the reported velocity (gaps up to 30 s). Without velocities they are joined by straight lines (gaps up to 10 s).
3. **The spectrogram.** It is whitened twice. Each frequency's median is removed and divided by its spread, so steady hum counts for nothing. Then each frame's median is removed, so a broadband bang does too.
4. **Every f0 at once.** On a logarithmic frequency axis, a sweep at f0 is the same shape at any f0, just moved up. So one pass scores every f0 from `--fmin` to `--fmax`, with `--harmonics` and a start-time search of ±`--max-shift`.
   - Frames are weighted by 1/distance.
   - Only frames while the aircraft was within `--use-range-m` (2.5 km) count.
5. **Fair comparison.** The aircraft's own fitted sweep is blanked out. The recording is then slid 12 s or more in time against the same curve, 24 times. Each slide gets exactly the same search: same frames, same f0 and shift grid.
   - z compares the real score with those 24.
   - Blanking the sweep first means a slow or far aircraft's long flat tone can't count against itself.
6. **No sweep, no verdict.** If the predicted pitch changes by less than 3% (hovering, very slow), it can't be told from steady hum: `can't judge`.
7. **Best first.** The aircraft with the highest z that is heard is accepted. Its sweep is blanked out, and the others are scored again.
   - A track invented beside a real aircraft therefore can't be heard on that aircraft's sound.

## Limits

- **Tested on synthetic recordings only.** The tone is exactly delayed, with hum and noise, and quiet enough to be near-inaudible.
  - Heard: a 500 m pass and a 2 km pass.
  - Not heard: a silent track, a silent track at the clip's edge, and a silent track 2 s and 200 m from a real one.
  - `can't judge`: a hovering one.
  - 40 silent tracks in pure noise, half at the clip's edges, gave z mean 0.0, spread 0.8 and largest 2.1. z ≥ 5 is a rule of thumb from such runs, not a false-alarm rate (24 comparisons).
- **One f0 per pass is assumed.** Power changes on approach shift the tone a little.
- **Not tested on real aircraft yet.** Real engines have broadband noise and several tones, and wind and the ground change what arrives.
- **Wind is ignored.** At 10 m/s it changes the pitch by about 3%, which the f0 search absorbs only partly.
- **Coverage near STL comes from a public source.** Our receiver is in Chicago, so for STL the tracks come from adsb.lol's daily archive (`tools/adsblol_tracks.py`). How many points it has near a given spot depends on their feeders.
- **The importer is tested on a fake archive only.** Their release file names are not checked.
- **Jets at cruise height are faint.** Low aircraft near an airport are the easy case.
