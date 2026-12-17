// Records screen.html to a video, frame by frame, so nothing is dropped.
//   node --experimental-websocket demo/record.mjs FOLDER/screen.html OUT.mp4 [only these seconds as PNGs, e.g. 2,10,20]
// Needs Google Chrome and ffmpeg.
import { spawn } from 'node:child_process';
import { mkdtempSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
const [page, out, stills] = process.argv.slice(2), FPS = 30, dir = mkdtempSync(join(tmpdir(), 'record-'));
const chrome = spawn(process.env.CHROME || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${dir}`, '--no-first-run', pathToFileURL(resolve(page)).href + '#record'], { stdio: ['ignore', 'ignore', 'pipe'] });
try {
  const port = await new Promise((ok, no) => { let s = ''; chrome.stderr.on('data', d => { s += d; const m = s.match(/ws:\/\/127\.0\.0\.1:(\d+)/); if (m) ok(m[1]); }); chrome.on('exit', () => no(new Error('Chrome stopped: ' + s))); });
  let tab; while (!(tab = (await (await fetch(`http://127.0.0.1:${port}/json`)).json()).find(t => t.type === 'page' && t.url.includes('record')))) await new Promise(r => setTimeout(r, 100));
  const ws = new WebSocket(tab.webSocketDebuggerUrl); await new Promise(r => ws.onopen = r);
  let id = 0; const wait = new Map(); ws.onmessage = e => { const m = JSON.parse(e.data); wait.get(m.id)?.(m); wait.delete(m.id); };
  const run = async x => { const m = await new Promise(r => { wait.set(++id, r); ws.send(JSON.stringify({ id, method: 'Runtime.evaluate', params: { expression: x, returnByValue: true } })); }); if (m.result?.exceptionDetails) throw new Error(JSON.stringify(m.result.exceptionDetails)); return m.result.result.value; };
  while (!(await run('typeof window.draw === "function"'))) await new Promise(r => setTimeout(r, 100));
  const frame = async (t, kind) => Buffer.from((await run(`window.draw(${t});document.getElementById('c').toDataURL('image/${kind}',.95)`)).split(',')[1], 'base64');
  if (stills) for (const t of stills.split(',')) writeFileSync(out.replace(/\.mp4$/, '') + `_${t}.png`, await frame(+t, 'png'));
  else {
    const n = Math.round(await run('window.DURATION') * FPS), ff = spawn('ffmpeg', ['-y', '-loglevel', 'error', '-f', 'image2pipe', '-c:v', 'mjpeg', '-r', `${FPS}`, '-i', '-', '-c:v', 'libx264', '-crf', '20', '-pix_fmt', 'yuv420p', '-movflags', '+faststart', out], { stdio: ['pipe', 'inherit', 'inherit'] });
    for (let k = 0; k < n; k++) if (!ff.stdin.write(await frame(k / FPS, 'jpeg'))) await new Promise(r => ff.stdin.once('drain', r));
    ff.stdin.end(); const code = await new Promise(r => ff.on('exit', r)); if (code) throw new Error('ffmpeg failed'); console.log(`${out}: ${n / FPS} s`);
  }
  ws.close();
} finally { const gone = new Promise(r => chrome.on('exit', r)); chrome.kill(); await gone; rmSync(dir, { recursive: true, force: true, maxRetries: 5 }); }
