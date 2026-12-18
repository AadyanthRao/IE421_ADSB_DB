#!/usr/bin/env python3
"""Join the Parquet folders of consecutive recording pieces into one folder per day and receiver.

The professor's Dec 9 recording comes as 113 pieces per receiver of 1 min 44 s each;
tools/recordings.py converts each into its own Parquet folder. verify/fresh_test.py and
risk/collision_risk.py want one folder per day. This joins them:

    python3 tools/join_recordings.py WORK_DIR/recordings.csv --out JOINED_DIR
        [--receiver rx1] [--date 2026-12-09] [--dry-run]

One output folder per (local date of the piece's name time, receiver), e.g.
JOINED_DIR/20261209_rx1/, holding every table of the pieces in time order:

  - msg_id is renumbered so it keeps increasing with time across pieces (piece k's
    ids are shifted by the number of messages before it), in every table that has it.
    Readers rely on that: a time window is a msg_id range.
  - aircraft.parquet is merged the way db/load_parquet.py merges captures: earliest
    first_seen, latest last_seen, counts added, callsign, category and adsb_version
    from the latest piece that has one, non_icao if any piece says so.
  - messages keep their own times; the `ticks` column is each piece's own receiver
    counter and restarts at every piece (nothing downstream reads it).
  - Positions are decoded within each piece, so an aircraft's first position after a
    seam needs a fresh even/odd pair (usually within seconds).

Before writing it checks the seams: pieces must not overlap in time (a duplicate) and
the silence at each seam is reported. join.json records the pieces, offsets, seams and
totals. Only rows with status "converted" are used. Nothing is scored.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import sys

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

CENTRAL = dt.timezone(dt.timedelta(hours=-6))
AIRCRAFT = "aircraft.parquet"
MESSAGES = "messages.parquet"


def utc(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def groups(rows: list[dict], receiver: str | None, date: str | None) -> dict:
    """{(yyyymmdd, receiver): [rows in time order]} for converted radio pieces."""
    out: dict = {}
    for r in rows:
        if r["status"] != "converted" or not r["out_dir"] or not r["receiver"]:
            continue
        if receiver and r["receiver"] != receiver:
            continue
        start = utc(r["name_start_utc"] or r["start_utc"])
        day = start.astimezone(CENTRAL).strftime("%Y%m%d")
        if date and day != date.replace("-", ""):
            continue
        out.setdefault((day, r["receiver"]), []).append((start, r))
    return {k: [r for _, r in sorted(v, key=lambda x: x[0])] for k, v in sorted(out.items())}


def span(folder: str):
    """(n messages, first t ns, last t ns, max msg_id) of a piece."""
    pf = pq.ParquetFile(os.path.join(folder, MESSAGES))
    n = pf.metadata.num_rows
    if n == 0:
        return 0, None, None, 0
    t = pf.read(columns=["t", "msg_id"])
    tt = pc.cast(t.column("t"), pa.int64())
    return n, pc.min(tt).as_py(), pc.max(tt).as_py(), pc.max(t.column("msg_id")).as_py()


def merge_aircraft(tables: list[pa.Table]) -> pa.Table:
    import pandas as pd

    frames = []
    for k, t in enumerate(tables):
        frames.append(t.to_pandas().assign(_piece=k))
    d = pd.concat(frames, ignore_index=True)
    d = d.sort_values(["icao", "last_seen", "_piece"])
    g = d.groupby("icao", sort=True)
    out = pd.DataFrame({
        "icao": g.icao.first(),
        "icao_hex": g.icao_hex.first(),
        "first_seen": g.first_seen.min(),
        "last_seen": g.last_seen.max(),
        "n_messages": g.n_messages.sum(),
        "n_positions": g.n_positions.sum(),
        "callsign": g.callsign.last(),          # last non-null, pieces in last_seen order
        "category": g.category.last(),
        "adsb_version": g.adsb_version.last(),
        "non_icao": g.non_icao.any(),
    }).reset_index(drop=True)
    return pa.Table.from_pandas(out, schema=tables[0].schema, preserve_index=False)


def join(pieces: list[dict], out: str, dry_run: bool) -> dict:
    folders = [p["out_dir"] for p in pieces]
    for f in folders:
        if not os.path.exists(os.path.join(f, MESSAGES)):
            raise SystemExit(f"{f}: no {MESSAGES} (was it moved?)")
    info, offset, seams, prev_last = [], 0, [], None
    for p, f in zip(pieces, folders):
        n, first, last, max_id = span(f)
        if n and prev_last is not None:
            gap = (first - prev_last) / 1e9
            if gap < 0:
                raise SystemExit(f"{os.path.basename(f)} starts {-gap:.3f} s before the previous piece ends: "
                                 "overlapping pieces (a duplicate?)")
            seams.append(round(gap, 3))
        info.append({"source": p["source"], "folder": f, "messages": n, "msg_id_offset": offset,
                     "first_t": first, "last_t": last})
        offset += max_id
        prev_last = last if n else prev_last
    summary = {"pieces": len(pieces), "messages": sum(i["messages"] for i in info),
               "first_utc": _iso(min(i["first_t"] for i in info if i["first_t"] is not None)),
               "last_utc": _iso(max(i["last_t"] for i in info if i["last_t"] is not None)),
               "seam_gaps_s": {"max": max(seams, default=0.0), "median": sorted(seams)[len(seams) // 2] if seams else 0.0,
                               "over_60_s": sum(s > 60 for s in seams)}}
    if dry_run:
        return summary
    tmp = out + ".partial"
    os.makedirs(tmp, exist_ok=True)
    names = sorted({n for f in folders for n in os.listdir(f) if n.endswith(".parquet")})
    for name in names:
        if name == AIRCRAFT:
            continue
        writer = None
        for i, f in zip(info, folders):
            path = os.path.join(f, name)
            if not os.path.exists(path):
                continue
            pf = pq.ParquetFile(path)
            for g in range(pf.num_row_groups):
                t = pf.read_row_group(g)
                if "msg_id" in t.column_names and i["msg_id_offset"]:
                    k = t.column_names.index("msg_id")
                    shifted = pc.add(t.column(k), pa.scalar(i["msg_id_offset"], pa.uint64()))
                    t = t.set_column(k, t.schema.field(k), shifted)
                if writer is None:
                    writer = pq.ParquetWriter(os.path.join(tmp, name), t.schema, compression="zstd")
                writer.write_table(t.cast(writer.schema))
        if writer is not None:
            writer.close()
    ac = [pq.read_table(os.path.join(f, AIRCRAFT)) for f in folders if os.path.exists(os.path.join(f, AIRCRAFT))]
    if ac:
        pq.write_table(merge_aircraft(ac), os.path.join(tmp, AIRCRAFT), compression="zstd")
    with open(os.path.join(tmp, "join.json"), "w") as fh:
        json.dump({**summary, "pieces_detail": [{k: v for k, v in i.items() if k not in ("first_t", "last_t")}
                                                for i in info]}, fh, indent=1)
    if os.path.exists(out):
        raise SystemExit(f"{out} exists; remove it or choose another --out")
    os.rename(tmp, out)
    return summary


def _iso(ns: int) -> str:
    s, frac = divmod(ns, 1_000_000_000)
    return dt.datetime.fromtimestamp(s, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + f".{frac // 1_000_000:03d}Z"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("recordings_csv")
    ap.add_argument("--out", required=True)
    ap.add_argument("--receiver", default=None)
    ap.add_argument("--date", default=None, help="local (Central) date of the pieces, e.g. 2026-12-09")
    ap.add_argument("--dry-run", action="store_true", help="check the seams and report, write nothing")
    a = ap.parse_args()
    with open(a.recordings_csv, newline="") as f:
        rows = list(csv.DictReader(f))
    gs = groups(rows, a.receiver, a.date)
    if not gs:
        print("no converted radio pieces matched", file=sys.stderr)
        return 1
    os.makedirs(a.out, exist_ok=True)
    for (day, rx), pieces in gs.items():
        dest = os.path.join(a.out, f"{day}_{rx}")
        s = join(pieces, dest, a.dry_run)
        print(f"{day} {rx}: {s['pieces']} pieces, {s['messages']:,} messages, {s['first_utc']} to {s['last_utc']}; "
              f"seams: max {s['seam_gaps_s']['max']} s, {s['seam_gaps_s']['over_60_s']} over 60 s"
              + ("" if a.dry_run else f" -> {dest}"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
