"""Live ingest: replay the scripted capture through tools/fake_pi.py and pull
it with live/pi_ingest.py, rotating every few seconds. Every message must
arrive exactly once, with msg_id continuing across periods."""

import glob
import os
import socket
import subprocess
import sys
import time

import pyarrow.parquet as pq

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def test_live_ingest_rotates_without_loss(encounter, tmp_path):
    d, _ = encounter
    port = _free_port()
    pi = subprocess.Popen([sys.executable, os.path.join(ROOT, "tools", "fake_pi.py"), str(d / "enc.beast"),
                           "--port", str(port), "--speed", "40", "--once"], stdout=subprocess.PIPE)
    time.sleep(0.5)
    try:
        r = subprocess.run([sys.executable, os.path.join(ROOT, "live", "pi_ingest.py"), "--host", "127.0.0.1",
                            "--port", str(port), "--out", str(tmp_path), "--rotate-seconds", "4",
                            "--max-seconds", "20"], capture_output=True, text=True, timeout=120)
    finally:
        pi.kill()
    assert r.returncode == 0, r.stdout + r.stderr
    dirs = sorted(glob.glob(str(tmp_path / "parquet" / "*")))
    assert len(dirs) >= 3  # 15 s of replay, 4 s periods
    ids = []
    for p in dirs:
        ids += pq.read_table(os.path.join(p, "messages.parquet"), columns=["msg_id"]).column(0).to_pylist()
    assert ids == list(range(1, 25241))  # all 25,240 messages, numbered continuously across periods
