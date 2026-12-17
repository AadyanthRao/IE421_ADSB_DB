"""tools/qa_report.py on the scripted capture (known answers) and on a copy
with a time window cut out (a known outage)."""

import json
import os
import re
import shutil
import subprocess
import sys

import numpy as np
import pandas as pd
import pyarrow.compute as pc
import pyarrow.parquet as pq
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import qa_report as qa  # noqa: E402

CMI = (40.04, -88.28)


def run_cli(pqdir, out_dir, *extra):
    html, js = out_dir / "qa.html", out_dir / "qa.json"
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "qa_report.py"), str(pqdir),
                        "-o", str(html), "--json", str(js), *extra], check=True, capture_output=True, text=True)
    return html.read_text(), json.loads(js.read_text()), r.stdout


@pytest.fixture(scope="module")
def report(encounter, tmp_path_factory):
    d, _ = encounter
    return run_cli(d / "pq", tmp_path_factory.mktemp("qa"), "--receiver", f"{CMI[0]},{CMI[1]}")


def test_summary_counts(report, encounter):
    _, rep, stdout = report
    s = rep["summary"]
    assert s["messages"] == 25240 and s["aircraft"] == 8 and s["aircraft_table_rows"] == 8
    assert sum(r["messages"] for r in s["df"]) == 25240
    assert s["first"].startswith("2026-11-19T15:36:00") and s["span_s"] == pytest.approx(600, abs=1)
    # method counts agree with the table itself
    d, _ = encounter
    methods = pq.read_table(d / "pq" / "airborne_position.parquet", columns=["pos_method"]).column(0)
    for m in qa.METHODS:
        assert s["airborne_positions"][m] == pc.sum(pc.equal(methods, m).cast("int64")).as_py()
    assert "25,240 messages, 8 aircraft" in stdout


def test_timeline_and_coverage(report):
    _, rep, _ = report
    tl, cov = rep["timeline"], rep["coverage"]
    assert tl["minutes"] == 10 and sum(tl["messages_per_min"]) == 25240
    assert max(tl["aircraft_per_min"]) == 8
    assert tl["outages"] == []  # steady scripted traffic
    assert cov["receiver"]["lat"] == CMI[0] and cov["receiver"]["lon"] == CMI[1]
    assert cov["located_positions"] > 1000
    assert sum(s["positions"] for s in cov["sectors"]) == cov["located_positions"]
    assert 0 < cov["p95_nm"] <= cov["max_nm"] < 150
    assert all(s["p95_nm"] <= s["max_nm"] + qa.RANGE_FINE_NM for s in cov["sectors"] if s["positions"])
    assert cov["alt_range"] and cov["signal_range"]


def test_receiver_estimate_near_cmi(encounter):
    d, _ = encounter
    (lat, lon), n = qa.estimate_receiver(str(d / "pq"))
    assert n > 1000
    assert abs(lat - CMI[0]) < 0.2 and abs(lon - CMI[1]) < 0.2


def test_html_self_contained(report):
    html, _, _ = report
    assert "<svg" in html and "const R = {" in html
    # the only URL allowed is the SVG namespace identifier, which is never fetched
    urls = set(re.findall(r"https?://[^\s\"'<>)]+", html)) - {"http://www.w3.org/2000/svg"}
    assert not urls, urls
    assert not re.search(r"<(script|link|img)[^>]+(src|href)=", html)


def test_small_batches_give_same_answer(encounter, monkeypatch):
    """The merge join between messages and the per-kind tables must not depend
    on where the batch boundaries fall."""
    d, _ = encounter
    full = qa.build_report(str(d / "pq"), CMI)
    monkeypatch.setattr(qa, "BATCH", 997)
    small = qa.build_report(str(d / "pq"), CMI)
    for k in ("summary", "timeline", "coverage", "quality"):
        assert small[k] == full[k], k


def test_outage_detected(encounter, tmp_path):
    """Cut 15:39:00-15:41:00 out of a copy of the messages: one 2-minute outage."""
    d, _ = encounter
    cut = tmp_path / "pq"
    shutil.copytree(d / "pq", cut)
    m = pq.read_table(cut / "messages.parquet")
    t = m["t"].to_pandas()
    keep = ~((t >= pd.Timestamp("2026-11-19T15:39Z")) & (t < pd.Timestamp("2026-11-19T15:41Z")))
    pq.write_table(m.filter(keep.to_numpy()), cut / "messages.parquet")
    html, rep, _ = run_cli(cut, tmp_path)
    tl = rep["timeline"]
    assert len(tl["outages"]) == 1
    o = tl["outages"][0]
    assert o["start"].startswith("2026-11-19T15:39") and o["end"].startswith("2026-11-19T15:41")
    assert o["minutes"] == 2 and o["messages"] == 0 and tl["outage_minutes"] == 2
    # positions whose message was cut out are not joined to the wrong message
    assert rep["summary"]["messages"] == int(keep.sum())
    assert rep["coverage"]["located_positions"] < 0.85 * rep["summary"]["airborne_positions"]["total"]
    assert "15:39" in html


def test_low_traffic_minute_is_an_outage():
    per_min = np.full(120, 1000)
    per_min[50] = 50  # 5 % of the baseline: outage
    per_min[80] = 200  # 20 %: just a quiet minute
    out, _base, low = qa.find_outages(per_min, pd.Timestamp("2026-11-19T00:00Z"))
    assert [(o["i0"], o["i1"]) for o in out] == [(50, 51)]
    assert out[0]["baseline_per_min"] == 1000 and low.sum() == 1


def test_empty_capture_says_so(encounter, tmp_path):
    d, _ = encounter
    for f in (f for f in os.listdir(d / "pq") if f.endswith(".parquet")):
        pq.write_table(pq.read_table(d / "pq" / f).slice(0, 0), tmp_path / f)
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "qa_report.py"), str(tmp_path),
                        "-o", str(tmp_path / "qa.html")], capture_output=True, text=True, check=False)
    assert r.returncode == 1 and "no messages" in r.stderr and not (tmp_path / "qa.html").exists()
