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
| `routes.csv` | 4,053 legs of 225 procedures at the 30 airports that have any (of the 157 airports within 60 NM): one row per leg, in flying order, with the fix's position, the kind of leg, altitude and speed limits. Columns are described at the top of `tools/routes.py`. |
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
    --from 2026-11-19T15:30Z --until 2026-11-20T18:30Z -o results/routes_check_nov19-20.txt
```

Arrivals are aircraft that came within 2.5 NM of the airport below 1,500 ft
above it, having been more than 15 NM away in the 25 minutes before;
departures likewise afterwards. One position per 10 s, cross-track distance to
the nearest published leg (missed approaches left out). Two comparisons:

- **Chance:** 20,000 points spread evenly over each ring (fixed seed), measured
  against the same legs. Near the airports the routes crowd together, so a
  point anywhere there is close to some route anyway.
- **Departures:** they should not follow arrival routes.

Full tables: `results/routes_check_nov19-20.txt`.

Share of positions within 1 NM of a published route (any kind), with chance:

| Distance from airport | O'Hare arrivals (770) | chance | O'Hare departures (35) | Midway arrivals (284) | chance | Midway departures (327) |
|---|---|---|---|---|---|---|
| 0–3 NM | 100% | 95% | 85% | 99% | 80% | 88% |
| 3–8 NM | 97% | 75% | 59% | 94% | 56% | 46% |
| 8–15 NM | 93% | 47% | 23% | 82% | 39% | 47% |
| 15–30 NM | 73% | 20% | 10% | 74% | 14% | 11% |
| 30–45 NM | 97% | 13% | 5% | 48% | 3% | 0% |
| 45–60 NM | 86% | 11% | 4% | 65% | 2% | 0% |

- **Strong evidence only beyond 8 NM.** There arrivals are about 2 to 30 times as
  likely as chance to be within 1 NM of a route, at both airports. Inside 8 NM chance
  is already 56–95%: O'Hare's 0–3 NM ring (100% against 95%) says nothing, and
  3–8 NM (97% against 75%; Midway 94% against 56%) says little on its own. The
  median distances there (0.00–0.01 NM) and the final-approach figures below are
  better evidence close in.
- **O'Hare arrivals follow them closely.** 92% of arrivals seen 25–60 NM out
  have a median distance under 1 NM from one arrival route (TRTLL6 205, BENKY6
  135, VEECK5 94, WYNDE3 27, others 10); chance in the 15–60 NM rings is
  11–20% of positions. Median distance in most rings is 0.01–0.05 NM.
- **The gap is 15–30 NM out** (73% within 1 NM at O'Hare, still well above
  20% chance): where the arrival routes hand over to controllers' vectors.
- **Final approaches:** inside 8 NM, 91% of Midway arrivals have a median
  distance under 0.3 NM from a published final approach (94% under 0.5 NM),
  but only 54% of O'Hare's (67% under 0.5 NM). At O'Hare the RNAV arrival
  routes' runway branches cover most of the rest.
- **Midway arrivals follow less far out** (48–65% beyond 30 NM), but still far
  above chance (2–3%).
- **Departures don't follow them** beyond 15 NM (0–11%, at or below chance).
  Close to the field everything shares the runways, so the comparison means
  little there. The O'Hare departure column is a small, biased sample: only 35
  departures (against 770 arrivals) pass the test, because most climb above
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
