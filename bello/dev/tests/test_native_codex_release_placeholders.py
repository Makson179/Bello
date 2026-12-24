"""The promoted 0.177.4 helper ledger names exactly the published release that the installer pins."""
import json
import re
from pathlib import Path

import pytest

from scripts import prepare_native_codex_candidate as candidate
from scripts import release_native_codex_candidate as release
from scripts.installed_wheel_default_smoke.prepare import verifier
from supervisor.runtime import native_codex_install as installer

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "dev" / "scripts" / f"native-codex-{candidate.VERSION}-qualified-release.json"
RELEASE = "https://github.com/Makson179/Bello/releases/download/native-codex-0.177.4-20261217-xz/"
HELPER_SOURCE = "6ccedaa0f7bdd009e9bf6dae3d6c8f959423bb7b"


def _values(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from _values(item)
    else:
        yield value


def test_promoted_ledger_names_the_published_release_without_placeholders():
    text = LEDGER.read_text(encoding="utf-8")
    ledger = json.loads(text)
    assert "PLACEHOLDER" not in text
    assert set(ledger) == {"schema", "helper_source_sha", "targets"}
    assert ledger["schema"] == "bello.qualified-helper-release.v1"
    assert ledger["helper_source_sha"] == HELPER_SOURCE
    assert set(ledger["targets"]) == set(release.TARGETS)
    for target, entry in ledger["targets"].items():
        system, _, rust_target = release.profile(target)
        assert entry["bundle"]["url"] == f"{RELEASE}bello-native-codex-{candidate.VERSION}-{rust_target}.tar.xz"
        # The ledger names exactly the payload the installer accepts.
        assert set(entry["files"]) == installer._bundle_files(system) - {"selection-manifest.json"}
        assert set(entry["release_provenance"]) == {"build_receipt_sha256", "qualification_sha256", "worker_sha256"}
        hashes = [value for value in _values(entry) if value != entry["bundle"]["url"]]
        assert hashes and all(re.fullmatch(r"[0-9a-f]{64}", value) for value in hashes)


@pytest.mark.parametrize("target", release.TARGETS)
def test_installed_wheel_gate_accepts_the_promoted_ledger(target):
    published = json.loads(LEDGER.read_text(encoding="utf-8"))
    entry = published["targets"][target]
    ledger = {"schema": "bello.installed-wheel-delivery-ledger.v1", "target": target,
              "product_source_sha": "0" * 40, "wheel_sha256": "0" * 64,
              "helper_source_sha": published["helper_source_sha"], "bundle": entry["bundle"], "files": entry["files"]}
    verifier().validate_ledger(ledger)
    # Placeholder pins still fail closed.
    ledger["bundle"] = {**entry["bundle"], "archive_sha256": "PLACEHOLDER-sha256"}
    with pytest.raises(ValueError, match="Invalid bundle hash"):
        verifier().validate_ledger(ledger)
    ledger["bundle"], ledger["files"] = entry["bundle"], {**entry["files"], "BUILD-INFO": "PLACEHOLDER-sha256"}
    with pytest.raises(ValueError, match="Invalid helper file identity"):
        verifier().validate_ledger(ledger)


@pytest.mark.parametrize("table", ["BUNDLES", "ASYNC_BUNDLES"])
def test_installer_pins_the_promoted_release(table):
    bundles = getattr(installer, table)
    ledger = json.loads(LEDGER.read_text(encoding="utf-8"))
    assert release.PUBLISHED_VERSION == candidate.VERSION == "0.177.4"
    assert set(bundles) == {release.profile(target)[:2] for target in release.TARGETS}
    for target in release.TARGETS:
        assert bundles[release.profile(target)[:2]].__dict__ == ledger["targets"][target]["bundle"]
