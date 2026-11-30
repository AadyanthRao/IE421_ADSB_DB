# Contributing

Thanks for helping. This is a small class project, so the process is light,
but every change goes through a pull request with tests.

Developer setup, make targets, linting and CI are described in
[docs/development.md](docs/development.md) (added by an open pull request);
the basics below work on `main` today.

## Setup

Follow the [quick start](README.md#quick-start): Linux or WSL, a Python venv
with `pyarrow pandas scipy psycopg2-binary pytest`, a local PostgreSQL, then

```bash
git clone --recursive https://github.com/AadyanthRao/IE421_ADSB_DB.git
cd IE421_ADSB_DB
cmake -S converter -B converter/build
cmake --build converter/build -j
python3 -m pytest -q tests
```

If you cloned without `--recursive`, run `git submodule update --init` once.
Never commit changes under `external/`: those are other projects' code
(submodules). To move a submodule to a newer commit, do it in its own pull
request and say what changed upstream.

## Branches

Branch from an up-to-date `main` and name the branch `area/topic`, where
`area` is the part of the repository you change:

| Area | Examples |
|---|---|
| `converter/` | `converter/hardening`, `converter/surface-cpr` |
| `db/` | `db/loader-safety` |
| `risk/` | `risk/tests-perf` |
| `camera/` | `camera/detector` |
| `live/` | `live/robustness` |
| `tools/` | `tools/qa-report` |
| `tooling/` | `tooling/ci-lint` (build, CI, linters) |
| `docs/` | `docs/architecture` |

Keep one topic per branch. Don't push to `main` directly.

## Pull requests

1. Make the change, with tests (below).
2. Run the whole suite (`python3 -m pytest -q tests`, after building the
   converter) and make sure it passes.
3. Update the documentation that describes what you changed: the page under
   [`docs/`](docs/README.md) for that component, and
   [`docs/data-dictionary.md`](docs/data-dictionary.md) if you add, remove or
   change a column (`db/schema.sql` and the Parquet schema in
   `converter/src/beast2parquet.cpp` must stay identical, column for column).
4. Add a line under **Unreleased** in [CHANGELOG.md](CHANGELOG.md).
5. Open the pull request against `main` and fill in the template: what and
   why, how it was tested (commands and real numbers), and any limits.
6. Another team member reviews and merges.

Keep command-line interfaces and output formats backward compatible. In
particular, `camera/camera_check.py` imports `load_tracks`, `load_aircraft`,
`time_span`, `states_on_grid`, `cpa` and `risk_probability` from
`risk/collision_risk.py`: don't change their signatures without updating it.

## Tests

- Every new behaviour gets a test in `tests/` (pytest). Bug fixes get a test
  that fails without the fix.
- The session fixture `encounter` in `tests/conftest.py` builds a scripted
  capture with known answers (`converter/tests/make_encounter.cpp`); prefer
  it to real data.
- Never commit real capture data or large outputs (`*.parquet` and `out*/`
  are ignored). Small, curated results go in `results/` with a note in
  `results/README.md`.
- Numbers quoted in documentation must come from a run you did; say which
  data and command produced them.

## Commit messages

- A short summary line in the imperative mood, under about 72 characters
  ("Add surface position test", not "added tests").
- A blank line, then what changed and why, wrapped at about 72 characters.
  Bullet lists are fine.
- Small, logical commits are welcome.
- Commits made with an AI assistant end with its attribution trailers
  (`Co-Authored-By: ...` and the session link). For human-only commits
  these trailers are optional.

## Reporting bugs and ideas

Use the issue templates: **Bug report** (what you ran, what happened, what
you expected, versions) or **Feature request**.
