"""monitor/live_replay.py on made-up flights: the same file as build_replay.py, the window, outcomes that are
not known yet, and a file that is never seen half written."""

import json
import os
import re
import sys
import threading

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, d) for d in ("risk", "verify", "live", "monitor", "tests")]
import build_replay as br  # noqa: E402
import live_replay as lr  # noqa: E402
import test_monitor_replay as tm  # noqa: E402

NS, T0 = tm.NS, tm.T0
TYPES = {h: v[1:] for h, v in tm.NAMES.items()}
CALLSIGNS = {h: v[0] for h, v in tm.NAMES.items()}


def passing(seconds=700, offset_nm=1.5):
    """Two aircraft at 8,000 ft pass each other 1.5 NM apart after 150 s: warned about, but they do not come close."""
    east = -88 + 20 / 60 / np.cos(np.radians(41.5))
    return sorted(tm.flight(tm.A, 41.5, -88, 8000, 240, 90, seconds) + tm.flight(tm.B, 41.5 + offset_nm / 60, east, 8000, 240, 270, seconds))


def new_live(**more):
    live = lr.Live(tm.AIRPORTS, TYPES, chart=tm.CHART, evidence=[{"new": "autopilot"}], airports_of=lambda view: [], **more)
    live.heard(CALLSIGNS)
    return live


def run(live, stream, look_at=()):
    """Feed the stream; returns the file as it would be written when the data reaches each second of look_at, and at the end."""
    seen, todo = [], sorted(look_at)

    def reports():
        for r in stream:
            if todo and r[0] >= (T0 + todo[0]) * NS:
                todo.pop(0)
                seen.append(live.snapshot(wall=r[0] / NS + 7))
            yield r
    live.run(reports())
    return [*seen, live.snapshot(wall=live.newest / NS + 7)]


def plain(x):
    return json.loads(json.dumps(x))


@pytest.fixture(scope="module")
def both():
    """The head-on meeting of test_monitor_replay.py through build_replay.py's own path and through the live one."""
    stream = tm.head_on()
    o = br.options(850.0)
    warned, counts = br.run_engine(iter(stream), tm.AIRPORTS, 0.10, 850.0)
    P, V = tm.tracks(stream)
    d = br.truth(P, V, {}, tm.AIRPORTS, o)
    ref = br.assemble(warned, counts, P, V, d, o, T0, T0 + 400, tm.NAMES, tm.CHART, 0.10, evidence=[{"new": "autopilot"}],
                      airports_of=lambda view: [])
    return plain(ref), plain(run(new_live(), stream)[-1])


def test_same_file_as_build_replay(both):
    """With the whole recording in the window and every outcome known, the live file is build_replay's, plus its own fields."""
    ref, live = both
    assert set(live) == set(ref)
    assert set(live["meta"]) == set(ref["meta"]) | set(lr.LIVE_META)
    assert set(live["summary"]) == set(ref["summary"]) | set(lr.LIVE_SUMMARY)
    for part in ("aircraft", "warnings", "close", "airports", "evidence"):
        assert live[part] == ref[part] and (len(ref[part]) or part == "airports")
    timing = {"eval_ms_median", "eval_ms_max"}
    assert {k: v for k, v in live["summary"].items() if k not in timing | set(lr.LIVE_SUMMARY)} \
        == {k: v for k, v in ref["summary"].items() if k not in timing}
    assert live["summary"]["window_s"] == 1800 and live["summary"]["unknown_too_soon"] == 0
    moving = {"generated_utc", "title", "recording_utc", "duration_s"}     # the live file ends with the newest report
    assert {k: v for k, v in live["meta"].items() if k not in moving | set(lr.LIVE_META)} \
        == {k: v for k, v in ref["meta"].items() if k not in moving}
    m = live["meta"]
    assert m["live"] is True and m["title"] == "Close-Approach Monitor, live" and m["active_before_window"] == 0
    assert m["data_until_utc"] == br.clock(T0 + 399) and m["behind_s"] == pytest.approx(7, abs=1) and m["build_ms"] > 0
    assert m["updated_utc"] == br.clock(T0 + 406) and m["recording_utc"][0] == br.clock(T0) and m["duration_s"] in (399, 400)


def test_privacy(both):
    text = json.dumps(both[1])
    for secret in ("N787FM", "N12345", "A00001", "A00002", "A00003"):
        assert secret not in text.upper()
    assert not re.search(r'"N[1-9][0-9A-Z]{1,4}"', text) and "receiver" not in text.lower()
    assert all(a["private"] or br.AIRLINE.match(a["label"]) for a in both[1]["aircraft"])


def test_too_soon_then_known():
    """A warning is "too_soon" until 300 s of data after its last moment exist; then it has build_replay's outcome."""
    during, early, at_limit, late = run(new_live(), passing(), look_at=(100, 300, 462))
    (w,) = during["warnings"]
    assert (w["ended"], w["outcome"], w["unknown_why"]) == (False, "unknown", "too_soon")
    assert during["summary"]["unknown_too_soon"] == 1 and during["summary"]["unknown_recording_ends"] == 0
    assert during["meta"]["behind_s"] == pytest.approx(7, abs=1)
    (w,) = early["warnings"]                      # over at 160 s, but only 300 s of data so far
    assert (w["start"], w["end"], w["ended"], w["outcome"], w["unknown_why"]) == (5, 160, True, "unknown", "too_soon")
    assert early["summary"]["warnings_unknown"] == 1 and early["summary"]["pairs_unknown"] == 1
    for known in (at_limit, late):
        (w,) = known["warnings"]
        assert (w["start"], w["end"], w["outcome"], w["unknown_why"]) == (5, 160, "did_not", None)
        s = known["summary"]
        assert (s["unknown_too_soon"], s["warnings_unknown"], s["warnings_did_not"], s["pairs_did_not"]) == (0, 0, 1, 1)
    # one that comes close is known as soon as it is seen inside, as in build_replay.py
    on, after = run(new_live(), tm.head_on(), look_at=(100,))
    assert (on["warnings"][0]["outcome"], on["warnings"][0]["unknown_why"], on["close"]) == ("unknown", "too_soon", [])
    assert after["warnings"][0]["outcome"] == "came_close" and len(after["close"]) == 1


def test_window():
    """Only the last window_s seconds are kept and written."""
    live = new_live(window_s=200)
    lr_rows = lr.SEAL_ROWS
    lr.SEAL_ROWS = 500                  # small pieces, so that whole ones fall out of the window
    try:
        start, middle, end = run(live, passing(900), look_at=(150, 340))
    finally:
        lr.SEAL_ROWS = lr_rows
    assert len(start["warnings"]) == 1 and start["meta"]["t0"] == T0 and start["meta"]["duration_s"] in (150, 151)
    assert middle["meta"]["t0"] == T0 + 140 and middle["meta"]["duration_s"] in (200, 201)
    (w,) = middle["warnings"] if middle["warnings"] else (None,)      # began at 5 s: before the window
    assert w is None and middle["meta"]["active_before_window"] == 0
    m = end["meta"]
    assert m["t0"] == T0 + 700 and m["duration_s"] == 200 and end["warnings"] == [] and end["summary"]["warnings"] == 0
    assert m["recording_utc"] == [br.clock(T0 + 700), br.clock(T0 + 900)]
    for a in end["aircraft"]:
        assert a["t"][0] >= 0 and a["t"][-1] <= 200 and len(a["t"]) in (40, 41)
    assert end["summary"]["evaluations"] == 40 and end["summary"]["positions"] == 2 * 400     # 700 s to 900 s, twice a second
    # and nothing older is held: reports, warnings, timings
    oldest = min(p[0][0] for k in live.kinds for p in k.pieces)
    assert oldest >= (T0 + 700 - 130) * NS      # at most one piece (125 s of one kind) reaches back past the window
    assert live.held()["held_reports"] <= 3 * 500 + 2 * 2 * 2 * 200 and not live.done and len(live.listener.took) == 40
    assert live.listener.ms == []


def test_warning_on_since_before_the_window():
    """A warning still on that began before the window is left out, and counted."""
    live = new_live(window_s=60)
    on, _ = run(live, tm.head_on(), look_at=(120,))
    assert on["warnings"] == [] and on["meta"]["active_before_window"] == 1


def test_tracks_as_the_harness_reads_them():
    """A rebroadcast is not used for an aircraft that sends its own position; a position without a height is no fix."""
    live = new_live()
    own = tm.flight(tm.A, 41.5, -88, 8000, 240, 90, 60)
    again = [(t + 5, k, i, True, v) for t, k, i, _, v in tm.flight(tm.A, 42.5, -88, 8000, 240, 90, 60)]
    only_again = [(t, k, i, True, v) for t, k, i, _, v in tm.flight(tm.B, 41.0, -88, 8000, 240, 90, 60)]
    no_height = [(t + 7, br.lw.POSITION, tm.C, False, [41.2, -88.0, np.nan, np.nan]) for t, *_ in own[::2]]
    setting = [(T0 * NS + 5, br.lw.AUTOPILOT, tm.A, False, [9000.0, 1013.0, np.nan, 1.0])]
    live.run(iter(sorted(own + again + only_again + no_height + setting)))
    P, V, targets = live.tracks(T0)
    assert set(P) == {"A00001", "A00002"} == set(V)
    assert len(P["A00001"][0]) == 120 and P["A00001"][1][:, 0].max() < 42 and len(P["A00002"][0]) == 120
    assert P["A00001"][1].shape == (120, 3) and V["A00001"][1].shape == (120, 3)
    assert list(targets) == ["A00001"] and targets["A00001"][1].tolist()[0][:2] == [9000.0, 1013.0]
    assert np.isnan(targets["A00001"][1][0, 2]) and targets["A00001"][1].shape == (1, 4)
    ref_p, ref_v = tm.tracks(own)
    assert np.array_equal(P["A00001"][0], ref_p["A00001"][0]) and np.array_equal(P["A00001"][1], ref_p["A00001"][1])
    assert np.array_equal(V["A00001"][1], ref_v["A00001"][1])


def test_written_whole(tmp_path):
    """The two files are those of build_replay.write, and a reader never finds part of one."""
    small = {"meta": {"live": True, "n": 0}, "aircraft": []}
    big = {"meta": {"live": True, "n": 1}, "aircraft": [{"t": list(range(200_000))}]}
    lr.write_atomic(big, tmp_path / "a")
    br.write(big, tmp_path / "b")
    for name in ("replay.json", "replay.js"):
        assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes()
    with pytest.raises(ValueError):                 # not a number: nothing is written, nothing is left behind
        lr.write_atomic({"meta": {"x": float("nan")}}, tmp_path / "a")
    assert sorted(os.listdir(tmp_path / "a")) == ["replay.js", "replay.json"]

    out, stop, bad, reads = tmp_path / "a", threading.Event(), [], [0]

    def reader():
        while not stop.is_set():
            try:
                with open(out / "replay.json") as f:
                    r = json.load(f)
                with open(out / "replay.js") as f:
                    js = f.read()
                assert js.startswith("window.REPLAY = {") and js.endswith("};\n")
                json.loads(js[len("window.REPLAY = "):-2])
                assert len(r["aircraft"]) == r["meta"]["n"]
                reads[0] += 1
            except Exception as e:                  # noqa: BLE001  whatever goes wrong is the failure looked for
                bad.append(repr(e))
    t = threading.Thread(target=reader)
    t.start()
    for k in range(60):
        lr.write_atomic(big if k % 2 else small, out)
    stop.set()
    t.join()
    assert bad == [] and reads[0] > 5
    assert sorted(os.listdir(out)) == ["replay.js", "replay.json"]


def test_follow_and_writer(tmp_path, monkeypatch):
    """follow starts with the newest finished period, goes on with each later one, looks at the clock, and ends when told."""
    stream = passing(60)
    parts = {f"p{k}": [r for r in stream if (T0 + 20 * k) * NS <= r[0] < (T0 + 20 * (k + 1)) * NS] for k in range(3)}
    finished = [["p0"], ["p0", "p1"], ["p0", "p1"], ["p0", "p1", "p2"]]
    stop = []

    def periods(out):
        if not finished:
            stop.append(1)
            return ["p0", "p1", "p2"]
        return finished.pop(0)
    monkeypatch.setattr(lr.lw, "finished_periods", periods)
    monkeypatch.setattr(lr.lw, "reports", lambda p: iter(parts[p]))
    monkeypatch.setattr(lr, "callsigns_of", lambda p: CALLSIGNS)
    live = new_live()
    log = open(tmp_path / "log.jsonl", "w")
    writer = lr.Writer(live, tmp_path / "out", every=0.0, log=log)
    live.run(lr.follow("OUT", live, writer.tick, lambda: bool(stop), poll_s=0.0))
    writer.tick(force=True)
    log.close()
    r = json.loads((tmp_path / "out" / "replay.json").read_text())
    assert r["meta"]["live"] is True and r["meta"]["data_until_utc"] == br.clock(T0 + 59)
    assert r["meta"]["recording_utc"][0] == br.clock(T0)       # p0 first: it was the newest when the following began
    assert r["summary"]["positions"] == 2 * 120 and len(r["aircraft"]) == 2
    lines = [json.loads(x) for x in (tmp_path / "log.jsonl").read_text().splitlines()]
    assert writer.count == len(lines) >= 2 and [x["data_until_utc"] for x in lines] == sorted(x["data_until_utc"] for x in lines)
    assert {"behind_s", "write_s", "bytes", "held_reports", "warnings"} <= set(lines[0])

    # a later start takes only the newest period then finished; an unreadable period is left out
    finished[:] = [["p0", "p1"], ["p0", "p1", "p2"]]
    stop.clear()

    def reports(p):
        if p == "p2":
            raise OSError("gone")
        return iter(parts[p])
    monkeypatch.setattr(lr.lw, "reports", reports)
    live = new_live()
    live.run(lr.follow("OUT", live, lambda: None, lambda: bool(stop), poll_s=0.0))
    assert live.first >= (T0 + 20) * NS and live.newest < (T0 + 40) * NS


def test_refused_file_is_not_written(tmp_path, monkeypatch, capsys):
    """When build_replay.py refuses a file for privacy, the file before it stays and the following goes on."""
    live = new_live()
    live.run(iter(passing(60)))
    writer = lr.Writer(live, tmp_path / "out", every=0.0)
    writer.tick(force=True)
    before = (tmp_path / "out" / "replay.json").read_bytes()

    def refuse(*a, **k):
        raise ValueError("label 'N12345' would give away a registration")
    monkeypatch.setattr(lr.br, "check_private", refuse)
    writer.tick(force=True)
    assert (writer.count, writer.refused) == (1, 1) and (tmp_path / "out" / "replay.json").read_bytes() == before
    assert "not written" in capsys.readouterr().err
    monkeypatch.undo()
    writer.tick(force=True)
    assert writer.count == 2


def test_nothing_yet(tmp_path):
    live = new_live()
    assert live.snapshot() is None
    writer = lr.Writer(live, tmp_path / "out")
    writer.tick(force=True)
    assert writer.count == 0 and not (tmp_path / "out").exists()
