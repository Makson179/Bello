"""The managed Claude Code CLI comes from its smallest pinned source, always as the same executable.

Offline: fixture bytes stand in for the CLI, and ``urlopen`` serves made-up
archives by URL. Nothing is executed and no request leaves the process.
"""

from __future__ import annotations

from dataclasses import replace
import hashlib
import io
import ssl
import tarfile
import urllib.error

import pytest

from supervisor.https import CertificateError
from supervisor.runtime import claude_cli

PAYLOAD = b"official managed Claude CLI fixture, not executable code\n" * 64
VERSION, PLATFORM, BINARY = "9.9.9", "linux-x64", "claude"
RAW_URL = f"https://downloads.claude.ai/claude-code-releases/{VERSION}/{PLATFORM}/{BINARY}"
ZSTD_URL = f"{RAW_URL}.zst"
NPM_URL = (f"https://registry.npmjs.org/@anthropic-ai/claude-code-{PLATFORM}/-/"
           f"claude-code-{PLATFORM}-{VERSION}.tgz")

# The 2.1.347 sources, checked 2026-12-17: each archive unpacks to exactly the pinned executable.
PINNED_SOURCES = {
    "darwin-arm64": ((115_292_218, "c4ec190a8a0307c0c5424f43b307c87c73b557823bfc115c98791170ca160fa1"),
                     (153_496_396, "4924c4953c24585622a43c3c6d006771ab4f1da42fbb8c51dc3d4aee3a25af12")),
    "darwin-x64": ((119_686_965, "1d1d78bc9aeb73894ff3b5bdad62881d50e134db4ccc09a72b446fecad036ee7"),
                   (152_616_565, "0e71b83411e003eccfa00f7123159464ae5140cba23d03316af541f34c97d2b0")),
    "linux-arm64": ((124_392_335, "a7792592f3c407095f8cc9688b03d409557550914275e3634b29977086727a4a"),
                    (163_155_359, "33260fe1dac7dbb5d3263058a1a24c0220e80af321f7b49853a55d1bb3b57d8a")),
    "linux-x64": ((125_582_780, "48a3a2dc5d2e38468a07bbde2590b043c185aa99a8168c808eb84373208d533e"),
                  (158_973_891, "bda2246c5f3cac5305da0163f5dd22f04e8dcff23d02c27c151a18e218affa4d")),
    "win32-x64": ((127_577_164, "e269f208bade5db17d0f6aa5d4e48db6b1ebba296c8a83904975c56f81911af2"),
                  (161_215_281, "ceb1dae4ce5bd89cc31519cac15fba40e8e328d7d995628f7c1fdfcd50cc5351")),
}


def _npm_package(entries=None) -> bytes:
    """A gzip tarball shaped like Anthropic's npm platform package."""
    if entries is None:
        entries = [(f"package/{BINARY}", PAYLOAD), ("package/package.json", b"{}\n"),
                   ("package/README.md", b"made-up readme\n")]
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as package:
        for entry in entries:
            if isinstance(entry, tarfile.TarInfo):
                package.addfile(entry)
                continue
            name, data = entry
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755
            package.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _zstd_copy(data: bytes = PAYLOAD) -> bytes:
    module = claude_cli._zstd()
    if module is None:
        pytest.skip("this Python has no zstd decoder (stdlib from 3.14)")
    return module.compress(data)


def _pin(url: str, data: bytes) -> claude_cli.PinnedArchive:
    return claude_cli.PinnedArchive(url=url, size=len(data), sha256=hashlib.sha256(data).hexdigest())


def _release(*, npm: bytes | None = None, zstd: bytes | None = None) -> claude_cli.OfficialCliRelease:
    return claude_cli.OfficialCliRelease(
        cli_version=VERSION, sdk_version="0.0.1", platform=PLATFORM, binary=BINARY, size=len(PAYLOAD),
        sha256=hashlib.sha256(PAYLOAD).hexdigest(), sdk_bundled_cli_version="9.9.8",
        zstd=None if zstd is None else _pin(ZSTD_URL, zstd), npm=None if npm is None else _pin(NPM_URL, npm),
    )


class Response(io.BytesIO):
    def __init__(self, body: bytes, url: str):
        super().__init__(body)
        self._url = url
        self.headers = {"Content-Length": str(len(body))}

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()


@pytest.fixture
def network(tmp_path, monkeypatch):
    """Serve made-up bodies (or raise made-up errors) by URL and record every request."""
    monkeypatch.setenv("BELLO_RUNTIME_DIR", str(tmp_path / "runtime"))
    served: dict[str, bytes | BaseException] = {}
    requests: list[str] = []

    def fake_urlopen(request, timeout):
        requests.append(request.full_url)
        body = served.get(request.full_url, urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None))
        if isinstance(body, BaseException):
            raise body
        return Response(body, request.full_url)

    monkeypatch.setattr(claude_cli, "urlopen", fake_urlopen)
    return served, requests


def _install(release):
    return claude_cli._install(release, claude_cli._download)


def _root(tmp_path):
    return tmp_path / "runtime" / "claude-code"


@pytest.mark.parametrize("key", list(claude_cli.MANAGED_RELEASES), ids="-".join)
def test_every_platform_pins_both_smaller_copies_of_the_same_build(key):
    release = claude_cli.MANAGED_RELEASES[key]
    zstd, npm = PINNED_SOURCES[release.platform]
    assert release.zstd == claude_cli.PinnedArchive(f"{release.url}.zst", *zstd)
    assert release.npm == claude_cli.PinnedArchive(
        f"https://registry.npmjs.org/@anthropic-ai/claude-code-{release.platform}/-/"
        f"claude-code-{release.platform}-{release.cli_version}.tgz", *npm)
    assert release.zstd.size < release.npm.size < release.size


def test_the_zstd_copy_on_anthropics_host_is_tried_first(network, tmp_path):
    served, requests = network
    zstd = _zstd_copy()
    served[ZSTD_URL] = zstd
    release = _release(npm=_npm_package(), zstd=zstd)
    installed = _install(release)
    assert installed.read_bytes() == PAYLOAD and requests == [ZSTD_URL]
    assert claude_cli.download_size(release) == len(zstd)
    assert sorted(path.name for path in installed.parent.iterdir()) == [BINARY]
    assert [path.name for path in _root(tmp_path).iterdir() if path.name.startswith(".download-")] == []


def test_without_a_zstd_decoder_the_npm_package_comes_first(network, monkeypatch):
    served, requests = network
    monkeypatch.setattr(claude_cli, "_zstd", lambda: None)
    package = _npm_package()
    served[NPM_URL] = package
    release = _release(npm=package, zstd=b"never fetched")
    assert _install(release).read_bytes() == PAYLOAD
    assert requests == [NPM_URL]
    assert claude_cli.download_size(release) == len(package)


@pytest.mark.parametrize("failure", [
    urllib.error.HTTPError(NPM_URL, 503, "Unavailable", {}, None),
    urllib.error.URLError("temporary failure in name resolution"),
    TimeoutError(),
], ids=["http-503", "unreachable", "timeout"])
def test_a_registry_failure_falls_back_to_the_binary_on_anthropics_host(network, monkeypatch, failure):
    served, requests = network
    monkeypatch.setattr(claude_cli, "_zstd", lambda: None)
    served[NPM_URL], served[RAW_URL] = failure, PAYLOAD
    assert _install(_release(npm=_npm_package())).read_bytes() == PAYLOAD
    assert requests == [NPM_URL, RAW_URL]


def test_every_source_is_tried_in_order_until_one_delivers_the_pinned_build(network):
    served, requests = network
    zstd = _zstd_copy()
    package = _npm_package()
    served[NPM_URL] = package[:-1] + bytes([package[-1] ^ 1])  # same size, other bytes
    served[RAW_URL] = PAYLOAD
    assert _install(_release(npm=package, zstd=zstd)).read_bytes() == PAYLOAD
    assert requests == [ZSTD_URL, NPM_URL, RAW_URL]


def test_a_fallback_says_which_download_replaced_the_announced_one(network, capsys):
    served, requests = network
    zstd = _zstd_copy()
    package = _npm_package()
    served[NPM_URL] = package  # the zstd copy answers 404
    assert _install(_release(npm=package, zstd=zstd)).read_bytes() == PAYLOAD
    assert requests == [ZSTD_URL, NPM_URL]
    note = capsys.readouterr().err
    assert ("Claude Code CLI download: downloads.claude.ai (zstd): HTTP 404; trying registry.npmjs.org "
            f"(~{len(package) // 1_000_000} MB) instead.") in note


def test_the_first_download_is_named_by_its_source(monkeypatch):
    release = claude_cli.MANAGED_RELEASES[("Darwin", "arm64")]
    if claude_cli._zstd() is not None:
        assert claude_cli.download_source(release) == "Anthropic's zstd copy"
    monkeypatch.setattr(claude_cli, "_zstd", lambda: None)
    assert claude_cli.download_source(release) == "Anthropic's npm package"
    assert claude_cli.download_size(release) == release.npm.size
    assert claude_cli.download_source(replace(release, npm=None)) == "the official binary from downloads.claude.ai"


def test_an_archive_with_another_digest_is_never_opened(network, monkeypatch):
    served, requests = network
    monkeypatch.setattr(claude_cli, "_zstd", lambda: None)
    monkeypatch.setattr(claude_cli, "_unpack_npm", lambda *_: pytest.fail("unverified archive opened"))
    package = _npm_package()
    served[NPM_URL], served[RAW_URL] = _npm_package([(f"package/{BINARY}", b"x" * len(PAYLOAD))]), PAYLOAD
    assert _install(_release(npm=package)).read_bytes() == PAYLOAD
    assert requests == [NPM_URL, RAW_URL]


def test_a_pinned_archive_must_still_unpack_to_the_pinned_executable(network, monkeypatch):
    served, _ = network
    monkeypatch.setattr(claude_cli, "_zstd", lambda: None)
    other = _npm_package([(f"package/{BINARY}", PAYLOAD[:-1] + b"?")])  # archive pin matches, binary does not
    served[NPM_URL] = other
    with pytest.raises(claude_cli.ClaudeCliError) as caught:
        _install(_release(npm=other))
    assert caught.value.kind == "download"
    assert "registry.npmjs.org: the unpacked executable checksum does not match" in str(caught.value)
    assert "downloads.claude.ai: HTTP 404" in str(caught.value)


def test_a_zstd_copy_of_other_bytes_falls_back_to_npm(network):
    served, requests = network
    zstd = _zstd_copy(PAYLOAD[:-1] + b"?")
    served[ZSTD_URL], served[NPM_URL] = zstd, _npm_package()
    assert _install(_release(npm=_npm_package(), zstd=zstd)).read_bytes() == PAYLOAD
    assert requests == [ZSTD_URL, NPM_URL]


def _entry(name, kind=tarfile.REGTYPE, linkname="", data=b""):
    info = tarfile.TarInfo(name)
    info.type, info.linkname, info.size = kind, linkname, len(data)
    return info if not data else (name, data)


UNSAFE = {
    "symlink-as-executable": [_entry(f"package/{BINARY}", tarfile.SYMTYPE, "/etc/passwd")],
    "hardlink-as-executable": [("package/README.md", b"x"), _entry(f"package/{BINARY}", tarfile.LNKTYPE,
                                                                    "package/README.md")],
    "path-traversal": [("package/../../escape", b"planted"), (f"package/{BINARY}", PAYLOAD)],
    "absolute-path": [("/tmp/escape", b"planted"), (f"package/{BINARY}", PAYLOAD)],
    "directory-entry": [_entry("package/", tarfile.DIRTYPE), (f"package/{BINARY}", PAYLOAD)],
    "fifo": [_entry("package/pipe", tarfile.FIFOTYPE), (f"package/{BINARY}", PAYLOAD)],
    "two-executables": [(f"package/{BINARY}", PAYLOAD), (f"package/{BINARY}", PAYLOAD)],
    "no-executable": [("package/package.json", b"{}")],
    "wrong-size-executable": [(f"package/{BINARY}", PAYLOAD + b"!")],
}


@pytest.mark.parametrize("entries", UNSAFE.values(), ids=UNSAFE.keys())
def test_unsafe_npm_packages_are_refused_and_write_nothing_outside_staging(network, monkeypatch, tmp_path, entries):
    served, requests = network
    monkeypatch.setattr(claude_cli, "_zstd", lambda: None)
    package = _npm_package(entries)
    served[NPM_URL] = package  # pinned exactly, so only the entry checks can refuse it
    with pytest.raises(claude_cli.ClaudeCliError) as caught:
        _install(_release(npm=package))
    message = str(caught.value)
    assert caught.value.kind == "download" and requests == [NPM_URL, RAW_URL]
    assert ("unexpected entry" in message or "exactly one executable" in message
            or "does not contain the pinned executable" in message)
    assert not any(path.name in {"escape", "pipe"} for path in tmp_path.rglob("*"))
    assert [path.name for path in _root(tmp_path).iterdir()] == [f".{_release().sha256}.lock"]


def test_all_sources_failing_installs_nothing_and_names_each_failure(network, tmp_path):
    served, requests = network
    zstd = _zstd_copy()
    served[ZSTD_URL] = urllib.error.HTTPError(ZSTD_URL, 404, "Not Found", {}, None)
    served[NPM_URL] = urllib.error.URLError("temporary failure in name resolution")
    served[RAW_URL] = TimeoutError()
    with pytest.raises(claude_cli.ClaudeCliError) as caught:
        _install(_release(npm=_npm_package(), zstd=zstd))
    message = str(caught.value)
    assert caught.value.kind == "download" and requests == [ZSTD_URL, NPM_URL, RAW_URL]
    assert "downloads.claude.ai (zstd): HTTP 404" in message
    assert "registry.npmjs.org: unreachable (temporary failure in name resolution" in message
    assert "downloads.claude.ai: timed out" in message and "no other executable is used" in message
    assert [path.name for path in _root(tmp_path).iterdir()] == [f".{_release().sha256}.lock"]


def test_a_certificate_failure_is_named_with_its_fix_not_as_an_unavailable_service(network, monkeypatch, tmp_path):
    served, requests = network
    monkeypatch.setattr(claude_cli, "_zstd", lambda: None)
    for url, host in ((NPM_URL, "registry.npmjs.org"), (RAW_URL, "downloads.claude.ai")):
        failure = ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")
        failure.verify_message = "unable to get local issuer certificate"
        served[url] = CertificateError(host, failure)
    with pytest.raises(claude_cli.ClaudeCliError) as caught:
        _install(_release(npm=_npm_package()))
    message = str(caught.value)
    assert caught.value.kind == "download" and requests == [NPM_URL, RAW_URL]
    assert ("(registry.npmjs.org: certificate verification failed (unable to get local issuer certificate); "
            "downloads.claude.ai: certificate verification failed (unable to get local issuer certificate)). "
            'This is a certificate problem: run "Install Certificates.command" for a python.org Python') in message
    assert "SSL_CERT_FILE" in message and message.endswith("Nothing was installed; no other executable is used instead")
    assert "region" not in message and "unreachable" not in message
    assert [path.name for path in _root(tmp_path).iterdir()] == [f".{_release().sha256}.lock"]


def test_an_unreachable_source_keeps_its_own_message(network, monkeypatch):
    served, _ = network
    monkeypatch.setattr(claude_cli, "_zstd", lambda: None)
    served[RAW_URL] = urllib.error.URLError("temporary failure in name resolution")
    with pytest.raises(claude_cli.ClaudeCliError) as caught:
        _install(_release())
    message = str(caught.value)
    assert ("downloads.claude.ai: unreachable (temporary failure in name resolution; "
            "the service can be unavailable in some regions)") in message
    assert "certificate" not in message


@pytest.mark.parametrize("field,url", [
    ("npm", "https://registry.npmjs.org/@anthropic-ai/claude-code-win32-x64/-/claude-code-win32-x64-9.9.9.tgz"),
    ("npm", "https://registry.example.test/@anthropic-ai/claude-code-linux-x64/-/claude-code-linux-x64-9.9.9.tgz"),
    ("zstd", "https://downloads.claude.ai/claude-code-releases/9.9.8/linux-x64/claude.zst"),
    ("zstd", "http://downloads.claude.ai/claude-code-releases/9.9.9/linux-x64/claude.zst"),
], ids=["other-platform-package", "other-registry", "other-version", "plain-http"])
def test_sources_must_name_the_pinned_build_before_any_request(network, field, url):
    _, requests = network
    release = _release(npm=_npm_package(), zstd=b"z")
    pins = {"npm": release.npm, "zstd": release.zstd}
    pins[field] = claude_cli.PinnedArchive(url, pins[field].size, pins[field].sha256)
    with pytest.raises(claude_cli.ClaudeCliError, match="official release host or npm package"):
        _install(replace(release, **pins))
    assert requests == []


def test_the_prepare_message_names_the_actual_download(monkeypatch):
    from supervisor.main import _prepare_claude_cli_message

    release = claude_cli.MANAGED_RELEASES[("Linux", "x86_64")]
    monkeypatch.setattr(claude_cli, "managed_release", lambda: release)
    message = _prepare_claude_cli_message()
    assert f"~{claude_cli.download_size(release) // 1_000_000} MB" in message
    assert "from Anthropic" in message and "~313 MB" not in message


# Where each managed platform's Python reports itself in dependency markers.
MARKER_PLATFORMS = {("Darwin", "arm64"): ("darwin", "arm64"), ("Darwin", "x86_64"): ("darwin", "x86_64"),
                    ("Linux", "arm64"): ("linux", "aarch64"), ("Linux", "x86_64"): ("linux", "x86_64"),
                    ("Windows", "x86_64"): ("win32", "AMD64")}


def _zstd_backport_selected(sys_platform, machine, python, implementation="CPython"):
    from pathlib import Path
    import tomllib

    from packaging.markers import default_environment
    from packaging.requirements import Requirement

    project = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8"))
    found = [Requirement(raw) for raw in project["project"]["dependencies"] if Requirement(raw).name == "backports.zstd"]
    assert len(found) == 1 and str(found[0].specifier) == ">=1.9"
    environment = {**default_environment(), "sys_platform": sys_platform, "platform_machine": machine,
                   "python_version": python, "python_full_version": f"{python}.0",
                   "platform_python_implementation": implementation}
    return found[0].marker.evaluate(environment)


@pytest.mark.parametrize("python", ["3.11", "3.12", "3.13"])
def test_older_pythons_get_the_zstd_decoder_on_every_managed_platform(python):
    # backports.zstd 1.9.0 publishes CPython 3.11-3.13 wheels for each of these: nothing is compiled.
    assert set(MARKER_PLATFORMS) == set(claude_cli.MANAGED_RELEASES)
    for sys_platform, machine in MARKER_PLATFORMS.values():
        assert _zstd_backport_selected(sys_platform, machine, python)


@pytest.mark.parametrize(("sys_platform", "machine", "python", "implementation"), [
    ("darwin", "arm64", "3.14", "CPython"),  # the standard library has compression.zstd
    ("linux", "x86_64", "3.15", "CPython"),
    ("linux", "armv7l", "3.13", "CPython"),  # no managed build there, and no wheel
    ("linux", "ppc64le", "3.12", "CPython"),
    ("win32", "ARM64", "3.13", "CPython"),
    ("freebsd14", "amd64", "3.12", "CPython"),
    ("linux", "x86_64", "3.11", "PyPy"),  # musl's PyPy has no wheel; a marker cannot tell musl from glibc
])
def test_the_zstd_decoder_is_never_installed_where_it_is_unused_or_would_be_compiled(
        sys_platform, machine, python, implementation):
    assert not _zstd_backport_selected(sys_platform, machine, python, implementation)
