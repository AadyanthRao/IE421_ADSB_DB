#!/usr/bin/env python3
"""Load a beast2parquet output directory into the PostgreSQL schema.

    python3 db/load_parquet.py PARQUET_DIR --dsn "postgresql://user@localhost/adsb"
                               [--init] [--reset] [--no-raw] [--no-post-load]

  --init          create the schema first (db/schema.sql; safe if it exists)
  --reset         DROP SCHEMA adsb CASCADE, then create it (deletes all loaded data)
  --no-raw        leave messages.raw NULL (saves ~15 bytes per message)
  --no-post-load  skip db/post_load.sql (foreign keys, indexes, ANALYZE)
  --exclude-df L  skip messages with these downlink formats, and their rows in
                  the per-kind tables, e.g. --exclude-df 0,4,11,16 drops the
                  short surveillance replies that carry no position (about 70%
                  of a capture's messages); the Parquet files keep everything

Each table is streamed in record batches through COPY ... FROM STDIN (CSV), so
memory stays flat whatever the capture size. aircraft rows are merged with
any already in the database (first_seen / last_seen / counts), so several
captures converted with consecutive --id-offset values can share one database.
"""

import argparse
import io
import os
import sys
import time

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv
import pyarrow.parquet as pq
import psycopg2

HERE = os.path.dirname(os.path.abspath(__file__))

# Load order: aircraft before messages, messages before the per-kind tables
# (only matters once post_load.sql has added the foreign keys).
CHILD_TABLES = [
    "identification", "airborne_position", "surface_position", "velocity",
    "altitude_reply", "identity_reply", "all_call", "emergency_status",
    "operational_status", "target_state", "comm_b", "mode_ac",
]

BATCH_ROWS = 500_000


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


class Exclusion:
    """msg_ids skipped because of --exclude-df, as a bitmap over the id range."""

    def __init__(self, messages_path: str, dfs: set[int]):
        self.dfs = dfs
        pf = pq.ParquetFile(messages_path)
        ids = pf.metadata.row_group(0).column(0).statistics
        self.lo = ids.min
        hi = max(pf.metadata.row_group(g).column(0).statistics.max for g in range(pf.metadata.num_row_groups))
        self.skip = np.zeros(hi - self.lo + 1, dtype=bool)
        self.count = 0

    def filter_messages(self, batch: pa.RecordBatch) -> pa.RecordBatch:
        df = batch.column(batch.schema.get_field_index("df"))
        drop = pc.fill_null(pc.is_in(df, pa.array(sorted(self.dfs), pa.int16())), False)
        ids = batch.column(0).to_numpy()
        d = drop.to_numpy(zero_copy_only=False)
        self.skip[ids[d] - self.lo] = True
        self.count += int(d.sum())
        return batch.filter(pc.invert(drop))

    def filter_child(self, batch: pa.RecordBatch) -> pa.RecordBatch:
        ids = batch.column(0).to_numpy()
        inside = (ids >= self.lo) & (ids < self.lo + len(self.skip))
        keep = np.ones(len(ids), dtype=bool)
        keep[inside] = ~self.skip[ids[inside] - self.lo]
        return batch.filter(pa.array(keep))


def copy_table(cur, path: str, table: str, no_raw: bool, target: str | None = None, row_filter=None) -> int:
    pf = pq.ParquetFile(path)
    names = pf.schema_arrow.names
    target = target or table
    collist = ", ".join(f'"{n}"' for n in names)
    sql = f"COPY {target} ({collist}) FROM STDIN WITH (FORMAT csv, HEADER false, NULL '')"
    rows = 0
    opts = pacsv.WriteOptions(include_header=False, quoting_style="needed")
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
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("parquet_dir")
    ap.add_argument("--dsn", default=os.environ.get("ADSB_DSN", "postgresql://postgres@localhost/postgres"))
    ap.add_argument("--init", action="store_true")
    ap.add_argument("--reset", action="store_true")
    ap.add_argument("--no-raw", action="store_true")
    ap.add_argument("--no-post-load", action="store_true")
    ap.add_argument("--exclude-df", default="", help="comma-separated downlink formats to skip, e.g. 0,4,11,16")
    ap.add_argument("--note", default=None, help="free text stored in adsb.capture.notes")
    a = ap.parse_args()

    d = a.parquet_dir
    if not os.path.exists(os.path.join(d, "messages.parquet")):
        print(f"{d}: no messages.parquet (is this a beast2parquet output directory?)", file=sys.stderr)
        return 1

    conn = psycopg2.connect(a.dsn)
    conn.autocommit = False
    cur = conn.cursor()
    if a.reset:
        cur.execute("DROP SCHEMA IF EXISTS adsb CASCADE")
    if a.reset or a.init:
        cur.execute(open(os.path.join(HERE, "schema.sql")).read())
    cur.execute("SET search_path = adsb, public")
    t0 = time.time()

    # aircraft: stage, then merge with existing rows
    cur.execute("CREATE TEMP TABLE aircraft_in (LIKE adsb.aircraft) ON COMMIT DROP")
    n = copy_table(cur, os.path.join(d, "aircraft.parquet"), "aircraft", a.no_raw, target="aircraft_in")
    cur.execute("""
        INSERT INTO aircraft SELECT * FROM aircraft_in
        ON CONFLICT (icao) DO UPDATE SET
          first_seen   = LEAST(aircraft.first_seen, EXCLUDED.first_seen),
          last_seen    = GREATEST(aircraft.last_seen, EXCLUDED.last_seen),
          n_messages   = aircraft.n_messages + EXCLUDED.n_messages,
          n_positions  = aircraft.n_positions + EXCLUDED.n_positions,
          callsign     = CASE WHEN EXCLUDED.last_seen >= aircraft.last_seen
                              THEN COALESCE(EXCLUDED.callsign, aircraft.callsign) ELSE aircraft.callsign END,
          category     = COALESCE(EXCLUDED.category, aircraft.category),
          adsb_version = COALESCE(EXCLUDED.adsb_version, aircraft.adsb_version),
          non_icao     = aircraft.non_icao OR EXCLUDED.non_icao
    """)
    print(f"  aircraft           {n:>12,}")

    excl = None
    if a.exclude_df:
        excl = Exclusion(os.path.join(d, "messages.parquet"), {int(x) for x in a.exclude_df.split(",")})
    n = copy_table(cur, os.path.join(d, "messages.parquet"), "messages", a.no_raw,
                   row_filter=excl.filter_messages if excl else None)
    print(f"  messages           {n:>12,}" + (f"   ({excl.count:,} skipped: DF {a.exclude_df})" if excl else ""))
    for t in CHILD_TABLES:
        p = os.path.join(d, f"{t}.parquet")
        if os.path.exists(p):
            n = copy_table(cur, p, t, a.no_raw, row_filter=excl.filter_child if excl else None)
            print(f"  {t:<18} {n:>12,}")

    # provenance
    cur.execute("SELECT min(msg_id), max(msg_id) FROM messages WHERE msg_id >= %s",
                (pq.read_table(os.path.join(d, "messages.parquet"), columns=["msg_id"]).column(0)[0].as_py(),))
    lo, hi = cur.fetchone()
    cur.execute("SELECT min(t), max(t) FROM messages WHERE msg_id BETWEEN %s AND %s", (lo, hi))
    t_lo, t_hi = cur.fetchone()
    cur.execute("INSERT INTO capture (source_file, first_msg_id, last_msg_id, start_time, end_time, notes) "
                "VALUES (%s, %s, %s, %s, %s, %s)", (os.path.abspath(d), lo, hi, t_lo, t_hi, a.note))
    conn.commit()
    print(f"loaded in {time.time() - t0:.1f} s")

    if not a.no_post_load:
        t1 = time.time()
        conn.autocommit = True
        cur.execute(open(os.path.join(HERE, "post_load.sql")).read())
        print(f"post-load (foreign keys, indexes, ANALYZE) in {time.time() - t1:.1f} s")
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
