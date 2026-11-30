#!/usr/bin/env python3
"""Check beast2parquet against the professor's pyModeS script, field by field.

    # 1. a small piece of the capture
    head -c 20000000 20261119093600_beast_binary.dat > head20MB.dat
    # 2. the professor's decoder (pymodesDecode.py, pointed at head20MB.dat) -> py.jsonl
    # 3. ours, with the raw counter kept so frames can be matched
    converter/build/beast2parquet head20MB.dat -o pq20 --ticks --start 2026-11-19T15:36:00Z
    # 4. compare
    python3 tools/compare_pymodes.py py.jsonl pq20

Frames are matched on (address, downlink format, time to 0.1 ms, n-th such
frame), since both decoders read the same frames in the same order.
"""

import json
import sys

import numpy as np
import pandas as pd
import pyarrow.parquet as pq


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 1
    jsonl, pqdir = sys.argv[1], sys.argv[2]
    py = pd.DataFrame([json.loads(l) for l in open(jsonl)])
    m = pq.read_table(f"{pqdir}/messages.parquet").to_pandas()
    if m.ticks.isna().all():
        print("messages.ticks is empty: rerun beast2parquet with --ticks")
        return 1
    print(f"pyModeS : {len(py):>10,} frames  {py.df.value_counts().sort_index().to_dict()}")
    print(f"ours    : {len(m):>10,} frames  {m.df.value_counts().sort_index().to_dict()}")
    m["hex"] = m.icao.map(lambda x: f"{x:06X}")
    m["key_ts"] = (m.ticks / 12e6).round(4)
    py["key_ts"] = py.timestamp.round(4)
    m["n"] = m.groupby(["hex", "df", "key_ts"]).cumcount()
    py["n"] = py.groupby(["icao", "df", "key_ts"]).cumcount()
    j = py.merge(m, left_on=["icao", "df", "key_ts", "n"], right_on=["hex", "df", "key_ts", "n"],
                 how="outer", indicator=True, suffixes=("_py", ""))
    print("matched :", j._merge.value_counts().to_dict())
    both = j[j._merge == "both"]

    def cmp(table, ours, theirs, tol=0.0):
        t = pq.read_table(f"{pqdir}/{table}.parquet").to_pandas()
        x = both.merge(t, on="msg_id", suffixes=("", "_t"))
        if theirs not in x:
            print(f"  {table}.{ours}: pyModeS has no '{theirs}'")
            return
        a, b = x[ours], x[theirs]
        ok = a.notna() & b.notna()
        if pd.api.types.is_string_dtype(a) or pd.api.types.is_string_dtype(b):
            agree = a[ok].astype(str).str.strip() == b[ok].astype(str).str.strip().str.rstrip("_").str.strip()
        else:
            agree = np.abs(a[ok].astype(float) - b[ok].astype(float)) <= tol
        print(f"  {table + '.' + ours:<28} vs {theirs:<14} both {ok.sum():>9,}  agree {100 * agree.mean():8.3f}%"
              f"  ours only {int((a.notna() & b.isna()).sum()):>7,}  pyModeS only {int((a.isna() & b.notna()).sum()):>7,}")

    cmp("identification", "callsign", "callsign")
    cmp("airborne_position", "alt_ft", "altitude", 0.5)
    cmp("airborne_position", "lat", "latitude", 1e-4)
    cmp("airborne_position", "lon", "longitude", 1e-4)
    cmp("velocity", "gs_kt", "groundspeed", 1.0)
    cmp("velocity", "track_deg", "track", 0.1)
    cmp("velocity", "vrate_fpm", "vertical_rate", 0.5)
    cmp("altitude_reply", "alt_ft", "altitude", 0.5)
    cmp("identity_reply", "squawk", "squawk")
    return 0


if __name__ == "__main__":
    sys.exit(main())
