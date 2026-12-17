#!/usr/bin/env python3
"""Load a beast2parquet output directory into the PostgreSQL schema.

    python3 db/load_parquet.py PARQUET_DIR --dsn "postgresql://user@localhost/adsb"
                               [--init] [--reset] [--replace] [--dry-run]
                               [--no-raw] [--no-post-load] [--exclude-df L] [--note TEXT]

  --init          create or upgrade the schema first (applies the pending
                  migrations in db/migrations; safe to repeat)
  --reset         DROP SCHEMA adsb CASCADE, then create it (deletes all loaded data)
  --replace       if this capture is already loaded, delete it and load it again
  --dry-run       report what would be loaded (rows per table, msg_id range,
                  time span, whether it is already in the database); write nothing
  --no-raw        leave messages.raw NULL (saves ~15 bytes per message)
  --no-post-load  skip db/post_load.sql (foreign keys, indexes, ANALYZE)
  --exclude-df L  skip messages with these downlink formats, and their rows in
                  the per-kind tables, e.g. --exclude-df 0,4,11,16 drops the
                  short surveillance replies that carry no position (about 70%
                  of a capture's messages); the Parquet files keep everything
  --note TEXT     free text stored in adsb.capture.notes

Safe re-runs. A capture is identified by its msg_id range (beast2parquet
--id-offset). Before writing, the loader compares that range with the capture
rows and messages already in the database:
  * not present                  -> loaded
  * the same capture is present  -> skipped (exit 0), or with --replace
                                    deleted and reloaded
  * only part of it is present   -> aborted (exit 1), or with --replace the
    (e.g. its first hours)          part is deleted and the whole loaded
  * overlaps a different capture -> aborted (exit 1): re-convert with a free
                                    --id-offset
Everything for one load (the delete of a replaced capture, aircraft, messages,
per-kind tables, the capture row) is one transaction: a failure leaves the
database exactly as it was.

Each table is streamed in record batches through COPY ... FROM STDIN (CSV), so
memory stays flat whatever the capture size. Each capture's aircraft rows are
kept in capture_aircraft and the aircraft totals (first_seen / last_seen /
counts / latest callsign) are rebuilt from them, so several captures converted
with consecutive --id-offset values can share one database, in any load order.
"""

import argparse
import io
import os
import sys
import time
from dataclasses import dataclass, field

import numpy as np
import psycopg2
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv
import pyarrow.dataset as pads
import pyarrow.parquet as pq

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import migrate  # noqa: E402

# Load order: aircraft before messages, messages before the per-kind tables
# (only matters once post_load.sql has added the foreign keys). Deletes go in
# the reverse order.
CHILD_TABLES = [
    "identification", "airborne_position", "surface_position", "velocity",
    "altitude_reply", "identity_reply", "all_call", "emergency_status",
    "operational_status", "target_state", "comm_b", "mode_ac",
]
AIRCRAFT_COLS = ("icao, icao_hex, first_seen, last_seen, n_messages, n_positions, "
                 "callsign, category, adsb_version, non_icao")

BATCH_ROWS = 500_000
PROGRESS_SECONDS = 15        # interim progress line for tables that take longer than this
LOAD_LOCK_KEY = 421_0002     # pg_advisory_xact_lock key: one load at a time per database
FK_DROP_THRESHOLD = 1_000_000  # --replace of more msg_ids than this drops the per-kind foreign keys first


# ---------------------------------------------------------------- the capture on disk

def column_range(pf: pq.ParquetFile, column: str):
    """(min, max) of a column, from the row-group statistics when present."""
    idx = pf.schema_arrow.get_field_index(column)
    md = pf.metadata
    stats = [md.row_group(g).column(idx).statistics for g in range(md.num_row_groups)]
    if stats and all(s is not None and s.has_min_max for s in stats):
        return min(s.min for s in stats), max(s.max for s in stats)
    mm = pc.min_max(pf.read(columns=[column]).column(0))
    return mm["min"].as_py(), mm["max"].as_py()


@dataclass
class Capture:
    """What a beast2parquet output directory holds, read from Parquet metadata."""
    path: str
    lo: int                      # msg_id range
    hi: int
    t_min: object                # datetime (UTC) of the first and last message
    t_max: object
    rows: dict = field(default_factory=dict)   # table -> rows in its Parquet file

    @classmethod
    def read(cls, d: str) -> "Capture":
        m = pq.ParquetFile(os.path.join(d, "messages.parquet"))
        lo, hi = column_range(m, "msg_id")
        # truncated to microseconds, like the values COPY stores
        t_min, t_max = (t.floor("us").to_pydatetime() if hasattr(t, "floor") else t for t in column_range(m, "t"))
        rows = {}
        for t in ["aircraft", "messages"] + CHILD_TABLES:
            p = os.path.join(d, f"{t}.parquet")
            if os.path.exists(p):
                rows[t] = pq.ParquetFile(p).metadata.num_rows
        return cls(os.path.abspath(d), lo, hi, t_min, t_max, rows)

    def file(self, table: str) -> str:
        return os.path.join(self.path, f"{table}.parquet")


class Exclusion:
    """msg_ids skipped because of --exclude-df, as a bitmap over the capture's id range.

    Built up front from the messages' df column, so messages and per-kind
    tables are filtered the same way (and --dry-run can count them).
    """

    def __init__(self, cap: Capture, dfs: set[int]):
        self.dfs = dfs
        self.lo = cap.lo
        self.skip = np.zeros(cap.hi - cap.lo + 1, dtype=bool)
        wanted = pa.array(sorted(dfs), pa.int16())
        for batch in pq.ParquetFile(cap.file("messages")).iter_batches(BATCH_ROWS, columns=["msg_id", "df"]):
            drop = pc.fill_null(pc.is_in(batch.column(1), wanted), False).to_numpy(zero_copy_only=False)
            self.skip[batch.column(0).to_numpy()[drop] - self.lo] = True
        self.count = int(self.skip.sum())

    def keep(self, ids: np.ndarray) -> np.ndarray:
        inside = (ids >= self.lo) & (ids < self.lo + len(self.skip))
        keep = np.ones(len(ids), dtype=bool)
        keep[inside] = ~self.skip[ids[inside] - self.lo]
        return keep

    def filter(self, batch: pa.RecordBatch) -> pa.RecordBatch:
        return batch.filter(pa.array(self.keep(batch.column(0).to_numpy())))

    def rows_kept(self, path: str) -> int:
        return sum(int(self.keep(b.column(0).to_numpy()).sum())
                   for b in pq.ParquetFile(path).iter_batches(BATCH_ROWS, columns=["msg_id"]))


def rows_to_load(cap: Capture, excl: Exclusion | None) -> dict:
    """Rows each table will receive (aircraft rows are merged, not appended)."""
    if excl is None:
        return dict(cap.rows)
    out = {"aircraft": cap.rows["aircraft"], "messages": cap.rows["messages"] - excl.count}
    for t in CHILD_TABLES:
        if t in cap.rows:
            out[t] = excl.rows_kept(cap.file(t)) if cap.rows[t] else 0
    return out


# ---------------------------------------------------------------- COPY

def to_pg_batch(batch: pa.RecordBatch, no_raw: bool) -> pa.RecordBatch:
    """Make a batch CSV-writable in a form COPY understands."""
    cols, names = [], []
    for name, col in zip(batch.schema.names, batch.columns):
        t = col.type
        if pa.types.is_binary(t):
            if no_raw:
                col = pa.nulls(len(col), pa.string())
            else:
                # bytea hex input: \x0102...
                col = pa.array([None if b is None else "\\x" + b.hex() for b in col.to_pylist()], pa.string())
        elif pa.types.is_unsigned_integer(t):
            col = pc.cast(col, pa.int64())
        elif pa.types.is_timestamp(t):
            # PostgreSQL keeps microseconds (Arrow's %S includes the fraction).
            col = pc.strftime(pc.cast(col, pa.timestamp("us", "UTC"), safe=False), format="%Y-%m-%d %H:%M:%S+00")
        cols.append(col)
        names.append(name)
    return pa.RecordBatch.from_arrays(cols, names=names)


def rate(n: int, dt: float) -> str:
    r = n / dt if dt > 0 else 0.0
    return f"{r / 1e6:.2f} M rows/s" if r >= 1e6 else f"{r:,.0f} rows/s"


def copy_table(cur, path: str, table: str, no_raw: bool, target: str | None = None, row_filter=None) -> int:
    """Stream one Parquet file into a table; prints interim progress for long tables."""
    pf = pq.ParquetFile(path)
    names = pf.schema_arrow.names
    target = target or table
    collist = ", ".join(f'"{n}"' for n in names)
    sql = f"COPY {target} ({collist}) FROM STDIN WITH (FORMAT csv, HEADER false, NULL '')"
    rows = 0
    opts = pacsv.WriteOptions(include_header=False, quoting_style="needed")
    t0 = last = time.time()
    for batch in pf.iter_batches(batch_size=BATCH_ROWS):
        if row_filter is not None:
            batch = row_filter(batch)
            if batch.num_rows == 0:
                continue
        buf = io.BytesIO()
        pacsv.write_csv(to_pg_batch(batch, no_raw), buf, write_options=opts)
        buf.seek(0)
        cur.copy_expert(sql, buf)
        rows += batch.num_rows
        now = time.time()
        if now - last >= PROGRESS_SECONDS:
            print(f"  {table:<18} {rows:>12,}   ... {rate(rows, now - t0)}", flush=True)
            last = now
    return rows


def load_table(cur, cap: Capture, table: str, no_raw: bool, excl: Exclusion | None) -> int:
    t0 = time.time()
    n = copy_table(cur, cap.file(table), table, no_raw, row_filter=excl.filter if excl else None)
    dt = time.time() - t0
    extra = f"   ({excl.count:,} skipped: DF {','.join(map(str, sorted(excl.dfs)))})" \
        if excl and table == "messages" else ""
    print(f"  {table:<18} {n:>12,}   {dt:6.1f} s  {rate(n, dt):>16}{extra}", flush=True)
    return n


# ---------------------------------------------------------------- what is already loaded

@dataclass
class Existing:
    status: str                  # "new", "loaded", "partial" or "conflict"
    capture: dict | None = None  # the matching capture row ("loaded", "partial")
    reason: str = ""             # explanation ("partial", "conflict")


def is_partial(cur, cap: Capture, c: dict) -> bool:
    """Whether capture row c covers only part of cap (say, its first hours).

    The loader records the whole Parquet range. Older versions recorded the
    first and last message actually loaded, so with --exclude-df a complete
    capture can also be narrower: then every message outside the recorded range
    has a downlink format that was excluded, i.e. that the database does not
    hold for this capture.
    """
    if (c["first_msg_id"], c["last_msg_id"]) == (cap.lo, cap.hi):
        return False
    mid = pads.field("msg_id")
    outside = (mid < c["first_msg_id"]) | (mid > c["last_msg_id"])
    seen = set()
    for b in pads.dataset(cap.file("messages")).to_batches(columns=["df"], filter=outside):
        for df in set(b.column(0).unique().to_pylist()) - seen:
            seen.add(df)
            cur.execute("SELECT EXISTS (SELECT 1 FROM adsb.messages WHERE msg_id BETWEEN %s AND %s "
                        "AND df IS NOT DISTINCT FROM %s)", (c["first_msg_id"], c["last_msg_id"], df))
            if cur.fetchone()[0]:
                return True
    return False


def find_existing(cur, cap: Capture) -> Existing:
    """Compare the capture's msg_id range with what the database holds.

    The same capture is recognised by its capture row: the only one that
    overlaps the range, lying inside it, with a start time inside the
    capture's time span. If that row covers only part of the capture, the rest
    is not in the database: see is_partial.
    """
    cur.execute("SELECT capture_id, source_file, first_msg_id, last_msg_id, start_time, end_time, loaded_at "
                "FROM adsb.capture WHERE first_msg_id <= %s AND last_msg_id >= %s ORDER BY capture_id",
                (cap.hi, cap.lo))
    cols = [d[0] for d in cur.description]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    if len(rows) == 1:
        c = rows[0]
        if cap.lo <= c["first_msg_id"] and c["last_msg_id"] <= cap.hi and \
                (c["start_time"] is None or cap.t_min <= c["start_time"] <= cap.t_max):
            if not is_partial(cur, cap, c):
                return Existing("loaded", c)
            return Existing("partial", c, reason=(
                f"only part of {cap.path} (msg_id {cap.lo}..{cap.hi}) is loaded, as capture {c['capture_id']} "
                f"(msg_id {c['first_msg_id']}..{c['last_msg_id']}, {c['source_file']}).\n"
                "Use --replace to delete that part and load the whole capture."))

    if rows:
        listed = "; ".join(f"capture {c['capture_id']} (msg_id {c['first_msg_id']}..{c['last_msg_id']}, "
                           f"from {c['start_time']:%Y-%m-%d %H:%M:%S} UTC, {c['source_file']})" for c in rows)
        what = f"overlaps a different capture: {listed}"
    else:
        cur.execute("SELECT count(*) FROM adsb.messages WHERE msg_id BETWEEN %s AND %s", (cap.lo, cap.hi))
        n = cur.fetchone()[0]
        if not n:
            return Existing("new")
        what = f"contains {n:,} messages that no capture row accounts for"
    cur.execute("SELECT greatest((SELECT max(last_msg_id) FROM adsb.capture), (SELECT max(msg_id) FROM adsb.messages))")
    top = cur.fetchone()[0]
    return Existing("conflict", reason=(
        f"msg_id range {cap.lo}..{cap.hi} of {cap.path} {what}.\n"
        f"Every capture needs its own msg_id range: convert it again with beast2parquet --id-offset {top} "
        f"(the highest msg_id in use is {top})."))


def legacy_replace_problem(cur, old: dict) -> str | None:
    """Why a capture cannot be replaced exactly, if it predates per-capture aircraft summaries."""
    cur.execute("SELECT applied_at FROM adsb.schema_version WHERE version = 2")
    v2 = cur.fetchone()[0]
    if old["loaded_at"] >= v2:
        return None
    cur.execute("SELECT count(*) FROM adsb.capture WHERE loaded_at < %s", (v2,))
    if cur.fetchone()[0] <= 1:
        return None   # migration 0002 backfilled its summary exactly
    return (f"capture {old['capture_id']} was loaded before per-capture aircraft summaries existed "
            "(migration 0002), together with other captures, so its share of the aircraft totals is unknown. "
            "Load the captures into a fresh database (--reset) instead.")


# ---------------------------------------------------------------- writing

def delete_range(cur, lo: int, hi: int) -> tuple[int, int]:
    """Delete msg_id lo..hi from every table, children first. Returns (messages, per-kind rows).

    Deleting a message makes PostgreSQL check each per-kind table's foreign
    key, one query per table per row: about 75 us a message, nearly an hour
    for a 40 M message capture. For large ranges the per-kind foreign keys are
    dropped instead (inside the load transaction, so a failure restores them)
    and post_load.sql adds them back, validating them in one pass.
    """
    if hi - lo + 1 > FK_DROP_THRESHOLD:
        for t in CHILD_TABLES:
            cur.execute(f"ALTER TABLE adsb.{t} DROP CONSTRAINT IF EXISTS {t}_msg_fk")
        print("  (per-kind foreign keys dropped for the delete; post_load.sql adds them back)")
    children = 0
    for t in reversed(CHILD_TABLES):
        cur.execute(f"DELETE FROM adsb.{t} WHERE msg_id BETWEEN %s AND %s", (lo, hi))
        children += cur.rowcount
    cur.execute("DELETE FROM adsb.messages WHERE msg_id BETWEEN %s AND %s", (lo, hi))
    return cur.rowcount, children


def refresh_aircraft(cur) -> None:
    """Rebuild the aircraft rows listed in temp table touched from capture_aircraft.

    Totals are summed, times are min / max, and callsign / category /
    adsb_version come from the most recent capture (by last_seen) that has
    one. Aircraft left without any capture (their only capture was replaced
    by one that no longer contains them) are deleted; they have no messages.
    """
    latest = "(array_agg({0} ORDER BY last_seen DESC, capture_id DESC) FILTER (WHERE {0} IS NOT NULL))[1]"
    cur.execute(f"""
        INSERT INTO adsb.aircraft ({AIRCRAFT_COLS})
        SELECT icao, min(icao_hex), min(first_seen), max(last_seen),
               sum(n_messages)::bigint, sum(n_positions)::bigint,
               {latest.format('callsign')}, {latest.format('category')}, {latest.format('adsb_version')},
               bool_or(non_icao)
        FROM adsb.capture_aircraft
        WHERE icao IN (SELECT icao FROM touched)
        GROUP BY icao
        ON CONFLICT (icao) DO UPDATE SET
          first_seen = EXCLUDED.first_seen, last_seen = EXCLUDED.last_seen,
          n_messages = EXCLUDED.n_messages, n_positions = EXCLUDED.n_positions,
          callsign = EXCLUDED.callsign, category = EXCLUDED.category,
          adsb_version = EXCLUDED.adsb_version, non_icao = EXCLUDED.non_icao
    """)
    cur.execute("""
        DELETE FROM adsb.aircraft a
        WHERE a.icao IN (SELECT icao FROM touched)
          AND NOT EXISTS (SELECT 1 FROM adsb.capture_aircraft ca WHERE ca.icao = a.icao)
    """)


def load(cur, cap: Capture, a, excl: Exclusion | None, replace: dict | None) -> dict:
    """One capture, inside the caller's transaction. Returns a summary for the final report."""
    cur.execute("CREATE TEMP TABLE touched (icao integer PRIMARY KEY) ON COMMIT DROP")
    if replace:
        cid = replace["capture_id"]
        cur.execute("INSERT INTO touched SELECT icao FROM adsb.capture_aircraft WHERE capture_id = %s", (cid,))
        t0 = time.time()
        n_msg, n_child = delete_range(cur, cap.lo, cap.hi)
        cur.execute("DELETE FROM adsb.capture WHERE capture_id = %s", (cid,))  # cascades to capture_aircraft
        print(f"replacing capture {cid}: deleted {n_msg:,} messages and {n_child:,} per-kind rows "
              f"in {time.time() - t0:.1f} s", flush=True)

    cur.execute("INSERT INTO adsb.capture (source_file, first_msg_id, last_msg_id, start_time, end_time, notes) "
                "VALUES (%s, %s, %s, %s, %s, %s) RETURNING capture_id",
                (cap.path, cap.lo, cap.hi, cap.t_min, cap.t_max, a.note))
    capture_id = cur.fetchone()[0]

    # aircraft: this capture's own rows go to capture_aircraft, then the totals
    # of every aircraft it touches are rebuilt (before the messages, which
    # reference aircraft once post_load.sql has added the foreign keys)
    t0 = time.time()
    cur.execute("CREATE TEMP TABLE aircraft_in (LIKE adsb.aircraft) ON COMMIT DROP")
    n_ac = copy_table(cur, cap.file("aircraft"), "aircraft", a.no_raw, target="aircraft_in")
    cur.execute(f"INSERT INTO adsb.capture_aircraft (capture_id, {AIRCRAFT_COLS}) "
                f"SELECT %s, {AIRCRAFT_COLS} FROM aircraft_in", (capture_id,))
    cur.execute("SELECT count(*) FROM aircraft_in i WHERE NOT EXISTS (SELECT 1 FROM adsb.aircraft a WHERE a.icao = i.icao)")
    n_new = cur.fetchone()[0]
    cur.execute("INSERT INTO touched SELECT icao FROM aircraft_in ON CONFLICT DO NOTHING")
    refresh_aircraft(cur)
    dt = time.time() - t0
    print(f"  {'aircraft':<18} {n_ac:>12,}   {dt:6.1f} s  {rate(n_ac, dt):>16}", flush=True)

    loaded = {"messages": load_table(cur, cap, "messages", a.no_raw, excl)}
    for t in CHILD_TABLES:
        if t in cap.rows:
            loaded[t] = load_table(cur, cap, t, a.no_raw, excl)
    return {"capture_id": capture_id, "aircraft": n_ac, "new_aircraft": n_new, "rows": loaded}


# ---------------------------------------------------------------- reporting

def describe(cap: Capture) -> list[str]:
    span = (cap.t_max - cap.t_min).total_seconds()
    return [f"  source     {cap.path}",
            f"  msg_id     {cap.lo}..{cap.hi} ({cap.hi - cap.lo + 1:,} ids)",
            (f"  time       {cap.t_min:%Y-%m-%d %H:%M:%S} .. {cap.t_max:%Y-%m-%d %H:%M:%S} UTC "
             f"({span / 3600:.2f} h)")]


def dry_run(a, cap: Capture, excl: Exclusion | None) -> int:
    print("dry run: nothing will be written")
    print("\n".join(describe(cap)))
    try:
        conn = psycopg2.connect(a.dsn)
    except psycopg2.OperationalError as e:
        print(f"  database   cannot connect ({str(e).strip().splitlines()[0]}); presence unknown")
        conn = None
    if conn is not None:
        try:
            conn.set_session(readonly=True)
            cur = conn.cursor()
            v, top = migrate.current_version(cur), migrate.latest()
            cur.execute("SELECT to_regclass('adsb.capture') IS NOT NULL")
            has_schema = cur.fetchone()[0]
            if a.reset:
                print("  database   --reset would delete the adsb schema and everything in it")
            elif not has_schema:
                print(f"  database   no adsb schema yet: --init would create it (version {top})")
            else:
                todo = ", ".join(f"{n:04d}_{name}" for n, name, _ in migrate.pending(cur))
                print(f"  database   schema version {v} of {top}" + (f"; --init would apply {todo}" if todo else ""))
            if has_schema and not a.reset:
                ex = find_existing(cur, cap)
                if ex.status == "new":
                    print("  status     not loaded yet: would be loaded as a new capture")
                elif ex.status == "partial":
                    print("  status     PARTLY LOADED, " + (
                        "the loaded part would be deleted and the whole loaded (--replace)" if a.replace
                        else "the load would abort") + ":\n" + "\n".join(
                        "             " + line for line in ex.reason.splitlines()))
                elif ex.status == "loaded":
                    c = ex.capture
                    act = "would be deleted and loaded again (--replace)" if a.replace else \
                        "would be skipped (use --replace to load it again)"
                    print(f"  status     already loaded as capture {c['capture_id']} "
                          f"(loaded {c['loaded_at']:%Y-%m-%d %H:%M:%S}): {act}")
                else:
                    print("  status     CONFLICT, the load would abort:\n" + "\n".join(
                        "             " + line for line in ex.reason.splitlines()))
        finally:
            conn.close()
    print("  rows per table" + (f" (after --exclude-df {a.exclude_df})" if excl else "") + ":")
    for t, n in rows_to_load(cap, excl).items():
        print(f"  {t:<18} {n:>12,}" + ("   (merged into aircraft)" if t == "aircraft" else ""))
    return 0


# ---------------------------------------------------------------- main

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("parquet_dir")
    ap.add_argument("--dsn", default=os.environ.get("ADSB_DSN", "postgresql://postgres@localhost/postgres"))
    ap.add_argument("--init", action="store_true")
    ap.add_argument("--reset", action="store_true")
    ap.add_argument("--replace", action="store_true", help="delete and reload this capture if it is already loaded")
    ap.add_argument("--dry-run", action="store_true", help="report what would be loaded; write nothing")
    ap.add_argument("--no-raw", action="store_true")
    ap.add_argument("--no-post-load", action="store_true")
    ap.add_argument("--exclude-df", default="", help="comma-separated downlink formats to skip, e.g. 0,4,11,16")
    ap.add_argument("--note", default=None, help="free text stored in adsb.capture.notes")
    a = ap.parse_args(argv)

    d = a.parquet_dir
    if not os.path.exists(os.path.join(d, "messages.parquet")):
        print(f"{d}: no messages.parquet (is this a beast2parquet output directory?)", file=sys.stderr)
        return 1
    if pq.ParquetFile(os.path.join(d, "messages.parquet")).metadata.num_rows == 0:
        print(f"{d}: no messages; nothing to load")
        return 0
    cap = Capture.read(d)
    excl = Exclusion(cap, {int(x) for x in a.exclude_df.split(",")}) if a.exclude_df else None
    if a.dry_run:
        return dry_run(a, cap, excl)

    conn = psycopg2.connect(a.dsn)
    try:
        # Closing without a commit rolls back: a failure (or a skip) anywhere
        # below leaves the data exactly as it was.
        return run(conn, a, cap, excl)
    finally:
        conn.close()


def run(conn, a, cap: Capture, excl: Exclusion | None) -> int:
    cur = conn.cursor()
    # Schema changes are committed on their own, before the load transaction.
    if a.reset:
        cur.execute("DROP SCHEMA IF EXISTS adsb CASCADE")
        conn.commit()
    if a.reset or a.init:
        migrate.migrate(conn)
    v, top = migrate.current_version(cur), migrate.latest()
    if v != top:
        why = "is newer than this loader" if v > top else \
            "needs upgrading: run with --init (or python3 db/migrate.py)"
        print(f"database schema version {v}, loader expects {top}: the database {why}", file=sys.stderr)
        return 1
    cur.execute("SET search_path = adsb, public")
    conn.commit()

    t0 = time.time()
    cur.execute("SELECT pg_advisory_xact_lock(%s)", (LOAD_LOCK_KEY,))
    ex = find_existing(cur, cap)
    if ex.status == "conflict" or (ex.status == "partial" and not a.replace):
        print(ex.reason, file=sys.stderr)
        return 1
    if ex.status == "loaded" and not a.replace:
        c = ex.capture
        print(f"{cap.path}: already loaded as capture {c['capture_id']} (msg_id "
              f"{c['first_msg_id']}..{c['last_msg_id']}, loaded {c['loaded_at']:%Y-%m-%d %H:%M:%S}); "
              "skipped. Use --replace to load it again.")
        return 0
    if ex.capture:
        problem = legacy_replace_problem(cur, ex.capture)
        if problem:
            print(problem, file=sys.stderr)
            return 1
    s = load(cur, cap, a, excl, ex.capture)
    conn.commit()

    dt = time.time() - t0
    total = sum(s["rows"].values())
    print(f"loaded in {dt:.1f} s")
    print(f"capture {s['capture_id']}: msg_id {cap.lo}..{cap.hi}, "
          f"{cap.t_min:%Y-%m-%d %H:%M:%S} .. {cap.t_max:%Y-%m-%d %H:%M:%S} UTC; "
          f"{s['rows']['messages']:,} messages, {total - s['rows']['messages']:,} per-kind rows "
          f"({rate(total, dt)}); {s['aircraft']:,} aircraft ({s['new_aircraft']:,} new)")

    if not a.no_post_load:
        t1 = time.time()
        conn.autocommit = True
        with open(os.path.join(HERE, "post_load.sql")) as f:
            cur.execute(f.read())
        print(f"post-load (foreign keys, indexes, ANALYZE) in {time.time() - t1:.1f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
