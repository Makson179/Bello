"""Access control for the local run-map server.

* A random token is created per launch and handed to the browser in the URL
  fragment (``/#t=<token>``). Fragments never reach the server's request line,
  logs or ``Referer`` headers.
* The page posts the token to ``POST /api/session`` and receives an
  ``HttpOnly; SameSite=Strict`` session cookie, which ``EventSource`` sends too.
* Every request must carry a ``Host`` header naming this server's loopback
  address and port, which defeats DNS rebinding.
* Requests that change something (session creation, replay controls) also need
  a same-origin ``Origin`` header and an ``X-Bello-CSRF`` header.
* Responses are never cached and carry a strict Content Security Policy.
"""
from __future__ import annotations

import hmac
import secrets
import threading

# Cookies are shared by every port on 127.0.0.1, so each map names its cookie
# after its port: two maps open at once keep their own sessions.
COOKIE_NAME = "bello_map_session"
CSRF_HEADER = "X-Bello-CSRF"
MAX_SESSIONS = 64

CONTENT_SECURITY_POLICY = (
    "default-src 'none'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "frame-ancestors 'none'"
)

SECURITY_HEADERS = (
    ("Cache-Control", "no-store"),
    ("Pragma", "no-cache"),
    ("Content-Security-Policy", CONTENT_SECURITY_POLICY),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("X-Frame-Options", "DENY"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
    ("Cross-Origin-Resource-Policy", "same-origin"),
    ("Permissions-Policy", "camera=(), microphone=(), geolocation=()"),
)


class AccessControl:
    """Token, session and header checks for one server launch."""

    def __init__(self, port: int, *, token: str | None = None):
        self.port = int(port)
        self.cookie_name = cookie_name(self.port)
        self.token = token or secrets.token_urlsafe(32)
        self._sessions: dict[str, None] = {}
        self._lock = threading.Lock()

    # Hosts the browser may use to reach this server.
    def allowed_hosts(self) -> frozenset[str]:
        return frozenset({f"127.0.0.1:{self.port}", f"localhost:{self.port}", f"[::1]:{self.port}"})

    def allowed_origins(self) -> frozenset[str]:
        return frozenset(f"http://{host}" for host in self.allowed_hosts())

    def host_ok(self, host: str | None) -> bool:
        return bool(host) and host.strip().lower() in self.allowed_hosts()

    def origin_ok(self, origin: str | None) -> bool:
        return bool(origin) and origin.strip().lower() in self.allowed_origins()

    def token_ok(self, candidate: str | None) -> bool:
        if not isinstance(candidate, str) or not candidate:
            return False
        return hmac.compare_digest(candidate.encode("utf-8"), self.token.encode("utf-8"))

    def new_session(self) -> str:
        session = secrets.token_urlsafe(32)
        with self._lock:
            self._sessions[session] = None
            while len(self._sessions) > MAX_SESSIONS:
                self._sessions.pop(next(iter(self._sessions)))
        return session

    def session_ok(self, cookie_header: str | None) -> bool:
        session = session_from_cookie(cookie_header, self.cookie_name)
        if not session:
            return False
        with self._lock:
            known = list(self._sessions)
        return any(hmac.compare_digest(session.encode("utf-8"), value.encode("utf-8")) for value in known)

    def mutation_ok(self, headers) -> bool:
        return self.origin_ok(headers.get("Origin")) and headers.get(CSRF_HEADER) == "1"

    def cookie_header(self, session: str) -> str:
        return f"{self.cookie_name}={session}; HttpOnly; SameSite=Strict; Path=/"

    def launch_url(self, host: str = "127.0.0.1") -> str:
        return f"http://{host}:{self.port}/#t={self.token}"


def cookie_name(port: int) -> str:
    return f"{COOKIE_NAME}_{int(port)}"


def session_from_cookie(cookie_header: str | None, name: str = COOKIE_NAME) -> str | None:
    """The value of cookie ``name``; other cookies, well-formed or not, are ignored.

    ``http.cookies.SimpleCookie`` drops the whole header when any other cookie
    of 127.0.0.1 holds a space or JSON, so the header is split by hand.
    """

    if not cookie_header:
        return None
    for part in cookie_header.split(";"):
        key, sep, value = part.strip().partition("=")
        if sep and key.strip() == name:
            value = value.strip()
            return value or None
    return None
