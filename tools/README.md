# tools/ — command-line helpers

Each is a script with `--help`. Grouped by what they are for.

**Getting recordings into tables**

| File | What it does |
|---|---|
| `run_pipeline.sh` | Convert, load into PostgreSQL and rank one recording, in one command. |
| `recordings.py` | Inventory a folder of recordings, convert the radio ones, write `recordings.csv`. |
| `join_recordings.py` | Join the pieces of one recording into one folder per day and receiver. |
| `merge_receivers.py` | Merge two antennas' tables of the same recording, without duplicates. |
| `beamform.py` | Add the two antennas' raw samples in phase before decoding (8 beams). |
| `beam_direction.py` | Does an aircraft's direction predict its beam? Measures, fits, and films the view from the receiver. |

**Reference data**

| File | What it does |
|---|---|
| `airports.py` | Airports, heliports and runways near Chicago, from the FAA's database. |
| `routes.py`, `routes_check.py` | Published arrival and departure routes, and how closely aircraft follow them. |
| `aircraft_types.py` | The model of each aircraft in a recording, from the FAA registry. |

**Checking and reporting**

| File | What it does |
|---|---|
| `qa_report.py` | Is this recording healthy, and what does the receiver see? |
| `compare_pymodes.py` | Checks the converter against pyModeS, field by field. |
| `calibrate.py` | Turns a risk score into "how often such pairs really came close". |
| `encounter_map.py` | A self-contained HTML page of the top-ranked encounters. |
| `pair_classes.py` | Labels for pairs: what kind of encounter is this? |
| `step0_breakdown.py`, `step0_score.py` | The breakdown of false warnings done before the fair test. |
| `fake_pi.py` | Pretends to be the receiver: serves a recorded file on TCP at recorded speed. |
