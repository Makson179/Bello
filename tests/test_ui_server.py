"""The run map's HTTP layer: static page, access control, read-only API, SSE and CLI wiring.

Every server here binds 127.0.0.1 (and ::1) on a free port and is driven with
``http.client``, ``urllib`` with proxies disabled, or raw sockets; every read
has a deadline. Engines are either a scripted stub implementing the
``MapEngine`` protocol or the real :class:`Engine` over a run folder written by
``tests.support.activity_story.write_run``. The last section pins bugs these tests found.
"""
from __future__ import annotations

import contextlib
import gzip
import http.client
import http.cookiejar
import ipaddress
import json
import os
import re
import secrets
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import warnings
from dataclasses import dataclass
from http.cookies import SimpleCookie
from importlib import resources
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator
from urllib.parse import quote, urlsplit

import click
import pytest
from click.testing import CliRunner

import supervisor.ui.cli as ui_cli
import supervisor.ui.server as ui_server
from supervisor.main import cli
from supervisor.state import StateStore
from supervisor.ui.engine import RUN_FILES, Engine
from supervisor.ui.safe_files import RunFiles
from supervisor.ui.security import COOKIE_NAME, CSRF_HEADER, MAX_SESSIONS, cookie_name
from supervisor.ui.server import MAX_BODY, STATIC_FILES, MapServer
from supervisor.ui.sources import ReplayReader
from supervisor.watchdog import WORKER_ENV
from tests.support.activity_story import TASK, write_run

TIMEOUT = 5.0
SNAPSHOT_KEYS = {"v", "epoch", "cursor", "run", "agents", "rows", "edges", "now", "savings"}
DOCUMENTS = ("task", "goal_map", "progress", "decisions", "final_report", "handoff")
_DEFAULT_HOST = object()


# --------------------------------------------------------------------------- helpers
def make_run(project: Path) -> Path:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # write_run emits a harmless pydantic serializer warning
        return write_run(project)


def packaged(name: str) -> bytes:
    return resources.files("supervisor.ui").joinpath("static", name).read_bytes()


def token_of(server: MapServer) -> str:
    fragment = urlsplit(server.url).fragment
    assert fragment.startswith("t="), server.url
    return fragment[2:]


def other_port(port: int) -> int:
    return port - 1 if port > 1024 else port + 1


@dataclass
class Reply:
    status: int
    headers: Any
    body: bytes

    def header(self, name: str) -> str | None:
        return self.headers.get(name)

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))


def call(target: Any, method: str, path: str, *, headers: dict[str, str] | None = None, body: Any = None,
         host: Any = _DEFAULT_HOST, address: str = "127.0.0.1") -> Reply:
    """One request on a fresh connection. ``host=None`` sends no Host header at all."""

    port = getattr(target, "port", target)
    connection = http.client.HTTPConnection(address, port, timeout=TIMEOUT)
    try:
        connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        if host is _DEFAULT_HOST:
            host = f"127.0.0.1:{port}"
        if host is not None:
            connection.putheader("Host", host)
        headers = dict(headers or {})
        data = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
            headers.setdefault("Content-Length", str(len(data)))
        for key, value in headers.items():
            connection.putheader(key, value)
        connection.endheaders(data)
        response = connection.getresponse()
        return Reply(response.status, response.headers, response.read())
    finally:
        connection.close()


def same_origin(port: int, **extra: str) -> dict[str, str]:
    return {"Origin": f"http://127.0.0.1:{port}", CSRF_HEADER: "1", "Content-Type": "application/json", **extra}


def open_session(server: MapServer) -> str:
    """Do what the page does with the link's token; return the Cookie header value."""

    reply = call(server, "POST", "/api/session", headers=same_origin(server.port), body={"token": token_of(server)})
    assert reply.status == 200, reply.body
    jar = SimpleCookie()
    jar.load(reply.header("Set-Cookie"))
    name = cookie_name(server.port)
    return f"{name}={jar[name].value}"


def stop_server(server: MapServer) -> None:
    """``server.stop()``, with throwaway connections so each listener's 0.25 s poll wakes at once."""

    done = threading.Event()

    def nudge() -> None:
        while not done.wait(0.01):
            for address in server.addresses:
                host, _, port = address.rpartition(":")
                with contextlib.suppress(OSError):
                    socket.create_connection((host, int(port)), timeout=0.2).close()

    helper = threading.Thread(target=nudge, name="test-bello-ui-stop", daemon=True)
    helper.start()
    try:
        server.stop()
    finally:
        done.set()
        helper.join(1.0)


@contextlib.contextmanager
def serving(engine: Any, **kwargs: Any) -> Iterator[MapServer]:
    server = MapServer(engine, port=0, **kwargs)
    server.start()
    try:
        yield server
    finally:
        stop_server(server)


class Wire:
    """A raw HTTP/1.1 exchange (used for the event stream); every read is bounded."""

    def __init__(self, port: int, method: str, path: str, headers: dict[str, str]):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=TIMEOUT)
        lines = [f"{method} {path} HTTP/1.1", f"Host: 127.0.0.1:{port}", *(f"{k}: {v}" for k, v in headers.items())]
        self.sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
        self.buffer = b""
        head = self._take(b"\r\n\r\n", time.monotonic() + TIMEOUT).decode("latin-1").split("\r\n")
        self.status = int(head[0].split()[1])
        self.headers: dict[str, str] = {}
        for line in head[1:]:
            key, _, value = line.partition(":")
            self.headers[key.strip().lower()] = value.strip()

    def _fill(self, deadline: float) -> bool:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"no more data before the deadline; buffered {self.buffer[:300]!r}")
        self.sock.settimeout(remaining)
        try:
            chunk = self.sock.recv(65536)
        except socket.timeout as exc:
            raise TimeoutError(f"no more data before the deadline; buffered {self.buffer[:300]!r}") from exc
        self.buffer += chunk
        return bool(chunk)

    def _take(self, marker: bytes, deadline: float) -> bytes:
        while marker not in self.buffer:
            if not self._fill(deadline):
                raise EOFError(f"connection closed; buffered {self.buffer[:300]!r}")
        block, _, self.buffer = self.buffer.partition(marker)
        return block

    def block(self, timeout: float = TIMEOUT) -> dict[str, list[str]]:
        """The next SSE block as field -> values (comments under ``"comment"``)."""

        raw = self._take(b"\n\n", time.monotonic() + timeout).decode("utf-8")
        fields: dict[str, list[str]] = {}
        for line in raw.split("\n"):
            name, _, value = line.partition(":")
            fields.setdefault(name or "comment", []).append(value[1:] if value.startswith(" ") else value)
        return fields

    def event(self, timeout: float = TIMEOUT) -> tuple[str, str, Any]:
        """The next message with data: (id, event name, decoded data)."""

        deadline = time.monotonic() + timeout
        while True:
            fields = self.block(max(0.0, deadline - time.monotonic()))
            if "data" in fields:
                return fields["id"][-1], fields["event"][-1], json.loads("\n".join(fields["data"]))

    def pending(self, wait: float) -> bytes:
        """Everything that arrives within *wait* seconds (``b""`` when nothing does)."""

        deadline = time.monotonic() + wait
        with contextlib.suppress(TimeoutError):
            while self._fill(deadline):
                pass
        data, self.buffer = self.buffer, b""
        return data

    def first_bytes(self, wait: float) -> bytes:
        """Whatever is buffered or arrives first within *wait* seconds (``b""`` when nothing does)."""

        if not self.buffer:
            with contextlib.suppress(TimeoutError):
                self._fill(time.monotonic() + wait)
        data, self.buffer = self.buffer, b""
        return data

    def read_until_eof(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while self._fill(deadline):
            pass

    def close(self) -> None:
        self.sock.close()


def open_stream(port: int, cookie: str | None, *, last_event_id: str | None = None, query: str = "",
                method: str = "GET") -> Wire:
    headers = {"Accept": "text/event-stream"}
    if cookie:
        headers["Cookie"] = cookie
    if last_event_id is not None:
        headers["Last-Event-ID"] = last_event_id
    return Wire(port, method, f"/api/stream{query}", headers)


class StubEngine:
    """The MapEngine protocol with scripted answers and a record of what the server asked."""

    def __init__(self, *, epoch: str = "stub-epoch", wait_cap: float = 1.0):
        self.epoch = epoch
        self.wait_cap = wait_cap
        self._cond = threading.Condition()
        self._batches: list[tuple[int, list[Any]]] = [(0, [["run", {"status": "running"}]])]
        self.wait_calls: list[tuple[str, int]] = []
        self.node_calls: list[str] = []
        self.agent_calls: list[str] = []
        self.file_calls: list[str] = []
        self.wake_calls: list[int] = []
        self.replay_calls: list[tuple[str, Any]] = []

    @property
    def cursor(self) -> int:
        with self._cond:
            return self._batches[-1][0]

    def push(self, *ops: list[Any]) -> int:
        with self._cond:
            cursor = self._batches[-1][0] + 1
            self._batches.append((cursor, [list(op) for op in ops]))
            self._cond.notify_all()
        return cursor

    def snapshot(self) -> dict[str, Any]:
        with self._cond:
            return {"v": 1, "epoch": self.epoch, "cursor": self._batches[-1][0],
                    "run": {"project": "stub", "status": "running"}, "agents": [{"id": "coder"}],
                    "rows": [{"id": "n1", "t": "Task"}], "edges": [], "now": {}, "savings": {"total": 0, "parts": []}}

    def _newer(self, cursor: int) -> list[tuple[int, list[Any]]]:
        return [batch for batch in self._batches if batch[0] > cursor]

    def wait_ops(self, epoch: str, cursor: int, timeout: float) -> tuple[str, int, list[Any], bool]:
        with self._cond:
            self.wait_calls.append((epoch, cursor))
            if epoch != self.epoch:
                return self.epoch, self._batches[-1][0], [], True
            if not self._newer(cursor):
                self._cond.wait(min(timeout, self.wait_cap))
            newer = self._newer(cursor)
            if not newer:
                return epoch, cursor, [], False
            return epoch, newer[-1][0], [op for _, ops in newer for op in ops], False

    def node_details(self, node_id: str) -> dict[str, Any] | None:
        self.node_calls.append(node_id)
        return {"id": node_id, "title": "Task", "blocks": []} if node_id in {"n1", "n1#0"} else None

    def agent_details(self, agent_id: str) -> dict[str, Any] | None:
        self.agent_calls.append(agent_id)
        return {"id": agent_id, "blocks": []} if agent_id == "coder" else None

    def run_file(self, name: str) -> dict[str, Any] | None:
        self.file_calls.append(name)
        return {"name": name, "text": "# Progress\n"} if name == "progress" else None

    def wake_record(self, offset: int) -> dict[str, Any] | None:
        self.wake_calls.append(offset)
        return {"offset": offset, "use_case": "runtime_monitor"} if offset == 120 else None

    def replay_control(self, action: str, value: Any) -> dict[str, Any] | None:
        self.replay_calls.append((action, value))
        return None


class FrozenClock:
    """Replay clock that only moves when a test moves it."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def post_replay(env: SimpleNamespace, body: Any) -> Reply:
    return call(env.server, "POST", "/api/replay", headers=same_origin(env.port, Cookie=env.cookie), body=body)


def wait_for(predicate, timeout: float = TIMEOUT) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("condition not met in time")


# --------------------------------------------------------------------------- fixtures
@pytest.fixture(scope="module")
def stub() -> Iterator[SimpleNamespace]:
    """One stub-engine server for read-only checks (tests never push ops into it)."""

    engine = StubEngine(wait_cap=0.1)
    with serving(engine) as server:
        yield SimpleNamespace(engine=engine, server=server, port=server.port, cookie=open_session(server))


@pytest.fixture(scope="module")
def live(tmp_path_factory) -> Iterator[SimpleNamespace]:
    """The real engine following a finished run folder (read-only use)."""

    project = make_run(tmp_path_factory.mktemp("live") / "proj")
    engine = Engine(RunFiles.for_project(project))
    engine.start()
    try:
        with serving(engine) as server:
            yield SimpleNamespace(project=project, engine=engine, server=server, port=server.port,
                                  cookie=open_session(server))
    finally:
        engine.stop()


@pytest.fixture
def replay(tmp_path) -> Iterator[SimpleNamespace]:
    """The real engine replaying a run on a frozen clock."""

    project = make_run(tmp_path / "proj")
    files = RunFiles.for_project(project)
    clock = FrozenClock()
    reader = ReplayReader(files, speed=30.0, clock=clock)
    engine = Engine(files, replay=reader, poll_seconds=0.05)
    engine.start()
    try:
        with serving(engine) as server:
            yield SimpleNamespace(engine=engine, reader=reader, clock=clock, server=server, port=server.port,
                                  cookie=open_session(server))
    finally:
        engine.stop()


# --------------------------------------------------------------------------- 1. both engines behind the server
def test_a_stub_engine_is_served(stub):
    page = call(stub.server, "GET", "/")
    assert page.status == 200 and page.body == packaged("index.html")
    reply = call(stub.server, "GET", "/api/map", headers={"Cookie": stub.cookie})
    assert reply.status == 200
    assert reply.header("Content-Type") == "application/json; charset=utf-8"
    assert reply.json() == stub.engine.snapshot()


def test_the_real_engine_is_served(live):
    page = call(live.server, "GET", "/")
    assert page.status == 200 and page.body == packaged("index.html")
    reply = call(live.server, "GET", "/api/map", headers={"Cookie": live.cookie})
    assert reply.status == 200
    snapshot = reply.json()
    assert SNAPSHOT_KEYS <= set(snapshot)
    assert snapshot["v"] == 1 and snapshot["epoch"] == live.engine.epoch and snapshot["cursor"] >= 0
    assert snapshot["run"]["project"] == "proj" and snapshot["run"]["task"] and snapshot["run"]["task"] in TASK
    assert any(agent["id"] == "coder" for agent in snapshot["agents"]) and snapshot["rows"]


def test_large_json_is_gzipped_only_when_the_client_asks(live):
    plain = call(live.server, "GET", "/api/map", headers={"Cookie": live.cookie})
    assert plain.status == 200 and plain.header("Content-Encoding") is None
    assert len(plain.body) > 4096, "the story map should be large enough to compress"
    packed = call(live.server, "GET", "/api/map", headers={"Cookie": live.cookie, "Accept-Encoding": "gzip"})
    assert packed.status == 200
    assert packed.header("Content-Encoding") == "gzip" and packed.header("Vary") == "Accept-Encoding"
    assert int(packed.header("Content-Length")) == len(packed.body) < len(plain.body)
    snapshot = json.loads(gzip.decompress(packed.body))
    assert SNAPSHOT_KEYS <= set(snapshot) and snapshot["epoch"] == live.engine.epoch


# --------------------------------------------------------------------------- 2. static page and headers
def _csp(reply: Reply) -> dict[str, list[str]]:
    policy = reply.header("Content-Security-Policy")
    assert policy, "every response needs a Content-Security-Policy"
    directives: dict[str, list[str]] = {}
    for part in policy.split(";"):
        tokens = part.split()
        if tokens:
            directives[tokens[0].lower()] = tokens[1:]
    return directives


@pytest.mark.parametrize("path", ["/", "/index.html"])
def test_the_page_is_served_with_strict_security_headers(stub, path):
    reply = call(stub.server, "GET", path, headers={"Origin": "http://evil.example"})
    assert reply.status == 200
    assert reply.body == packaged("index.html")
    assert reply.header("Content-Type") == "text/html; charset=utf-8"
    assert reply.header("Cache-Control") == "no-store"
    assert reply.header("X-Content-Type-Options") == "nosniff"
    assert reply.header("X-Frame-Options") == "DENY"
    assert reply.header("Referrer-Policy") == "no-referrer"
    assert reply.header("Access-Control-Allow-Origin") is None


def test_the_content_security_policy_only_allows_the_servers_own_scripts(stub):
    reply = call(stub.server, "GET", "/")
    directives = _csp(reply)
    assert directives["default-src"] == ["'none'"]
    assert directives["script-src"] == ["'self'"]
    assert directives.get("frame-ancestors") == ["'none'"]
    policy = reply.header("Content-Security-Policy").lower()
    for loophole in ("'unsafe-inline'", "'unsafe-eval'", "'unsafe-hashes'", "'wasm-unsafe-eval'", "*", "http:",
                     "https:"):
        assert loophole not in policy
    # The page has to work under that policy: no inline script, style or event handler.
    index = packaged("index.html").decode("utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", index, re.I)
    assert not re.search(r"\sstyle\s*=", index, re.I) and "<style" not in index.lower()
    assert not re.search(r"\son[a-z]+\s*=", index, re.I)


@pytest.mark.parametrize("name", sorted(STATIC_FILES))
def test_packaged_static_files_are_served_with_their_type(stub, name):
    reply = call(stub.server, "GET", f"/static/{name}")
    assert reply.status == 200
    assert reply.body == packaged(name)
    assert reply.header("Content-Type") == STATIC_FILES[name]
    assert reply.header("X-Content-Type-Options") == "nosniff"
    assert reply.header("Cache-Control") == "no-store"


def test_every_asset_the_page_loads_is_served(stub):
    index = packaged("index.html").decode("utf-8")
    todo = re.findall(r'(?:src|href)="(/static/[^"]+)"', index)
    assert {"/static/app.js", "/static/style.css"} <= set(todo)
    seen: set[str] = set()
    while todo:
        ref = todo.pop()
        if ref in seen:
            continue
        seen.add(ref)
        reply = call(stub.server, "GET", ref)
        assert reply.status == 200, ref
        if ref.endswith(".js"):
            assert reply.header("Content-Type").startswith("text/javascript"), ref
            imports = re.findall(r"""^\s*import\s[^;]*?from\s+['"]\./([^'"]+)['"]""", reply.body.decode("utf-8"), re.M)
            todo += [f"/static/{module}" for module in imports]
    assert len(seen) > 2
    assert call(stub.server, "GET", "/static/app.js?v=2").status == 200


STATIC_MISSES = [
    "/static/../server.py", "/static/%2e%2e/server.py", "/static/..%2fserver.py", "/static/%2e%2e%2fserver.py",
    "/static/..%5cserver.py", "/static/../../../../etc/passwd", "/static/....//server.py", "/static/./app.js",
    "/static//etc/passwd", "/static/%2Fetc%2Fpasswd", "/static/server.py", "/static/__init__.py", "/static/cli.py",
    "/static/", "/static/nope.js", "/static/APP.JS", "/static/app.js/", "/static/app.js%00",
    "/static/../schema/ui-event-v1.json", "/static/schema/ui-event-v1.json",
]


@pytest.mark.parametrize("path", STATIC_MISSES)
def test_unknown_or_escaping_static_paths_are_404(stub, path):
    reply = call(stub.server, "GET", path)
    assert reply.status == 404
    assert reply.header("Content-Type") == "application/json; charset=utf-8"
    assert set(reply.json()) == {"error"}
    text = reply.body.decode("utf-8", errors="replace")
    for marker in ("from __future__", "import ", "def ", "class ", "root:"):
        assert marker not in text


@pytest.mark.parametrize("path", ["/server.py", "/supervisor/ui/server.py", "/..%2fserver.py", "/%2e%2e/server.py",
                                  "/static", "/api", "/index.htm", "/ui/static/app.js", "/.supervisor/config.json"])
def test_unknown_paths_outside_the_api_are_404(stub, path):
    reply = call(stub.server, "GET", path)
    assert reply.status == 404 and set(reply.json()) == {"error"}


def test_head_sends_the_headers_and_no_body(stub):
    wire = Wire(stub.port, "HEAD", "/", {})
    try:
        assert wire.status == 200
        assert int(wire.headers["content-length"]) == len(packaged("index.html"))
        assert wire.headers["content-security-policy"]
        assert wire.first_bytes(0.3) == b""
    finally:
        wire.close()


def test_the_favicon_is_an_empty_response(stub):
    reply = call(stub.server, "GET", "/favicon.ico")
    assert reply.status == 204 and reply.body == b""


def test_no_response_carries_cors_headers(stub):
    port, evil = stub.port, {"Origin": "http://evil.example"}
    replies = [
        call(stub.server, "GET", "/", headers=evil),
        call(stub.server, "GET", "/static/app.js", headers=evil),
        call(stub.server, "GET", "/favicon.ico", headers=evil),
        call(stub.server, "GET", "/nope", headers=evil),
        call(stub.server, "GET", "/api/map", headers=evil),
        call(stub.server, "GET", "/api/map", headers={**evil, "Cookie": stub.cookie}),
        call(stub.server, "GET", "/", host=f"evil.example:{port}", headers=evil),
        call(stub.server, "OPTIONS", "/api/map", headers={**evil, "Access-Control-Request-Method": "GET"}),
        call(stub.server, "POST", "/api/session", headers=evil, body={"token": token_of(stub.server)}),
        call(stub.server, "POST", "/api/session", headers=same_origin(port), body={"token": token_of(stub.server)}),
        call(stub.server, "POST", "/api/session", headers=same_origin(port, **{"Content-Length": str(MAX_BODY + 1)})),
    ]
    assert [reply.status for reply in replies] == [200, 200, 204, 404, 401, 200, 421, 405, 403, 200, 413]
    stream = open_stream(port, stub.cookie)
    try:
        header_names = [[key.lower() for key in reply.headers.keys()] for reply in replies] + [list(stream.headers)]
    finally:
        stream.close()
    for names in header_names:
        assert not [name for name in names if name.startswith("access-control-")], names
        assert "content-security-policy" in names and "x-content-type-options" in names


def test_a_keep_alive_connection_serves_requests_in_order(stub):
    connection = http.client.HTTPConnection("127.0.0.1", stub.port, timeout=TIMEOUT)
    try:
        statuses = []
        for method, path, headers, body in (
                ("GET", "/static/fmt.js", {}, None),
                ("POST", "/api/session", same_origin(stub.port), json.dumps({"token": "wrong"}).encode()),
                ("GET", "/", {}, None)):
            connection.request(method, path, body=body, headers={"Host": f"127.0.0.1:{stub.port}", **headers})
            response = connection.getresponse()
            response.read()
            statuses.append(response.status)
        assert statuses == [200, 403, 200]
    finally:
        connection.close()


# --------------------------------------------------------------------------- 3. Host header
REFUSED_HOSTS = ["evil.example:{port}", "127.0.0.1:{other}", "localhost:{other}", "[::1]:{other}", "127.0.0.1",
                 "localhost", "evil.example", "127.0.0.2:{port}", "0.0.0.0:{port}", "127.0.0.1:{port}.evil.example",
                 None]


@pytest.mark.parametrize("host", REFUSED_HOSTS)
def test_requests_naming_another_host_are_refused_with_421(stub, host):
    value = None if host is None else host.format(port=stub.port, other=other_port(stub.port))
    for path, headers in (("/", {}), ("/static/app.js", {}), ("/api/map", {"Cookie": stub.cookie})):
        reply = call(stub.server, "GET", path, host=value, headers=headers)
        assert reply.status == 421, (value, path)
        assert set(reply.json()) == {"error"}


@pytest.mark.parametrize("host", ["127.0.0.1:{port}", "localhost:{port}", "LocalHost:{port}", "[::1]:{port}"])
def test_loopback_host_names_are_accepted(stub, host):
    value = host.format(port=stub.port)
    assert call(stub.server, "GET", "/", host=value).status == 200
    assert call(stub.server, "GET", "/api/map", host=value, headers={"Cookie": stub.cookie}).status == 200


def test_a_rebound_host_cannot_open_a_session(stub):
    reply = call(stub.server, "POST", "/api/session", host=f"evil.example:{stub.port}",
                 headers={**same_origin(stub.port), "Origin": f"http://evil.example:{stub.port}"},
                 body={"token": token_of(stub.server)})
    assert reply.status == 421 and reply.header("Set-Cookie") is None


# --------------------------------------------------------------------------- 4. sessions
@pytest.mark.parametrize("path", ["/api/map", "/api/stream", "/api/node/probe-x", "/api/agent/probe-x",
                                  "/api/file/progress", "/api/wake/987654", "/api/nope"])
def test_the_api_needs_a_session(stub, path):
    reply = call(stub.server, "GET", path)
    assert reply.status == 401
    assert reply.header("Content-Type") == "application/json; charset=utf-8"
    assert set(reply.json()) == {"error"} and reply.header("Set-Cookie") is None
    assert "probe-x" not in stub.engine.node_calls + stub.engine.agent_calls
    assert 987654 not in stub.engine.wake_calls


SESSION_REFUSALS = {
    "wrong token": ({"token": "nope"}, {}),
    "empty token": ({"token": ""}, {}),
    "token is not a string": ({"token": 12345}, {}),
    "no token": ({}, {}),
    "no Origin": (None, {"Origin": None}),
    "foreign Origin": (None, {"Origin": "http://evil.example"}),
    "null Origin": (None, {"Origin": "null"}),
    "Origin on another port": (None, {"Origin": "http://127.0.0.1:{other}"}),
    "https Origin": (None, {"Origin": "https://127.0.0.1:{port}"}),
    "no CSRF header": (None, {CSRF_HEADER: None}),
    "wrong CSRF value": (None, {CSRF_HEADER: "0"}),
}


@pytest.mark.parametrize("case", sorted(SESSION_REFUSALS))
def test_a_session_needs_the_token_a_same_origin_and_the_csrf_header(stub, case):
    body, changes = SESSION_REFUSALS[case]
    headers = same_origin(stub.port)
    for key, value in changes.items():
        if value is None:
            headers.pop(key)
        else:
            headers[key] = value.format(port=stub.port, other=other_port(stub.port))
    token = token_of(stub.server)
    reply = call(stub.server, "POST", "/api/session", headers=headers, body={"token": token} if body is None else body)
    assert reply.status == 403
    assert reply.header("Set-Cookie") is None
    assert token not in reply.body.decode("utf-8")


def test_the_session_cookie_is_http_only_strict_and_opens_the_map(live):
    token = token_of(live.server)
    reply = call(live.server, "POST", "/api/session", headers=same_origin(live.port), body={"token": token})
    assert reply.status == 200 and reply.json() == {"ok": True}
    set_cookie = reply.header("Set-Cookie")
    attributes = [part.strip().lower() for part in set_cookie.split(";")]
    name, _, value = set_cookie.split(";")[0].partition("=")
    assert name == cookie_name(live.port) and name.startswith(COOKIE_NAME) and len(value) >= 32 and value != token
    assert {"httponly", "samesite=strict", "path=/"} <= set(attributes)
    assert not [attribute for attribute in attributes if attribute.startswith("domain=")]
    snapshot = call(live.server, "GET", "/api/map", headers={"Cookie": f"{name}={value}"})
    assert snapshot.status == 200 and SNAPSHOT_KEYS <= set(snapshot.json())


@pytest.mark.parametrize("origin", ["http://127.0.0.1:{port}", "http://localhost:{port}", "http://[::1]:{port}"])
def test_every_loopback_origin_may_open_a_session(stub, origin):
    headers = {**same_origin(stub.port), "Origin": origin.format(port=stub.port)}
    reply = call(stub.server, "POST", "/api/session", headers=headers, body={"token": token_of(stub.server)})
    assert reply.status == 200 and cookie_name(stub.port) in reply.header("Set-Cookie")


def test_forged_or_foreign_session_cookies_are_refused(stub):
    with serving(StubEngine()) as other:
        foreign = open_session(other)
        assert token_of(other) != token_of(stub.server)
    value = stub.cookie.split("=", 1)[1]
    name = cookie_name(stub.port)
    forged = [f"{name}={secrets.token_urlsafe(32)}", f"{name}={token_of(stub.server)}", foreign,
              f"{name}=", f"other_{stub.cookie}", value, f"{name}={value[:-1]}",
              f"{name}={value}x", f"{COOKIE_NAME}={value}", f"{cookie_name(other_port(stub.port))}={value}"]
    for cookie in forged:
        assert call(stub.server, "GET", "/api/map", headers={"Cookie": cookie}).status == 401, cookie
    assert call(stub.server, "GET", "/api/map", headers={"Cookie": stub.cookie}).status == 200


def test_the_session_is_found_among_ordinary_cookies(stub):
    for header in (f"a=1; {stub.cookie}", f"{stub.cookie}; theme=dark", f"_ga=GA1.1.12.34; {stub.cookie}; lang=en-US"):
        assert call(stub.server, "GET", "/api/map", headers={"Cookie": header}).status == 200, header


def test_the_token_travels_only_in_the_url_fragment(stub):
    token = token_of(stub.server)
    parts = urlsplit(stub.server.url)
    assert (parts.scheme, parts.hostname, parts.port, parts.path) == ("http", "127.0.0.1", stub.port, "/")
    assert parts.query == "" and parts.fragment == f"t={token}" and len(token) >= 32
    for query in (f"?t={token}", f"?token={token}", f"?t={token}&since=x"):
        assert call(stub.server, "GET", f"/api/map{query}").status == 401
    assert token.encode() not in call(stub.server, "GET", "/").body
    with serving(StubEngine(), token="fixed-token-for-this-test") as fixed:
        assert fixed.url == f"http://127.0.0.1:{fixed.port}/#t=fixed-token-for-this-test"


def test_sessions_are_bounded_and_the_oldest_is_dropped():
    with serving(StubEngine()) as server:
        first = open_session(server)
        assert call(server, "GET", "/api/map", headers={"Cookie": first}).status == 200
        later = [open_session(server) for _ in range(MAX_SESSIONS)]
        assert call(server, "GET", "/api/map", headers={"Cookie": first}).status == 401
        for cookie in (later[0], later[-1]):
            assert call(server, "GET", "/api/map", headers={"Cookie": cookie}).status == 200


# --------------------------------------------------------------------------- 5. read-only
@pytest.mark.parametrize("method", ["PUT", "DELETE", "PATCH", "OPTIONS"])
def test_mutating_methods_are_405_after_the_host_check(stub, method):
    for path in ("/", "/api/map", "/api/session", "/static/app.js"):
        reply = call(stub.server, method, path, headers={"Cookie": stub.cookie})
        assert reply.status == 405, (method, path)
        assert set(reply.json()) == {"error"} and reply.header("Content-Security-Policy")
        foreign = call(stub.server, method, path, host=f"evil.example:{stub.port}", headers={"Cookie": stub.cookie})
        assert foreign.status == 421, (method, path)


@pytest.mark.parametrize("method", ["TRACE", "CONNECT", "PROPFIND"])
def test_other_methods_are_never_served(stub, method):
    reply = call(stub.server, method, "/", headers={"Cookie": stub.cookie})
    assert reply.status in {405, 501}
    assert stub.cookie.split("=", 1)[1].encode() not in reply.body


@pytest.mark.parametrize("path", ["/api/nope", "/api/map", "/api/stream", "/api/file/progress", "/api/session/extra",
                                  "/api/replay/x", "/", "/static/app.js"])
def test_posts_anywhere_but_session_and_replay_are_404(stub, path):
    reply = call(stub.server, "POST", path, headers=same_origin(stub.port, Cookie=stub.cookie), body={"action": "play"})
    assert reply.status == 404 and set(reply.json()) == {"error"}


def test_replay_controls_need_a_session_and_a_same_origin_request(stub):
    reply = call(stub.server, "POST", "/api/replay", headers=same_origin(stub.port), body={"action": "probe-unauth"})
    assert reply.status == 401
    reply = call(stub.server, "POST", "/api/replay", headers={"Cookie": stub.cookie, CSRF_HEADER: "1"},
                 body={"action": "probe-no-origin"})
    assert reply.status == 403
    actions = [action for action, _ in stub.engine.replay_calls]
    assert "probe-unauth" not in actions and "probe-no-origin" not in actions


@pytest.mark.parametrize("length", [str(MAX_BODY + 1), str(100 * MAX_BODY), "-1", "abc"])
def test_a_declared_body_over_the_limit_or_unreadable_is_413(stub, length):
    reply = call(stub.server, "POST", "/api/session", headers=same_origin(stub.port, **{"Content-Length": length}))
    assert reply.status == 413 and reply.header("Set-Cookie") is None


def test_an_oversized_body_that_is_actually_sent_is_413(stub):
    body = json.dumps({"token": token_of(stub.server), "pad": "x" * MAX_BODY}).encode()
    assert len(body) > MAX_BODY
    reply = call(stub.server, "POST", "/api/session", headers=same_origin(stub.port), body=body)
    assert reply.status == 413 and reply.header("Set-Cookie") is None


def test_a_body_exactly_at_the_limit_is_accepted(stub):
    raw = json.dumps({"token": token_of(stub.server)}).encode()
    body = raw + b" " * (MAX_BODY - len(raw))
    assert len(body) == MAX_BODY
    reply = call(stub.server, "POST", "/api/session", headers=same_origin(stub.port), body=body)
    assert reply.status == 200 and reply.header("Set-Cookie")


@pytest.mark.parametrize("body", [b"{", b"not json", b"[1, 2]", b'"token"', b"42"])
def test_malformed_bodies_are_400(stub, body):
    reply = call(stub.server, "POST", "/api/session", headers=same_origin(stub.port), body=body)
    assert reply.status == 400 and reply.header("Set-Cookie") is None


# --------------------------------------------------------------------------- 6. replay controls
def test_replay_controls_are_404_on_a_live_run(live, stub):
    for env in (live, stub):
        reply = post_replay(env, {"action": "pause"})
        assert reply.status == 404 and set(reply.json()) == {"error"}


def test_replay_controls_change_the_replay_state(replay):
    def get_map() -> dict[str, Any]:
        return call(replay.server, "GET", "/api/map", headers={"Cookie": replay.cookie}).json()

    initial = get_map()["run"]["replay"]
    assert initial["playing"] is True and initial["speed"] == 30.0 and initial["t"] == initial["start"]

    paused = post_replay(replay, {"action": "pause"})
    assert paused.status == 200 and paused.json()["ok"] is True
    assert paused.json()["replay"]["playing"] is False and replay.reader.playing is False
    played = post_replay(replay, {"action": "play"}).json()
    assert played["ok"] is True and played["replay"]["playing"] is True and replay.reader.playing is True
    faster = post_replay(replay, {"action": "speed", "value": 120}).json()
    assert faster["ok"] is True and faster["replay"]["speed"] == 120.0 and replay.reader.speed == 120.0
    assert get_map()["run"]["replay"]["speed"] == 120.0

    # Ten wall seconds at 120x move the replay 1200 run seconds; the engine publishes it.
    replay.clock.now += 10.0

    def moved_state() -> dict[str, Any] | None:
        state = get_map()["run"]["replay"]
        return state if state["t"] > state["start"] else None

    moved = wait_for(moved_state)
    assert moved["t"] == pytest.approx(min(moved["start"] + 1200.0, moved["end"]))

    epoch = replay.engine.epoch
    restarted = post_replay(replay, {"action": "restart"}).json()
    assert restarted["ok"] is True and restarted["replay"]["playing"] is True
    assert restarted["replay"]["t"] == restarted["replay"]["start"]
    assert replay.engine.epoch != epoch


def test_replay_speed_is_clamped_to_the_supported_range(replay):
    for value, expected in ((120, 120.0), ("2.5", 2.5), (0, 0.1), (-5, 0.1), (5000, 1000.0), ("inf", 1000.0),
                            ("-inf", 0.1)):
        reply = post_replay(replay, {"action": "speed", "value": value})
        assert reply.status == 200, value
        assert reply.json()["replay"]["speed"] == expected and replay.reader.speed == expected, value


def test_replay_refuses_unknown_actions_and_unusable_speeds(replay):
    before = (replay.reader.speed, replay.reader.playing)
    for body in ({"action": "rewind"}, {"action": ""}, {}, {"action": "speed", "value": "fast"},
                 {"action": "speed", "value": None}, {"action": "speed"}, {"action": "speed", "value": [2]}):
        reply = post_replay(replay, body)
        payload = reply.json()
        assert reply.status in {200, 400} and payload.get("error") and payload.get("ok") is not True, body
    assert (replay.reader.speed, replay.reader.playing) == before


def _next_event(stream: Wire, predicate, timeout: float = TIMEOUT) -> tuple[str, list[Any]]:
    """Skip events until one satisfies *predicate* (redundant 'lastTs' events are expected meanwhile)."""

    deadline = time.monotonic() + timeout
    while True:
        event_id, name, ops = stream.event(max(0.0, deadline - time.monotonic()))
        assert name == "map"
        if predicate(ops):
            return event_id, ops


def _is_reset(ops: list[Any]) -> bool:
    return bool(ops) and ops[0][0] == "reset"


def test_replay_progress_and_controls_reach_an_open_stream(replay):
    snapshot = replay.engine.snapshot()
    stream = open_stream(replay.port, replay.cookie, last_event_id=f"{snapshot['epoch']}:{snapshot['cursor']}")
    try:
        assert stream.block() == {"retry": ["1500"]}
        # The engine releases recorded history as the replay clock moves (as row ops, or inside a reset).
        replay.clock.now += 3.0
        event_id, _ = _next_event(stream, lambda ops: any(op[0] == "row" for op in ops)
                                  or (_is_reset(ops) and len(ops[0][1]["rows"]) > len(snapshot["rows"])))
        assert event_id.rpartition(":")[0] == snapshot["epoch"]
        # A control action becomes map state on the stream...
        paused = post_replay(replay, {"action": "pause"}).json()["replay"]
        _next_event(stream, lambda ops: ["run", {"replay": paused}] in ops
                    or (_is_reset(ops) and ops[0][1]["run"]["replay"] == paused))
        # ...and a restart is a new model: the stream resets to the new epoch.
        assert post_replay(replay, {"action": "restart"}).json()["ok"] is True
        epoch = replay.engine.epoch
        assert epoch != snapshot["epoch"]
        event_id, ops = _next_event(stream, lambda ops: _is_reset(ops) and ops[0][1]["epoch"] == epoch)
        assert event_id == f"{epoch}:{ops[0][1]['cursor']}"
    finally:
        stream.close()


# --------------------------------------------------------------------------- 7. Server-Sent Events
def test_the_stream_sends_retry_then_map_events_identified_by_epoch_and_cursor():
    engine = StubEngine()
    with serving(engine) as server:
        cookie = open_session(server)
        stream = open_stream(server.port, cookie, last_event_id=f"{engine.epoch}:{engine.cursor}")
        try:
            assert stream.status == 200
            assert stream.headers["content-type"] == "text/event-stream; charset=utf-8"
            assert stream.headers["cache-control"] == "no-store"
            assert "access-control-allow-origin" not in stream.headers
            assert stream.block() == {"retry": ["1500"]}
            cursor = engine.push(["row", {"id": "n2", "t": "Read TASK.md"}], ["now", {"coder": "n2"}])
            event_id, name, data = stream.event()
            assert (event_id, name) == (f"{engine.epoch}:{cursor}", "map")
            assert data == [["row", {"id": "n2", "t": "Read TASK.md"}], ["now", {"coder": "n2"}]]
            cursor = engine.push(["edge", {"from": "n1", "to": "n2"}])
            assert stream.event() == (f"{engine.epoch}:{cursor}", "map", [["edge", {"from": "n1", "to": "n2"}]])
        finally:
            stream.close()


def test_the_stream_resumes_after_the_last_event_id():
    engine = StubEngine()
    first = engine.push(["row", {"id": "a"}])
    second = engine.push(["row", {"id": "b"}])
    with serving(engine) as server:
        cookie = open_session(server)
        stream = open_stream(server.port, cookie, last_event_id=f"{engine.epoch}:{first}")
        try:
            stream.block()
            assert stream.event() == (f"{engine.epoch}:{second}", "map", [["row", {"id": "b"}]])
        finally:
            stream.close()
        assert engine.wait_calls[0] == (engine.epoch, first)
        # Up to date: nothing is sent until something new happens.
        stream = open_stream(server.port, cookie, last_event_id=f"{engine.epoch}:{second}")
        try:
            assert stream.block() == {"retry": ["1500"]}
            assert stream.pending(0.3) == b""
            third = engine.push(["row", {"id": "c"}])
            assert stream.event() == (f"{engine.epoch}:{third}", "map", [["row", {"id": "c"}]])
        finally:
            stream.close()


def test_the_stream_reads_since_unless_a_last_event_id_is_sent():
    engine = StubEngine()
    first = engine.push(["row", {"id": "a"}])
    second = engine.push(["row", {"id": "b"}])
    with serving(engine) as server:
        cookie = open_session(server)
        for query, header in ((f"?since={quote(f'{engine.epoch}:{first}')}", None),
                              (f"?since={quote(f'{engine.epoch}:0')}", f"{engine.epoch}:{first}")):
            stream = open_stream(server.port, cookie, query=query, last_event_id=header)
            try:
                stream.block()
                assert stream.event() == (f"{engine.epoch}:{second}", "map", [["row", {"id": "b"}]])
            finally:
                stream.close()


@pytest.mark.parametrize("last_event_id", ["stale-epoch:3", None, "garbage", ":", "stub-epoch:not-a-number"])
def test_the_stream_resets_clients_from_another_epoch(last_event_id):
    engine = StubEngine()
    engine.push(["row", {"id": "a"}])
    with serving(engine) as server:
        cookie = open_session(server)
        stream = open_stream(server.port, cookie, last_event_id=last_event_id)
        try:
            assert stream.block() == {"retry": ["1500"]}
            snapshot = engine.snapshot()
            assert stream.event() == (f"{engine.epoch}:{snapshot['cursor']}", "map", [["reset", snapshot]])
            # ...then it follows on from the snapshot's cursor.
            cursor = engine.push(["row", {"id": "b"}])
            assert stream.event() == (f"{engine.epoch}:{cursor}", "map", [["row", {"id": "b"}]])
        finally:
            stream.close()


def test_the_real_engine_stream_resets_a_new_client_then_resumes_a_known_one(live):
    stream = open_stream(live.port, live.cookie)
    try:
        assert stream.block() == {"retry": ["1500"]}
        event_id, name, data = stream.event()
    finally:
        stream.close()
    assert name == "map" and len(data) == 1 and data[0][0] == "reset"
    snapshot = data[0][1]
    assert SNAPSHOT_KEYS <= set(snapshot) and snapshot["epoch"] == live.engine.epoch
    assert event_id == f"{snapshot['epoch']}:{snapshot['cursor']}"
    stream = open_stream(live.port, live.cookie, last_event_id=f"{snapshot['epoch']}:{snapshot['cursor'] - 1}")
    try:
        stream.block()
        event_id, _, data = stream.event()
    finally:
        stream.close()
    epoch, _, cursor = event_id.rpartition(":")
    assert epoch == snapshot["epoch"] and int(cursor) >= snapshot["cursor"]
    assert data and all(op[0] != "reset" for op in data)


# --------------------------------------------------------------------------- 8. binding
def test_every_listener_is_loopback(stub):
    hosts = []
    for address in stub.server.addresses:
        host, _, port = address.rpartition(":")
        assert int(port) == stub.port, address
        hosts.append(host)
    assert "127.0.0.1" in hosts
    assert set(hosts) <= {"127.0.0.1", "::1"}
    assert all(ipaddress.ip_address(host).is_loopback for host in hosts)


def test_the_ipv6_loopback_listener_serves_the_same_map(stub):
    if "::1" not in [address.rpartition(":")[0] for address in stub.server.addresses]:
        pytest.skip("no ::1 listener on this machine")
    host = f"[::1]:{stub.port}"
    assert call(stub.server, "GET", "/", address="::1", host=host).status == 200
    reply = call(stub.server, "GET", "/api/map", address="::1", host=host, headers={"Cookie": stub.cookie})
    assert reply.status == 200 and reply.json()["epoch"] == stub.engine.epoch


def test_the_listeners_start_without_asking_dns_for_a_host_name(monkeypatch):
    # HTTPServer's own bind looks each address up (socket.getfqdn): half a minute per address on some machines,
    # longer than a run waits for its map to announce its link.
    def lookup(*_args, **_kwargs):
        raise AssertionError("the map asked DNS for a host name")

    monkeypatch.setattr(socket, "getfqdn", lookup)
    monkeypatch.setattr(socket, "gethostbyaddr", lookup)
    with serving(StubEngine(wait_cap=0.1)) as server:
        assert call(server, "GET", "/").status == 200


# --------------------------------------------------------------------------- 9. run documents and details
def test_only_the_six_run_documents_are_on_the_list():
    assert set(RUN_FILES) == set(DOCUMENTS)


@pytest.mark.parametrize("name", DOCUMENTS)
def test_each_run_document_is_served(live, name):
    reply = call(live.server, "GET", f"/api/file/{name}", headers={"Cookie": live.cookie})
    assert reply.status == 200
    payload = reply.json()
    assert payload["name"] == name and "text" in payload


def test_run_documents_carry_the_files_text(live):
    def text(name: str) -> str | None:
        return call(live.server, "GET", f"/api/file/{name}", headers={"Cookie": live.cookie}).json()["text"]

    state = live.project / ".supervisor"
    assert text("task") == TASK
    assert text("progress") == (state / "PROGRESS.md").read_text(encoding="utf-8")
    assert text("decisions") == (state / "DECISIONS.md").read_text(encoding="utf-8")
    assert text("goal_map") is None  # this run has no GOAL_MAP.md


def test_a_task_file_with_windows_line_ends_is_carried_as_it_is_and_titled_as_any(tmp_path):
    """A TASK.md saved on Windows ends its lines with CR LF: the map serves the file's text as it is (the page reads
    either line end) and titles the run and its task step as for the same words with LF."""

    seen = {}
    for name, newline in (("lf", "\n"), ("crlf", "\r\n")):
        project = make_run(tmp_path / name / "proj")
        (project / "TASK.md").write_bytes(TASK.replace("\n", newline).encode("utf-8"))
        engine = Engine(RunFiles.for_project(project))
        for _ in range(6):
            engine.step()
        snapshot = engine.snapshot()
        task_step = next(row for row in snapshot["rows"] if row["k"] == "task")
        seen[name] = (engine.run_file("task")["text"], snapshot["run"]["task"], task_step["t"])
    assert seen["lf"][0] == TASK and seen["crlf"][0] == TASK.replace("\n", "\r\n")
    assert seen["crlf"][1:] == seen["lf"][1:] and seen["lf"][1] and seen["lf"][2].startswith("Task: ")


FILE_MISSES = ["config", "config.json", "events", "events.jsonl", "log", "activity", "run_checkpoint", "PROGRESS.md",
               "TASK.md", "task.md", "Progress", "progress/", "progress%00", "../../etc/passwd",
               "..%2f..%2fetc%2fpasswd", "%2e%2e%2fconfig.json", "codex-home", "engines/codex/codex-home",
               "previous_runs", "", "x" * 41]


@pytest.mark.parametrize("name", FILE_MISSES)
def test_other_file_names_are_404(live, name):
    reply = call(live.server, "GET", f"/api/file/{name}", headers={"Cookie": live.cookie})
    assert reply.status == 404 and set(reply.json()) == {"error"}
    assert b"coder_mod" not in reply.body and b"root:" not in reply.body


@pytest.mark.skipif(os.name == "nt", reason="symlinks need extra privileges on Windows")
def test_run_documents_replaced_by_links_are_not_followed(tmp_path):
    project = make_run(tmp_path / "proj")
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET-CONTENT\n", encoding="utf-8")
    for link in (project / ".supervisor" / "PROGRESS.md", project / "TASK.md"):
        link.unlink()
        link.symlink_to(secret)
    with serving(Engine(RunFiles.for_project(project))) as server:
        cookie = open_session(server)
        progress = call(server, "GET", "/api/file/progress", headers={"Cookie": cookie})
        task = call(server, "GET", "/api/file/task", headers={"Cookie": cookie})
    assert progress.status == 404
    assert task.status == 404 or task.json()["text"] is None
    assert b"TOP-SECRET" not in progress.body + task.body


def test_ids_past_their_limits_never_reach_the_engine():
    engine = StubEngine()
    with serving(engine) as server:
        cookie = open_session(server)
        for path in ("/api/node/" + "n" * 121, "/api/agent/" + "a" * 121, "/api/file/" + "f" * 41,
                     "/api/wake/" + "9" * 13, "/api/wake/12a", "/api/wake/-1", "/api/wake/", "/api/wake/%31%32%30",
                     "/api/wake/1.5"):
            assert call(server, "GET", path, headers={"Cookie": cookie}).status == 404, path
        assert (engine.node_calls, engine.agent_calls, engine.file_calls, engine.wake_calls) == ([], [], [], [])
        # At the limits the engine is asked (and says no).
        for path in ("/api/node/" + "n" * 120, "/api/agent/" + "a" * 120, "/api/wake/" + "9" * 12):
            assert call(server, "GET", path, headers={"Cookie": cookie}).status == 404, path
        assert engine.node_calls == ["n" * 120] and engine.agent_calls == ["a" * 120]
        assert engine.wake_calls == [int("9" * 12)]


def test_details_come_from_the_engine_with_percent_decoding(stub):
    def get(path: str) -> Reply:
        return call(stub.server, "GET", path, headers={"Cookie": stub.cookie})

    assert get("/api/node/n1").json()["id"] == "n1"
    assert get("/api/node/n1%230").json()["id"] == "n1#0"
    assert get("/api/node/missing").status == 404
    assert get("/api/agent/coder").json()["id"] == "coder"
    assert get("/api/agent/nobody").status == 404
    assert get("/api/wake/120").json() == {"offset": 120, "use_case": "runtime_monitor"}
    assert get("/api/wake/121").status == 404
    assert get("/api/file/progress").json() == {"name": "progress", "text": "# Progress\n"}


def test_details_of_the_real_map(live):
    def get(path: str) -> Reply:
        return call(live.server, "GET", path, headers={"Cookie": live.cookie})

    rows = get("/api/map").json()["rows"]
    node = get(f"/api/node/{rows[0]['id']}")
    assert node.status == 200 and node.json()["id"] == rows[0]["id"]
    assert get("/api/node/no-such-node").status == 404
    agent = get("/api/agent/coder")
    assert agent.status == 200 and agent.json()["id"] == "coder"
    assert get("/api/agent/no-such-agent").status == 404
    # Review nodes offer their packet; only offsets the map recorded can be read.
    offsets = []
    for row in rows:
        blocks = get(f"/api/node/{row['id']}").json().get("blocks") or []
        offsets += [block["offset"] for block in blocks if block.get("type") == "packet"]
    assert offsets, "the story has reviews built from wake records"
    wake = get(f"/api/wake/{offsets[0]}")
    assert wake.status == 200 and wake.json()["offset"] == offsets[0]
    assert {"use_case", "wake", "status", "packet", "decision"} <= set(wake.json())
    for unknown in {offsets[0] + 1, max(offsets) + 1} - set(offsets):
        assert get(f"/api/wake/{unknown}").status == 404


def _rewrite_patch_paths(project: Path, first: str) -> None:
    """Re-append log.jsonl with the real writer, the applied patch naming *first* as its first path."""

    log = project / ".supervisor" / "log.jsonl"
    entries = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
    log.write_text("", encoding="utf-8")
    store = StateStore(project)
    for entry in entries:
        if entry.get("type") == "coder_snapshot_patch_applied":
            entry["changed_paths"] = [first, *entry["changed_paths"][1:]]
        store.append_raw_log(entry)


def _done_node_reply(project: Path) -> Reply:
    engine = Engine(RunFiles.for_project(project))
    engine.start()
    try:
        with serving(engine) as server:
            cookie = open_session(server)
            rows = call(server, "GET", "/api/map", headers={"Cookie": cookie}).json()["rows"]
            done = [row["id"] for row in rows if row.get("k") == "patch"]
            assert len(done) == 1, "the story ends with the applied patch"
            return call(server, "GET", f"/api/node/{done[0]}", headers={"Cookie": cookie})
    finally:
        engine.stop()


def test_details_list_the_files_of_the_applied_patch(tmp_path):
    project = make_run(tmp_path / "proj")
    _rewrite_patch_paths(project, "café.txt")
    reply = _done_node_reply(project)
    assert reply.status == 200
    files = [item for block in reply.json()["blocks"] if block.get("type") == "files" for item in block["items"]]
    assert "café.txt" in files


# --------------------------------------------------------------------------- 10. CLI wiring
@pytest.fixture
def nothing_starts(monkeypatch) -> list[str]:
    """Record (and refuse) any engine, server or browser the CLI tries to start."""

    started: list[str] = []

    def refuse(what: str):
        def start(*_args: Any, **_kwargs: Any) -> None:
            started.append(what)
            raise RuntimeError(f"the CLI must not start a {what} here")
        return start

    monkeypatch.setattr(ui_cli, "Engine", refuse("engine"))
    monkeypatch.setattr(ui_cli, "MapServer", refuse("server"))
    monkeypatch.setattr(ui_cli.webbrowser, "open", refuse("browser"))
    return started


def test_ui_help_documents_its_options():
    result = CliRunner().invoke(cli, ["ui", "--help"])
    assert result.exit_code == 0, result.output
    for option in ("--replay", "--no-open", "--port", "--speed", "--until"):
        assert option in result.output
    assert "--announce-json" not in result.output and "--exit-with-parent" not in result.output


def test_ui_without_a_run_folder_fails_cleanly_and_starts_nothing(tmp_path, monkeypatch, nothing_starts):
    empty = tmp_path / "empty"
    empty.mkdir()
    runner = CliRunner()
    result = runner.invoke(cli, ["ui", str(empty)])
    assert result.exit_code == 1 and isinstance(result.exception, SystemExit), result.output
    assert "no Bello run" in result.output and ".supervisor" in result.output and str(empty) in result.output
    monkeypatch.chdir(empty)  # PROJECT defaults to the current folder
    result = runner.invoke(cli, ["ui", "--no-open"])
    assert result.exit_code == 1 and "no Bello run" in result.output
    result = runner.invoke(cli, ["ui", "--replay", str(empty)])
    assert result.exit_code == 1 and "no .supervisor folder to replay" in result.output
    assert nothing_starts == []


def test_ui_refuses_bad_options_before_starting_anything(tmp_path, nothing_starts):
    project = make_run(tmp_path / "proj")
    runner = CliRunner()
    result = runner.invoke(cli, ["ui", "--replay", str(project), "--until", "soon", "--no-open"])
    assert result.exit_code == 2 and "use seconds (840) or a run clock" in result.output
    for args in (["--port", "70000"], ["--speed", "-1"], ["--speed", "2000"]):
        assert runner.invoke(cli, ["ui", str(project), "--no-open", *args]).exit_code == 2, args
    file_path = tmp_path / "file.txt"
    file_path.write_text("x", encoding="utf-8")
    assert runner.invoke(cli, ["ui", str(file_path), "--no-open"]).exit_code == 2
    assert nothing_starts == []


def test_ui_options_reach_serve(tmp_path, monkeypatch):
    calls: list[tuple[Any, dict[str, Any]]] = []
    monkeypatch.setattr(ui_cli, "serve", lambda project, **kwargs: calls.append((project, kwargs)))
    runner = CliRunner()
    result = runner.invoke(cli, ["ui", str(tmp_path), "--no-open", "--port", "8123", "--speed", "5", "--until",
                                 "14:07"])
    assert result.exit_code == 0, result.output
    project, kwargs = calls.pop()
    assert project == tmp_path
    assert (kwargs["port"], kwargs["open_browser"], kwargs["speed"], kwargs["until"]) == (8123, False, 5.0, "14:07")
    assert kwargs["replay_dir"] is None and kwargs["announce_json"] is False and kwargs["exit_with_parent"] is None
    result = runner.invoke(cli, ["ui", "--replay", str(tmp_path)])
    assert result.exit_code == 0, result.output
    project, kwargs = calls.pop()
    assert project is None and kwargs["replay_dir"] == tmp_path
    assert (kwargs["port"], kwargs["open_browser"], kwargs["speed"], kwargs["until"]) == (0, True, 30.0, None)


def test_serve_runs_the_map_until_its_parent_goes_away(tmp_path, monkeypatch, capsys):
    project = make_run(tmp_path / "proj")
    servers: list[MapServer] = []
    watched: list[tuple[int, Any]] = []
    browser: list[Any] = []

    class RecordingServer(MapServer):
        def __init__(self, *args: Any, **kwargs: Any):
            super().__init__(*args, **kwargs)
            servers.append(self)

    monkeypatch.setattr(ui_cli, "MapServer", RecordingServer)
    monkeypatch.setattr(ui_cli, "_watch_parent", lambda pid, on_exit: watched.append((pid, on_exit)))
    monkeypatch.setattr(ui_cli.webbrowser, "open", lambda *args, **kwargs: browser.append(args))
    errors: list[BaseException] = []

    def run() -> None:
        try:
            ui_cli.serve(project, port=0, open_browser=False, announce_json=True, exit_with_parent=4242)
        except BaseException as exc:  # noqa: BLE001 - reported below
            errors.append(exc)

    thread = threading.Thread(target=run, name="test-bello-ui-serve", daemon=True)
    thread.start()
    try:
        wait_for(lambda: (servers and watched) or not thread.is_alive())
        assert servers and watched, errors
        server = servers[0]
        assert watched[0][0] == 4242
        assert set(server.addresses) and all(a.startswith(("127.0.0.1:", "::1:")) for a in server.addresses)
        assert call(server, "GET", "/").status == 200
        snapshot = call(server, "GET", "/api/map", headers={"Cookie": open_session(server)}).json()
        assert snapshot["run"]["project"] == "proj"
    finally:
        for _, on_exit in watched:
            on_exit()  # the process that started the map is gone
        thread.join(TIMEOUT)
    assert not thread.is_alive() and errors == [] and browser == []
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert json.loads(lines[-1]) == {"url": server.url, "port": server.port}
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", server.port), timeout=1).close()


@pytest.fixture
def root_run(monkeypatch, tmp_path) -> SimpleNamespace:
    """Invoke the root `bello` command with the run itself and the map child replaced by recorders."""

    state = SimpleNamespace(events=[], process=object(), fail=False, cwd=None, no_browser=None, opens=None)

    def run_body(ctx: click.Context, **kwargs: Any) -> None:
        state.events.append(("run", kwargs["is_watchdog_worker"]))
        # What the run's controller is asked: open the map in the browser once it has started.
        state.opens = os.environ.get(ui_cli.UI_ENV_OPEN) == "1"
        if state.fail:
            raise click.ClickException("the run failed")

    def start(project: Path) -> Any:
        state.events.append(("start", Path(project).resolve()))
        return state.process

    state.describer = object()

    def describe(project: Path, *, enabled: bool | None = None, runtime_model: str | None = None,
                 async_tools: bool | None = None) -> Any:
        state.events.append(("describe", enabled, runtime_model))
        return None if enabled is False else state.describer

    monkeypatch.setattr("supervisor.process_fence.configure_worker", lambda: None)
    monkeypatch.setattr("supervisor.main._run_cli_body", run_body)
    monkeypatch.setattr(ui_cli, "start_with_run", start)
    monkeypatch.setattr(ui_cli, "stop_with_run", lambda process: state.events.append(("stop", process)))
    monkeypatch.setattr(ui_cli, "browser_unavailable", lambda: state.no_browser)
    import supervisor.describer as describer_module
    monkeypatch.setattr(describer_module, "start_with_run", describe)
    monkeypatch.setattr(describer_module, "stop_with_run", lambda process: state.events.append(("stop-describe", process)))
    monkeypatch.delenv("BELLO_UI", raising=False)
    monkeypatch.delenv(WORKER_ENV, raising=False)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    state.cwd = cwd.resolve()
    state.invoke = lambda args, env=None: CliRunner().invoke(cli, args, env=env or {})

    def save(run_map: Any) -> None:
        (cwd / ".supervisor").mkdir(exist_ok=True)
        (cwd / ".supervisor" / "config.json").write_text(
            json.dumps({"run_map": run_map, "run_map_default": "off"}), encoding="utf-8")

    state.save = save
    return state


ROOT_CASES = [
    # name, args, env, map starts, watchdog worker, browser asked for
    ("no flag", [], {}, False, False, False),
    ("--ui", ["--ui"], {}, True, False, True),
    ("--no-ui", ["--no-ui"], {}, False, False, False),
    ("--no-open", ["--no-open"], {}, False, False, False),
    ("--ui --no-open", ["--ui", "--no-open"], {}, True, False, False),
    ("BELLO_UI=1", [], {"BELLO_UI": "1"}, True, False, True),
    ("BELLO_UI padded", [], {"BELLO_UI": " 1 "}, True, False, True),
    ("BELLO_UI=true", [], {"BELLO_UI": "true"}, True, False, True),
    ("BELLO_UI=0", [], {"BELLO_UI": "0"}, False, False, False),
    ("BELLO_UI=off", [], {"BELLO_UI": "Off"}, False, False, False),
    ("BELLO_UI empty", [], {"BELLO_UI": ""}, False, False, False),
    ("--ui over BELLO_UI=0", ["--ui"], {"BELLO_UI": "0"}, True, False, True),
    ("--no-ui over BELLO_UI=1", ["--no-ui"], {"BELLO_UI": "1"}, False, False, False),
    ("no flag in a watchdog worker", [], {WORKER_ENV: "1"}, False, True, False),
    ("--ui in a watchdog worker", ["--ui"], {WORKER_ENV: "1"}, False, True, False),
    ("BELLO_UI=1 in a watchdog worker", [], {"BELLO_UI": "1", WORKER_ENV: "1"}, False, True, False),
]


@pytest.mark.parametrize(("args", "env", "starts", "worker", "opens"), [case[1:] for case in ROOT_CASES],
                         ids=[case[0] for case in ROOT_CASES])
def test_the_root_command_starts_the_map_only_when_asked_and_only_outermost(root_run, args, env, starts, worker, opens):
    result = root_run.invoke(args, env)
    assert result.exit_code == 0, result.output
    if starts:
        # The describer starts next to the map (it decides from the saved config whether it runs).
        assert root_run.events == [("start", root_run.cwd), ("describe", None, None), ("run", False),
                                   ("stop-describe", root_run.describer), ("stop", root_run.process)]
    else:
        assert root_run.events == [("run", worker)]
    assert root_run.opens is opens
    # The request is for this run's controller only: nothing is left behind.
    assert ui_cli.UI_ENV_OPEN not in os.environ


@pytest.mark.parametrize(("saved", "args", "env", "starts", "opens"), [
    ("off", [], {}, False, False),
    ("off", ["--ui"], {}, True, True),
    ("off", [], {"BELLO_UI": "1"}, True, True),
    ("link", [], {}, True, False),
    ("link", ["--ui"], {}, True, False),
    ("link", ["--no-ui"], {}, False, False),
    ("open", [], {}, True, True),
    ("open", [], {"BELLO_UI": "0"}, False, False),
    ("open", ["--no-ui"], {}, False, False),
    ("open", ["--no-open"], {}, True, False),
    (" OFF ", [], {}, False, False),
    ("sometimes", [], {}, False, False),  # unusable: the default
    (7, [], {}, False, False),
])
def test_the_saved_run_map_setting_decides_when_no_switch_does(root_run, saved, args, env, starts, opens):
    root_run.save(saved)
    result = root_run.invoke(args, env)
    assert result.exit_code == 0, result.output
    assert (("start", root_run.cwd) in root_run.events) is starts
    assert root_run.opens is opens


def test_an_unreadable_saved_config_means_no_map(root_run):
    (root_run.cwd / ".supervisor").mkdir()
    (root_run.cwd / ".supervisor" / "config.json").write_text("{not json", encoding="utf-8")
    assert root_run.invoke([]).exit_code == 0
    assert root_run.events == [("run", False)] and root_run.opens is False


@pytest.mark.parametrize("why", ["CI", "no display", "an SSH session without a display"])
def test_no_browser_is_asked_for_where_none_can_open_but_the_map_starts(root_run, why):
    root_run.no_browser = why
    result = root_run.invoke(["--ui"])
    assert result.exit_code == 0, result.output
    assert root_run.events[0] == ("start", root_run.cwd) and root_run.opens is False
    assert why not in result.output  # the link is printed as usual; no extra line


def test_a_map_that_could_not_start_asks_for_no_browser(root_run):
    root_run.process = None
    result = root_run.invoke(["--ui"])
    assert result.exit_code == 0, result.output
    assert "run map: could not start; open it later with `bello ui`" in result.output
    assert root_run.opens is False


def test_a_stale_open_request_never_reaches_the_run(root_run, monkeypatch):
    monkeypatch.setenv(ui_cli.UI_ENV_OPEN, "1")
    assert root_run.invoke([]).exit_code == 0
    assert root_run.opens is False


@pytest.mark.parametrize(("args", "expected"), [
    (["--ui", "--no-describer"], ("describe", False, None)),
    (["--ui", "--describer", "--runtime-mod", "claude-code/claude-haiku-5-5"], ("describe", True, "claude-code/claude-haiku-5-5")),
])
def test_the_describer_follows_its_one_run_flag_and_the_run_s_runtime_model(root_run, args, expected):
    result = root_run.invoke(args)
    assert result.exit_code == 0, result.output
    assert root_run.events[1] == expected
    if expected[1] is False:
        assert ("stop-describe", root_run.describer) not in root_run.events


def test_the_root_command_reports_a_map_that_could_not_start(root_run):
    root_run.process = None
    result = root_run.invoke(["--ui"])
    assert result.exit_code == 0, result.output
    assert "run map: could not start; open it later with `bello ui`" in result.output
    # No map, no describer: it never runs without the map.
    assert root_run.events == [("start", root_run.cwd), ("run", False)]


def test_the_root_command_stops_the_map_when_the_run_fails(root_run):
    root_run.fail = True
    result = root_run.invoke(["--ui"])
    assert result.exit_code == 1 and "the run failed" in result.output
    assert root_run.events == [("start", root_run.cwd), ("describe", None, None), ("run", False),
                               ("stop-describe", root_run.describer), ("stop", root_run.process)]


def test_subcommands_never_start_a_second_map(root_run, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    result = root_run.invoke(["ui", str(empty)], {"BELLO_UI": "1"})
    assert result.exit_code == 1 and "no Bello run" in result.output
    assert root_run.invoke(["--ui", "ui", "--help"]).exit_code == 0
    assert root_run.events == []


# --------------------------------------------------------------------------- 11. --until
@pytest.mark.parametrize(("text", "seconds"), [("840", 840.0), ("840.5", 840.5), ("0", 0.0), (" 840 ", 840.0),
                                               ("14:07", 847), ("0:59", 59), ("1:02:03", 3723), ("10:00:00", 36000)])
def test_until_reads_seconds_and_run_clocks(text, seconds):
    assert ui_cli._parse_until(text) == seconds


def test_until_passes_none_through():
    assert ui_cli._parse_until(None) is None


@pytest.mark.parametrize("text", ["", "soon", "14:7", "-5", "1:2:3", "14:07:00:00", "1e3", "14:07pm", ":07", "840s",
                                  "1:02:3"])
def test_until_rejects_anything_else(text):
    with pytest.raises(click.BadParameter):
        ui_cli._parse_until(text)


# --------------------------------------------------------------------------- regressions (bugs these tests found, now fixed)
def test_the_stream_connection_closes_when_the_stream_lifetime_ends(monkeypatch):
    monkeypatch.setattr(ui_server, "SSE_MAX_SECONDS", 0.5)
    engine = StubEngine(wait_cap=0.05)
    with serving(engine) as server:
        cookie = open_session(server)
        stream = open_stream(server.port, cookie, last_event_id=f"{engine.epoch}:{engine.cursor}")
        try:
            assert stream.block() == {"retry": ["1500"]}
            stream.read_until_eof(2.0)  # the stream itself ends after about 0.55 s
        finally:
            stream.close()


def test_details_naming_a_non_utf8_file_are_served(tmp_path):
    project = make_run(tmp_path / "proj")
    # supervisor/snapshot_git.py decodes git paths with errors="surrogateescape".
    _rewrite_patch_paths(project, b"caf\xe9.txt".decode("utf-8", errors="surrogateescape"))
    reply = _done_node_reply(project)
    assert reply.status == 200
    assert "caf" in reply.body.decode("utf-8")


@pytest.mark.parametrize("other", ["theme=dark mode", 'prefs={"tz":"UTC"}'])
def test_the_session_survives_other_localhost_cookies(stub, other):
    for header in (f"{other}; {stub.cookie}", f"{stub.cookie}; {other}"):
        assert call(stub.server, "GET", "/api/map", headers={"Cookie": header}).status == 200, header


def test_two_maps_on_one_machine_keep_their_sessions():
    jar = http.cookiejar.CookieJar()  # follows RFC 6265: one cookie per name, domain and path
    browser = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(jar))
    with serving(StubEngine()) as first, serving(StubEngine()) as second:
        for server in (first, second):
            request = urllib.request.Request(f"http://127.0.0.1:{server.port}/api/session", method="POST",
                                             data=json.dumps({"token": token_of(server)}).encode(),
                                             headers=same_origin(server.port))
            with browser.open(request, timeout=TIMEOUT) as response:
                assert response.status == 200
        statuses = []
        for server in (first, second):
            try:
                with browser.open(f"http://127.0.0.1:{server.port}/api/map", timeout=TIMEOUT) as response:
                    statuses.append(response.status)
            except urllib.error.HTTPError as exc:
                statuses.append(exc.code)
        assert statuses == [200, 200]


def test_a_refused_post_does_not_poison_its_connection(stub):
    body = json.dumps({"token": "x"}).encode()
    with socket.create_connection(("127.0.0.1", stub.port), timeout=TIMEOUT) as sock:
        sock.sendall(f"POST /api/session HTTP/1.1\r\nHost: 127.0.0.1:{stub.port}\r\nOrigin: http://evil.example\r\n"
                     f"{CSRF_HEADER}: 1\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
                     .encode() + body)
        refused = http.client.HTTPResponse(sock)
        refused.begin()
        refused.read()
        assert refused.status == 403
        if (refused.getheader("Connection") or "").lower() == "close":
            return  # a closed connection can never misread the stale body
        sock.sendall(f"GET /static/fmt.js HTTP/1.1\r\nHost: 127.0.0.1:{stub.port}\r\n\r\n".encode())
        follow = http.client.HTTPResponse(sock)
        follow.begin()
        assert follow.status == 200


def test_head_on_the_stream_sends_no_body(stub):
    stream = open_stream(stub.port, stub.cookie, method="HEAD")
    try:
        assert stream.status == 200
        assert stream.first_bytes(1.0) == b""
    finally:
        stream.close()


def test_a_nan_replay_speed_is_refused_or_clamped(replay):
    payload = post_replay(replay, {"action": "speed", "value": "nan"}).json()
    assert payload.get("error") or 0.1 <= replay.reader.speed <= 1000.0


def test_a_wake_offset_with_a_superscript_digit_is_404(stub):
    with socket.create_connection(("127.0.0.1", stub.port), timeout=TIMEOUT) as sock:
        sock.sendall(b"GET /api/wake/\xb2 HTTP/1.1\r\n"
                     + f"Host: 127.0.0.1:{stub.port}\r\nCookie: {stub.cookie}\r\nConnection: close\r\n\r\n".encode())
        response = http.client.HTTPResponse(sock)
        response.begin()
        assert response.status == 404


def test_an_idle_map_sends_nothing_to_an_up_to_date_stream(live):
    snapshot = call(live.server, "GET", "/api/map", headers={"Cookie": live.cookie}).json()
    stream = open_stream(live.port, live.cookie, last_event_id=f"{snapshot['epoch']}:{snapshot['cursor']}")
    try:
        assert stream.block() == {"retry": ["1500"]}
        assert stream.first_bytes(1.5) == b""  # five engine polls (0.3 s each) with nothing new
    finally:
        stream.close()


def test_a_waiting_replay_engine_sleeps_between_polls(tmp_path):
    project = make_run(tmp_path / "proj")
    files = RunFiles.for_project(project)
    engine = Engine(files, replay=ReplayReader(files, speed=30.0, clock=FrozenClock()), poll_seconds=0.05)
    steps: list[int] = []
    real_step = engine.step

    def counted_step() -> bool:
        steps.append(1)
        return real_step()

    engine.step = counted_step
    engine.start()
    try:
        time.sleep(0.5)
    finally:
        engine.stop()
    # A 0.05 s poll allows about ten steps in half a second.
    assert len(steps) < 50, f"{len(steps)} engine steps in 0.5 s"


@pytest.mark.skipif(sys.platform != "darwin", reason=(
    "needs a reset socket whose recv() keeps failing (macOS); Linux reports EOF there, and the root cause is "
    "covered on every platform by test_the_stream_connection_closes_when_the_stream_lifetime_ends"))
def test_a_client_leaving_the_stream_prints_no_traceback(capsys):
    engine = StubEngine(wait_cap=0.05)
    with serving(engine) as server:
        cookie = open_session(server)
        stream = open_stream(server.port, cookie, last_event_id=f"{engine.epoch}:{engine.cursor}")
        assert stream.block() == {"retry": ["1500"]}
        stream.close()  # the tab goes away
        errors = ""
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and "Traceback" not in errors:
            engine.push(["row", {"id": "after-close"}])
            time.sleep(0.1)
            errors += capsys.readouterr().err
    assert "Traceback" not in errors, errors
