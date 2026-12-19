#!/usr/bin/env node
// Record the monitor page to an MP4, frame by frame, so the video is exact and repeatable.
//
//   node --experimental-websocket monitor/record_video.mjs SHOTS.json OUT.mp4 [--data PATH/replay.js] [--fps 30]
//
// SHOTS.json is a list of shots. Each shot plays recording time from `from` to `to`
// (seconds from the start of the recording) over `seconds` of video:
//   [{"from": 0, "to": 3600, "seconds": 12, "select": null, "view": null, "caption": "..."},
//    {"from": 4010, "to": 4130, "seconds": 20, "select": 17, "view": {"lat": 41.9, "lon": -88.2, "span_nm": 12}}]
// A shot with "hold": true shows one moment (`from`) for `seconds`. Optional per shot: "caption" (a sentence
// over the map), "evidence": true (open the evidence drawer), "display": {"playing": true, "speed": 60}
// (what the transport buttons should read).
//
// Needs Google Chrome and ffmpeg. Nothing is downloaded. The page runs in its capture
// mode (?capture=1), where every frame is a pure function of (time, selection, view).

import { spawn } from "node:child_process";
import { readFileSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);
const flag = (name, fallback) => {
  const i = args.indexOf(name);
  return i < 0 ? fallback : args.splice(i, 2)[1];
};
const data = flag("--data", null);
const fps = Number(flag("--fps", "30"));
const chrome = flag("--chrome", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome");
const [shotsPath, outPath] = args;
if (!shotsPath || !outPath) {
  console.error("usage: record_video.mjs SHOTS.json OUT.mp4 [--data PATH/replay.js] [--fps 30] [--chrome PATH]");
  process.exit(2);
}
const shots = JSON.parse(readFileSync(shotsPath, "utf8"));
const W = 1920, H = 1080;

const page = pathToFileURL(join(here, "monitor.html"));
page.searchParams.set("capture", "1");
if (data) page.searchParams.set("data", pathToFileURL(resolve(data)).href);

const profile = mkdtempSync(join(tmpdir(), "monitor-rec-"));
const browser = spawn(chrome, [
  "--headless=new", "--remote-debugging-port=0", `--user-data-dir=${profile}`, `--window-size=${W},${H}`,
  "--hide-scrollbars", "--force-device-scale-factor=1", "--allow-file-access-from-files", "--no-first-run",
  "about:blank",
], { stdio: ["ignore", "ignore", "pipe"] });

const wsUrl = await new Promise((ok, fail) => {
  let seen = "";
  browser.stderr.on("data", (d) => {
    seen += d;
    const m = seen.match(/DevTools listening on (ws:\/\/\S+)/);
    if (m) ok(m[1]);
  });
  browser.on("exit", () => fail(new Error("Chrome exited before it was ready:\n" + seen)));
  setTimeout(() => fail(new Error("Chrome did not start in 20 s")), 20000);
});

// A very small DevTools client: one socket, numbered requests.
function connect(url) {
  const ws = new WebSocket(url);
  const waiting = new Map();
  let next = 1;
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.id && waiting.has(m.id)) {
      const { ok, fail } = waiting.get(m.id);
      waiting.delete(m.id);
      m.error ? fail(new Error(m.error.message)) : ok(m.result);
    }
  };
  const send = (method, params = {}, sessionId) =>
    new Promise((ok, fail) => {
      const id = next++;
      waiting.set(id, { ok, fail });
      ws.send(JSON.stringify({ id, method, params, sessionId }));
    });
  return new Promise((ok) => (ws.onopen = () => ok({ send, close: () => ws.close() })));
}

const cdp = await connect(wsUrl);
const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
const tab = (method, params) => cdp.send(method, params, sessionId);
await tab("Emulation.setDeviceMetricsOverride", { width: W, height: H, deviceScaleFactor: 1, mobile: false });
await tab("Page.enable");
await tab("Page.navigate", { url: page.href });

async function run(expression) {
  const r = await tab("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error("page error: " + (r.exceptionDetails.exception?.description || r.exceptionDetails.text));
  return r.result.value;
}

// Wait for the page and its data.
for (let i = 0; ; i++) {
  if (await run("typeof window.monitor === 'object' && !!window.monitor.ready").catch(() => false)) break;
  if (i > 100) throw new Error("the page never exposed window.monitor (is the data path right?)");
  await new Promise((r) => setTimeout(r, 200));
}
await run("window.monitor.ready.then(() => true)");

const ffmpeg = spawn("ffmpeg", [
  "-v", "error", "-y", "-f", "image2pipe", "-framerate", String(fps), "-c:v", "png", "-i", "-",
  "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", "-preset", "medium", "-movflags", "+faststart", outPath,
], { stdio: ["pipe", "inherit", "inherit"] });
const done = new Promise((ok, fail) => ffmpeg.on("exit", (c) => (c === 0 ? ok() : fail(new Error("ffmpeg failed: " + c)))));

let frames = 0;
for (const [n, shot] of shots.entries()) {
  await run(`window.monitor.select(${JSON.stringify(shot.select ?? null)}); window.monitor.setView(${JSON.stringify(shot.view ?? null)}); ` +
            `window.monitor.caption(${JSON.stringify(shot.caption ?? null)}); window.monitor.evidence(${!!shot.evidence}); ` +
            `window.monitor.setDisplay(${JSON.stringify(shot.display ?? null)}); true`);
  const count = Math.max(1, Math.round(shot.seconds * fps));
  for (let i = 0; i < count; i++) {
    const t = shot.hold ? shot.from : shot.from + ((shot.to - shot.from) * i) / Math.max(1, count - 1);
    await run(`window.monitor.seek(${t}); true`);
    const { data: png } = await tab("Page.captureScreenshot", { format: "png" });
    if (!ffmpeg.stdin.write(Buffer.from(png, "base64"))) await new Promise((r) => ffmpeg.stdin.once("drain", r));
    frames++;
  }
  console.error(`shot ${n + 1}/${shots.length}: ${count} frames`);
}
ffmpeg.stdin.end();
await done;
cdp.close();
await new Promise((ok) => { browser.on("exit", ok); browser.kill(); });
try { rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 }); } catch { /* a leftover temp folder is harmless */ }
console.error(`${frames} frames, ${(frames / fps).toFixed(1)} s at ${fps} fps -> ${outPath}`);
