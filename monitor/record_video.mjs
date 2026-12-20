#!/usr/bin/env node
// Record the monitor page to an MP4, frame by frame, so the video is exact and repeatable.
//
//   node --experimental-websocket monitor/record_video.mjs SHOTS.json OUT.mp4 [--data PATH/replay.js] [--fps 30] [--crf 18]
//
// SHOTS.json is a list of shots. Each shot plays recording time from `from` to `to`
// (seconds from the start of the recording) over `seconds` of video:
//   [{"from": 0, "to": 3600, "seconds": 12, "select": null, "view": null, "caption": "..."},
//    {"from": 4010, "to": 4130, "seconds": 20, "select": 17, "view": {"lat": 41.9, "lon": -88.2, "span_nm": 12}}]
// A shot with "hold": true shows one moment (`from`) for `seconds`. Optional per shot: "caption" (a sentence
// over the map), "evidence": true (open the evidence drawer).
//
// The speed on the transport is worked out here, never taken from the file: a moving shot runs at
// (to - from) / seconds times real time, and the page shows that figure (one of its speed buttons lights up
// only if the figure is exactly that button's). A held shot shows the transport paused. A "display" entry in
// a shot is not used; if its speed differs from the real one this says so.
//
// A moving shot's frames stop one frame short of `to`, so a following shot that starts at `to` does not
// repeat a frame; the last shot of the file also gets its final moment.
//
// Needs Google Chrome and ffmpeg. Nothing is downloaded. The page runs in its capture
// mode (?capture=1), where every frame is a pure function of (time, selection, view).
// Chrome, ffmpeg and the temporary profile are cleaned up however this ends; a failure exits with 1.

import { spawn } from "node:child_process";
import { existsSync, readFileSync, mkdtempSync, rmSync } from "node:fs";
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
const crf = String(Number(flag("--crf", "18")));   // lower is sharper and larger; 10 is near lossless
const chrome = flag("--chrome", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome");
const [shotsPath, outPath] = args;
const W = 1920, H = 1080;

function usage(message) {
  if (message) console.error(message);
  console.error("usage: record_video.mjs SHOTS.json OUT.mp4 [--data PATH/replay.js] [--fps 30] [--crf 18] [--chrome PATH]");
  process.exit(2);
}

// Everything that can be checked without Chrome is checked before it is started.
function readShots() {
  if (!shotsPath || !outPath) usage();
  if (!(fps > 0)) usage("--fps must be a positive number");
  if (data && !existsSync(resolve(data))) usage(`no data file at ${resolve(data)}`);
  let shots;
  try { shots = JSON.parse(readFileSync(shotsPath, "utf8")); } catch (e) { usage(`cannot read ${shotsPath}: ${e.message}`); }
  if (!Array.isArray(shots) || !shots.length) usage(`${shotsPath} must be a list with at least one shot`);
  const number = (x) => typeof x === "number" && Number.isFinite(x);
  shots.forEach((s, n) => {
    const where = `shot ${n + 1}`;
    if (!s || typeof s !== "object") usage(`${where} is not an object`);
    if (!number(s.seconds) || s.seconds <= 0) usage(`${where} needs "seconds": how long it lasts in the video, above 0`);
    if (!number(s.from)) usage(`${where} needs "from": a time in seconds from the start of the recording`);
    if (!s.hold && !number(s.to)) usage(`${where} needs "to" (or "hold": true to show one moment)`);
  });
  return shots;
}

/** Recording seconds per second of video; null for a shot that does not move forward. */
export function speedOf(shot) {
  if (shot.hold || !(shot.to > shot.from)) return null;
  return (shot.to - shot.from) / shot.seconds;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// A very small DevTools client: one socket, numbered requests.
function connect(url) {
  const ws = new WebSocket(url);
  const waiting = new Map();
  let next = 1;
  const failAll = (why) => { for (const { fail } of waiting.values()) fail(new Error(why)); waiting.clear(); };
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.id && waiting.has(m.id)) {
      const { ok, fail } = waiting.get(m.id);
      waiting.delete(m.id);
      m.error ? fail(new Error(m.error.message)) : ok(m.result);
    }
  };
  ws.onclose = () => failAll("the connection to Chrome closed");
  const send = (method, params = {}, sessionId) =>
    new Promise((ok, fail) => {
      if (ws.readyState !== WebSocket.OPEN) return fail(new Error("the connection to Chrome is closed"));
      const id = next++;
      waiting.set(id, { ok, fail });
      ws.send(JSON.stringify({ id, method, params, sessionId }));
    });
  return new Promise((ok, fail) => {
    ws.onopen = () => ok({ send, close: () => ws.close() });
    ws.onerror = () => fail(new Error("could not connect to Chrome"));
  });
}

async function main() {
  const shots = readShots();
  const page = pathToFileURL(join(here, "monitor.html"));
  page.searchParams.set("capture", "1");
  if (data) page.searchParams.set("data", pathToFileURL(resolve(data)).href);

  let profile = null, browser = null, ffmpeg = null, cdp = null, cleaned = false;
  const gone = (child) => !child || child.exitCode !== null || child.signalCode !== null;
  const stop = async (child) => {            // ask, wait up to 3 s, then insist
    if (gone(child)) return;
    const exited = new Promise((r) => child.once("exit", r));
    child.kill("SIGTERM");
    if (await Promise.race([exited.then(() => true), sleep(3000).then(() => false)])) return;
    child.kill("SIGKILL");
    await Promise.race([exited, sleep(2000)]);
  };
  const cleanup = async () => {
    if (cleaned) return;
    cleaned = true;
    try { cdp?.close(); } catch { /* already closed */ }
    if (ffmpeg && !gone(ffmpeg)) { try { ffmpeg.stdin.destroy(); } catch { /* closed */ } }
    await Promise.all([stop(ffmpeg), stop(browser)]);
    if (profile) { try { rmSync(profile, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 }); } catch { /* a leftover temp folder is harmless */ } }
  };
  const onSignal = (sig) => { cleanup().finally(() => process.exit(sig === "SIGINT" ? 130 : 143)); };
  process.once("SIGINT", onSignal);
  process.once("SIGTERM", onSignal);
  process.once("SIGHUP", onSignal);

  try {
    profile = mkdtempSync(join(tmpdir(), "monitor-rec-"));
    browser = spawn(chrome, [
      "--headless=new", "--remote-debugging-port=0", `--user-data-dir=${profile}`, `--window-size=${W},${H}`,
      "--hide-scrollbars", "--force-device-scale-factor=1", "--allow-file-access-from-files", "--no-first-run",
      "about:blank",
    ], { stdio: ["ignore", "ignore", "pipe"] });

    const wsUrl = await new Promise((ok, fail) => {
      let seen = "";
      const timer = setTimeout(() => fail(new Error("Chrome did not start in 20 s")), 20000);
      const settle = (f, v) => { clearTimeout(timer); f(v); };
      browser.stderr.on("data", (d) => {
        seen += d;
        const m = seen.match(/DevTools listening on (ws:\/\/\S+)/);
        if (m) settle(ok, m[1]);
      });
      browser.once("error", (e) => settle(fail, new Error(`could not start Chrome at ${chrome}: ${e.message}`)));
      browser.once("exit", () => settle(fail, new Error("Chrome exited before it was ready:\n" + seen)));
    });

    cdp = await connect(wsUrl);
    const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
    const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
    const tab = (method, params) => cdp.send(method, params, sessionId);
    await tab("Emulation.setDeviceMetricsOverride", { width: W, height: H, deviceScaleFactor: 1, mobile: false });
    await tab("Page.enable");
    await tab("Page.navigate", { url: page.href });

    const run = async (expression) => {
      const r = await tab("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
      if (r.exceptionDetails) throw new Error("page error: " + (r.exceptionDetails.exception?.description || r.exceptionDetails.text));
      return r.result.value;
    };

    // Wait for the page and its data.
    for (let i = 0; ; i++) {
      if (await run("typeof window.monitor === 'object' && !!window.monitor.ready").catch(() => false)) break;
      if (i > 100) throw new Error("the page never exposed window.monitor");
      await sleep(200);
    }
    await run("window.monitor.ready.then(() => true)").catch(async (e) => {
      const said = await run("document.getElementById('fatalText')?.textContent || ''").catch(() => "");
      throw new Error("the page could not load its data" + (said ? ": " + said : ": " + e.message));
    });

    ffmpeg = spawn("ffmpeg", [
      "-v", "error", "-y", "-f", "image2pipe", "-framerate", String(fps), "-c:v", "png", "-i", "-",
      "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", crf, "-preset", "slow", "-movflags", "+faststart", outPath,
    ], { stdio: ["pipe", "inherit", "inherit"] });
    let ffmpegFailed = null;
    const done = new Promise((ok) => {
      ffmpeg.once("error", (e) => { ffmpegFailed = new Error("could not run ffmpeg: " + e.message); ok(); });
      ffmpeg.once("exit", (c, sig) => { if (c !== 0) ffmpegFailed = new Error(`ffmpeg failed (${sig || "exit " + c}); is ${outPath} writable?`); ok(); });
    });
    ffmpeg.stdin.on("error", () => { /* ffmpeg has gone; its exit says why */ });

    let frames = 0;
    const frame = async (t) => {
      if (ffmpegFailed) throw ffmpegFailed;
      await run(`window.monitor.seek(${t}); true`);
      const { data: png } = await tab("Page.captureScreenshot", { format: "png" });
      if (ffmpegFailed) throw ffmpegFailed;
      if (!ffmpeg.stdin.write(Buffer.from(png, "base64"))) await Promise.race([new Promise((r) => ffmpeg.stdin.once("drain", r)), done]);
      frames++;
    };
    for (const [n, shot] of shots.entries()) {
      const speed = speedOf(shot);
      const claimed = shot.display?.speed;
      if (claimed != null && (speed == null || Math.abs(claimed - speed) > 0.02 * speed))
        console.error(`shot ${n + 1}: "display" says ${claimed}× but the shot ${speed == null ? "does not move" : "runs at " + speed.toFixed(1) + "×"}; the real figure is shown`);
      const display = speed == null ? { playing: false } : { playing: true, speed: Math.round(speed * 10) / 10 };
      await run(`window.monitor.select(${JSON.stringify(shot.select ?? null)}); window.monitor.setView(${JSON.stringify(shot.view ?? null)}); ` +
                `window.monitor.caption(${JSON.stringify(shot.caption ?? null)}); window.monitor.evidence(${!!shot.evidence}); ` +
                `window.monitor.setDisplay(${JSON.stringify(display)}); true`);
      const count = Math.max(1, Math.round(shot.seconds * fps));
      const moving = !shot.hold && shot.to !== shot.from;
      for (let i = 0; i < count; i++) await frame(moving ? shot.from + ((shot.to - shot.from) * i) / count : shot.from);
      if (moving && n === shots.length - 1) await frame(shot.to);
      console.error(`shot ${n + 1}/${shots.length}: ${count} frames` + (speed == null ? ", held" : `, ${display.speed}× real time`));
    }
    ffmpeg.stdin.end();
    await done;
    if (ffmpegFailed) throw ffmpegFailed;
    console.error(`${frames} frames, ${(frames / fps).toFixed(1)} s at ${fps} fps -> ${outPath}`);
    return 0;
  } catch (e) {
    console.error("record_video: " + (e?.message || e));
    return 1;
  } finally {
    await cleanup();
  }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) process.exit(await main());
