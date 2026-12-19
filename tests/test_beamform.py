"""tools/beamform.py: frames, the union rule, pairing, and the whole path on a synthetic two-antenna scene."""

import csv
import os
import shutil
import subprocess
import sys

import numpy as np
import pyarrow.parquet as pq
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import beamform as bf  # noqa: E402
import recordings  # noqa: E402

TOOL = [sys.executable, os.path.join(ROOT, "tools", "beamform.py")]
JOIN = [sys.executable, os.path.join(ROOT, "tools", "join_recordings.py")]


def F(ticks, msg=b"\x8d" + bytes(13), signal=100, typ=0x33):
    return bf.Frame(ticks, signal, typ, msg)


# ------------------------------------------------------------------ no external tools needed

def test_beast_round_trip_with_escapes(tmp_path):
    frames = [F(0x1A1A1A, b"\x8d\x1a" + bytes(12), 0x1A), F(5, b"\x5d\x1a\x00\x00\x00\x00\x00", 7, 0x32)]
    bf.write_beast(frames, tmp_path / "x.beast")
    assert bf.read_beast(tmp_path / "x.beast") == frames


def test_union_keeps_each_frame_once_and_earlier_streams_win():
    a = [F(1000, signal=1), F(5000, b"\x8d\x01" + bytes(12), signal=1)]
    b = [F(1000 + bf.TOL_TICKS, signal=2),          # same bytes within 20 us: a duplicate
         F(1000 + bf.TOL_TICKS + 1, signal=2),      # just outside: another message
         F(1000, b"\x8d\x02" + bytes(12), signal=2)]  # other bytes at the same time: kept
    u = bf.union([a, b])
    assert [f.ticks for f in u] == sorted(f.ticks for f in u)
    assert len(u) == 4
    assert [f for f in u if f.msg == a[0].msg and f.ticks == 1000][0].signal == 1   # rx1's copy kept
    assert any(f.ticks == 1000 + bf.TOL_TICKS + 1 for f in u)


def test_counts_only_adsb():
    msgs = [F(k * 1000, bytes([0x8D, 0xA0, 0, 1, k]) + bytes(9)) for k in range(6)]   # one aircraft, 6 DF17
    msgs += [F(1, bytes([0x5D, 0xA0, 0, 9, 0, 0, 0]), typ=0x32)]                    # DF11 not counted
    assert bf.counts(msgs) == (6, 1)


def test_pairs_need_both_antennas_of_the_same_recording():
    def r(src, rx, ns, fmt="cs16"):
        return recordings.Recording(src, "radio-samples", 4, receiver=rx, iq_format=fmt, name_ns=ns)
    rows = [r("/up/rx1_20261209_120000.sc16", "rx1", 1), r("/up/rx2_20261209_120000.sc16", "rx2", 1),
            r("/up/rx1_20261209_120500.sc16", "rx1", 2),                            # no partner
            r("/up/20261209T082030_x_rx1.dat", "rx1", 3), r("/up/20261209T082030_x_rx2.dat", "rx2", 3),
            r("/up/cap_RX_1_20261209T090000.dat", "rx1", 4),                       # rx_1 / RX-2 spellings
            r("/up/cap_rx-2_20261209T090000.dat", "rx2", 4),
            r("/up/rx1.zip!a/20261209T100000.dat", "rx1", 5),                      # separate archives
            r("/up/rx2.zip!a/20261209T100000.dat", "rx2", 5),
            r("/up/rx1_20261209T110000.dat", "rx1", 6), r("/up/rx2_20261209T110000.dat", "rx2", 6, "cs8"),
            r("/up/a/rx1_20261209T113000.dat", "rx1", 7), r("/up/a/rx2_20261209T113000.dat", "rx2", 7),
            r("/up/b/rx1_20261209T113000.dat", "rx1", 7),                          # copy, other folder
            r("/up/rx1_notime.dat", "rx1", None), r("/up/x_20261209T120000.dat", "", 8)]
    got, skipped = bf.pairs(rows)
    assert [(a.source, b.source) for a, b in got] == [
        ("/up/rx1_20261209_120000.sc16", "/up/rx2_20261209_120000.sc16"),
        ("/up/20261209T082030_x_rx1.dat", "/up/20261209T082030_x_rx2.dat"),
        ("/up/cap_RX_1_20261209T090000.dat", "/up/cap_rx-2_20261209T090000.dat"),
        ("/up/rx1.zip!a/20261209T100000.dat", "/up/rx2.zip!a/20261209T100000.dat"),
        ("/up/a/rx1_20261209T113000.dat", "/up/a/rx2_20261209T113000.dat")]
    why = {row.source: reason for row, reason in skipped}
    assert why["/up/rx1_20261209_120500.sc16"] == "no partner"
    assert "sample format" in why["/up/rx2_20261209T110000.dat"]
    assert why["/up/b/rx1_20261209T113000.dat"].startswith("another copy was paired (/up/a/rx1_")
    assert why["/up/rx1_notime.dat"] == "no time in the name"
    assert "not rx1 or rx2" in why["/up/x_20261209T120000.dat"]
    assert len(skipped) == 6
    # two full copies in two folders: nothing is guessed, and each message names the other paths
    dup = [r("/up/x/rx1_20261209T140000.dat", "rx1", 9), r("/up/x/rx2_20261209T140000.dat", "rx2", 9),
           r("/up/y/rx1_20261209T140000.dat", "rx1", 9), r("/up/y/rx2_20261209T140000.dat", "rx2", 9)]
    got, skipped = bf.pairs(dup)
    assert got == [] and len(skipped) == 4
    why = dict((row.source, reason) for row, reason in skipped)
    assert "/up/y/rx1_20261209T140000.dat" in why["/up/x/rx1_20261209T140000.dat"]
    assert "/up/x/rx2_20261209T140000.dat" in why["/up/x/rx1_20261209T140000.dat"]


def test_drop_shifted_removes_the_delayed_copy_only():
    shift = 12_000_000
    frames = [F(0), F(shift + 100), F(shift + bf.TOL_TICKS + 101), F(5, b"\x8d\x01" + bytes(12)),
              F(shift + 5, b"\x8d\x02" + bytes(12))]
    frames.sort(key=lambda f: f.ticks)
    kept = bf.drop_shifted(frames, shift)
    assert [f.ticks for f in kept] == [0, 5, shift + 5, shift + bf.TOL_TICKS + 101]


def test_noise_level_ignores_zeros():
    x = np.zeros(1000, np.complex64)
    x[600:] = 2.0
    assert bf.noise_level(x) is None                 # mostly zeros: no level yet
    x[:500] = 3.0
    assert bf.noise_level(x) == pytest.approx(3.0)   # zeros left out of the median


# ------------------------------------------------------------------ with Group 09's tools

@pytest.fixture(scope="module")
def scene(tmp_path_factory):
    """One synthetic sky seen by two coherent antennas with independent noise (rx2 0.9x, rotated)."""
    demod = recordings.find_demod(os.environ.get("ADSB_DEMOD"))
    synth = demod and os.path.join(os.path.dirname(demod), "adsb-iqsynth")
    if not demod or not os.path.exists(synth):
        pytest.skip("Group 09's adsb-demod / adsb-iqsynth not built (see docs/new-recordings.md)")
    d = tmp_path_factory.mktemp("beam")
    subprocess.run([synth, "-o", str(d / "clean"), "--format", "cf32", "--no-noise", "--aircraft", "40",
                    "--duration", "3", "--seed", "7", "--max-range", "200"], check=True, capture_output=True)
    s = np.fromfile(d / "clean.sigmf-data", np.complex64)
    sigma = 0.5 * np.percentile(np.abs(s[np.abs(s) > 0]), 50)
    rng = np.random.default_rng(3)

    def noise():
        return (rng.standard_normal(len(s)) + 1j * rng.standard_normal(len(s))).astype(np.complex64) * sigma / np.sqrt(2)

    x1, x2 = s + noise(), 0.9 * np.exp(1.1j) * s + noise()
    scale = 1500 / np.percentile(np.abs(x1), 99.99)
    for x, name in ((x1, "rx1.cs16"), (x2, "rx2.cs16"), (noise() * 1.0, "noise.cs16")):
        iq = np.empty(2 * len(x), np.int16)
        iq[0::2] = np.clip(np.round(x.real * scale), -2047, 2047)
        iq[1::2] = np.clip(np.round(x.imag * scale), -2047, 2047)
        iq.tofile(d / name)
    subprocess.run([demod, str(d / "rx1.cs16"), "--format", "cs16", "--beast", str(d / "rx1.beast"), "--quiet"],
                   check=True)
    return d, demod


def test_check_tells_coherent_from_not(scene):
    d, _ = scene
    ok = subprocess.run(TOOL + ["check", str(d / "rx1.cs16"), str(d / "rx2.cs16"), "--seconds", "3"],
                        capture_output=True, text=True)
    assert ok.returncode == 0 and "coherent and aligned" in ok.stdout, ok.stdout + ok.stderr
    bad = subprocess.run(TOOL + ["check", str(d / "rx1.cs16"), str(d / "noise.cs16"), "--seconds", "3"],
                         capture_output=True, text=True)
    assert bad.returncode == 1 and "NOT coherent" in bad.stdout


def test_decode_beats_one_antenna_and_keeps_all_of_it(scene):
    d, demod = scene
    r = subprocess.run(TOOL + ["decode", str(d / "rx1.cs16"), str(d / "rx2.cs16"), "-o", str(d / "bf.beast"),
                               "--demod", demod], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    alone, both = bf.read_beast(d / "rx1.beast"), bf.read_beast(d / "bf.beast")
    assert bf.counts(both)[0] >= 1.2 * bf.counts(alone)[0] > 50
    assert set(alone) <= set(both)                                  # every rx1 frame, with rx1's time and level
    assert [f.ticks for f in both] == sorted(f.ticks for f in both)
    seen = {}
    for f in both:                                                  # no frame twice within 20 us
        assert all(abs(f.ticks - t) > bf.TOL_TICKS for t in seen.get((f.typ, f.msg), []))
        seen.setdefault((f.typ, f.msg), []).append(f.ticks)


def test_beams_only_still_beat_one_antenna(scene):
    d, demod = scene
    subprocess.run(TOOL + ["decode", str(d / "rx1.cs16"), str(d / "rx2.cs16"), "-o", str(d / "beams.beast"),
                           "--no-singles", "--demod", demod], check=True, capture_output=True)
    assert bf.counts(bf.read_beast(d / "beams.beast"))[0] > bf.counts(bf.read_beast(d / "rx1.beast"))[0]


def test_convert_then_join(scene, tmp_path):
    d, demod = scene
    up = tmp_path / "up"
    up.mkdir()
    for rx in ("rx1", "rx2"):
        shutil.copy(d / f"{rx}.cs16", up / f"{rx}_20261209_120000.sc16")
        os.utime(up / f"{rx}_20261209_120000.sc16", (1, 1))   # not "still downloading"
    work = tmp_path / "work"
    r = subprocess.run(TOOL + ["convert", str(up), "--out", str(work), "--demod", demod],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    rows = list(csv.DictReader(open(work / "recordings_bf.csv")))
    assert len(rows) == 1 and rows[0]["receiver"] == "bf" and rows[0]["status"] == "converted", rows
    assert int(rows[0]["n_messages"]) > 0 and rows[0]["start_utc"].startswith("2026-12-09T18:00:00")
    j = subprocess.run(JOIN + [str(work / "recordings_bf.csv"), "--out", str(tmp_path / "joined")],
                       capture_output=True, text=True)
    assert j.returncode == 0, j.stdout + j.stderr
    out = tmp_path / "joined" / "20261209_bf" / "messages.parquet"
    assert pq.read_metadata(out).num_rows == int(rows[0]["n_messages"])
    again = subprocess.run(TOOL + ["convert", str(up), "--out", str(work), "--demod", demod, "--skip-existing"],
                           capture_output=True, text=True)
    assert again.returncode == 0 and "already done" in again.stdout


def test_convert_no_singles_and_length_check(scene, tmp_path):
    d, demod = scene
    up = tmp_path / "up"
    up.mkdir()
    for rx in ("rx1", "rx2"):   # 3 s of samples; the 'long' pair's names say 10 s
        for stem in (f"{rx}_20261209T120000", f"{rx}_20261209T130000_20261209T130010"):
            shutil.copy(d / f"{rx}.cs16", up / f"{stem}.sc16")
            os.utime(up / f"{stem}.sc16", (1, 1))
    work = tmp_path / "work"
    r = subprocess.run(TOOL + ["convert", str(up), "--out", str(work), "--demod", demod, "--no-singles"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "length disagrees" in r.stderr and "130000" in r.stderr
    rows = list(csv.DictReader(open(work / "recordings_bf.csv")))
    assert len(rows) == 1 and rows[0]["status"] == "converted", rows
    assert "noise levels rx1" in rows[0]["notes"]


def test_unlevelled_start_is_reported_and_recovers(scene, tmp_path):
    """rx1 silent for its first 0.6 s: the level comes from the next second, with a warning."""
    d, demod = scene
    iq = np.fromfile(d / "rx1.cs16", np.int16)
    normal = bf.noise_level(bf.to_complex(iq[2 * 2_400_000:4 * 2_400_000].tobytes(), "cs16"))
    iq[:2 * int(0.6 * 2_400_000)] = 0
    iq.tofile(tmp_path / "rx1z.cs16")
    with open(tmp_path / "rx1z.cs16", "rb") as a, open(d / "rx2.cs16", "rb") as b:
        info = bf.decode_streams(a, b, "cs16", 2.4e6, demod, str(tmp_path), beams=2)
    assert info["noise_rx1"] == pytest.approx(normal, rel=0.1)
    assert any("unscaled" in w for w in info["warnings"]), info["warnings"]


def test_convert_refuses_out_inside_uploads(tmp_path):
    (tmp_path / "up").mkdir()
    r = subprocess.run(TOOL + ["convert", str(tmp_path / "up"), "--out", str(tmp_path / "up" / "w"),
                               "--demod", sys.executable], capture_output=True, text=True)
    assert r.returncode == 2 and "outside" in r.stderr


@pytest.mark.parametrize("fmt", ["cs16", "cs8", "cu8"])
def test_float_stream_decodes_like_the_file(scene, fmt):
    """The cf32 stream fed to adsb-demod gives the very frames of the file in that format (levels included)."""
    d, demod = scene
    iq = np.fromfile(d / "rx1.cs16", np.int16)
    raw = {"cs16": iq, "cs8": np.clip(np.round(iq / 16), -127, 127).astype(np.int8),
           "cu8": np.clip(np.round(iq / 16 + 127.5), 0, 255).astype(np.uint8)}[fmt]
    raw.tofile(d / f"rx1.{fmt}")
    subprocess.run([demod, str(d / f"rx1.{fmt}"), "--format", fmt, "--beast", str(d / f"rx1_{fmt}.beast"), "--quiet"],
                   check=True)
    bf.to_complex(raw.tobytes(), fmt).tofile(d / f"rx1_{fmt}.cf32")
    subprocess.run([demod, str(d / f"rx1_{fmt}.cf32"), "--format", "cf32", "--beast", str(d / f"rx1f_{fmt}.beast"),
                    "--quiet"], check=True)
    native, streamed = bf.read_beast(d / f"rx1_{fmt}.beast"), bf.read_beast(d / f"rx1f_{fmt}.beast")
    assert len(native) > 20   # 8-bit samples lose the weakest aircraft
    assert native == streamed
