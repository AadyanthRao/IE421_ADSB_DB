#!/usr/bin/env python3
"""Capture quality report: is this capture healthy, and what does the receiver see?

    python3 tools/qa_report.py PARQUET_DIR [-o qa_report.html] [--json qa_report.json]
                               [--receiver LAT,LON]

Reads beast2parquet output and writes one self-contained HTML page (inline
SVG + JS, no network resources, light and dark) with:

  * summary: time span, messages, aircraft, messages per downlink format (DF)
    and per ADS-B type code, airborne positions by resolution method, share
    of Address/Parity-derived formats (whose address cannot be CRC-checked);
  * reception timeline: messages and distinct aircraft per minute, outages
    (minutes with no traffic, or under 10 % of the median of the surrounding
    hour), and the average daily pattern;
  * coverage: receiver position (--receiver, else the median of the global
    CPR fixes), maximum and 95th-percentile range per 10-degree bearing
    sector, range against altitude with the radio line-of-sight curve, and
    signal strength against range;
  * data-quality flags: positions rejected by the converter's speed check,
    implausible altitudes, callsign changes, non-ICAO (DF18) traffic.

Memory: a multi-day capture has hundreds of millions of messages, so nothing
is loaded whole. messages.parquet is read one batch at a time (only the
columns needed) and every statistic is a running counter or histogram. The
per-kind tables (airborne_position, altitude_reply, identification) are
streamed alongside it: msg_id increases through every table, so the rows of a
kind table that belong to a batch of messages are simply the next rows up to
that batch's last msg_id (a merge join, no index needed).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import resource
import sys
import time
from collections import Counter

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "risk"))
import collision_risk as cr  # noqa: E402

BATCH = 1 << 20


def open_parquet(path: str) -> pq.ParquetFile:
    # pre_buffer=False: with pre-buffering, iter_batches keeps every row
    # group's raw column chunks cached until the file is closed, so memory
    # grows with the capture length (measured: +5 MB per million messages).
    return pq.ParquetFile(path, pre_buffer=False)

EARTH_R_NM = 3440.065
METHODS = ["global", "local", "none", "rejected"]
AP_DFS = (0, 4, 5, 16, 20, 21)  # address recovered from the Address/Parity field
ALT_MIN_FT, ALT_MAX_FT = -1500, 60000
SECTOR_DEG = 10
N_SECTORS = 360 // SECTOR_DEG
RANGE_FINE_NM, RANGE_FINE_N = 0.5, 1000  # per-sector range histogram (0-500 NM)
RANGE_NM, RANGE_N = 4.0, 100  # range axis of the 2-D histograms (0-400 NM)
ALT_BIN_FT, ALT_LO_FT, ALT_N = 500, -1000, 102  # altitude axis (-1,000 to 50,000 ft)
DB_N = 50  # signal axis: 1 dB bins from 0 down to -50 dBFS
# A position farther than the radio line of sight of its own altitude
# (1.23 sqrt(alt ft) NM) plus this margin cannot have been received directly:
# the margin is the horizon of a 2,400 ft antenna, far more than any real
# installation. Such fixes are bad decodes (usually an aircraft's first global
# fix, which has no previous position for the speed check to compare with);
# they are flagged and left out of the coverage statistics.
HORIZON_MARGIN_NM = 60.0
OUTAGE_FRACTION, BASELINE_MIN = 0.10, 61  # < 10 % of the median of the surrounding hour

DF_NAMES = {0: "short air-air surveillance (ACAS)", 4: "surveillance, altitude reply",
            5: "surveillance, identity reply", 11: "all-call reply", 16: "long air-air surveillance (ACAS)",
            17: "extended squitter (ADS-B)", 18: "extended squitter, non-transponder / TIS-B",
            19: "military extended squitter", 20: "Comm-B, altitude reply", 21: "Comm-B, identity reply",
            24: "Comm-D (ELM)"}


def tc_name(tc: int) -> str:
    if 1 <= tc <= 4:
        return "identification"
    if 5 <= tc <= 8:
        return "surface position"
    if 9 <= tc <= 18:
        return "airborne position (baro alt)"
    if tc == 19:
        return "airborne velocity"
    if 20 <= tc <= 22:
        return "airborne position (GNSS alt)"
    return {0: "no position", 23: "test", 24: "surface system status", 28: "aircraft status",
            29: "target state and status", 31: "operational status"}.get(tc, "reserved")


# dBFS of every possible 8-bit signal value, and its 1 dB bin (0 = 0..-1 dBFS)
DBFS = 20 * np.log10(np.maximum(np.arange(256), 1) / 255.0)
DB_BIN = np.minimum(np.floor(-DBFS), DB_N - 1).astype(np.int64)


# ---------------------------------------------------------------------------
# Streaming helpers
# ---------------------------------------------------------------------------

class KindStream:
    """Rows of one per-kind table, handed out in msg_id order up to a bound."""

    def __init__(self, path: str, columns: list[str]):
        self._it = (open_parquet(path).iter_batches(batch_size=BATCH // 4, columns=["msg_id", *columns])
                    if os.path.exists(path) else iter(()))
        self._buf: pa.Table | None = None
        self._done = False

    def upto(self, hi: int) -> pa.Table | None:
        parts = [self._buf] if self._buf is not None and self._buf.num_rows else []
        # read until the buffer holds a row past `hi` (or the table ends)
        while not self._done and (not parts or parts[-1]["msg_id"][-1].as_py() <= hi):
            try:
                b = next(self._it)
            except StopIteration:
                self._done = True
                break
            if b.num_rows:
                parts.append(pa.Table.from_batches([b]))
        if not parts:
            return None
        t = pa.concat_tables(parts)
        k = int(np.searchsorted(t["msg_id"].to_numpy(), hi, side="right"))
        self._buf = t.slice(k)
        return t.slice(0, k)


def match(mids: np.ndarray, ids: np.ndarray):
    """Positions in the (sorted) batch msg_ids of each kind-table msg_id, and
    which of them exist (a kind row whose message was filtered out matches nothing)."""
    idx = np.minimum(np.searchsorted(mids, ids), len(mids) - 1)
    return idx, mids[idx] == ids


def np_col(t: pa.Table, name: str, fill=None, dtype=None) -> np.ndarray:
    c = t[name]
    if fill is not None:
        c = pc.fill_null(c, fill)
    a = c.to_numpy()
    return a.astype(dtype) if dtype is not None else a


def hist_quantile(counts: np.ndarray, q: float, width: float) -> float | None:
    """Upper edge of the bin holding quantile q of a histogram."""
    n = counts.sum()
    if n == 0:
        return None
    return float((np.searchsorted(np.cumsum(counts), q * n) + 1) * width)


# ---------------------------------------------------------------------------
# Pass 1: receiver position
# ---------------------------------------------------------------------------

def estimate_receiver(pqdir: str):
    """Median latitude and longitude of the globally decoded airborne fixes,
    from 0.001-degree histograms (exact to ~100 m, constant memory)."""
    lat_h = np.zeros(180_001, np.int64)
    lon_h = np.zeros(360_001, np.int64)
    f = open_parquet(os.path.join(pqdir, "airborne_position.parquet"))
    for b in f.iter_batches(batch_size=BATCH, columns=["lat", "lon", "pos_method"]):
        g = pc.equal(b["pos_method"], "global")
        lat = pc.filter(b["lat"], g).to_numpy(zero_copy_only=False)
        lon = pc.filter(b["lon"], g).to_numpy(zero_copy_only=False)
        lat_h += np.bincount(np.round((lat + 90) * 1000).astype(np.int64), minlength=len(lat_h))
        lon_h += np.bincount(np.round((lon + 180) * 1000).astype(np.int64), minlength=len(lon_h))
    n = int(lat_h.sum())
    if n == 0:
        return None, 0

    def median(h, offset):
        return float(np.searchsorted(np.cumsum(h), n / 2) / 1000 - offset)

    return (median(lat_h, 90), median(lon_h, 180)), n


# ---------------------------------------------------------------------------
# Pass 2: everything else
# ---------------------------------------------------------------------------

class Stats:
    def __init__(self, t0_min_ns: int, n_minutes: int, receiver):
        self.t0 = t0_min_ns
        self.rx_lat, self.rx_lon = (math.radians(receiver[0]), math.radians(receiver[1])) if receiver else (None, None)
        self.n_msgs = 0
        self.df = np.zeros(32, np.int64)
        self.tc = np.zeros(32, np.int64)
        self.signal = np.zeros(256, np.int64)
        self.corrected = 0
        self.icaos = np.empty(0, np.int64)
        self.per_min = np.zeros(n_minutes, np.int64)
        self.min_icao: list[np.ndarray] = []  # unique (minute << 24 | icao) keys, consolidated as we go
        self.methods = Counter()
        self.rejected = Counter()
        self.sector_hist = np.zeros((N_SECTORS, RANGE_FINE_N), np.int64)
        self.sector_max = np.zeros(N_SECTORS)
        self.sector_n = np.zeros(N_SECTORS, np.int64)
        self.alt_range = np.zeros((ALT_N, RANGE_N), np.int64)
        self.alt_max = np.zeros(ALT_N)
        self.sig_range = np.zeros((RANGE_N, DB_N), np.int64)
        self.located = 0
        self.beyond = Counter()
        self.bad_alt: dict[int, dict] = {}
        self.bad_alt_sources = Counter()
        self.last_cs: dict[int, str] = {}
        self.cs_seen: dict[int, list[str]] = {}
        self.cs_changes = Counter()

    # -- messages ----------------------------------------------------------
    def add_messages(self, b: pa.Table):
        t = b["t"].to_numpy().view(np.int64)
        icao = np_col(b, "icao", -1, np.int64)
        df = np_col(b, "df", -1, np.int64)
        tc = np_col(b, "tc", -1, np.int64)
        self.n_msgs += len(t)
        self.df += np.bincount(df[df >= 0], minlength=32)[:32]
        es = (df == 17) | (df == 18)
        self.tc += np.bincount(tc[es & (tc >= 0)], minlength=32)[:32]
        self.signal += np.bincount(b["signal"].to_numpy(), minlength=256)
        self.corrected += pc.sum(b["corrected"].cast(pa.int64())).as_py() or 0
        minute = (t - self.t0) // 60_000_000_000
        self.per_min += np.bincount(minute, minlength=len(self.per_min))[: len(self.per_min)]
        known = icao >= 0
        self.icaos = np.union1d(self.icaos, np.unique(icao[known]))
        self.min_icao.append(np.unique((minute[known] << 24) | icao[known]))
        if len(self.min_icao) >= 16:
            self.min_icao = [np.unique(np.concatenate(self.min_icao))]
        return icao, b["signal"].to_numpy()

    # -- airborne positions ------------------------------------------------
    def add_positions(self, p: pa.Table, mids, icao, signal):
        method = pc.index_in(p["pos_method"], value_set=pa.array(METHODS)).to_numpy(zero_copy_only=False)
        self.methods.update(dict(zip(METHODS, np.bincount(method, minlength=4).tolist())))
        idx, ok = match(mids, p["msg_id"].to_numpy())
        ic = icao[idx]
        rej = ok & (method == METHODS.index("rejected"))
        self.rejected.update(dict(zip(*np.unique(ic[rej], return_counts=True))))
        alt = p["alt_ft"].to_numpy(zero_copy_only=False)  # float, NaN where null
        self.check_altitudes(ic[ok], alt[ok], "ADS-B position")
        if self.rx_lat is None:
            return
        lat = p["lat"].to_numpy(zero_copy_only=False)
        lon = p["lon"].to_numpy(zero_copy_only=False)
        loc = ok & ~np.isnan(lat)
        if not loc.any():
            return
        rng, brg = self.range_bearing(lat[loc], lon[loc])
        alt, sig, ic = alt[loc], signal[idx[loc]], ic[loc]
        horizon = 1.23 * np.sqrt(np.clip(np.nan_to_num(alt, nan=ALT_MAX_FT), 0, None)) + HORIZON_MARGIN_NM
        far = rng > horizon
        if far.any():
            self.beyond.update(dict(zip(*np.unique(ic[far], return_counts=True))))
            rng, brg, alt, sig = rng[~far], brg[~far], alt[~far], sig[~far]
        self.located += len(rng)
        sec = np.minimum((brg // SECTOR_DEG).astype(np.int64), N_SECTORS - 1)
        fine = np.minimum((rng / RANGE_FINE_NM).astype(np.int64), RANGE_FINE_N - 1)
        np.add.at(self.sector_hist, (sec, fine), 1)
        np.maximum.at(self.sector_max, sec, rng)
        self.sector_n += np.bincount(sec, minlength=N_SECTORS)
        rbin = (rng / RANGE_NM).astype(np.int64)
        inr = rbin < RANGE_N
        np.add.at(self.sig_range, (rbin[inr], DB_BIN[sig[inr]]), 1)
        abin = np.floor((alt - ALT_LO_FT) / ALT_BIN_FT)
        ina = inr & (abin >= 0) & (abin < ALT_N)  # NaN altitudes compare False
        np.add.at(self.alt_range, (abin[ina].astype(np.int64), rbin[ina]), 1)
        np.maximum.at(self.alt_max, abin[ina].astype(np.int64), rng[ina])

    def range_bearing(self, lat_deg, lon_deg):
        """Great-circle range (NM) and initial bearing (deg true) from the receiver."""
        la, lo = np.radians(lat_deg), np.radians(lon_deg)
        dlo = lo - self.rx_lon
        h = np.sin((la - self.rx_lat) / 2) ** 2 + math.cos(self.rx_lat) * np.cos(la) * np.sin(dlo / 2) ** 2
        rng = 2 * EARTH_R_NM * np.arcsin(np.sqrt(np.minimum(h, 1.0)))
        y = np.sin(dlo) * np.cos(la)
        x = math.cos(self.rx_lat) * np.sin(la) - math.sin(self.rx_lat) * np.cos(la) * np.cos(dlo)
        return rng, np.degrees(np.arctan2(y, x)) % 360

    # -- altitude replies (DF0/4/16/20) ------------------------------------
    def add_altitude_replies(self, r: pa.Table, mids, icao):
        idx, ok = match(mids, r["msg_id"].to_numpy())
        self.check_altitudes(icao[idx[ok]], r["alt_ft"].to_numpy(zero_copy_only=False)[ok], "Mode S reply")

    def check_altitudes(self, icao, alt, source):
        bad = (alt < ALT_MIN_FT) | (alt > ALT_MAX_FT)
        self.bad_alt_sources[source] += int(bad.sum())
        for ic, a in zip(icao[bad].tolist(), alt[bad].tolist()):
            e = self.bad_alt.setdefault(ic, {"n": 0, "min_ft": a, "max_ft": a, "sources": set()})
            e["n"] += 1
            e["min_ft"], e["max_ft"] = min(e["min_ft"], a), max(e["max_ft"], a)
            e["sources"].add(source)

    # -- identification ----------------------------------------------------
    def add_identification(self, r: pa.Table, mids, icao):
        idx, ok = match(mids, r["msg_id"].to_numpy())
        cs = pc.utf8_trim_whitespace(r["callsign"]).to_pylist()
        for ic, c, good in zip(icao[idx].tolist(), cs, ok.tolist()):
            if not good or not c:
                continue
            prev = self.last_cs.get(ic)
            if prev != c:
                if prev is not None:
                    self.cs_changes[ic] += 1
                seen = self.cs_seen.setdefault(ic, [])
                if c not in seen:
                    seen.append(c)
                self.last_cs[ic] = c

    def distinct_per_minute(self) -> np.ndarray:
        keys = np.unique(np.concatenate(self.min_icao)) if self.min_icao else np.empty(0, np.int64)
        return np.bincount(keys >> 24, minlength=len(self.per_min))


# ---------------------------------------------------------------------------
# Outages
# ---------------------------------------------------------------------------

def find_outages(per_min: np.ndarray, t0: pd.Timestamp) -> tuple[list[dict], np.ndarray, np.ndarray]:
    """Minutes with no messages, or fewer than OUTAGE_FRACTION of the median of
    the surrounding hour (zero minutes excluded from that median, so a long
    outage does not drag its own baseline down). The first and last minute are
    partial and only count if empty, which they never are."""
    c = pd.Series(per_min.astype(float))
    base = c.where(c > 0).rolling(BASELINE_MIN, center=True, min_periods=1).median().to_numpy()
    low = (per_min == 0) | (per_min < OUTAGE_FRACTION * np.nan_to_num(base))
    if len(low) > 2:
        low[0] = low[-1] = False
    out, i = [], 0
    while i < len(low):
        if not low[i]:
            i += 1
            continue
        j = i
        while j < len(low) and low[j]:
            j += 1
        out.append({"start": (t0 + pd.Timedelta(minutes=i)).isoformat(),
                    "end": (t0 + pd.Timedelta(minutes=j)).isoformat(),
                    "minutes": j - i, "messages": int(per_min[i:j].sum()),
                    "baseline_per_min": round(float(np.nanmedian(base[i:j])), 1) if np.isfinite(base[i:j]).any() else 0.0,
                    "i0": i, "i1": j})
        i = j
    return out, base, low


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def build_report(pqdir: str, receiver=None) -> dict:
    t_start = time.perf_counter()
    first, last = cr.time_span(pqdir)
    t0 = first.floor("min")
    n_minutes = int((last.floor("min") - t0) / pd.Timedelta(minutes=1)) + 1

    rx_source, n_global = "--receiver", None
    if receiver is None:
        receiver, n_global = estimate_receiver(pqdir)
        rx_source = f"median of {n_global:,} global CPR fixes"

    st = Stats(t0.value, n_minutes, receiver)
    pos = KindStream(os.path.join(pqdir, "airborne_position.parquet"), ["alt_ft", "lat", "lon", "pos_method"])
    alt = KindStream(os.path.join(pqdir, "altitude_reply.parquet"), ["alt_ft"])
    ident = KindStream(os.path.join(pqdir, "identification.parquet"), ["callsign"])
    mf = open_parquet(os.path.join(pqdir, "messages.parquet"))
    for rb in mf.iter_batches(batch_size=BATCH, columns=["msg_id", "t", "icao", "df", "tc", "signal", "corrected"]):
        b = pa.Table.from_batches([rb])
        mids = b["msg_id"].to_numpy()
        icao, signal = st.add_messages(b)
        hi = int(mids[-1])
        if (p := pos.upto(hi)) is not None and p.num_rows:
            st.add_positions(p, mids, icao, signal)
        if (r := alt.upto(hi)) is not None and r.num_rows:
            st.add_altitude_replies(r, mids, icao)
        if (r := ident.upto(hi)) is not None and r.num_rows:
            st.add_identification(r, mids, icao)

    # surface positions: method counts only (no join needed)
    sfc = Counter()
    sp = os.path.join(pqdir, "surface_position.parquet")
    if os.path.exists(sp):
        for rb in open_parquet(sp).iter_batches(batch_size=BATCH, columns=["pos_method"]):
            vc = pc.value_counts(rb["pos_method"])
            sfc.update({v["values"].as_py(): v["counts"].as_py() for v in vc})

    ac = cr.load_aircraft(pqdir).set_index("icao")

    def hexof(ic):
        return f"{ic:06X}"

    def csof(ic):
        cs = ac.callsign.get(ic)
        return cs if isinstance(cs, str) else None

    per_min = st.per_min
    ac_min = st.distinct_per_minute()
    outages, base, low = find_outages(per_min, t0)

    # average daily pattern over the minutes that are not outages
    hours = ((t0.hour * 60 + t0.minute + np.arange(n_minutes)) // 60) % 24
    daily = []
    for h in range(24):
        sel = (hours == h) & ~low
        daily.append({"hour": h, "minutes": int(sel.sum()),
                      "msgs_per_min": round(float(per_min[sel].mean()), 1) if sel.any() else None,
                      "aircraft_per_min": round(float(ac_min[sel].mean()), 1) if sel.any() else None})

    sectors = []
    for s in range(N_SECTORS):
        sectors.append({"from_deg": s * SECTOR_DEG, "to_deg": (s + 1) * SECTOR_DEG, "positions": int(st.sector_n[s]),
                        "max_nm": round(float(st.sector_max[s]), 1) if st.sector_n[s] else None,
                        "p95_nm": hist_quantile(st.sector_hist[s], 0.95, RANGE_FINE_NM)})
    all_ranges = st.sector_hist.sum(axis=0)

    alt_rows = [{"alt_ft": ALT_LO_FT + i * ALT_BIN_FT, "max_nm": round(float(st.alt_max[i]), 1)}
                for i in range(ALT_N) if st.alt_range[i].any()]
    sig_med = [{"range_nm": (i + 0.5) * RANGE_NM,
                "median_dbfs": -(hist_quantile(st.sig_range[i], 0.5, 1.0) - 0.5)}
               for i in range(RANGE_N) if st.sig_range[i].sum() >= 20]

    n_air = sum(st.methods.values())
    df_rows = [{"df": d, "name": DF_NAMES.get(d, ""), "messages": int(n), "share": n / st.n_msgs}
               for d, n in enumerate(st.df) if n]
    tc_rows = []  # consecutive type codes with the same content share a row (e.g. 9-18)
    for t, n in enumerate(st.tc):
        if not n:
            continue
        if tc_rows and tc_rows[-1]["name"] == tc_name(t) and tc_rows[-1]["tc_to"] == t - 1:
            tc_rows[-1]["tc_to"] = t
            tc_rows[-1]["messages"] += int(n)
        else:
            tc_rows.append({"tc": t, "tc_to": t, "name": tc_name(t), "messages": int(n)})
    ap = int(sum(st.df[d] for d in AP_DFS))

    top_rej = [{"icao": hexof(ic), "callsign": csof(ic), "rejected": int(n)}
               for ic, n in st.rejected.most_common(20)]
    bad_alt = sorted(st.bad_alt.items(), key=lambda kv: -kv[1]["n"])
    cs_top = [{"icao": hexof(ic), "changes": int(n), "callsigns": st.cs_seen.get(ic, [])[:8]}
              for ic, n in st.cs_changes.most_common(20)]

    def isoz(ts):
        return pd.Timestamp(ts).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

    rep = {
        "source": os.path.abspath(pqdir),
        "summary": {
            "first": isoz(first), "last": isoz(last),
            "span_s": round((last - first).total_seconds(), 3),
            "messages": int(st.n_msgs), "aircraft": len(st.icaos), "aircraft_table_rows": len(ac),
            "corrected_messages": int(st.corrected),
            "address_parity_messages": ap, "address_parity_share": ap / st.n_msgs if st.n_msgs else 0.0,
            "df": df_rows, "tc": tc_rows,
            "airborne_positions": {m: int(st.methods.get(m, 0)) for m in METHODS} | {"total": int(n_air)},
            "surface_positions": dict(sorted(sfc.items())) | {"total": int(sum(sfc.values()))},
            "signal_dbfs_median": round(float(DBFS[int(np.searchsorted(np.cumsum(st.signal),
                                                                         st.signal.sum() / 2))]), 1),
        },
        "timeline": {
            "t0": isoz(t0), "minutes": n_minutes,
            "messages_per_min": per_min.tolist(), "aircraft_per_min": ac_min.tolist(),
            "baseline_per_min": [None if not np.isfinite(x) else round(float(x), 1) for x in base],
            "median_msgs_per_min": float(np.median(per_min)),
            "outage_rule": f"0 messages, or < {OUTAGE_FRACTION:.0%} of the median of the surrounding "
                           f"{BASELINE_MIN} min (empty minutes excluded from the median)",
            "outages": outages, "outage_minutes": int(low.sum()),
            "daily_utc": daily,
        },
        "coverage": {
            "receiver": {"lat": round(receiver[0], 5), "lon": round(receiver[1], 5), "source": rx_source}
            if receiver else None,
            "located_positions": int(st.located),
            "max_nm": round(float(st.sector_max.max()), 1) if st.located else None,
            "p95_nm": hist_quantile(all_ranges, 0.95, RANGE_FINE_NM),
            "sector_deg": SECTOR_DEG, "sectors": sectors,
            "range_bin_nm": RANGE_NM, "alt_bin_ft": ALT_BIN_FT, "alt_lo_ft": ALT_LO_FT,
            # 2-D histograms as sparse [row, col, count] triples
            "alt_range": [[int(i), int(j), int(st.alt_range[i, j])] for i, j in zip(*np.nonzero(st.alt_range))],
            "alt_max": alt_rows,
            "signal_range": [[int(i), int(j), int(st.sig_range[i, j])] for i, j in zip(*np.nonzero(st.sig_range))],
            "signal_median": sig_med,
        },
        "quality": {
            "rejected_total": int(st.methods.get("rejected", 0)),
            "aircraft_with_rejections": len(st.rejected), "rejected_top": top_rej,
            "implausible_alt_rule": f"altitude < {ALT_MIN_FT:,} ft or > {ALT_MAX_FT:,} ft",
            "implausible_alt_aircraft": len(bad_alt),
            "implausible_alt_reports": dict(st.bad_alt_sources),
            "implausible_alt": [{"icao": hexof(ic), "callsign": csof(ic), "reports": e["n"],
                                 "min_ft": int(e["min_ft"]), "max_ft": int(e["max_ft"]),
                                 "sources": sorted(e["sources"])} for ic, e in bad_alt[:20]],
            "callsign_change_aircraft": len(st.cs_changes), "callsign_changes_total": int(sum(st.cs_changes.values())),
            "callsign_changes_top": cs_top,
            "beyond_horizon_rule": f"range > 1.23*sqrt(alt ft) + {HORIZON_MARGIN_NM:g} NM "
                                   "(excluded from coverage)",
            "beyond_horizon_total": int(sum(st.beyond.values())), "beyond_horizon_aircraft": len(st.beyond),
            "beyond_horizon_top": [{"icao": hexof(ic), "callsign": csof(ic), "positions": int(n)}
                                   for ic, n in st.beyond.most_common(20)],
            "df18_messages": int(st.df[18]),
            "non_icao_aircraft": int(ac.non_icao.sum()),
        },
    }
    rss_per_mb = 1024 ** 2 if sys.platform == "darwin" else 1024  # bytes on macOS, KB on Linux
    rep["run"] = {"seconds": round(time.perf_counter() - t_start, 1),
                  "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / rss_per_mb, 1)}
    return rep


def parse_latlon(s: str):
    try:
        lat, lon = (float(x) for x in s.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError("expected LAT,LON, e.g. 40.04,-88.28") from None
    return lat, lon


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("parquet_dir")
    ap.add_argument("-o", "--out", default="qa_report.html", help="HTML report (default qa_report.html)")
    ap.add_argument("--json", default=None, help="also write every number to this JSON file")
    ap.add_argument("--receiver", type=parse_latlon, default=None, metavar="LAT,LON",
                    help="receiver position (default: median of the global CPR fixes)")
    ap.add_argument("--title", default="Capture quality report")
    a = ap.parse_args()

    if pq.ParquetFile(os.path.join(a.parquet_dir, "messages.parquet")).metadata.num_rows == 0:
        print(f"{a.parquet_dir}: no messages, nothing to report", file=sys.stderr)
        return 1
    rep = build_report(a.parquet_dir, a.receiver)
    s, tl, cov = rep["summary"], rep["timeline"], rep["coverage"]
    html = (TEMPLATE.replace("__TITLE__", a.title)
            .replace("__DATA__", json.dumps(rep, separators=(",", ":")).replace("</", "<\\/")))
    with open(a.out, "w") as f:
        f.write(html)
    if a.json:
        with open(a.json, "w") as f:
            json.dump(rep, f, indent=1)
    print(f"{s['first']} .. {s['last']}: {s['messages']:,} messages, {s['aircraft']:,} aircraft, "
          f"{len(tl['outages'])} outages ({tl['outage_minutes']} min)")
    if cov["receiver"]:
        print(f"receiver {cov['receiver']['lat']:.4f},{cov['receiver']['lon']:.4f} ({cov['receiver']['source']}); "
              f"max range {cov['max_nm']} NM, 95th percentile {cov['p95_nm']} NM")
    print(f"{rep['run']['seconds']} s, peak RSS {rep['run']['peak_rss_mb']} MB -> {a.out}"
          + (f", {a.json}" if a.json else ""))
    return 0


TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
  :root {
    --bg: #f7f6f2; --panel: #ffffff; --ink: #1d1d1b; --muted: #6b6a65; --line: #e3e1da;
    --s1: #257de0; --s2: #f47230; --bad: #d03b3b; --accent: #0f766e;
  }
  @media (prefers-color-scheme: dark) {
    :root:not([data-theme=light]) { --bg: #151514; --panel: #1e1e1c; --ink: #ecebe6; --muted: #9b9a94; --line: #34332f;
            --s1: #338ced; --s2: #e76624; --bad: #eb6263; --accent: #2dd4bf; }
  }
  :root[data-theme=dark] { --bg: #151514; --panel: #1e1e1c; --ink: #ecebe6; --muted: #9b9a94; --line: #34332f;
            --s1: #338ced; --s2: #e76624; --bad: #eb6263; --accent: #2dd4bf; }
  * { box-sizing: border-box; }
  body { margin: 0; font: 14px/1.45 ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif;
         background: var(--bg); color: var(--ink); }
  header { padding: 22px 28px 6px; }
  h1 { font-size: 22px; margin: 0 0 4px; font-weight: 650; letter-spacing: -0.01em; }
  h2 { font-size: 17px; margin: 0 0 10px; font-weight: 650; }
  h3 { font-size: 13px; margin: 14px 0 6px; font-weight: 600; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }
  header p, .note { margin: 0; color: var(--muted); max-width: 980px; }
  .note { font-size: 12.5px; margin-top: 6px; }
  main { padding: 10px 28px 20px; display: grid; gap: 18px; }
  section { background: var(--panel); border: 1px solid var(--line); border-radius: 10px; padding: 16px 18px; min-width: 0; }
  .stats { display: flex; flex-wrap: wrap; gap: 10px 30px; }
  .stat .k { color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: 0.04em; }
  .stat .v { font-size: 19px; font-weight: 600; font-variant-numeric: tabular-nums; }
  .cols { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 8px 28px; align-items: start; }
  .cols2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(440px, 1fr)); gap: 8px 28px; align-items: start; }
  table { border-collapse: collapse; width: 100%; font-variant-numeric: tabular-nums; font-size: 13px; }
  th, td { text-align: left; padding: 3px 8px 3px 0; border-bottom: 1px solid var(--line); vertical-align: top; }
  th { color: var(--muted); font-weight: 600; font-size: 12px; }
  td.n, th.n { text-align: right; white-space: nowrap; }
  .legend { display: flex; flex-wrap: wrap; gap: 16px; font-size: 12.5px; color: var(--muted); margin: 2px 0 4px; }
  .sw { display: inline-block; width: 14px; height: 10px; border-radius: 2px; margin-right: 6px; vertical-align: 0; }
  .ln { display: inline-block; width: 18px; height: 0; border-top: 2px solid; margin-right: 6px; vertical-align: 3px; }
  svg { width: 100%; display: block; }
  svg text { fill: var(--muted); font-size: 11px; font-variant-numeric: tabular-nums; }
  .grid line, .grid circle { stroke: var(--line); fill: none; }
  .hit { fill: transparent; }
  .hit:hover { fill: color-mix(in srgb, var(--ink) 8%, transparent); }
  #tip { position: fixed; pointer-events: none; background: var(--panel); color: var(--ink); border: 1px solid var(--line);
         border-radius: 6px; padding: 6px 9px; font-size: 12.5px; font-variant-numeric: tabular-nums;
         box-shadow: 0 2px 10px rgba(0,0,0,.15); display: none; z-index: 10; max-width: 320px; }
  details summary { cursor: pointer; color: var(--muted); font-size: 13px; margin-top: 8px; }
  .ok { color: var(--accent); font-weight: 600; }
  .warn { color: var(--bad); font-weight: 600; }
  footer { color: var(--muted); font-size: 12px; padding: 0 28px 24px; }
</style>
</head>
<body>
<header>
  <h1>__TITLE__</h1>
  <p id="sub"></p>
</header>
<main>
  <section>
    <h2>Summary</h2>
    <div class="stats" id="stats"></div>
    <div class="cols">
      <div><h3>Messages per downlink format</h3><table id="t-df"></table>
        <p class="note">Address/Parity formats (DF 0, 4, 5, 16, 20, 21) carry the address XORed into the parity, so it
          cannot be checked by CRC; the converter keeps them only for aircraft already confirmed by another message.</p></div>
      <div><h3>ADS-B messages per type code (DF 17/18)</h3><table id="t-tc"></table></div>
      <div><h3>Positions by resolution method</h3><table id="t-pos"></table>
        <p class="note">global: even/odd CPR pair; local: one frame decoded near the aircraft's last position;
          none: no reference yet; rejected: implied an impossible speed from the previous fix.</p></div>
    </div>
  </section>

  <section>
    <h2>Reception timeline</h2>
    <div class="legend"><span><span class="ln" style="border-color:var(--s1)"></span>per minute</span>
      <span><span class="ln" style="border-color:var(--muted);border-top-style:dashed"></span>baseline (median of surrounding hour)</span>
      <span><span class="sw" style="background:color-mix(in srgb, var(--bad) 28%, transparent)"></span>outage</span></div>
    <h3>Messages per minute</h3>
    <svg id="c-msgs" viewBox="0 0 1000 200" role="img" aria-label="Messages per minute"></svg>
    <h3>Distinct aircraft per minute</h3>
    <svg id="c-ac" viewBox="0 0 1000 160" role="img" aria-label="Distinct aircraft per minute"></svg>
    <div class="cols2">
      <div><h3>Outages</h3><div id="outages"></div></div>
      <div><h3>Daily pattern (mean per minute by hour of day, UTC; outages excluded)</h3>
        <svg id="c-daily" viewBox="0 0 520 200" role="img" aria-label="Messages per minute by hour of day"></svg></div>
    </div>
  </section>

  <section>
    <h2>Coverage</h2>
    <p class="note" id="rx"></p>
    <div class="cols2">
      <div><h3>Range by bearing (10-degree sectors)</h3>
        <div class="legend"><span><span class="sw" style="background:color-mix(in srgb, var(--s1) 55%, transparent)"></span>95th percentile</span>
          <span><span class="ln" style="border-color:var(--s2)"></span>maximum</span></div>
        <svg id="c-polar" viewBox="0 0 480 480" role="img" aria-label="Range by bearing"></svg>
        <details><summary>Table: range per sector</summary><table id="t-sec"></table></details></div>
      <div><h3>Range against altitude</h3>
        <div class="legend"><span><span class="sw" style="background:var(--s1)"></span>positions (darker = more)</span>
          <span><span class="ln" style="border-color:var(--s2)"></span>max range per 500 ft</span>
          <span><span class="ln" style="border-color:var(--ink);border-top-style:dashed"></span>line of sight 1.23&middot;&radic;alt NM</span></div>
        <svg id="c-alt" viewBox="0 0 520 380" role="img" aria-label="Range against altitude"></svg>
        <p class="note">Positions beyond the dashed curve would be below the radio horizon of an antenna at ground level;
          a raised antenna adds 1.23&middot;&radic;(antenna height ft) NM.</p>
        <h3>Signal strength against range</h3>
        <div class="legend"><span><span class="sw" style="background:var(--s1)"></span>positions (darker = more)</span>
          <span><span class="ln" style="border-color:var(--s2)"></span>median</span></div>
        <svg id="c-sig" viewBox="0 0 520 260" role="img" aria-label="Signal strength against range"></svg></div>
    </div>
  </section>

  <section>
    <h2>Data-quality flags</h2>
    <div class="stats" id="qstats"></div>
    <div class="cols">
      <div><h3>Positions rejected by the speed check</h3><div id="t-rej"></div></div>
      <div><h3>Positions beyond the radio horizon</h3><div id="t-far"></div>
        <p class="note" id="far-rule"></p></div>
    </div>
    <div class="cols2">
      <div><h3>Implausible altitudes</h3><div id="t-alt"></div></div>
      <div><h3>Callsign changes</h3><div id="t-cs"></div>
        <p class="note">A change is a new callsign after a different one from the same address; airlines that
          renumber a flight between legs show up here legitimately.</p></div>
    </div>
  </section>
</main>
<footer id="foot"></footer>
<div id="tip"></div>
<script>
const R = __DATA__;
const NS = "http://www.w3.org/2000/svg";
const $ = id => document.getElementById(id);
const fmt = n => n == null ? "–" : Number(n).toLocaleString("en-US");
const pct = x => (100 * x).toFixed(x < 0.001 && x > 0 ? 3 : 1) + " %";
const esc = s => String(s).replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));

function el(tag, attrs, parent, text) {
  const e = document.createElementNS(NS, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (text !== undefined) e.textContent = text;
  if (parent) parent.appendChild(e);
  return e;
}
function niceStep(range, target) {
  const raw = range / target, p = Math.pow(10, Math.floor(Math.log10(raw || 1)));
  for (const m of [1, 2, 2.5, 5, 10]) if (raw <= m * p) return m * p;
  return 10 * p;
}
const tip = $("tip");
function showTip(ev, html) {
  tip.innerHTML = html; tip.style.display = "block";
  const w = tip.offsetWidth, h = tip.offsetHeight;
  tip.style.left = Math.min(ev.clientX + 14, innerWidth - w - 8) + "px";
  tip.style.top = Math.max(8, ev.clientY - h - 10) + "px";
}
function hideTip() { tip.style.display = "none"; }
function table(id, head, rows, numeric) {
  const t = typeof id === "string" ? $(id) : id;
  t.innerHTML = "<tr>" + head.map((h, i) => `<th class="${numeric[i] ? "n" : ""}">${h}</th>`).join("") + "</tr>" +
    rows.map(r => "<tr>" + r.map((v, i) => `<td class="${numeric[i] ? "n" : ""}">${v}</td>`).join("") + "</tr>").join("");
  return t;
}
function tableOrNone(id, head, rows, numeric, none) {
  $(id).innerHTML = rows.length ? "<table></table>" : `<p class="ok">${none}</p>`;
  if (rows.length) table($(id).firstChild, head, rows, numeric);
}
const t0 = Date.parse(R.timeline.t0);
const minuteDate = i => new Date(t0 + i * 60000);
const hhmm = d => d.toISOString().slice(11, 16);
const ymd = d => d.toISOString().slice(0, 10);
function durStr(s) {
  if (s < 120) return s.toFixed(0) + " s";
  const m = s / 60; if (m < 120) return m.toFixed(0) + " min";
  return (m / 60).toFixed(1) + " h";
}

// ---------------------------------------------------------------- summary
function summary() {
  const S = R.summary, T = R.timeline, C = R.coverage, Q = R.quality;
  $("sub").textContent = `${S.first.replace("T", " ")} to ${S.last.replace("T", " ")} UTC · ${R.source}`;
  const air = S.airborne_positions;
  $("stats").innerHTML = [
    ["Time span", durStr(S.span_s)], ["Messages", fmt(S.messages)], ["Aircraft", fmt(S.aircraft)],
    ["Airborne positions located", air.total ? pct((air.global + air.local) / air.total) : "–"],
    ["Outages", `${T.outages.length} (${T.outage_minutes} min)`],
    ["Max range", C.max_nm == null ? "–" : C.max_nm + " NM"], ["95 % of positions within", C.p95_nm == null ? "–" : C.p95_nm + " NM"],
    ["Address/Parity share", pct(S.address_parity_share)], ["Median signal", S.signal_dbfs_median + " dBFS"],
  ].map(([k, v]) => `<div class="stat"><div class="k">${k}</div><div class="v">${v}</div></div>`).join("");
  table("t-df", ["DF", "Format", "Messages", "Share"],
        S.df.map(r => [r.df, r.name, fmt(r.messages), pct(r.share)]), [0, 0, 1, 1]);
  table("t-tc", ["TC", "Content", "Messages"], S.tc.map(r => [r.tc === r.tc_to ? r.tc : `${r.tc}–${r.tc_to}`, r.name, fmt(r.messages)]), [0, 0, 1]);
  const rows = ["global", "local", "none", "rejected"].map(m => [m, fmt(air[m]), air.total ? pct(air[m] / air.total) : "–"]);
  rows.push(["<b>airborne total</b>", "<b>" + fmt(air.total) + "</b>", ""]);
  const sf = S.surface_positions;
  for (const k in sf) if (k !== "total") rows.push(["surface: " + esc(k), fmt(sf[k]), sf.total ? pct(sf[k] / sf.total) : "–"]);
  if (sf.total) rows.push(["<b>surface total</b>", "<b>" + fmt(sf.total) + "</b>", ""]);
  rows.push(["bit-corrected messages", fmt(S.corrected_messages), pct(S.corrected_messages / S.messages)]);
  table("t-pos", ["Method", "Positions", "Share"], rows, [0, 1, 1]);
}

// ---------------------------------------------------------------- timeline
function timeTicks(n, width) {
  const steps = [1, 2, 5, 10, 15, 30, 60, 120, 180, 360, 720, 1440, 2880];
  const step = steps.find(s => n / s <= width / 90) || 2880;
  const first = (step - ((minuteDate(0).getUTCHours() * 60 + minuteDate(0).getUTCMinutes()) % step)) % step;
  const out = [];
  for (let i = first; i < n; i += step) out.push(i);
  return out;
}
function timeline(svg, ys, base, H) {
  const W = 1000, m = { l: 56, r: 12, t: 8, b: 30 }, n = ys.length;
  const X = i => m.l + (n > 1 ? i / (n - 1) : 0.5) * (W - m.l - m.r);
  let ymax = Math.max(1, ...ys);
  const st = niceStep(ymax, 4); ymax = Math.ceil(ymax / st) * st;
  const Y = v => H - m.b - v / ymax * (H - m.t - m.b);
  const g = el("g", { class: "grid" }, svg);
  for (let v = 0; v <= ymax + 1e-9; v += st) {
    el("line", { x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v) }, g);
    el("text", { x: m.l - 6, y: Y(v) + 4, "text-anchor": "end" }, svg, fmt(v));
  }
  for (const o of R.timeline.outages)
    el("rect", { x: X(o.i0 - 0.5), width: Math.max(2, X(o.i1 - 0.5) - X(o.i0 - 0.5)), y: m.t, height: H - m.t - m.b,
                 fill: "var(--bad)", opacity: 0.28 }, svg);
  for (const i of timeTicks(n, W - m.l - m.r)) {
    const d = minuteDate(i), midnight = d.getUTCHours() === 0 && d.getUTCMinutes() === 0;
    el("line", { x1: X(i), x2: X(i), y1: H - m.b, y2: H - m.b + 4, stroke: "var(--muted)" }, svg);
    el("text", { x: X(i), y: H - 10, "text-anchor": "middle" }, svg, midnight ? ymd(d).slice(5) : hhmm(d));
  }
  if (base) {
    const pts = []; base.forEach((b, i) => { if (b != null) pts.push(`${X(i).toFixed(1)},${Y(b).toFixed(1)}`); });
    el("polyline", { points: pts.join(" "), fill: "none", stroke: "var(--muted)", "stroke-width": 1.2, "stroke-dasharray": "4 3" }, svg);
  }
  el("polyline", { points: ys.map((v, i) => `${X(i).toFixed(1)},${Y(v).toFixed(1)}`).join(" "), fill: "none",
                   stroke: "var(--s1)", "stroke-width": 1.5, "stroke-linejoin": "round" }, svg);
  const cross = el("line", { y1: m.t, y2: H - m.b, stroke: "var(--ink)", "stroke-width": 1, opacity: 0, "pointer-events": "none" }, svg);
  const dot = el("circle", { r: 4, fill: "var(--s1)", stroke: "var(--panel)", "stroke-width": 2, opacity: 0, "pointer-events": "none" }, svg);
  const hit = el("rect", { x: m.l, y: m.t, width: W - m.l - m.r, height: H - m.t - m.b, fill: "transparent" }, svg);
  hit.addEventListener("mousemove", ev => {
    const p = svg.createSVGPoint(); p.x = ev.clientX; p.y = ev.clientY;
    const q = p.matrixTransform(svg.getScreenCTM().inverse());
    const i = Math.max(0, Math.min(n - 1, Math.round((q.x - m.l) / (W - m.l - m.r) * (n - 1))));
    cross.setAttribute("x1", X(i)); cross.setAttribute("x2", X(i)); cross.setAttribute("opacity", 0.4);
    dot.setAttribute("cx", X(i)); dot.setAttribute("cy", Y(ys[i])); dot.setAttribute("opacity", 1);
    const d = minuteDate(i);
    showTip(ev, `<b>${ymd(d)} ${hhmm(d)} UTC</b><br>${fmt(ys[i])} per minute` +
                (base && base[i] != null ? `<br>baseline ${fmt(base[i])}` : ""));
  });
  hit.addEventListener("mouseleave", () => { cross.setAttribute("opacity", 0); dot.setAttribute("opacity", 0); hideTip(); });
}
function outages() {
  const T = R.timeline;
  if (!T.outages.length) { $("outages").innerHTML = `<p class="ok">None: every minute had at least 10 % of its hour's median traffic.</p>`; return; }
  const rows = T.outages.map(o => [o.start.slice(0, 16).replace("T", " "), o.end.slice(11, 16), o.minutes + " min",
                                   fmt(o.messages), fmt(o.baseline_per_min)]);
  $("outages").innerHTML = `<table></table><p class="note">Rule: ${esc(T.outage_rule)}. Times UTC, minute resolution; end is exclusive.</p>`;
  table($("outages").firstChild, ["Start", "End", "Duration", "Messages", "Baseline / min"], rows, [0, 0, 1, 1, 1]);
}
function daily() {
  const svg = $("c-daily"), W = 520, H = 200, m = { l: 56, r: 8, t: 8, b: 26 };
  const D = R.timeline.daily_utc, ys = D.map(d => d.msgs_per_min || 0);
  let ymax = Math.max(1, ...ys); const st = niceStep(ymax, 4); ymax = Math.ceil(ymax / st) * st;
  const bw = (W - m.l - m.r) / 24, Y = v => H - m.b - v / ymax * (H - m.t - m.b);
  const g = el("g", { class: "grid" }, svg);
  for (let v = 0; v <= ymax + 1e-9; v += st) {
    el("line", { x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v) }, g);
    el("text", { x: m.l - 6, y: Y(v) + 4, "text-anchor": "end" }, svg, fmt(v));
  }
  D.forEach((d, h) => {
    const x = m.l + h * bw;
    if (d.msgs_per_min != null) {
      const y = Y(d.msgs_per_min), hh = H - m.b - y;
      el("path", { d: `M${x + 1},${H - m.b}V${y + Math.min(4, hh)}q0,-4 4,-4h${bw - 10}q4,0 4,4V${H - m.b}Z`, fill: "var(--s1)" }, svg);
    }
    if (h % 3 === 0) el("text", { x: x + bw / 2, y: H - 8, "text-anchor": "middle" }, svg, String(h).padStart(2, "0"));
    const hit = el("rect", { class: "hit", x, y: m.t, width: bw, height: H - m.t - m.b }, svg);
    hit.addEventListener("mousemove", ev => showTip(ev, `<b>${String(h).padStart(2, "0")}:00–${String(h).padStart(2, "0")}:59 UTC</b><br>` +
      (d.msgs_per_min == null ? "no data" : `${fmt(d.msgs_per_min)} messages / min<br>${fmt(d.aircraft_per_min)} aircraft / min<br>${fmt(d.minutes)} minutes averaged`)));
    hit.addEventListener("mouseleave", hideTip);
  });
}

// ---------------------------------------------------------------- coverage
function polar() {
  const svg = $("c-polar"), C = R.coverage, S = C.sectors, cx = 240, cy = 240, rmax = 200;
  const p95max = Math.max(1, ...S.map(s => s.p95_nm || 0)), mx = Math.max(1, ...S.map(s => s.max_nm || 0));
  // a few wild fixes must not squash the chart: clip the scale at 2x the largest 95th percentile
  const top = Math.min(mx, 2 * p95max), st = niceStep(top, 4), scale = Math.ceil(top / st) * st;
  const Rr = v => Math.min(v, scale) / scale * rmax;
  const P = (b, r) => [cx + r * Math.sin(b * Math.PI / 180), cy - r * Math.cos(b * Math.PI / 180)];
  const wedge = (a0, a1, r) => { const [x0, y0] = P(a0, r), [x1, y1] = P(a1, r);
    return `M${cx},${cy}L${x0.toFixed(1)},${y0.toFixed(1)}A${r},${r} 0 0 1 ${x1.toFixed(1)},${y1.toFixed(1)}Z`; };
  const g = el("g", { class: "grid" }, svg);
  for (let v = st; v <= scale + 1e-9; v += st) {
    el("circle", { cx, cy, r: Rr(v) }, g);
    const [lx, ly] = P(112, Rr(v));
    el("text", { x: lx + 3, y: ly - 3 }, svg, v + " NM");
  }
  for (let b = 0; b < 360; b += 30) {
    const [x, y] = P(b, rmax), [lx, ly] = P(b, rmax + 16);
    el("line", { x1: cx, y1: cy, x2: x, y2: y }, g);
    el("text", { x: lx, y: ly + 4, "text-anchor": "middle" }, svg, { 0: "N", 90: "E", 180: "S", 270: "W" }[b] || b + "°");
  }
  for (const s of S) if (s.p95_nm)
    el("path", { d: wedge(s.from_deg, s.to_deg, Rr(s.p95_nm)), fill: "var(--s1)", "fill-opacity": 0.55,
                 stroke: "var(--panel)", "stroke-width": 1 }, svg);
  // maximum: an outline following the sector arcs
  let d = "";
  for (const s of S) {
    const r = s.max_nm ? Rr(s.max_nm) : 0, [x0, y0] = P(s.from_deg, r), [x1, y1] = P(s.to_deg, r);
    d += `${d ? "L" : "M"}${x0.toFixed(1)},${y0.toFixed(1)}A${r},${r} 0 0 1 ${x1.toFixed(1)},${y1.toFixed(1)}`;
  }
  el("path", { d: d + "Z", fill: "none", stroke: "var(--s2)", "stroke-width": 2, "stroke-linejoin": "round" }, svg);
  el("circle", { cx, cy, r: 3, fill: "var(--ink)" }, svg);
  for (const s of S) {
    const h = el("path", { class: "hit", d: wedge(s.from_deg, s.to_deg, rmax) }, svg);
    h.addEventListener("mousemove", ev => showTip(ev, `<b>${s.from_deg}°–${s.to_deg}°</b><br>${fmt(s.positions)} positions` +
      (s.positions ? `<br>95th percentile ${s.p95_nm} NM<br>maximum ${s.max_nm} NM` : "")));
    h.addEventListener("mouseleave", hideTip);
  }
  if (mx > scale) el("text", { x: 470, y: 474, "text-anchor": "end" }, svg, `scale clipped at ${scale} NM (max ${mx} NM)`);
  table("t-sec", ["Sector", "Positions", "95th pct NM", "Max NM"],
        S.map(s => [`${s.from_deg}–${s.to_deg}°`, fmt(s.positions), fmt(s.p95_nm), fmt(s.max_nm)]), [0, 1, 1, 1]);
}
function heatmap(svg, W, H, cells, nx, xw, yOf, yLabel, yTicks, yr, overlays, cellTip) {
  // cells: [row, col, count]; columns are range bins of width xw NM, rows map to y via yOf(row) -> [lo, hi]
  const m = { l: 70, r: 10, t: 8, b: 32 };
  const xmaxData = Math.max(xw, ...cells.map(c => (c[1] + 1) * xw));
  const xst = niceStep(xmaxData, 6), xmax = Math.ceil(xmaxData / xst) * xst;
  const X = v => m.l + v / xmax * (W - m.l - m.r), Y = v => H - m.b - (v - yr[0]) / (yr[1] - yr[0]) * (H - m.t - m.b);
  const g = el("g", { class: "grid" }, svg);
  for (const v of yTicks) { el("line", { x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v) }, g);
    el("text", { x: m.l - 6, y: Y(v) + 4, "text-anchor": "end" }, svg, fmt(v)); }
  for (let v = 0; v <= xmax + 1e-9; v += xst) { el("line", { x1: X(v), x2: X(v), y1: m.t, y2: H - m.b }, g);
    el("text", { x: X(v), y: H - 16, "text-anchor": "middle" }, svg, v); }
  el("text", { x: W - m.r, y: H - 2, "text-anchor": "end" }, svg, "range from receiver, NM");
  el("text", { x: 12, y: m.t + (H - m.t - m.b) / 2, transform: `rotate(-90 12 ${m.t + (H - m.t - m.b) / 2})`, "text-anchor": "middle" }, svg, yLabel);
  const cmax = Math.max(1, ...cells.map(c => c[2])), L = Math.log(cmax + 1);
  const layer = el("g", {}, svg);
  for (const [i, j, n] of cells) {
    const [lo, hi] = yOf(i); if (hi < yr[0] || lo > yr[1]) continue;
    const r = el("rect", { x: X(j * xw), width: X((j + 1) * xw) - X(j * xw) + 0.3,
                           y: Y(Math.min(hi, yr[1])), height: Y(Math.max(lo, yr[0])) - Y(Math.min(hi, yr[1])) + 0.3,
                           fill: "var(--s1)", "fill-opacity": (0.12 + 0.88 * Math.log(n + 1) / L).toFixed(3) }, layer);
    r.addEventListener("mousemove", ev => showTip(ev, cellTip(i, j, n)));
    r.addEventListener("mouseleave", hideTip);
  }
  for (const o of overlays) {
    const pts = o.pts.filter(([x, y]) => x <= xmax && y >= yr[0] && y <= yr[1]);
    el("polyline", { points: pts.map(([x, y]) => `${X(x).toFixed(1)},${Y(y).toFixed(1)}`).join(" "), fill: "none",
                     stroke: o.color, "stroke-width": 2, "stroke-dasharray": o.dash || "", "pointer-events": "none" }, svg);
  }
}
function coverage() {
  const C = R.coverage;
  if (!C.receiver) { $("rx").textContent = "No globally decoded positions: receiver position unknown, coverage not computed."; return; }
  $("rx").textContent = `Receiver ${C.receiver.lat.toFixed(4)}, ${C.receiver.lon.toFixed(4)} (${C.receiver.source}); ` +
    `${fmt(C.located_positions)} located airborne positions. Range is great-circle distance, bearing is true.`;
  polar();
  const aw = C.alt_bin_ft, alo = C.alt_lo_ft, rw = C.range_bin_nm;
  const amaxData = Math.max(aw, ...C.alt_range.map(c => alo + (c[0] + 1) * aw));
  const ast = niceStep(amaxData, 5), amax = Math.ceil(amaxData / ast) * ast, at = [];
  for (let v = 0; v <= amax; v += ast) at.push(v);
  const los = []; for (let a = 0; a <= amax; a += amax / 100) los.push([1.23 * Math.sqrt(a), a]);
  heatmap($("c-alt"), 520, 380, C.alt_range, 0, rw, i => [alo + i * aw, alo + (i + 1) * aw], "altitude, ft", at, [Math.min(0, alo), amax],
    [{ pts: C.alt_max.map(r => [r.max_nm, r.alt_ft + aw / 2]), color: "var(--s2)" },
     { pts: los, color: "var(--ink)", dash: "5 4" }],
    (i, j, n) => `${fmt(alo + i * aw)}–${fmt(alo + (i + 1) * aw)} ft<br>${j * rw}–${(j + 1) * rw} NM<br><b>${fmt(n)}</b> positions`);
  const dbLo = -10 * Math.ceil((Math.max(0, ...C.signal_range.map(c => c[1])) + 1) / 10), dbt = [];
  for (let v = dbLo; v <= 0; v += 10) dbt.push(v);
  heatmap($("c-sig"), 520, 260, C.signal_range.map(([i, j, n]) => [j, i, n]), 0, rw, k => [-(k + 1), -k], "signal, dBFS",
    dbt, [dbLo, 0], [{ pts: C.signal_median.map(r => [r.range_nm, r.median_dbfs]), color: "var(--s2)" }],
    (k, j, n) => `${-k - 1} to ${-k} dBFS<br>${j * rw}–${(j + 1) * rw} NM<br><b>${fmt(n)}</b> positions`);
}

// ---------------------------------------------------------------- quality
function quality() {
  const Q = R.quality, S = R.summary;
  $("qstats").innerHTML = [
    ["Rejected positions", `${fmt(Q.rejected_total)} (${fmt(Q.aircraft_with_rejections)} aircraft)`],
    ["Beyond radio horizon", `${fmt(Q.beyond_horizon_total)} (${fmt(Q.beyond_horizon_aircraft)} aircraft)`],
    ["Aircraft with implausible altitude", fmt(Q.implausible_alt_aircraft)],
    ["Implausible altitude reports", Object.entries(Q.implausible_alt_reports).map(([k, v]) => `${fmt(v)} ${esc(k)}`).join(" · ") || "0"],
    ["Aircraft that changed callsign", fmt(Q.callsign_change_aircraft)],
    ["DF18 (non-transponder) messages", `${fmt(Q.df18_messages)} · ${fmt(Q.non_icao_aircraft)} non-ICAO addresses`],
  ].map(([k, v]) => `<div class="stat"><div class="k">${k}</div><div class="v">${v}</div></div>`).join("");
  const cs = c => c ? esc(c) : "";
  tableOrNone("t-rej", ["Address", "Callsign", "Rejected"], Q.rejected_top.map(r => [r.icao, cs(r.callsign), fmt(r.rejected)]),
              [0, 0, 1], "No position was rejected.");
  tableOrNone("t-far", ["Address", "Callsign", "Positions"], Q.beyond_horizon_top.map(r => [r.icao, cs(r.callsign), fmt(r.positions)]),
              [0, 0, 1], "No position beyond the radio horizon.");
  $("far-rule").textContent = `Rule: ${Q.beyond_horizon_rule}. These are bad decodes the speed check could not catch (no earlier fix to compare with).`;
  tableOrNone("t-alt", ["Address", "Callsign", "Reports", "Min ft", "Max ft", "Source"],
              Q.implausible_alt.map(r => [r.icao, cs(r.callsign), fmt(r.reports), fmt(r.min_ft), fmt(r.max_ft), esc(r.sources.join(", "))]),
              [0, 0, 1, 1, 1, 0], `No altitude outside ${esc(Q.implausible_alt_rule.replace("altitude ", ""))}.`);
  tableOrNone("t-cs", ["Address", "Changes", "Callsigns seen"], Q.callsign_changes_top.map(r => [r.icao, fmt(r.changes), esc(r.callsigns.join(" → "))]),
              [0, 1, 0], "No aircraft changed callsign.");
}

summary();
timeline($("c-msgs"), R.timeline.messages_per_min, R.timeline.baseline_per_min, 200);
timeline($("c-ac"), R.timeline.aircraft_per_min, null, 160);
outages(); daily(); coverage(); quality();
$("foot").textContent = `Generated by tools/qa_report.py from beast2parquet output in ${R.run.seconds} s (peak memory ${R.run.peak_rss_mb} MB). ` +
  "Times UTC. Altitudes are barometric unless the position message says GNSS. dBFS = 20·log10(signal/255).";
</script>
</body>
</html>
"""

if __name__ == "__main__":
    sys.exit(main())
