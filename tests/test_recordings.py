"""tools/recordings.py and tools/run_pipeline.sh on a folder shaped like the
professor's new uploads: a zip with several receivers and a video, an old
archive from before the cut-off, a plain file, and a download in progress."""

import csv
import hashlib
import os
import shutil
import subprocess
import sys
import zipfile

import pyarrow.parquet as pq
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import recordings  # noqa: E402
from fake_pi import frames  # noqa: E402

TOOL = [sys.executable, os.path.join(ROOT, "tools", "recordings.py")]
PIPELINE = os.path.join(ROOT, "tools", "run_pipeline.sh")


def _sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


@pytest.fixture(scope="module")
def data_dir(encounter, tmp_path_factory):
    d, _ = encounter
    beast = (d / "enc.beast").read_bytes()
    fr = list(frames(beast))
    t0 = fr[0][0]
    with_gap = b"".join(f for ts, f in fr if not 200 <= (ts - t0) / 12e6 < 300)  # 100 s silence

    root = tmp_path_factory.mktemp("uploads")
    video = None
    if shutil.which("ffmpeg"):
        video = root / "v.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=5", "-t", "3",
                        "-y", str(video)], check=True)
    with zipfile.ZipFile(root / "20261214T192114.916818175_3rx_4kvideo.zip", "w") as z:
        z.writestr("raw/rx1_beast.bin", beast, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("raw/rx2_beast.bin", with_gap, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("raw/rx3_samples.cu8", os.urandom(50_000), compress_type=zipfile.ZIP_DEFLATED)
        if video:
            z.write(video, "video/sky.mp4", compress_type=zipfile.ZIP_STORED)
    if video:
        video.unlink()
    (root / "sub").mkdir()
    (root / "sub" / "20261209T120000_rx1.dat").write_bytes(beast)
    old = root / "20261119093600_beast_binary.dat"
    old.write_bytes(beast)
    subprocess.run(["tar", "-czf", "20261119093600_beast_binary.tar.bz2", old.name], cwd=root, check=True)
    old.unlink()
    (root / "Unconfirmed 1.crdownload").write_bytes(os.urandom(1000))
    for p in root.rglob("*"):
        if p.is_file():
            os.utime(p, (p.stat().st_mtime - 3600, p.stat().st_mtime - 3600))
    return root


def test_name_times():
    t = recordings.name_time("20261214T192114.916818175_3rx.zip", -6)
    assert t.isoformat() == "2026-12-15T01:21:14.916818+00:00"
    assert recordings.name_time("20261119093600_beast_binary.tar.bz2", -6).isoformat() == "2026-11-19T15:36:00+00:00"
    assert recordings.name_time("capture.dat", -6) is None
    assert recordings.name_time("20261399T000000.dat", -6) is None
    # the professor's SDR recordings: receiver first, then date_time
    assert recordings.name_time("rx2_20261130_192146.sc16", -6).isoformat() == "2026-12-01T01:21:46+00:00"
    assert recordings.name_ns("20261214T192114.916818175_x", -6) % 1_000_000_000 == 916818175
    assert recordings.name_time("202611190936001.dat", -6) is None  # 15 digits


def test_receiver_labels():
    assert recordings.receiver_label("raw/rx2_beast.bin") == "rx2"
    assert recordings.receiver_label("rx2_20261130_192146.sc16") == "rx2"
    assert recordings.receiver_label("antenna-3.dat") == "antenna3"
    assert recordings.receiver_label("20261214T192114_3rx_4kvideo.zip") == ""  # "3rx" is a count, not a label


def test_beast_sniffing(encounter):
    d, _ = encounter
    beast = (d / "enc.beast").read_bytes()[:65536]
    assert recordings.looks_like_beast(beast)
    assert recordings.looks_like_beast(beast[1000:])  # starting mid-frame
    assert not recordings.looks_like_beast(os.urandom(65536))
    assert recordings.sniff(os.urandom(4096), "x.cu8") == "radio-samples"


def test_scan_classifies_without_touching_anything(data_dir):
    root = data_dir
    before = {p: (_sha(p), p.stat().st_mtime) for p in root.rglob("*") if p.is_file()}
    r = subprocess.run(TOOL + ["scan", str(root)], capture_output=True, text=True, check=True)
    kinds = {line.split()[-1] if "skipped" not in line else "crdownload": line.split()[0]
             for line in r.stdout.splitlines()}
    assert kinds["rx1_beast.bin"] == "adsb-beast" and kinds["rx2_beast.bin"] == "adsb-beast"
    assert kinds["rx3_samples.cu8"] == "radio-samples"
    assert kinds["20261209T120000_rx1.dat"] == "adsb-beast"
    assert "incomplete" in r.stdout and "still downloading" in r.stdout
    assert {p: (_sha(p), p.stat().st_mtime) for p in root.rglob("*") if p.is_file()} == before
    assert sorted(p.name for p in root.rglob("*")) == sorted(p.name for p in before) + ["sub"]


def test_convert_writes_recordings_csv(data_dir, tmp_path):
    root = data_dir
    before = {p: _sha(p) for p in root.rglob("*") if p.is_file()}
    out = tmp_path / "work"
    r = subprocess.run(TOOL + ["convert", str(root), "--out", str(out)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "ranking skipped (--no-rank)" in open(next(out.glob("*rx1_beast.log"))).read()
    assert not list(out.rglob("risk_*"))  # nothing was ranked or scored
    rows = {row["source"]: row for row in csv.DictReader(open(out / "recordings.csv"))}

    rx1 = rows["20261214T192114.916818175_3rx_4kvideo.zip!raw/rx1_beast.bin"]
    assert rx1["status"] == "converted" and rx1["receiver"] == "rx1"
    assert int(rx1["n_messages"]) == 25240 and int(rx1["n_aircraft"]) == 8
    assert rx1["start_utc"] == "2026-12-15T01:21:14.916Z" and rx1["n_gaps"] == "0" and rx1["errors"] == "none"
    assert abs(float(rx1["duration_s"]) - 600) < 1

    rx2 = rows["20261214T192114.916818175_3rx_4kvideo.zip!raw/rx2_beast.bin"]
    assert rx2["n_gaps"] == "1" and "(100 s)" in rx2["gaps_over_limit"]
    assert rx2["gaps_over_limit"].startswith("01:24:3")  # 200 s after 01:21:14.9

    noise = rows["20261214T192114.916818175_3rx_4kvideo.zip!raw/rx3_samples.cu8"]
    if "video/sky.mp4" in " ".join(rows):  # the 3 s video shares its start time: 0.01 s of samples don't fit it
        assert noise["status"].startswith("not converted: length disagrees")
        assert "the video sky.mp4" in noise["notes"]
    elif recordings.find_demod(None):  # demodulated: random bytes hold no messages
        assert noise["status"] == "converted" and int(noise["n_messages"] or 0) == 0
    else:
        assert noise["status"].startswith("not converted: needs Group 09")
    old = rows["20261119093600_beast_binary.tar.bz2!20261119093600_beast_binary.dat"]
    assert old["status"].startswith("skipped: starts before") and old["container"] == "tar"
    assert rows["sub/20261209T120000_rx1.dat"]["status"] == "converted"
    assert rows["Unconfirmed 1.crdownload"]["kind"] == "incomplete"
    if "20261214T192114.916818175_3rx_4kvideo.zip!video/sky.mp4" in rows:
        v = rows["20261214T192114.916818175_3rx_4kvideo.zip!video/sky.mp4"]
        assert v["kind"] == "video" and abs(float(v["duration_s"]) - 3) < 0.5

    # the Parquet output carries the start time from the name, to the nanosecond
    t0 = pq.read_table(out / "20261214T192114.916818175_3rx_4kvideo__rx1_beast" / "messages.parquet",
                       columns=["t"]).column(0)[0].as_py()
    assert str(t0).startswith("2026-12-15 01:21:14.916818")
    # no coordinates anywhere in recordings.csv
    text = (out / "recordings.csv").read_text()
    assert "40.0" not in text and "-88." not in text and "-87." not in text
    # the uploads are untouched
    assert {p: _sha(p) for p in root.rglob("*") if p.is_file()} == before


def test_convert_refuses_output_inside_data(data_dir):
    root = data_dir
    r = subprocess.run(TOOL + ["convert", str(root), "--out", str(root / "work")], capture_output=True, text=True)
    assert r.returncode == 2 and "inside the data folder" in r.stderr
    assert not (root / "work").exists()


def test_dry_run_converts_nothing(data_dir, tmp_path):
    root = data_dir
    r = subprocess.run(TOOL + ["convert", str(root), "--out", str(tmp_path), "--dry-run"],
                       capture_output=True, text=True, check=True)
    assert "would convert" in r.stdout
    assert [p.name for p in tmp_path.iterdir()] == ["recordings.csv"]


def test_pipeline_no_rank_and_flags(encounter, tmp_path):
    d, _ = encounter
    src = tmp_path / "20261214T192114.5_rx9.dat"
    shutil.copy(d / "enc.beast", src)
    r = subprocess.run([PIPELINE, "--no-rank", str(src), str(tmp_path / "out"), "--no-db"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "ranking skipped" in r.stdout and "rank collision risk" not in r.stdout
    assert (tmp_path / "out" / "conversion_stats.json").exists()
    t0 = pq.read_table(tmp_path / "out" / "messages.parquet", columns=["t"]).column(0)[0].as_py()
    assert str(t0).startswith("2026-12-15 01:21:14.5")
    bad = subprocess.run([PIPELINE, str(src), "--nope"], capture_output=True, text=True)
    assert bad.returncode == 2 and "unknown option" in bad.stderr


# ---------------------------------------------------------------- raw IQ

def _demod_tools():
    demod = recordings.find_demod(os.environ.get("ADSB_DEMOD"))
    synth = demod and os.path.join(os.path.dirname(demod), "adsb-iqsynth")
    if not demod or not os.path.exists(synth):
        pytest.skip("Group 09's adsb-demod / adsb-iqsynth not built (see docs/new-recordings.md)")
    return demod, synth


def test_iq_is_listed_with_its_length(tmp_path):
    d = tmp_path / "up"
    d.mkdir()
    (d / "rx2_20261209_120000.sc16").write_bytes(b"\x00\x01" * 2_400_000)  # 1.2 M samples of 4 bytes
    os.utime(d / "rx2_20261209_120000.sc16", (1, 1))
    r = subprocess.run(TOOL + ["scan", str(d), "-o", str(tmp_path / "s.csv")], capture_output=True, text=True,
                       check=True)
    assert "radio-samples" in r.stdout
    row = next(csv.DictReader(open(tmp_path / "s.csv")))
    assert row["iq_format"] == "cs16" and row["receiver"] == "rx2"
    assert float(row["duration_s"]) == 0.5 and row["start_utc"] == "2026-12-09T18:00:00.000Z"
    assert row["end_utc"] == "2026-12-09T18:00:00.500Z"


def test_iq_without_demod_is_not_converted(tmp_path):
    d = tmp_path / "up"
    d.mkdir()
    (d / "rx1_20261209_120000.sc16").write_bytes(os.urandom(4000))
    os.utime(d / "rx1_20261209_120000.sc16", (1, 1))
    r = subprocess.run(TOOL + ["convert", str(d), "--out", str(tmp_path / "w"), "--demod", "/nonexistent"],
                       capture_output=True, text=True)
    assert r.returncode == 2 and "not an executable" in r.stderr


def test_iq_demodulated_and_converted(tmp_path):
    demod, synth = _demod_tools()
    gen = tmp_path / "gen"
    gen.mkdir()
    subprocess.run([synth, "-o", str(gen / "scene"), "--format", "cs16", "--aircraft", "12", "--duration", "4",
                    "--seed", "11"], check=True, capture_output=True)
    up = tmp_path / "up"
    up.mkdir()
    # one recording inside a zip (streamed), one as a plain file
    with zipfile.ZipFile(up / "20261209_iq_capture.zip", "w") as z:
        z.write(gen / "scene.sigmf-data", "rx2_20261209_120000.sc16", compress_type=zipfile.ZIP_DEFLATED)
    shutil.copy(gen / "scene.sigmf-data", up / "rx3_20261209_120000.sc16")
    for p in up.iterdir():
        os.utime(p, (1, 1))
    work = tmp_path / "work"
    r = subprocess.run(TOOL + ["convert", str(up), "--out", str(work), "--demod", demod],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    rows = {row["receiver"]: row for row in csv.DictReader(open(work / "recordings.csv"))}
    for rx in ("rx2", "rx3"):
        row = rows[rx]
        assert row["status"] == "converted" and row["kind"] == "radio-samples", row
        assert int(row["n_messages"]) > 100 and int(row["n_aircraft"]) >= 8
        out = row["out_dir"]
        # first message = name time (sample zero) + the demodulator's counter at that message
        beast = open(out + ".beast", "rb").read(65536)
        tick = recordings.first_counter(beast)
        assert 0 < tick < 4 * 12e6
        t0 = pq.read_table(os.path.join(out, "messages.parquet"), columns=["t"]).column(0)[0].as_py()
        expect = recordings.name_ns("rx_20261209_120000", -6) + round(tick * 1e9 / 12e6)
        assert int(t0.timestamp() * 1e6) == expect // 1000
    # both receivers decoded the same samples: same messages
    assert rows["rx2"]["n_messages"] == rows["rx3"]["n_messages"]


def test_same_name_twice_gets_two_folders(encounter, tmp_path):
    d, _ = encounter
    up = tmp_path / "up"
    for sub in ("a", "b"):
        (up / sub).mkdir(parents=True)
        shutil.copy(d / "enc.beast", up / sub / "20261209T120000_rx1.dat")
        os.utime(up / sub / "20261209T120000_rx1.dat", (1, 1))
    work = tmp_path / "work"
    subprocess.run(TOOL + ["convert", str(up), "--out", str(work)], check=True, capture_output=True)
    outs = [row["out_dir"] for row in csv.DictReader(open(work / "recordings.csv"))]
    assert len(outs) == 2 and len(set(outs)) == 2 and all(os.path.isdir(o) for o in outs)


def test_split_recording_names(tmp_path):
    name = "20261209T082030.830621876_20261209T102859.163955209_20261209T103043.330621876_rx1.dat"
    start, end = recordings.name_span(name, -6)
    assert recordings.iso_ns(start) == "2026-12-09T16:28:59.163955209Z"
    assert (end - start) / 1e9 == pytest.approx(104.1666667, abs=1e-6)
    assert recordings.name_span("20261209T120000_20261209T120100_x.dat", -6)[1] is not None
    assert recordings.name_span("20261214T192114.916818175_3rx_4kvideo.zip", -6)[1] is None
    # a scaled-down piece: 0.5 s at 2.4 MS/s, 4 bytes per sample -> cs16
    d = tmp_path / "up"
    d.mkdir()
    small = "20261209T082030.000000000_20261209T102859.000000000_20261209T102859.500000000_rx2.dat"
    (d / small).write_bytes(os.urandom(4_800_000))
    odd = "20261209T082030.000000000_20261209T102859.000000000_20261209T102859.500000000_rx1.dat"
    (d / odd).write_bytes(os.urandom(3_000_000))  # matches no format
    for p in d.iterdir():
        os.utime(p, (1, 1))
    subprocess.run(TOOL + ["scan", str(d), "-o", str(tmp_path / "s.csv")], check=True, capture_output=True)
    rows = {r["receiver"]: r for r in csv.DictReader(open(tmp_path / "s.csv"))}
    assert rows["rx2"]["kind"] == "radio-samples" and rows["rx2"]["iq_format"] == "cs16"
    assert rows["rx2"]["start_utc"] == "2026-12-09T16:28:59.000Z" and float(rows["rx2"]["duration_s"]) == 0.5
    assert rows["rx1"]["iq_format"] == "" and "unknown format" in rows["rx1"]["notes"]


# ---------------------------------------------------------------- Dec 8 and Dec 14 shapes

def _cs16(seconds, rate=2.4e6, seed=0):
    import numpy as np
    n = int(seconds * rate) * 2
    return np.random.default_rng(seed).normal(0, 300, n).clip(-2048, 2047).astype("<i2").tobytes()


def _cu8(seconds, rate=2.4e6, seed=1):
    import numpy as np
    n = int(seconds * rate) * 2
    return (127.5 + np.random.default_rng(seed).normal(0, 15, n)).clip(0, 255).astype("u1").tobytes()


def _tar_gz(members, mtime):
    import io
    import tarfile
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in members:
            ti = tarfile.TarInfo(name)
            ti.size, ti.mtime = len(data), mtime
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def _scan(d, tmp_path, *extra):
    for p in d.rglob("*"):
        os.utime(p, (1, 1))
    subprocess.run(TOOL + ["scan", str(d), "-o", str(tmp_path / "s.csv")] + list(extra), check=True,
                   capture_output=True)
    return list(csv.DictReader(open(tmp_path / "s.csv")))


def test_tar_inside_zip(tmp_path):
    """Dec 8: Box's zip of a folder holding 20261208T211731.461248969_rx1_and_rx2.tar.gz.
    Every member is listed; the format comes from the samples, the length is checked
    against the time the archive stored for each file."""
    start = recordings.name_ns("20261208T211731", -6) / 1e9
    tgz = _tar_gz([("rx1.dat", _cs16(1.0)), ("rx2.dat", _cs16(1.0, seed=2))], int(start + 1))  # tar keeps whole s
    d = tmp_path / "up"
    d.mkdir()
    with zipfile.ZipFile(d / "20261208T211731_two_channel.zip", "w") as z:
        z.writestr("20261208T211731_two_channel/20261208T211731_rx1_and_rx2.tar.gz", tgz)
    rows = {r["receiver"]: r for r in _scan(d, tmp_path)}
    assert set(rows) == {"rx1", "rx2"}
    for r in rows.values():
        assert r["container"] == "zip/tar" and r["kind"] == "radio-samples" and r["iq_format"] == "cs16"
        assert r["source"].endswith("_rx1_and_rx2.tar.gz!" + r["receiver"] + ".dat")
        assert r["start_utc"] == "2026-12-09T03:17:31.000Z" and float(r["duration_s"]) == 1.0
        assert "agrees with the archive's file time" in r["notes"]


def test_format_from_samples_and_video_length(tmp_path):
    """Dec 14: rx1.dat, rx2.dat (16-bit) and RX_RTLSDR1.dat (8-bit), no format in the
    names; the video with the same start time gives the length to check against."""
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg to make a test video")
    d = tmp_path / "up"
    d.mkdir()
    pre = "20261214T192114.916818175"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x48:rate=10", "-t", "0.5",
                    "-y", str(tmp_path / "v.mp4")], check=True)
    with zipfile.ZipFile(d / f"{pre}_3rx.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"{pre}_3rx/{pre}_rx1.dat", _cs16(0.5))
        z.writestr(f"{pre}_3rx/{pre}_RX_RTLSDR1.dat", _cu8(0.5))
        z.write(tmp_path / "v.mp4", f"{pre}_3rx/{pre}_android.mp4")
    # same layout, but the radio is twice as long as the video: rate or lengths are off
    with zipfile.ZipFile(d / "20261214T200000_odd.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("20261214T200000_rx1.dat", _cs16(1.0))
        z.write(tmp_path / "v.mp4", "20261214T200000_android.mp4")
    rows = {(r["source"].split("!")[0][:15], r["receiver"]): r for r in _scan(d, tmp_path)
            if r["kind"] == "radio-samples"}
    rx1, rtl = rows[("20261214T192114", "rx1")], rows[("20261214T192114", "rtlsdr1")]
    assert rx1["iq_format"] == "cs16" and rtl["iq_format"] == "cu8"
    for r in (rx1, rtl):
        assert "agrees with the video 20261214T192114.916818175_android.mp4" in r["notes"]
        assert r["start_utc"] == "2026-12-15T01:21:14.916Z"
    odd = rows[("20261214T200000", "rx1")]
    assert "disagrees with the video" in odd["notes"] and "4.8 MS/s" in odd["notes"]
    out = subprocess.run(TOOL + ["convert", str(d), "--out", str(tmp_path / "w"), "--dry-run", "--demod",
                                 sys.executable], capture_output=True, text=True)
    st = {r["source"]: r["status"] for r in csv.DictReader(open(tmp_path / "w" / "recordings.csv"))}
    assert st["20261214T200000_odd.zip!20261214T200000_rx1.dat"].startswith("not converted: length disagrees")
    assert st[f"{pre}_3rx.zip!{pre}_3rx/{pre}_RX_RTLSDR1.dat"].startswith("would convert"), out.stdout


def test_iq_in_tar_in_zip_converted(tmp_path):
    demod, synth = _demod_tools()
    gen = tmp_path / "gen"
    gen.mkdir()
    subprocess.run([synth, "-o", str(gen / "scene"), "--format", "cs16", "--aircraft", "12", "--duration", "4",
                    "--seed", "11"], check=True, capture_output=True)
    data = (gen / "scene.sigmf-data").read_bytes()
    start = recordings.name_ns("20261208T211731", -6) / 1e9
    d = tmp_path / "up"
    d.mkdir()
    with zipfile.ZipFile(d / "20261208T211731_two_channel.zip", "w") as z:
        z.writestr("20261208T211731_rx1_and_rx2.tar.gz",
                   _tar_gz([("rx1.dat", data), ("rx2.dat", data)], int(start + 4)))
    for p in d.rglob("*"):
        os.utime(p, (1, 1))
    r = subprocess.run(TOOL + ["convert", str(d), "--out", str(tmp_path / "w"), "--demod", demod],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    rows = list(csv.DictReader(open(tmp_path / "w" / "recordings.csv")))
    assert [x["status"] for x in rows] == ["converted", "converted"]
    assert rows[0]["n_messages"] == rows[1]["n_messages"] and int(rows[0]["n_messages"]) > 100
    assert len({x["out_dir"] for x in rows}) == 2
