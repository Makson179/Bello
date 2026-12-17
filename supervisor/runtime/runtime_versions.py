"""Remove runtime versions that no Bello can be using.

Bello installs each pinned Codex helper, Claude Code build and Pi runtime in
its own directory of the private runtime folder (BELLO_RUNTIME_DIR, default
~/.bello/runtime): native-codex/<archive SHA-256>, claude-code/<SHA-256> and
pi/<fingerprint>. A newer release installs new directories beside the old
ones. After a successful install, and on ``bello runtime clean``, an old
directory is removed only when none of these says it may still be needed:

1. In use: every Bello process that uses a version holds the
   ``.<name>.last-used`` file beside it open with a shared lock until it exits
   (on Windows a one-byte lock of its own in that file). Removal needs the
   exclusive lock, so a version is never removed under a running Bello.
2. Recently used: the same file's modification time is the version's latest
   use. A version used within KEEP_UNUSED_DAYS days stays, so Bello
   installations with different pins do not download each other's versions
   again and again. A version without that file (installed by a release that
   does not write it) counts as used when cleanup first sees it.
3. Installing: the version's install lock is free.

Versions this Bello pins are never removed. Only directories with the exact
name pattern directly inside the three component folders of the runtime
folder are considered, never through a link; each is renamed aside first, so
a run sees either the whole version or none of it. Lock and marker files stay.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time
from typing import Iterable

from supervisor.filesystem_safety import is_link_or_reparse, remove_path_tree

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore[assignment]
try:
    import msvcrt
except ImportError:  # POSIX
    msvcrt = None  # type: ignore[assignment]

KEEP_UNUSED_DAYS = 7
LEFTOVER_HOURS = 24
COMPONENTS = {
    "native-codex": re.compile(r"[0-9a-f]{64}"),
    "claude-code": re.compile(r"[0-9a-f]{64}"),
    "pi": re.compile(r"[0-9a-f]{20}"),
}
# Staging left by an interrupted install, or a removal interrupted after its rename.
_LEFTOVER = re.compile(r"\.(?:download|trash)-[A-Za-z0-9_-]+")
_WINDOWS_RANGE = 0x7FFFFFFF  # every per-process byte below; locked at once by cleanup
FIRST_SEEN = b"first seen by cleanup, no use recorded\n"
_held: dict[str, int] = {}


@dataclass(frozen=True)
class Outcome:
    component: str
    name: str
    label: str
    size: int
    removed: bool
    reason: str = ""


def runtime_root() -> Path:
    return Path(os.environ.get("BELLO_RUNTIME_DIR", str(Path.home() / ".bello" / "runtime"))).expanduser().absolute()


def _marker(directory: Path) -> Path:
    return directory.parent / f".{directory.name}.last-used"


def _install_lock(directory: Path) -> Path:
    suffix = ".install.lock" if directory.parent.name == "pi" else ".lock"
    return directory.parent / f".{directory.name}{suffix}"


def _busy(error: OSError) -> bool:
    from supervisor.state import _is_windows_lock_contention

    return isinstance(error, BlockingIOError) or _is_windows_lock_contention(error)


def mark_in_use(directory: Path) -> None:
    """Record that this process uses the version in directory, until it exits.

    Best effort: a failure here never stops a run; it only leaves the version
    to the age rule.
    """
    marker = _marker(directory)
    if str(marker) in _held:
        _touch(marker)
        return
    try:
        if is_link_or_reparse(marker):
            return
        fd = os.open(marker, os.O_CREAT | os.O_RDWR | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0),
                     0o600)
    except OSError:
        return
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_SH)
        else:
            _windows_hold_own_byte(fd)
    except OSError:
        os.close(fd)
        return
    _held[str(marker)] = fd
    try:
        os.ftruncate(fd, 0)  # an empty file means "used"; cleanup writes FIRST_SEEN into one it creates
    except OSError:
        pass
    _touch(marker)


def release_all() -> None:
    """Stop marking the versions this process uses (tests; a process otherwise holds them until it exits)."""
    while _held:
        _, fd = _held.popitem()
        try:
            os.close(fd)
        except OSError:
            pass


def _windows_hold_own_byte(fd: int) -> None:
    # One byte per process: users never block each other, and cleanup's lock of
    # the whole range fails while any of them is held.
    offset = 1 + os.getpid() % (_WINDOWS_RANGE - 1)
    deadline = time.monotonic() + 30
    while True:
        os.lseek(fd, offset, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return
        except OSError as error:
            if not _busy(error) or time.monotonic() > deadline:
                raise
            time.sleep(0.05)


def _touch(path: Path) -> None:
    try:
        os.utime(path)
    except OSError:
        pass


def _try_exclusive(path: Path, *, whole_range: bool) -> int | None:
    """Open path and take its exclusive lock without waiting; None if anyone holds it."""
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        if not whole_range and os.fstat(fd).st_size == 0:
            os.write(fd, b"\0")  # FileLock's sentinel byte
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, _WINDOWS_RANGE if whole_range else 1)
        return fd
    except OSError as error:
        os.close(fd)
        if _busy(error):
            return None
        raise


def _release(fd: int, *, whole_range: bool) -> None:
    try:
        if fcntl is None:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, _WINDOWS_RANGE if whole_range else 1)
    finally:
        os.close(fd)


def _current(component: str, root: Path) -> set[str]:
    if component == "native-codex":
        from supervisor.runtime.native_codex_install import ASYNC_BUNDLES, BUNDLES

        return {bundle.archive_sha256 for bundle in (*BUNDLES.values(), *ASYNC_BUNDLES.values())}
    if component == "claude-code":
        from supervisor.runtime.claude_cli import MANAGED_RELEASES

        return {release.sha256 for release in MANAGED_RELEASES.values()}
    from supervisor.runtime.install import worker_directory

    directory = Path(os.path.abspath(os.path.expanduser(worker_directory())))
    return {directory.name} if directory.parent == root / "pi" else set()


def _size(path: Path) -> int:
    total = 0
    for parent, directories, files in os.walk(path, followlinks=False):
        for name in (*directories, *files):
            try:
                metadata = os.lstat(os.path.join(parent, name))
            except OSError:
                continue
            total += metadata.st_blocks * 512 if hasattr(metadata, "st_blocks") else metadata.st_size
    return total


def _label(component: str, directory: Path) -> str:
    source = {"native-codex": directory / "selection-manifest.json",
              "pi": directory / "node_modules" / "@earendil-works" / "pi-coding-agent" / "package.json"}.get(component)
    version = None
    try:
        if source is not None and not is_link_or_reparse(source) and source.stat().st_size <= 64 * 1024:
            version = json.loads(source.read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError, AttributeError):
        version = None
    short = directory.name[:12]
    return f"{version} ({short})" if isinstance(version, str) and len(version) <= 40 else short


def _real_directory(path: Path, metadata: os.stat_result) -> bool:
    if is_link_or_reparse(path, stat_result=metadata) or not stat.S_ISDIR(metadata.st_mode):
        return False
    return os.name == "nt" or metadata.st_uid == os.getuid()


def remove_unused_versions(components: Iterable[str] | None = None, *, now: float | None = None) -> list[Outcome]:
    """Remove what no Bello can be using; report every version seen, removed or kept."""
    now = time.time() if now is None else now
    root = runtime_root()
    outcomes: list[Outcome] = []
    for component in components or COMPONENTS:
        folder = root / component
        try:
            if not _real_directory(folder, folder.lstat()):
                continue
            current = _current(component, root)
            entries = sorted(folder.iterdir())
        except Exception:
            continue  # an unreadable folder or pin table: keep everything
        for path in entries:
            try:
                metadata = path.lstat()
            except OSError:
                continue
            if not _real_directory(path, metadata):
                continue
            if _LEFTOVER.fullmatch(path.name):
                if now - metadata.st_mtime > LEFTOVER_HOURS * 3600:
                    outcomes.append(_remove_leftover(component, path))
            elif COMPONENTS[component].fullmatch(path.name):
                outcomes.append(_consider(component, path, current, now))
    return outcomes


def _remove_leftover(component: str, path: Path) -> Outcome:
    size = _size(path)
    try:
        remove_path_tree(path)
    except OSError as error:
        return Outcome(component, path.name, "unfinished download", size, False, f"could not delete it ({error})")
    return Outcome(component, path.name, "unfinished download", size, True)


def _consider(component: str, path: Path, current: set[str], now: float) -> Outcome:
    label = _label(component, path)
    size = _size(path)

    def kept(reason: str) -> Outcome:
        return Outcome(component, path.name, label, size, False, reason)

    if path.name in current:
        return kept("this Bello's version")
    marker = _marker(path)
    try:
        metadata = marker.lstat()
    except FileNotFoundError:
        metadata = None
    except OSError as error:
        return kept(f"its last-used file is unreadable ({error})")
    if metadata is None:
        try:
            fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                os.write(fd, FIRST_SEEN)
            finally:
                os.close(fd)
        except OSError as error:
            return kept(f"could not record when it was last used ({error})")
        return kept("no use recorded yet (an older Bello may still use it); removable from "
                    f"{_date(now + KEEP_UNUSED_DAYS * 86400)} if unused")
    if is_link_or_reparse(marker, stat_result=metadata) or not stat.S_ISREG(metadata.st_mode):
        return kept("its last-used file is not a regular file")
    if now - metadata.st_mtime < KEEP_UNUSED_DAYS * 86400:
        since = (f"no use recorded since {_date(metadata.st_mtime)} (an older Bello may still use it)"
                 if metadata.st_size else f"last used {_date(metadata.st_mtime)}")
        return kept(f"{since}; removable from {_date(metadata.st_mtime + KEEP_UNUSED_DAYS * 86400)} if unused")
    try:
        install_lock = _try_exclusive(_install_lock(path), whole_range=False)
    except OSError as error:
        return kept(f"could not check its install lock ({error})")
    if install_lock is None:
        return kept("being installed or checked right now")
    try:
        try:
            in_use = _try_exclusive(marker, whole_range=True)
        except OSError as error:
            return kept(f"could not check whether a Bello uses it ({error})")
        if in_use is None:
            return kept("in use by a running Bello")
        try:
            trash = path.parent / f".trash-{path.name}-{secrets.token_hex(4)}"
            try:
                os.rename(path, trash)
            except OSError:
                return kept("in use (a file in it is open)")
            try:
                remove_path_tree(trash)
            except OSError as error:
                return Outcome(component, path.name, label, size, True,
                               f"set aside; the rest is deleted next time ({error})")
            return Outcome(component, path.name, label, size, True)
        finally:
            _release(in_use, whole_range=True)
    finally:
        _release(install_lock, whole_range=False)


def _date(timestamp: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(timestamp))


def after_install(component: str, installed: Path) -> None:
    """Run after a fresh install: remove old versions of that component; never fails the install."""
    try:
        if installed.parent.resolve() == (runtime_root() / component).resolve():
            remove_unused_versions([component])
    except Exception:
        pass


def megabytes(size: int) -> str:
    return f"{size / 1_000_000:.1f} MB"
