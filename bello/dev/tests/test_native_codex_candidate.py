"""Source-candidate identity is separate from published installers and proofs."""
import json
import os
from pathlib import Path
import subprocess
import tomllib

import pytest

from scripts import prepare_native_codex_candidate as candidate
from scripts import prepare_native_codex_windows as legacy


@pytest.fixture
def input_root(tmp_path):
    root = tmp_path / "inputs"
    for name in candidate.INPUTS:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        # A canonical LF fixture avoids accidentally converting native CRLF to
        # CRCRLF in the explicit transport-normalization test below.
        path.write_bytes(b"fixture input\n")
    return root


def test_candidate_identity_is_source_only_and_preserves_legacy_version(input_root):
    report = candidate.identity(input_root)
    assert report["schema"] == "bello.native-codex-source-candidate.v1"
    assert report["version"] == "0.177.4"
    assert report["upstream_revision"] == "50c90d2e9294930c2a5ee77eb106498f1e2a096e"
    assert report["published"] is False
    assert report["qualification"] == "source-only; native build and proofs required"
    assert "binary_sha256" not in report
    assert "url" not in json.dumps(report)
    assert legacy.VERSION == "0.155.1"
    assert legacy.UPSTREAM_REVISION == "be2951ea34f0d295ed0becf97079f92fa5f6950e"
    assert candidate.identity(input_root) == report


@pytest.mark.parametrize("name", candidate.INPUTS)
def test_every_preparation_input_changes_source_identity(input_root, name):
    before = candidate.identity(input_root)
    path = input_root / name
    path.write_text(path.read_text() + "changed\n")
    assert candidate.identity(input_root)["source_key"] != before["source_key"]


def test_identity_normalizes_crlf_transport_only(input_root):
    before = candidate.identity(input_root)
    patch = input_root / candidate.PATCH
    patch.write_bytes(patch.read_bytes().replace(b"\n", b"\r\n"))
    assert candidate.identity(input_root) == before


def test_identity_preserves_extra_carriage_return_as_content(input_root):
    before = candidate.identity(input_root)
    patch = input_root / candidate.PATCH
    patch.write_bytes(patch.read_bytes().replace(b"\n", b"\r\r\n"))
    assert candidate.identity(input_root) != before


def test_missing_patch_cannot_produce_an_identity(input_root):
    (input_root / candidate.PATCH).unlink()
    with pytest.raises(FileNotFoundError):
        candidate.identity(input_root)


@pytest.mark.skipif(os.name == "nt", reason="symlink creation requires Windows privileges")
def test_linked_input_is_not_accepted(input_root, tmp_path):
    path = input_root / candidate.PATCH
    path.unlink()
    target = tmp_path / "external.patch"
    target.write_text("outside")
    path.symlink_to(target)
    with pytest.raises(ValueError, match="regular file"):
        candidate.identity(input_root)


def test_directory_is_not_accepted_as_patch(input_root):
    path = input_root / candidate.PATCH
    path.unlink()
    path.mkdir()
    with pytest.raises(ValueError, match="regular file"):
        candidate.identity(input_root)


def test_lock_normalization_candidate_and_legacy_are_distinct():
    original = ('version = 4\n\n[[package]]\nname = "codex-core"\nversion = "0.0.0"\n'
                'dependencies = ["sha2 0.10.9"]\n\n[[package]]\nname = "external"\n'
                'version = "0.0.0"\nsource = "registry+pinned"\nchecksum = "abc"\n'
                '\n[[package]]\nname = "already-versioned"\nversion = "9.8.7"\n')
    updated = legacy.normalize_workspace_versions(original, version=candidate.VERSION)
    packages = tomllib.loads(updated)["package"]
    assert packages[0]["version"] == "0.177.4"
    assert packages[1:] == tomllib.loads(original)["package"][1:]
    assert legacy.normalize_workspace_versions(updated, version=candidate.VERSION) == updated
    assert tomllib.loads(legacy.normalize_workspace_versions(original))["package"][0]["version"] == "0.155.1"


@pytest.mark.parametrize("version", ["latest", "0.161", '0.161.0"\ninvalid = true'])
def test_lock_normalization_rejects_non_release_version(version):
    with pytest.raises(ValueError, match="exact release version"):
        legacy.normalize_workspace_versions("version = 4\n", version=version)


@pytest.mark.parametrize("revision,dirty", [
    ("be2951ea34f0d295ed0becf97079f92fa5f6950e", ""),
    ("a" * 40, ""),  # A tar archive's locally created Git commit is not upstream.
    (candidate.UPSTREAM_REVISION, " M file.txt\n"),
])
def test_candidate_refuses_wrong_or_dirty_source(input_root, tmp_path, monkeypatch, revision, dirty):
    replies = iter([revision, dirty])
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **k: next(replies))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("must not apply patch"))
    with pytest.raises(ValueError):
        candidate.prepare(tmp_path / "source", root=input_root)


@pytest.mark.parametrize("crlf", [False, True])
def test_candidate_preparation_with_real_git_preserves_patch_and_external_dependencies(
        input_root, tmp_path, monkeypatch, crlf):
    source = tmp_path / "source"
    (source / "codex-rs").mkdir(parents=True)

    def git(*args):
        return subprocess.check_output(["git", "-C", str(source), *args], text=True)

    git("init", "--quiet")
    git("config", "core.autocrlf", "false")
    lock = source / "codex-rs/Cargo.lock"
    lock.write_text('version = 4\n\n[[package]]\nname = "codex-core"\nversion = "0.0.0"\ndependencies = []\n'
                    '\n[[package]]\nname = "external"\nversion = "0.0.0"\nsource = "registry+pinned"\n',
                    encoding="utf-8", newline="\n")
    (source / "file.txt").write_bytes(b"before\n\ncontext\n")
    for name, markers in {**candidate.ROOT_ROUNDTRIP_SOURCE_MARKERS, **candidate.CONTEXT_SOURCE_MARKERS}.items():
        target = source / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\n".join(markers) + "\n", encoding="utf-8", newline="\n")
    git("add", ".")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "--quiet", "-m", "fixture")
    monkeypatch.setattr(candidate, "UPSTREAM_REVISION", git("rev-parse", "HEAD").strip())
    payload = (b"diff --git a/file.txt b/file.txt\n--- a/file.txt\n+++ b/file.txt\n"
               b"@@ -1,3 +1,3 @@\n-before\n+after\n\n context\n"
               b"diff --git a/codex-rs/Cargo.lock b/codex-rs/Cargo.lock\n"
               b"--- a/codex-rs/Cargo.lock\n+++ b/codex-rs/Cargo.lock\n"
               b'@@ -3,5 +3,5 @@\n [[package]]\n name = "codex-core"\n version = "0.0.0"\n'
               b'-dependencies = []\n+dependencies = ["external"]\n \n')
    if crlf:
        payload = payload.replace(b"\n", b"\r\n")
    patch = input_root / candidate.PATCH
    patch.write_bytes(payload)
    report = candidate.prepare(source, root=input_root)
    assert report == candidate.identity(input_root)
    assert report["version"] == "0.177.4"
    assert (source / "file.txt").read_text() == "after\n\ncontext\n"
    packages = tomllib.loads(lock.read_text())["package"]
    assert packages[0]["version"] == "0.177.4"
    assert packages[0]["dependencies"] == ["external"]
    assert packages[1]["version"] == "0.0.0"
    assert patch.read_bytes() == payload
    with pytest.raises(ValueError, match="fresh upstream"):
        candidate.prepare(source, root=input_root)


def test_candidate_reports_inputs_changing_during_application(input_root, tmp_path, monkeypatch):
    def apply(*args, **kwargs):
        assert kwargs == {"expected_revision": candidate.UPSTREAM_REVISION, "version": candidate.VERSION}
        (input_root / candidate.PATCH).write_text("changed during preparation")
    monkeypatch.setattr(legacy, "prepare", apply)
    with pytest.raises(ValueError, match="inputs changed"):
        candidate.prepare(tmp_path / "source", root=input_root)


@pytest.mark.parametrize("missing", [
    (name, marker) for name, markers in candidate.ROOT_ROUNDTRIP_SOURCE_MARKERS.items()
    for marker in markers
])
def test_candidate_source_requires_root_normalizer_strict_guard_and_rust_tests(tmp_path, missing):
    for name, markers in candidate.ROOT_ROUNDTRIP_SOURCE_MARKERS.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(markers) + "\n", encoding="utf-8", newline="\n")
    candidate.verify_root_roundtrip_source(tmp_path)
    name, marker = missing
    path = tmp_path / name
    path.write_text(path.read_text().replace(marker, "removed"), encoding="utf-8", newline="\n")
    with pytest.raises(ValueError, match="source contract is incomplete"):
        candidate.verify_root_roundtrip_source(tmp_path)


@pytest.mark.parametrize("missing", [
    (name, marker) for name, markers in candidate.CONTEXT_SOURCE_MARKERS.items()
    for marker in markers
])
def test_candidate_context_source_requires_opt_in_routing_and_snapshot_guard(tmp_path, missing):
    for name, markers in candidate.CONTEXT_SOURCE_MARKERS.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(markers) + "\n", encoding="utf-8", newline="\n")
    candidate.verify_context_source(tmp_path)
    name, marker = missing
    path = tmp_path / name
    path.write_text(path.read_text().replace(marker, "removed"), encoding="utf-8", newline="\n")
    with pytest.raises(ValueError, match="context source contract is incomplete"):
        candidate.verify_context_source(tmp_path)


@pytest.mark.parametrize("forbidden", [
    (name, marker) for name, markers in candidate.CONTEXT_FORBIDDEN_SOURCE_MARKERS.items()
    for marker in markers
])
def test_candidate_context_source_rejects_old_estimate_admission_gates(tmp_path, forbidden):
    for name, markers in candidate.CONTEXT_SOURCE_MARKERS.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(markers) + "\n", encoding="utf-8", newline="\n")
    candidate.verify_context_source(tmp_path)
    name, marker = forbidden
    path = tmp_path / name
    path.write_text(path.read_text() + marker + "\n", encoding="utf-8", newline="\n")
    with pytest.raises(ValueError, match="removed estimate admission gate"):
        candidate.verify_context_source(tmp_path)


@pytest.mark.skipif(os.name == "nt", reason="symlink creation requires Windows privileges")
def test_candidate_context_source_rejects_linked_source(tmp_path):
    for name, markers in candidate.CONTEXT_SOURCE_MARKERS.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(markers) + "\n", encoding="utf-8", newline="\n")
    path = tmp_path / "codex-rs/core/src/bello_compact.rs"
    target = tmp_path / "external-context.rs"
    path.rename(target)
    path.symlink_to(target)
    with pytest.raises(ValueError, match="regular file"):
        candidate.verify_context_source(tmp_path)


def test_candidate_v8_pins_cover_each_target_and_reject_other_bytes(tmp_path, monkeypatch):
    assert candidate.V8_RELEASE == "rusty-v8-v152.2.0"
    assert set(candidate.V8_ARTIFACT_SHA256) == {"linux-x64", "windows-x64", "darwin-arm64"}
    for files in candidate.V8_ARTIFACT_SHA256.values():
        assert len(files) == 2
        assert all(len(digest) == 64 and int(digest, 16) >= 0 for digest in files.values())
    # The 0.155.1 recipe keeps its own v150.4.0 pins.
    assert legacy.V8_HASHES != candidate.V8_ARTIFACT_SHA256["windows-x64"]
    directory = tmp_path / "v8"
    directory.mkdir()
    for name in candidate.V8_ARTIFACT_SHA256["darwin-arm64"]:
        (directory / name).write_bytes(b"synthetic, not the pinned artifact\n")
    with pytest.raises(ValueError, match="checksum mismatch"):
        candidate.verify_v8("darwin-arm64", directory)
    with pytest.raises(ValueError, match="target"):
        candidate.verify_v8("linux-arm64", directory)
    pins = {name: legacy.sha256(directory / name) for name in candidate.V8_ARTIFACT_SHA256["darwin-arm64"]}
    monkeypatch.setitem(candidate.V8_ARTIFACT_SHA256, "darwin-arm64", pins)
    candidate.verify_v8("darwin-arm64", directory)
