#!/usr/bin/env node
// Drive a live page through the DevTools protocol and take screenshots, at 2x.
//
//   node cdp_steps.mjs STEPS.json
//
// STEPS.json: { "url": "...", "width": 1280, "height": 760, "scale": 2, "outdir": "...", "init": "js run before the page", "steps": [ ... ] }
// A step is one of
//   {"wait": 1500}                          sleep, ms
//   {"waitFor": "js expression", "timeout": 120000}   poll until truthy
//   {"eval": "js"}                          run in the page (awaited)
//   {"click": "css selector"}               real mouse click at the element's centre
//   {"clickText": "visible text", "within": "css selector"}   click the smallest element holding this text
//   {"type": "text"}                        insert text at the focus
//   {"key": "Enter"}                        press a key
//   {"shot": "name.png", "clip": {"x":0,"y":0,"width":800,"height":500}}   screenshot (clip in CSS px, optional)
// Uses the snap Chromium; its profile must live where the snap can see it.
import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const spec = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const W = spec.width || 1280, H = spec.height || 760, scale = spec.scale || 2;
const outdir = spec.outdir || ".";
fs.mkdirSync(outdir, { recursive: true });

const chrome = process.env.CHROME || "/snap/bin/chromium";
const prof = path.join(os.homedir(), "snap/chromium/common/readme-styles-render", "steps-" + process.pid + "-" + Date.now());
fs.mkdirSync(prof, { recursive: true });
spawn(chrome, ["--headless", "--remote-debugging-port=0", `--user-data-dir=${prof}`, "--no-first-run",
  "--no-default-browser-check", "--hide-scrollbars", "--disable-gpu", "--mute-audio", `--window-size=${W},${H}`, "about:blank"],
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
  }));
}

const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
const cdp = await connect(targets.find(t => t.type === "page").webSocketDebuggerUrl);
await cdp.send("Emulation.setDeviceMetricsOverride", { width: W, height: H, deviceScaleFactor: scale, mobile: false });
await cdp.send("Page.enable");
if (spec.init) await cdp.send("Page.addScriptToEvaluateOnNewDocument", { source: spec.init });
await cdp.send("Page.navigate", { url: spec.url });

async function ev(expr) {
  const r = await cdp.send("Runtime.evaluate", { expression: expr, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error("page error: " + JSON.stringify(r.exceptionDetails).slice(0, 400));
  return r.result.value;
}
async function clickAt(x, y) {
  await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x, y });
  await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x, y, button: "left", clickCount: 1 });
  await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x, y, button: "left", clickCount: 1 });
}

try {
  await sleep(1500);
  for (const s of spec.steps) {
    if (s.wait) await sleep(s.wait);
    else if (s.waitFor) {
      const t0 = Date.now();
      while (!(await ev(s.waitFor))) { if (Date.now() - t0 > (s.timeout || 60000)) throw new Error("timed out: " + s.waitFor); await sleep(500); }
    } else if (s.eval) console.log("eval:", JSON.stringify(await ev(s.eval)));
    else if (s.click) {
      const r = await ev(`(() => { const e = document.querySelector(${JSON.stringify(s.click)}); if (!e) return null; const b = e.getBoundingClientRect(); return [b.x + b.width / 2, b.y + b.height / 2]; })()`);
      if (!r) throw new Error("no element: " + s.click);
      await clickAt(r[0], r[1]);
    } else if (s.clickText) {
      const r = await ev(`(() => { const root = document.querySelector(${JSON.stringify(s.within || "body")});
        let best = null; for (const e of root.querySelectorAll("*")) { const t = (e.textContent || "").trim();
          if (t.includes(${JSON.stringify(s.clickText)}) && (!best || e.contains(best) === false && best.contains(e))) best = e; }
        if (!best) return null; const b = best.getBoundingClientRect(); return [b.x + b.width / 2, b.y + b.height / 2]; })()`);
      if (!r) throw new Error("no text: " + s.clickText);
      await clickAt(r[0], r[1]);
    } else if (s.type) await cdp.send("Input.insertText", { text: s.type });
    else if (s.key) {
      const codes = { Enter: 13, Escape: 27, Tab: 9 };
      for (const type of ["keyDown", "keyUp"])
        await cdp.send("Input.dispatchKeyEvent", { type, key: s.key, code: s.key, windowsVirtualKeyCode: codes[s.key] || 0, text: type === "keyDown" && s.key === "Enter" ? "\r" : undefined });
    } else if (s.shot) {
      const p = { format: "png" };
      if (s.clip) p.clip = { ...s.clip, scale: 1 };
      const { data } = await cdp.send("Page.captureScreenshot", p);
      fs.writeFileSync(path.join(outdir, s.shot), Buffer.from(data, "base64"));
      console.log("shot", s.shot);
    }
  }
} finally {
  try { const b = await connect(`ws://127.0.0.1:${port}${browserPath}`); await b.send("Browser.close").catch(() => {}); } catch {}
  await sleep(500);
  fs.rmSync(prof, { recursive: true, force: true });
}
