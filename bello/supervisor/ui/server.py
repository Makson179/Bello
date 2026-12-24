"""Local HTTP server for the run map (stdlib only, read-only).

Binds loopback only (``127.0.0.1`` and, when available, ``::1`` on the same
port). Static files come from the package with :mod:`importlib.resources`.
The map itself is served as a snapshot plus a Server-Sent Events stream of map
operations that a client can resume from a cursor.
"""
from __future__ import annotations

import gzip
import json
import re
import socket
import socketserver
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Any, Protocol
from urllib.parse import parse_qs, unquote, urlsplit

from .security import CSRF_HEADER, SECURITY_HEADERS, AccessControl
from .wire import json_bytes

STATIC_PACKAGE = "supervisor.ui"
STATIC_FILES = {
    "index.html": "text/html; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "model.js": "text/javascript; charset=utf-8",
    "story.js": "text/javascript; charset=utf-8",
    "palette.js": "text/javascript; charset=utf-8",
    "layout.js": "text/javascript; charset=utf-8",
    "graph.js": "text/javascript; charset=utf-8",
    "motion.js": "text/javascript; charset=utf-8",
    "mascot.js": "text/javascript; charset=utf-8",
    "panel.js": "text/javascript; charset=utf-8",
    "steppanel.js": "text/javascript; charset=utf-8",
    "fmt.js": "text/javascript; charset=utf-8",
    "icons.js": "text/javascript; charset=utf-8",
    "markdown.js": "text/javascript; charset=utf-8",
    "term.js": "text/javascript; charset=utf-8",
    "settings.js": "text/javascript; charset=utf-8",
    "festive.js": "text/javascript; charset=utf-8",
    "tree.js": "text/javascript; charset=utf-8",
    "treelayout.js": "text/javascript; charset=utf-8",
    "treeform.js": "text/javascript; charset=utf-8",
    "treemath.js": "text/javascript; charset=utf-8",
    "treewood.js": "text/javascript; charset=utf-8",
    "treepaint.js": "text/javascript; charset=utf-8",
    "treestage.js": "text/javascript; charset=utf-8",
    "treenodes.js": "text/javascript; charset=utf-8",
    "treeknots.js": "text/javascript; charset=utf-8",
    "treesteps.js": "text/javascript; charset=utf-8",
    "treeloop.js": "text/javascript; charset=utf-8",
    "treehelp.js": "text/javascript; charset=utf-8",
    "treerig.js": "text/javascript; charset=utf-8",
    "treeways.js": "text/javascript; charset=utf-8",
    "treejumper.js": "text/javascript; charset=utf-8",
    "treehat.js": "text/javascript; charset=utf-8",
    "treewinter.js": "text/javascript; charset=utf-8",
    "treesnow.js": "text/javascript; charset=utf-8",
    "treenight.js": "text/javascript; charset=utf-8",
    "treeair.js": "text/javascript; charset=utf-8",
    "treemarks.js": "text/javascript; charset=utf-8",
    "view.js": "text/javascript; charset=utf-8",
    "charts.js": "text/javascript; charset=utf-8",
    "stats.js": "text/javascript; charset=utf-8",
    "style.css": "text/css; charset=utf-8",
    "stats.css": "text/css; charset=utf-8",
    "festive.css": "text/css; charset=utf-8",
    "tree.css": "text/css; charset=utf-8",
    "wordmark.svg": "image/svg+xml",
    "geist-latin-wght-normal.woff2": "font/woff2",
    "geist-mono-latin-wght-normal.woff2": "font/woff2",
}
MAX_BODY = 4096
SSE_KEEPALIVE_SECONDS = 15.0
SSE_MAX_SECONDS = 6 * 60 * 60


class MapEngine(Protocol):  # pragma: no cover - typing only
    epoch: str

    def snapshot(self) -> dict[str, Any]: ...
    def wait_ops(self, epoch: str, cursor: int, timeout: float) -> tuple[str, int, list[Any], bool]: ...
    def node_details(self, node_id: str) -> dict[str, Any] | None: ...
    def agent_details(self, agent_id: str) -> dict[str, Any] | None: ...
    def run_file(self, name: str) -> dict[str, Any] | None: ...
    def replay_control(self, action: str, value: Any) -> dict[str, Any] | None: ...
    def wake_record(self, offset: int) -> dict[str, Any] | None: ...


def _static_bytes(name: str) -> bytes | None:
    if name not in STATIC_FILES:
        return None
    try:
        return resources.files(STATIC_PACKAGE).joinpath("static", name).read_bytes()
    except (FileNotFoundError, OSError):
        return None


class _Handler(BaseHTTPRequestHandler):
    server_version = "BelloMap"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    # Set on the server class.
    access: AccessControl
    engine: MapEngine
    asker: Any = None  # the questions to the mascot (supervisor/ui/ask.py); None: this map takes none
    quiet: bool = True

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        if not self.quiet:
            super().log_message(format, *args)

    def handle(self) -> None:
        # A closed tab or a reload is not an error worth a traceback.
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            self.close_connection = True

    def handle_one_request(self) -> None:
        # Set while a request body is still unread: a reply then closes the connection,
        # so the unread body is never parsed as the next request.
        self._body_unread = False
        super().handle_one_request()

    # -- helpers -----------------------------------------------------------
    def _send(self, status: int, body: bytes, content_type: str, *, extra: list[tuple[str, str]] | None = None,
              compress: bool = False) -> None:
        if compress and len(body) > 4096 and "gzip" in (self.headers.get("Accept-Encoding") or ""):
            body = gzip.compress(body, compresslevel=5)
            extra = list(extra or []) + [("Content-Encoding", "gzip"), ("Vary", "Accept-Encoding")]
        self.send_response(status)
        for key, value in SECURITY_HEADERS:
            self.send_header(key, value)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in extra or []:
            self.send_header(key, value)
        if getattr(self, "_body_unread", False):
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload: Any, *, extra: list[tuple[str, str]] | None = None, compress: bool = False) -> None:
        self._send(status, json_bytes(payload), "application/json; charset=utf-8", extra=extra, compress=compress)

    def _error(self, status: int, message: str) -> None:
        self._json(status, {"error": message})

    def _host_checked(self) -> bool:
        if not self.access.host_ok(self.headers.get("Host")):
            self._error(HTTPStatus.MISDIRECTED_REQUEST, "unexpected Host header")
            return False
        return True

    def _authed(self) -> bool:
        if not self.access.session_ok(self.headers.get("Cookie")):
            self._error(HTTPStatus.UNAUTHORIZED, "open the map with the link printed by `bello ui`")
            return False
        return True

    # -- routing -----------------------------------------------------------
    def do_HEAD(self) -> None:  # noqa: N802 - stdlib naming
        self.do_GET()

    def do_GET(self) -> None:  # noqa: N802 - stdlib naming
        if not self._host_checked():
            return
        parts = urlsplit(self.path)
        path = parts.path
        query = parse_qs(parts.query)
        if path in {"/", "/index.html"}:
            body = _static_bytes("index.html")
            if body is None:
                self._error(HTTPStatus.NOT_FOUND, "page missing from the package")
                return
            self._send(HTTPStatus.OK, body, STATIC_FILES["index.html"])
            return
        if path.startswith("/static/"):
            name = path[len("/static/"):]
            body = _static_bytes(name)
            if body is None:
                self._error(HTTPStatus.NOT_FOUND, "not found")
                return
            self._send(HTTPStatus.OK, body, STATIC_FILES[name])
            return
        if path == "/favicon.ico":
            self._send(HTTPStatus.NO_CONTENT, b"", "image/x-icon")
            return
        if not path.startswith("/api/"):
            self._error(HTTPStatus.NOT_FOUND, "not found")
            return
        if not self._authed():
            return
        if path == "/api/ask":
            if self.asker is None:
                self._error(HTTPStatus.NOT_FOUND, "this map takes no questions")
            else:
                self._json(HTTPStatus.OK, self.asker.list())
            return
        if path == "/api/facts":
            if self.asker is None:
                self._error(HTTPStatus.NOT_FOUND, "this map takes no questions")
            else:
                from supervisor.ui.ask import facts
                self._json(HTTPStatus.OK, facts(self.engine))
            return
        if path == "/api/map":
            _epoch, _cursor, body = _snapshot(self.engine)
            # A map that takes questions says so here: the page asks nothing of an older server (no 404 to log)
            asks = [("X-Bello-Asks", "1")] if self.asker is not None else []
            # ... and one that counts savings and checks (/api/stats)
            if hasattr(self.engine, "stats_view"):
                asks.append(("X-Bello-Stats", "1"))
            self._send(HTTPStatus.OK, body, "application/json; charset=utf-8", extra=asks or None, compress=True)
            return
        if path == "/api/stream":
            self._stream(query)
            return
        if path == "/api/stats":
            # Savings and checks (stats.py); ?ledger=1 adds the latest requests for the Advanced tab
            stats = getattr(self.engine, "stats_view", None)
            if stats is None:
                self._error(HTTPStatus.NOT_FOUND, "this map has no stats")
            else:
                self._send(HTTPStatus.OK, stats(ledger=query.get("ledger") == ["1"]), "application/json; charset=utf-8", compress=True)
            return
        if path.startswith("/api/node/"):
            node_id = unquote(path[len("/api/node/"):])
            detail = self.engine.node_details(node_id) if len(node_id) <= 120 else None
            if detail is None:
                self._error(HTTPStatus.NOT_FOUND, "no such node")
            else:
                self._json(HTTPStatus.OK, detail, compress=True)
            return
        if path.startswith("/api/agent/"):
            agent_id = unquote(path[len("/api/agent/"):])
            detail = self.engine.agent_details(agent_id) if len(agent_id) <= 120 else None
            if detail is None:
                self._error(HTTPStatus.NOT_FOUND, "no such agent")
            else:
                self._json(HTTPStatus.OK, detail)
            return
        if path.startswith("/api/wake/"):
            raw = path[len("/api/wake/"):]
            record = self.engine.wake_record(int(raw)) if re.fullmatch(r"[0-9]{1,12}", raw) else None
            if record is None:
                self._error(HTTPStatus.NOT_FOUND, "no such review record")
            else:
                self._json(HTTPStatus.OK, record, compress=True)
            return
        if path.startswith("/api/file/"):
            name = unquote(path[len("/api/file/"):])
            result = self.engine.run_file(name) if len(name) <= 40 else None
            if result is None:
                self._error(HTTPStatus.NOT_FOUND, "no such file")
            else:
                self._json(HTTPStatus.OK, result, compress=True)
            return
        self._error(HTTPStatus.NOT_FOUND, "not found")

    def do_POST(self) -> None:  # noqa: N802 - stdlib naming
        self._body_unread = True
        if not self._host_checked():
            return
        path = urlsplit(self.path).path
        if not self.access.mutation_ok(self.headers):
            self._error(HTTPStatus.FORBIDDEN, f"same-origin request with {CSRF_HEADER} required")
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "body too large")
            return
        raw = self.rfile.read(length) if length else b""
        self._body_unread = False
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            self._error(HTTPStatus.BAD_REQUEST, "invalid JSON")
            return
        if not isinstance(body, dict):
            self._error(HTTPStatus.BAD_REQUEST, "invalid body")
            return
        if path == "/api/session":
            if not self.access.token_ok(body.get("token")):
                time.sleep(0.2)
                self._error(HTTPStatus.FORBIDDEN, "invalid token")
                return
            session = self.access.new_session()
            self._json(HTTPStatus.OK, {"ok": True}, extra=[("Set-Cookie", self.access.cookie_header(session))])
            return
        if not self._authed():
            return
        if path == "/api/ask":
            if self.asker is None:
                self._error(HTTPStatus.NOT_FOUND, "this map takes no questions")
                return
            try:
                entry = self.asker.ask(body.get("question"), follow_up_of=body.get("follow_up_of"),
                                       accept_language=self.headers.get("Accept-Language"))
            except ValueError as exc:
                self._error(HTTPStatus.BAD_REQUEST, str(exc))
                return
            except RuntimeError as exc:
                self._error(HTTPStatus.CONFLICT, str(exc))
                return
            self._json(HTTPStatus.OK, {"ask": entry})
            return
        if path == "/api/replay":
            result = self.engine.replay_control(str(body.get("action") or ""), body.get("value"))
            if result is None:
                self._error(HTTPStatus.NOT_FOUND, "not a replay")
            else:
                self._json(HTTPStatus.OK, result)
            return
        self._error(HTTPStatus.NOT_FOUND, "not found")

    def do_PUT(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_DELETE(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_PATCH(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def _method_not_allowed(self) -> None:
        if not self._host_checked():
            return
        self._error(HTTPStatus.METHOD_NOT_ALLOWED, "read-only server")

    # -- SSE -----------------------------------------------------------------
    def _stream(self, query: dict[str, list[str]]) -> None:
        since = self.headers.get("Last-Event-ID") or (query.get("since") or [""])[0]
        epoch, cursor = _parse_cursor(since)
        self.send_response(HTTPStatus.OK)
        for key, value in SECURITY_HEADERS:
            self.send_header(key, value)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("X-Accel-Buffering", "no")
        # The stream has no length: it ends by closing the connection, and
        # EventSource then reconnects with Last-Event-ID.
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        if self.command == "HEAD":
            return
        started = time.monotonic()
        last_write = started
        try:
            self.wfile.write(b"retry: 1500\n\n")
            self.wfile.flush()
            # a stopped server ends its streams too: an open page then learns at once that the server is gone
            closing = getattr(self.server, "closing", None)
            while time.monotonic() - started < SSE_MAX_SECONDS and not (closing is not None and closing.is_set()):
                new_epoch, new_cursor, ops, reset = self.engine.wait_ops(epoch, cursor, 1.0)
                if reset:
                    epoch, cursor, body = _snapshot(self.engine)
                    self._event(f"{epoch}:{cursor}", b'[["reset",' + body + b"]]")
                    last_write = time.monotonic()
                    continue
                if ops:
                    epoch, cursor = new_epoch, new_cursor
                    self._event(f"{epoch}:{cursor}", json_bytes(ops))
                    last_write = time.monotonic()
                elif time.monotonic() - last_write >= SSE_KEEPALIVE_SECONDS:
                    self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
                    last_write = time.monotonic()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return

    def _event(self, event_id: str, data: bytes) -> None:
        # JSON never holds a raw newline, so one data: line carries the whole batch.
        self.wfile.write(f"id: {event_id}\nevent: map\ndata: ".encode("utf-8") + data + b"\n\n")
        self.wfile.flush()


def _snapshot(engine: MapEngine) -> tuple[str, int, bytes]:
    """``(epoch, cursor, JSON)``, serialized under the engine's lock when the engine offers it."""

    locked = getattr(engine, "locked_snapshot", None)
    if callable(locked):
        return locked()
    snapshot = engine.snapshot()
    return str(snapshot.get("epoch", "")), int(snapshot.get("cursor", -1)), json_bytes(snapshot)


def _parse_cursor(value: str) -> tuple[str, int]:
    if not value or ":" not in value:
        return "", -1
    epoch, _, number = value.rpartition(":")
    try:
        return epoch, int(number)
    except ValueError:
        return "", -1


class _LoopbackServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    request_queue_size = 32

    def __init__(self, *args: Any, **kwargs: Any):
        self.closing = threading.Event()  # set by MapServer.stop(): open streams end
        super().__init__(*args, **kwargs)

    def server_bind(self) -> None:
        # Not HTTPServer's own: it asks DNS for the address's host name (socket.getfqdn), which takes half a minute
        # on some machines, longer than a run waits for its map. The map never uses that name.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request: Any, client_address: Any) -> None:
        # Clients that go away mid-response are normal; anything else is still reported.
        error = sys.exc_info()[1]
        if isinstance(error, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError)):
            return
        super().handle_error(request, client_address)


class _LoopbackServer6(_LoopbackServer):
    address_family = socket.AF_INET6

    def server_bind(self) -> None:
        try:
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        except (AttributeError, OSError):
            pass
        super().server_bind()


class MapServer:
    """Owns the loopback listeners and their threads."""

    def __init__(self, engine: MapEngine, *, port: int = 0, quiet: bool = True, token: str | None = None, asker: Any = None):
        self.engine = engine
        self._servers: list[ThreadingHTTPServer] = []
        self._threads: list[threading.Thread] = []
        handler = type("BelloMapHandler", (_Handler,), {"engine": engine, "quiet": quiet, "asker": asker})
        first = _LoopbackServer(("127.0.0.1", int(port)), handler)
        self.port = first.server_address[1]
        self.access = AccessControl(self.port, token=token)
        handler.access = self.access
        self._servers.append(first)
        try:
            second = _LoopbackServer6(("::1", self.port), handler)
        except OSError:
            second = None
        if second is not None:
            self._servers.append(second)

    @property
    def url(self) -> str:
        return self.access.launch_url()

    @property
    def addresses(self) -> list[str]:
        return [f"{server.server_address[0]}:{server.server_address[1]}" for server in self._servers]

    def start(self) -> None:
        for server in self._servers:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.25},
                                      name="bello-map-http", daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self) -> None:
        for server in self._servers:
            server.closing.set()
        for server in self._servers:
            server.shutdown()
            server.server_close()
        for thread in self._threads:
            thread.join(timeout=2)
