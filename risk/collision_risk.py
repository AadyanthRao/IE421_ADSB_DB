#!/usr/bin/env python3
"""Rank pairs of aircraft by collision risk, from beast2parquet output.

    python3 risk/collision_risk.py PARQUET_DIR [-o OUT_PREFIX] [--top 20]
            [--step 5] [--horizon 300] [--radius-nm 1.0] [--vertical-ft 1000]
            [--from 2026-11-19T16:00Z --until 2026-11-19T17:00Z]

What it does, every --step seconds of the recording:
  1. Takes each aircraft's latest position (no older than --max-age s) and
     latest velocity (ground speed, track, vertical rate).
  2. Finds pairs within --search-nm horizontally and --search-ft vertically.
  3. Projects both aircraft forward in straight lines and finds the closest
     point of approach (CPA) within --horizon seconds: time to CPA,
     horizontal miss distance, vertical separation at that time.
  4. Turns that into a probability that the pair comes within --radius-nm
     horizontally AND --vertical-ft vertically, given that positions and
     velocities are uncertain, and that uncertainty grows the further ahead
     we look (an aircraft can turn or level off):
        sigma_h(t)^2 = 2 (sigma_pos^2 + (sigma_vel * (t + age))^2)   [NM]
        sigma_v(t)^2 = 2 (sigma_alt^2 + (sigma_vrate * t)^2)         [ft]
        P = P(|horizontal miss| < R) * P(|vertical miss| < V)
     (the horizontal part is a noncentral chi-square / Rice CDF, the
     vertical part a difference of normal CDFs).
  5. Keeps, for each pair, the moment of highest risk, plus the closest the
     pair actually came in the recorded tracks (hindsight, no prediction).

Outputs OUT_PREFIX_pairs.csv (one row per pair, ranked) and
OUT_PREFIX_events.parquet (every pair x time step evaluated).

Defaults are a deliberately wide "proximity" volume (1 NM / 1000 ft),
because true near mid-air collisions (500 ft / 100 ft) essentially never
appear in a day of normal traffic. Expect pairs on the same final approach
to rank high: that is real proximity, and the reason terminal separation
minima are smaller than en-route ones.
"""

from __future__ import annotations

import argparse
import os
import sys

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.dataset as ds
import pyarrow.parquet as pq
from scipy.spatial import cKDTree
from scipy.stats import ncx2, norm

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ground  # noqa: E402

NM_PER_DEG_LAT = 60.0
FT_PER_NM = 6076.12
# ICAO gives no country addresses from here up, so no aircraft uses them. Ground
# test signals do (FAA303 and FAA304: 10 s at one fixed point, 60,000 ft).
FIRST_UNASSIGNED_ICAO = 0xF08000


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

def _ts(x: pd.Timestamp) -> pa.Scalar:
    return pa.scalar(x.value, type=pa.timestamp("ns", "UTC"))


def _utc(x) -> pd.Timestamp:
    t = pd.Timestamp(x)
    return t.tz_convert("UTC") if t.tzinfo else t.tz_localize("UTC")


def time_span(pqdir: str):
    """First and last message time, from the Parquet statistics (no data read)."""
    f = pq.ParquetFile(os.path.join(pqdir, "messages.parquet"))
    md, ti = f.metadata, f.schema_arrow.get_field_index("t")
    stats = [md.row_group(g).column(ti).statistics for g in range(md.num_row_groups)]
    return _utc(min(x.min for x in stats)), _utc(max(x.max for x in stats))


def load_aircraft(pqdir: str) -> pd.DataFrame:
    ac = pq.read_table(os.path.join(pqdir, "aircraft.parquet"),
                       columns=["icao", "icao_hex", "callsign", "non_icao"]).to_pandas()
    ac["icao"] = ac.icao.astype("int64")
    return ac


def df17_position_senders(pqdir: str) -> set:
    """Addresses that broadcast their own airborne position (DF17) anywhere in
    the recording. Type codes 9-18 and 20-22 are airborne positions."""
    tc = ds.field("tc")
    own = (ds.field("df") == 17) & (((tc >= 9) & (tc <= 18)) | ((tc >= 20) & (tc <= 22)))
    out = set()
    for b in ds.dataset(os.path.join(pqdir, "messages.parquet")).to_batches(columns=["icao"], filter=own):
        out.update(b.column(0).unique().to_pylist())
    out.discard(None)
    return out


def longest_meeting(inside: pd.DataFrame, step_s: float, gap_s: float) -> pd.DataFrame:
    """Time inside the proximity volume per pair, from one row per (pair, grid
    time inside). Times more than gap_s apart are separate meetings. Returns
    time_inside_s (the longest meeting) and time_inside_total_s (all of them)."""
    d = inside.sort_values(["icao1", "icao2", "t"])
    new = d.groupby(["icao1", "icao2"]).t.diff() > pd.Timedelta(seconds=gap_s)
    d = d.assign(meeting=new.cumsum())
    n = d.groupby(["icao1", "icao2", "meeting"]).size().groupby(["icao1", "icao2"])
    return pd.DataFrame({"time_inside_s": n.max() * step_s, "time_inside_total_s": n.sum() * step_s})


def load_tracks(pqdir: str, t_from: pd.Timestamp, t_until: pd.Timestamp):
    """Positions and velocities in [t_from, t_until), joined with time and
    address. Reads only the row groups that overlap the window: messages are
    in time order and msg_id increases with time, so a time window is a
    msg_id range in every table."""
    mds = ds.dataset(os.path.join(pqdir, "messages.parquet"))
    msgs = mds.to_table(columns=["msg_id", "t", "icao", "df"],
                        filter=(ds.field("t") >= _ts(t_from)) & (ds.field("t") < _ts(t_until))).to_pandas()
    msgs = msgs.dropna(subset=["icao"])
    if msgs.empty:
        return pd.DataFrame(), pd.DataFrame()
    msgs["icao"] = msgs.icao.astype("int64")
    msgs["t"] = msgs.t.astype("datetime64[ns, UTC]")
    lo, hi = int(msgs.msg_id.min()), int(msgs.msg_id.max())
    rng = (ds.field("msg_id") >= pa.scalar(lo, pa.uint64())) & (ds.field("msg_id") <= pa.scalar(hi, pa.uint64()))
    pos = ds.dataset(os.path.join(pqdir, "airborne_position.parquet")).to_table(
        columns=["msg_id", "lat", "lon", "alt_ft"],
        # A few reports carry GNSS height instead of pressure altitude. The two can
        # differ by 1,000 ft, so they must not be compared with each other.
        filter=rng & ~ds.field("alt_gnss")).to_pandas()
    pos = pos.dropna(subset=["lat", "lon", "alt_ft"]).merge(msgs, on="msg_id")
    pos = pos.astype({"alt_ft": "float64"})
    vel = ds.dataset(os.path.join(pqdir, "velocity.parquet")).to_table(
        columns=["msg_id", "gs_kt", "track_deg", "vrate_fpm", "gnss_baro_diff_ft"], filter=rng).to_pandas()
    vel = vel.dropna(subset=["gs_kt", "track_deg"]).merge(msgs, on="msg_id")
    vel = vel.astype({"gs_kt": "float64", "track_deg": "float64", "vrate_fpm": "float64",
                      "gnss_baro_diff_ft": "float64"})
    vel["vrate_fpm"] = vel["vrate_fpm"].fillna(0.0)
    return pos, vel


# ---------------------------------------------------------------------------
# State on a time grid
# ---------------------------------------------------------------------------

def fallback_velocity(p: pd.DataFrame, spans_s=(5.0, 2.0, 0.5), max_s: float = 30.0) -> pd.DataFrame:
    """Speed, track and climb rate at each fix, from an earlier fix of the same
    aircraft. Two fixes can be 0.5 s apart, where a single 25 ft altitude step
    looks like 3,000 ft/min, so the earlier fix is the latest one at least 5 s
    older, or at least 2 s older if there is none. With less history than that,
    speed and track use what there is and the aircraft is taken as level."""
    p = p.sort_values("t_pos", kind="stable").reset_index(drop=True)
    old = p.rename(columns={"t_pos": "t0", "lat": "lat0", "lon": "lon0", "alt_ft": "alt0"})
    out = p.assign(d_gs=np.nan, d_trk=np.nan, d_vr=np.nan)
    for span in spans_s:
        ref = old.assign(key=old.t0 + pd.Timedelta(seconds=span))
        m = pd.merge_asof(p, ref, left_on="t_pos", right_on="key", by="icao", direction="backward",
                          tolerance=pd.Timedelta(seconds=max_s - span))
        dt = (m.t_pos - m.t0).dt.total_seconds()
        dn = (m.lat - m.lat0) * NM_PER_DEG_LAT
        de = (m.lon - m.lon0) * NM_PER_DEG_LAT * np.cos(np.radians(m.lat))
        out["d_gs"] = out.d_gs.fillna(np.hypot(dn, de) / dt * 3600)
        out["d_trk"] = out.d_trk.fillna(np.degrees(np.arctan2(de, dn)) % 360)
        if span >= 2.0:
            out["d_vr"] = out.d_vr.fillna((m.alt_ft - m.alt0) / dt * 60)
    return out


def states_on_grid(pos: pd.DataFrame, vel: pd.DataFrame, step_s: float, max_age_s: float,
                   grid: pd.DatetimeIndex | None = None) -> pd.DataFrame:
    """One row per (grid time, aircraft) with the latest position and velocity
    no older than max_age_s, dead-reckoned to the grid time. Aircraft without
    a recent velocity report get one from earlier positions. `grid`
    overrides the regular step_s grid (e.g. camera frame times)."""
    if pos.empty:
        return pd.DataFrame()
    if grid is None:
        t0 = pos.t.min().floor(f"{int(step_s)}s")
        t1 = pos.t.max()
        grid = pd.date_range(t0, t1, freq=pd.Timedelta(seconds=step_s))
    grid = pd.DatetimeIndex(grid).as_unit("ns").sort_values().unique()
    span = pos.groupby("icao").t.agg(["min", "max"])
    rows = []
    for icao, (a, b) in span.iterrows():
        g = grid[(grid >= a) & (grid <= b + pd.Timedelta(seconds=max_age_s))]
        if len(g):
            rows.append(pd.DataFrame({"tg": g, "icao": np.int64(icao)}))
    if not rows:
        return pd.DataFrame()
    left = pd.concat(rows, ignore_index=True).sort_values("tg")
    tol = pd.Timedelta(seconds=max_age_s)

    p = pos.sort_values("t")[["t", "icao", "lat", "lon", "alt_ft"]].rename(columns={"t": "t_pos"})
    st = pd.merge_asof(left, p, left_on="tg", right_on="t_pos", by="icao", direction="backward", tolerance=tol)
    st = st.dropna(subset=["lat"])
    v = vel.sort_values("t")[["t", "icao", "gs_kt", "track_deg", "vrate_fpm"]].rename(columns={"t": "t_vel"})
    st = pd.merge_asof(st.sort_values("tg"), v, left_on="tg", right_on="t_vel", by="icao",
                       direction="backward", tolerance=tol)

    # Fallback velocity from position fixes (for aircraft that send positions
    # but whose velocity messages were missed).
    p2 = fallback_velocity(p)
    st = st.merge(p2[["icao", "t_pos", "d_gs", "d_trk", "d_vr"]].drop_duplicates(["icao", "t_pos"]),
                  on=["icao", "t_pos"], how="left")
    miss = st.gs_kt.isna()
    st.loc[miss, "gs_kt"] = st.loc[miss, "d_gs"]
    st.loc[miss, "track_deg"] = st.loc[miss, "d_trk"]
    st.loc[miss, "vrate_fpm"] = st.loc[miss, "d_vr"]
    st = st.dropna(subset=["gs_kt", "track_deg"])
    st["vrate_fpm"] = st.vrate_fpm.fillna(0.0)
    st["age_s"] = (st.tg - st.t_pos).dt.total_seconds()
    # Dead-reckon each last fix forward to the grid time, so every aircraft in
    # a time step is compared at the same instant.
    trk = np.radians(st.track_deg)
    hrs = st.age_s / 3600.0
    st["lat"] = st.lat + st.gs_kt * np.cos(trk) * hrs / NM_PER_DEG_LAT
    st["lon"] = st.lon + st.gs_kt * np.sin(trk) * hrs / (NM_PER_DEG_LAT * np.cos(np.radians(st.lat)))
    st["alt_ft"] = st.alt_ft + st.vrate_fpm * st.age_s / 60.0
    return st[["tg", "icao", "lat", "lon", "alt_ft", "gs_kt", "track_deg", "vrate_fpm", "age_s"]].reset_index(drop=True)


# ---------------------------------------------------------------------------
# Pair geometry and risk
# ---------------------------------------------------------------------------

def cpa(rx, ry, vx, vy, dz, dvz, horizon_s):
    """Closest point of approach for straight-line motion.
    r in NM, v in kt, dz in ft, dvz in ft/min. Returns (t_cpa_s, d_cpa_nm, dz_cpa_ft)."""
    vv = vx * vx + vy * vy
    with np.errstate(divide="ignore", invalid="ignore"):
        t_h = np.where(vv > 1e-9, -(rx * vx + ry * vy) / vv, 0.0)  # hours
    t_h = np.clip(t_h, 0.0, horizon_s / 3600.0)
    d = np.hypot(rx + vx * t_h, ry + vy * t_h)
    dz_c = dz + dvz * t_h * 60.0
    return t_h * 3600.0, d, dz_c


def risk_probability(d_cpa_nm, dz_cpa_ft, t_cpa_s, age_s, radius_nm, vertical_ft,
                     sigma_pos_nm=0.05, sigma_vel_kt=15.0, sigma_alt_ft=50.0, sigma_vrate_fpm=400.0):
    """P(horizontal miss < radius AND vertical miss < vertical) under Gaussian
    position / velocity uncertainty that grows with look-ahead time."""
    t = t_cpa_s + age_s
    sig_h = np.sqrt(2.0 * (sigma_pos_nm ** 2 + (sigma_vel_kt * t / 3600.0) ** 2))
    sig_v = np.sqrt(2.0 * (sigma_alt_ft ** 2 + (sigma_vrate_fpm * t_cpa_s / 60.0) ** 2))
    p_h = ncx2.cdf((radius_nm / sig_h) ** 2, df=2, nc=(d_cpa_nm / sig_h) ** 2)
    p_v = norm.cdf((vertical_ft - dz_cpa_ft) / sig_v) - norm.cdf((-vertical_ft - dz_cpa_ft) / sig_v)
    return p_h * p_v


def load_pressure_settings(d: str, t0, t1) -> dict:
    """{icao: (times ns, [selected altitude, pressure setting])}, for ground.pressure_correction."""
    f = ds.field
    m = ds.dataset(os.path.join(d, "messages.parquet")).to_table(
        columns=["msg_id", "t", "icao"],
        filter=(f("tc") == 29) & (f("df") == 17) & (f("t") >= _ts(t0)) & (f("t") < _ts(t1))).to_pandas()
    s = ds.dataset(os.path.join(d, "target_state.parquet")).to_table(
        columns=["msg_id", "selected_alt_ft", "baro_setting_hpa"]).to_pandas().merge(m, on="msg_id")
    s["ns"] = s.t.astype("datetime64[ns, UTC]").astype("int64")
    return {k: (g.ns.to_numpy(), g[["selected_alt_ft", "baro_setting_hpa"]].to_numpy(float))
            for k, g in s.sort_values("ns").groupby("icao")}


def pair_events(st: pd.DataFrame, a: argparse.Namespace) -> pd.DataFrame:
    out = []
    for tg, g in st.groupby("tg", sort=True):
        if len(g) < 2:
            continue
        lat0 = np.radians(g.lat.values.mean())
        x = g.lon.values * NM_PER_DEG_LAT * np.cos(lat0)  # coarse grid for pair search
        y = g.lat.values * NM_PER_DEG_LAT
        tree = cKDTree(np.column_stack([x, y]))
        pairs = tree.query_pairs(a.search_nm, output_type="ndarray")
        if len(pairs) == 0:
            continue
        i, j = pairs[:, 0], pairs[:, 1]
        alt = g.alt_ft.values
        keep = np.abs(alt[i] - alt[j]) <= a.search_ft
        i, j = i[keep], j[keep]
        if "height_ft" in g:
            h, nm = g.height_ft.values, g.airport_nm.values
            keep = ~ground.left_out(h[i], nm[i], h[j], nm[j])
            i, j = i[keep], j[keep]
        if len(i) == 0:
            continue
        lat, lon = g.lat.values, g.lon.values
        # relative position of j from i, equirectangular at the pair's mean latitude
        mlat = np.radians((lat[i] + lat[j]) / 2)
        rx = (lon[j] - lon[i]) * NM_PER_DEG_LAT * np.cos(mlat)
        ry = (lat[j] - lat[i]) * NM_PER_DEG_LAT
        trk = np.radians(g.track_deg.values)
        gs = g.gs_kt.values
        vx_all, vy_all = gs * np.sin(trk), gs * np.cos(trk)
        vx, vy = vx_all[j] - vx_all[i], vy_all[j] - vy_all[i]
        dz = alt[j] - alt[i]
        dvz = g.vrate_fpm.values[j] - g.vrate_fpm.values[i]
        t_c, d_c, dz_c = cpa(rx, ry, vx, vy, dz, dvz, a.horizon)
        age = np.maximum(g.age_s.values[i], g.age_s.values[j])
        p = risk_probability(d_c, np.abs(dz_c), t_c, age, a.radius_nm, a.vertical_ft,
                             a.sigma_pos_nm, a.sigma_vel_kt, a.sigma_alt_ft, a.sigma_vrate_fpm)
        ic = g.icao.values
        lo = np.minimum(ic[i], ic[j])
        hi = np.maximum(ic[i], ic[j])
        out.append(pd.DataFrame({
            "t": tg, "icao1": lo, "icao2": hi,
            "range_nm": np.hypot(rx, ry), "dz_now_ft": np.abs(dz),
            "t_cpa_s": t_c, "d_cpa_nm": d_c, "dz_cpa_ft": np.abs(dz_c),
            "risk": p,
            "alt1_ft": np.where(ic[i] == lo, alt[i], alt[j]), "alt2_ft": np.where(ic[i] == lo, alt[j], alt[i]),
            "lat": (lat[i] + lat[j]) / 2, "lon": (lon[i] + lon[j]) / 2,
        }))
    if not out:
        return pd.DataFrame()
    return pd.concat(out, ignore_index=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("parquet_dir")
    ap.add_argument("-o", "--out", default=None, help="output prefix (default PARQUET_DIR/risk)")
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--step", type=float, default=5.0, help="seconds between evaluations")
    ap.add_argument("--max-age", type=float, default=20.0, help="max age of a position / velocity, s")
    ap.add_argument("--horizon", type=float, default=300.0, help="look-ahead, s")
    ap.add_argument("--radius-nm", type=float, default=1.0)
    ap.add_argument("--vertical-ft", type=float, default=1000.0)
    ap.add_argument("--search-nm", type=float, default=40.0, help="pair search radius (>= closing speed x horizon)")
    ap.add_argument("--search-ft", type=float, default=6000.0)
    ap.add_argument("--min-alt-ft", type=float, default=1500.0,
                    help="ignore positions below this pressure altitude (not above ground or sea level: it moves "
                         "with the weather, by 27 ft per hPa. Chicago-area airports sit at 600-800 ft, so the "
                         "default 1500 drops runway / taxi traffic). Applied "
                         "to where the aircraft is at each step, after its latest position has been picked")
    ap.add_argument("--airports", default=None, metavar="CIFP",
                    help="instead of --min-alt-ft, use the height above the nearest airport (risk/ground.py): a pair is "
                         "left out only when both are low and near an airport, or one is on the ground. Takes the "
                         "FAA's coded procedures file, FAACIFP18")
    ap.add_argument("--include-non-icao", action="store_true",
                    help="keep DF18 non-ICAO (TIS-B / ADS-R) targets, and DF18 reports under the address of an "
                         "aircraft that broadcasts its own position, and test signals on unassigned addresses; by "
                         "default all are dropped")
    ap.add_argument("--sustained-s", type=float, default=60.0,
                    help="pairs inside the proximity volume longer than this in one meeting are flagged "
                         "'sustained' (formation flight, same traffic pattern) rather than an encounter")
    ap.add_argument("--meeting-gap-s", type=float, default=60.0,
                    help="a pair outside the volume (or not received) for longer than this starts a new meeting")
    ap.add_argument("--sigma-pos-nm", type=float, default=0.05)
    ap.add_argument("--sigma-vel-kt", type=float, default=15.0)
    ap.add_argument("--sigma-alt-ft", type=float, default=50.0)
    ap.add_argument("--sigma-vrate-fpm", type=float, default=400.0)
    ap.add_argument("--chunk-hours", type=float, default=3.0,
                    help="process the recording this many hours at a time (bounds memory; any length works)")
    ap.add_argument("--from", dest="t_from", default=None, help="ISO time, e.g. 2026-11-19T16:00Z")
    ap.add_argument("--until", dest="t_until", default=None)
    a = ap.parse_args()

    t_from = pd.Timestamp(a.t_from) if a.t_from else None
    t_until = pd.Timestamp(a.t_until) if a.t_until else None
    if t_from is not None and t_from.tzinfo is None:
        t_from = t_from.tz_localize("UTC")
    if t_until is not None and t_until.tzinfo is None:
        t_until = t_until.tz_localize("UTC")

    ac = load_aircraft(a.parquet_dir)
    drop_icao = set() if a.include_non_icao else set(ac.icao[ac.non_icao | (ac.icao >= FIRST_UNASSIGNED_ICAO)])
    own_position = set() if a.include_non_icao else df17_position_senders(a.parquet_dir)
    span_lo, span_hi = time_span(a.parquet_dir)
    t_from = max(t_from, span_lo) if t_from is not None else span_lo
    t_until = min(t_until, span_hi + pd.Timedelta(seconds=1)) if t_until is not None else span_hi + pd.Timedelta(seconds=1)
    chunk = pd.Timedelta(hours=a.chunk_hours)
    pad = pd.Timedelta(seconds=a.max_age + 30)  # history needed for the first grid times of a chunk
    prefix = a.out or os.path.join(a.parquet_dir, "risk")
    airports = ground.read_airports(a.airports) if a.airports else None
    settings = load_pressure_settings(a.parquet_dir, t_from - pad, t_until) if a.airports else {}

    # Work through the recording chunk by chunk, so memory stays bounded by
    # one chunk whatever the capture length. Per pair we keep only: the
    # riskiest moment, the closest actual range, and the times spent inside.
    best = None          # riskiest event per pair
    closest = None       # smallest actual range per pair
    inside = []          # (pair, grid time) for every step inside the proximity volume
    n_events = 0
    writer = None
    w0 = t_from
    while w0 < t_until:
        w1 = min(w0 + chunk, t_until)
        pos, vel = load_tracks(a.parquet_dir, w0 - pad, w1)
        if not pos.empty:
            # DF18 non-ICAO addresses are mostly TIS-B / ADS-R rebroadcasts of
            # aircraft already tracked under their own address: the same
            # aircraft twice, which would otherwise top the ranking at ~0 NM.
            if drop_icao:
                pos = pos[~pos.icao.isin(drop_icao)]
            # DF18 can also carry an ordinary aircraft's address. If that
            # aircraft broadcasts its own position (DF17), use only its own:
            # a rebroadcast can follow a different aircraft and fake a near
            # miss. Aircraft heard only through DF18 are kept.
            if own_position:
                pos = pos[~((pos.df == 18) & pos.icao.isin(own_position))]
                vel = vel[~((vel.df == 18) & vel.icao.isin(own_position))]
        st = states_on_grid(pos, vel, a.step, a.max_age) if not pos.empty else pd.DataFrame()
        if not st.empty:
            # The altitude floor comes last. Removing low positions earlier would
            # make an older, higher one the "latest" and carry it forward.
            st = st[(st.tg >= w0) & (st.tg < w1)].copy()
            if airports is None:
                st = st[st.alt_ft >= a.min_alt_ft]
            else:
                st["height_ft"], st["airport_nm"] = ground.above_ground(
                    airports, st.lat.to_numpy(), st.lon.to_numpy(), st.alt_ft.to_numpy(),
                    ground.pressure_correction(settings, st.tg.astype("datetime64[s, UTC]").astype("int64").to_numpy()))
        ev = pair_events(st, a) if not st.empty else pd.DataFrame()
        print(f"  {w0:%Y-%m-%d %H:%M}Z +{a.chunk_hours:g} h: {len(pos):,} positions, "
              f"{pos.icao.nunique() if len(pos) else 0:,} aircraft, {len(st):,} states, {len(ev):,} pair events",
              file=sys.stderr)
        if not ev.empty:
            n_events += len(ev)
            tbl = pa.Table.from_pandas(ev, preserve_index=False)
            if writer is None:
                writer = pq.ParquetWriter(prefix + "_events.parquet", tbl.schema, compression="zstd")
            writer.write_table(tbl)
            b = ev.sort_values(["risk", "d_cpa_nm"], ascending=[False, True]).groupby(["icao1", "icao2"]).head(1)
            best = b if best is None else pd.concat([best, b])
            best = best.sort_values(["risk", "d_cpa_nm"], ascending=[False, True]).groupby(
                ["icao1", "icao2"]).head(1)
            c = ev.sort_values("range_nm").groupby(["icao1", "icao2"]).head(1)[
                ["icao1", "icao2", "t", "range_nm", "dz_now_ft"]]
            closest = c if closest is None else pd.concat([closest, c])
            closest = closest.sort_values("range_nm").groupby(["icao1", "icao2"]).head(1)
            inside.append(ev.loc[(ev.range_nm <= a.radius_nm) & (ev.dz_now_ft <= a.vertical_ft),
                                 ["icao1", "icao2", "t"]])
        del pos, vel, st, ev
        w0 = w1
    if writer is not None:
        writer.close()
    if best is None:
        print("no pairs within the search volume", file=sys.stderr)
        return 0

    worst = best.set_index(["icao1", "icao2"])
    worst = worst.join(closest.set_index(["icao1", "icao2"]).rename(
        columns={"t": "t_min_range", "range_nm": "min_range_nm", "dz_now_ft": "dz_at_min_range_ft"}))
    worst = worst.join(longest_meeting(pd.concat(inside, ignore_index=True), a.step, a.meeting_gap_s))
    worst = worst.fillna({"time_inside_s": 0.0, "time_inside_total_s": 0.0})
    worst["kind"] = np.where(worst.time_inside_s > a.sustained_s, "sustained",
                             np.where(worst.time_inside_s > 0, "encounter", "predicted only"))
    worst = worst.reset_index()
    names = ac.set_index("icao")
    for k in ("1", "2"):
        worst[f"hex{k}"] = worst[f"icao{k}"].map(names.icao_hex)
        worst[f"callsign{k}"] = worst[f"icao{k}"].map(names.callsign)
    # Ranking: real encounters before sustained proximity (formation flight,
    # shared pattern), then by risk, then by normalised 3-D miss distance
    # (which separates the many pairs whose probability rounds to 1).
    worst["miss_3d"] = np.hypot(worst.d_cpa_nm / a.radius_nm, worst.dz_cpa_ft / a.vertical_ft)
    worst["_sust"] = worst.kind == "sustained"
    worst = worst.sort_values(["_sust", "risk", "miss_3d"], ascending=[True, False, True]).reset_index(drop=True)
    worst.index += 1
    cols = ["hex1", "callsign1", "hex2", "callsign2", "risk", "kind", "t", "t_cpa_s", "d_cpa_nm", "dz_cpa_ft",
            "range_nm", "dz_now_ft", "alt1_ft", "alt2_ft", "min_range_nm", "dz_at_min_range_ft", "t_min_range",
            "time_inside_s", "time_inside_total_s", "miss_3d",
            "lat", "lon", "icao1", "icao2"]
    worst = worst[cols]

    worst.to_csv(prefix + "_pairs.csv", index_label="rank")

    show = worst.head(a.top).copy()
    show["t"] = show.t.dt.strftime("%H:%M:%SZ")
    with pd.option_context("display.width", 200, "display.max_columns", 30):
        print(show[["hex1", "callsign1", "hex2", "callsign2", "risk", "kind", "t", "t_cpa_s", "d_cpa_nm",
                    "dz_cpa_ft", "min_range_nm", "dz_at_min_range_ft", "time_inside_s", "alt1_ft"]].round(
            {"risk": 4, "t_cpa_s": 0, "d_cpa_nm": 2, "dz_cpa_ft": 0, "min_range_nm": 2, "dz_at_min_range_ft": 0, "alt1_ft": 0}
        ).to_string())
    print(f"\n{len(worst):,} pairs ranked -> {prefix}_pairs.csv ; {n_events:,} pair-time events -> {prefix}_events.parquet",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
