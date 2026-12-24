"""Declared protected paths never reach the coder through the snapshot's Git history."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import unicodedata
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

import supervisor.snapshot_history as snapshot_history
import supervisor.workspace_snapshot as workspace_snapshot_module
from supervisor import snapshot_recovery
from supervisor.coder import CoderSession
from supervisor.controller import BelloController
from supervisor.prompts import build_coder_prompt, build_restart_prompt, build_revision_prompt
from supervisor.prompts.supervisor import PROMPTS_ENV_VAR
from supervisor.schemas import BelloConfig
from supervisor.state import StateStore
from supervisor.workspace_snapshot import (
    WorkspaceSnapshotError,
    apply_snapshot_patch,
    create_verification_workspace_snapshot,
    create_workspace_snapshot,
)

PROTECTED = ("hidden/answer.txt", "checks/expected")
SPACE_PATH = "notes with space.txt"
UNICODE_PATH = "ünïcode-名前.txt"
PROTECTED_UNICODE = "checks/expected/résumé answers.txt"
MARKERS = (b"ANSWER-MARKER", b"EXPECTED-MARKER", b"KEY-MARKER")
TRAILER = b"Bello-original-commit: "


def _git(
    root: Path,
    *args: str,
    input: bytes | None = None,
    when: int = 0,
    author: tuple[str, str] = ("Ada Author", "ada@example.com"),
    check: bool = True,
) -> bytes:
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": author[0],
        "GIT_AUTHOR_EMAIL": author[1],
        "GIT_AUTHOR_DATE": f"{1_700_000_000 + when * 3600} +0200",
        "GIT_COMMITTER_NAME": "Cy Committer",
        "GIT_COMMITTER_EMAIL": "cy@example.com",
        "GIT_COMMITTER_DATE": f"{1_700_000_000 + when * 3600 + 60} -0500",
    }
    completed = subprocess.run(
        ["git", *args], cwd=root, env=env, input=input, capture_output=True, check=False
    )
    if check and completed.returncode != 0:
        raise AssertionError(f"git {args} failed: {completed.stderr.decode()}")
    return completed.stdout


def _write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    # Exact bytes: Windows text mode would write "\r\n" and change every blob id.
    path.write_bytes(text.encode("utf-8"))


def _commit(root: Path, message: bytes, *, when: int, config: tuple[str, ...] = (), **kwargs) -> str:
    _git(root, "add", "-A")
    _git(root, *config, "commit", "-q", "--allow-empty", "-F", "-", input=message, when=when, **kwargs)
    return _git(root, "rev-parse", "HEAD").decode().strip()


def _add_unreachable_protected_objects(root: Path, protected_file: str, marker: str) -> None:
    """Objects a local clone copies although no ref the snapshot keeps reaches them."""
    _git(root, "checkout", "-q", "-b", "scratch")
    _write(root, protected_file, f"{marker}-SCRATCH\n")
    _commit(root, b"Scratch work\n", when=20)
    _git(root, "checkout", "-q", "main")
    _git(root, "branch", "-q", "-D", "scratch")
    _write(root, protected_file, f"{marker}-STASH\n")
    _git(root, "stash", "-q", when=21)
    _write(root, protected_file, f"{marker}-STAGED\n")
    _git(root, "add", "--", protected_file)
    _git(root, "reset", "-q", "--", protected_file)
    _git(root, "checkout", "--", protected_file)


def _build_project(root: Path) -> dict[str, str]:
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    for relative, text in {
        "TASK.md": "Implement the task.\n",
        "app.py": "value = 1\n",
        "docs/guide.md": "Guide v1\n",
        "checks/run.sh": "echo run\n",
        "checks/expected-notes.txt": "notes v1\n",
        SPACE_PATH: "space v1\n",
        UNICODE_PATH: "unicode v1\n",
        "hidden/answer.txt": "ANSWER-MARKER-1\n",
        PROTECTED_UNICODE: "EXPECTED-MARKER-1\n",
    }.items():
        _write(root, relative, text)
    commits = {"initial": _commit(root, b"Initial import\n", when=1)}
    _write(root, "app.py", "value = 2\n")
    _write(root, "hidden/answer.txt", "ANSWER-MARKER-2\n")
    commits["tune"] = _commit(root, b"Tune app\n\nLonger body.\n", when=2)
    _git(root, "tag", "-a", "v1.0", "-m", "Release one", when=2)
    _write(root, "hidden/answer.txt", "ANSWER-MARKER-3\n")
    commits["answer_only"] = _commit(root, b"Update answer only\n", when=3)
    _git(root, "checkout", "-q", "-b", "side")
    _write(root, SPACE_PATH, "space v2\n")
    _write(root, PROTECTED_UNICODE, "EXPECTED-MARKER-2\n")
    commits["side"] = _commit(
        root,
        b"Side work\n\nSigned-off-by: Side Person <side@example.com>\n",
        when=4,
        author=("Side Person", "side@example.com"),
    )
    _git(root, "checkout", "-q", "main")
    _write(root, "app.py", "value = 3\n")
    _write(root, UNICODE_PATH, "unicode v2\n")
    _write(root, "checks/expected-notes.txt", "notes v2\n")
    commits["main"] = _commit(root, b"Main work\n", when=5)
    _git(root, "tag", "light")
    _git(root, "merge", "-q", "--no-ff", "--no-edit", "-m", "Merge side work", "side", when=6)
    commits["merge"] = _git(root, "rev-parse", "HEAD").decode().strip()
    _write(root, "app.py", "value = 4\n")
    _write(root, "hidden/answer.txt", "ANSWER-MARKER-4\n")
    commits["latin1"] = _commit(
        root,
        "Café update\n".encode("latin-1"),
        when=7,
        config=("-c", "i18n.commitEncoding=ISO-8859-1"),
    )
    # A tag of a tree cannot pass through fast-export; a tag of a protected blob
    # names removed content.
    _git(root, "tag", "tree-tag", f"{commits['initial']}^{{tree}}")
    _git(root, "tag", "-a", "answer-blob", "-m", "Points at a blob", f"{commits['tune']}:hidden/answer.txt")
    _add_unreachable_protected_objects(root, "hidden/answer.txt", "ANSWER-MARKER")
    return commits


def _protected_blobs(
    root: Path, extra_contents: tuple[str, ...] = (), *, paths: tuple[str, ...] = PROTECTED
) -> set[str]:
    """Every blob a protected path ever held in the original, reachable or not."""
    blobs: set[str] = set()
    for commit in _git(root, "rev-list", "--all").decode().split():
        listing = _git(root, "ls-tree", "-r", "-z", "--full-tree", commit, "--", *paths)
        for entry in filter(None, listing.split(b"\0")):
            blobs.add(entry.split(b"\t", 1)[0].split()[2].decode())
    for text in extra_contents:
        blobs.add(_git(root, "hash-object", "--stdin", input=text.encode()).decode().strip())
    return blobs


def _original_ids(root: Path) -> dict[str, str]:
    """Map every rewritten commit to the single original id its trailer names."""
    listed = _git(
        root,
        "log",
        "--all",
        "--format=%H%x00%(trailers:key=Bello-original-commit,valueonly,separator=%x2C)",
    ).decode()
    baseline = _git(root, "rev-parse", "refs/bello/baseline").decode().strip()
    mapping: dict[str, str] = {}
    for line in filter(None, listed.splitlines()):
        commit, trailers = line.split("\0")
        if commit == baseline:
            assert trailers == ""
            continue
        assert trailers and "," not in trailers, (commit, trailers)
        mapping[commit] = trailers
    return mapping


def _at_or_below_protected(path: str) -> bool:
    return any(path == root or path.startswith(f"{root}/") for root in PROTECTED)


def _tree_entries(root: Path, commit: str) -> list[bytes]:
    listing = _git(root, "ls-tree", "-r", "-z", "--full-tree", commit)
    return sorted(
        entry
        for entry in filter(None, listing.split(b"\0"))
        if not _at_or_below_protected(entry.split(b"\t", 1)[1].decode())
    )


def _assert_same_commit(project: Path, work: Path, new: str, old: str, mapping: dict[str, str]) -> None:
    people = "--format=%an%x00%ae%x00%ad%x00%cn%x00%ce%x00%cd"
    assert _git(work, "log", "-1", "--date=raw", people, new) == _git(
        project, "log", "-1", "--date=raw", people, old
    )
    new_header, new_body = _git(work, "cat-file", "commit", new).split(b"\n\n", 1)
    old_header, old_body = _git(project, "cat-file", "commit", old).split(b"\n\n", 1)
    assert new_body.count(b"Bello-original-commit") == 1
    trailer = TRAILER + old.encode() + b"\n"
    assert new_body.endswith(trailer)
    assert new_body[: -len(trailer)].rstrip(b"\n") == old_body.rstrip(b"\n")
    encoding = [line for line in old_header.splitlines() if line.startswith(b"encoding ")]
    assert [line for line in new_header.splitlines() if line.startswith(b"encoding ")] == encoding
    new_parents = _git(work, "rev-list", "--parents", "-n", "1", new).decode().split()[1:]
    old_parents = _git(project, "rev-list", "--parents", "-n", "1", old).decode().split()[1:]
    assert [mapping[parent] for parent in new_parents] == old_parents
    # Every other file keeps its exact history: same paths, modes and blob ids.
    assert _tree_entries(work, new) == _tree_entries(project, old)
    listing = _git(work, "ls-tree", "-r", "-z", "--full-tree", new)
    assert not any(
        _at_or_below_protected(entry.split(b"\t", 1)[1].decode())
        for entry in filter(None, listing.split(b"\0"))
    )


def _assert_no_protected_objects(
    work: Path,
    blobs: set[str],
    *,
    paths: tuple[str, ...] = PROTECTED,
    markers: tuple[bytes, ...] = MARKERS,
) -> None:
    assert blobs
    for blob in sorted(blobs):
        assert subprocess.run(
            ["git", "cat-file", "-e", blob], cwd=work, capture_output=True, check=False
        ).returncode != 0, blob
    assert _git(work, "log", "--all", "--full-history", "--format=%H", "--", *paths) == b""
    objects = _git(work, "cat-file", "--batch-all-objects", "--batch")
    for marker in markers:
        assert marker not in objects


def _assert_clean_object_store(work: Path) -> None:
    git_dir = work / ".git"
    for relative in ("objects/info/alternates", "logs", "ORIG_HEAD", "FETCH_HEAD", "shallow"):
        assert not (git_dir / relative).exists(), relative
    assert not list((git_dir / "objects" / "pack").glob("*.keep"))
    fsck = subprocess.run(
        ["git", "fsck", "--unreachable", "--no-reflogs"],
        cwd=work,
        capture_output=True,
        check=False,
    )
    assert fsck.returncode == 0, fsck.stderr
    assert fsck.stdout == b""


def test_protected_paths_leave_every_commit_and_object_of_the_snapshot(tmp_path: Path) -> None:
    project = tmp_path / "project"
    commits = _build_project(project)
    blobs = _protected_blobs(
        project,
        ("ANSWER-MARKER-SCRATCH\n", "ANSWER-MARKER-STASH\n", "ANSWER-MARKER-STAGED\n"),
    )
    originals = set(_git(project, "rev-list", "main", "v1.0", "light").decode().split())

    snapshot = create_workspace_snapshot(
        project, project / "TASK.md", declared_grading_roots=PROTECTED
    )
    try:
        work = snapshot.snapshot_root
        assert snapshot.history_rewritten is True
        assert snapshot.history_skipped_tags == ("refs/tags/tree-tag",)
        _assert_no_protected_objects(work, blobs)
        _assert_clean_object_store(work)

        assert _git(work, "symbolic-ref", "HEAD").strip() == b"refs/heads/main"
        assert sorted(_git(work, "for-each-ref", "--format=%(refname)").decode().split()) == [
            "refs/bello/baseline",
            "refs/heads/main",
            "refs/tags/light",
            "refs/tags/v1.0",
        ]
        mapping = _original_ids(work)
        assert len(mapping) == len(originals)
        assert set(mapping.values()) == originals
        assert mapping[_git(work, "rev-parse", "HEAD^").decode().strip()] == commits["latin1"]
        assert mapping[_git(work, "rev-parse", "light").decode().strip()] == commits["main"]
        assert mapping[_git(work, "rev-parse", "v1.0^{commit}").decode().strip()] == commits["tune"]
        # The commit that only touched a protected path stays, now empty.
        answer_only = next(new for new, old in mapping.items() if old == commits["answer_only"])
        assert _git(work, "rev-parse", f"{answer_only}^{{tree}}") == _git(
            work, "rev-parse", f"{answer_only}^^{{tree}}"
        )
        for new, old in mapping.items():
            _assert_same_commit(project, work, new, old, mapping)
        new_tag = _git(work, "cat-file", "tag", "v1.0").split(b"\n")
        old_tag = _git(project, "cat-file", "tag", "v1.0").split(b"\n")
        assert new_tag[1:] == old_tag[1:]  # Same type, name, tagger and message.

        assert not (work / "hidden").exists()
        assert not (work / "checks" / "expected").exists()
        assert (work / "checks" / "expected-notes.txt").read_text(encoding="utf-8") == "notes v2\n"
        assert (work / SPACE_PATH).read_text(encoding="utf-8") == "space v2\n"
        assert (work / UNICODE_PATH).read_text(encoding="utf-8") == "unicode v2\n"
        assert _git(work, "status", "--porcelain") == b""
    finally:
        snapshot.cleanup()


def test_detached_head_stays_detached_on_the_rewritten_commit(tmp_path: Path) -> None:
    project = tmp_path / "project"
    commits = _build_project(project)
    _git(project, "checkout", "-q", "--detach", commits["main"])
    blobs = _protected_blobs(
        project,
        ("ANSWER-MARKER-SCRATCH\n", "ANSWER-MARKER-STASH\n", "ANSWER-MARKER-STAGED\n"),
    )
    originals = set(_git(project, "rev-list", "HEAD", "v1.0", "light").decode().split())

    snapshot = create_workspace_snapshot(
        project, project / "TASK.md", declared_grading_roots=PROTECTED
    )
    try:
        work = snapshot.snapshot_root
        assert snapshot.history_rewritten is True
        assert _git(work, "symbolic-ref", "-q", "HEAD", check=False) == b""
        assert subprocess.run(
            ["git", "symbolic-ref", "-q", "HEAD"], cwd=work, check=False
        ).returncode == 1
        mapping = _original_ids(work)
        assert set(mapping.values()) == originals
        assert mapping[_git(work, "rev-parse", "HEAD^").decode().strip()] == commits["main"]
        assert sorted(_git(work, "for-each-ref", "--format=%(refname)").decode().split()) == [
            "refs/bello/baseline",
            "refs/tags/light",
            "refs/tags/v1.0",
        ]
        # Commits only the original's branches reach are gone together with their blobs.
        _assert_no_protected_objects(work, blobs)
        _assert_clean_object_store(work)
    finally:
        snapshot.cleanup()


def _build_project_without_protected_history(root: Path) -> None:
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _write(root, "TASK.md", "Implement the task.\n")
    _write(root, "app.py", "value = 1\n")
    _commit(root, b"Initial import\n", when=1)
    _write(root, "app.py", "value = 2\n")
    _commit(root, b"Second\n\nSigned-off-by: Ada Author <ada@example.com>\n", when=2)
    _git(root, "tag", "-a", "v1", "-m", "One", when=2)
    _git(root, "tag", "light")
    # The protected file was only ever committed on a branch that is gone now, in a
    # pack the original repository keeps.
    _git(root, "checkout", "-q", "-b", "scratch")
    _write(root, "answers/key.txt", "KEY-MARKER-SCRATCH\n")
    _commit(root, b"Scratch\n", when=3)
    _git(root, "checkout", "-q", "main")
    _git(root, "repack", "-a", "-d", "-q")
    for pack in (root / ".git" / "objects" / "pack").glob("*.pack"):
        pack.with_suffix(".keep").write_text("kept\n", encoding="utf-8")
    _git(root, "branch", "-q", "-D", "scratch")
    _write(root, "answers/key.txt", "KEY-MARKER-STASH\n")
    _git(root, "add", "answers/key.txt")
    _git(root, "stash", "-q", when=4)
    _write(root, "answers/key.txt", "KEY-MARKER-UNTRACKED\n")


def test_history_without_protected_paths_keeps_commit_ids_and_drops_unreachable_objects(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    _build_project_without_protected_history(project)
    # A plain local clone carries the protected content in the kept pack.
    plain = tmp_path / "plain"
    subprocess.run(
        ["git", "clone", "-q", "--no-hardlinks", "--no-checkout", str(project), str(plain)],
        check=True,
        capture_output=True,
    )
    assert list((plain / ".git" / "objects" / "pack").glob("*.keep"))
    assert b"KEY-MARKER-SCRATCH" in _git(plain, "cat-file", "--batch-all-objects", "--batch")

    snapshot = create_workspace_snapshot(
        project, project / "TASK.md", declared_grading_roots=("answers",)
    )
    try:
        work = snapshot.snapshot_root
        assert snapshot.history_rewritten is False
        assert snapshot.history_skipped_tags == ()
        assert _git(work, "rev-parse", "HEAD^") == _git(project, "rev-parse", "main")
        tags = "--format=%(objectname) %(refname)"
        assert _git(work, "for-each-ref", tags, "refs/tags") == _git(
            project, "for-each-ref", tags, "refs/tags"
        )
        assert b"Bello-original-commit" not in _git(work, "log", "--all", "--format=%B")
        objects = _git(work, "cat-file", "--batch-all-objects", "--batch")
        assert b"KEY-MARKER" not in objects
        _assert_clean_object_store(work)
        assert not (work / "answers").exists()
    finally:
        snapshot.cleanup()


def test_repository_without_commits_drops_staged_protected_blobs(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    _git(project, "init", "-q", "-b", "main")
    _write(project, "TASK.md", "Implement the task.\n")
    _write(project, "answers/key.txt", "KEY-MARKER-STAGED\n")
    _git(project, "add", "answers/key.txt")

    snapshot = create_workspace_snapshot(
        project, project / "TASK.md", declared_grading_roots=("answers",)
    )
    try:
        work = snapshot.snapshot_root
        assert snapshot.history_rewritten is False
        assert b"KEY-MARKER" not in _git(work, "cat-file", "--batch-all-objects", "--batch")
        assert _git(work, "rev-list", "--count", "HEAD") == b"1\n"  # Only Bello's baseline.
        _assert_clean_object_store(work)
    finally:
        snapshot.cleanup()


@pytest.mark.parametrize("in_history", [True, False])
def test_borrowed_objects_are_copied_before_alternates_are_removed(
    tmp_path: Path, in_history: bool
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    _git(source, "init", "-q", "-b", "main")
    _write(source, "TASK.md", "Implement the task.\n")
    _write(source, "app.py", "value = 1\n")
    if in_history:
        _write(source, "hidden/answer.txt", "ANSWER-MARKER-BORROWED\n")
    _commit(source, b"Initial import\n", when=1)
    _write(source, "app.py", "value = 2\n")
    _commit(source, b"Second\n", when=2)
    project = tmp_path / "project"
    subprocess.run(
        ["git", "clone", "-q", "--shared", str(source), str(project)],
        check=True,
        capture_output=True,
    )
    assert (project / ".git" / "objects" / "info" / "alternates").is_file()

    snapshot = create_workspace_snapshot(
        project, project / "TASK.md", declared_grading_roots=("hidden/answer.txt",)
    )
    try:
        work = snapshot.snapshot_root
        assert snapshot.history_rewritten is in_history
        _assert_clean_object_store(work)
        assert _git(work, "log", "--format=%s", "HEAD^") == b"Second\nInitial import\n"
        assert _git(work, "show", "HEAD^:app.py") == b"value = 2\n"
        assert b"ANSWER-MARKER" not in _git(work, "cat-file", "--batch-all-objects", "--batch")
    finally:
        snapshot.cleanup()


def test_blob_also_used_by_a_kept_path_stays_available(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    _git(project, "init", "-q", "-b", "main")
    _write(project, "TASK.md", "Implement the task.\n")
    _write(project, "hidden/answer.txt", "SHARED CONTENT\n")
    _write(project, "docs/copy.txt", "SHARED CONTENT\n")
    _commit(project, b"Initial import\n", when=1)
    _write(project, "hidden/answer.txt", "ANSWER-MARKER-ONLY\n")
    _commit(project, b"Second\n", when=2)
    shared = _git(project, "hash-object", "--stdin", input=b"SHARED CONTENT\n").decode().strip()

    snapshot = create_workspace_snapshot(
        project, project / "TASK.md", declared_grading_roots=("hidden/answer.txt",)
    )
    try:
        work = snapshot.snapshot_root
        assert snapshot.history_rewritten is True
        assert _git(work, "rev-parse", "HEAD~2:docs/copy.txt").decode().strip() == shared
        _git(work, "cat-file", "-e", shared)
        assert _git(work, "log", "--all", "--format=%H", "--", "hidden") == b""
        assert b"ANSWER-MARKER" not in _git(work, "cat-file", "--batch-all-objects", "--batch")
        _assert_clean_object_store(work)
    finally:
        snapshot.cleanup()


def _repository_state(root: Path) -> tuple[bytes, bytes, list[bytes]]:
    return (
        (root / ".git" / "HEAD").read_bytes(),
        _git(root, "for-each-ref", "--format=%(objectname) %(refname)"),
        sorted(_git(root, "cat-file", "--batch-all-objects", "--batch-check").splitlines()),
    )


def test_export_applies_work_tree_changes_without_rewritten_commits(tmp_path: Path) -> None:
    project = tmp_path / "project"
    _build_project(project)
    before = _repository_state(project)

    snapshot = create_workspace_snapshot(
        project, project / "TASK.md", declared_grading_roots=PROTECTED
    )
    try:
        work = snapshot.snapshot_root
        (work / "app.py").write_text("value = 5\n", encoding="utf-8")
        _git(work, "commit", "-q", "-am", "Coder change", when=30)
        snapshot_commits = _git(work, "rev-list", "--all").decode().split()

        result = apply_snapshot_patch(snapshot)

        assert result.changed_paths == ("app.py",)
        assert (project / "app.py").read_text(encoding="utf-8") == "value = 5\n"
        assert (project / "hidden" / "answer.txt").read_text(encoding="utf-8") == "ANSWER-MARKER-4\n"
        assert _repository_state(project) == before
        for commit in snapshot_commits:
            assert subprocess.run(
                ["git", "cat-file", "-e", commit], cwd=project, capture_output=True, check=False
            ).returncode != 0
    finally:
        snapshot.cleanup()


def test_verification_snapshot_of_a_rewritten_coder_snapshot(tmp_path: Path) -> None:
    project = tmp_path / "project"
    _build_project(project)
    snapshot = create_workspace_snapshot(
        project, project / "TASK.md", declared_grading_roots=PROTECTED
    )
    try:
        (snapshot.snapshot_root / "app.py").write_text("value = 5\n", encoding="utf-8")
        verification = create_verification_workspace_snapshot(
            snapshot.snapshot_root, source_snapshot=snapshot
        )
        try:
            review = verification.snapshot_root
            assert _git(review, "rev-parse", "HEAD") == _git(snapshot.snapshot_root, "rev-parse", "HEAD")
            assert (review / "app.py").read_text(encoding="utf-8") == "value = 5\n"
            objects = _git(review, "cat-file", "--batch-all-objects", "--batch")
            for marker in MARKERS:
                assert marker not in objects
            verification.assert_submission_unchanged()
        finally:
            verification.cleanup()
    finally:
        snapshot.cleanup()


def test_recovery_authority_restores_the_history_flag_and_reads_older_records(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    _build_project(project)
    (project / ".supervisor").mkdir()
    snapshot = create_workspace_snapshot(
        project, project / "TASK.md", declared_grading_roots=PROTECTED
    )
    try:
        run_id = str(uuid4())
        authority = project / ".supervisor" / "controller" / "snapshot.json"
        digest = snapshot_recovery.persist_snapshot_authority(snapshot, authority, run_id=run_id)
        assert json.loads(authority.read_bytes())["history_rewritten"] is True
        snapshot.close_windows_runtime_controls()
        restored = snapshot_recovery.restore_snapshot_authority(
            authority, run_id=run_id, expected_digest=digest, project_root=project
        )
        try:
            assert restored.history_rewritten is True
            assert snapshot_recovery._authority_signature(restored) == snapshot_recovery._authority_signature(
                snapshot
            )
        finally:
            restored.close_windows_runtime_controls()

        # A record written before this field existed still restores.
        record = json.loads(authority.read_bytes())
        del record["history_rewritten"]
        data = snapshot_recovery._json_bytes(record)
        authority.write_bytes(data)
        older = snapshot_recovery.restore_snapshot_authority(
            authority,
            run_id=run_id,
            expected_digest=snapshot_recovery._digest(data),
            project_root=project,
        )
        try:
            assert older.history_rewritten is False
        finally:
            older.close_windows_runtime_controls()
    finally:
        snapshot.cleanup()


def test_failed_purge_verification_fails_closed_and_removes_the_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    _build_project_without_protected_history(project)
    temp_roots: list[Path] = []
    strip = workspace_snapshot_module._strip_protected_history

    def record_temp_root(*args, **kwargs):
        temp_roots.append(kwargs["temp_root"])
        return strip(*args, **kwargs)

    monkeypatch.setattr(workspace_snapshot_module, "_strip_protected_history", record_temp_root)
    monkeypatch.setattr(snapshot_history, "_purge_unreachable_objects", lambda *args, **kwargs: None)

    with pytest.raises(WorkspaceSnapshotError, match="unsupported Git metadata remains: logs"):
        create_workspace_snapshot(project, project / "TASK.md", declared_grading_roots=("answers",))
    assert len(temp_roots) == 1
    assert not temp_roots[0].exists()


def test_interrupted_history_stream_fails_closed_and_removes_the_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    _build_project(project)
    temp_roots: list[Path] = []
    strip = workspace_snapshot_module._strip_protected_history

    def record_temp_root(*args, **kwargs):
        temp_roots.append(kwargs["temp_root"])
        return strip(*args, **kwargs)

    def broken_blob(self):
        raise snapshot_history._StreamError("injected stream failure")

    monkeypatch.setattr(workspace_snapshot_module, "_strip_protected_history", record_temp_root)
    # Only the second pass carries blobs, so fast-export and fast-import both run.
    monkeypatch.setattr(snapshot_history._FastExportFilter, "_blob", broken_blob)

    with pytest.raises(WorkspaceSnapshotError, match="history stream was interrupted: injected"):
        create_workspace_snapshot(project, project / "TASK.md", declared_grading_roots=PROTECTED)
    assert len(temp_roots) == 1
    assert not temp_roots[0].exists()


@pytest.mark.skipif(
    os.name == "nt", reason="Windows' git is Git for Windows' launcher already; the test above runs through it"
)
def test_interrupted_history_stream_also_stops_git_behind_a_launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Like Git for Windows' launcher: git runs as its child, and killing the
    # launcher leaves the real git holding the pipes.
    launcher = tmp_path / "bin" / "git"
    launcher.parent.mkdir()
    launcher.write_text(f'#!/bin/sh\n"{shutil.which("git")}" "$@"\nstatus=$?\nexit $status\n', encoding="utf-8")
    launcher.chmod(0o755)
    monkeypatch.setenv("PATH", f"{launcher.parent}{os.pathsep}{os.environ['PATH']}")
    project = tmp_path / "project"
    _build_project(project)

    def broken_blob(self):
        raise snapshot_history._StreamError("injected stream failure")

    monkeypatch.setattr(snapshot_history._FastExportFilter, "_blob", broken_blob)
    outcome: list[BaseException] = []

    def create() -> None:
        try:
            create_workspace_snapshot(project, project / "TASK.md", declared_grading_roots=PROTECTED)
        except BaseException as exc:
            outcome.append(exc)

    worker = threading.Thread(target=create, daemon=True)
    worker.start()
    worker.join(120)
    assert not worker.is_alive(), "the snapshot waited for git behind its launcher"
    [error] = outcome
    assert isinstance(error, WorkspaceSnapshotError)
    assert "history stream was interrupted: injected" in str(error)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS precomposes Unicode file names")
def test_decomposed_protected_name_in_history_matches_a_precomposed_declaration(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    _git(project, "init", "-q", "-b", "main")
    _write(project, "TASK.md", "Implement the task.\n")
    decomposed = unicodedata.normalize("NFD", "hidden/résumé.txt")
    _write(project, decomposed, "ANSWER-MARKER-NFD\n")
    _git(project, "-c", "core.precomposeunicode=false", "add", "-A")
    _git(project, "commit", "-q", "-m", "Initial import", when=1)
    stored = _git(project, "-c", "core.quotepath=false", "ls-files").decode()
    assert unicodedata.normalize("NFD", "résumé") in stored

    snapshot = create_workspace_snapshot(
        project,
        project / "TASK.md",
        declared_grading_roots=(unicodedata.normalize("NFC", "hidden/résumé.txt"),),
    )
    try:
        assert snapshot.history_rewritten is True
        assert b"ANSWER-MARKER" not in _git(
            snapshot.snapshot_root, "cat-file", "--batch-all-objects", "--batch"
        )
    finally:
        snapshot.cleanup()


def test_case_insensitive_clone_matches_a_differently_cased_declaration(tmp_path: Path) -> None:
    project = tmp_path / "project"
    _build_project(project)
    if _git(project, "config", "--bool", "core.ignorecase", check=False).strip() != b"true":
        pytest.skip("the project filesystem is case-sensitive")

    snapshot = create_workspace_snapshot(
        project, project / "TASK.md", declared_grading_roots=("HIDDEN/Answer.TXT",)
    )
    try:
        assert snapshot.history_rewritten is True
        _assert_no_protected_objects(
            snapshot.snapshot_root,
            _protected_blobs(
                project,
                ("ANSWER-MARKER-SCRATCH\n", "ANSWER-MARKER-STASH\n"),
                paths=("hidden/answer.txt",),
            ),
            paths=("hidden/answer.txt",),
            markers=(b"ANSWER-MARKER",),
        )
    finally:
        snapshot.cleanup()


def test_controller_logs_the_rewrite_and_tells_the_coder(tmp_path: Path) -> None:
    project = tmp_path / "project"
    _build_project(project)
    controller = BelloController(
        project, task_path=project / "TASK.md", declared_grading_roots=PROTECTED
    )
    controller.initialize_state()
    controller._prepare_coder_workspace()
    snapshot = controller._coder_snapshot
    try:
        assert controller._active_history_rewritten() is True
        entries = [
            json.loads(line)
            for line in (controller.store.state_dir / "log.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        created = [entry for entry in entries if entry.get("type") == "coder_workspace_snapshot_created"]
        assert created[-1]["history_rewritten"] is True
        assert created[-1]["history_skipped_tags"] == ["refs/tags/tree-tag"]
    finally:
        snapshot.cleanup()


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (b"Subject only\n", b"Subject only\n\nBello-original-commit: abc\n"),
        (b"Fix: subject\n", b"Fix: subject\n\nBello-original-commit: abc\n"),
        (b"Subject\n\nBody text.\n\n\n", b"Subject\n\nBody text.\n\nBello-original-commit: abc\n"),
        (
            b"Subject\n\nBody.\n\nSigned-off-by: A <a@example.com>\n",
            b"Subject\n\nBody.\n\nSigned-off-by: A <a@example.com>\nBello-original-commit: abc\n",
        ),
        (
            b"Subject\n\nKey: value\n  continued\n",
            b"Subject\n\nKey: value\n  continued\nBello-original-commit: abc\n",
        ),
        (b"Subject\n\nBody\nKey: value\n", b"Subject\n\nBody\nKey: value\n\nBello-original-commit: abc\n"),
        (b"", b"\nBello-original-commit: abc\n"),
    ],
)
def test_original_commit_trailer_follows_git_trailer_rules(
    tmp_path: Path, message: bytes, expected: bytes
) -> None:
    rewritten = snapshot_history._with_original_commit_trailer(message, b"abc")
    assert rewritten == expected
    parsed = _git(tmp_path, "interpret-trailers", "--parse", input=rewritten)
    assert parsed.splitlines()[-1] == b"Bello-original-commit: abc"


def test_quoted_fast_export_paths_are_unquoted() -> None:
    unquote = snapshot_history._unquote_path
    assert unquote(b"plain/path.txt") == b"plain/path.txt"
    assert unquote(b'"with space.txt"') == b"with space.txt"
    assert unquote(b'"\\303\\274n\\303\\257.txt"') == "ünï.txt".encode()
    assert unquote(b'"tab\\there \\"quoted\\" \\\\ back"') == b'tab\there "quoted" \\ back'
    with pytest.raises(snapshot_history._StreamError):
        unquote(b'"unterminated')


@pytest.mark.parametrize("builder", [build_coder_prompt, build_restart_prompt, build_revision_prompt])
def test_history_note_appears_only_for_a_rewritten_history(tmp_path: Path, builder) -> None:
    task = tmp_path / "TASK.md"
    task.write_text("# Task\n", encoding="utf-8")
    args = (task, "Fix the defect") if builder is build_revision_prompt else (task,)
    plain = builder(*args)
    noted = builder(*args, history_rewritten=True)
    assert "Bello-original-commit" not in plain
    added = [line for line in noted.splitlines() if line not in plain.splitlines()]
    assert len(added) == 1
    note = added[0]
    assert "commit ids" in note and "original repository" in note
    assert "`Bello-original-commit: <original id>`" in note
    for word in ("hidden", "grading", "protected", "integrity", "secret", "removed"):
        assert word not in note.lower()
    assert noted.replace(f"\n\n{note}", "") == plain
    assert noted.endswith("When complete, output BELLO_READY_FOR_REVIEW on its own line.")


def test_custom_prompt_without_history_placeholder_gets_the_note_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts = tmp_path / "prompts.toml"
    prompts.write_text(
        "[coder_initial]\ntemplate = '''initial {task_path}'''\n"
        "[coder_restart]\ntemplate = '''restart {task_path}'''\n"
        "[coder_revision]\ntemplate = '''revision {task_path}: {reviewer_feedback}'''\n",
        encoding="utf-8",
    )
    task = tmp_path / "TASK.md"
    task.write_text("# Task\n", encoding="utf-8")
    monkeypatch.setenv(PROMPTS_ENV_VAR, str(prompts))
    for prompt, tail in (
        (build_coder_prompt(task, history_rewritten=True), f"initial {task.resolve()}"),
        (build_restart_prompt(task, history_rewritten=True), f"restart {task.resolve()}"),
        (build_revision_prompt(task, "fix it", history_rewritten=True), f"revision {task.resolve()}: fix it"),
    ):
        note, separator, rest = prompt.partition("\n\n")
        assert note.startswith("Git note: commit ids in this workspace differ")
        assert rest == tail
    assert build_coder_prompt(task) == f"initial {task.resolve()}"


@pytest.mark.parametrize("history_rewritten", [False, True])
async def test_coder_session_prompts_follow_the_snapshot_history(
    tmp_path: Path, history_rewritten: bool
) -> None:
    store = StateStore(tmp_path)
    store.initialize_bello(BelloConfig(project_root=str(tmp_path), task_path="TASK.md"), overwrite=True)
    client = SimpleNamespace(
        thread_start=AsyncMock(return_value={"thread": {"id": "coder"}}),
        turn_start=AsyncMock(return_value={"turn": {"id": "turn", "status": "completed"}}),
    )
    coder = CoderSession(
        client,
        store,
        tmp_path,
        tmp_path / "TASK.md",
        history_rewritten=history_rewritten,
    )
    coder.thread_id = "coder"
    await coder.start_initial_turn()
    await coder.start_restart_turn()
    await coder.start_revision_turn("Check the edge case.", persist_state=False)
    texts = [call.args[0]["input"][0]["text"] for call in client.turn_start.call_args_list]
    assert len(texts) == 3
    for text in texts:
        assert ("Bello-original-commit: <original id>" in text) is history_rewritten
