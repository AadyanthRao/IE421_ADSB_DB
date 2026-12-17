"""Tests for verify/forecast_check.py on made-up tracks with answers known by hand.

    python3 -m pytest verify/test_forecast_check.py   or   python3 verify/test_forecast_check.py

Needs numpy and pandas. Where risk/collision_risk.py's own libraries are
missing (scipy, pyarrow), they are replaced by empty stand-ins so that its
geometry and state code can still be compared with the copy under test.
"""

from __future__ import annotations

import contextlib
import io
import json
import math
import os
import re
import sys
import tempfile
import types

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import forecast_check as fc  # noqa: E402

MODEL = os.path.join(HERE, "..", "risk", "collision_risk.py")
T0 = 1_795_190_400  # 2026-11-20T16:00:00Z
NS = fc.NS


def opts(*extra):
    return fc.build_parser().parse_args(["tracks.jsonl", "-o", "out", *extra])


def flight(x0, y0, vx, vy, alt=5000.0, climb=0.0, seconds=700, skip=()):
    """One report a second. x/y in NM from 42 N 89 W, speeds in kt, climb in ft/min.
    `skip`: (first, last) second ranges without reception."""
    s = np.array([k for k in range(seconds) if not any(a <= k <= b for a, b in skip)])
    lat = 42.0 + (y0 + vy * s / 3600) / 60
    lon = -89.0 + (x0 + vx * s / 3600) / (60 * math.cos(math.radians(42.0)))
    t = (T0 + s) * NS
    pos = (t, np.column_stack([lat, lon, alt + climb * s / 60]))
    vel = (t, np.column_stack([np.full(len(s), math.hypot(vx, vy)),
                               np.full(len(s), math.degrees(math.atan2(vx, vy)) % 360), np.full(len(s), climb)]))
    return pos, vel


def run(flights, *extra):
    o = opts(*extra)
    pos = {k: v[0] for k, v in flights.items()}
    vel = {k: v[1] for k, v in flights.items()}
    return fc.observe(fc.predict(pos, vel, o), pos, vel, o).set_index("t_s")


def real_model():
    """risk/collision_risk.py itself, with stand-ins for libraries that are not installed."""
    def load():
        ns = types.ModuleType("collision_risk_under_test")
        ns.__file__ = MODEL
        with open(MODEL) as f:
            exec(compile(f.read(), MODEL, "exec"), ns.__dict__)
        return ns
    try:
        return load(), True
    except ImportError:
        pass
    fake = {}
    for name in ("pyarrow", "pyarrow.dataset", "pyarrow.parquet", "scipy", "scipy.spatial", "scipy.stats"):
        fake[name] = types.ModuleType(name)
    fake["pyarrow"].dataset, fake["pyarrow"].parquet = fake["pyarrow.dataset"], fake["pyarrow.parquet"]
    fake["scipy.spatial"].cKDTree = fake["scipy.stats"].ncx2 = fake["scipy.stats"].norm = None
    before = {k: sys.modules.get(k) for k in fake}
    sys.modules.update(fake)
    try:
        return load(), False
    finally:
        for k, v in before.items():
            if v is None:
                del sys.modules[k]
            else:
                sys.modules[k] = v


def test_head_on_pair_is_predicted_and_enters():
    # 20 NM apart, closing at 480 kt = 8 NM a minute: they meet after 150 s and
    # come inside 1 NM after 19/8 min = 142.5 s
    d = run({"A": flight(0, 0, 240, 0), "B": flight(20, 0, -240, 0)})
    r = d.loc[T0]
    assert abs(r.range_nm - 20) < 0.01 and abs(r.t_cpa_s - 150) < 0.1 and r.d_cpa_nm < 0.01
    assert r.group == "entered" and r.complete and r.t_enter_s == 143
    assert r.min_range_nm < 0.01 and r.t_min_s == 150
    assert abs(r.east_60 - 12) < 0.01  # 60 s later: 8 NM closer
    # already inside from 143 s to 157 s, and diverging afterwards
    assert d.loc[T0 + 145].group == "inside now" and d.loc[T0 + 155].group == "inside now"
    assert d.loc[T0 + 160].group == "stayed out"


def test_height_keeps_a_crossing_pair_out():
    d = run({"A": flight(0, 0, 240, 0, alt=5000), "B": flight(20, 0, -240, 0, alt=7000)})
    r = d.loc[T0]
    assert r.group == "stayed out" and r.dz_at_min_ft == 2000 and r.min_range_nm < 0.01


def test_probability_known_values():
    o = opts()
    # dead centre: the horizontal part is 1 - exp(-R^2 / 2 sigma^2)
    for sigma in (0.07, 0.5, 1.77):
        assert abs(fc.p_within(0.0, 1.0, sigma)[0] - (1 - math.exp(-1 / (2 * sigma ** 2)))) < 1e-12
    # large sigma: density at the miss distance times the area of the disc
    want = math.pi * math.exp(-0.5 * 0.2 ** 2) / (2 * math.pi * 50 ** 2)
    assert abs(fc.p_within(10.0, 1.0, 50.0)[0] / want - 1) < 2e-4
    # small sigma with the miss exactly on the edge: slightly under one half
    assert 0.48 < fc.p_within(1.0, 1.0, 0.01)[0] < 0.5
    assert fc.p_within(40.0, 1.0, 0.07)[0] == 0
    # a miss of 1000 ft is on the vertical edge: one half
    assert abs(fc.risk_probability(np.zeros(1), np.array([1000.0]), np.zeros(1), np.zeros(1), o)[0] - 0.5) < 1e-6


def test_probability_against_simulation():
    rng = np.random.default_rng(0)
    z = rng.standard_normal((400_000, 2))
    for d, s in ((0.5, 0.4), (1.2, 0.8), (3.0, 1.77)):
        hit = (np.hypot(z[:, 0] * s + d, z[:, 1] * s) < 1).mean()
        assert abs(fc.p_within(d, 1.0, s)[0] - hit) < 0.004


def test_defaults_are_the_models():
    with open(MODEL) as f:
        text = f.read()
    mine = opts()
    for name in ("step", "max-age", "horizon", "radius-nm", "vertical-ft", "search-nm", "search-ft", "min-alt-ft",
                 "sigma-pos-nm", "sigma-vel-kt", "sigma-alt-ft", "sigma-vrate-fpm"):
        default = re.search(rf'"--{name}", type=float, default=([\d.]+)', text).group(1)
        assert getattr(mine, name.replace("-", "_")) == float(default), name


def test_same_numbers_as_the_model_itself():
    """Irregular tracks with lost velocities, through both programs."""
    model, has_scipy = real_model()
    o = opts()
    rng = np.random.default_rng(4)
    pos, vel, prow, vrow = {}, {}, [], []
    for n in range(6):
        (t, p), (tv, v) = flight(*rng.uniform(-8, 8, 2), *rng.uniform(-250, 250, 2),
                                 alt=rng.uniform(1300, 6000), climb=rng.uniform(-900, 900), seconds=500)
        kp, kv = rng.random(len(t)) < 0.15, rng.random(len(t)) < 0.06
        t, tv = t[kp] + 123_456_000, tv[kv] + 654_321_000
        pos[f"{n:06X}"], vel[f"{n:06X}"] = (t, p[kp]), (tv, v[kv])
        prow += [(a, n, *b) for a, b in zip(t, p[kp])]
        vrow += [(a, n, *b) for a, b in zip(tv, v[kv])]
    P = pd.DataFrame(prow, columns=["t", "icao", "lat", "lon", "alt_ft"])
    V = pd.DataFrame(vrow, columns=["t", "icao", "gs_kt", "track_deg", "vrate_fpm"])
    P["t"], V["t"] = pd.to_datetime(P.t, utc=True), pd.to_datetime(V.t, utc=True)
    theirs = model.states_on_grid(P, V, o.step, o.max_age)
    theirs = theirs[theirs.alt_ft >= o.min_alt_ft]
    theirs = theirs.sort_values(["tg", "icao"]).reset_index(drop=True)
    ours = fc.states(pos, vel, o)
    assert len(ours) == len(theirs) > 300
    assert (ours.icao.map(lambda h: int(h, 16)).to_numpy() == theirs.icao.to_numpy()).all()
    for a, b in (("lat", "lat"), ("lon", "lon"), ("alt", "alt_ft"), ("gs", "gs_kt"), ("trk", "track_deg"),
                 ("vr", "vrate_fpm"), ("age", "age_s")):
        assert np.allclose(ours[a], theirs[b], rtol=0, atol=1e-6), a
    ev = fc.predict(pos, vel, o)
    t_c, d_c, dz_c = model.cpa(*(ev[c].to_numpy() for c in ("rx", "ry", "vx", "vy", "dz", "dvz")), o.horizon)
    assert np.allclose(t_c, ev.t_cpa_s) and np.allclose(d_c, ev.d_cpa_nm) and np.allclose(abs(dz_c), ev.dz_cpa_ft)
    if has_scipy:
        want = model.risk_probability(d_c, abs(dz_c), t_c, ev.age_s.to_numpy(), o.radius_nm, o.vertical_ft)
        assert np.allclose(want, ev.risk, rtol=0, atol=1e-9)


def test_no_future_leak():
    """Whatever happens after a moment, the predictions up to it stay the same."""
    o = opts()
    a, b = flight(0, 0, 240, 0), flight(20, 1, -240, 0)
    cut = 100
    base = fc.predict({"A": a[0], "B": b[0]}, {"A": a[1], "B": b[1]}, o)
    # B's future is replaced by nonsense from the first report after the cut
    t, p = b[0]
    q, w = p.copy(), b[1][1].copy()
    q[cut + 1:] += [0.3, -0.4, 2500]
    w[cut + 1:] = [90, 10, 3000]
    for B, Bv in (((t, q), (t, w)), ((t[:cut + 1], p[:cut + 1]), (t[:cut + 1], b[1][1][:cut + 1]))):
        other = fc.predict({"A": a[0], "B": B}, {"A": a[1], "B": Bv}, o)
        x, y = base[base.t_s <= T0 + cut], other[other.t_s <= T0 + cut]
        assert len(x) == cut // 5 + 1
        pd.testing.assert_frame_equal(x, y)
    after = fc.predict({"A": a[0], "B": (t, q)}, {"A": a[1], "B": (t, w)}, o)
    later = base.merge(after, on="t_s", suffixes=("", "_new")).query(f"t_s > {T0 + cut}")
    assert len(later) and (later.range_nm - later.range_nm_new).abs().min() > 1  # the change does reach later ones


def test_gap_hiding_the_entry_is_unknown_not_a_no():
    # the pass (143 s to 157 s) falls in a 41 s reception gap of one aircraft
    d = run({"A": flight(0, 0, 240, 0), "B": flight(20, 0, -240, 0, skip=[(130, 170)])})
    r = d.loc[T0]
    assert r.group == "no usable outcome" and not r.entered and not r.complete
    # reports at 129 and 171 s count, the 41 seconds between do not
    assert r.seconds_seen == 301 - 41
    # nothing was invented inside the gap: closest seen is 2.8 NM, at 129 s or 171 s
    assert abs(r.min_range_nm - 2.8) < 0.01


def test_short_gap_is_bridged_and_long_one_is_not():
    for missing, complete in ((9, True), (10, False)):  # reports 10 s and 11 s apart
        d = run({"A": flight(0, 0, 240, 0), "B": flight(0, 10, 240, 0, skip=[(50, 49 + missing)])})
        assert bool(d.loc[T0].complete) is complete
        # 10 NM apart, they cannot have met and parted in 11 s
        assert d.loc[T0].group == "stayed out"


def test_track_that_ends_is_unknown_when_close():
    # 5 NM apart, side by side; B is lost for good at 100 s
    d = run({"A": flight(0, 0, 240, 0), "B": flight(0, 5, 240, 0, seconds=100)})
    assert d.loc[T0].group == "no usable outcome"
    # 39 NM apart and 101 s left unseen at under 600 kt closing: impossible
    d = run({"A": flight(0, 0, 240, 0), "B": flight(0, 39, 240, 0, seconds=200)})
    assert d.loc[T0].group == "stayed out" and not d.loc[T0].complete


def test_may_be_inside_by_hand():
    o = opts()
    # 3 NM apart at second 10 and again at second 30, closing at most 720 kt = 0.2 NM/s:
    # 2 NM to the volume takes 10 s each way, so only second 20 is possible
    sec = np.array([10, 30])
    got = fc.may_be_inside(sec, np.array([3.0, 3.0]), np.zeros(2), 10, 21, 720.0, o)
    assert list(np.flatnonzero(got)) == [10]
    got = fc.may_be_inside(sec, np.array([3.2, 3.0]), np.zeros(2), 10, 21, 720.0, o)
    assert not got.any()
    # level apart by 5000 ft: 4000 ft at 12000 ft/min takes 20 s each way
    assert not fc.may_be_inside(sec, np.zeros(2), np.full(2, 5000.0), 10, 21, 720.0, o).any()
    assert fc.may_be_inside(np.array([]), np.array([]), np.array([]), 0, 5, 720.0, o).all()


def test_impossible_jump_is_dropped():
    (t, p), _ = flight(0, 0, 240, 0, seconds=20)
    p = p.copy()
    p[7, 1] += 100  # one fix on the other side of the world
    out, removed = fc.drop_jumps({"A": (t, p)}, 1500)
    assert removed == 1 and len(out["A"][0]) == 19 and t[7] not in out["A"][0]
    assert fc.drop_jumps({"A": flight(0, 0, 600, 0)[0]}, 1500)[1] == 0


def frame(rows):
    """rows: (pair, t_s, risk, entered, range_nm)"""
    d = pd.DataFrame(rows, columns=["icao2", "t_s", "risk", "entered", "range_nm"])
    return d.assign(icao1="A", dz_now_ft=0.0, t_enter_s=np.where(d.entered, 50.0, np.nan),
                    group=np.where(d.entered, "entered", "stayed out"))


def test_calibration_counts_by_hand():
    o = opts("--n-boot", "50")
    known = frame([("B", 0, 0.95, True, 2), ("B", 5, 0.92, True, 2), ("C", 0, 0.91, False, 3), ("C", 5, 0.0005, False, 9)])
    lost = frame([("D", 0, 0.97, False, 2)]).assign(group="no usable outcome")
    top = fc.calibration(known, pd.concat([known, lost]), o).iloc[-1]
    assert (top.samples, top.pairs, top.pairs_entered, top.all_samples) == (3, 2, 1, 4)
    assert abs(top.observed - 2 / 3) < 1e-12 and abs(top.predicted - (0.95 + 0.92 + 0.91) / 3) < 1e-12
    assert top.observed_if_unknown_no == 0.5 and top.observed_if_unknown_yes == 0.75


def test_thresholds_by_hand():
    o = opts("--n-boot", "50", "--thresholds", "0.5")
    d = frame([("B", 0, 0.9, True, 8), ("B", 5, 0.4, True, 7), ("C", 0, 0.8, False, 2), ("C", 5, 0.1, False, 1)])
    t = fc.thresholds_table(d, o).set_index("score")
    m, b = t.loc["model"], t.loc["distance now"]
    assert (m.alarms, m.hit_rate, m.false_alarm_rate, m.alarms_correct) == (2, 0.5, 0.5, 0.5)
    assert (m.entries, m.entries_warned, m.median_lead_s) == (1, 1, 50)
    assert (b.alarms, b.hit_rate, b.false_alarm_rate, b.entries_warned) == (2, 0, 1, 0)


def test_entries_of_a_pair_are_merged():
    d = frame([("B", 0, 0.5, True, 1), ("B", 5, 0.5, True, 1), ("B", 5000, 0.5, True, 1), ("C", 0, 0.5, True, 1),
               ("C", 5, 0.5, False, 1)])
    assert fc.entry_ids(d, 300).nunique() == 3


def test_auc_by_hand():
    e = np.array([True, False, True, False])
    assert fc.auc(np.array([4, 3, 2, 1.0]), e) == 0.75
    assert fc.auc(np.array([1, 1, 1, 1.0]), e) == 0.5


def test_interval_resamples_pairs_not_samples():
    rng = np.random.default_rng(0)
    # 2 pairs of 1000 samples each, one always entering: nothing is known beyond "0 to 1"
    code = np.repeat([0, 1], 1000)
    assert fc.resampled_ratio(code.astype(float), np.ones(2000), code, rng, 500) == (0.0, 1.0)


def test_look_ahead_error_by_hand():
    # A flies straight; B turns from east to north at once at second 100
    a = flight(0, 0, 240, 0)
    (t, p), (_, v) = flight(0, 6, 240, 0)
    s = np.arange(len(t))
    after = np.maximum(s - 100, 0) / 3600 * 240  # NM flown since the turn
    p = p.copy()
    p[:, 1] -= after / (60 * math.cos(math.radians(42.0)))
    p[:, 0] += after / 60
    v = v.copy()
    v[s >= 101, 1] = 0.0
    d = run({"A": a, "B": ((t, p), (t, v))})
    e = fc.lookahead_errors(d.loc[[T0 + 100]], opts()).set_index(["lookahead_s", "which"])
    # 60 s after the turn B is 4 NM west and 4 NM north of where a straight line puts it:
    # real separation hypot(4, 10) = 10.77 NM, predicted 6
    assert abs(e.loc[(60, "all pairs"), "range_err_median_nm"] - (math.hypot(4, 10) - 6)) < 0.02
    assert e.loc[(60, "all pairs"), "alt_err_median_ft"] < 1e-6


def test_whole_run_from_a_file():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "t.jsonl")
        with open(path, "w") as f:
            f.write(json.dumps({"error": "undecodable"}) + "\n")
            for ic, ((t, p), (_, v)) in {"AAAAAA": flight(0, 0, 240, 0), "BBBBBB": flight(20, 0, -240, 0)}.items():
                for k in range(len(t)):
                    when = pd.Timestamp(int(t[k]), tz="UTC").isoformat()
                    f.write(json.dumps({"icao": ic, "t_utc": when, "latitude": p[k, 0], "longitude": p[k, 1],
                                        "altitude": p[k, 2]}) + "\n")
                    f.write(json.dumps({"icao": ic, "t_utc": when, "groundspeed": v[k, 0], "track": v[k, 1]}) + "\n")
        argv, sys.argv = sys.argv, ["forecast_check.py", path, "-o", os.path.join(tmp, "o"), "--n-boot", "20"]
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                assert fc.main() == 0
        finally:
            sys.argv = argv
        d = pd.read_csv(os.path.join(tmp, "o", "samples.csv.gz")).set_index("t_s")
        assert d.loc[T0].group == "entered" and d.loc[T0].t_enter_s == 143
        with open(os.path.join(tmp, "o", "summary.txt")) as f:
            assert "1 separate entries" in f.read()


if __name__ == "__main__":
    tests = [(k, v) for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for name, fn in tests:
        fn()
        print("ok  ", name)
    print(f"{len(tests)} passed")
