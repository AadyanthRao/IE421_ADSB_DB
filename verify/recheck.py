#!/usr/bin/env python3
"""The checks we keep repeating, as one command each. Prints a short result; full output goes to log files.

    python3 verify/recheck.py tests                 every test
    python3 verify/recheck.py ranking NAME          rank the full recording with the present code, check
                                                    its top 200 with the second decoder, and list what
                                                    changed since --against (default: the last one)
    python3 verify/recheck.py versions              everything about the prediction versions: that none uses
                                                    the future, scores on Nov 21 to 24 with details by day,
                                                    and on the nights between

Folders and interpreters (environment variables, with defaults for this machine's layout):
    IE421_DATA      ../IE421_data    results go to $IE421_DATA/rankings/NAME
    IE421_PARQUET   $IE421_DATA/full5day/parquet
    IE421_RAW       ~/Downloads/adsb.zip
    IE421_PY        Python with pyarrow, pandas, scipy, pytest
    IE421_PYMODES   Python with pyModeS, numpy, pandas

Decoded tracks are kept in $IE421_DATA/rankings/tracks, one file per batch of
aircraft, so only aircraft never decoded before are read from the raw archive.
"""

from __future__ import annotations

import argparse
import csv
import glob
import json
import os
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.abspath(os.environ.get("IE421_DATA", os.path.join(REPO, "..", "IE421_data")))
PARQUET = os.environ.get("IE421_PARQUET", os.path.join(DATA, "full5day", "parquet"))
RAW = os.path.expanduser(os.environ.get("IE421_RAW", "~/Downloads/adsb.zip"))
MEMBER = "adsb/20261119093600_beast_binary.tar.bz2"
PY = os.environ.get("IE421_PY", os.path.join(DATA, "full5day", "venv", "bin", "python"))
PYMODES = os.path.expanduser(os.environ.get("IE421_PYMODES", "~/.venvs/ie421/bin/python"))
RANKINGS = os.path.join(DATA, "rankings")
TUNING = [("nov19", "2026-11-19T15:36Z", "2026-11-20T02:00Z"), ("nov20", "2026-11-20T14:00Z", "2026-11-21T02:00Z")]
DAYS = [("nov21", "2026-11-21T14:00Z", "2026-11-22T02:00Z"), ("nov22", "2026-11-22T14:00Z", "2026-11-23T02:00Z"),
        ("nov23", "2026-11-23T14:00Z", "2026-11-24T02:00Z"), ("nov24", "2026-11-24T12:00Z", "2026-11-24T19:01Z")]

NIGHTS = [("night21", "2026-11-21T02:00Z", "2026-11-21T14:00Z"), ("night22", "2026-11-22T02:00Z", "2026-11-22T14:00Z"),
          ("night23", "2026-11-23T02:00Z", "2026-11-23T14:00Z"), ("night24", "2026-11-24T02:00Z", "2026-11-24T12:00Z")]


def run(cmd, log, **kw):
    """Run with all output in `log`. Returns the exit code."""
    with open(log, "w") as f:
        return subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, cwd=REPO, **kw).returncode


def tail(path, n=1):
    with open(path) as f:
        return [x.rstrip() for x in f if x.strip()][-n:]


def must(code, log):
    if code:
        sys.exit(f"FAILED, see {log}\n" + "\n".join(tail(log, 8)))


def rows(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def tests() -> int:
    os.makedirs(RANKINGS, exist_ok=True)
    bad = 0
    jobs = [(t, [PYMODES, "-I", t]) for t in sorted(glob.glob(os.path.join(REPO, "verify", "test_*.py")))]
    # the converter's own tests need a build; these need only Python
    quick = [t for t in ("tests/test_ranking_rules.py", "tests/test_kalman.py", "tests/test_autopilot.py", "tests/test_roads.py") if os.path.exists(os.path.join(REPO, t))]
    jobs.append(("tests/", [PY, "-m", "pytest", "-q", "-p", "no:cacheprovider", *quick]))
    for name, cmd in jobs:
        log = os.path.join(RANKINGS, "test_" + os.path.basename(name.rstrip("/")) + ".log")
        code = run(cmd, log)
        bad += code != 0
        print(("ok    " if code == 0 else "FAIL  ") + f"{os.path.basename(name.rstrip('/')):28s} {tail(log)[0] if tail(log) else ''}")
    return 1 if bad else 0


def decoded():
    """(aircraft decoded so far, their track files)."""
    have, files = set(), sorted(glob.glob(os.path.join(RANKINGS, "tracks", "*.jsonl")))
    for f in files:
        with open(f[:-6] + ".txt") as g:
            have |= set(g.read().split())
    return have, files


def ranking(name: str, against: str | None, keep_events: bool) -> int:
    out = os.path.join(RANKINGS, name)
    os.makedirs(out, exist_ok=True)
    os.makedirs(os.path.join(RANKINGS, "tracks"), exist_ok=True)
    t0 = time.time()
    pairs, top, log = (os.path.join(out, x) for x in ("risk_pairs.csv", "top200.csv", "log.txt"))
    must(run([PY, "risk/collision_risk.py", PARQUET, "-o", os.path.join(out, "risk")], log), log)
    print(next((x for x in tail(log, 10 ** 6) if "pairs ranked" in x), tail(log)[0]))
    if not keep_events:
        os.remove(os.path.join(out, "risk_events.parquet"))
    with open(pairs) as f, open(top, "w") as g:
        g.writelines(line for _, line in zip(range(201), f))
    need = {r[h] for r in rows(top) for h in ("hex1", "hex2")}
    have, files = decoded()
    if need - have:
        batch = os.path.join(RANKINGS, "tracks", f"{name}_{int(t0)}")
        with open(batch + ".new", "w") as f:
            f.write("\n".join(sorted(need - have)) + "\n")
        print(f"decoding {len(need - have)} aircraft not decoded before (a few minutes)")
        unzip = subprocess.Popen(["unzip", "-p", RAW, MEMBER], stdout=subprocess.PIPE)
        untar = subprocess.Popen(["tar", "-xzOf", "-"], stdin=unzip.stdout, stdout=subprocess.PIPE)
        log2 = os.path.join(out, "extract.log")
        must(run([PYMODES, "-I", "verify/extract_tracks.py", "--icao-file", batch + ".new", "--compact", "--local-ref-s",
                  "600", "-o", batch + ".jsonl"], log2, stdin=untar.stdout), log2)
        if unzip.wait() or untar.wait():
            os.remove(batch + ".jsonl")
            sys.exit("the raw archive could not be read to its end")
        os.rename(batch + ".new", batch + ".txt")  # only now does the batch count as decoded
        files.append(batch + ".jsonl")
    tracks = os.path.join(out, "tracks.jsonl")
    with open(tracks, "wb") as g:
        for f in files:
            with open(f, "rb") as h:
                for line in h:
                    if json.loads(line).get("icao") in need:
                        g.write(line)
    log3 = os.path.join(out, "audit.txt")
    must(run([PYMODES, "-I", "verify/audit_pairs.py", top, tracks, "-o", os.path.join(out, "audit.csv")], log3), log3)
    os.remove(tracks)  # made from the files in rankings/tracks, so not worth keeping
    new = {(r["hex1"], r["hex2"]): r for r in rows(os.path.join(out, "audit.csv"))}
    last = os.path.join(RANKINGS, "last.txt")
    if against is None and os.path.exists(last):
        against = open(last).read().strip()
    old = {}
    if against and against != name:
        old = {(r["hex1"], r["hex2"]): r for r in rows(os.path.join(RANKINGS, against, "audit.csv"))}
    for col in ("check", "label"):
        print(f"\n{col:24s}" + (f"{against:>14s}" if old else "") + f"{name:>14s}")
        for v in sorted({r[col] for r in [*new.values(), *old.values()]}):
            n = [sum(r[col] == v for r in x.values()) for x in ([old, new] if old else [new])]
            print(f"{v:24s}" + "".join(f"{k:14d}" for k in n))
    if old:
        print(f"\n{len(new.keys() & old.keys())} of 200 pairs stay")
        for k in sorted(new.keys() ^ old.keys()):
            r = new.get(k) or old[k]
            print(f"  {'in ' if k in new else 'out'} {r['callsign1'] or k[0]} / {r['callsign2'] or k[1]}: "
                  f"rank {r['rank']}, {r['label']}, {r['check']}")
    with open(last, "w") as f:
        f.write(name)
    print(f"\n{time.time() - t0:.0f} s, files in {out}")
    return 0


def versions() -> int:
    code = 0
    for title, days, more in (("No peeking", DAYS, ["--live"]), ("Nov 21 to 24", DAYS, ["--details"]), ("Nights", NIGHTS, [])):
        print(f"\n== {title}", flush=True)
        args = [x for d in days for x in ("--day", *d)] + [x for d in TUNING + DAYS + NIGHTS if d not in days for x in ("--memory", *d)]
        code |= subprocess.run([PY, "-W", "ignore", "verify/kalman_compare.py", PARQUET, os.path.join(DATA, "kalman"), *args, *more],
                               cwd=REPO).returncode
    return code


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="what", required=True)
    sub.add_parser("tests")
    r = sub.add_parser("ranking")
    r.add_argument("name")
    r.add_argument("--against", default=None, help="an earlier NAME to compare with")
    r.add_argument("--keep-events", action="store_true", help="keep the 1 GB file of all evaluations")
    sub.add_parser("versions")
    a = ap.parse_args()
    if a.what == "tests":
        return tests()
    if a.what == "ranking":
        return ranking(a.name, a.against, a.keep_events)
    return versions()


if __name__ == "__main__":
    sys.exit(main())
