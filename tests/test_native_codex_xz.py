"""The Codex helper downloads as .tar.xz and installs exactly like the same files as .tar.gz.

Offline: made-up helper files, archives built here, ``urlopen`` replaced.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import lzma
import ssl
import tarfile
from urllib.error import HTTPError, URLError

import pytest

from scripts import release_native_codex_candidate as release_tooling
from supervisor.https import CertificateError
from supervisor.runtime import native_codex_archives as archives
from supervisor.runtime import native_codex_install as install

XZ_URL = "https://github.com/Makson179/Bello/releases/download/test-xz/bello-native-codex-test.tar.xz"
GZ_URL = "https://github.com/Makson179/Bello/releases/download/test/bello-native-codex-test.tar.gz"
GZ_PINS = {  # the published native-codex-0.177.4-20261217 archives, unchanged
    ("Linux", "x86_64"): ("x86_64-unknown-linux-gnu", 189_977_522,
                          "95501b0f4c7735861b6c86e97c8edd2ed593cddb0a586a3d20a71e02ada3848c"),
    ("Darwin", "arm64"): ("aarch64-apple-darwin", 169_111_476,
                          "a43d0ac6b9faa1878bb2f3297e13064382b1d208f74b0c654fff54539d860b9e"),
    ("Windows", "x86_64"): ("x86_64-pc-windows-msvc", 177_013_713,
                            "0c6d3ecefa88fe03a0aa73067c6d4c178a2177d72532be3d6a0fe66759873055"),
}


def _tar(entries) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as stream:
        for name, value in entries.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(value)
            stream.addfile(entry, io.BytesIO(value))
    return buffer.getvalue()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Response(io.BytesIO):
    def __init__(self, body: bytes, url: str, length: int | None):
        super().__init__(body)
        self._url = url
        self.headers = {} if length is None else {"Content-Length": str(length)}

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()


@pytest.fixture
def helper(tmp_path, monkeypatch):
    """A pinned .tar.xz helper whose same-content .tar.gz twin is the fallback."""
    monkeypatch.delenv("BELLO_CODEX_BINARY", raising=False)
    monkeypatch.delenv("BELLO_CODEX_SELECTION_MANIFEST", raising=False)
    monkeypatch.setenv("BELLO_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(install.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(install.platform, "machine", lambda: "arm64")
    contents = {name: f"made-up {name}".encode() for name in sorted(install._FILES)
                if name != "selection-manifest.json"}
    files = {name: _sha(value) for name, value in contents.items()}
    contents["selection-manifest.json"] = json.dumps({
        "binary_sha256": files["bin/codex"], "files": files, "feature": "bello_native_selection",
        "protocol": 1, "version": "0.0.0", "transport_timeout_seconds": 315,
    }).encode()
    inner = _tar(contents)
    xz, gz = lzma.compress(inner, preset=6), gzip.compress(inner)
    bundle = install.NativeBundle(XZ_URL, _sha(xz), _sha(contents["selection-manifest.json"]))
    monkeypatch.setattr(install, "BUNDLES", {("Darwin", "arm64"): bundle})
    monkeypatch.setattr(install, "ASYNC_BUNDLES", {("Darwin", "arm64"): bundle})
    monkeypatch.setattr(install, "ARCHIVES", {bundle.archive_sha256: archives.ArchiveDetails(
        len(xz), archives.ArchiveFile(GZ_URL, len(gz), _sha(gz)))})
    served: dict[str, object] = {XZ_URL: xz, GZ_URL: gz}
    requests: list[str] = []

    def fake_urlopen(request, *, timeout):
        requests.append(request.full_url)
        body = served[request.full_url]
        if isinstance(body, BaseException):
            raise body
        if isinstance(body, tuple):  # (bytes, declared length)
            return Response(body[0], request.full_url, body[1])
        return Response(body, request.full_url, len(body))

    monkeypatch.setattr(install, "urlopen", fake_urlopen)
    root = tmp_path / "runtime" / "native-codex"
    return bundle, contents, xz, gz, served, requests, root


def _installed(helper):
    bundle, contents, *_, root = helper
    command, manifest = install.ensure_native_selection()
    directory = root / bundle.archive_sha256
    assert command[0] == str(directory / "bin" / "codex") and manifest == directory / "selection-manifest.json"
    install._verify(directory, bundle)
    assert {name: (directory / name).read_bytes() for name in contents} == contents
    assert {path.name for path in root.iterdir()} == {
        bundle.archive_sha256, f".{bundle.archive_sha256}.lock", f".{bundle.archive_sha256}.last-used"}
    return directory


def test_the_xz_archive_installs_the_same_verified_layout(helper):
    *_, requests, _ = helper
    _installed(helper)
    assert requests == [XZ_URL]
    _installed(helper)  # a verified cache hit stays offline
    assert requests == [XZ_URL]


@pytest.mark.parametrize("failure", ["http-404", "unreachable", "other-bytes", "declared-size", "oversized"])
def test_a_failed_xz_download_falls_back_to_its_same_content_gz(helper, failure):
    _, _, xz, _, served, requests, _ = helper
    served[XZ_URL] = {
        "http-404": HTTPError(XZ_URL, 404, "Not Found", {}, None),
        "unreachable": URLError("temporary failure in name resolution"),
        "other-bytes": b"y" + xz[1:],
        "declared-size": (xz, len(xz) + 1),
        "oversized": (xz + b"trailing", None),
    }[failure]
    _installed(helper)
    assert requests == [XZ_URL, GZ_URL]


def test_a_fallback_says_which_download_replaced_the_announced_one(helper, capsys):
    _, _, _, gz, served, _, _ = helper
    served[XZ_URL] = HTTPError(XZ_URL, 404, "Not Found", {}, None)
    _installed(helper)
    note = capsys.readouterr().err
    assert "the .tar.xz download failed (HTTPError: HTTP Error 404: Not Found)" in note
    assert f"downloading the same files as .tar.gz (~{round(len(gz) / 1_000_000)} MB) instead." in note


def test_a_fresh_install_announces_the_size_of_what_it_downloads_first(monkeypatch):
    bundle = install.BUNDLES[("Darwin", "arm64")]
    assert archives.first_download(bundle.url, bundle.archive_sha256) == (90_160_220, ".tar.xz")
    monkeypatch.setattr(archives, "_lzma_available", lambda: False)
    assert archives.first_download(bundle.url, bundle.archive_sha256) == (169_111_476, ".tar.gz")
    assert archives.first_download(bundle.url, "0" * 64) is None
    assert archives.megabytes(90_160_220) == "90 MB"


def test_the_helpers_prepare_message_names_its_download(monkeypatch, capsys):
    from supervisor.main import _prepare_codex_helpers
    monkeypatch.setattr(install, "_platform_key", lambda: ("Darwin", "arm64"))
    monkeypatch.setattr(install, "install_pinned_helpers", lambda: ["/made-up/codex"])
    assert _prepare_codex_helpers() == ["/made-up/codex"]
    assert capsys.readouterr().out == (
        "Preparing Bello's pinned Codex helper (downloaded once if needed, ~90 MB as .tar.xz)... ready.\n")


def test_a_python_without_lzma_downloads_only_the_gz(helper, monkeypatch):
    *_, requests, _ = helper
    monkeypatch.setattr(install, "_HAS_LZMA", False)
    _installed(helper)
    assert requests == [GZ_URL]


def test_when_both_archives_fail_nothing_is_installed(helper):
    bundle, *_, served, requests, root = helper
    served[XZ_URL] = HTTPError(XZ_URL, 404, "Not Found", {}, None)
    served[GZ_URL] = b"not the pinned archive"
    with pytest.raises(ValueError, match="Native Codex download does not have the pinned size"):
        install.ensure_native_selection()
    assert requests == [XZ_URL, GZ_URL]
    assert [path.name for path in root.iterdir()] == [f".{bundle.archive_sha256}.lock"]


def test_a_certificate_failure_is_reported_as_a_certificate_problem_with_its_fix(helper):
    from click import ClickException
    from supervisor.main import _install_codex_helper

    bundle, *_, served, requests, root = helper
    for url in (XZ_URL, GZ_URL):
        failure = ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")
        failure.verify_message = "unable to get local issuer certificate"
        served[url] = CertificateError("github.com", failure)
    with pytest.raises(ClickException) as caught:  # bello runtime install codex
        _install_codex_helper()
    message = caught.value.message
    assert message.startswith("certificate problem: the HTTPS certificate of github.com could not be verified "
                              '(unable to get local issuer certificate); to fix it, run "Install Certificates.command"')
    assert "SSL_CERT_FILE" in message and "region" not in message
    assert requests == [XZ_URL, GZ_URL]
    assert [path.name for path in root.iterdir()] == [f".{bundle.archive_sha256}.lock"]


def test_the_decompressor_comes_from_the_archive_header(tmp_path, monkeypatch):
    inner = _tar({"LICENSE": b"made-up"})
    cases = {"a.tar.xz": (gzip.compress(inner), "r:gz"), "b.tar.gz": (lzma.compress(inner), "r:xz")}
    for name, (data, mode) in cases.items():
        (tmp_path / name).write_bytes(data)
        assert install._tar_mode(tmp_path / name) == mode
    for name, data in {"plain.tar": inner, "empty": b"", "bzip2": b"BZh91AY&SY"}.items():
        (tmp_path / name).write_bytes(data)
        with pytest.raises(ValueError, match="neither .tar.gz nor .tar.xz"):
            install._tar_mode(tmp_path / name)
    monkeypatch.setattr(install, "_HAS_LZMA", False)
    with pytest.raises(ValueError, match="no lzma module"):
        install._tar_mode(tmp_path / "b.tar.gz")


@pytest.mark.parametrize("entry_name,kind", [
    ("../escape", tarfile.REGTYPE), ("/escape", tarfile.REGTYPE),
    ("bin/codex", tarfile.SYMTYPE), ("bin/codex", tarfile.LNKTYPE),
    ("bin/codex", tarfile.FIFOTYPE), ("unexpected", tarfile.REGTYPE),
])
def test_xz_archives_get_the_same_entry_checks(tmp_path, entry_name, kind):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as stream:
        entry = tarfile.TarInfo(entry_name)
        entry.type, entry.linkname = kind, "../../escape"
        stream.addfile(entry)
    archive = tmp_path / "unsafe.tar.xz"
    archive.write_bytes(lzma.compress(buffer.getvalue()))
    destination = tmp_path / "unpacked"
    destination.mkdir(mode=0o700)
    with pytest.raises(ValueError, match="Unexpected entry"):
        install._unpack(archive, destination)
    assert not (tmp_path / "escape").exists()


@pytest.mark.parametrize("key", list(GZ_PINS), ids="-".join)
def test_every_pinned_xz_helper_has_its_size_and_published_gz_twin(key):
    rust, gz_size, gz_sha = GZ_PINS[key]
    bundle = install.BUNDLES[key]
    assert install.ASYNC_BUNDLES[key] == bundle
    assert bundle.url == ("https://github.com/Makson179/Bello/releases/download/native-codex-0.177.4-20261217-xz/"
                          f"bello-native-codex-0.177.4-{rust}.tar.xz")
    details = install.ARCHIVES[bundle.archive_sha256]
    assert details.gzip == archives.ArchiveFile(
        "https://github.com/Makson179/Bello/releases/download/native-codex-0.177.4-20261217/"
        f"bello-native-codex-0.177.4-{rust}.tar.gz", gz_size, gz_sha)
    assert 0 < details.size < 0.6 * gz_size


def test_release_tooling_still_reads_three_literal_pin_fields():
    # Sizes and fallbacks live outside BUNDLES, so the masked installer hash
    # the release scripts record stays independent of pin values.
    assert len(release_tooling.installer_implementation()) == 64


def test_a_run_says_when_its_first_codex_start_downloads_the_helper(tmp_path, monkeypatch):
    from supervisor.project_config import DEFAULT_MODEL
    from supervisor.runtime.client import RuntimeClient
    monkeypatch.setenv("BELLO_RUNTIME_DIR", str(tmp_path / "runtime"))
    for name in ("BELLO_CODEX_BINARY", "BELLO_CODEX_SELECTION_MANIFEST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(install, "_platform_key", lambda: ("Darwin", "arm64"))
    client = RuntimeClient(cwd=tmp_path, state_dir=tmp_path / "state")
    client.configure_run(runtime_enabled=True, async_tools=True)
    client.required_models = (DEFAULT_MODEL,)
    assert client.codex_helper_download() == (
        "preparing Bello's pinned Codex helper (one-time verified download of ~90 MB as .tar.xz)")
    client.required_models = ("claude-code/claude-haiku-5-5",)
    assert client.codex_helper_download() is None  # no Codex role
    client.required_models = (DEFAULT_MODEL,)
    monkeypatch.setenv("BELLO_CODEX_BINARY", "/made-up/codex")
    assert client.codex_helper_download() is None  # an explicit build replaces the helper
    monkeypatch.delenv("BELLO_CODEX_BINARY")
    (tmp_path / "runtime" / "native-codex" / install.ASYNC_BUNDLES[("Darwin", "arm64")].archive_sha256).mkdir(
        parents=True)
    assert client.codex_helper_download() is None  # installed already
