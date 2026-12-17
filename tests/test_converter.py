"""beast2parquet as a command-line tool: odd inputs, --stats-json, safe output
(--force, nothing left behind on failure or Ctrl-C), --version.

Needs the build (see test_pipeline.py). The scripted capture comes from the
session fixture `encounter` (conftest.py)."""

import json
import os
import random
import re
import signal
import subprocess
import sys
import time

import pyarrow.parquet as pq
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
B2P = os.path.join(ROOT, "converter", "build", "beast2parquet")
TABLES = ["messages", "identification", "airborne_position", "surface_position", "velocity", "altitude_reply",
          "identity_reply", "all_call", "emergency_status", "operational_status", "target_state", "comm_b",
          "mode_ac", "aircraft"]

pytestmark = pytest.mark.skipif(not os.path.exists(B2P), reason="build converter/ first")


def run(*args, **kw):
    return subprocess.run([B2P, *map(str, args)], capture_output=True, text=True, check=False, **kw)


def rows(outdir):
    return {t: pq.ParquetFile(os.path.join(outdir, t + ".parquet")).metadata.num_rows for t in TABLES}


def leftovers(parent):
    """Staging directories beast2parquet failed to clean up."""
    return [n for n in os.listdir(parent) if "beast2parquet-partial" in n]


def convert(inp, outdir, *extra):
    """Convert with --stats-json, check the run succeeded, return (stats, stdout)."""
    stats = str(outdir) + ".json"
    r = run(inp, "-o", outdir, "--start", "2026-11-19T15:36:00Z", "--stats-json", stats, *extra)
    assert r.returncode == 0, r.stderr
    with open(stats) as f:
        return json.load(f), r.stdout


def test_version():
    r = run("--version")
    assert r.returncode == 0
    with open(os.path.join(ROOT, "converter", "CMakeLists.txt")) as f:
        version = re.search(r"project\(\S+ VERSION (\S+)", f.read()).group(1)
    assert r.stdout == f"beast2parquet {version}\n"


def test_help_lists_new_options():
    r = run("-h")
    assert r.returncode == 0
    for opt in ("--stats-json", "--force", "--version"):
        assert opt in r.stdout


def test_stats_json_matches_parquet(encounter, tmp_path):
    d, _ = encounter
    inp = d / "enc.beast"
    stats, out = convert(inp, tmp_path / "pq", "--id-offset", 1000)
    n = rows(tmp_path / "pq")
    assert {t: v["rows"] for t, v in stats["tables"].items()} == n
    for t in TABLES:
        assert stats["tables"][t]["bytes"] == os.path.getsize(tmp_path / "pq" / (t + ".parquet"))
    assert stats["parquet_bytes"] == sum(v["bytes"] for v in stats["tables"].values())
    assert stats["input"]["bytes"] == os.path.getsize(inp)
    assert stats["decode"]["messages_written"] == n["messages"]
    fr = stats["frames"]
    assert fr["total"] == fr["mode_ac"] + fr["mode_s_short"] + fr["mode_s_long"] + fr["status_skipped"]
    assert fr["outside_window"] == 0
    assert stats["msg_id"] == {"first": 1001, "last": 1000 + n["messages"], "next_id_offset": 1000 + n["messages"]}
    ids = pq.read_table(tmp_path / "pq" / "messages.parquet", columns=["msg_id"])["msg_id"].to_pylist()
    assert (min(ids), max(ids)) == (1001, 1000 + n["messages"])
    pos = stats["positions"]["airborne"]
    assert pos["total"] == n["airborne_position"] == pos["global"] + pos["local"] + pos["unresolved"]
    assert stats["positions"]["surface"]["total"] == n["surface_position"]
    assert stats["start"] == {"time_utc": "2026-11-19T15:36:00Z", "ns": 1795102560 * 10**9, "source": "option"}
    assert stats["receiver"]["estimated"] is True
    assert stats["frames"]["traffic_hours"] == pytest.approx(600 / 3600, abs=1e-3)
    # the printed summary carries the same numbers (pi_ingest.py parses it)
    assert f"decode: {n['messages']} messages written" in out
    assert f"--id-offset {stats['msg_id']['next_id_offset']})" in out


def test_stats_json_time_window(encounter, tmp_path):
    d, _ = encounter
    stats, _ = convert(d / "enc.beast", tmp_path / "pq", "--from", 0.05, "--hours", 0.05)
    fr = stats["frames"]
    assert fr["outside_window"] > 0
    assert fr["total"] == (fr["mode_ac"] + fr["mode_s_short"] + fr["mode_s_long"] + fr["status_skipped"]
                           + fr["outside_window"])
    assert fr["traffic_hours"] == pytest.approx(0.05, abs=1e-3)
    assert stats["decode"]["messages_written"] == rows(tmp_path / "pq")["messages"]


def test_empty_input(tmp_path):
    (tmp_path / "empty.dat").write_bytes(b"")
    stats, out = convert(tmp_path / "empty.dat", tmp_path / "pq")
    assert set(rows(tmp_path / "pq").values()) == {0}
    assert stats["frames"]["total"] == 0 and stats["decode"]["messages_written"] == 0
    assert stats["msg_id"] == {"first": None, "last": None, "next_id_offset": 0}
    assert stats["receiver"] is None
    assert "decode: 0 messages written" in out


def test_garbage_input(tmp_path):
    (tmp_path / "rand.dat").write_bytes(random.Random(421).randbytes(1_000_000))
    stats, _ = convert(tmp_path / "rand.dat", tmp_path / "pq")
    n = rows(tmp_path / "pq")
    assert {t: v["rows"] for t, v in stats["tables"].items()} == n
    assert stats["parser"]["skipped_bytes"] > 0  # resynchronised on garbage
    pq.read_table(tmp_path / "pq" / "messages.parquet")  # files are valid


def test_truncated_input(encounter, tmp_path):
    d, _ = encounter
    data = (d / "enc.beast").read_bytes()
    full, _ = convert(d / "enc.beast", tmp_path / "full")
    cut = len(data) // 2 + 5  # almost surely mid-frame; the partial frame is dropped
    (tmp_path / "cut.dat").write_bytes(data[:cut])
    half, _ = convert(tmp_path / "cut.dat", tmp_path / "cut")
    assert 0 < half["decode"]["messages_written"] < full["decode"]["messages_written"]
    assert half["frames"]["total"] < full["frames"]["total"]
    # every message kept from the truncated file is identical to the full run's
    a = pq.read_table(tmp_path / "cut" / "messages.parquet").to_pandas()
    b = pq.read_table(tmp_path / "full" / "messages.parquet").to_pandas().iloc[: len(a)]
    assert a.equals(b)


def test_stdin_equals_file(encounter, tmp_path):
    d, _ = encounter
    with open(d / "enc.beast", "rb") as f:
        r = subprocess.run([B2P, "-", "-o", tmp_path / "stdin", "--start", "2026-11-19T15:36:00Z"], stdin=f,
                           capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr
    convert(d / "enc.beast", tmp_path / "file")
    assert rows(tmp_path / "stdin") == rows(tmp_path / "file")


def test_refuses_to_overwrite_without_force(encounter, tmp_path):
    d, _ = encounter
    out = tmp_path / "pq"
    convert(d / "enc.beast", out)
    before = {t: (out / (t + ".parquet")).read_bytes() for t in TABLES}

    r = run(d / "enc.beast", "-o", out, "--id-offset", 5)
    assert r.returncode == 1
    assert "--force" in r.stderr and "already holds 14 .parquet" in r.stderr
    assert {t: (out / (t + ".parquet")).read_bytes() for t in TABLES} == before

    stats, _ = convert(d / "enc.beast", out, "--force", "--id-offset", 5)
    ids = pq.read_table(out / "messages.parquet", columns=["msg_id"])["msg_id"].to_pylist()
    assert ids[0] == 6 and stats["msg_id"]["first"] == 6
    assert sorted(os.listdir(out)) == sorted(t + ".parquet" for t in TABLES)
    assert leftovers(out) == [] and leftovers(tmp_path) == []


def test_existing_dir_without_parquet_is_used(encounter, tmp_path):
    d, _ = encounter
    out = tmp_path / "pq"
    out.mkdir()
    (out / "notes.txt").write_text("keep me")
    convert(d / "enc.beast", out)
    assert (out / "notes.txt").read_text() == "keep me"
    assert len(os.listdir(out)) == 15 and leftovers(out) == []


def test_new_nested_outdir_with_trailing_slash(encounter, tmp_path):
    d, _ = encounter
    convert(d / "enc.beast", str(tmp_path / "a" / "b") + "/")
    assert rows(tmp_path / "a" / "b")["messages"] > 0
    assert leftovers(tmp_path / "a") == []


def test_read_error_leaves_nothing(tmp_path):
    r = run(tmp_path, "-o", tmp_path / "pq")  # a directory as input: read() fails with EISDIR
    assert r.returncode == 1
    assert "read error" in r.stderr and "nothing written" in r.stderr
    assert not (tmp_path / "pq").exists() and leftovers(tmp_path) == []


def test_bad_numbers_rejected(tmp_path):
    (tmp_path / "e.dat").write_bytes(b"")
    for args in (["--id-offset", "-5"], ["--id-offset", "1.5"], ["--rows-per-group", "0"], ["--from", "-1"]):
        r = run(tmp_path / "e.dat", "-o", tmp_path / "pq", *args)
        assert r.returncode == 1 and "bad value" in r.stderr, args
    assert not (tmp_path / "pq").exists()


def test_sigint_leaves_nothing(encounter, tmp_path):
    d, _ = encounter
    out = tmp_path / "pq"
    p = subprocess.Popen([B2P, "-", "-o", out], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE)
    p.stdin.write((d / "enc.beast").read_bytes()[:100_000])
    p.stdin.flush()
    time.sleep(0.5)  # the converter is now blocked reading stdin, staging directory created
    assert leftovers(tmp_path)
    p.send_signal(signal.SIGINT)
    _, err = p.communicate(timeout=30)
    assert p.returncode == 128 + signal.SIGINT, err
    assert b"interrupted" in err
    assert not out.exists() and leftovers(tmp_path) == []


def test_pipeline_can_be_run_twice(encounter, tmp_path):
    """tools/run_pipeline.sh replaces the tables of its earlier run."""
    d, _ = encounter
    inp = tmp_path / "20261119093600_enc.dat"
    inp.write_bytes((d / "enc.beast").read_bytes())
    nproc = tmp_path / "bin" / "nproc"  # not on every system
    nproc.parent.mkdir()
    nproc.write_text("#!/bin/sh\necho 2\n")
    nproc.chmod(0o755)
    env = dict(os.environ, PATH=os.pathsep.join([str(nproc.parent), os.path.dirname(sys.executable),
                                                 os.environ["PATH"]]))
    for _ in range(2):
        r = subprocess.run([os.path.join(ROOT, "tools", "run_pipeline.sh"), str(inp), str(tmp_path / "out"),
                            "--no-db"], env=env, capture_output=True, text=True, check=False)
        assert r.returncode == 0, r.stdout + r.stderr
        assert rows(tmp_path / "out") == rows(d / "pq")
        assert (tmp_path / "out" / "risk_pairs.csv").exists()
