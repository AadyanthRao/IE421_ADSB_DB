#!/usr/bin/env python3
"""Check ADS-B tracks against a sound recording: does each aircraft's Doppler pitch sweep appear?

    python3 tools/acoustic_check.py probe CLIP.mp4
    python3 tools/acoustic_check.py check CLIP.mp4 --start 2026-12-19T18:02:10.4Z \\
        --at LAT,LON --ground-m 160 (--parquet DAY_DIR | --tracks tracks.csv) \\
        [--temp-c 5] [--csv heard.csv] [--png heard.png]

An engine's tone rises as the aircraft comes toward you and falls as it leaves (Doppler).
We know where and when the clip was recorded, and ADS-B says where every aircraft was,
so the sweep each aircraft should make at the microphone can be predicted exactly. The
tool predicts it for every aircraft that passed within --max-range-m and looks for it
in the recording. A track whose sweep is there is backed by sound; a track with no
sound, or one placed in the wrong spot or at the wrong time, is not.

The physics (air at rest, microphone at rest):
  - A sound heard at time t was made earlier, at t_e, when the aircraft was a distance
    d(t_e) away: t - t_e = d(t_e) / c. This is solved for every frame.
  - It is heard at f0 * c / (c + v_r), where v_r is how fast the aircraft was moving
    away from the microphone at t_e (negative while it approaches) and f0 is the tone's
    own frequency. Using the aircraft's motion at t instead of t_e gives a different
    curve, not a delayed one.
  - c follows the air temperature (--temp-c). Wind is ignored.
  - Heights: ADS-B altitude is pressure altitude. It is moved to GNSS height with the
    aircraft's own GNSS-minus-pressure difference where it sends one (velocity messages,
    or alt_geom_ft in a tracks CSV), otherwise with --qnh-hpa if given. The microphone's
    height is --ground-m (metres above sea level).

The search, per aircraft:
  - f0 is unknown, so every f0 from --fmin to --fmax is tried, with --harmonics of it.
    On a logarithmic frequency axis a sweep at f0 is the sweep at 1 Hz shifted up, so
    all f0 are scored at once.
  - The clip's start time may be off by a little: every shift up to --max-shift is tried.
    shift_s > 0 means the sweep was heard that much later than predicted, i.e. the clip
    really started that much before --start.
  - The score is the mean of the whitened spectrogram along the predicted curve (each
    frequency's own median removed and divided by its spread, so steady hum counts for
    nothing), weighted by 1/distance, over frames when the aircraft was within
    --use-range-m.
  - The same curve moved 12-60 s away in time gives the score of a curve that matches
    nothing; z = (score - their mean) / their spread. heard: z >= 5, maybe: 3 <= z < 5.

Nothing is written into the repository: the clip, the position and the outputs stay
where you put them. Do not commit a recording, its position or its results.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy import signal
from scipy.io import wavfile

HERE = os.path.dirname(os.path.abspath(__file__))
R_EARTH = 6_371_000.0
FT = 0.3048
KT = 1852.0 / 3600.0
M_PER_HPA = 8.43               # pressure altitude changes about 27.6 ft per hPa near sea level
NULL_OFFSETS_S = np.concatenate([-np.arange(12.0, 61.0, 4.0), np.arange(12.0, 61.0, 4.0)])
HEARD_Z, MAYBE_Z = 5.0, 3.0


def speed_of_sound(temp_c: float) -> float:
    return 331.3 * math.sqrt(1.0 + temp_c / 273.15)


def parse_time(s: str) -> pd.Timestamp:
    t = pd.Timestamp(s)
    if t.tzinfo is None:
        raise ValueError(f"{s}: give the time zone, e.g. 2026-12-19T18:02:10Z or 2026-12-19T12:02:10-06:00")
    return t.tz_convert("UTC")


# ---------------------------------------------------------------------------
# Tracks
# ---------------------------------------------------------------------------

@dataclass
class Track:
    """One aircraft, in metres east/north/up of the microphone, on a regular time grid."""
    icao: str
    t: np.ndarray          # seconds after the clip's start
    pos: np.ndarray        # (n, 3) m
    vel: np.ndarray        # (n, 3) m/s
    ok: np.ndarray         # (n,) bool: no gap in the data around this time

    def at(self, t: np.ndarray):
        """Position, velocity and validity at times t (seconds after the start)."""
        pos = np.stack([np.interp(t, self.t, self.pos[:, i]) for i in range(3)], axis=-1)
        vel = np.stack([np.interp(t, self.t, self.vel[:, i]) for i in range(3)], axis=-1)
        idx = np.clip(np.round((t - self.t[0]) / (self.t[1] - self.t[0])).astype(int), 0, len(self.t) - 1)
        ok = self.ok[idx] & (t >= self.t[0]) & (t <= self.t[-1])
        return pos, vel, ok


def to_enu(lat, lon, alt_m, lat0: float, lon0: float, h0: float) -> np.ndarray:
    """Flat-earth east/north/up around the microphone; a few metres off at 10 km."""
    x = np.radians(np.asarray(lon) - lon0) * R_EARTH * math.cos(math.radians(lat0))
    y = np.radians(np.asarray(lat) - lat0) * R_EARTH
    return np.stack([x, y, np.asarray(alt_m) - h0], axis=-1)


def build_tracks(fixes: pd.DataFrame, vel: pd.DataFrame | None, start: pd.Timestamp, at: tuple[float, float],
                 ground_m: float, step_s: float = 0.1, max_gap_s: float = 20.0) -> list[Track]:
    """fixes: icao, t (UTC), lat, lon, alt_m (height above sea level).
    vel (optional): icao, t, gs_kt, track_deg, vrate_fpm. Without it, velocity comes
    from the positions (a 4 s quadratic fit)."""
    out = []
    lat0, lon0 = at
    for icao, f in fixes.groupby("icao", sort=True):
        f = f.sort_values("t").drop_duplicates("t")
        if len(f) < 3:
            continue
        ts = (f.t - start).dt.total_seconds().to_numpy()
        p = to_enu(f.lat.to_numpy(), f.lon.to_numpy(), f.alt_m.to_numpy(), lat0, lon0, ground_m)
        grid = np.arange(ts[0], ts[-1] + step_s / 2, step_s)
        if len(grid) < 3:
            continue
        pos = np.stack([np.interp(grid, ts, p[:, i]) for i in range(3)], axis=-1)
        gap = np.diff(ts) > max_gap_s
        seg = np.searchsorted(ts, grid, side="right") - 1
        ok = ~np.concatenate([gap, [False]])[np.clip(seg, 0, len(ts) - 1)]
        v = vel[vel.icao == icao].sort_values("t") if vel is not None else None
        if v is not None and len(v) >= 2:
            tv = (v.t - start).dt.total_seconds().to_numpy()
            gs, tr = v.gs_kt.to_numpy() * KT, np.radians(v.track_deg.to_numpy())
            vz = v.vrate_fpm.fillna(0.0).to_numpy() * FT / 60.0
            comp = (gs * np.sin(tr), gs * np.cos(tr), vz)
            velg = np.stack([np.interp(grid, tv, c) for c in comp], axis=-1)
            k = np.clip(np.searchsorted(tv, grid), 1, len(tv) - 1)
            nearest = np.minimum(np.abs(grid - tv[k - 1]), np.abs(tv[k] - grid))
            ok &= nearest <= max_gap_s
        else:
            win = max(5, int(round(4.0 / step_s)) | 1)
            if len(grid) <= win:
                continue
            velg = signal.savgol_filter(pos, win, 2, deriv=1, delta=step_s, axis=0)
        out.append(Track(str(icao), grid, pos, velg, ok))
    return out


def tracks_from_csv(path: str, qnh_hpa: float | None) -> tuple[pd.DataFrame, pd.DataFrame | None]:
    """A CSV of fixes: icao, t (ISO time or unix seconds), lat, lon, alt_ft (pressure altitude),
    optionally alt_geom_ft (GNSS height) and gs_kt, track_deg, vrate_fpm."""
    d = pd.read_csv(path, dtype={"icao": str})
    t = d["t"]
    d["t"] = pd.to_datetime(t, unit="s", utc=True) if pd.api.types.is_numeric_dtype(t) else pd.to_datetime(t, utc=True, format="ISO8601")
    d = d.dropna(subset=["lat", "lon"])
    if "alt_geom_ft" in d and d.alt_geom_ft.notna().any():
        alt_ft = d.alt_geom_ft.fillna(d.alt_ft + (qnh_hpa - 1013.25) * M_PER_HPA / FT if qnh_hpa else d.alt_ft)
    else:
        alt_ft = d.alt_ft + ((qnh_hpa - 1013.25) * M_PER_HPA / FT if qnh_hpa else 0.0)
    d["alt_m"] = alt_ft * FT
    d = d.dropna(subset=["alt_m"])
    vel = None
    if {"gs_kt", "track_deg"} <= set(d.columns):
        vel = d.dropna(subset=["gs_kt", "track_deg"])[["icao", "t", "gs_kt", "track_deg"]].copy()
        vel["vrate_fpm"] = d.loc[vel.index, "vrate_fpm"] if "vrate_fpm" in d else 0.0
        if vel.empty:
            vel = None
    return d[["icao", "t", "lat", "lon", "alt_m"]], vel


def tracks_from_parquet(pqdir: str, t_from: pd.Timestamp, t_until: pd.Timestamp,
                        qnh_hpa: float | None) -> tuple[pd.DataFrame, pd.DataFrame | None]:
    """Our converter's tables (one day folder), read with the risk code's own loader."""
    sys.path.insert(0, os.path.join(os.path.dirname(HERE), "risk"))
    from collision_risk import load_tracks
    pos, vel = load_tracks(pqdir, t_from, t_until)
    if pos.empty:
        return pd.DataFrame(columns=["icao", "t", "lat", "lon", "alt_m"]), None
    diff = vel.dropna(subset=["gnss_baro_diff_ft"]).groupby("icao").gnss_baro_diff_ft.median()
    fallback = (qnh_hpa - 1013.25) * M_PER_HPA / FT if qnh_hpa else 0.0
    pos["alt_m"] = (pos.alt_ft + pos.icao.map(diff).fillna(fallback)) * FT
    pos["icao"] = pos.icao.map(lambda i: f"{int(i):06x}")
    vel["icao"] = vel.icao.map(lambda i: f"{int(i):06x}")
    return pos[["icao", "t", "lat", "lon", "alt_m"]], vel[["icao", "t", "gs_kt", "track_deg", "vrate_fpm"]]


# ---------------------------------------------------------------------------
# What the microphone should hear
# ---------------------------------------------------------------------------

def emission_times(track: Track, t_heard: np.ndarray, c: float, tol: float = 1e-6, max_iter: int = 50):
    """t_e with t_heard - t_e = d(t_e) / c (fixed point; converges because |v_r| < c)."""
    te = t_heard - np.linalg.norm(track.at(t_heard)[0], axis=-1) / c
    for _ in range(max_iter):
        new = t_heard - np.linalg.norm(track.at(te)[0], axis=-1) / c
        if np.max(np.abs(new - te), initial=0.0) < tol:
            return new
        te = new
    return te


def doppler_ratio(pos: np.ndarray, vel: np.ndarray, c: float) -> np.ndarray:
    """Heard / emitted frequency for a source at pos moving with vel, microphone at the origin."""
    d = np.linalg.norm(pos, axis=-1)
    v_r = np.einsum("...i,...i->...", pos, vel) / np.maximum(d, 1e-9)
    return c / (c + v_r)


def predict(track: Track, t_heard: np.ndarray, c: float, delayed: bool = True):
    """Ratio, distance at emission and validity for each heard time. delayed=False uses the
    aircraft's motion at the heard time (wrong; kept to show the difference)."""
    te = emission_times(track, t_heard, c) if delayed else t_heard
    pos, vel, ok = track.at(te)
    return doppler_ratio(pos, vel, c), np.linalg.norm(pos, axis=-1), ok


# ---------------------------------------------------------------------------
# The recording
# ---------------------------------------------------------------------------

def read_audio(path: str, fs_out: int) -> np.ndarray:
    """Mono float audio at fs_out. WAV is read directly; anything else goes through ffmpeg."""
    if path.lower().endswith(".wav"):
        fs, x = wavfile.read(path)
        x = x.astype(np.float64)
        if x.ndim > 1:
            x = x.mean(axis=1)
        g = math.gcd(int(fs), fs_out)
        return signal.resample_poly(x, fs_out // g, int(fs) // g) if fs != fs_out else x
    if not shutil.which("ffmpeg"):
        raise SystemExit("ffmpeg is needed for non-WAV files (sudo apt install ffmpeg), or convert to WAV first")
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", str(fs_out),
                        "-f", "s16le", "-"], capture_output=True, check=True)
    return np.frombuffer(r.stdout, dtype="<i2").astype(np.float64)


@dataclass
class Spectrogram:
    t: np.ndarray          # frame centres, seconds after the start
    logf: np.ndarray       # natural log of frequency, even steps of dlogf
    dlogf: float
    s: np.ndarray          # (frames, bins) whitened log power, float32


def spectrogram(x: np.ndarray, fs: int, win_s: float, hop_s: float, fmin: float, fmax: float,
                dlogf: float = 0.003) -> Spectrogram:
    n, hop = int(round(win_s * fs)), max(1, int(round(hop_s * fs)))
    if len(x) < n:
        raise SystemExit("the recording is shorter than one analysis window")
    f, t, z = signal.stft(x, fs, window="hann", nperseg=n, noverlap=n - hop, boundary=None, padded=False)
    p = np.log10(np.abs(z) ** 2 + 1e-20)                          # (freq, frames)
    logf = np.arange(math.log(fmin), math.log(fmax), dlogf)
    lin = np.interp(np.exp(logf), f, np.arange(len(f)))          # fractional bin of each log frequency
    i0 = np.clip(np.floor(lin).astype(int), 0, len(f) - 2)
    w = (lin - i0)[:, None]
    s = (p[i0] * (1 - w) + p[i0 + 1] * w).T                     # (frames, log bins)
    med = np.median(s, axis=0)
    spread = 1.4826 * np.median(np.abs(s - med), axis=0)
    s = (s - med) / np.where(spread > 0, spread, 1.0)
    return Spectrogram(t, logf, dlogf, s.astype(np.float32))


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

@dataclass
class Model:
    """The predicted sweep on a fine time grid (seconds after the clip's start, as heard)."""
    t: np.ndarray
    logratio: np.ndarray
    dist: np.ndarray
    ok: np.ndarray


def model_for(track: Track, sg: Spectrogram, c: float, max_shift: float, delayed: bool = True) -> Model:
    lo = sg.t[0] - NULL_OFFSETS_S.max() - max_shift - 1
    hi = sg.t[-1] + NULL_OFFSETS_S.max() + max_shift + 1
    t = np.arange(lo, hi, 0.02)
    ratio, dist, ok = predict(track, t, c, delayed)
    return Model(t, np.log(ratio), dist, ok)


def _frames(model: Model, sg: Spectrogram, shift: float, use_range: float):
    """Frames where the shifted curve is valid and close enough, its log ratio and weight."""
    tm = sg.t - shift
    idx = np.clip(np.round((tm - model.t[0]) / (model.t[1] - model.t[0])).astype(int), 0, len(model.t) - 1)
    inside = (tm >= model.t[0]) & (tm <= model.t[-1])
    use = inside & model.ok[idx] & (model.dist[idx] <= use_range)
    j = np.nonzero(use)[0]
    return j, model.logratio[idx[j]], 1.0 / np.maximum(model.dist[idx[j]], 50.0)


def score_curve(sg: Spectrogram, j: np.ndarray, logratio: np.ndarray, w: np.ndarray, harmonics: int,
                min_frames: int = 20) -> tuple[np.ndarray, int]:
    """Weighted mean of the whitened spectrogram along f0 * ratio(t) * k, k = 1..harmonics,
    for every f0 on the log grid at once. Returns the score per f0 bin and the frames used."""
    nb = sg.s.shape[1]
    if len(j) < min_frames:
        return np.full(nb, np.nan, np.float32), len(j)
    g = np.round(logratio / sg.dlogf).astype(int)
    hk = np.round(np.log(np.arange(1, harmonics + 1)) / sg.dlogf).astype(int)
    pad_lo, pad_hi = max(0, -g.min()), max(0, g.max()) + hk.max()
    width = nb + hk.max()
    sp = np.zeros((len(j), pad_lo + nb + pad_hi), np.float32)
    sp[:, pad_lo:pad_lo + nb] = sg.s[j]
    cols = (pad_lo + g)[:, None] + np.arange(width)[None, :]
    rows = np.arange(len(j))[:, None]
    ww = (w / w.sum()).astype(np.float32)
    a = (sp[rows, cols] * ww[:, None]).sum(axis=0)                  # a[m] = sum_j w_j s[j, m + g_j]
    # n[m] = weight of the frames whose m + g_j falls inside the band, by a running sum
    edges = np.zeros(width + 1, np.float64)
    np.add.at(edges, np.clip(-g, 0, width), ww)
    np.add.at(edges, np.clip(nb - g, 0, width), -ww)
    n = np.cumsum(edges)[:width]
    total = sum(a[k:k + nb] for k in hk)
    count = sum(n[k:k + nb] for k in hk)
    out = np.where(count > 0.5 * len(hk), total / np.maximum(count, 1e-9), np.nan)
    return out.astype(np.float32), len(j)


def best_over(sg: Spectrogram, model: Model, shifts: np.ndarray, use_range: float, harmonics: int, fbins: slice):
    best = (np.nan, 0, 0.0, 0)
    for sh in shifts:
        j, lr, w = _frames(model, sg, sh, use_range)
        sc, nf = score_curve(sg, j, lr, w, harmonics)
        sc = sc[fbins]
        if np.isfinite(sc).any():
            k = int(np.nanargmax(sc))
            if not np.isfinite(best[0]) or sc[k] > best[0]:
                best = (float(sc[k]), k + (fbins.start or 0), float(sh), nf)
    return best


def check(track: Track, sg: Spectrogram, c: float, max_shift: float, use_range: float, harmonics: int,
          fmin: float, fmax: float, delayed: bool = True) -> dict:
    model = model_for(track, sg, c, max_shift, delayed)
    # where the aircraft is closest, as heard, and how fast it was going then
    cpa = int(np.argmin(np.where(model.ok, model.dist, np.inf)))
    pos, vel, _ = track.at(np.array([model.t[cpa]]))
    row = {"icao": track.icao, "cpa_s": float(model.t[cpa]), "cpa_m": float(model.dist[cpa]),
           "speed_ms": float(np.linalg.norm(vel[0])), "frames": 0, "f0_hz": np.nan, "shift_s": np.nan,
           "score": np.nan, "null_mean": np.nan, "null_sd": np.nan, "z": np.nan}
    lo = int(np.searchsorted(sg.logf, math.log(fmin)))
    hi = int(np.searchsorted(sg.logf, math.log(fmax)))
    fb = slice(lo, max(hi, lo + 1))
    step = sg.t[1] - sg.t[0] if len(sg.t) > 1 else 0.05
    shifts = np.arange(-max_shift, max_shift + 1e-9, max(step, 0.1))
    s, k, sh, nf = best_over(sg, model, shifts, use_range, harmonics, fb)
    row["frames"] = nf
    if not np.isfinite(s):
        row["verdict"] = "not in the clip" if model.dist[cpa] <= use_range else "too far"
        return row
    nulls = []
    coarse = np.arange(-max_shift, max_shift + 1e-9, max(2 * step, 0.2))
    for off in NULL_OFFSETS_S:
        ns, _, _, nnf = best_over(sg, model, off + coarse, use_range, harmonics, fb)
        if np.isfinite(ns) and nnf >= 0.5 * nf:
            nulls.append(ns)
    row.update(f0_hz=float(math.exp(sg.logf[k])), shift_s=sh, score=s)
    if len(nulls) >= 8:
        m, sd = float(np.mean(nulls)), float(np.std(nulls, ddof=1))
        z = (s - m) / sd if sd > 0 else np.nan
        row.update(null_mean=m, null_sd=sd, z=z)
        row["verdict"] = "heard" if z >= HEARD_Z else "maybe" if z >= MAYBE_Z else "not heard"
    else:
        row["verdict"] = "clip too short to judge"
    return row


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

def probe(path: str) -> dict:
    """What the file itself says about when and where it was recorded."""
    if not shutil.which("ffprobe"):
        raise SystemExit("ffprobe (part of ffmpeg) is needed: sudo apt install ffmpeg")
    r = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path],
                       capture_output=True, text=True, check=True)
    info = json.loads(r.stdout)
    tags = dict(info.get("format", {}).get("tags", {}))
    for s in info.get("streams", []):
        for k, v in s.get("tags", {}).items():
            tags.setdefault(f"{s.get('codec_type')}:{k}", v)
    keep = {k: v for k, v in tags.items()
            if any(w in k.lower() for w in ("creation", "date", "location", "iso6709", "make", "model"))}
    audio = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
    return {"duration_s": float(info.get("format", {}).get("duration", "nan")),
            "audio": [{"codec": s.get("codec_name"), "rate": s.get("sample_rate"), "channels": s.get("channels")}
                      for s in audio], "tags": keep}


def plot(path: str, sg: Spectrogram, tracks: dict[str, Track], rows: list[dict], c: float, title: str) -> None:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        raise SystemExit("--png needs matplotlib: pip install matplotlib") from None
    from scipy.ndimage import uniform_filter1d
    fig, ax = plt.subplots(figsize=(12, 6))
    f = np.exp(sg.logf)
    step = sg.t[1] - sg.t[0] if len(sg.t) > 1 else 0.05
    shown = uniform_filter1d(sg.s, size=max(1, int(round(0.4 / step))), axis=0)   # 0.4 s average: faint lines show
    hi = float(np.percentile(shown, 99.7))
    ax.pcolormesh(sg.t, f, shown.T, vmin=0.0, vmax=max(hi, 0.5), shading="nearest", cmap="magma", rasterized=True)
    ax.set_yscale("log")
    for n, r in enumerate(rows):
        if not np.isfinite(r["f0_hz"]):
            continue
        tr = tracks[r["icao"]]
        ratio, dist, ok = predict(tr, sg.t - r["shift_s"], c)
        good = ok & (dist <= 5000)
        style = "-" if r["verdict"] == "heard" else ":"
        color = f"C{n % 10}"
        for edge in (0.965, 1.035):                    # brackets around the prediction, so the sound shows
            ax.plot(sg.t[good], edge * r["f0_hz"] * ratio[good], style, color=color, lw=0.9, alpha=0.9,
                    label=f"{r['icao']}: {r['verdict']} (z {r['z']:.1f}, f0 {r['f0_hz']:.0f} Hz)"
                    if edge < 1 else None)
    ax.set_xlabel("seconds after the start")
    ax.set_ylabel("Hz")
    ax.set_title(title)
    if rows:
        ax.legend(loc="upper right", fontsize=8)
    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)


def run_check(a) -> pd.DataFrame:
    start = parse_time(a.start)
    lat, lon = (float(v) for v in a.at.split(","))
    c = speed_of_sound(a.temp_c)
    fs = a.rate
    x = read_audio(a.clip, fs)
    # the sweeps reach about 0.75x to 1.35x their f0, and the harmonics go higher
    sg = spectrogram(x, fs, a.window_s, a.hop_s, a.fmin * 0.7, min(a.fmax * a.harmonics * 1.35, 0.45 * fs))
    dur = len(x) / fs
    t_from = start - pd.Timedelta(seconds=120)
    t_until = start + pd.Timedelta(seconds=dur + 120)
    if a.parquet:
        fixes, vel = tracks_from_parquet(a.parquet, t_from, t_until, a.qnh_hpa)
    else:
        fixes, vel = tracks_from_csv(a.tracks, a.qnh_hpa)
        fixes = fixes[(fixes.t >= t_from) & (fixes.t < t_until)]
    tracks = {t.icao: t for t in build_tracks(fixes, vel, start, (lat, lon), a.ground_m)}
    rows = []
    for tr in tracks.values():
        _, dist, ok = predict(tr, np.arange(-10.0, dur + 10.0, 0.5), c)
        if not (ok & (dist <= a.max_range_m)).any():
            continue
        r = check(tr, sg, c, a.max_shift, a.use_range_m, a.harmonics, a.fmin, a.fmax)
        r["cpa_utc"] = (start + pd.Timedelta(seconds=r["cpa_s"])).isoformat()
        rows.append(r)
    out = pd.DataFrame(rows, columns=["icao", "cpa_utc", "cpa_s", "cpa_m", "speed_ms", "frames", "f0_hz", "shift_s",
                                      "score", "null_mean", "null_sd", "z", "verdict"])
    out = out.sort_values("cpa_s").reset_index(drop=True)
    print(f"{dur:.1f} s of sound from {start.isoformat()}, c = {c:.1f} m/s; "
          f"{len(tracks)} aircraft in the window, {len(out)} within {a.max_range_m:.0f} m")
    if not out.empty:
        print(out.drop(columns=["null_mean", "null_sd"]).round(
            {"cpa_s": 1, "cpa_m": 0, "speed_ms": 1, "f0_hz": 1, "shift_s": 2, "score": 3, "z": 1}).to_string(index=False))
    if a.csv:
        out.to_csv(a.csv, index=False)
    if a.png:
        plot(a.png, sg, tracks, out.to_dict("records"), c, f"{os.path.basename(a.clip)}: predicted sweeps")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("probe", help="print what the file says about its time and place")
    p.add_argument("clip")
    c = sub.add_parser("check", help="look for each aircraft's sweep in the recording")
    c.add_argument("clip", help="WAV, or any audio/video file ffmpeg reads")
    c.add_argument("--start", required=True, help="time of the clip's first sample, with time zone")
    c.add_argument("--at", required=True, metavar="LAT,LON", help="where the microphone was (never committed)")
    c.add_argument("--ground-m", type=float, required=True, help="microphone height above sea level, metres")
    src = c.add_mutually_exclusive_group(required=True)
    src.add_argument("--parquet", help="a day folder from the converter")
    src.add_argument("--tracks", help="CSV: icao,t,lat,lon,alt_ft[,alt_geom_ft,gs_kt,track_deg,vrate_fpm]")
    c.add_argument("--temp-c", type=float, default=10.0, help="air temperature (speed of sound)")
    c.add_argument("--qnh-hpa", type=float, default=None, help="sea-level pressure, for aircraft without GNSS height")
    c.add_argument("--max-range-m", type=float, default=5000.0, help="check aircraft that came this close")
    c.add_argument("--use-range-m", type=float, default=2500.0, help="score the frames while this close")
    c.add_argument("--fmin", type=float, default=40.0)
    c.add_argument("--fmax", type=float, default=1500.0)
    c.add_argument("--harmonics", type=int, default=3)
    c.add_argument("--max-shift", type=float, default=2.0, help="seconds the clip's start may be off")
    c.add_argument("--rate", type=int, default=16000, help="audio is resampled to this rate (Hz)")
    c.add_argument("--window-s", type=float, default=0.25)
    c.add_argument("--hop-s", type=float, default=0.05)
    c.add_argument("--csv", help="write one row per aircraft here")
    c.add_argument("--png", help="draw the spectrogram with the predicted sweeps here (needs matplotlib)")
    a = ap.parse_args()
    if a.cmd == "probe":
        print(json.dumps(probe(a.clip), indent=1))
        return 0
    if a.harmonics < 1 or a.fmin <= 0 or a.fmax <= a.fmin:
        ap.error("need harmonics >= 1 and 0 < fmin < fmax")
    run_check(a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
