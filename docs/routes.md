# Published routes ("roads in the sky")

Airliners into O'Hare and Midway fly published routes: arrival routes (STARs)
from the airways down towards the airport, then an instrument approach to a
runway. The FAA publishes them as coded data in the CIFP (Coded Instrument
Flight Procedures, ARINC 424 format, public, every 28 days). `tools/routes.py`
turns that file into a table; `tools/routes_check.py` measures how closely
recorded traffic follows it.

## Build the table

```bash
python3 tools/routes.py download --dir ~/faa --cycle 261126      # edition effective 2026-11-26
python3 tools/routes.py build --cifp ~/faa/FAACIFP18_261126 -o results/routes.csv \
    --airways results/airways.csv --geojson results/routes.geojson
```

Committed in `results/` (edition 2612, effective 2026-11-26, valid through the
December recordings; the October edition gives an identical table):

| File | What |
|---|---|
| `routes.csv` | 4,053 legs of 225 procedures at the 157 airports within 60 NM that have any: one row per leg, in flying order, with the fix's position, the kind of leg, altitude and speed limits. Columns are described at the top of `tools/routes.py`. |
| `airways.csv` | the 102 airway fixes of 35 airways within 60 NM |
| `routes.geojson` | every route branch as a line: GitHub draws it as a map |

O'Hare has 11 arrival routes and 50 approaches, Midway 3 and 16. Neither has
coded departure routes: departures there are steered by controllers.

Two things to know when using it:

- **Draw routes through `on_path` fixes only.** A leg like "heading, expect
  vectors" (path terminator `VM`) names a fix, often the airport itself, only as
  a reference; a line to it would cut across the sky.
- **Every arrival route ends in "expect vectors"** (all 27 within 60 NM).
  From there controllers steer each aircraft until it joins a final approach.
  O'Hare's RNAV arrivals (TRTLL6, BENKY6, VEECK5) carry runway branches that
  reach about 6 NM from the field; Midway's stop further out.

## Do planes follow them? (Nov 19–20, tuning days only)

```bash
python3 tools/routes_check.py PARQUET_DIR results/routes.csv \
    --from 2026-11-19T15:30Z --until 2026-11-20T18:30Z -o results
```

Arrivals are aircraft that came within 2.5 NM of the airport below 1,500 ft
above it, having been more than 15 NM away in the 25 minutes before;
departures likewise afterwards. One position per 10 s, cross-track distance to
the nearest published leg (missed approaches left out). Departures are the
comparison: they should not follow arrival routes. Full tables:
`results/routes_check_nov19-20.txt`.

Share of positions within 1 NM of a published route:

| Distance from airport | O'Hare arrivals (770) | O'Hare departures (35) | Midway arrivals (284) | Midway departures (327) |
|---|---|---|---|---|
| 0–3 NM | 100% | 85% | 99% | 88% |
| 3–8 NM | 97% | 59% | 94% | 46% |
| 8–15 NM | 93% | 23% | 82% | 47% |
| 15–30 NM | 73% | 10% | 74% | 11% |
| 30–45 NM | 97% | 5% | 48% | 0% |
| 45–60 NM | 86% | 4% | 65% | 0% |

- **O'Hare arrivals follow them closely.** 92% of arrivals seen 25–60 NM out
  have a median distance under 1 NM from one arrival route (TRTLL6 205, BENKY6
  135, VEECK5 94, WYNDE3 27, others 10). Median distance in most rings is
  0.01–0.05 NM.
- **The gap is 15–30 NM out** (73% within 1 NM at O'Hare): where the arrival
  routes hand over to controllers' vectors.
- **Final approaches:** inside 8 NM, 91% of Midway arrivals stay within 0.3 NM
  of a published final approach (94% within 0.5 NM), but only 54% of O'Hare's
  (67% within 0.5 NM). At O'Hare the RNAV arrival routes' runway branches cover
  most of the rest (97% of positions 3–8 NM out are within 1 NM of some
  published route).
- **Midway arrivals follow less far out** (48–65% beyond 30 NM).
- **Departures don't follow them** beyond 15 NM (0–11%), as expected. Close to
  the field everything shares the runways, so the comparison means little there.
  Only 35 O'Hare departures pass the test, because most climb out above
  1,500 ft before 2.5 NM.

Helicopters and small aircraft under visual flight rules have no coded routes.
For them, `main` already learns routes from the paths earlier aircraft took.

## Using it for risk

**Not for prediction.** Following published routes to predict where an aircraft
will be was already tried on the same tuning days and was worse than the
autopilot version (median error 3.2 NM against 2.6 on arrivals, 2.9 against 2.1
on approaches, 5 minutes ahead): `verify/KALMAN.md`, "Roads: published and
learned". That fits the table above: aircraft are on the routes, but the
vectors gap and runway choice make "where next" hard to read from them. Routes
learned from earlier aircraft (`risk/roads.py`) did better.

**As a label, not a filter.** Tagging a pair with the routes each aircraft is on
("parallel approaches to 10L and 10C") can explain a warning, and gives an LLM
the context for "is this expected and safe?". Hiding such pairs is risky: a rule
like that removed 3 recorded close approaches in an earlier check by Sahil (not repeated here). Any change to
what is ranked must be named in `verify/fresh_test.py`'s plan before the
December recordings are scored.
