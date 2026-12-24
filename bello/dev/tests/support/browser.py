"""A small headless Chrome/Chromium driver over the DevTools protocol (stdlib only).

Used by the run-map page tests. It finds an installed Chrome, Chromium or Edge
(``BELLO_TEST_CHROME`` overrides the search), starts it headless with a
temporary profile and ``--remote-debugging-port=0``, and talks to the page over
a plain WebSocket. Every JavaScript exception, unhandled rejection, console
error and CSP violation the page reports is collected in ``Browser.errors``.
A browser that cannot be run, or exits while it starts, raises ``BrowserUnavailable``;
one that runs but does not open its page in time is an error. The pages never take the
host's motion setting (``MOTION``), and ``Browser.frame_clock`` puts them on a clock that
goes by the frames drawn, not by how fast the machine draws them (``FRAME_CLOCK``). A wait on
such a page counts its timeout in the page's time (``Limit``).
"""
from __future__ import annotations

import base64
import http.client
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import sys
import threading
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

T = TypeVar("T")

_NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "msedge", "microsoft-edge")
_PATHS = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
)
KEYS = {
    "Enter": (13, "\r"), "Escape": (27, ""), "ArrowUp": (38, ""), "ArrowDown": (40, ""), "ArrowLeft": (37, ""),
    "ArrowRight": (39, ""), "PageUp": (33, ""), "+": (187, "+"), "-": (189, "-"),
    "PageDown": (34, ""), "Home": (36, ""), "End": (35, ""), "/": (191, "/"), "?": (191, "?"), "0": (48, "0"),
}
# The system's motion setting as the pages see it. The host's own can ask for less motion (it does on the macOS and
# Windows runners of GitHub Actions), and then nothing on a page moves: the pages get no preference unless a test asks
# for less motion itself, and go back to none after it.
MOTION = [{"name": "prefers-reduced-motion", "value": "no-preference"}]
LESS_MOTION = [{"name": "prefers-reduced-motion", "value": "reduce"}]

# A clock for the page (``Browser.frame_clock``), in place before the page's own scripts. Every frame the browser
# draws is one sixtieth of a second after the one before (or after the moment the page asked for it), however long or
# short a time the machine takes to draw it, and the page's time is the frame's: what ``performance.now()`` says, what
# a frame callback gets, when a timer fires and how far a finite CSS animation or transition has come. So a move of
# 300 ms takes 18 frames on a fast machine and on a slow one. While the page asks for no frame its time goes with the
# real time; once it asks for one, the time goes no further than that frame's until the frame comes (so a page that
# waits for the time to pass while it holds the main thread waits for ever: it tells by ``Date.now()``).
# ``__frameClock.late(ms)`` makes the next frame that much later, as after a frame that the machine took long to draw.
# A CSS animation or transition that runs for ever goes by itself.
FRAME_CLOCK = r"""(() => {
  if (window.__frameClock) return;
  const STEP = 1000 / 60;
  const realNow = performance.now.bind(performance), realFrame = window.requestAnimationFrame.bind(window);
  const realTimeout = window.setTimeout.bind(window), realClear = window.clearTimeout.bind(window);
  // the time goes with the real time from `since` on, from `base`, and never past `cap`: the next frame's time
  let base = realNow(), since = base, cap = Infinity, asked = false, drawing = false, frames = 0, last = 0, wakeUp = 0, late = 0;
  const now = () => Math.min(base + (realNow() - since), cap);
  const callbacks = new Map(), timers = new Map(), driven = new Map();
  const report = (error) => realTimeout(() => { throw error; });  // the page's error, reported as the browser would
  const ask = () => {
    if (asked || drawing) return;
    asked = true;
    cap = Math.min(cap, now() + STEP);
    realFrame(frame);
  };
  // the timers due by now, in their order; then a real timer for the next one, if the time gets there before a frame
  const fire = () => {
    const t = now(), due = [...timers.values()].filter((x) => x.at <= t).sort((a, b) => a.at - b.at || a.id - b.id);
    for (const x of due) {
      if (!timers.has(x.id)) continue;
      if (x.every) { x.at += x.every; if (x.at <= t) x.at = t + x.every; } else timers.delete(x.id);
      try { if (typeof x.fn === 'function') x.fn(...x.args); } catch (error) { report(error); }
    }
    wake();
  };
  const wake = () => {
    if (wakeUp) { realClear(wakeUp); wakeUp = 0; }
    let next = null;
    for (const x of timers.values()) if (!next || x.at < next.at) next = x;
    if (next && next.at <= cap) wakeUp = realTimeout(fire, Math.max(0, next.at - now()));
  };
  const timer = (fn, ms, args, every) => {
    const wait = Math.max(0, Number(ms) || 0), id = ++last;
    timers.set(id, { id, fn, args, at: now() + wait, every: every ? Math.max(1, wait) : 0 });
    wake();
    return id;
  };
  // a finite CSS animation or transition goes by this clock from the frame it is first seen in
  const finite = (anim) => { const timing = anim.effect && anim.effect.getComputedTiming(); return !!timing && timing.endTime < Infinity; };
  const drive = (anim, at) => {
    if (anim.playState === 'idle' || !anim.effect || (anim.effect.target && !anim.effect.target.isConnected)) { driven.delete(anim); return; }
    if (at >= anim.effect.getComputedTiming().endTime) { driven.delete(anim); anim.finish(); } else anim.currentTime = at;
  };
  const take = (t) => {
    for (const anim of document.getAnimations()) {
      if (driven.has(anim) || anim.playState !== 'running' || !finite(anim)) continue;
      anim.pause();
      anim.currentTime = 0;
      driven.set(anim, t);
    }
  };
  const frame = () => {
    asked = false;
    drawing = true;
    const t = cap + late;
    base = t; since = realNow(); cap = t; frames++; late = 0;
    try {
      fire();
      for (const [anim, start] of [...driven]) { try { drive(anim, t - start); } catch (error) { driven.delete(anim); } }
      // the callbacks asked for before the frame, less those cancelled meanwhile (one of them can cancel another)
      for (const id of [...callbacks.keys()]) {
        const fn = callbacks.get(id);
        if (!fn) continue;
        callbacks.delete(id);
        try { fn(t); } catch (error) { report(error); }
      }
      try { take(t); } catch (error) { report(error); }
    } finally { drawing = false; }
    if (callbacks.size || driven.size) { asked = true; cap = t + STEP; realFrame(frame); } else cap = Infinity;
    wake();
  };
  Object.defineProperty(performance, 'now', { configurable: true, writable: true, value: now });
  window.requestAnimationFrame = (fn) => { const id = ++last; callbacks.set(id, fn); ask(); return id; };
  window.cancelAnimationFrame = (id) => { callbacks.delete(id); };
  window.setTimeout = (fn, ms, ...args) => timer(fn, ms, args, false);
  window.setInterval = (fn, ms, ...args) => timer(fn, ms, args, true);
  window.clearTimeout = window.clearInterval = (id) => { if (timers.delete(id)) wake(); };
  // a CSS animation or transition that begins between frames: the next frame takes it from its start
  for (const name of ['animationstart', 'transitionrun']) window.addEventListener(name, ask, true);
  window.__frameClock = { now, frames: () => frames, step: STEP, late: (ms) => { late += Math.max(0, Number(ms) || 0); } };
})();"""
# How much longer than its timeout a wait on such a page may take by the wall clock (``Limit``): its timeout goes by
# the page's time, which a machine that draws frames slowly makes far slower than the real one; a page that draws no
# frame at all fails after this many times the timeout. A DevTools call may take as long: what the page is asked to
# evaluate may itself wait for the page's time.
SLOWER = 20


class BrowserUnavailable(RuntimeError):
    """The browser could not be run, or it exited before its page was ready."""


def launch_args(executable: str, profile: str, width: int, height: int) -> list[str]:
    args = [executable, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
            "--disable-extensions", "--disable-background-networking", "--disable-sync", "--mute-audio",
            # Wheel and key scrolls land at once instead of animating, so a slow machine cannot race the checks.
            "--disable-smooth-scrolling"]
    if sys.platform.startswith("linux"):
        # Chromium refuses to start as root with its sandbox on (exit code 1); that is the normal case in a CI container.
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            args.append("--no-sandbox")
        # A container's /dev/shm is often 64 MB, too small for the renderer's shared memory.
        args.append("--disable-dev-shm-usage")
    return args + [f"--user-data-dir={profile}", "--remote-debugging-port=0", f"--window-size={width},{height}", "about:blank"]


def find_browser() -> str | None:
    override = os.environ.get("BELLO_TEST_CHROME")
    if override:
        return override if Path(override).is_file() else None
    for name in _NAMES:
        found = shutil.which(name)
        if found:
            return found
    for path in _PATHS:
        if Path(path).is_file():
            return path
    return None


class _WebSocket:
    def __init__(self, url: str, timeout: float):
        hostport, _, path = url[len("ws://"):].partition("/")
        host, _, port = hostport.rpartition(":")
        self.sock = socket.create_connection((host, int(port)), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET /{path} HTTP/1.1\r\nHost: {hostport}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        response = b""
        while b"\r\n\r\n" not in response:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("websocket handshake failed")
            response += chunk
        if b" 101 " not in response.split(b"\r\n", 1)[0]:
            raise ConnectionError(response[:200].decode(errors="replace"))
        self.buffer = response.split(b"\r\n\r\n", 1)[1]

    def send(self, text: str) -> None:
        payload = text.encode()
        header = bytearray([0x81])
        if len(payload) < 126:
            header.append(0x80 | len(payload))
        elif len(payload) < 65536:
            header += bytes([0x80 | 126]) + struct.pack(">H", len(payload))
        else:
            header += bytes([0x80 | 127]) + struct.pack(">Q", len(payload))
        mask = os.urandom(4)
        masked = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        self.sock.sendall(bytes(header) + mask + masked)

    def _read(self, size: int) -> bytes:
        while len(self.buffer) < size:
            chunk = self.sock.recv(1 << 20)
            if not chunk:
                raise ConnectionError("websocket closed")
            self.buffer += chunk
        data, self.buffer = self.buffer[:size], self.buffer[size:]
        return data

    def recv(self) -> str:
        message = b""
        while True:
            first, second = self._read(2)
            length = second & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._read(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._read(8))[0]
            data = self._read(length)  # the browser never masks its frames
            opcode = first & 0x0F
            if opcode == 0x8:
                raise ConnectionError("websocket closed by the browser")
            if opcode in (0x9, 0xA):
                continue
            message += data
            if first & 0x80:
                return message.decode()

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


class PageClock:
    """The time of the page's frame clock (``FRAME_CLOCK``) in seconds, read over a connection of its own, so that the
    map server's threads can play a replay by it while the test talks to the page: the run then gets as far for each
    frame the page draws, however slowly the machine draws it. When another page opens, the time goes on from where it
    was; it never goes back."""

    EXPRESSION = "window.__frameClock ? [performance.timeOrigin, window.__frameClock.now()] : null"

    def __init__(self, url: str, timeout: float):
        self.url, self.timeout = url, timeout
        self.lock = threading.Lock()
        self.ws: _WebSocket | None = None
        self.next_id = 0
        self.page: tuple[float, float] | None = None  # the time origin of the page last read, and its time then (ms)
        self.seconds = 0.0

    def __call__(self) -> float:
        with self.lock:
            reading = self._read()
            if reading is not None:
                if self.page is not None and reading[0] == self.page[0] and reading[1] > self.page[1]:
                    self.seconds += (reading[1] - self.page[1]) / 1000
                self.page = reading
            return self.seconds

    def _read(self) -> tuple[float, float] | None:
        try:
            if self.ws is None:
                self.ws = _WebSocket(self.url, self.timeout)
            self.next_id += 1
            self.ws.send(json.dumps({"id": self.next_id, "method": "Runtime.evaluate",
                                     "params": {"expression": self.EXPRESSION, "returnByValue": True}}))
            while True:
                message = json.loads(self.ws.recv())
                if message.get("id") == self.next_id:
                    value = message.get("result", {}).get("result", {}).get("value")
                    return (float(value[0]), float(value[1])) if isinstance(value, list) and len(value) == 2 else None
        except (OSError, ValueError, TypeError):
            # a page that is going or coming, or a browser that is gone: the time stands until the next reading
            self.close()
            return None

    def close(self) -> None:
        if self.ws is not None:
            self.ws.close()
            self.ws = None


class Limit:
    """How long a wait of ``timeout`` seconds goes on: on pages that run on the frame clock (``clock``) until the page's
    time has gone that far, which takes as many frames on a slow machine as on a fast one, and at most ``SLOWER`` times
    as long by the wall clock; on other pages that long by the wall clock."""

    def __init__(self, timeout: float, clock: PageClock | None = None):
        self.timeout, self.clock = timeout, clock
        self.started = time.monotonic()
        self.most = timeout * (SLOWER if clock is not None else 1)
        self.page = clock() if clock is not None else 0.0

    def left(self) -> float:
        """The wall-clock time the wait may still take."""

        return max(0.0, self.started + self.most - time.monotonic())

    def over(self) -> bool:
        if not self.left():
            return True
        gone = self.clock() - self.page if self.clock is not None else time.monotonic() - self.started
        return gone > self.timeout


class Browser:
    """One headless browser with one page. Use as a context manager."""

    def __init__(self, executable: str, *, width: int = 1440, height: int = 900, timeout: float = 20.0,
                 start_timeout: float = 60.0):
        self.executable = executable
        self.width, self.height = width, height
        self.timeout = timeout
        # A first start with a fresh profile can take long on a small, loaded machine.
        self.start_timeout = start_timeout
        self.profile = tempfile.mkdtemp(prefix="bello-page-test-")
        self.proc: subprocess.Popen | None = None
        self.stderr: Any = None
        self.ws: _WebSocket | None = None
        self.page_url = ""
        self.clock: PageClock | None = None
        self.next_id = 0
        self.errors: list[str] = []
        self.events: list[dict[str, Any]] = []

    def __enter__(self) -> "Browser":
        try:
            self._launch()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _stderr_tail(self) -> str:
        """The last lines the browser wrote to stderr, to say why it did not start."""

        if self.stderr is None:
            return ""
        try:
            self.stderr.seek(0)
            lines = [line.strip() for line in self.stderr.read().decode(errors="replace").splitlines() if line.strip()]
        except (OSError, ValueError):
            return ""
        tail = " | ".join(lines[-3:])
        return f": {tail[-400:]}" if tail else ""

    def _launch(self) -> None:
        self.stderr = tempfile.TemporaryFile()
        try:
            self.proc = subprocess.Popen(launch_args(self.executable, self.profile, self.width, self.height),
                                         stdout=subprocess.DEVNULL, stderr=self.stderr, stdin=subprocess.DEVNULL)
        except OSError as exc:
            raise BrowserUnavailable(f"the browser could not be run: {exc}") from exc
        port_file = Path(self.profile) / "DevToolsActivePort"
        deadline = time.monotonic() + self.start_timeout
        page = None
        while time.monotonic() < deadline and page is None:
            if self.proc.poll() is not None:
                raise BrowserUnavailable(f"the browser exited with {self.proc.returncode}{self._stderr_tail()}")
            try:
                port = int(port_file.read_text().split()[0])
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2) as response:
                    targets = json.loads(response.read())
                page = next((t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")), None)
            except (OSError, ValueError, IndexError, http.client.HTTPException):
                pass
            if page is None:
                time.sleep(0.05)
        if page is None:
            # It runs but is stuck: a failure to look at, not a missing browser.
            raise RuntimeError(f"the browser did not open a page within {self.start_timeout:g} s{self._stderr_tail()}")
        try:
            self.page_url = page["webSocketDebuggerUrl"]
            self.ws = _WebSocket(self.page_url, self.timeout)
            for method in ("Page.enable", "Runtime.enable", "Log.enable"):
                self.call(method)
            # Without it, headless Chrome hides the page after an Escape key and stops animation frames.
            self.call("Emulation.setFocusEmulationEnabled", enabled=True)
            self.call("Emulation.setEmulatedMedia", features=MOTION)
            self.size(self.width, self.height)
        except (OSError, RuntimeError) as exc:
            # A browser that dies right after it starts (killed for memory, a crash) is unavailable too.
            try:
                code = self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                code = None
            if code is None:
                raise
            raise BrowserUnavailable(f"the browser exited with {code} right after it started{self._stderr_tail()}") from exc

    def close(self) -> None:
        if self.clock is not None:
            self.clock.close()
        if self.ws is not None:
            self.ws.close()
            self.ws = None
        if self.proc is not None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
            self.proc = None
        if self.stderr is not None:
            self.stderr.close()
            self.stderr = None
        shutil.rmtree(self.profile, ignore_errors=True)

    # -- protocol --------------------------------------------------------------
    def _event(self, message: dict[str, Any]) -> None:
        method = message.get("method", "")
        params = message.get("params") or {}
        self.events.append(message)
        if method == "Runtime.exceptionThrown":
            details = params.get("exceptionDetails") or {}
            description = (details.get("exception") or {}).get("description") or details.get("text") or "exception"
            self.errors.append(f"{details.get('text', '')} {description}".strip())
        elif method == "Runtime.consoleAPICalled" and params.get("type") in ("error", "assert"):
            args = params.get("args") or []
            self.errors.append("console.error: " + " ".join(str(a.get("value", a.get("description", ""))) for a in args))
        elif method == "Log.entryAdded":
            entry = params.get("entry") or {}
            # The browser asks for /favicon.ico by itself; the map has none.
            if entry.get("level") == "error" and not str(entry.get("url", "")).endswith("/favicon.ico"):
                self.errors.append(f"{entry.get('source')}: {entry.get('text')} {entry.get('url', '')}".strip())

    def call(self, method: str, **params: Any) -> dict[str, Any]:
        return self._call(method, params)

    def _call(self, method: str, params: dict[str, Any], wait: float | None = None) -> dict[str, Any]:
        """``wait``: how long the browser may take to answer, when that is longer than the DevTools timeout."""

        assert self.ws is not None
        self.next_id += 1
        my_id = self.next_id
        self.ws.send(json.dumps({"id": my_id, "method": method, "params": params}))
        longer = wait is not None and wait > self.timeout
        if longer:
            self.ws.sock.settimeout(wait)
        try:
            while True:
                message = json.loads(self.ws.recv())
                if message.get("id") == my_id:
                    if "error" in message:
                        raise RuntimeError(f"{method}: {message['error']}")
                    return message.get("result", {})
                if "method" in message:
                    self._event(message)
        finally:
            if longer:
                self.ws.sock.settimeout(self.timeout)

    def frame_clock(self) -> PageClock:
        """Every page opened from now on runs on ``FRAME_CLOCK`` (the page open now too); returns the clock to play a
        replay by."""

        if self.clock is None:
            self.call("Page.addScriptToEvaluateOnNewDocument", source=FRAME_CLOCK)
            self.eval(FRAME_CLOCK + " 0")
            self.clock = PageClock(self.page_url, self.timeout)
        return self.clock

    def size(self, width: int, height: int) -> None:
        self.width, self.height = width, height
        self.call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=False)

    def goto(self, url: str) -> None:
        self.call("Page.navigate", url=url)

    def eval(self, expression: str, *, wait: float | None = None) -> Any:
        """The value of ``expression``; a promise it gives is awaited. On a page that runs on the frame clock the
        browser may take ``SLOWER`` times the DevTools timeout to answer (the promise may wait for the page's time);
        ``wait`` says how long instead, if longer than the DevTools timeout."""

        if wait is None and self.clock is not None:
            wait = SLOWER * self.timeout
        result = self._call("Runtime.evaluate", {"expression": expression, "awaitPromise": True, "returnByValue": True}, wait)
        if result.get("exceptionDetails"):
            details = result["exceptionDetails"]
            raise RuntimeError((details.get("exception") or {}).get("description") or details.get("text"))
        return result.get("result", {}).get("value")

    def pump(self) -> None:
        """Read the events that arrived since the last call."""

        self.eval("0")

    def limit(self, timeout: float) -> Limit:
        """The limit of a wait of ``timeout`` seconds: of the page's time while the pages run on the frame clock."""

        return Limit(timeout, self.clock)

    def wait_for(self, expression: str, *, timeout: float = 10.0, message: str = "") -> Any:
        limit = self.limit(timeout)
        last_error = ""
        while True:
            try:
                value = self.eval(expression, wait=limit.left())
                if value:
                    return value
            except RuntimeError as exc:
                last_error = str(exc)
            if self.errors:
                raise AssertionError(f"the page reported errors while waiting for {message or expression}: {self.errors}")
            if limit.over():
                raise AssertionError(f"timed out waiting for {message or expression}" + (f" ({last_error})" if last_error else ""))
            time.sleep(0.03)

    def until(self, check: Callable[[], T], *, timeout: float = 10.0, message: str = "", page_errors_fail: bool = True) -> T:
        """Run ``check`` until it stops raising AssertionError (or RuntimeError from ``eval``) and return its result."""

        limit = self.limit(timeout)
        while True:
            try:
                return check()
            except (AssertionError, RuntimeError) as exc:
                if page_errors_fail and self.errors:
                    raise AssertionError(f"the page reported errors while waiting for {message or check}: {self.errors}") from exc
                if limit.over():
                    raise AssertionError(f"timed out waiting for {message or check}: {exc}") from exc
            time.sleep(0.03)

    def wait_equal(self, expression: str, expected: Any, *, timeout: float = 10.0, message: str = "") -> None:
        """Wait until ``expression`` evaluates to ``expected``; a timeout reports the last value."""

        def check() -> None:
            value = self.eval(expression)
            assert value == expected, f"{value!r} != {expected!r}"

        self.until(check, timeout=timeout, message=message or expression)

    def wait_still(self, expression: str, *, frames: int = 6, timeout: float = 10.0, message: str = "") -> Any:
        """Wait until ``expression`` keeps its value for ``frames`` animation frames in a row (a scroll has settled)."""

        probe = f"""new Promise((done) => {{
            const read = () => JSON.stringify({expression});
            let last = read(), same = 0, left = {frames * 5};
            const tick = () => {{
                const now = read();
                same = now === last ? same + 1 : 0;
                last = now;
                if (same >= {frames}) done(true); else if (--left <= 0) done(false); else requestAnimationFrame(tick);
            }};
            requestAnimationFrame(tick);
        }})"""
        self.wait_for(probe, timeout=timeout, message=message or f"{expression} to settle")
        return self.eval(expression)

    # -- input -------------------------------------------------------------------
    def rect(self, selector: str) -> dict[str, float]:
        rect = self.eval(f"""(() => {{ const e = document.querySelector({json.dumps(selector)});
            if (!e) return null; e.scrollIntoView({{block: 'nearest', inline: 'nearest'}});
            const r = e.getBoundingClientRect(); return {{x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height}}; }})()""")
        if not rect:
            raise AssertionError(f"no element matches {selector}")
        return rect

    def click_at(self, x: float, y: float) -> None:
        self.call("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
        self.call("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", buttons=1, clickCount=1)
        self.call("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y, button="left", buttons=0, clickCount=1)

    def double_click(self, selector: str) -> None:
        rect = self.rect(selector)
        x, y = rect["x"], rect["y"]
        self.call("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
        for count in (1, 2):
            self.call("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", buttons=1, clickCount=count)
            self.call("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y, button="left", buttons=0, clickCount=count)

    def click(self, selector: str) -> None:
        rect = self.rect(selector)
        self.click_at(rect["x"], rect["y"])

    def wheel(self, x: float, y: float, delta_y: float) -> None:
        self.call("Input.dispatchMouseEvent", type="mouseWheel", x=x, y=y, deltaX=0, deltaY=delta_y)

    def drag(self, x: float, y0: float, y1: float, steps: int = 8) -> None:
        self.call("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y0)
        self.call("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y0, button="left", buttons=1, clickCount=1)
        for step in range(1, steps + 1):
            self.call("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y0 + (y1 - y0) * step / steps, button="left", buttons=1)
        self.call("Input.dispatchMouseEvent", type="mouseReleased", x=x, y=y1, button="left", buttons=0, clickCount=1)

    def drag_to(self, x0: float, y0: float, x1: float, y1: float, steps: int = 8) -> None:
        """Press at (x0, y0), move to (x1, y1) in steps, release: a drag in any direction."""

        self.call("Input.dispatchMouseEvent", type="mouseMoved", x=x0, y=y0)
        self.call("Input.dispatchMouseEvent", type="mousePressed", x=x0, y=y0, button="left", buttons=1, clickCount=1)
        for step in range(1, steps + 1):
            self.call("Input.dispatchMouseEvent", type="mouseMoved", x=x0 + (x1 - x0) * step / steps, y=y0 + (y1 - y0) * step / steps,
                      button="left", buttons=1)
        self.call("Input.dispatchMouseEvent", type="mouseReleased", x=x1, y=y1, button="left", buttons=0, clickCount=1)

    def hover(self, x: float, y: float) -> None:
        self.call("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)

    def swipe(self, x: float, y: float, distance: float, *, steps: int = 15, interval: float = 0.016, rest: float = 0.15) -> None:
        """One finger from (x, y) moving ``distance`` px down (negative: up), built from raw touch events.

        ``Input.synthesizeScrollGesture`` with a touch source fires no touchmove and scrolls nothing in headless Chrome
        on Linux; raw touch events scroll everywhere. The finger rests before it lifts, so no fling moves the view on.
        """

        self.call("Input.dispatchTouchEvent", type="touchStart", touchPoints=[{"x": x, "y": y}])
        for step in range(1, steps + 1):
            time.sleep(interval)
            self.call("Input.dispatchTouchEvent", type="touchMove", touchPoints=[{"x": x, "y": y + distance * step / steps}])
        time.sleep(rest)
        self.call("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])

    def key(self, key: str, *, shift: bool = False) -> None:
        code, text = KEYS[key]
        common = {"key": key, "windowsVirtualKeyCode": code, "nativeVirtualKeyCode": code, "modifiers": 8 if shift else 0}
        self.call("Input.dispatchKeyEvent", type="keyDown" if text else "rawKeyDown", text=text, **common)
        self.call("Input.dispatchKeyEvent", type="keyUp", **common)

    def type(self, text: str) -> None:
        self.call("Input.insertText", text=text)

    def screenshot(self, path: Path) -> None:
        path.write_bytes(base64.b64decode(self.call("Page.captureScreenshot", format="png")["data"]))
