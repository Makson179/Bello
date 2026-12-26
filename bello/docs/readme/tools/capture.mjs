#!/usr/bin/env node
// Capture an animated page frame by frame through the DevTools protocol.
//
//   node capture.mjs ../intro/intro-xai.html OUTDIR [--fps 20] [--dur 12] [--start 3.8] [--scale 2] [--at 1.0,6,11]
//   node capture.mjs PAGE.html OUTDIR --parts [SCRIPT.js]
//
// The page must define window.renderAt(t, frame) that draws moment t (seconds) and resolves once painted.
// Frames are written as OUTDIR/f0000.png ... ; with --at only those moments are captured (t_<t>.png).
// --start rotates the loop so the first frame (the one shown when autoplay is off) is moment --start.
// --parts takes the page apart for an animated SVG (sun_svg.py, card_svg.py): window.parts() names the parts, window.showPart(name) leaves
// one of them, and each is written as OUTDIR/<name>.png on a clear ground, what window.parts() said as OUTDIR/parts.json. SCRIPT.js is run
// in the page first, for pages that do not have these two functions. When showPart(name) answers with a box, [x, y, width, height], only
// that piece is written.
// Uses the snap Chromium, whose profile must live where the snap can see it. Another one: CHROME=/its/path PROFILES=/a/folder node capture.mjs …
import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";

const args = process.argv.slice(2);
const opt = (name, dflt) => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : dflt; };
const [page, outdir] = args;
if (!page || !outdir) { console.error("usage: node capture.mjs PAGE.html OUTDIR [--fps 20] [--dur 12] [--scale 2] [--at t1,t2]"); process.exit(2); }
const fps = +opt("--fps", 20), dur = +opt("--dur", 12), scale = +opt("--scale", 2), start = +opt("--start", 0);
const at = opt("--at", null);

const html = fs.readFileSync(page, "utf8");
const m = html.match(/<meta\s+name="shot"\s+content="(\d+)x(\d+)"/);
const [W, H] = m ? [+m[1], +m[2]] : [838, 472];
fs.mkdirSync(outdir, { recursive: true });

const chrome = process.env.CHROME || "/snap/bin/chromium";
const prof = path.join(process.env.PROFILES || path.join(os.homedir(), "snap/chromium/common/readme-styles-render"), "cdp-" + process.pid + "-" + Date.now());
fs.mkdirSync(prof, { recursive: true });
const proc = spawn(chrome, ["--headless", "--remote-debugging-port=0", `--user-data-dir=${prof}`, "--no-first-run",
  "--no-default-browser-check", "--hide-scrollbars", "--disable-gpu", "--mute-audio", "--use-mock-keychain", "--password-store=basic", `--window-size=${W},${H}`, "about:blank"],
  { stdio: "ignore", detached: true });

const sleep = ms => new Promise(r => setTimeout(r, ms));
let port, browserPath;
for (let i = 0; i < 200 && !port; i++) {
  await sleep(100);
  try { [port, browserPath] = fs.readFileSync(path.join(prof, "DevToolsActivePort"), "utf8").trim().split("\n"); } catch {}
}
if (!port) { console.error("Chromium did not open a DevTools port"); process.exit(1); }

function connect(url) {
  const ws = new WebSocket(url);
  let id = 0; const pending = new Map(); const waiters = [];
  ws.onmessage = ev => {
    const msg = JSON.parse(ev.data);
    if (msg.id && pending.has(msg.id)) { const { res, rej } = pending.get(msg.id); pending.delete(msg.id); msg.error ? rej(new Error(msg.error.message)) : res(msg.result); }
    else if (msg.method) for (const w of waiters.splice(0)) w(msg);
  };
  const ready = new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  return ready.then(() => ({
    send: (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, { res, rej }); ws.send(JSON.stringify({ id: i, method, params })); }),
    next: () => new Promise(r => waiters.push(r)),
    close: () => ws.close(),
  }));
}

const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
const cdp = await connect(targets.find(t => t.type === "page").webSocketDebuggerUrl);
await cdp.send("Emulation.setDeviceMetricsOverride", { width: W, height: H, deviceScaleFactor: scale, mobile: false });
await cdp.send("Page.enable");
const loaded = new Promise(async r => { for (;;) { const ev = await cdp.next(); if (ev.method === "Page.loadEventFired") return r(); } });
await cdp.send("Page.navigate", { url: pathToFileURL(path.resolve(page)).href });
await loaded;
await cdp.send("Runtime.evaluate", { expression: "document.fonts.ready.then(() => document.fonts.size)", awaitPromise: true });
await sleep(500);
// Google Fonts sometimes does not answer, and the page would be captured in a system font: stop instead.
const { result: fonts } = await cdp.send("Runtime.evaluate", { expression: "document.fonts.ready.then(() => [...document.fonts].filter(f => f.status === 'loaded').length)", awaitPromise: true });
if (!fonts.value) {
  console.error("no web font loaded, nothing captured: run it again");
  try { process.kill(-proc.pid); } catch {}
  process.exit(3);
}

async function shot(t, frame, file) {
  await cdp.send("Runtime.evaluate", { expression: `window.renderAt(${t}, ${frame})`, awaitPromise: true });
  await save(file);
}
async function save(file, box) {
  const clip = box && { x: box[0], y: box[1], width: box[2], height: box[3], scale: 1 };
  const { data } = await cdp.send("Page.captureScreenshot", { format: "png", optimizeForSpeed: true, clip });
  fs.writeFileSync(path.join(outdir, file), Buffer.from(data, "base64"));
}

try {
  if (args.includes("--parts")) {
    const run = async expression => {
      const { result, exceptionDetails: e } = await cdp.send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
      if (e) throw new Error(e.exception?.description || e.text);
      return result.value;
    };
    const script = opt("--parts", null);
    if (script) await run(fs.readFileSync(script, "utf8"));
    await cdp.send("Emulation.setDefaultBackgroundColorOverride", { color: { r: 0, g: 0, b: 0, a: 0 } });
    await cdp.send("Emulation.setDeviceMetricsOverride", { width: W, height: H + 400, deviceScaleFactor: scale, mobile: false });   // room for a column that runs behind a small window
    const said = await run("window.parts()");
    for (const name of said.parts) { await save(name + ".png", await run(`(async () => { const box = await window.showPart(${JSON.stringify(name)}); await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return box; })()`)); }
    fs.writeFileSync(path.join(outdir, "parts.json"), JSON.stringify(said));
  } else if (at) {
    for (const t of at.split(",").map(Number)) await shot(t, Math.round(t * fps), `t_${t}.png`);
  } else {
    const n = Math.round(fps * dur);
    const f0 = Math.round(start * fps);
    for (let f = 0; f < n; f++) {
      const tf = (f0 + f) % n;
      await shot(tf / fps, tf, `f${String(f).padStart(4, "0")}.png`);
      if (f % 40 === 0) process.stderr.write(`frame ${f}/${n}\n`);
    }
  }
} finally {
  try { const b = await connect(`ws://127.0.0.1:${port}${browserPath}`); await b.send("Browser.close").catch(() => {}); } catch {}
  await sleep(500);
  fs.rmSync(prof, { recursive: true, force: true });
}
console.log(`written to ${outdir}`);
