#!/usr/bin/env python3
"""Make a self-contained HTML page showing the top-ranked encounters.

    python3 tools/encounter_map.py PARQUET_DIR [--pairs PARQUET_DIR/risk_pairs.csv]
                                   [--top 15] [--window 180] [-o encounters.html]

For each pair: both tracks from WINDOW seconds before to WINDOW seconds after
the moment of highest risk, drawn in plan view (nautical miles from the
pair's midpoint) and as altitude against time, with a slider that moves
both aircraft together. No network access is needed to view it (no map
tiles), so it opens anywhere and can be attached or published as is.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "risk"))
import collision_risk as cr  # noqa: E402


def encounter_tracks(pqdir: str, row, window_s: float):
    t = pd.Timestamp(row.t)
    t = t.tz_convert("UTC") if t.tzinfo else t.tz_localize("UTC")
    pos, _ = cr.load_tracks(pqdir, t - pd.Timedelta(seconds=window_s), t + pd.Timedelta(seconds=window_s))
    if pos.empty:
        return None
    lat0, lon0 = row.lat, row.lon
    k = math.cos(math.radians(lat0))
    out = []
    for icao in (int(row.icao1), int(row.icao2)):
        p = pos[pos.icao == icao].sort_values("t")
        if p.empty:
            return None
        out.append({
            "s": ((p.t - t).dt.total_seconds()).round(2).tolist(),
            "x": ((p.lon - lon0) * 60 * k).round(4).tolist(),
            "y": ((p.lat - lat0) * 60).round(4).tolist(),
            "alt": p.alt_ft.round(0).astype(int).tolist(),
        })
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("parquet_dir")
    ap.add_argument("--pairs", default=None)
    ap.add_argument("--top", type=int, default=15)
    ap.add_argument("--window", type=float, default=180.0)
    ap.add_argument("--title", default="Closest encounters")
    ap.add_argument("--kind", default="encounter", help="only pairs of this kind ('' for all)")
    ap.add_argument("-o", "--out", default="encounters.html")
    a = ap.parse_args()

    pairs = pd.read_csv(a.pairs or os.path.join(a.parquet_dir, "risk_pairs.csv"))
    if a.kind:
        pairs = pairs[pairs.kind == a.kind]
    encs = []
    for _, r in pairs.head(a.top).iterrows():
        tr = encounter_tracks(a.parquet_dir, r, a.window)
        if tr is None:
            continue
        encs.append({
            "rank": int(r["rank"]),
            "a": {"hex": r.hex1, "cs": r.callsign1 if isinstance(r.callsign1, str) else r.hex1},
            "b": {"hex": r.hex2, "cs": r.callsign2 if isinstance(r.callsign2, str) else r.hex2},
            "t": pd.Timestamp(r.t).strftime("%Y-%m-%d %H:%M:%SZ"),
            "risk": round(float(r.risk), 4),
            "d_cpa": round(float(r.d_cpa_nm), 3), "dz_cpa": int(round(r.dz_cpa_ft)),
            "t_cpa": int(round(r.t_cpa_s)),
            "min_range": round(float(r.min_range_nm), 3), "dz_min": int(round(r.dz_at_min_range_ft)),
            "inside": int(r.time_inside_s), "alt": int(round(r.alt1_ft)),
            "tracks": tr,
        })
        print(f"  #{int(r['rank'])} {encs[-1]['a']['cs']} / {encs[-1]['b']['cs']}", file=sys.stderr)
    if not encs:
        print("no encounters with tracks", file=sys.stderr)
        return 1
    html = TEMPLATE.replace("__TITLE__", a.title).replace("__DATA__", json.dumps(encs, separators=(",", ":")))
    with open(a.out, "w") as f:
        f.write(html)
    print(f"{len(encs)} encounters -> {a.out} ({os.path.getsize(a.out) / 1e3:.0f} kB)")
    return 0


TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
  :root {
    --bg: #f7f6f2; --panel: #ffffff; --ink: #1d1d1b; --muted: #6b6a65; --line: #e3e1da;
    --a: #c2410c; --b: #1d4ed8; --accent: #0f766e;
  }
  @media (prefers-color-scheme: dark) {
    :root:not([data-theme=light]) { --bg: #151514; --panel: #1e1e1c; --ink: #ecebe6; --muted: #9b9a94; --line: #34332f;
            --a: #fb923c; --b: #60a5fa; --accent: #2dd4bf; }
  }
  :root[data-theme=dark] { --bg: #151514; --panel: #1e1e1c; --ink: #ecebe6; --muted: #9b9a94; --line: #34332f;
            --a: #fb923c; --b: #60a5fa; --accent: #2dd4bf; }
  * { box-sizing: border-box; }
  body { margin: 0; font: 14px/1.45 ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif;
         background: var(--bg); color: var(--ink); }
  header { padding: 22px 28px 10px; }
  h1 { font-size: 22px; margin: 0 0 4px; font-weight: 650; letter-spacing: -0.01em; }
  header p { margin: 0; color: var(--muted); max-width: 900px; }
  main { display: grid; grid-template-columns: 300px 1fr; gap: 18px; padding: 12px 28px 28px; }
  @media (max-width: 860px) { main { grid-template-columns: 1fr; } }
  .list { background: var(--panel); border: 1px solid var(--line); border-radius: 10px; overflow: auto; max-height: 82vh; }
  .item { padding: 10px 14px; border-bottom: 1px solid var(--line); cursor: pointer; }
  .item:last-child { border-bottom: 0; }
  .item:hover { background: color-mix(in srgb, var(--accent) 6%, transparent); }
  .item.on { background: color-mix(in srgb, var(--accent) 12%, transparent); }
  .item .who { font-weight: 600; }
  .item .meta { color: var(--muted); font-size: 12.5px; font-variant-numeric: tabular-nums; }
  .rank { display: inline-block; min-width: 26px; color: var(--muted); font-variant-numeric: tabular-nums; }
  .view { background: var(--panel); border: 1px solid var(--line); border-radius: 10px; padding: 16px 18px; }
  .stats { display: flex; flex-wrap: wrap; gap: 10px 26px; margin-bottom: 10px; }
  .stat .k { color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: 0.04em; }
  .stat .v { font-size: 19px; font-weight: 600; font-variant-numeric: tabular-nums; }
  .legend { display: flex; gap: 18px; margin: 4px 0 8px; font-weight: 600; }
  .sw { display: inline-block; width: 12px; height: 12px; border-radius: 50%; margin-right: 6px; vertical-align: -1px; }
  svg { width: 100%; display: block; }
  .axis text { fill: var(--muted); font-size: 11px; font-variant-numeric: tabular-nums; }
  .axis line, .grid line { stroke: var(--line); }
  .controls { display: flex; align-items: center; gap: 12px; margin-top: 8px; }
  input[type=range] { flex: 1; accent-color: var(--accent); }
  button { font: inherit; padding: 5px 12px; border-radius: 6px; border: 1px solid var(--line);
           background: var(--panel); color: var(--ink); cursor: pointer; }
  .clock { font-variant-numeric: tabular-nums; min-width: 190px; color: var(--muted); }
  footer { color: var(--muted); font-size: 12px; padding: 0 28px 24px; }
</style>
</head>
<body>
<header>
  <h1>__TITLE__</h1>
  <p>Aircraft pairs ranked by the probability of coming within 1 NM and 1,000 ft of each other, from ADS-B.
     The plan view is in nautical miles from the pair's midpoint at the riskiest moment (north up); the lower chart is altitude against time.
     Drag the slider or press play to move both aircraft together.</p>
</header>
<main>
  <div class="list" id="list"></div>
  <div class="view">
    <div class="stats" id="stats"></div>
    <div class="legend" id="legend"></div>
    <svg id="plan" viewBox="0 0 760 470" role="img" aria-label="Plan view of both tracks"></svg>
    <svg id="prof" viewBox="0 0 760 170" role="img" aria-label="Altitude against time"></svg>
    <div class="controls">
      <button id="play">Play</button>
      <input type="range" id="slider" min="0" max="1000" value="500">
      <span class="clock" id="clock"></span>
    </div>
  </div>
</main>
<footer>Generated by tools/encounter_map.py from beast2parquet output. Times UTC. Altitudes are barometric (pressure altitude).</footer>
<script>
const DATA = __DATA__;
const NS = "http://www.w3.org/2000/svg";
const $ = id => document.getElementById(id);
let cur = 0, timer = null;

function el(tag, attrs, parent, text) {
  const e = document.createElementNS(NS, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (text !== undefined) e.textContent = text;
  if (parent) parent.appendChild(e);
  return e;
}
function niceStep(range, target) {
  const raw = range / target, p = Math.pow(10, Math.floor(Math.log10(raw)));
  for (const m of [1, 2, 2.5, 5, 10]) if (raw <= m * p) return m * p;
  return 10 * p;
}
// Position at time s, linearly interpolated between reports (clamped to the track's ends).
function at(tr, s) {
  const S = tr.s, n = S.length - 1;
  if (s <= S[0]) return { x: tr.x[0], y: tr.y[0], alt: tr.alt[0] };
  if (s >= S[n]) return { x: tr.x[n], y: tr.y[n], alt: tr.alt[n] };
  let lo = 0, hi = n;
  while (hi - lo > 1) { const m = (lo + hi) >> 1; if (S[m] <= s) lo = m; else hi = m; }
  const f = (s - S[lo]) / (S[hi] - S[lo] || 1);
  return { x: tr.x[lo] + f * (tr.x[hi] - tr.x[lo]), y: tr.y[lo] + f * (tr.y[hi] - tr.y[lo]),
           alt: tr.alt[lo] + f * (tr.alt[hi] - tr.alt[lo]) };
}

function list() {
  const L = $("list"); L.innerHTML = "";
  DATA.forEach((e, i) => {
    const d = document.createElement("div");
    d.className = "item" + (i === cur ? " on" : "");
    d.innerHTML = `<div class="who"><span class="rank">#${e.rank}</span>${e.a.cs} / ${e.b.cs}</div>
      <div class="meta">${e.t.slice(5, 16)} · closest ${e.min_range.toFixed(2)} NM, ${e.dz_min} ft · ${e.alt.toLocaleString()} ft</div>`;
    d.onclick = () => { cur = i; stop(); list(); draw(); };
    L.appendChild(d);
  });
}

function draw() {
  const e = DATA[cur], [A, B] = e.tracks;
  $("stats").innerHTML = [
    ["Riskiest moment", e.t.slice(11)], ["Predicted miss", `${e.d_cpa.toFixed(2)} NM · ${e.dz_cpa} ft`],
    ["Closest recorded", `${e.min_range.toFixed(2)} NM · ${e.dz_min} ft`],
    ["Inside 1 NM / 1000 ft", `${e.inside} s`], ["Probability", e.risk.toFixed(3)]
  ].map(([k, v]) => `<div class="stat"><div class="k">${k}</div><div class="v">${v}</div></div>`).join("");
  $("legend").innerHTML = `<span><span class="sw" style="background:var(--a)"></span>${e.a.cs} <small style="color:var(--muted);font-weight:400">${e.a.hex}</small></span>
    <span><span class="sw" style="background:var(--b)"></span>${e.b.cs} <small style="color:var(--muted);font-weight:400">${e.b.hex}</small></span>`;

  // plan view, equal scale on both axes
  const P = $("plan"); P.innerHTML = "";
  const W = 760, H = 470, m = { l: 44, r: 14, t: 10, b: 30 };
  const xs = A.x.concat(B.x), ys = A.y.concat(B.y);
  let x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  const span = Math.max(x1 - x0, (y1 - y0) * (W - m.l - m.r) / (H - m.t - m.b), 0.5) * 1.08;
  const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
  const sc = (W - m.l - m.r) / span;
  const X = x => m.l + (W - m.l - m.r) / 2 + (x - cx) * sc, Y = y => m.t + (H - m.t - m.b) / 2 - (y - cy) * sc;
  const g = el("g", { class: "grid" }, P), ax = el("g", { class: "axis" }, P);
  const st = niceStep(span, 8);
  const xa = cx - span / 2, xb = cx + span / 2, ya = cy - (H - m.t - m.b) / sc / 2, yb = cy + (H - m.t - m.b) / sc / 2;
  for (let v = Math.ceil(xa / st) * st; v <= xb; v += st) {
    el("line", { x1: X(v), x2: X(v), y1: m.t, y2: H - m.b }, g);
    el("text", { x: X(v), y: H - 10, "text-anchor": "middle" }, ax, +v.toFixed(2));
  }
  for (let v = Math.ceil(ya / st) * st; v <= yb; v += st) {
    el("line", { x1: m.l, x2: W - m.r, y1: Y(v), y2: Y(v) }, g);
    el("text", { x: m.l - 6, y: Y(v) + 4, "text-anchor": "end" }, ax, +v.toFixed(2));
  }
  el("text", { x: W - m.r, y: m.t + 12, "text-anchor": "end" }, ax, "NM · north up");
  for (const [tr, c] of [[A, "var(--a)"], [B, "var(--b)"]]) {
    el("polyline", { points: tr.x.map((x, i) => `${X(x)},${Y(tr.y[i])}`).join(" "), fill: "none",
                     stroke: c, "stroke-width": 2, "stroke-linejoin": "round", opacity: 0.85 }, P);
  }
  const pa = at(A, 0), pb = at(B, 0);
  el("line", { x1: X(pa.x), y1: Y(pa.y), x2: X(pb.x), y2: Y(pb.y), stroke: "var(--ink)",
               "stroke-dasharray": "3 3", "stroke-width": 1 }, P);
  P.dotA = el("circle", { r: 6, fill: "var(--a)", stroke: "var(--panel)", "stroke-width": 2 }, P);
  P.dotB = el("circle", { r: 6, fill: "var(--b)", stroke: "var(--panel)", "stroke-width": 2 }, P);
  P.X = X; P.Y = Y;

  // altitude profile
  const Q = $("prof"); Q.innerHTML = "";
  const qm = { l: 54, r: 14, t: 8, b: 26 }, QH = 170;
  const s0 = Math.min(A.s[0], B.s[0]), s1 = Math.max(A.s[A.s.length - 1], B.s[B.s.length - 1]);
  const al = A.alt.concat(B.alt);
  let a0 = Math.min(...al), a1 = Math.max(...al);
  if (a1 - a0 < 600) { const c = (a0 + a1) / 2; a0 = c - 300; a1 = c + 300; }
  const pad = (a1 - a0) * 0.08; a0 -= pad; a1 += pad;
  const QX = s => qm.l + (s - s0) / (s1 - s0) * (W - qm.l - qm.r), QY = a => QH - qm.b - (a - a0) / (a1 - a0) * (QH - qm.t - qm.b);
  const qg = el("g", { class: "grid" }, Q), qa = el("g", { class: "axis" }, Q);
  const ast = niceStep(a1 - a0, 4);
  for (let v = Math.ceil(a0 / ast) * ast; v <= a1; v += ast) {
    el("line", { x1: qm.l, x2: W - qm.r, y1: QY(v), y2: QY(v) }, qg);
    el("text", { x: qm.l - 6, y: QY(v) + 4, "text-anchor": "end" }, qa, v.toLocaleString());
  }
  for (let v = Math.ceil(s0 / 60) * 60; v <= s1; v += 60)
    el("text", { x: QX(v), y: QH - 8, "text-anchor": "middle" }, qa, (v > 0 ? "+" : "") + v / 60 + " min");
  el("line", { x1: QX(0), x2: QX(0), y1: qm.t, y2: QH - qm.b, stroke: "var(--ink)", "stroke-dasharray": "3 3" }, Q);
  for (const [tr, c] of [[A, "var(--a)"], [B, "var(--b)"]])
    el("polyline", { points: tr.s.map((s, i) => `${QX(s)},${QY(tr.alt[i])}`).join(" "), fill: "none",
                     stroke: c, "stroke-width": 2 }, Q);
  Q.cursor = el("line", { y1: qm.t, y2: QH - qm.b, stroke: "var(--accent)", "stroke-width": 2 }, Q);
  Q.QX = QX; Q.s0 = s0; Q.s1 = s1;
  $("slider").value = Math.round((0 - s0) / (s1 - s0) * 1000);
  move();
}

function move() {
  const e = DATA[cur], [A, B] = e.tracks, P = $("plan"), Q = $("prof");
  const s = Q.s0 + ($("slider").value / 1000) * (Q.s1 - Q.s0);
  const pa = at(A, s), pb = at(B, s);
  P.dotA.setAttribute("cx", P.X(pa.x)); P.dotA.setAttribute("cy", P.Y(pa.y));
  P.dotB.setAttribute("cx", P.X(pb.x)); P.dotB.setAttribute("cy", P.Y(pb.y));
  Q.cursor.setAttribute("x1", Q.QX(s)); Q.cursor.setAttribute("x2", Q.QX(s));
  $("clock").textContent = `${s >= 0 ? "+" : ""}${s.toFixed(0)} s · ${Math.hypot(pa.x - pb.x, pa.y - pb.y).toFixed(2)} NM · ${Math.round(Math.abs(pa.alt - pb.alt))} ft`;
}
function stop() { if (timer) { clearInterval(timer); timer = null; $("play").textContent = "Play"; } }
$("slider").oninput = move;
$("play").onclick = () => {
  if (timer) return stop();
  $("play").textContent = "Pause";
  if (+$("slider").value >= 1000) $("slider").value = 0;
  timer = setInterval(() => { const v = +$("slider").value + 3; $("slider").value = Math.min(v, 1000); move(); if (v >= 1000) stop(); }, 30);
};
list(); draw();
</script>
</body>
</html>
"""

if __name__ == "__main__":
    sys.exit(main())
