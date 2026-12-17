#!/usr/bin/env python3
"""Create or upgrade the adsb schema by applying numbered migrations.

    python3 db/migrate.py --dsn "postgresql://user@localhost/adsb" [--status]

Migrations are the files db/migrations/NNNN_name.sql, applied in numeric
order. Each runs in its own transaction together with the row that records it
in adsb.schema_version, so a failing migration leaves the database at the
previous version. An advisory lock serialises concurrent runs (e.g. the live
ingester and a manual load starting at the same time).

db/schema.sql is the readable reference for the result; tests/test_db.py
checks that the migrations reproduce it exactly.
"""

import argparse
import os
import re
import sys

import psycopg2

HERE = os.path.dirname(os.path.abspath(__file__))
MIGRATIONS_DIR = os.path.join(HERE, "migrations")
LOCK_KEY = 421_0001  # arbitrary, constant: pg_advisory_xact_lock key for schema changes

BOOTSTRAP = """
CREATE SCHEMA IF NOT EXISTS adsb;
CREATE TABLE IF NOT EXISTS adsb.schema_version (
  version    integer     PRIMARY KEY,
  name       text        NOT NULL,
  applied_at timestamptz NOT NULL DEFAULT now()
);
"""


def available() -> list[tuple[int, str, str]]:
    """(version, name, path) of every migration file, in order."""
    out = []
    for f in os.listdir(MIGRATIONS_DIR):
        m = re.fullmatch(r"(\d{4})_(\w+)\.sql", f)
        if m:
            out.append((int(m.group(1)), m.group(2), os.path.join(MIGRATIONS_DIR, f)))
    out.sort()
    versions = [v for v, _, _ in out]
    if versions != list(range(1, len(versions) + 1)):
        raise RuntimeError(f"{MIGRATIONS_DIR}: migrations must be numbered 0001, 0002, ... without gaps")
    return out


def latest() -> int:
    return len(available())


def current_version(cur) -> int:
    """Highest applied migration; 0 for an empty database or one without schema_version."""
    cur.execute("SELECT to_regclass('adsb.schema_version') IS NOT NULL")
    if not cur.fetchone()[0]:
        return 0
    cur.execute("SELECT coalesce(max(version), 0) FROM adsb.schema_version")
    return cur.fetchone()[0]


def pending(cur) -> list[tuple[int, str, str]]:
    v = current_version(cur)
    return [m for m in available() if m[0] > v]


def migrate(conn, log=print) -> list[int]:
    """Apply every pending migration; returns the versions applied."""
    applied = []
    cur = conn.cursor()
    for version, name, path in available():
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
        cur.execute(BOOTSTRAP)
        if version <= current_version(cur):
            conn.commit()
            continue
        with open(path) as f:
            cur.execute(f.read())
        cur.execute("INSERT INTO adsb.schema_version (version, name) VALUES (%s, %s)", (version, name))
        conn.commit()
        log(f"schema: applied migration {version:04d}_{name}")
        applied.append(version)
    return applied


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dsn", default=os.environ.get("ADSB_DSN", "postgresql://postgres@localhost/postgres"))
    ap.add_argument("--status", action="store_true", help="only report the current and pending versions")
    a = ap.parse_args()

    conn = psycopg2.connect(a.dsn)
    try:
        cur = conn.cursor()
        if a.status:
            todo = pending(cur)
            print(f"schema version {current_version(cur)} of {latest()}")
            for v, name, _ in todo:
                print(f"  pending: {v:04d}_{name}")
            return 0
        if not migrate(conn):
            print(f"schema is up to date (version {latest()})")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
