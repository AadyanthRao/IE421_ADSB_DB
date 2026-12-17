"""Replay precisely timed TCP reads through the live ingest entry point."""

from pathlib import Path
import sys
import tempfile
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
