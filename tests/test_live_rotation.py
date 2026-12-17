"""Verify live capture rotation and conversion failure recovery."""

import datetime as dt
import json
from pathlib import Path
from queue import Queue
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from live import pi_ingest


def beast_frame(kind, body_size):
    body = b"\x00" * (body_size - 1) + b"\x1a"
    return b"\x1a" + kind + body.replace(b"\x1a", b"\x1a\x1a")


class ReplaySocket:
    def __init__(self, reads):
        self.now = 1.0
        self.reads = iter(reads)

    def recv(self, _size):
        self.now, data = next(self.reads)
        return data

    def clock(self):
        return self.now

    def settimeout(self, _seconds):
        pass

    def close(self):
        pass


class LiveRotationTest(unittest.TestCase):
    def replay(self, reads):
        sock = ReplaySocket([*reads, (30.0, b"")])
        queued = []

        def collect(queue, _args, _state):
            while (item := queue.get()) is not None:
                path, _start, same_connection = item
                queued.append((Path(path).read_bytes(), same_connection))

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            binary = root / "beast2parquet"
            binary.touch()
            args = ["pi_ingest.py", "--host", "replay", "--out", directory,
                    "--rotate-seconds", "4", "--max-seconds", "20"]
            with (patch.object(sys, "argv", args),
                  patch.object(pi_ingest, "B2P", str(binary)),
                  patch.object(pi_ingest, "processor", collect),
                  patch.object(pi_ingest, "log"),
                  patch.object(pi_ingest.signal, "signal"),
                  patch.object(pi_ingest.socket, "create_connection", return_value=sock),
                  patch.object(pi_ingest.time, "time", sock.clock)):
                self.assertEqual(pi_ingest.main(), 0)
            raw = sorted((root / "raw").glob("*.dat"))
            self.assertEqual([p.read_bytes() for p in raw], [data for data, _ in queued])
        return queued

    def test_rotates_at_every_possible_split(self):
        first = beast_frame(b"1", 9)
        last = beast_frame(b"2", 14)
        for kind, body_size in ((b"1", 9), (b"2", 14), (b"3", 21), (b"4", 21)):
            split_frame = beast_frame(kind, body_size)
            for cut in range(len(split_frame) + 1):
                with self.subTest(kind=kind, cut=cut):
                    reads = [(3.0, first + split_frame[:cut]), (4.0, split_frame[cut:] + last)]
                    expected = [(first, False), (split_frame + last, True)] if cut == 0 else [
                        (first + split_frame, False), (last, True)]
                    self.assertEqual(self.replay(reads), expected)

    def test_frame_takes_multiple_reads_after_rotation(self):
        frame = beast_frame(b"3", 21)
        next_frame = beast_frame(b"2", 14)
        reads = [(3.0, frame[:1]), (4.0, frame[1:8]), (5.0, frame[8:]), (6.0, next_frame)]
        self.assertEqual(self.replay(reads), [(frame, False), (next_frame, True)])

    def test_reconnect_within_a_second_starts_a_new_file(self):
        first, second = beast_frame(b"3", 21), beast_frame(b"2", 14)
        reads = [(3.0, first), (3.1, b""), (3.2, second)]
        self.assertEqual(self.replay(reads), [(first, False), (second, False)])

    def test_disconnect_preserves_partial_frame_bytes(self):
        partial = beast_frame(b"3", 21)[:-1]
        self.assertEqual(self.replay([(3.0, partial)]), [(partial, False)])


class ConversionFailureTest(unittest.TestCase):
    def test_failures_persist_until_the_same_period_succeeds(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            path.write_text('{"next_id_offset": 10, "periods": 2}')
            args = SimpleNamespace(out=directory, receiver=None, dsn=None, max_clock_error=0.5)
            start = dt.datetime(2026, 11, 19, tzinfo=dt.timezone.utc)
            first, second, third = "first_beast.dat", "second_beast.dat", "third_beast.dat"
            success = subprocess.CompletedProcess([], 0, "decode: 1 messages written\n--id-offset 11", "")
            failed = subprocess.CompletedProcess([], 1, "", "could not write Parquet")

            def process(state, periods, results):
                queue = Queue()
                for period in periods:
                    queue.put((period, start, False))
                queue.put(None)
                with (patch.object(pi_ingest.subprocess, "run", side_effect=results),
                      patch.object(pi_ingest, "log")):
                    pi_ingest.processor(queue, args, state)
                return json.loads(path.read_text())

            expected_failures = {
                first: {"start_utc": start.isoformat(), "returncode": 1, "error": "could not write Parquet"},
                second: {"start_utc": start.isoformat(), "returncode": None, "error": "converter unavailable"},
            }

            def conversion_results():
                yield failed
                yield OSError("converter unavailable")
                reloaded = pi_ingest.State(str(path))
                self.assertEqual(reloaded.data["failed_conversions"], expected_failures)
                self.assertEqual(reloaded.data["next_id_offset"], 10)
                yield success

            states = process(pi_ingest.State(str(path)), [first, second, third], conversion_results())
            self.assertEqual(states["failed_conversions"], expected_failures)
            self.assertEqual((states["next_id_offset"], states["periods"]), (11, 3))

            retry = subprocess.CompletedProcess([], 0, "decode: 1 messages written\n--id-offset 12", "")
            states = process(pi_ingest.State(str(path)), [first], [retry])
            self.assertEqual(states["failed_conversions"], {second: expected_failures[second]})
            self.assertEqual((states["next_id_offset"], states["periods"]), (12, 4))
