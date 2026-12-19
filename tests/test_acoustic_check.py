"""tools/acoustic_check.py on a synthetic recording made from exact physics.

The microphone sits at the origin. Aircraft A flies a straight line past it and hums at
180 Hz with two harmonics; what the microphone gets at time t is that hum as it was made
at the emission time t_e, solved exactly for a straight line (|q + v t_e| = c (t - t_e)),
independently of the tool's own iteration. Below hum at 120/240 Hz and white noise.
Aircraft B also passes close but makes no sound (a spoofed track). Aircraft C passes
8 km away. The test position is an arbitrary point, not a real site.
"""
import math
import os
import shutil
import subprocess
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from scipy.io import wavfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import acoustic_check as ac  # noqa: E402

FS, DUR = 8000, 60.0
LAT0, LON0, GROUND = 40.0, -88.0, 200.0
START = pd.Timestamp("2026-12-19T18:00:00Z")
TEMP = 5.0
C = ac.speed_of_sound(TEMP)
F0, AMPS = 180.0, (1.0, 0.6, 0.4)
# reference point (m east, north, up of the microphone), time of it (s), velocity (m/s)
PLANES = {"a0a0a0": ((0.0, 300.0, 400.0), 30.0, (75.0, 0.0, -3.0)),
          "b0b0b0": ((0.0, -450.0, 350.0), 42.0, (-80.0, 0.0, 0.0)),
          "c0c0c0": ((0.0, 8000.0, 600.0), 30.0, (70.0, 0.0, 0.0))}


def exact_emission(t_r, ref, t_ref, v):
    q = np.asarray(ref) - np.asarray(v) * t_ref                      # position at t = 0
    v = np.asarray(v)
    a = v @ v - C * C
    b = 2 * (q @ v + C * C * t_r)
    cc = q @ q - C * C * t_r ** 2
    root = np.sqrt(b * b - 4 * a * cc)
    te = np.stack([(-b + root) / (2 * a), (-b - root) / (2 * a)])
    te = np.where(te <= t_r[None, :] + 1e-9, te, -np.inf).max(axis=0)  # the one before it is heard
    return te, q + np.outer(te, v)


def fixes(rng=None, planes=None):
    rows = []
    for icao, (ref, t_ref, v) in (planes or PLANES).items():
        for t in np.arange(-90.0, DUR + 90.0, 0.5):
            p = np.asarray(ref) + np.asarray(v) * (t - t_ref)
            if rng is not None:
                p = p + np.r_[rng.normal(0, 3, 2), 0.0]
            lat = LAT0 + math.degrees(p[1] / ac.R_EARTH)
            lon = LON0 + math.degrees(p[0] / (ac.R_EARTH * math.cos(math.radians(LAT0))))
            gs = math.hypot(v[0], v[1])
            rows.append({"icao": icao, "t": (START + pd.Timedelta(seconds=t)).isoformat(), "lat": lat, "lon": lon,
                         "alt_ft": (p[2] + GROUND) / ac.FT, "alt_geom_ft": (p[2] + GROUND) / ac.FT,
                         "gs_kt": gs / ac.KT, "track_deg": math.degrees(math.atan2(v[0], v[1])) % 360,
                         "vrate_fpm": v[2] / ac.FT * 60})
    return pd.DataFrame(rows)


@pytest.fixture(scope="module")
def scene(tmp_path_factory):
    d = tmp_path_factory.mktemp("acoustic")
    rng = np.random.default_rng(4)
    t = np.arange(int(FS * DUR)) / FS
    te, pos = exact_emission(t, *PLANES["a0a0a0"])
    dist = np.linalg.norm(pos, axis=1)
    hum = sum(a * np.sin(2 * np.pi * k * F0 * te) for k, a in enumerate(AMPS, 1)) * (500.0 / dist)
    x = 0.12 * hum + 2.0 * np.sin(2 * np.pi * 120 * t) + 1.0 * np.sin(2 * np.pi * 240 * t) + rng.normal(0, 1, t.size)
    wav = d / "clip.wav"
    wavfile.write(wav, FS, (x / np.abs(x).max() * 30000).astype(np.int16))
    tracks = d / "tracks.csv"
    fixes(rng).to_csv(tracks, index=False)
    return d, wav, tracks


def args(wav, tracks, **kw):
    a = dict(clip=str(wav), start=START.isoformat(), at=f"{LAT0},{LON0}", ground_m=GROUND, geoid_m=0.0, parquet=None,
             tracks=str(tracks), temp_c=TEMP, qnh_hpa=None, max_range_m=5000.0, use_range_m=2500.0, fmin=60.0,
             fmax=500.0, harmonics=3, max_shift=2.0, rate=FS, window_s=0.25, hop_s=0.05, csv=None, png=None)
    a.update(kw)
    return SimpleNamespace(**a)


def test_doppler_ratio():
    v = 70.0
    assert ac.doppler_ratio(np.array([1000.0, 0, 0]), np.array([-v, 0, 0]), C) == pytest.approx(C / (C - v))
    assert ac.doppler_ratio(np.array([1000.0, 0, 0]), np.array([v, 0, 0]), C) == pytest.approx(C / (C + v))
    assert ac.doppler_ratio(np.array([0, 1000.0, 0]), np.array([v, 0, 0]), C) == pytest.approx(1.0)


def test_emission_time_matches_the_exact_solution(tmp_path):
    clean = tmp_path / "clean.csv"
    fixes().to_csv(clean, index=False)                                      # no position noise here
    f, vel = ac.tracks_from_csv(str(clean), None)
    tr = {t.icao: t for t in ac.build_tracks(f, vel, START, (LAT0, LON0), GROUND)}["a0a0a0"]
    t_r = np.linspace(5, 55, 201)
    exact, _ = exact_emission(t_r, *PLANES["a0a0a0"])
    assert np.max(np.abs(ac.emission_times(tr, t_r, C) - exact)) < 1e-3     # flat earth: well under 1 m


def test_heard_silent_and_far(scene):
    _, wav, tracks = scene
    out = ac.run_check(args(wav, tracks)).set_index("icao")
    assert "c0c0c0" not in out.index                                        # 8 km: not checked
    a, b = out.loc["a0a0a0"], out.loc["b0b0b0"]
    assert a.verdict == "heard" and a.z >= 8, a.to_dict()
    assert a.f0_hz == pytest.approx(F0, rel=0.015)
    assert abs(a.shift_s) <= 0.15
    assert a.cpa_m == pytest.approx(500.0, abs=15)
    assert b.verdict == "not heard" and b.z < 3, b.to_dict()                # the spoofed track has no sound


def test_a_late_start_is_found_as_a_shift(scene):
    _, wav, tracks = scene
    late = (START + pd.Timedelta(seconds=1.2)).isoformat()                  # we think it started 1.2 s later
    a = ac.run_check(args(wav, tracks, start=late)).set_index("icao").loc["a0a0a0"]
    assert a.verdict == "heard"
    assert a.shift_s == pytest.approx(1.2, abs=0.15)                         # heard 1.2 s after the prediction


def test_ignoring_the_sound_delay_fits_worse(scene):
    _, wav, tracks = scene
    f, vel = ac.tracks_from_csv(str(tracks), None)
    tr = {t.icao: t for t in ac.build_tracks(f, vel, START, (LAT0, LON0), GROUND)}["a0a0a0"]
    fs, x = wavfile.read(wav)
    sg = ac.spectrogram(x.astype(float), fs, 0.25, 0.05, 60 * 0.7, 500 * 3 * 1.35)
    # with the clock trusted (no shift allowed), the curve made from the motion at the
    # heard time misses the sweep; given room to slide, it needs the travel time (500 m / c)
    right = ac.check(tr, sg, C, 0.0, 2500.0, 3, 60.0, 500.0, delayed=True)
    wrong = ac.check(tr, sg, C, 0.0, 2500.0, 3, 60.0, 500.0, delayed=False)
    assert right["verdict"] == "heard" and right["score"] > 1.5 * wrong["score"], (right, wrong)
    slid = ac.check(tr, sg, C, 2.0, 2500.0, 3, 60.0, 500.0, delayed=False)
    assert slid["shift_s"] == pytest.approx(500.0 / C, abs=0.2)
    assert ac.check(tr, sg, C, 2.0, 2500.0, 3, 60.0, 500.0, delayed=True)["shift_s"] == pytest.approx(0.0, abs=0.15)


def test_parquet_tables_give_the_same_track(scene, tmp_path):
    _, _, tracks = scene
    f = fixes()
    f = f[f.icao == "a0a0a0"].reset_index(drop=True)
    t = pd.to_datetime(f.t, utc=True, format="ISO8601")
    n = len(f)
    ids = np.arange(2 * n, dtype=np.uint64)                                  # position, then velocity, per fix
    msgs = pa.table({"msg_id": pa.array(ids, pa.uint64()),
                     "t": pa.array(np.repeat(t.dt.as_unit("ns").astype("int64").to_numpy(), 2),
                                   pa.timestamp("ns", "UTC")),
                     "icao": pa.array(np.full(2 * n, 0xA0A0A0), pa.int32()),
                     "df": pa.array(np.full(2 * n, 17), pa.int16())})
    pos = pa.table({"msg_id": pa.array(ids[0::2], pa.uint64()), "alt_ft": pa.array(f.alt_ft.round(), pa.int32()),
                    "alt_gnss": pa.array(np.zeros(n, bool)), "lat": pa.array(f.lat), "lon": pa.array(f.lon)})
    vel = pa.table({"msg_id": pa.array(ids[1::2], pa.uint64()), "gs_kt": pa.array(f.gs_kt, pa.float32()),
                    "track_deg": pa.array(f.track_deg, pa.float32()),
                    "vrate_fpm": pa.array(f.vrate_fpm.round(), pa.int32()),
                    "gnss_baro_diff_ft": pa.array(np.zeros(n), pa.int32())})
    for name, tab in (("messages", msgs), ("airborne_position", pos), ("velocity", vel)):
        pq.write_table(tab, tmp_path / f"{name}.parquet")
    fx, v = ac.tracks_from_parquet(str(tmp_path), START - pd.Timedelta(seconds=100), START + pd.Timedelta(seconds=200),
                                   None)
    a = ac.build_tracks(fx, v, START, (LAT0, LON0), GROUND)[0]
    fc, vc = ac.tracks_from_csv(str(tracks), None)
    b = {t.icao: t for t in ac.build_tracks(fc[fc.icao == "a0a0a0"], vc, START, (LAT0, LON0), GROUND)}["a0a0a0"]
    tt = np.linspace(0, 60, 61)
    assert a.icao == "a0a0a0"
    assert np.max(np.abs(a.at(tt)[0] - b.at(tt)[0])) < 15                   # CSV fixes carry 3 m noise, alt rounding
    assert np.max(np.abs(a.at(tt)[1] - b.at(tt)[1])) < 0.5


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_probe_and_command_line(scene, tmp_path):
    _, wav, tracks = scene
    mp4 = tmp_path / "clip.m4a"
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(wav), "-metadata", "creation_time=2026-12-19T18:00:00Z",
                    "-c:a", "aac", str(mp4)], check=True)
    info = ac.probe(str(mp4))
    assert info["audio"] and info["tags"].get("creation_time", "").startswith("2026-12-19T18:00:00")
    out = tmp_path / "heard.csv"
    cmd = [sys.executable, os.path.join(ROOT, "tools", "acoustic_check.py"), "check", str(mp4),
           "--start", START.isoformat(), "--at", f"{LAT0},{LON0}", "--ground-m", str(GROUND), "--tracks", str(tracks),
           "--temp-c", str(TEMP), "--fmin", "60", "--fmax", "500", "--rate", str(FS), "--csv", str(out)]
    pytest.importorskip("matplotlib")
    cmd += ["--png", str(tmp_path / "heard.png")]
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    got = pd.read_csv(out).set_index("icao")
    assert got.loc["a0a0a0", "verdict"] == "heard" and got.loc["b0b0b0", "verdict"] == "not heard"
    assert (tmp_path / "heard.png").stat().st_size > 10_000


def test_start_needs_a_time_zone():
    with pytest.raises(ValueError):
        ac.parse_time("2026-12-19T12:00:00")


# ---------------------------------------------------------------------------
# tools/adsblol_tracks.py: adsb.lol's daily archive -> tracks CSV
# ---------------------------------------------------------------------------

import adsblol_tracks as al  # noqa: E402


def _trace(icao, base, pts):
    return {"icao": icao, "timestamp": base, "trace": pts}


def _archive(tmp_path):
    """A fake day release: a near aircraft, a far one, one on the ground, one sending GNSS altitude."""
    import gzip
    import io
    import json
    import tarfile
    base = START.timestamp() - 3600
    lat_n = LAT0 + 0.01                                            # about 1.1 km north
    traces = {
        "a1a1a1": _trace("a1a1a1", base, [[3600 + k, lat_n, LON0 + 0.001 * k, 2000, 140, 90, 0, -700, None, "adsb_icao",
                                           2150, -690, 135, 0] for k in range(0, 60, 2)]),
        "b2b2b2": _trace("b2b2b2", base, [[3600 + k, LAT0 + 1.0, LON0, 30000, 450, 0, 0, 0] for k in range(0, 60, 5)]),
        "c3c3c3": _trace("c3c3c3", base, [[3610 + k, LAT0, LON0 + 0.0005 * k, "ground", 20, 270, 0, None]
                                           for k in range(0, 20, 5)]),
        "~d4d4d4": _trace("~d4d4d4", base, [[3620, LAT0, LON0, 1500, 120, 180, 8, 0]]),
    }
    tar_path = tmp_path / "day.tar"
    with tarfile.open(tar_path, "w") as tar:
        for icao, tr in traces.items():
            data = gzip.compress(json.dumps(tr).encode())
            info = tarfile.TarInfo(f"traces/{icao[-2:]}/trace_full_{icao}.json")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return tar_path


def test_adsblol_cut(tmp_path):
    tar_path = _archive(tmp_path)
    blob = tar_path.read_bytes()                                    # also as a split release
    (tmp_path / "day.tar.aa").write_bytes(blob[:5000])
    (tmp_path / "day.tar.ab").write_bytes(blob[5000:])
    win = (START - pd.Timedelta(minutes=5), START + pd.Timedelta(minutes=5))
    for src in ([str(tar_path)], [str(tmp_path / "day.tar.aa"), str(tmp_path / "day.tar.ab")]):
        d = al.cut(src, (LAT0, LON0), 15.0, *win)
        assert sorted(d.icao.unique()) == ["a1a1a1", "~d4d4d4"]      # b2 is 111 km away; c3 is on the ground
        a = d[d.icao == "a1a1a1"]
        assert len(a) == 30 and (a.alt_ft == 2000).all() and (a.alt_geom_ft == 2150).all()
        g = d[d.icao == "~d4d4d4"].iloc[0]
        assert math.isnan(g.alt_ft) and g.alt_geom_ft == 1500           # flag 8: the altitude is geometric
    with_ground = al.cut([str(tar_path)], (LAT0, LON0), 15.0, *win, ground_ft=618.0)
    assert (with_ground[with_ground.icao == "c3c3c3"].alt_geom_ft == 618.0).all()
    # and the acoustic tool reads it
    out = tmp_path / "tracks.csv"
    with_ground.to_csv(out, index=False)
    f, vel = ac.tracks_from_csv(str(out), None)
    assert set(f.icao) == {"a1a1a1", "c3c3c3", "~d4d4d4"} and vel is not None
    assert f[f.icao == "a1a1a1"].h_m.iloc[0] == pytest.approx(2150 * ac.FT)    # GNSS height preferred


# ---------------------------------------------------------------------------
# The harder cases from the review: edges, far and slow aircraft, ghosts, inputs
# ---------------------------------------------------------------------------

HARD = {"a0a0a0": ((0.0, 300.0, 400.0), 30.0, (75.0, 0.0, -3.0)),      # heard, 500 m
        "f0f0f0": ((0.0, 1950.0, 445.0), 40.0, (-70.0, 0.0, 0.0)),     # heard, 2,000 m, its own loud engine
        "d0d0d0": ((0.0, 400.0, 300.0), 2.0, (80.0, 0.0, 0.0)),        # silent, closest 2 s into the clip
        "e0e0e0": ((0.0, -600.0, 360.0), 32.0, (90.0, 0.0, 0.0)),      # silent ghost beside a0a0a0
        "a1b2c3": ((0.0, -500.0, 330.0), 30.0, (1.0, 0.0, 0.0))}       # hovering, humming all the time
SOUNDS = {"a0a0a0": (180.0, 0.12, 500.0), "f0f0f0": (260.0, 0.48, 500.0)}   # f0, amplitude, at distance


@pytest.fixture(scope="module")
def hard(tmp_path_factory):
    d = tmp_path_factory.mktemp("hard")
    rng = np.random.default_rng(9)
    t = np.arange(int(FS * DUR)) / FS
    x = 2.0 * np.sin(2 * np.pi * 120 * t) + rng.normal(0, 1, t.size)
    for icao, (f0, amp, ref_d) in SOUNDS.items():
        te, pos = exact_emission(t, *HARD[icao])
        dist = np.linalg.norm(pos, axis=1)
        x += amp * sum(a * np.sin(2 * np.pi * k * f0 * te) for k, a in enumerate(AMPS, 1)) * (ref_d / dist)
    x += 0.15 * np.sin(2 * np.pi * 300 * t)                              # the hovering one's steady tone
    wav = d / "hard.wav"
    wavfile.write(wav, FS, (x / np.abs(x).max() * 30000).astype(np.int16))
    tracks = d / "tracks.csv"
    fixes(rng, HARD).to_csv(tracks, index=False)
    out = ac.run_check(args(wav, tracks, hop_s=0.1)).set_index("icao")
    return d, wav, tracks, out


def test_far_pass_is_heard(hard):
    f = hard[3].loc["f0f0f0"]
    assert f.verdict == "heard" and f.f0_hz == pytest.approx(260.0, rel=0.015), f.to_dict()
    assert f.cpa_m == pytest.approx(2000.0, rel=0.02)


def test_silent_track_at_the_clip_edge_is_not_heard(hard):
    e = hard[3].loc["d0d0d0"]
    assert e.verdict == "not heard" and e.z < 3, e.to_dict()


def test_ghost_beside_a_real_aircraft_is_not_heard(hard):
    g, a = hard[3].loc["e0e0e0"], hard[3].loc["a0a0a0"]
    assert a.verdict == "heard"
    assert g.verdict == "not heard" and g.z < 3, g.to_dict()
    assert "a0a0a0" in g.note                                           # scored after a0a0a0's sweep was removed


def test_hovering_aircraft_cannot_be_judged(hard):
    h = hard[3].loc["a1b2c3"]
    assert h.verdict.startswith("can't judge"), h.to_dict()


def test_velocity_from_positions_and_resampled_wav(scene, tmp_path):
    _, wav, tracks = scene
    bare = tmp_path / "bare.csv"
    pd.read_csv(tracks).drop(columns=["gs_kt", "track_deg", "vrate_fpm"]).to_csv(bare, index=False)
    fs, x = wavfile.read(wav)
    from scipy.signal import resample_poly
    hi = tmp_path / "clip44k.wav"
    wavfile.write(hi, 44100, np.clip(resample_poly(x.astype(float), 441, 80), -32767, 32767).astype(np.int16))
    a = ac.run_check(args(hi, bare)).set_index("icao").loc["a0a0a0"]
    assert a.verdict == "heard" and a.f0_hz == pytest.approx(F0, rel=0.015), a.to_dict()


def test_csv_odd_values(tmp_path):
    f = fixes()
    f = f[f.icao == "a0a0a0"].copy()
    f["alt_geom_ft"] = np.nan
    f["alt_ft"] = f.alt_ft.astype(object)
    f.loc[f.index[:3], "alt_ft"] = "ground"                             # readsb's word for on the ground
    p = tmp_path / "odd.csv"
    f.to_csv(p, index=False)
    got, _ = ac.tracks_from_csv(str(p), None)
    assert len(got) == len(f) - 3
    for scale in (1, 1000):                                              # unix seconds and milliseconds
        g = f.iloc[3:].copy()
        g["t"] = [t.timestamp() * scale for t in pd.to_datetime(g.t, format="ISO8601")]
        g.to_csv(p, index=False)
        assert ac.tracks_from_csv(str(p), None)[0].t.iloc[0].year == 2026
    g = f.iloc[3:].copy()
    g["t"] = g.t.str.replace("+00:00", "", regex=False)                 # no time zone: refused
    g.to_csv(p, index=False)
    with pytest.raises(SystemExit):
        ac.tracks_from_csv(str(p), None)


def test_height_references():
    icao = pd.Series(["x", "x", "x", "y"])
    baro = pd.Series([1000.0, 1000.0, np.nan, 2000.0])
    geom = pd.Series([1100.0, np.nan, 1100.0, np.nan])
    h = ac.heights(icao, baro, geom, None, qnh_hpa=1023.25, geoid_m=-30.0)
    # x: one median difference (+100 ft) for every point, so no jumps between references
    assert h.iloc[:3].tolist() == pytest.approx([1100 * ac.FT] * 3)
    # y: no GNSS height, so pressure altitude + 10 hPa (about 276 ft) is sea level, plus the geoid
    assert h.iloc[3] == pytest.approx((2000 + 10 * ac.M_PER_HPA / ac.FT) * ac.FT - 30.0)
    # a difference from the velocity messages (the Parquet path) is used the same way
    d = ac.heights(pd.Series(["z"]), pd.Series([3000.0]), pd.Series([np.nan]), pd.Series({"z": -150.0}), None, 0.0)
    assert d.iloc[0] == pytest.approx(2850 * ac.FT)
