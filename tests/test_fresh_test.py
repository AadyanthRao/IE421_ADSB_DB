import json
import os
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "verify"))
import fresh_test as ft  # noqa: E402


def make(tmp_path, t0="2026-12-20T14:00Z", t1="2026-12-21T02:00Z", **k):
    (tmp_path / "messages.parquet").touch()
    plan = str(tmp_path / "plan.json")
    ft.choose(plan, "cifp", "types.csv", [(str(tmp_path), "a", t0, t1)], **k)
    return plan


def test_used_days_are_refused_except_for_a_rehearsal(tmp_path):
    with pytest.raises(SystemExit, match="already used"):
        make(tmp_path, "2026-11-22T14:00Z", "2026-11-23T02:00Z")
    assert json.load(open(make(tmp_path, "2026-11-22T14:00Z", "2026-11-23T02:00Z", rehearsal=True)))["rehearsal"]


def test_one_plan_one_score_same_code(tmp_path, monkeypatch):
    plan = make(tmp_path)
    with pytest.raises(SystemExit, match="made once"):
        make(tmp_path)
    (tmp_path / "plan_scored").touch()
    with pytest.raises(SystemExit, match="already scored"):
        ft.run(plan)
    (tmp_path / "plan_scored").unlink()
    monkeypatch.setattr(ft, "fingerprint", lambda: "other")
    with pytest.raises(SystemExit, match="changed since"):
        ft.run(plan)


def test_verdicts():
    rng = np.random.default_rng(1)
    n = 6000
    entered = rng.random(n) < 0.05
    u = pd.DataFrame({"icao1": [f"{k // 3:06X}" for k in range(n)], "icao2": "FFFFFF", "t_s": np.arange(n) * 1000,
                      "t_enter_s": np.where(entered, 60.0, np.nan), "entered": entered, "day": "a"})
    u["poor"] = np.clip(0.1 * entered + 0.2 * rng.random(n), 0, 1)
    u["good"] = np.clip(0.5 * entered + 0.1 * rng.random(n), 0, 1)
    u["same"] = u.poor
    assert ft.question(u, "good", "poor")["verdict"] == "better"
    assert ft.question(u, "poor", "good")["verdict"] == "worse"
    assert ft.question(u, "same", "poor")["verdict"] == "not proven"


def _day(n=6000, seed=1):
    rng = np.random.default_rng(seed)
    entered = rng.random(n) < 0.05
    u = pd.DataFrame({"icao1": [f"{k // 3:06X}" for k in range(n)], "icao2": "FFFFFF", "t_s": np.arange(n) * 1000,
                      "t_enter_s": np.where(entered, 60.0, np.nan), "entered": entered, "day": "a"})
    u["poor"] = np.clip(0.1 * entered + 0.2 * rng.random(n), 0, 1)
    u["good"] = np.clip(0.5 * entered + 0.1 * rng.random(n), 0, 1)
    return u


def test_entry_check_and_ties_are_reported():
    u = _day()
    a = ft.question(u, "good", "poor")
    assert a["entry_check"] == "agrees" and a["entry_low"] <= a["entry_catch_diff"] <= a["entry_high"]
    u["flat"] = np.where(u.good > 0.3, 0.5, 0.0)          # every warning tied
    assert ft.question(u, "flat", "poor")["ties_new"] > 0
    assert ft.question(u, "poor", "poor")["entry_catch_diff"] == 0


def test_entry_check_is_seeded():
    u = _day()
    assert ft.entry_check(u, "good", "poor") == ft.entry_check(u, "good", "poor")
