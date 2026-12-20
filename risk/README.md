# risk/ — the models

Everything that turns aircraft positions into "how likely are these two to come close".

| File | What it does |
|---|---|
| `collision_risk.py` | Ranks pairs of aircraft in a recording by collision risk: straight-line closest approach, every 5 s. The original model, called `current` in the tests. |
| `kalman.py` | A Kalman filter for one aircraft's reports, and where it will be next. |
| `autopilot.py` | What an aircraft is about to do, from the altitude and heading it broadcasts from its autopilot. The best model, `autopilot`, is this on top of the filter. |
| `pair_risk.py` | The chance that two filtered aircraft come too close in the next 300 s. |
| `ground.py` | Height above the nearest airport, and the rule for leaving out aircraft that are landing or on the ground. |
| `roads.py` | Paths learned from earlier aircraft. An experiment that was not proven better (see `verify/KALMAN.md`). |
| `live_engine.py` | The same maths on a stream of reports: takes one report at a time, evaluates every pair every 5 s, raises and ends warnings. |

**Do not edit these files casually.** The fair test publishes a fingerprint of
every `.py` file here (`40ba3acae5fe9825`). Any change, even to a comment,
changes it. See [docs/fair-test-result.md](../docs/fair-test-result.md).

How the models were compared: [verify/KALMAN.md](../verify/KALMAN.md).
Tests: `tests/test_kalman.py`, `test_autopilot.py`, `test_ground.py`, `test_roads.py`, `test_live_warnings.py`, `test_ranking_rules.py`.
