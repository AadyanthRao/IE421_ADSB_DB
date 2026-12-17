"""Live ingest: replay the scripted capture through tools/fake_pi.py and pull
it with live/pi_ingest.py, rotating every few seconds. Every message must
arrive exactly once, with msg_id continuing across periods."""

import datetime as dt
import glob
import os
import socket
import subprocess
import sys
import time

import pytest
import pyarrow as pa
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


@pytest.mark.parametrize("ticks", [
    [1, 2, 3, 6, 25],
    [(1 << 48) - 2, (1 << 48) - 1, 0, 2, 7],
    [25_000_001, 26_000_002, 2, 3, 15],
    [24_000_000, 36_000_001, 35_000_002, 36_000_001, 36_000_002],
])
def test_clock_matches_whole_capture_at_every_split(tmp_path, ticks):
    converter = os.path.join(ROOT, "converter", "build", "beast2parquet")
    if not os.path.isfile(converter):
        pytest.skip("build converter/ first")
    frames = [_beast_reply(tick, 11 << 3, 0xABC123) for tick in ticks]
    start = "2026-11-19T15:36:00.123456789Z"
    later_arrival = "2026-11-19T15:37:00Z"

    def convert(name, data, anchor, state=None):
        src = tmp_path / f"{name}.beast"
        src.write_bytes(b"".join(data))
        out = tmp_path / name
        cmd = [converter, str(src), "-o", str(out), "--start", anchor, "--ticks", "--raw"]
        if state is not None:
            cmd.extend(["--ap-state", str(state)])
        subprocess.run(cmd, check=True, capture_output=True)
        table = pq.read_table(out / "messages.parquet", columns=["t", "ticks", "raw"])
        return list(zip(table["t"].cast(pa.int64()).to_pylist(),
                        table["ticks"].to_pylist(), table["raw"].to_pylist()))

    expected = convert("whole", frames, start)
    assert [row[1] for row in expected] == ticks
    assert all(a[0] <= b[0] for a, b in zip(expected, expected[1:]))
    for cut in range(1, len(frames)):
        state = tmp_path / f"state-{cut}"
        first = convert(f"first-{cut}", frames[:cut], start, state)
        second = convert(f"second-{cut}", frames[cut:], later_arrival, state)
        assert first + second == expected

    state.unlink()
    reconnected = convert("reconnected", frames[-1:], later_arrival, state)
    assert reconnected == convert("standalone", frames[-1:], later_arrival)
    assert reconnected[0][0] > expected[-1][0]


HOUR = 3600
SLOW = 12_000_000 * (1 - 50e-6)  # ticks per second of a crystal 50 ppm slow, a cheap receiver's
BASE = 20 * HOUR * 12_000_000


@pytest.mark.parametrize(("files", "limit_s", "corrected"), [
    # (arrival of the first frame in s, ticks) per file. Drift: 0.18 s an hour.
    ([(h * HOUR, [round(1000 + h * HOUR * SLOW), round(1000 + (h * HOUR + 3599) * SLOW)]) for h in range(25)],
     0.5, [3, 6, 9, 12, 15, 18, 21, 24]),
    # The counter restarts 30 min into the first hour, after 10 min without data.
    ([(0, [BASE, BASE + 1800 * 12_000_000, 5]), (HOUR, [1200 * 12_000_000]), (2 * HOUR, [4800 * 12_000_000])],
     0.5, [1]),
    # It restarts between two files.
    ([(0, [BASE]), (HOUR, [5]), (2 * HOUR, [HOUR * 12_000_000])], 0.5, [1]),
    # Ordinary network delay changes nothing: the counter's spacing is kept.
    ([(0, [1000]), (HOUR + 0.2, [1000 + HOUR * 12_000_000])], 0.5, []),
])
def test_carried_clock_is_corrected_when_it_is_off(tmp_path, files, limit_s, corrected):
    converter = os.path.join(ROOT, "converter", "build", "beast2parquet")
    if not os.path.isfile(converter):
        pytest.skip("build converter/ first")
    day = dt.datetime(2026, 11, 19, tzinfo=dt.timezone.utc)
    moved = []
    for i, (arrival, ticks) in enumerate(files):
        src = tmp_path / f"{i}.beast"
        src.write_bytes(b"".join(_beast_reply(t, 11 << 3, 0xABC123) for t in ticks))
        start = (day + dt.timedelta(seconds=arrival)).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"
        r = subprocess.run([converter, str(src), "-o", str(tmp_path / str(i)), "--start", start, "--ap-state",
                            str(tmp_path / "state"), "--max-clock-error", str(limit_s)],
                           check=True, capture_output=True, text=True)
        if "clock: moved by" in r.stdout:
            moved.append(i)
        first = pq.read_table(tmp_path / str(i) / "messages.parquet")["t"].cast(pa.int64())[0].as_py()
        assert abs(first / 1e9 - day.timestamp() - arrival) <= limit_s
    assert moved == corrected


def test_live_ingest_rotates_without_loss(encounter, tmp_path):
    d, _ = encounter
    port = _free_port()
    pi = subprocess.Popen([sys.executable, os.path.join(ROOT, "tools", "fake_pi.py"), str(d / "enc.beast"),
                           "--port", str(port), "--speed", "40", "--once"], stdout=subprocess.PIPE)
    time.sleep(0.5)
    try:
        r = subprocess.run([sys.executable, os.path.join(ROOT, "live", "pi_ingest.py"), "--host", "127.0.0.1",
                            "--port", str(port), "--out", str(tmp_path), "--rotate-seconds", "4",
                            "--max-seconds", "20", "--max-clock-error", "0"], capture_output=True, text=True, timeout=120)
    finally:
        pi.kill()
    assert r.returncode == 0, r.stdout + r.stderr
    dirs = sorted(glob.glob(str(tmp_path / "parquet" / "*")))
    assert len(dirs) >= 3  # 15 s of replay, 4 s periods
    ids = []
    timestamps = []
    for p in dirs:
        table = pq.read_table(os.path.join(p, "messages.parquet"), columns=["msg_id", "t"])
        ids.extend(table["msg_id"].to_pylist())
        timestamps.extend(table["t"].cast(pa.int64()).to_pylist())
    assert ids == list(range(1, 25241))  # all 25,240 messages, numbered continuously across periods
    whole = pq.read_table(d / "pq" / "messages.parquet", columns=["t"])["t"].cast(pa.int64()).to_pylist()
    assert [t - timestamps[0] for t in timestamps] == [t - whole[0] for t in whole]
