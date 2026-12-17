# Development guide

How to set up a working copy, build, lint and test, what CI checks, and how
changes get into `main`.

## 1. Environment (WSL Ubuntu or Linux)

On Windows, work inside WSL (Ubuntu 24.04) and keep the clone and
`converter/build` on the Linux side; building from `/mnt/c/...` works but is
much slower.

1. System packages:

   ```bash
   sudo apt-get update
   sudo apt-get install -y build-essential cmake python3-venv clang-format
   ```

   `clang-format` is only needed for `make fmt-check` and `git clang-format`.

2. Clone with the decoder submodules (or fetch them into an existing clone):

   ```bash
   git clone --recursive https://github.com/AadyanthRao/IE421_ADSB_DB.git
   cd IE421_ADSB_DB
   git submodule update --init --recursive   # only if you cloned without --recursive
   ```

3. A virtual environment with the runtime and developer tools (Python 3.12 is
   what CI uses, and the oldest that `requirements.txt` installs on; Ubuntu
   22.04 comes with 3.10, which is too old):

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements-dev.txt
   ```

   `requirements.txt` holds the runtime packages (pyarrow, pandas, numpy,
   scipy, psycopg2-binary). The converter links against the Arrow/Parquet C++
   libraries inside the pyarrow wheel, so activate the venv *before* the first
   `make build`; CMake records which Python it found.

4. Optional, for the database loader and database tests: a local PostgreSQL
   server (`sudo apt-get install postgresql`).

## 2. Make targets

Run `make` (or `make help`) to list them.

| Target | What it does |
| --- | --- |
| `make build` | `cmake -S converter -B converter/build` + build `beast2parquet` and `make_encounter` |
| `make test` | `make build`, then `python3 -m pytest -q` |
| `make lint` | `ruff check .` |
| `make fmt-check` | `clang-format --dry-run` on `converter/` sources; prints differences, changes nothing, always exits 0 |
| `make clean` | removes `converter/build`, `.pytest_cache`, `.ruff_cache`, `__pycache__` |
| `make pipeline ARCHIVE=<file> [OUT=<dir>] [NO_DB=1]` | runs `tools/run_pipeline.sh` (build, convert, load, rank); `NO_DB=1` skips PostgreSQL |

Variables you can override on the command line or in the environment:

- `G19_CORE=<path>/IE421-G19-ADSB/core` if the submodule is not checked out
  and you have the Group 19 decoder somewhere else. When unset, CMake uses the
  submodule, else a clone next to this repo.
- `PYTHON=python3.12` interpreter for `make test`.
- `BUILD_DIR`, `BUILD_TYPE` (default `Release`), `JOBS`.

Example, with the decoder outside the repo:

```bash
make test G19_CORE=$HOME/IE421-G19-ADSB/core
make pipeline ARCHIVE=~/adsb/20261119093600_beast_binary.tar.bz2 OUT=~/out_full
```

## 3. Tests

```bash
make test                         # build + whole suite
python3 -m pytest -q -k camera    # a subset, once the build exists
python3 -m pytest -q -m "not slow"
```

- `pytest` without a path runs `tests/` and `verify/` (the checks of the
  verification scripts, which need only the Python packages).
- `tests/conftest.py` builds a scripted capture with known answers using the
  binaries in `converter/build`; tests that need it skip when the converter
  has not been built.
- Markers (declared in `pyproject.toml`, and `--strict-markers` rejects
  unknown ones):
  - `@pytest.mark.db`: needs PostgreSQL. Such tests read the connection string
    from `ADSB_TEST_DSN` and must skip when it is unset, so the suite runs
    anywhere. Use a scratch database, never one holding real data:

    ```bash
    createdb -h localhost -U postgres adsb_test
    ADSB_TEST_DSN=postgresql://postgres@localhost/adsb_test python3 -m pytest -q -m db
    ```

  - `@pytest.mark.slow`: takes more than a few seconds.

## 4. Linting and formatting

**Python.** `ruff check .` (configured in `pyproject.toml`) is enforced in
CI. It runs pycodestyle (E, W), pyflakes (F) and bugbear (B) with a
120-column limit; long lines (E501), `zip()` without `strict=` (B905) and the
`l` variable name (E741) are not reported, and `external/` is excluded.
Fix what it reports with `ruff check --fix .` (only safe fixes) or by hand.

`ruff format` is **not** enforced: most of the Python files would change
today, and reformatting them would collide with work in other branches. To
opt in for a file you are already rewriting:

```bash
ruff format path/to/file.py       # uses line-length 120 from pyproject.toml
ruff format --diff path/to/file.py
```

**C++.** `.clang-format` (Google style, 2-space indent, 120 columns, short
`if`/loop bodies on one line) describes the converter's style, but the
existing files are not clang-format clean: they use one-line
`if (x) a; else b;` and several statements per line, which clang-format
always splits. So do not run `clang-format -i` on whole files. Format only
the lines you changed:

```bash
git add converter/src/beast2parquet.cpp
git clang-format                  # reformats only the staged changed lines
git diff                          # review, then git add again
```

`make fmt-check` shows how far each file is from the config.

**Editors.** `.editorconfig` sets UTF-8, LF, final newline, 2-space indent
(4 for Python, tabs in the Makefile); most editors read it directly (VS Code
needs the EditorConfig extension).

## 5. pre-commit

```bash
pre-commit install                # once per clone: runs the hooks on every git commit
pre-commit run --all-files        # whole repo on demand
```

Hooks (`.pre-commit-config.yaml`): trailing whitespace, end-of-file newline,
YAML syntax, merge-conflict markers, files over 512 KB (captures and Parquet
files must never be committed; `*.parquet` and `out*/` are also in
`.gitignore`), and `ruff check`. The clang-format hook is in the `manual`
stage for the reason above; run it on purpose with
`pre-commit run clang-format --hook-stage manual --files <file>`.

The hooks only look at the files in a commit. `pre-commit run --all-files`
currently fixes two files that predate the hooks (a missing final newline in
`camera/example_camera.json`, extra blank lines at the end of
`tests/conftest.py`); commit those fixes whenever you next touch the files.

## 6. Continuous integration

`.github/workflows/ci.yml` runs on every push and pull request, on
`ubuntu-24.04`:

1. checkout with `submodules: recursive` (so CMake finds
   `external/IE421-G19-ADSB/core` on its own, no `-DG19_CORE`);
2. `apt-get install build-essential cmake`;
3. Python 3.12 with the pip cache keyed on both requirements files;
4. `pip install -r requirements-dev.txt`;
5. configure and build the converter;
6. `python -m pytest -q`.

A separate `lint` job runs `ruff check .` (findings appear as annotations on
the PR diff), so the tests run even when lint fails.

A PostgreSQL 18 service container runs alongside, and
`ADSB_TEST_DSN=postgresql://postgres:postgres@localhost:5432/postgres` is
exported so `db` tests run in CI. A newer push to the same branch cancels a
running build.

To reproduce CI locally, run the same steps in a fresh venv:

```bash
python3.12 -m venv /tmp/ci && source /tmp/ci/bin/activate
pip install -r requirements-dev.txt
ruff check . && make test
```

## 7. Branches and pull requests

- `main` is always green: never push to it directly.
- One topic per branch, named `<area>/<short-topic>`, for example
  `converter/surface-cpr`, `db/indexes`, `tooling/ci-lint`:

  ```bash
  git switch main && git pull
  git switch -c db/indexes
  # edit, then
  make lint test
  git add -p && git commit
  git push -u origin db/indexes
  ```

- Open a pull request against `main` with: a summary (what and why), the list
  of changes, how it was tested (commands and their actual results), and
  known limits. Wait for CI to pass and for a teammate's review before
  merging.
- Keep pull requests focused; do not mix reformatting with behaviour changes.
- Never commit data: captures (`*.dat`, `*.beast`, archives), Parquet output
  or database dumps. Small curated results go in `results/` only.
- Never commit changes inside `external/`; update a submodule only on purpose
  (`git -C external/IE421-G19-ADSB checkout <commit>` and commit the new
  pointer), in its own pull request.
