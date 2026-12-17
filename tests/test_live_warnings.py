"""The live warnings on made-up flights: same numbers as the evaluation, nothing from the future, bounded memory."""

import json
import os
import subprocess
import sys
import time

import numpy as np
import pandas as pd
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, d) for d in ("risk", "verify", "live")]
import kalman  # noqa: E402
import live_engine as le  # noqa: E402
import live_equality as eq  # noqa: E402
import live_warnings as lw  # noqa: E402

NS = le.NS
T0 = 1_800_000_000
AIRPORTS = np.array([[41.0, -87.0, 600.0]])
A, B, C = 0xA00001, 0xA00002, 0xA00003


def flight(icao, lat, lon, alt, speed, track, climb=0.0, seconds=200, start=0.0, again=False, selected=None):
    """Reports of one aircraft, twice a second, as live_warnings.reports gives them."""
    out = []
    for t in np.arange(start, start + seconds, 0.5):
        h, a = (t - start) / 3600, np.radians(track)
        ns = int((T0 + t) * NS) + icao % 7 * 10_000_000  # not exactly at an evaluation moment
        where = [lat + speed * np.cos(a) * h / 60, lon + speed * np.sin(a) * h / 60 / np.cos(np.radians(lat)), alt + climb * h * 60]
        out.append((ns, 0, icao, again, [*where, np.nan]))
        out.append((ns + 1000, 1, icao, again, [speed, track, climb, np.nan]))
        if selected:
            out.append((ns + 2000, 2, icao, False, [selected(t), 1013.25, np.nan, np.nan]))
    return out


def head_on(**kw):
    """Two aircraft 20 NM apart at 8,000 ft flying at each other: they meet after 150 s. A third is far above."""
    east = -88 + 20 / 60 / np.cos(np.radians(41.5))
    return sorted(flight(A, 41.5, -88, 8000, 240, 90, **kw) + flight(B, 41.5, east, 8000, 240, 270, **kw)
                  + flight(C, 41.5, -88, 13000, 240, 90, climb=-900, selected=lambda t: 13000 if t < 60 else 8000, **kw))


def engine():
    return le.Engine(le.load_settings(), AIRPORTS)


def feed(e, stream):
    """All evaluations: {moment in s after T0: result}."""
    out = {}
    for t, kind, icao, again, v in stream:
        for m in e.moments_before(t):
            out[m // NS - T0] = e.evaluate(m)
        lw.give(e, kind, t, icao, again, v)
    return out


def risk(r, a=A, b=B):
    k = np.flatnonzero((r["icao1"] == a) & (r["icao2"] == b))
    return {n: float(r[n][k[0]]) for n in ("probability", "seconds", "distance_nm", "height_ft")} if len(k) else None


def test_head_on_is_announced_with_time_and_distance():
    r = risk(feed(engine(), head_on())[60])
    assert r["probability"] > 0.3 and r["distance_nm"] < 0.5 and r["height_ft"] < 10
    assert abs(r["seconds"] - 90) <= 5


def test_same_as_the_evaluation():
    stream = head_on()
    tables = []
    for kind, n in ((0, 3), (1, 3), (2, 4)):
        rows = [r for r in stream if r[1] == kind]
        tables.append({f"{ic:06X}": (np.array([r[0] for r in rows if r[2] == ic]), np.array([r[4][:n] for r in rows if r[2] == ic]))
                       for ic in {r[2] for r in rows}})
    e = eq.live(iter(stream), AIRPORTS, 0)
    assert len(e) > 100
    b = eq.batch(*tables, e[eq.KEY])
    assert (b.batch > 0.1).any() and np.abs(b.batch - e.live).max() < 1e-9


def test_filter_one_by_one_is_the_whole_track_filter():
    rows = [r for r in head_on() if r[2] == C and r[1] < 2]
    pos, vel = ([r for r in rows if r[1] == k] for k in (0, 1))
    t0 = rows[0][0]
    T, whole = kalman.run(*(np.array(x) for p in (pos, vel) for x in ([(r[0] - t0) / NS for r in p], [r[4][:3] for r in p])))
    f = kalman.Filter()
    steps = [f.step((r[0] - t0) / NS, r[1], r[4][:3]) for r in rows]
    assert np.array_equal(np.array(steps), whole)


def test_a_rebroadcast_counts_until_the_aircraft_sends_its_own_position():
    east = -88 + 20 / 60 / np.cos(np.radians(41.5))
    other = flight(B, 41.5, east, 8000, 240, 270)
    wrong = flight(A, 41.7, -88, 8000, 240, 90, again=True)             # follows somebody else
    own = flight(A, 41.5, -88 + 240 * 50 / 3600 / 60 / np.cos(np.radians(41.5)), 8000, 240, 90, start=50, seconds=150)
    got, alone = feed(engine(), sorted(other + wrong + own)), feed(engine(), sorted(other + own))
    assert risk(got[45]) and not risk(alone[45])
    assert all(risk(got[t]) == risk(alone[t]) for t in range(55, 195, 5))


def test_satellite_height_is_not_used_but_shows_who_sends_a_position(tmp_path):
    t = [pd.Timestamp(T0 + s, unit="s", tz="UTC") for s in (1, 2, 3)]
    tables = {"messages": {"msg_id": [1, 2, 3], "t": t, "icao": [A, A, A], "df": [18, 17, 18]},
              "airborne_position": {"msg_id": [1, 2, 3], "lat": [41.0] * 3, "lon": [-88.0] * 3,
                                    "alt_ft": [8000, 8800, 8000], "alt_gnss": [False, True, False]},
              "velocity": {"msg_id": [9], "gs_kt": [1.0], "track_deg": [1.0], "vrate_fpm": [0]},
              "target_state": {"msg_id": [9], "selected_alt_ft": [1], "baro_setting_hpa": [1.0],
                               "selected_heading_deg": [1.0], "lnav": [True]},
              "aircraft": {"icao": [A], "icao_hex": ["A00001"], "callsign": ["X"], "non_icao": [False]}}
    for name, columns in tables.items():
        pd.DataFrame(columns).to_parquet(tmp_path / f"{name}.parquet")
    got = list(lw.reports(str(tmp_path)))
    assert [r[4][2] for r in got[::2]] == [8000, 8000] and np.isnan(got[1][4][2])
    e = engine()
    for when, kind, icao, again, v in got:
        lw.give(e, kind, when, icao, again, v)
    assert A in e.own and len(e.aircraft[A].fixes) == 1          # the GNSS one is not used, the rebroadcast after it neither


def test_impossible_jump_is_ignored():
    stream = head_on()
    k = next(k for k, r in enumerate(stream) if r[1] == 0 and r[2] == A and r[0] > (T0 + 50) * NS)
    t, kind, icao, again, v = stream[k]
    bad = [*stream[:k], (t, kind, icao, again, [v[0] + 2, *v[1:]]), *stream[k + 1:]]
    assert abs(risk(feed(engine(), bad)[60])["probability"] - risk(feed(engine(), stream)[60])["probability"]) < 0.02


def test_silent_aircraft_are_forgotten_and_late_reports_ignored():
    e = engine()
    feed(e, head_on())
    assert len(e.aircraft) == 3 and max(len(a.fixes) for a in e.aircraft.values()) <= 72
    feed(e, flight(0xA00009, 41.5, -88, 8000, 240, 90, start=900, seconds=70))
    assert set(e.aircraft) == {0xA00009} and e.past[C][1] == 8000       # only its last setting is kept
    feed(e, flight(0xA00009, 41.5, -88, 8000, 240, 90, start=900, seconds=1))
    assert e.late == 4


def test_low_aircraft_at_an_airport_are_left_out():
    def two(alt):
        return sorted(flight(A, 41.0, -87.05, alt, 90, 90) + flight(B, 41.01, -87.05, alt, 90, 90))
    assert risk(feed(engine(), two(1200))[60]) is None and risk(feed(engine(), two(3000))[60])["probability"] > 0.15


def test_warnings_start_and_end():
    def at(p):
        return {"icao1": np.array([A]), "icao2": np.array([B]), "probability": np.array([p]), "seconds": np.array([60.0]),
                "distance_nm": np.array([0.4]), "height_ft": np.array([100.0])}
    w = le.Warnings(0.10)
    assert w.update(0, at(0.09)) == ([], [])
    (one,), ended = w.update(5, at(0.10))
    assert one["pair"] == (A, B) and not ended
    assert w.update(10, at(0.4)) == ([], []) and w.update(15, at(0.2)) == ([], [])
    started, (end,) = w.update(20, at(0.05))
    assert not started and not w.active
    assert (end["start"], end["last"], end["top_time"], end["top"]["probability"]) == (5, 15, 10, 0.4)


def test_csv_and_report(tmp_path):
    path = tmp_path / "w.csv"
    text = lw.run(head_on(), engine(), le.Warnings(0.10), lw.Output(str(path)))
    d = pd.read_csv(path)
    assert "reports: median" in text and "out of order" in text
    assert list(d.columns) == lw.COLUMNS and ((d.hex1 == "A00001") & (d.hex2 == "A00002")).any()
    assert (d.start <= d.end).all() and (d.top_probability >= d.probability).all()


def test_times_are_within_a_step():
    t = lw.Times()
    for x in range(1, 1001):
        t.add(x / 1000)
    assert abs(t.at(.5) / 0.5 - 1) < 0.02 and abs(t.at(.99) / 0.99 - 1) < 0.02 and t.max == 1


def test_only_finished_periods_are_followed(tmp_path):
    assert lw.finished_periods(str(tmp_path)) == []
    for s in ("20261120120000", "20261120120010", "20261120120020", "20261120120030"):
        (tmp_path / "parquet" / s).mkdir(parents=True)
    (tmp_path / "state.json").write_text(json.dumps(
        {"last_period": "20261120120020", "failed_conversions": {"20261120120010_beast.dat": {}}}))
    assert [os.path.basename(p) for p in lw.finished_periods(str(tmp_path))] == ["20261120120000", "20261120120020"]


def test_replay_and_follow_a_capture(encounter, tmp_path):
    """The scripted capture: replayed from the tables, and through the Pi stand-in, pi_ingest.py and --follow."""
    from test_live import _free_port
    d, _ = encounter
    cifp = tmp_path / "cifp"                                             # one airport, far from the traffic
    r = [" "] * 70
    for at, text in ((0, "S"), (4, "P"), (12, "A"), (21, "0"), (32, "N45000000"), (41, "W100000000"), (56, "00600")):
        r[at:at + len(text)] = text
    cifp.write_text("".join(r) + "\n")
    tool = [sys.executable, os.path.join(ROOT, "live", "live_warnings.py"), "--airports", str(cifp)]
    subprocess.run([*tool, str(d / "pq"), "-o", str(tmp_path / "replay.csv")], check=True, capture_output=True)
    replay = pd.read_csv(tmp_path / "replay.csv")
    assert len(replay) and replay.top_probability.max() > 0.3
    port = _free_port()
    speed, rotate = 40, 4
    pi = subprocess.Popen([sys.executable, os.path.join(ROOT, "tools", "fake_pi.py"), str(d / "enc.beast"),
                           "--port", str(port), "--speed", str(speed), "--once"], stdout=subprocess.DEVNULL)
    time.sleep(0.5)
    watch = subprocess.Popen([*tool, "--follow", str(tmp_path / "live"), "-o", str(tmp_path / "live.csv")],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        subprocess.run([sys.executable, os.path.join(ROOT, "live", "pi_ingest.py"), "--host", "127.0.0.1", "--port", str(port),
                        "--out", str(tmp_path / "live"), "--rotate-seconds", str(rotate), "--max-seconds", "20",
                        "--max-clock-error", "0"], check=True, capture_output=True, timeout=120)
        time.sleep(4)
    finally:
        pi.kill()
        watch.send_signal(2)                                             # Ctrl-C
        _, err = watch.communicate(timeout=30)
    live = pd.read_csv(tmp_path / "live.csv")
    assert "evaluations" in err
    top = {(a, b) for a, b, p in zip(replay.hex1, replay.hex2, replay.top_probability) if p > 0.3}
    assert top <= set(zip(live.hex1, live.hex2))


if __name__ == "__main__":
    sys.exit(pytest.main([__file__]))
