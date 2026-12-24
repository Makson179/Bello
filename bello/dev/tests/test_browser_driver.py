"""The page-test browser driver starts Chromium where CI runs it, and says so when it cannot."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests.support import browser as driver
from tests.support.browser import Browser, BrowserUnavailable, launch_args

ROOT = Path(__file__).resolve().parents[2]
posix_only = pytest.mark.skipif(os.name != "posix", reason="the stand-in browser is a shell script")


@pytest.mark.parametrize(("platform", "euid", "expected"), [
    ("linux", 0, ["--no-sandbox", "--disable-dev-shm-usage"]),
    ("linux", 1000, ["--disable-dev-shm-usage"]),
    ("darwin", 0, []),
    ("darwin", 501, []),
])
def test_chromium_runs_without_its_sandbox_only_as_root_on_linux(monkeypatch: pytest.MonkeyPatch, platform: str, euid: int,
                                                                 expected: list[str]) -> None:
    monkeypatch.setattr(driver.sys, "platform", platform)
    monkeypatch.setattr(driver.os, "geteuid", lambda: euid, raising=False)
    args = launch_args("chrome", "/tmp/profile", 800, 600)
    assert [arg for arg in args if arg in ("--no-sandbox", "--disable-dev-shm-usage")] == expected
    assert args[0] == "chrome" and args[-1] == "about:blank"
    assert "--headless=new" in args and "--user-data-dir=/tmp/profile" in args and "--window-size=800,600" in args


def _stand_in(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "chrome"
    script.write_text("#!/bin/sh\n" + body)
    script.chmod(0o755)
    return script


@posix_only
def test_a_browser_that_exits_at_once_is_unavailable_and_says_why(tmp_path: Path) -> None:
    script = _stand_in(tmp_path, 'echo "Running as root without --no-sandbox is not supported." >&2\nexit 1\n')
    with pytest.raises(BrowserUnavailable, match=r"exited with 1: .*without --no-sandbox is not supported"):
        with Browser(str(script), timeout=10):
            pass


@posix_only
def test_a_browser_that_cannot_be_run_is_unavailable(tmp_path: Path) -> None:
    script = tmp_path / "chrome"
    script.write_text("not a program\n")
    script.chmod(0o644)
    with pytest.raises(BrowserUnavailable, match="could not be run"):
        with Browser(str(script), timeout=10):
            pass


@posix_only
def test_as_root_on_linux_the_browser_is_started_without_its_sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = tmp_path / "args"
    script = _stand_in(tmp_path, f'printf "%s\\n" "$@" > "{seen}"\nexit 1\n')
    monkeypatch.setattr(driver.sys, "platform", "linux")
    monkeypatch.setattr(driver.os, "geteuid", lambda: 0, raising=False)
    with pytest.raises(BrowserUnavailable):
        with Browser(str(script), timeout=10):
            pass
    assert "--no-sandbox" in seen.read_text().splitlines()


@posix_only
def test_a_browser_that_dies_right_after_it_starts_is_unavailable(tmp_path: Path) -> None:
    # It lists its page, then exits before the driver connects to it.
    script = tmp_path / "chrome"
    script.write_text(f"""#!{sys.executable}
import http.server, json, pathlib, sys
profile = next(a.split("=", 1)[1] for a in sys.argv if a.startswith("--user-data-dir="))
class Targets(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps([{{"type": "page", "webSocketDebuggerUrl": "ws://127.0.0.1:9/devtools/page/1"}}]).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def log_message(self, *args):
        pass
server = http.server.HTTPServer(("127.0.0.1", 0), Targets)
pathlib.Path(profile, "DevToolsActivePort").write_text(f"{{server.server_port}}\\n/devtools/browser/1\\n")
server.handle_request()
print("[FATAL] crashed right after start", file=sys.stderr)
sys.exit(134)
""")
    script.chmod(0o755)
    with pytest.raises(BrowserUnavailable, match=r"exited with 134 right after it started: \[FATAL\] crashed right after start"):
        with Browser(str(script), timeout=10):
            pass


@posix_only
def test_a_browser_that_runs_but_never_opens_its_page_fails_instead_of_skipping(tmp_path: Path) -> None:
    script = _stand_in(tmp_path, "exec sleep 30\n")
    with pytest.raises(RuntimeError, match="did not open a page within 1 s") as raised:
        with Browser(str(script), timeout=10, start_timeout=1):
            pass
    assert not isinstance(raised.value, BrowserUnavailable)


@posix_only
def test_the_page_tests_skip_with_the_reason_when_the_browser_cannot_start(tmp_path: Path) -> None:
    script = _stand_in(tmp_path, 'echo "no usable display" >&2\nexit 1\n')
    # The outer run's options (PYTEST_ADDOPTS, coverage hooks) are not this run's.
    env = {key: value for key, value in os.environ.items() if not key.startswith(("PYTEST_", "COV_CORE_"))}
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-rs", "-o", "addopts=", "-p", "no:randomly", "-p", "no:cacheprovider",
         "dev/tests/test_ui_page.py", "-k", "harness"],
        cwd=ROOT, env={**env, "BELLO_TEST_CHROME": str(script)}, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    assert re.search(r"^1 skipped, \d+ deselected", result.stdout, re.M), result.stdout
    assert not re.search(r"^(ERROR|FAILED) ", result.stdout, re.M), result.stdout
    assert "could not start: the browser exited with 1: no usable display" in result.stdout, result.stdout
