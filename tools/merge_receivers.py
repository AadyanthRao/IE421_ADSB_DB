#!/usr/bin/env python3
"""Merge two receivers' Parquet folders of the same recording into one, without duplicates.

The professor's recordings have two antennas (rx1, rx2) seeing the same sky. Each
aircraft's message is often heard by both. Merging gives fewer gaps per aircraft;
the duplicates must go, or every such message would count twice.

    python3 tools/merge_receivers.py RX1_DIR RX2_DIR --out MERGED_DIR [--check-only]
        [--window-ms AUTO] [--max-offset-s 1.0] [--shift]

Rules, fixed in advance:

  - Both folders must hold the same tables with the same columns (same converter).
  - Messages are compared by CONTENT: address, DF, type code and every decoded field
    of the message's rows in the other tables, except those that depend on what the
    receiver heard before (lat, lon, pos_method). Our conversions don't keep the raw
    bytes (beast2parquet --raw is off in run_pipeline.sh), and frames with the same
    bytes decode to the same content. Values are hashed the same way whether or not
    a column has nulls elsewhere in its file.
  - Clock offset: over DF 17/18 messages whose content occurs exactly once in each
    receiver, the median of (rx2 time - rx1 time) per 60 s of rx1 time, joined by
    straight lines and carried on past the ends. It follows drift between the two
    clocks and steps at the seams of joined pieces. rx2's times are put on rx1's
    clock. If the median offset is over --max-offset-s (default 1 s) the merge is
    refused unless --shift; if under 90% of matched frames lie within 5 ms of the
    offset, it is refused.
  - rx1 is kept whole. An rx2 message is a duplicate when rx1 has a message with the
    same content within the window that is not already matched to another rx2
    message; each rx1 message matches at most one, the nearest. The window is twice
    the 99.9th percentile of the matched frames' distance from the offset, at least
    20 us. Different frames can have the same content: an aircraft answering the
    radar twice (DF 0/4/11) a few hundred microseconds apart. The closest such pair
    within one receiver is printed; if it is inside the window, a warning says so.
  - The merged messages are in time order (ties: rx1 first) and get new msg_id
    1..N; every other table follows its messages, rows of dropped messages go.
  - aircraft.parquet: first/last seen and message counts from the merged messages,
    positions counted from the merged position tables; callsign, category and
    adsb_version from the receiver that saw the aircraft last (rx2 on rx1's clock);
    non_icao if either says so.
  - Not changed: positions are not decoded again, so an rx2-only position that rx2
    could not decode stays undecoded; ticks and signal keep each receiver's own.

--check-only prints the offset at the start and end, its spread, the window, the
closest real repeat and the duplicate count, and writes nothing.
That is allowed on December before the fair-test freeze (TEAM_STATUS.md): it compares
message contents and times, reports no positions, and scores nothing.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import zlib

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from join_recordings import merge_aircraft  # noqa: E402

MESSAGES, AIRCRAFT = "messages.parquet", "aircraft.parquet"
NS = 1_000_000_000


RECEIVER_DEPENDENT = {"msg_id", "lat", "lon", "pos_method"}
FLOOR_S, BIN_S, MAX_SPREAD_S = 20e-6, 60, 0.005


def _stable(col: pa.ChunkedArray):
    """A column as numpy with a dtype that does not depend on whether it has nulls."""
    import pyarrow.types as pt
    t = col.type
    if pt.is_boolean(t):
        return pc.fill_null(pc.cast(col, pa.int8()), -1).to_numpy()
    if pt.is_integer(t) or pt.is_floating(t) or pt.is_decimal(t):
        v = pc.cast(col, pa.float64()).to_numpy(zero_copy_only=False)
        return np.where(np.isnan(v), -1.2345e300, v)
    if pt.is_timestamp(t) or pt.is_duration(t) or pt.is_date(t):
        return pc.fill_null(pc.cast(col, pa.int64()), -(2 ** 62)).to_numpy()
    return np.asarray(pc.fill_null(pc.cast(col, pa.string()), "\x00").to_numpy(zero_copy_only=False), dtype=object)


def _hash(t: pa.Table) -> np.ndarray:
    import pandas as pd
    return pd.util.hash_pandas_object(pd.DataFrame({c: _stable(t[c]) for c in t.column_names}), index=False).to_numpy()


def tables_of(folder):
    return sorted(f for f in os.listdir(folder) if f.endswith(".parquet"))


def same_layout(rx1, rx2):
    """Refuse folders whose tables or columns differ: their contents would not compare."""
    a, b = tables_of(rx1), tables_of(rx2)
    if a != b:
        raise SystemExit(f"the folders hold different tables: only in rx1 {sorted(set(a) - set(b))}, "
                         f"only in rx2 {sorted(set(b) - set(a))}. Convert both with the same converter.")
    for name in a:
        s1, s2 = pq.read_schema(os.path.join(rx1, name)), pq.read_schema(os.path.join(rx2, name))
        if s1.names != s2.names:
            raise SystemExit(f"{name}: columns differ between the folders")


def read_messages(folder: str, columns=("msg_id", "t", "icao", "df", "tc")) -> pa.Table:
    return pq.read_table(os.path.join(folder, MESSAGES), columns=list(columns))


def content_codes(folder: str, m: pa.Table) -> np.ndarray:
    """A 64-bit code of each message's content, comparable between receivers (see the rules above)."""
    ids = m["msg_id"].to_numpy(zero_copy_only=False).astype(np.int64)
    if len(ids) and np.any(np.diff(ids) <= 0):
        raise SystemExit(f"{folder}: messages not in increasing msg_id order")
    h = _hash(m.select(["icao", "df", "tc"])).copy()
    for name in tables_of(folder):
        if name in (MESSAGES, AIRCRAFT):
            continue
        t = pq.read_table(os.path.join(folder, name))
        if t.num_rows == 0 or "msg_id" not in t.column_names:
            continue
        row = _hash(t.select([c for c in t.column_names if c not in RECEIVER_DEPENDENT]))
        mid = t["msg_id"].to_numpy(zero_copy_only=False).astype(np.int64)
        pos = np.searchsorted(ids, mid)
        if np.any(pos >= len(ids)) or np.any(ids[np.minimum(pos, len(ids) - 1)] != mid):
            raise SystemExit(f"{folder}/{name}: msg_id not in messages.parquet")
        salt = np.uint64(zlib.crc32(name.encode()) * 2 + 1)     # from the name: same in both folders
        np.add.at(h, pos, row * salt)
    return h


def ns(col) -> np.ndarray:
    return np.asarray(pc.cast(col, pa.int64()).to_numpy(zero_copy_only=False))


def offset(t1, c1, df1, t2, c2, df2):
    """The clock offset rx2 - rx1 through the recording, from DF17/18 contents that occur exactly
    once in each receiver. Returns (offset_at(t1_ns) -> ns, info dict) or (None, info)."""
    m1, m2 = np.isin(df1, (17, 18)), np.isin(df2, (17, 18))
    u1, i1, n1 = np.unique(c1[m1], return_index=True, return_counts=True)
    u2, i2, n2 = np.unique(c2[m2], return_index=True, return_counts=True)
    u1, i1 = u1[n1 == 1], i1[n1 == 1]
    u2, i2 = u2[n2 == 1], i2[n2 == 1]
    _, a, b = np.intersect1d(u1, u2, assume_unique=True, return_indices=True)
    if len(a) < 20:
        return None, {"matched": int(len(a))}
    ta = t1[m1][i1[a]]
    d = t2[m2][i2[b]] - ta
    near = np.abs(d - np.median(d)) < NS           # a content repeated much later: not the same frame
    ta, d = ta[near], d[near]
    o = np.argsort(ta)
    ta, d = ta[o], d[o]
    edges = np.arange(ta[0], ta[-1] + BIN_S * NS, BIN_S * NS)
    k = np.searchsorted(edges, ta, side="right") - 1
    cx, cy = [], []
    for b_ in np.unique(k):
        sel = k == b_
        if sel.sum() >= 20:
            cx.append(np.median(ta[sel]))
            cy.append(np.median(d[sel]))
    if not cx:
        cx, cy = [np.median(ta)], [np.median(d)]
    cx, cy = np.array(cx, float), np.array(cy, float)
    if len(cx) > 1:  # carry the first and last slopes past the ends (drift does not stop there)
        span = 1e7 * NS
        cy = np.r_[cy[0] - (cy[1] - cy[0]) / (cx[1] - cx[0]) * span, cy, cy[-1] + (cy[-1] - cy[-2]) / (cx[-1] - cx[-2]) * span]
        cx = np.r_[cx[0] - span, cx, cx[-1] + span]

    def at(t):
        return np.rint(np.interp(np.asarray(t, float), cx, cy)).astype(np.int64)
    resid = np.abs(d - at(ta))
    close = resid < MAX_SPREAD_S * NS    # beyond: one content that two receivers heard at different times
    info = {"matched": int(len(d)), "offset_start_s": float(at(ta[:1])[0]) / NS, "offset_end_s": float(at(ta[-1:])[0]) / NS,
            "offset_median_s": float(np.median(d)) / NS,
            "largest_step_s": float(np.abs(np.diff(cy[1:-1])).max()) / NS if len(cy) > 3 else 0.0,
            "share_close": float(close.mean()),
            "spread_s": float(np.percentile(resid[close], 99.9)) / NS if close.any() else np.inf}
    return at, info


def closest_repeat_s(t, c):
    """Shortest time between two messages with the same content within one receiver."""
    o = np.lexsort((t, c.view(np.int64)))
    same = c[o][1:] == c[o][:-1]
    gaps = np.diff(t[o])[same]
    return float(gaps.min()) / NS if len(gaps) else np.inf


def window_of(info, window_ms):
    return window_ms / 1000 if window_ms is not None else max(FLOOR_S, 2 * info["spread_s"])


def duplicates(t1, c1, t2, c2, window_s, rounds=8):
    """Boolean masks (rx1, rx2) of messages to drop. rx1 is kept whole; an rx2 message is dropped
    when an rx1 message with the same content lies within window_s and is not already matched to
    another rx2 message. Each rx1 message matches at most one, the nearest in time."""
    n2 = len(t2)
    d2 = np.zeros(n2, bool)
    if not len(t1) or not n2:
        return np.zeros(len(t1), bool), d2
    _, inv = np.unique(np.concatenate([c1, c2]), return_inverse=True)
    r1, r2 = inv[:len(t1)].astype(np.int64), inv[len(t1):].astype(np.int64)
    t0 = min(t1.min(), t2.min())
    us1, us2 = (t1 - t0) // 1000, (t2 - t0) // 1000
    bits = int(max(us1.max(), us2.max())).bit_length() + 1
    if (int(inv.max()) + 1).bit_length() + bits > 63:
        raise SystemExit("recording too long or too varied to match in one pass")
    k1, k2 = (r1 << bits) | us1, (r2 << bits) | us2
    win = int(window_s * NS)
    free1 = np.ones(len(t1), bool)
    todo = np.arange(n2)
    for _ in range(rounds):
        cand = np.flatnonzero(free1)
        cand = cand[np.argsort(k1[cand], kind="stable")]
        pos = np.searchsorted(k1[cand], k2[todo])
        best_j = np.full(len(todo), -1, np.int64)
        best_d = np.full(len(todo), np.iinfo(np.int64).max)
        for p in (pos - 1, pos):
            ok = (p >= 0) & (p < len(cand))
            j = np.where(ok, cand[np.clip(p, 0, len(cand) - 1)], 0)
            ok &= r1[j] == r2[todo]
            d = np.abs(t1[j] - t2[todo])
            ok &= (d <= win) & (d < best_d)
            best_j, best_d = np.where(ok, j, best_j), np.where(ok, d, best_d)
        has = best_j >= 0
        if not has.any():
            break
        prop, pj, pd_ = todo[has], best_j[has], best_d[has]
        order = np.lexsort((prop, pd_, pj))          # per rx1 message: nearest first
        first = np.ones(len(order), bool)
        first[1:] = pj[order][1:] != pj[order][:-1]
        won = order[first]
        d2[prop[won]] = True
        free1[pj[won]] = False
        todo = np.setdiff1d(todo, prop[won], assume_unique=True)
        if not len(todo) or not free1.any():
            break
    return np.zeros(len(t1), bool), d2


def check(rx1: str, rx2: str):
    """Messages, times (rx2 still on its own clock), content codes and the offset."""
    same_layout(rx1, rx2)
    m1, m2 = read_messages(rx1), read_messages(rx2)
    t1, t2 = ns(m1["t"]), ns(m2["t"])
    c1, c2 = content_codes(rx1, m1), content_codes(rx2, m2)
    df1, df2 = m1["df"].to_numpy(zero_copy_only=False), m2["df"].to_numpy(zero_copy_only=False)
    at, info = offset(t1, c1, df1, t2, c2, df2)
    return m1, m2, t1, t2, c1, c2, at, info


def on_rx1_clock(t2, at):
    """rx2's times moved onto rx1's clock (the offset is a function of rx1 time; one fixed-point step)."""
    return t2 - at(t2 - at(t2))


def refuse(info, max_offset_s, shift):
    if abs(info["offset_median_s"]) > max_offset_s and not shift:
        raise SystemExit(f"clock offset {info['offset_median_s']:+.3f} s is over {max_offset_s} s: "
                         "check the recordings, or use --shift to merge anyway")
    if info["share_close"] < 0.9:
        raise SystemExit(f"after the offset only {info['share_close']:.0%} of matched frames are within "
                         f"{MAX_SPREAD_S * 1000:.0f} ms: the clocks do not line up well enough to merge")


def report(info, w, closest):
    print(f"clock offset rx2-rx1: {info['offset_start_s'] * 1000:+.3f} ms at the start, {info['offset_end_s'] * 1000:+.3f} ms "
          f"at the end, largest step between {BIN_S} s bins {info['largest_step_s'] * 1000:.3f} ms "
          f"({info['matched']:,} matched frames)")
    print(f"matched frames after the offset: {info['share_close']:.1%} within {MAX_SPREAD_S * 1000:.0f} ms, "
          f"99.9% of those within {info['spread_s'] * 1e6:.0f} us; duplicate window {w * 1e6:.0f} us; "
          f"closest same-content repeat within one receiver {closest * 1e6:.0f} us")
    if closest <= w:
        print("WARNING: some real repeats are closer than the window; a few may be merged as duplicates")


def remap(folder, name, new_id_of_old, keep_of_old):
    path = os.path.join(folder, name)
    t = pq.read_table(path)
    if "msg_id" not in t.column_names or t.num_rows == 0:
        return t
    old = t["msg_id"].to_numpy(zero_copy_only=False).astype(np.int64)
    keep = keep_of_old[old]
    t = t.filter(pa.array(keep))
    k = t.column_names.index("msg_id")
    return t.set_column(k, t.schema.field(k), pa.array(new_id_of_old[old[keep]].astype(np.uint64)))


def merge(rx1, rx2, out, window_ms, max_offset_s, shift):
    if os.path.exists(out):
        raise SystemExit(f"{out} exists; remove it or choose another --out")
    m1, m2, t1, t2_own, c1, c2, at, info = check(rx1, rx2)
    if at is None:
        raise SystemExit("too few frames heard by both receivers: are these the same recording?")
    refuse(info, max_offset_s, shift)
    t2 = on_rx1_clock(t2_own, at)
    window_s = window_of(info, window_ms)
    closest = min(closest_repeat_s(t1, c1), closest_repeat_s(t2_own, c2))
    d1, d2 = duplicates(t1, c1, t2, c2, window_s)
    id1 = m1["msg_id"].to_numpy(zero_copy_only=False).astype(np.int64)
    id2 = m2["msg_id"].to_numpy(zero_copy_only=False).astype(np.int64)
    k1, k2 = ~d1, ~d2
    t_all = np.concatenate([t1[k1], t2[k2]])
    rx_all = np.concatenate([np.zeros(k1.sum(), np.int8), np.ones(k2.sum(), np.int8)])
    order = np.lexsort((rx_all, t_all))
    new_id = np.empty(len(order), np.int64)
    new_id[order] = np.arange(1, len(order) + 1)
    maps, keeps = [], []
    for ids, k, part in ((id1, k1, new_id[:k1.sum()]), (id2, k2, new_id[k1.sum():])):
        m = np.full(ids.max() + 1 if len(ids) else 1, -1, np.int64)
        keep = np.zeros(len(m), bool)
        m[ids[k]] = part
        keep[ids[k]] = True
        maps.append(m)
        keeps.append(keep)
    new_t2 = np.zeros(len(maps[1]), np.int64)
    new_t2[id2] = t2
    tmp = out + ".partial"
    if os.path.exists(tmp):
        shutil.rmtree(tmp)
    os.makedirs(tmp)
    try:
        for name in tables_of(rx1):
            if name == AIRCRAFT:
                continue
            parts = []
            for folder, m, keep in ((rx1, maps[0], keeps[0]), (rx2, maps[1], keeps[1])):
                if name == MESSAGES and folder == rx2:
                    t = pq.read_table(os.path.join(folder, name))
                    old = t["msg_id"].to_numpy(zero_copy_only=False).astype(np.int64)
                    k = t.column_names.index("t")
                    t = t.set_column(k, t.schema.field(k), pc.cast(pa.array(new_t2[old]), t.schema.field(k).type))
                    pq.write_table(t, os.path.join(tmp, "_rx2_messages.parquet"))
                    t = remap(tmp, "_rx2_messages.parquet", m, keep)
                    os.remove(os.path.join(tmp, "_rx2_messages.parquet"))
                else:
                    t = remap(folder, name, m, keep)
                parts.append(t)
            schema = parts[0].schema
            t = pa.concat_tables([p.cast(schema) for p in parts])
            if "msg_id" in t.column_names:
                t = t.take(pc.sort_indices(t, [("msg_id", "ascending")]))
            pq.write_table(t, os.path.join(tmp, name), compression="zstd")
        write_aircraft(rx1, rx2, tmp, at)
        summary = {**info, "window_s": window_s, "closest_repeat_s": closest, "rx1_messages": len(t1),
                   "rx2_messages": len(t2), "duplicates_dropped": int(d1.sum() + d2.sum()),
                   "merged_messages": int(len(order))}
        with open(os.path.join(tmp, "merge.json"), "w") as f:
            json.dump({**summary, "rx1": os.path.abspath(rx1), "rx2": os.path.abspath(rx2)}, f, indent=1)
        os.rename(tmp, out)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return summary


def write_aircraft(rx1, rx2, tmp, at):
    """Counts and times from the merged tables; names from the receiver that saw the aircraft last
    (rx2's times put on rx1's clock first)."""
    import pandas as pd

    ac = [pq.read_table(os.path.join(rx1, AIRCRAFT)), pq.read_table(os.path.join(rx2, AIRCRAFT))]
    for c in ("first_seen", "last_seen"):
        k = ac[1].column_names.index(c)
        moved = on_rx1_clock(ns(ac[1][c]), at)
        ac[1] = ac[1].set_column(k, ac[1].schema.field(k), pc.cast(pa.array(moved), ac[1].schema.field(k).type))
    base = merge_aircraft(ac).to_pandas().set_index("icao")
    m = pq.read_table(os.path.join(tmp, MESSAGES), columns=["msg_id", "t", "icao"]).to_pandas()
    g = m.groupby("icao")
    base["first_seen"], base["last_seen"], base["n_messages"] = g.t.min(), g.t.max(), g.size()
    icao_of = pd.Series(m.icao.to_numpy(), index=m.msg_id.to_numpy())
    npos = pd.Series(0, index=base.index, dtype="int64")
    for name in ("airborne_position.parquet", "surface_position.parquet"):
        p = os.path.join(tmp, name)
        if os.path.exists(p):
            t = pq.read_table(p, columns=["msg_id", "pos_method"]).to_pandas()
            t = t[t.pos_method.isin(["global", "local"])]
            npos = npos.add(icao_of.reindex(t.msg_id.to_numpy()).value_counts(), fill_value=0).astype("int64")
    base["n_positions"] = npos.reindex(base.index).fillna(0).astype("int64")
    base = base[base.n_messages.notna()].reset_index()
    base["n_messages"] = base.n_messages.astype("int64")
    pq.write_table(pa.Table.from_pandas(base[ac[0].schema.names], schema=ac[0].schema, preserve_index=False),
                   os.path.join(tmp, AIRCRAFT), compression="zstd")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("rx1")
    ap.add_argument("rx2")
    ap.add_argument("--out")
    ap.add_argument("--check-only", action="store_true", help="report the clock offset and duplicates, write nothing")
    ap.add_argument("--window-ms", type=float, default=None,
                    help="duplicate window; default twice the matched frames' spread after the offset, at least 0.02 ms")
    ap.add_argument("--max-offset-s", type=float, default=1.0)
    ap.add_argument("--shift", action="store_true", help="merge even when the clock offset is over --max-offset-s")
    a = ap.parse_args()
    if a.check_only:
        m1, m2, t1, t2, c1, c2, at, info = check(a.rx1, a.rx2)
        if at is None:
            print(f"too few frames heard by both receivers ({info['matched']})")
            return 1
        w = window_of(info, a.window_ms)
        report(info, w, min(closest_repeat_s(t1, c1), closest_repeat_s(t2, c2)))
        d1, d2 = duplicates(t1, c1, on_rx1_clock(t2, at), c2, w)
        lim = "within" if abs(info["offset_median_s"]) <= a.max_offset_s else "OVER"
        print(f"offset {lim} the {a.max_offset_s} s limit; duplicates: {d2.sum():,} of {len(t2):,} rx2 messages; "
              f"merged would hold {len(t1) + len(t2) - d2.sum():,}")
        return 0
    if not a.out:
        ap.error("--out is required unless --check-only")
    s = merge(a.rx1, a.rx2, a.out, a.window_ms, a.max_offset_s, a.shift)
    report(s, s["window_s"], s["closest_repeat_s"])
    print(f"{s['rx1_messages']:,} + {s['rx2_messages']:,} messages, {s['duplicates_dropped']:,} duplicates dropped, "
          f"{s['merged_messages']:,} merged -> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
