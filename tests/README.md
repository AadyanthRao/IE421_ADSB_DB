# tests/

```bash
python3 -m pytest -q          # everything, from the repository root
python3 -m pytest -q tests/test_monitor_replay.py
```

The suite uses made-up flights and a small scripted recording with a known
answer, so it needs no real data. Tests of the method checks live next to
their code in `verify/test_*.py` and run in the same command.

Some tests are skipped when something optional is missing, and say why:

| Needs | Tests |
|---|---|
| The converter built (`make build`) | `test_pipeline.py`, `test_converter.py`, `test_live.py`, `test_qa_report.py`, and others that convert the scripted recording |
| `psycopg2` and a PostgreSQL server (`ADSB_TEST_DSN`) | `test_db.py` |
| Group 09's `adsb-demod` built | the raw-sample paths in `test_beamform.py`, `test_recordings.py` |
| `opencv`, `av` (in `requirements-dev.txt`) | the video tests |

Without any of those, 291 tests pass and 78 are skipped.
