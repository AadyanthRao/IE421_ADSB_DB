#!/usr/bin/env python3
"""Look up the model of every aircraft in a capture by its ICAO address.

    python3 tools/aircraft_types.py PARQUET_DIR/aircraft.parquet [MORE/aircraft.parquet ...] aircraft.csv.gz -o types.csv

Several captures (the fair test's days) give one table: an aircraft seen on more than
one day appears once.

aircraft.csv.gz is the public list behind tar1090 (about 9 MB, updated weekly):
    https://github.com/wiedehopf/tar1090-db/raw/refs/heads/csv/aircraft.csv.gz

Columns of types.csv: icao_hex, registration, type (ICAO code, e.g. B738), model,
broadcast (the category the aircraft sends), size, size_from.

size is one of
    large       over 75,000 lb: airliners, the biggest business jets
    medium      15,500 to 75,000 lb: business jets, small regional airliners
    light       under 15,500 lb
    helicopter
    other       gliders, drones, ground vehicles, fast military jets
    unknown
It is the category most aircraft of the same type send, as single aircraft are often
set up wrongly. Types with fewer than MIN_SAME senders, and aircraft missing from the
list, keep what they send themselves. Helicopters are recognised by type code first.

The list also names owners, many of them private people: that column is not read.
"""

from __future__ import annotations

import argparse
import sys

import pandas as pd

SIZE = {"A1": "light", "A2": "medium", "A3": "large", "A4": "large", "A5": "large", "A6": "other", "A7": "helicopter"}
MIN_SAME = 3
HELICOPTERS = set("""A109 A119 A139 A149 A169 A189 ALO2 ALO3 AS32 AS3B AS50 AS55 AS65 B06 B06T B105 B212 B222 B230
B407 B412 B427 B429 B430 B47G B47J B505 BK17 BRB2 CDUS EC20 EC25 EC30 EC35 EC45 EC55 EC75 EN28 EN48 EXPL EXEC G2CA GAZL
H12T H160 H2 H269 H43A H43B H46 H47 H500 H53 H53S H60 H64 HUCO KA32 KMAX LAMA LYNX MD52 MD60 MI8 NH90 PUMA R22 R44 R66
RVAL S274 S330 S51 S52 S55P S55T S58P S58T S61 S61R S62 S64 S65C S76 S92 TIGR UH1 UH1Y V22""".split())


def read_list(path) -> pd.DataFrame:
    d = pd.read_csv(path, sep=";", header=None, usecols=[0, 1, 2, 4], names=["icao_hex", "registration", "type", "model"],
                    dtype=str, quoting=3)
    return d.drop_duplicates("icao_hex")


def classify(aircraft: pd.DataFrame, known: pd.DataFrame) -> pd.DataFrame:
    """One row per aircraft. aircraft: icao_hex, category; known: read_list()."""
    a = pd.DataFrame({"icao_hex": aircraft.icao_hex.str.upper(), "broadcast": aircraft.category.astype("string")})
    a = a.sort_values("broadcast", na_position="last").drop_duplicates("icao_hex")
    a = a.merge(known, on="icao_hex", how="left")
    own = a.broadcast.map(SIZE)
    own[a.broadcast.str.match(r"[BC]\d").fillna(False).astype(bool)] = "other"
    sent = a[a.type.notna() & own.notna()].assign(size=own)
    usual = sent.groupby("type")["size"].agg(lambda s: s.value_counts().idxmax() if len(s) >= MIN_SAME else None)
    by_type = a.type.map(usual)
    a["size"] = by_type.fillna(own).fillna("unknown")
    a["size_from"] = by_type.notna().map({True: "type", False: "broadcast"}).where(a["size"] != "unknown", "")
    heli = a.type.isin(HELICOPTERS)
    a.loc[heli, ["size", "size_from"]] = ["helicopter", "type"]
    return a[["icao_hex", "registration", "type", "model", "broadcast", "size", "size_from"]]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("aircraft", nargs="+", help="aircraft.parquet of one or more captures")
    ap.add_argument("list", help="aircraft.csv.gz")
    ap.add_argument("-o", "--out", required=True)
    o = ap.parse_args()
    a = pd.concat([pd.read_parquet(p, columns=None) for p in o.aircraft], ignore_index=True)
    if "non_icao" in a:
        a = a[~a.non_icao.fillna(False).astype(bool)]      # made-up addresses: not in any registry
    t = classify(a, read_list(o.list))
    t.to_csv(o.out, index=False)
    print(f"{len(t)} aircraft, {t.type.notna().mean():.1%} with a type, {t.model.notna().mean():.1%} with a model name")
    print(t["size"].value_counts().to_string())
    own = t.broadcast.map(SIZE)
    print(f"size differs from what the aircraft sends: {(own.notna() & (own != t['size'])).sum()} of {own.notna().sum()}; "
          f"helicopters that do not say so: {((t['size'] == 'helicopter') & (t.broadcast != 'A7')).sum()}; "
          f"say helicopter but another type: {((t['size'] != 'helicopter') & (t.broadcast == 'A7')).sum()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
