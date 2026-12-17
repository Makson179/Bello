"""Download details of the pinned Bello Codex helper archives beyond their NativeBundle pins.

native_codex_install.BUNDLES and ASYNC_BUNDLES pin each archive by URL, archive
SHA-256 and selection-manifest SHA-256; Bello's release tooling reads and
rewrites exactly those three fields there. This table, keyed by the archive
SHA-256, adds:

- ``size``: the archive's exact byte count. A different Content-Length or a
  longer stream ends the download at once.
- ``gzip``: for a .tar.xz archive, the published .tar.gz whose inner tar stream
  is byte-identical (same files, same manifest). It is downloaded only where
  this Python has no lzma module, or after the .tar.xz download fails; it must
  match its own pinned size and SHA-256 and is unpacked and verified file by
  file like any helper archive, into the directory of the pinned .tar.xz.
"""

from __future__ import annotations

from dataclasses import dataclass
import importlib.util


@dataclass(frozen=True)
class ArchiveFile:
    url: str
    size: int
    sha256: str


@dataclass(frozen=True)
class ArchiveDetails:
    size: int
    gzip: ArchiveFile | None = None


_GZ_RELEASE = "https://github.com/Makson179/Bello/releases/download/native-codex-0.177.4-20261217/"

# Release native-codex-0.177.4-20261217-xz recompresses native-codex-0.177.4-20261217
# with xz: each .tar.xz decompresses to exactly the inner tar of the .tar.gz below.
ARCHIVES: dict[str, ArchiveDetails] = {
    # x86_64-unknown-linux-gnu (inner tar 68b403a2...)
    "187cc54cfcd175444594b9efa0bfebad2a391ad8c9ba07f2246a5ff6cb22931d": ArchiveDetails(
        size=106_971_756,
        gzip=ArchiveFile(_GZ_RELEASE + "bello-native-codex-0.177.4-x86_64-unknown-linux-gnu.tar.gz",
                         189_977_522, "95501b0f4c7735861b6c86e97c8edd2ed593cddb0a586a3d20a71e02ada3848c"),
    ),
    # aarch64-apple-darwin (inner tar 1a2eacb7...)
    "64a2f8031580fe0c0dc78d7171e0116c63a72af5e4971106fe52e2c621ac5142": ArchiveDetails(
        size=90_160_220,
        gzip=ArchiveFile(_GZ_RELEASE + "bello-native-codex-0.177.4-aarch64-apple-darwin.tar.gz",
                         169_111_476, "a43d0ac6b9faa1878bb2f3297e13064382b1d208f74b0c654fff54539d860b9e"),
    ),
    # x86_64-pc-windows-msvc (inner tar 9eb285a4...)
    "530a54abb3b903a03497bae59296ec5e2530377757efe87bde5c564c6d80bc39": ArchiveDetails(
        size=102_918_620,
        gzip=ArchiveFile(_GZ_RELEASE + "bello-native-codex-0.177.4-x86_64-pc-windows-msvc.tar.gz",
                         177_013_713, "0c6d3ecefa88fe03a0aa73067c6d4c178a2177d72532be3d6a0fe66759873055"),
    ),
}


def first_download(url: str, archive_sha256: str) -> tuple[int, str] | None:
    """(bytes, file type) a fresh install of this pinned archive downloads first; None when not known here.

    The pinned .tar.xz, or its same-content .tar.gz where this Python has no lzma module (as the
    installer decides); the installer says so if it has to fall back after a failed download.
    """
    details = ARCHIVES.get(archive_sha256)
    if details is None:
        return None
    if details.gzip is not None and not _lzma_available():
        return details.gzip.size, ".tar.gz"
    return details.size, ".tar.xz" if url.endswith(".tar.xz") else ".tar.gz"


def _lzma_available() -> bool:
    return importlib.util.find_spec("lzma") is not None


def pinned_helper_download() -> tuple[int, str] | None:
    """What a fresh install of this platform's pinned Codex helper downloads first; None when not known."""
    from supervisor.runtime.native_codex_install import ASYNC_BUNDLES, BUNDLES, _platform_key

    key = _platform_key()
    bundle = ASYNC_BUNDLES.get(key) or BUNDLES.get(key)
    return None if bundle is None else first_download(bundle.url, bundle.archive_sha256)


def megabytes(size: int) -> str:
    return f"{round(size / 1_000_000)} MB"
