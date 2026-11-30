"""Shared fixtures: a scripted capture with a known answer, converted once per session."""

import os
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(ROOT, "converter", "build")


def pytest_configure(config):
    config.addinivalue_line("markers", "db: needs a PostgreSQL server (tests/test_db.py; skipped if none)")


@pytest.fixture(scope="session")
def encounter(tmp_path_factory):
    exe = os.path.join(BUILD, "make_encounter")
    b2p = os.path.join(BUILD, "beast2parquet")
    if not (os.path.exists(exe) and os.path.exists(b2p)):
        pytest.skip("build converter/ first")
    d = tmp_path_factory.mktemp("enc")
    subprocess.run([exe, str(d / "enc.beast"), str(d / "truth.csv")], check=True)
    r = subprocess.run([b2p, str(d / "enc.beast"), "-o", str(d / "pq"), "--start", "2026-11-19T15:36:00Z",
                        "--receiver", "40.04,-88.28"], check=True, capture_output=True, text=True)
    return d, r.stdout


