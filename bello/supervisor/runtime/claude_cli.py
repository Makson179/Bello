"""The official Claude Code CLI used by Bello's ``claude-code`` subscription backend.

Bello accepts exactly two sources for this executable and nothing else: no PATH
lookup, checkout file, caller-supplied path, environment override, other CLI
version, or API route.

1. An explicitly pinned managed CLI/SDK pair on supported platforms. The
   managed CLI takes precedence over the SDK's bundled CLI, but the SDK's exact
   version and bundled-CLI metadata declaration must both match the pair.
2. Otherwise, the CLI bundled in the installed ``claude-agent-sdk`` wheel, or
   a same-build managed fallback where a release has no bundled executable.

Managed builds come only from Anthropic, smallest download first: the
zstd-compressed copy that Anthropic's release host keeps next to each binary
(when this Python can decode zstd), then Anthropic's npm platform package
(registry.npmjs.org, ``@anthropic-ai/claude-code-<platform>``), and only then
the uncompressed binary on the release host. Each compressed file must match
its own pinned size and SHA-256 before it is opened; whichever source is used,
the executable must match the exact size and SHA-256 pinned below before it is
stored in Bello's private runtime cache. A missing or mismatched explicit pair
never falls back to an SDK bundle or a different executable.

Preparation (download) happens only in explicit setup commands, ``bello
update`` and before a run whose roles use ``claude-code``; ordinary readiness
checks only verify local files. Neither path logs in or sends a model request.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import importlib.metadata as metadata
import os
from pathlib import Path, PurePosixPath
import stat
import sys
import tarfile
import tempfile
from typing import Callable, Literal
import urllib.error
from urllib.request import Request

from supervisor.appserver import AppServerError
from supervisor.filesystem_safety import is_link_or_reparse
from supervisor.https import CERTIFICATE_FIX, CertificateError, urlopen
from supervisor.runtime.runtime_versions import after_install, mark_in_use
from supervisor.state import FileLock


SDK_DISTRIBUTION = "claude-agent-sdk"
OFFICIAL_RELEASE_BASE = "https://downloads.claude.ai/claude-code-releases/"
OFFICIAL_NPM_BASE = "https://registry.npmjs.org/@anthropic-ai/claude-code-"
INSTALL_COMMAND = "bello runtime install claude-code"

FailureKind = Literal["missing-sdk", "missing-bundle", "not-prepared", "sdk-mismatch", "invalid-cache", "download"]


class ClaudeCliError(AppServerError):
    """Readiness failure with a user-facing message free of credentials or payloads."""

    def __init__(self, message: str, *, kind: FailureKind):
        super().__init__(message)
        self.kind = kind


class BundledCliMissing(ClaudeCliError):
    """The SDK imports, but its wheel did not contain the bundled CLI."""

    def __init__(self, message: str = "the official CLI bundled with claude-agent-sdk is missing"):
        super().__init__(message, kind="missing-bundle")


@dataclass(frozen=True)
class PinnedArchive:
    """A compressed copy of an official executable: exact URL, size and SHA-256."""

    url: str
    size: int
    sha256: str


@dataclass(frozen=True)
class OfficialCliRelease:
    """One exact official Claude Code build, identified by Anthropic's release manifest."""

    cli_version: str
    sdk_version: str
    platform: str
    binary: str
    size: int
    sha256: str
    # When present, this is the exact metadata declaration accepted from the
    # pinned SDK, not the version of the managed executable selected at runtime.
    # It also opts into managed-first resolution; None keeps legacy bundle-first
    # resolution and same-build fallback for releases without a bundled CLI.
    sdk_bundled_cli_version: str | None = None
    # Smaller downloads of this very executable, tried before ``url``: the
    # zstd copy next to it on Anthropic's release host, then Anthropic's npm
    # platform package. None skips that source.
    zstd: PinnedArchive | None = None
    npm: PinnedArchive | None = None

    @property
    def url(self) -> str:
        return f"{OFFICIAL_RELEASE_BASE}{self.cli_version}/{self.platform}/{self.binary}"


# The explicit SDK 0.2.205 / CLI 2.1.358 pair accepts only the SDK's 2.1.358
# bundled-CLI metadata, while always executing the managed 2.1.358 build.
# Sizes and SHA-256 values come from Anthropic's 2.1.358 release manifest
# (<version>/manifest.json on the host above). Its detached PGP signature is
# not checked here: these source-pinned hashes are the trust anchor. Windows
# CI additionally checks the downloaded executable's Authenticode signature.
# The zstd and npm pins are the files' own sizes and SHA-256 values (checked
# 2026-12-26); on all five platforms each unpacks to exactly the executable
# pinned beside it.
# The Linux artifacts below target glibc, not musl/Alpine. Windows on ARM is
# not a supported Bello platform.
MANAGED_RELEASES: dict[tuple[str, str], OfficialCliRelease] = {
    ("Darwin", "arm64"): OfficialCliRelease(
        cli_version="2.1.358", sdk_version="0.2.205", sdk_bundled_cli_version="2.1.358",
        platform="darwin-arm64", binary="claude", size=339_743_312,
        sha256="82c0947e258f28cc8531d6d37fb367f06f2731c9bc06368a54038250c34b8d89",
        zstd=PinnedArchive(
            url="https://downloads.claude.ai/claude-code-releases/2.1.358/darwin-arm64/claude.zst",
            size=120_507_149, sha256="10d701d71c8f1905ae74e59ce61f726a2a2e728f4759c0d3d8e700e15ea6d817"),
        npm=PinnedArchive(
            url=("https://registry.npmjs.org/@anthropic-ai/claude-code-darwin-arm64/-/"
                 "claude-code-darwin-arm64-2.1.358.tgz"),
            size=160_566_728, sha256="bb345530426aaeb2bf1b40647c33735f4f14af0ba16f0ff03e4e618aa07310ee"),
    ),
    ("Darwin", "x86_64"): OfficialCliRelease(
        cli_version="2.1.358", sdk_version="0.2.205", sdk_bundled_cli_version="2.1.358",
        platform="darwin-x64", binary="claude", size=318_247_952,
        sha256="eecc86ad5372e942031159798bd6a37d2652a57fc750fabde95469ee72310870",
        zstd=PinnedArchive(
            url="https://downloads.claude.ai/claude-code-releases/2.1.358/darwin-x64/claude.zst",
            size=125_083_756, sha256="44833f3324092a27d7f2b4fe5a3f1103b10dbeaf51fb44650162fefec99537a3"),
        npm=PinnedArchive(
            url=("https://registry.npmjs.org/@anthropic-ai/claude-code-darwin-x64/-/"
                 "claude-code-darwin-x64-2.1.358.tgz"),
            size=159_668_837, sha256="de1fdfaff0585d512ec90570e3e7f8a29f625d16bcf113faf6ce862fbf2f6bb3"),
    ),
    ("Linux", "arm64"): OfficialCliRelease(
        cli_version="2.1.358", sdk_version="0.2.205", sdk_bundled_cli_version="2.1.358",
        platform="linux-arm64", binary="claude", size=350_676_552,
        sha256="8e28298e689f84b8fbe66f09ecf9acade601a50383a2bf4631bb33dd1c21c401",
        zstd=PinnedArchive(
            url="https://downloads.claude.ai/claude-code-releases/2.1.358/linux-arm64/claude.zst",
            size=129_634_243, sha256="06b31a022bdd171be6f45e47456ef284a6f0219c697a7ca806373a8c97e5d3fa"),
        npm=PinnedArchive(
            url=("https://registry.npmjs.org/@anthropic-ai/claude-code-linux-arm64/-/"
                 "claude-code-linux-arm64-2.1.358.tgz"),
            size=170_289_348, sha256="481284aeba50821b2ba3dbd10a9e94e348f85ccc3133b9b8b50ac80123693844"),
    ),
    ("Linux", "x86_64"): OfficialCliRelease(
        cli_version="2.1.358", sdk_version="0.2.205", sdk_bundled_cli_version="2.1.358",
        platform="linux-x64", binary="claude", size=326_460_080,
        sha256="b4867406bbf4053e627d466a46dde08b509962e4f0cd240deefc08ed440617d5",
        zstd=PinnedArchive(
            url="https://downloads.claude.ai/claude-code-releases/2.1.358/linux-x64/claude.zst",
            size=130_767_065, sha256="b6c7bb2d1f4e027908d26d995486368c4e28b394a9f2534d3dadfbc1660b3612"),
        npm=PinnedArchive(
            url=("https://registry.npmjs.org/@anthropic-ai/claude-code-linux-x64/-/"
                 "claude-code-linux-x64-2.1.358.tgz"),
            size=165_747_343, sha256="2da49c7c61ec87f27789f9f2e0cbd40b39a1dffa156f10df74c3e674cd83368a"),
    ),
    ("Windows", "x86_64"): OfficialCliRelease(
        cli_version="2.1.358", sdk_version="0.2.205", sdk_bundled_cli_version="2.1.358",
        platform="win32-x64", binary="claude.exe", size=328_540_832,
        sha256="3aa9da6362ba934b2fd096415918aab8281aa8c9d0fd03341477de9fbfaf5454",
        zstd=PinnedArchive(
            url="https://downloads.claude.ai/claude-code-releases/2.1.358/win32-x64/claude.exe.zst",
            size=133_278_016, sha256="30b9c0b19dc4a4854024b87e50fe206ac40378034c7a3ad314ca9ecabd76183b"),
        npm=PinnedArchive(
            url=("https://registry.npmjs.org/@anthropic-ai/claude-code-win32-x64/-/"
                 "claude-code-win32-x64-2.1.358.tgz"),
            size=168_640_030, sha256="d1c090f2df26b29a0c4995e74ebaf5b69296809abbe0eafcc6fd5e0e2cdbba22"),
    ),
}
_MAX_REDIRECTED_URL = 4096


@dataclass(frozen=True)
class OfficialCli:
    path: Path
    source: Literal["sdk-bundle", "managed-download"]
    cli_version: str | None = None

    def describe(self) -> str:
        if self.source == "sdk-bundle":
            return "official CLI bundled with claude-agent-sdk"
        return f"official Claude Code CLI {self.cli_version} (Bello-verified download)"


def sdk_bundled_cli() -> Path:
    """Return the CLI inside the installed SDK wheel, without executing it."""
    try:
        import claude_agent_sdk
    except ImportError as exc:
        raise ClaudeCliError(
            "Claude Code support requires the pinned claude-agent-sdk package", kind="missing-sdk"
        ) from exc
    name = "claude.exe" if os.name == "nt" else "claude"
    path = Path(claude_agent_sdk.__file__).resolve().parent / "_bundled" / name
    if not path.is_file():
        raise BundledCliMissing()
    return path


def managed_release() -> OfficialCliRelease | None:
    from supervisor.runtime.native_codex_install import _platform_key

    return MANAGED_RELEASES.get(_platform_key())


def managed_cli_path(release: OfficialCliRelease) -> Path:
    return _runtime_base() / "claude-code" / release.sha256 / release.binary


def resolve_official_cli(
    *,
    prepare: bool = False,
    bundled: Callable[[], Path] = sdk_bundled_cli,
    download: Callable[[OfficialCliRelease, Path], None] | None = None,
) -> OfficialCli:
    """Return the single trusted CLI, optionally preparing the managed download.

    ``prepare=False`` is the file-level readiness contract shared by backend
    startup and doctor. ``prepare=True`` may download the pinned build first;
    installation, ``bello update``, login and run preflight use it.
    """
    release = managed_release()
    if release is None or release.sdk_bundled_cli_version is None:
        try:
            return OfficialCli(Path(bundled()), "sdk-bundle", sdk_declared_cli_version())
        except BundledCliMissing:
            if release is None:
                raise
    check_sdk_pairing(release)
    path = _install(release, download or _download) if prepare else _verified(release)
    return OfficialCli(path, "managed-download", release.cli_version)


def sdk_declared_cli_version() -> str | None:
    try:
        from claude_agent_sdk._cli_version import __cli_version__
    except Exception:
        return None
    return __cli_version__ if isinstance(__cli_version__, str) else None


def check_sdk_pairing(release: OfficialCliRelease) -> None:
    try:
        installed = metadata.version(SDK_DISTRIBUTION)
    except metadata.PackageNotFoundError as exc:
        raise ClaudeCliError(
            "Claude Code support requires the pinned claude-agent-sdk package", kind="missing-sdk"
        ) from exc
    declared = sdk_declared_cli_version()
    expected_declaration = (release.cli_version if release.sdk_bundled_cli_version is None
                            else release.sdk_bundled_cli_version)
    accepted_declarations = ((release.sdk_bundled_cli_version,)
                             if release.sdk_bundled_cli_version is not None
                             else (None, release.cli_version))
    if installed != release.sdk_version or declared not in accepted_declarations:
        raise ClaudeCliError(
            f"installed claude-agent-sdk {installed} (bundled-CLI version {declared or 'unknown'}) is not the "
            f"release Bello pairs with its verified Claude Code CLI {release.cli_version} "
            f"(claude-agent-sdk {release.sdk_version}, bundled-CLI declaration {expected_declaration}). "
            "Run `bello update` to restore this Bello "
            "release's pinned SDK; Bello will not use a different SDK/CLI pairing",
            kind="sdk-mismatch",
        )


def _runtime_base() -> Path:
    configured = os.environ.get("BELLO_RUNTIME_DIR", str(Path.home() / ".bello" / "runtime"))
    return Path(configured).expanduser().absolute()


def _cache():
    # The native Codex installer owns Bello's private-cache and Windows ACL
    # checks; reuse them rather than maintaining a second implementation.
    from supervisor.runtime import native_codex_install

    return native_codex_install


def _not_prepared(release: OfficialCliRelease) -> ClaudeCliError:
    return ClaudeCliError(
        f"the official Claude Code CLI {release.cli_version} for this platform is not prepared yet. "
        f"Run `{INSTALL_COMMAND}` to download it from Anthropic (downloads.claude.ai, or its npm "
        "package) and verify Bello's pinned SHA-256 (no login or model request)",
        kind="not-prepared",
    )


def _verified(release: OfficialCliRelease) -> Path:
    base = _runtime_base()
    directory = base / "claude-code" / release.sha256
    try:
        present = directory.exists() or is_link_or_reparse(directory)
    except OSError as exc:
        raise _invalid_cache(directory, exc) from exc
    if not present:
        raise _not_prepared(release)
    try:
        cache = _cache()
        cache._reject_windows_reparse_ancestors(directory)
        cache._owned(base, directory=True)
        cache._owned(directory.parent, directory=True, private=True)
        mark_in_use(directory)
        _verify_directory(directory, release)
    except (OSError, ValueError) as exc:
        raise _invalid_cache(directory, exc) from exc
    return directory / release.binary


def _invalid_cache(directory: Path, error: BaseException) -> ClaudeCliError:
    return ClaudeCliError(
        f"Bello's cached Claude Code CLI failed verification ({error}). It is never repaired or replaced "
        f"automatically, because a run may be using it; remove {directory} and run `{INSTALL_COMMAND}`",
        kind="invalid-cache",
    )


def _unusable_runtime_directory(base: Path, error: BaseException) -> ClaudeCliError:
    # Before any cache exists: the location itself (or its containing
    # directory) failed the shared private-cache checks. Name it; change nothing.
    return ClaudeCliError(
        f"Bello's private runtime directory {base} failed verification ({error}). The Claude Code CLI was "
        "not installed and existing permissions were not changed; use the per-user default ~/.bello/runtime "
        f"or a BELLO_RUNTIME_DIR that other accounts cannot modify, then run `{INSTALL_COMMAND}`",
        kind="invalid-cache",
    )


def _verify_directory(directory: Path, release: OfficialCliRelease) -> None:
    cache = _cache()
    cache._owned(directory, directory=True, private=True)
    if {child.name for child in directory.iterdir()} != {release.binary}:
        raise ValueError("the Claude Code CLI cache contains unexpected files")
    path = directory / release.binary
    cache._owned(path)
    metadata_ = path.lstat()
    if not stat.S_ISREG(metadata_.st_mode) or metadata_.st_size != release.size:
        raise ValueError("the cached Claude Code CLI does not have the pinned size")
    # Always hash the bytes. Size, mtime, inode and device can all stay the
    # same after an in-place rewrite (coarse NTFS timestamps, restored mtime),
    # so no metadata-keyed memo may stand in for the pinned SHA-256.
    if cache._sha256(path) != release.sha256:
        raise ValueError("the cached Claude Code CLI checksum does not match the pinned official build")
    if os.name != "nt" and not os.access(path, os.X_OK):
        raise ValueError("the cached Claude Code CLI is not executable")


def _install(release: OfficialCliRelease, download: Callable[[OfficialCliRelease, Path], None]) -> Path:
    cache = _cache()
    base = _runtime_base()
    root = base / "claude-code"
    destination = root / release.sha256
    try:
        cache._reject_windows_reparse_ancestors(base)
        if cache._IS_WINDOWS:
            cache._private_directory(base, parents=True)
        else:
            base.mkdir(parents=True, exist_ok=True, mode=0o700)
        cache._owned(base, directory=True)
        cache._private_directory(root)
        lock_path = root / f".{release.sha256}.lock"
        if is_link_or_reparse(lock_path):
            raise ValueError("the Claude Code CLI installation lock must not be a link or reparse point")
        if lock_path.exists():
            cache._owned(lock_path)
    except (OSError, ValueError) as exc:
        raise _unusable_runtime_directory(base, exc) from exc
    with FileLock(lock_path):
        try:
            cache._owned(lock_path)
            present = destination.exists() or is_link_or_reparse(destination)
        except (OSError, ValueError) as exc:
            raise _invalid_cache(destination, exc) from exc
        if present:
            # Never repair or replace an executable a running Bello may use.
            try:
                mark_in_use(destination)
                _verify_directory(destination, release)
            except (OSError, ValueError) as exc:
                raise _invalid_cache(destination, exc) from exc
            return destination / release.binary
        try:
            with tempfile.TemporaryDirectory(prefix=".download-", dir=root) as temporary:
                staging = Path(temporary)
                cache._owned(staging, directory=True, private=True)
                prepared = staging / "cli"
                prepared.mkdir(mode=0o700)
                target = prepared / release.binary
                download(release, target)
                target.chmod(0o700)
                _verify_directory(prepared, release)
                prepared.rename(destination)
            _verify_directory(destination, release)
        except ClaudeCliError:
            raise
        except (OSError, ValueError) as exc:
            raise ClaudeCliError(
                f"could not install the official Claude Code CLI {release.cli_version}: {exc}. "
                "Nothing was installed; no other executable is used instead",
                kind="download",
            ) from exc
        mark_in_use(destination)
    after_install("claude-code", destination)
    return destination / release.binary


def _zstd():
    """Python 3.14's zstd module, or its API-identical backport (a dependency on Python 3.11-3.13
    where Bello pins a managed build); else None."""
    try:
        from compression import zstd
    except ImportError:
        try:
            from backports import zstd  # type: ignore[no-redef]
        except ImportError:
            return None
    return zstd


def _sources(release: OfficialCliRelease) -> list[tuple[str, PinnedArchive | None]]:
    """Download sources in the order they are tried; None stands for the binary itself."""
    sources: list[tuple[str, PinnedArchive | None]] = []
    if release.zstd is not None and _zstd() is not None:
        sources.append(("downloads.claude.ai (zstd)", release.zstd))
    if release.npm is not None:
        sources.append(("registry.npmjs.org", release.npm))
    return [*sources, ("downloads.claude.ai", None)]


def download_size(release: OfficialCliRelease) -> int:
    """Bytes a fresh install normally downloads: the first source that is tried."""
    archive = _sources(release)[0][1]
    return release.size if archive is None else archive.size


def download_source(release: OfficialCliRelease) -> str:
    """What a fresh install downloads first, in words."""
    archive = _sources(release)[0][1]
    if archive is None:
        return "the official binary from downloads.claude.ai"
    return "Anthropic's zstd copy" if archive is release.zstd else "Anthropic's npm package"


def _download(release: OfficialCliRelease, destination: Path) -> None:
    """Write exactly the pinned build to destination, from the first source that delivers it.

    A compressed file is checked against its own pinned size and SHA-256 before
    it is opened, and what it unpacks to must be the pinned executable; any
    difference or network failure moves on to the next source.
    """
    expected = f"{OFFICIAL_RELEASE_BASE}{release.cli_version}/{release.platform}/{release.binary}"
    npm = f"{OFFICIAL_NPM_BASE}{release.platform}/-/claude-code-{release.platform}-{release.cli_version}.tgz"
    if (release.url != expected or release.zstd is not None and release.zstd.url != f"{expected}.zst"
            or release.npm is not None and release.npm.url != npm):
        raise ValueError("the Claude Code CLI download must use Anthropic's official release host or npm package")
    failures: list[str] = []
    certificate = False
    for label, archive in _sources(release):
        if failures:
            # The size first announced was the first source's: say what is downloaded instead.
            size = release.size if archive is None else archive.size
            print(f"Claude Code CLI download: {failures[-1]}; trying {label} (~{size // 1_000_000} MB) instead.",
                  file=sys.stderr, flush=True)
        try:
            if archive is None:
                _fetch(release.url, destination, release.size, release.sha256)
                return
            packed = destination.with_name(f".{destination.name}.download")
            try:
                _fetch(archive.url, packed, archive.size, archive.sha256)
                if archive is release.zstd:
                    with _zstd().open(packed, "rb") as source, destination.open("xb") as output:
                        _copy_pinned(source, output, release)
                else:
                    _unpack_npm(packed, destination, release)
            finally:
                packed.unlink(missing_ok=True)
            return
        except urllib.error.HTTPError as exc:
            failures.append(f"{label}: HTTP {exc.code}")
        except CertificateError as exc:
            certificate = True
            failures.append(f"{label}: certificate verification failed ({exc.detail})")
        except urllib.error.URLError as exc:
            failures.append(f"{label}: unreachable ({exc.reason}; the service can be unavailable in some regions)")
        except TimeoutError:
            failures.append(f"{label}: timed out")
        except Exception as exc:
            failures.append(f"{label}: {exc}")
        destination.unlink(missing_ok=True)
    fix = f"This is a certificate problem: {CERTIFICATE_FIX}. " if certificate else ""
    raise ClaudeCliError(
        f"could not download the official Claude Code CLI {release.cli_version} ({'; '.join(failures)}). "
        f"{fix}Nothing was installed; no other executable is used instead",
        kind="download",
    )


def _fetch(url: str, destination: Path, size: int, sha256: str) -> None:
    """Stream one pinned file; any size or digest difference aborts it."""
    request = Request(url, headers={"User-Agent": "Bello-claude-code-installer"})
    digest = hashlib.sha256()
    received = 0
    with urlopen(request, timeout=60) as response, destination.open("xb") as output:
        final = response.geturl()
        if not isinstance(final, str) or len(final) > _MAX_REDIRECTED_URL or not final.startswith("https://"):
            raise ValueError("the download was redirected to an insecure URL")
        declared = response.headers.get("Content-Length")
        if declared is not None and declared.strip().isdigit() and int(declared) != size:
            raise ValueError("the download does not have the pinned size")
        while chunk := response.read(1024 * 1024):
            received += len(chunk)
            if received > size:
                raise ValueError("the download exceeds its pinned size")
            digest.update(chunk)
            output.write(chunk)
    if received != size or digest.hexdigest() != sha256:
        raise ValueError("the download checksum does not match the pinned official build")


def _unpack_npm(archive: Path, destination: Path, release: OfficialCliRelease) -> None:
    """Copy out the package's one executable; nothing else is extracted, no link is followed."""
    wanted = f"package/{release.binary}"
    found = False
    with tarfile.open(archive, "r:gz") as package:
        for member in package:
            path = PurePosixPath(member.name)
            if not member.isfile() or path.is_absolute() or ".." in path.parts:
                raise ValueError(f"unexpected entry in the npm package: {member.name}")
            if member.name != wanted:
                continue
            if found or member.size != release.size:
                raise ValueError("the npm package does not contain exactly one executable of the pinned size")
            found = True
            stream = package.extractfile(member)
            if stream is None:
                raise ValueError("the npm package executable is unreadable")
            with stream, destination.open("xb") as output:
                _copy_pinned(stream, output, release)
    if not found:
        raise ValueError("the npm package does not contain the pinned executable")


def _copy_pinned(source, output, release: OfficialCliRelease) -> None:
    digest = hashlib.sha256()
    size = 0
    while chunk := source.read(1024 * 1024):
        size += len(chunk)
        if size > release.size:
            raise ValueError("the unpacked executable exceeds its pinned size")
        digest.update(chunk)
        output.write(chunk)
    if size != release.size or digest.hexdigest() != release.sha256:
        raise ValueError("the unpacked executable checksum does not match the pinned official build")
