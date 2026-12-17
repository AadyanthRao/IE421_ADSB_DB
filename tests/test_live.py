"""Live ingest: replay the scripted capture through tools/fake_pi.py and pull
it with live/pi_ingest.py, rotating every few seconds. Every message must
arrive exactly once, with msg_id continuing across periods."""

import glob
import os
import socket
import subprocess
import sys
import time

import pytest
import pyarrow.parquet as pq

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _beast_reply(tick, header, address):
    data = int.from_bytes(bytes([header]) + address.to_bytes(3, "big"), "big") << 24
    crc = data
    while crc.bit_length() >= 25:
        crc ^= 0x1FFF409 << (crc.bit_length() - 25)
    parity = crc if header == 11 << 3 else crc ^ address
    body = tick.to_bytes(6, "big") + b"\x80" + (data | parity).to_bytes(7, "big")
    return b"\x1a2" + body.replace(b"\x1a", b"\x1a\x1a")


@pytest.mark.parametrize(("confirm_tick", "reply_tick", "count"), [
    (24_000_000, 36_000_000, 1),
    (24_000_000, 24_000_000 + 61 * 12_000_000, 0),
    (24_000_000, 0, 0),
    ((1 << 48) - 12_000_000, 12_000_000, 1),
])
def test_address_confirmation_across_files(tmp_path, confirm_tick, reply_tick, count):
    converter = os.path.join(ROOT, "converter", "build", "beast2parquet")
    if not os.path.isfile(converter):
        pytest.skip("build converter/ first")
    confirmation = tmp_path / "confirmation.beast"
    reply = tmp_path / "reply.beast"
    confirmation.write_bytes(_beast_reply(confirm_tick, 11 << 3, 0xABC123))
    reply.write_bytes(_beast_reply(reply_tick, 4 << 3, 0xABC123))
    state = tmp_path / "ap-state"

    def convert(source, output, *args):
        dest = tmp_path / output
        subprocess.run([converter, str(source), "-o", str(dest), *args],
                       check=True, capture_output=True, text=True)
        return pq.read_metadata(dest / "messages.parquet").num_rows

    assert convert(confirmation, "first", "--ap-state", str(state)) == 1
    assert convert(reply, "standalone") == 0
    assert convert(reply, "second", "--ap-state", str(state)) == count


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
