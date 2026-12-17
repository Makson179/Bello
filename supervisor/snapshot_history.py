"""Removal of declared protected paths from the coder snapshot's Git history.

The coder snapshot's Git metadata is a local clone of the project. Leaving a declared
protected path out of the copied work tree does not hide it: earlier commits still
contain it, and a local clone also copies objects that no remaining ref reaches (other
branches, stashes, reflog-only commits, staged blobs). When protected paths are
declared, this component rewrites the reachable history without them, keeps everything
else, and leaves no unreachable object behind, before the coder can see the clone.

The rewritten commits stay in the snapshot. Export to the original project is a diff
against the snapshot-local baseline commit, so no rewritten commit or object is ever
written to the user's repository."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import unicodedata
from pathlib import Path
from typing import BinaryIO, Callable

from supervisor.snapshot_services import SnapshotServices

ORIGINAL_COMMIT_TRAILER = "Bello-original-commit"
# Exports a detached HEAD; it exists only in the replaced clone and the fresh import.
_DETACHED_HEAD_REF = "refs/bello/history-head"
_EXPORT_FLAGS = (
    "--show-original-ids",
    "--signed-tags=strip",
    "--reencode=no",
    "--mark-tags",
    "--use-done-feature",
    "--fake-missing-tagger",
)
_COPY_CHUNK = 1024 * 1024
_STDERR_TAIL = 64 * 1024
# Lines Git itself writes into a trailer block (trailer.c).
_GIT_GENERATED_TRAILER_PREFIXES = (b"Signed-off-by: ", b"(cherry picked from commit ")
_C_ESCAPES = {
    ord("a"): 7,
    ord("b"): 8,
    ord("f"): 12,
    ord("n"): 10,
    ord("r"): 13,
    ord("t"): 9,
    ord("v"): 11,
    ord("\\"): 92,
    ord('"'): 34,
}


class _StreamError(ValueError):
    pass


def _strip_protected_history(
    ops: SnapshotServices,
    /,
    original_root: Path,
    snapshot_root: Path,
    declared_roots: tuple[Path, ...],
    *,
    temp_root: Path,
) -> tuple[bool, tuple[str, ...]]:
    """Return whether the history was rewritten and the refs it could not carry.

    Runs on the freshly cloned snapshot metadata, before the work tree is copied.
    ``temp_root`` is the snapshot's private temporary area outside ``snapshot_root``.
    """

    protected = _protected_paths(ops, original_root, snapshot_root, declared_roots)
    if protected is None:
        return False, ()
    git_dir = snapshot_root / ".git"
    if ops.is_link_or_reparse(git_dir) or not git_dir.is_dir():
        raise _failure(ops, "the snapshot Git directory is not a regular directory")
    rewritten = _history_mentions(ops, snapshot_root, protected)
    skipped_refs: tuple[str, ...] = ()
    if rewritten:
        skipped_refs = _rewrite_history(
            ops, snapshot_root, protected, temp_root=temp_root
        )
    # A fresh import holds only reachable objects; the unchanged clone still has
    # every object of the original repository and needs a full repack.
    _purge_unreachable_objects(ops, snapshot_root, repack=not rewritten)
    _verify_history_is_clean(ops, snapshot_root, protected)
    return rewritten, skipped_refs


class _ProtectedPaths:
    """Declared protected roots relative to the repository top, as Git spells paths."""

    def __init__(
        self, roots: tuple[str, ...], *, ignore_case: bool, unicode_variants: bool
    ) -> None:
        self.roots = roots
        self.ignore_case = ignore_case
        # macOS stores precomposed (NFC) names but may hand out decomposed ones.
        self.unicode_variants = unicode_variants
        self._keys = tuple(dict.fromkeys(self._key(root) for root in roots))
        self._everything = "." in self._keys

    def _key(self, path: str) -> str:
        if self.unicode_variants:
            path = unicodedata.normalize("NFC", path)
        return path.casefold() if self.ignore_case else path

    def matches(self, raw_path: bytes) -> bool:
        if self._everything:
            return True
        path = self._key(raw_path.decode("utf-8", errors="surrogateescape"))
        return any(path == root or path.startswith(f"{root}/") for root in self._keys)

    def git_options(self) -> list[str]:
        # Git would otherwise precompose a decomposed pathspec on macOS and never
        # match a history that stored the decomposed spelling.
        return ["-c", "core.precomposeunicode=false"] if self.unicode_variants else []

    def pathspecs(self) -> list[str]:
        """Literal pathspecs selecting every spelling of every protected path."""

        magic = "top,literal,icase" if self.ignore_case else "top,literal"
        spellings: dict[str, None] = {}
        for root in self.roots:
            root = "" if root == "." else root
            spellings[root] = None
            if self.unicode_variants:
                for form in ("NFC", "NFD"):
                    spellings[unicodedata.normalize(form, root)] = None
        return [f":({magic}){spelling}" for spelling in spellings]


def _protected_paths(
    ops: SnapshotServices,
    /,
    original_root: Path,
    snapshot_root: Path,
    declared_roots: tuple[Path, ...],
) -> _ProtectedPaths | None:
    relative: list[str] = []
    for root in declared_roots:
        try:
            relative.append(root.relative_to(original_root).as_posix())
        except ValueError:
            continue  # Outside the project, so never part of its history.
    if not relative:
        return None
    return _ProtectedPaths(
        tuple(dict.fromkeys(relative)),
        ignore_case=ops._is_windows_platform()
        or ops._git_config_bool(snapshot_root, "core.ignorecase"),
        unicode_variants=sys.platform == "darwin",
    )


def _failure(ops: SnapshotServices, /, detail: str) -> Exception:
    return ops.WorkspaceSnapshotError(
        f"failed to remove protected paths from the coder snapshot Git history: {detail}"
    )


def _history_git_env(ops: SnapshotServices, /) -> dict[str, str]:
    env = ops._isolated_git_env()
    # Every object must already be local; never fetch a missing one.
    env["GIT_NO_LAZY_FETCH"] = "1"
    return env


def _git_command_name(args: list[str]) -> str:
    skip = False
    for argument in args:
        if skip:
            skip = False
        elif argument == "-c":
            skip = True
        elif not argument.startswith("-"):
            return argument
    return "command"


def _history_git(
    ops: SnapshotServices,
    /,
    cwd: Path,
    args: list[str],
    *,
    input: bytes | None = None,
    allowed: tuple[int, ...] = (0,),
) -> subprocess.CompletedProcess[bytes]:
    completed = subprocess.run(
        [ops._git_executable(cwd), *args],
        cwd=cwd,
        env=_history_git_env(ops),
        input=input,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if completed.returncode not in allowed:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        raise _failure(
            ops,
            f"git {_git_command_name(args)} exited with {completed.returncode}"
            + (f": {detail}" if detail else ""),
        )
    return completed


def _history_mentions(
    ops: SnapshotServices, /, root: Path, protected: _ProtectedPaths
) -> bool:
    # --full-history also walks merge parents that default simplification skips.
    completed = _history_git(
        ops,
        root,
        [
            *protected.git_options(),
            "log",
            "--all",
            "--full-history",
            "--format=%H",
            "-n",
            "1",
            "--",
            *protected.pathspecs(),
        ],
    )
    return bool(completed.stdout.strip())


def _exportable_refs(
    ops: SnapshotServices, /, root: Path
) -> tuple[list[str], tuple[str, ...]]:
    """Branches and tags fast-export can carry, and the tags it cannot."""

    listed = _history_git(
        ops,
        root,
        ["for-each-ref", "--format=%(objecttype) %(refname)", "refs/heads", "refs/tags"],
    ).stdout.decode("utf-8", errors="surrogateescape")
    entries = [line.split(" ", 1) for line in listed.splitlines() if line]
    annotated = [ref for kind, ref in entries if kind == "tag"]
    peeled: dict[str, str] = {}
    if annotated:
        types = _history_git(
            ops,
            root,
            ["cat-file", "--batch-check=%(objecttype)"],
            input="".join(f"{ref}^{{}}\n" for ref in annotated).encode(
                "utf-8", errors="surrogateescape"
            ),
        ).stdout.decode("utf-8", errors="replace").splitlines()
        if len(types) != len(annotated) or any(
            kind not in {"commit", "tree", "blob"} for kind in types
        ):
            raise _failure(ops, "a tag points to a missing object")
        peeled = dict(zip(annotated, types))
    exportable: list[str] = []
    skipped: list[str] = []
    for kind, ref in entries:
        target = peeled.get(ref, kind)
        # fast-export cannot export tags of trees, nor a ref that names a blob
        # directly; those refs are left out of the rewritten history.
        if kind in {"commit", "tag"} and target in {"commit", "blob"}:
            exportable.append(ref)
        else:
            skipped.append(ref)
    return exportable, tuple(skipped)


def _signed_commit_flags(ops: SnapshotServices, /, root: Path) -> list[str]:
    # Newer Git refuses to export signed commits unless told what to do; older Git
    # has no option and always drops commit signatures.
    usage = subprocess.run(
        [ops._git_executable(root), "fast-export", "-h"],
        cwd=root,
        env=_history_git_env(ops),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    return (
        ["--signed-commits=strip"]
        if b"--signed-commits" in usage.stdout + usage.stderr
        else []
    )


def _rewrite_history(
    ops: SnapshotServices,
    /,
    snapshot_root: Path,
    protected: _ProtectedPaths,
    *,
    temp_root: Path,
) -> tuple[str, ...]:
    git_dir = snapshot_root / ".git"
    object_format = (
        _history_git(ops, snapshot_root, ["rev-parse", "--show-object-format"])
        .stdout.decode("ascii", errors="replace")
        .strip()
    )
    refs, skipped = _exportable_refs(ops, snapshot_root)
    head = _history_git(
        ops, snapshot_root, ["symbolic-ref", "-q", "HEAD"], allowed=(0, 1)
    )
    head_ref = (
        head.stdout.decode("utf-8", errors="surrogateescape").strip()
        if head.returncode == 0
        else None
    )
    if head_ref is None:
        detached = (
            _history_git(ops, snapshot_root, ["rev-parse", "--verify", "HEAD^{commit}"])
            .stdout.decode("ascii", errors="replace")
            .strip()
        )
        _history_git(ops, snapshot_root, ["update-ref", _DETACHED_HEAD_REF, detached])
        refs.append(_DETACHED_HEAD_REF)
    flags = [*_EXPORT_FLAGS, *_signed_commit_flags(ops, snapshot_root)]
    removed_blobs = _blobs_only_at_protected_paths(
        ops, snapshot_root, refs, flags, protected
    )
    config_bytes, config_mode = ops._read_regular_file(git_dir / "config")

    work = Path(tempfile.mkdtemp(prefix="history-", dir=temp_root))
    fresh = work / "rewritten.git"
    _history_git(
        ops,
        work,
        [
            "init",
            "-q",
            "--bare",
            "--template=",
            f"--object-format={object_format}",
            str(fresh),
        ],
    )
    commits = _import_filtered_history(
        ops, snapshot_root, fresh, refs, flags, protected, removed_blobs
    )

    def fresh_git(args: list[str]) -> subprocess.CompletedProcess[bytes]:
        return _history_git(ops, fresh, [f"--git-dir={fresh}", *args])

    # The fresh repository is bare, so these updates write no reflogs.
    if head_ref is not None:
        fresh_git(["symbolic-ref", "HEAD", head_ref])
    else:
        new_head = (
            fresh_git(["rev-parse", "--verify", f"{_DETACHED_HEAD_REF}^{{commit}}"])
            .stdout.decode("ascii", errors="replace")
            .strip()
        )
        fresh_git(["update-ref", "--no-deref", "HEAD", new_head])
        fresh_git(["update-ref", "-d", _DETACHED_HEAD_REF])
    imported = int(fresh_git(["rev-list", "--all", "--count"]).stdout.strip() or b"0")
    if imported != commits:
        raise _failure(
            ops, f"the rewritten history has {imported} commits instead of {commits}"
        )
    # Keep the clone's core settings and the re-added remotes.
    ops._atomic_replace_bytes(fresh / "config", config_bytes, config_mode)
    os.replace(git_dir, work / "replaced.git")
    os.replace(fresh, git_dir)
    try:
        ops._remove_path(work)
    except OSError:
        ops._make_tree_owner_writable(work)
        ops._remove_path(work)
    if work.exists() or work.is_symlink():
        raise _failure(ops, "the replaced Git directory could not be removed")
    return skipped


class _StderrTail(threading.Thread):
    """Drain a child's stderr so a full pipe can never stall the pipeline."""

    def __init__(self, stream: BinaryIO) -> None:
        super().__init__(daemon=True)
        self._stream = stream
        self._tail = b""

    def run(self) -> None:
        try:
            while chunk := self._stream.read1(_COPY_CHUNK):  # type: ignore[attr-defined]
                self._tail = (self._tail + chunk)[-_STDERR_TAIL:]
        except (OSError, ValueError):
            return

    def text(self) -> str:
        self.join()
        return self._tail.decode("utf-8", errors="replace").strip()


def _start_git(
    ops: SnapshotServices, /, cwd: Path, args: list[str], *, stdout: int
) -> tuple[subprocess.Popen[bytes], _StderrTail]:
    process = subprocess.Popen(
        [ops._git_executable(cwd), *args],
        cwd=cwd,
        env=_history_git_env(ops),
        stdin=subprocess.PIPE,
        stdout=stdout,
        stderr=subprocess.PIPE,
    )
    assert process.stderr is not None
    errors = _StderrTail(process.stderr)
    errors.start()
    return process, errors


def _stop_git(process: subprocess.Popen[bytes], errors: _StderrTail) -> None:
    # Close our ends of its pipes first. On Windows `git` is usually Git for
    # Windows' launcher, and kill() ends only the launcher: the real git it
    # started keeps stderr open until its input ends or its output breaks.
    for stream in (process.stdin, process.stdout):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass
    if process.poll() is None:
        process.kill()
    process.wait()
    errors.join()
    if process.stderr is not None:
        try:
            process.stderr.close()
        except OSError:
            pass


def _ref_lines(refs: list[str]) -> bytes:
    return "".join(f"{ref}\n" for ref in refs).encode("utf-8", errors="surrogateescape")


def _blobs_only_at_protected_paths(
    ops: SnapshotServices,
    /,
    root: Path,
    refs: list[str],
    flags: list[str],
    protected: _ProtectedPaths,
) -> frozenset[bytes]:
    """Pass 1: a blob is removed only if no other path in the history uses it."""

    export, errors = _start_git(
        ops,
        root,
        # Without data, tags of blobs name unexported objects; they matter only in
        # pass 2, which drops a tag together with its removed blob.
        ["fast-export", "--no-data", "--tag-of-filtered-object=drop", *flags, "--stdin"],
        stdout=subprocess.PIPE,
    )
    assert export.stdin is not None and export.stdout is not None
    scan = _FastExportFilter(export.stdout, None, protected.matches)
    failure: str | None = None
    try:
        export.stdin.write(_ref_lines(refs))
        export.stdin.close()
        scan.run()
        if export.wait() != 0:
            failure = f"git fast-export exited with {export.returncode}"
    except (OSError, _StreamError) as exc:
        failure = f"git fast-export --no-data could not be read: {exc}"
    finally:
        _stop_git(export, errors)
    if failure is not None:
        detail = errors.text()
        raise _failure(ops, failure + (f": {detail}" if detail else ""))
    return frozenset(scan.protected_blobs - scan.kept_blobs)


def _import_filtered_history(
    ops: SnapshotServices,
    /,
    source_root: Path,
    fresh: Path,
    refs: list[str],
    flags: list[str],
    protected: _ProtectedPaths,
    removed_blobs: frozenset[bytes],
) -> int:
    """Pass 2: stream the filtered history into the fresh repository."""

    export, export_errors = _start_git(
        ops, source_root, ["fast-export", *flags, "--stdin"], stdout=subprocess.PIPE
    )
    try:
        importer, import_errors = _start_git(
            ops,
            fresh,
            [f"--git-dir={fresh}", "fast-import", "--quiet", "--done"],
            stdout=subprocess.DEVNULL,
        )
    except OSError:
        _stop_git(export, export_errors)
        raise
    assert export.stdin is not None and export.stdout is not None
    assert importer.stdin is not None
    stream = _FastExportFilter(
        export.stdout, importer.stdin, protected.matches, removed_blobs=removed_blobs
    )
    failure: str | None = None
    try:
        export.stdin.write(_ref_lines(refs))
        export.stdin.close()
        stream.run()
        importer.stdin.close()
        if export.wait() != 0:
            failure = f"git fast-export exited with {export.returncode}"
        elif importer.wait() != 0:
            failure = f"git fast-import exited with {importer.returncode}"
    except (OSError, _StreamError) as exc:
        failure = f"the history stream was interrupted: {exc}"
    finally:
        _stop_git(export, export_errors)
        _stop_git(importer, import_errors)
    if failure is not None:
        details = "; ".join(
            text for text in (export_errors.text(), import_errors.text()) if text
        )
        raise _failure(ops, failure + (f": {details}" if details else ""))
    return stream.commits


class _FastExportFilter:
    """Read a fast-export stream command by command, as fast-import parses it.

    Without a sink this only classifies the blob ids named by file changes (pass 1,
    ``--no-data``). With a sink it writes every command through, minus removed
    blobs, file changes at protected paths and tags of removed objects, and adds the
    original-commit trailer to each commit message (pass 2)."""

    def __init__(
        self,
        source: BinaryIO,
        sink: BinaryIO | None,
        is_protected: Callable[[bytes], bool],
        *,
        removed_blobs: frozenset[bytes] = frozenset(),
    ) -> None:
        self._source = source
        self._sink = sink
        self._is_protected = is_protected
        self._removed_blobs = removed_blobs
        self._pending: bytes | None = None
        self._removed_marks: set[bytes] = set()
        self.protected_blobs: set[bytes] = set()
        self.kept_blobs: set[bytes] = set()
        self.commits = 0

    def run(self) -> None:
        while line := self._line():
            if line == b"blob\n":
                self._blob()
            elif line.startswith(b"commit "):
                self._commit(line)
            elif line.startswith(b"tag "):
                self._tag(line)
            elif line.startswith(b"reset "):
                self._reset(line)
            elif line.startswith(b"feature "):
                self._emit(line)
            elif line == b"done\n":
                self._emit(line)
                if self._line():
                    raise _StreamError("data after the end of the stream")
                return
            else:
                raise _StreamError(f"unexpected command {line[:40]!r}")
        raise _StreamError("the stream ended early")

    def _line(self) -> bytes:
        if self._pending is not None:
            line, self._pending = self._pending, None
            return line
        line = self._source.readline()
        if line and not line.endswith(b"\n"):
            raise _StreamError("truncated command")
        return line

    def _unread(self, line: bytes) -> None:
        self._pending = line if line else None

    def _emit(self, data: bytes) -> None:
        if self._sink is not None:
            self._sink.write(data)

    def _data_size(self, line: bytes) -> int:
        if not line.startswith(b"data ") or line.startswith(b"data <<"):
            raise _StreamError(f"expected data, got {line[:40]!r}")
        return int(line[5:-1])

    def _read(self, size: int) -> bytes:
        data = self._source.read(size)
        if len(data) != size:
            raise _StreamError("truncated data")
        return data

    def _copy(self, size: int, *, keep: bool) -> None:
        while size:
            chunk = self._source.read(min(size, _COPY_CHUNK))
            if not chunk:
                raise _StreamError("truncated data")
            size -= len(chunk)
            if keep:
                self._emit(chunk)

    def _optional_lf(self) -> None:
        # fast-import accepts one LF after data; emitted commands carry their own.
        if self._source.peek(1)[:1] == b"\n":  # type: ignore[attr-defined]
            self._source.read(1)

    def _blob(self) -> None:
        header = [b"blob\n"]
        line = self._line()
        mark = None
        if line.startswith(b"mark "):
            mark = line[5:-1]
            header.append(line)
            line = self._line()
        original = None
        if line.startswith(b"original-oid "):
            original = line[13:-1]
            header.append(line)
            line = self._line()
        size = self._data_size(line)
        if self._removed_blobs and original is None:
            raise _StreamError("a blob has no original id")
        keep = original not in self._removed_blobs
        if keep:
            self._emit(b"".join(header) + line)
        elif mark is not None:
            self._removed_marks.add(mark)
        self._copy(size, keep=keep)
        self._optional_lf()
        if keep:
            self._emit(b"\n")

    def _commit(self, first: bytes) -> None:
        out = [first]
        line = self._line()
        if line.startswith(b"mark "):
            out.append(line)
            line = self._line()
        original = None
        if line.startswith(b"original-oid "):
            original = line[13:-1]
            out.append(line)
            line = self._line()
        if line.startswith(b"author "):
            out.append(line)
            line = self._line()
        if not line.startswith(b"committer "):
            raise _StreamError("a commit has no committer")
        out.append(line)
        line = self._line()
        if line.startswith(b"encoding "):
            out.append(line)
            line = self._line()
        message = self._read(self._data_size(line))
        self._optional_lf()
        if self._sink is not None:
            if original is None:
                raise _StreamError("a commit has no original id")
            message = _with_original_commit_trailer(message, original)
            out.append(b"data %d\n" % len(message))
            out.append(message)
        line = self._line()
        if line.startswith(b"from "):
            out.append(line)
            line = self._line()
        while line.startswith(b"merge "):
            out.append(line)
            line = self._line()
        while line and line != b"\n":
            if line.startswith(b"M "):
                keep = self._file_modify(line)
            elif line.startswith(b"D "):
                keep = not self._is_protected(_unquote_path(line[2:-1]))
            elif line == b"deleteall\n":
                keep = True
            elif line.startswith((b"R ", b"C ", b"N ")):
                raise _StreamError("unexpected rename, copy or note change")
            else:
                self._unread(line)
                break
            if keep:
                out.append(line)
            line = self._line()
        self._emit(b"".join(out) + b"\n")
        self.commits += 1

    def _file_modify(self, line: bytes) -> bool:
        fields = line[:-1].split(b" ", 3)
        if len(fields) != 4:
            raise _StreamError("malformed file change")
        _command, mode, data_ref, raw_path = fields
        protected = self._is_protected(_unquote_path(raw_path))
        if mode == b"160000":
            return not protected  # A submodule commit, not a blob.
        if self._sink is None:
            (self.protected_blobs if protected else self.kept_blobs).add(data_ref)
            return False
        if protected:
            return False
        if data_ref in self._removed_marks:
            raise _StreamError("a kept path uses a removed blob")
        return True

    def _tag(self, first: bytes) -> None:
        out = [first]
        line = self._line()
        mark = None
        if line.startswith(b"mark "):
            mark = line[5:-1]
            out.append(line)
            line = self._line()
        if not line.startswith(b"from "):
            raise _StreamError("a tag has no target")
        target = line[5:-1]
        out.append(line)
        line = self._line()
        if line.startswith(b"original-oid "):
            out.append(line)
            line = self._line()
        if line.startswith(b"tagger "):
            out.append(line)
            line = self._line()
        out.append(line)
        message = self._read(self._data_size(line))
        self._optional_lf()
        if target in self._removed_marks:
            # The tag names removed content: drop it, and any tag of this tag.
            if mark is not None:
                self._removed_marks.add(mark)
            return
        self._emit(b"".join(out) + message + b"\n")

    def _reset(self, first: bytes) -> None:
        out = [first]
        line = self._line()
        target = None
        if line.startswith(b"from "):
            target = line[5:-1]
            out.append(line)
            line = self._line()
        if line != b"\n":
            self._unread(line)
        if target is not None and target in self._removed_marks:
            return
        self._emit(b"".join(out) + b"\n")


def _unquote_path(raw: bytes) -> bytes:
    """Undo Git's C-style path quoting."""

    if not raw.startswith(b'"'):
        return raw
    if len(raw) < 2 or not raw.endswith(b'"'):
        raise _StreamError("malformed quoted path")
    out = bytearray()
    index, end = 1, len(raw) - 1
    while index < end:
        byte = raw[index]
        if byte != 0x5C:
            out.append(byte)
            index += 1
            continue
        escape = raw[index + 1] if index + 1 < end else -1
        if escape in _C_ESCAPES:
            out.append(_C_ESCAPES[escape])
            index += 2
            continue
        digits = raw[index + 1 : index + 4]
        if len(digits) != 3 or any(digit not in b"01234567" for digit in digits):
            raise _StreamError("malformed quoted path")
        out.append(int(digits, 8) & 0xFF)
        index += 4
    return bytes(out)


def _with_original_commit_trailer(message: bytes, original: bytes) -> bytes:
    trailer = ORIGINAL_COMMIT_TRAILER.encode("ascii") + b": " + original + b"\n"
    lines = message.split(b"\n")
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        return b"\n" + trailer  # As git interpret-trailers writes it.
    separator = b"\n" if _ends_with_trailer_block(lines) else b"\n\n"
    return b"\n".join(lines) + separator + trailer


def _ends_with_trailer_block(lines: list[bytes]) -> bool:
    """Mirror Git's trailer-block detection for the message's last paragraph."""

    title_end = len(lines)
    for index, line in enumerate(lines):
        if line.startswith(b"#"):
            continue
        if not line.strip():
            title_end = index
            break
    trailer_lines = non_trailer_lines = continuation_lines = 0
    recognized_prefix = False
    only_spaces = True
    for line in reversed(lines[title_end:]):
        if line.startswith(b"#"):
            non_trailer_lines += continuation_lines
            continuation_lines = 0
            continue
        if not line.strip():
            if only_spaces:
                continue
            non_trailer_lines += continuation_lines
            if recognized_prefix and trailer_lines * 3 >= non_trailer_lines:
                return True
            return bool(trailer_lines and not non_trailer_lines)
        only_spaces = False
        if line.startswith(_GIT_GENERATED_TRAILER_PREFIXES):
            trailer_lines += 1
            continuation_lines = 0
            recognized_prefix = True
        elif _trailer_separator(line) >= 1 and not line[:1].isspace():
            trailer_lines += 1
            continuation_lines = 0
        elif line[:1].isspace():
            continuation_lines += 1
        else:
            non_trailer_lines += 1 + continuation_lines
            continuation_lines = 0
    return False


def _trailer_separator(line: bytes) -> int:
    whitespace_found = False
    for index, byte in enumerate(line):
        if byte == ord(":"):
            return index
        if not whitespace_found and (
            (byte < 0x80 and bytes((byte,)).isalnum()) or byte == ord("-")
        ):
            continue
        if index and byte in b" \t":
            whitespace_found = True
            continue
        break
    return -1


def _purge_unreachable_objects(
    ops: SnapshotServices, /, root: Path, *, repack: bool
) -> None:
    git_dir = root / ".git"
    for relative in ("logs", "ORIG_HEAD", "FETCH_HEAD"):
        ops._remove_path(git_dir / relative)
    pack_dir = git_dir / "objects" / "pack"
    if pack_dir.is_dir() and not ops.is_link_or_reparse(pack_dir):
        # A .keep file protects a pack in the original repository. Here it would
        # exempt the copied pack, unreachable objects included, from the repack.
        for keep in sorted(pack_dir.glob("*.keep")):
            ops._remove_path(keep)
    if repack:
        # Without -l the repack also copies objects borrowed through alternates,
        # so the alternates file can go afterwards.
        _history_git(
            ops, root, ["-c", "repack.writeBitmaps=false", "repack", "-a", "-d", "-q"]
        )
    for relative in (
        "objects/info/alternates",
        "objects/info/http-alternates",
        # Caches that may still describe removed commits or packs.
        "objects/info/commit-graph",
        "objects/info/commit-graphs",
        "objects/pack/multi-pack-index",
    ):
        ops._remove_path(git_dir / relative)
    _history_git(ops, root, ["prune", "--expire=now"])


def _verify_history_is_clean(
    ops: SnapshotServices, /, root: Path, protected: _ProtectedPaths
) -> None:
    git_dir = root / ".git"
    for relative in (
        "objects/info/alternates",
        "objects/info/http-alternates",
        "info/grafts",
        "shallow",
        "logs",
    ):
        path = git_dir / relative
        if path.exists() or path.is_symlink():
            raise _failure(ops, f"unsupported Git metadata remains: {relative}")
    if _history_git(
        ops, root, ["for-each-ref", "--format=%(refname)", "refs/replace"]
    ).stdout.strip():
        raise _failure(ops, "Git replacement refs remain")
    if _history_mentions(ops, root, protected):
        raise _failure(ops, "a reachable commit still contains a protected path")
    fsck = _history_git(
        ops,
        root,
        ["fsck", "--connectivity-only", "--unreachable", "--no-reflogs", "--no-progress"],
    )
    if any(
        line.startswith((b"unreachable ", b"dangling "))
        for line in fsck.stdout.splitlines()
    ):
        raise _failure(ops, "objects that no ref reaches remain")
