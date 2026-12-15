"""The 0.177.4 helper ledger stays an explicit placeholder until a real release exists."""
import json
from pathlib import Path

import pytest

from scripts import prepare_native_codex_candidate as candidate
from scripts import release_native_codex_candidate as release
from scripts.installed_wheel_default_smoke.prepare import verifier
from supervisor.runtime import native_codex_install as installer

ROOT = Path(__file__).resolve().parents[1]
LEDGER = ROOT / "scripts" / f"native-codex-{candidate.VERSION}-qualified-release.json"


def _values(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from _values(item)
    else:
        yield value


def test_candidate_ledger_is_marked_and_has_no_real_looking_pin():
    ledger = json.loads(LEDGER.read_text(encoding="utf-8"))
    assert ledger["schema"] == "bello.qualified-helper-release.v1"
    assert ledger["status"].startswith("PLACEHOLDER:")
    assert set(ledger["targets"]) == set(release.TARGETS)
    pins = [ledger["helper_source_sha"]]
    for target, entry in ledger["targets"].items():
        system, _, rust_target = release.profile(target)
        assert entry["bundle"]["url"].endswith(f"/bello-native-codex-{candidate.VERSION}-{rust_target}.tar.gz")
        # The template names exactly the payload the installer accepts.
        assert set(entry["files"]) == installer._bundle_files(system) - {"selection-manifest.json"}
        pins.extend(_values(entry))
    assert pins and all("PLACEHOLDER" in str(value) for value in pins)


@pytest.mark.parametrize("target", release.TARGETS)
def test_installed_wheel_gate_rejects_the_placeholder_ledger(target):
    entry = json.loads(LEDGER.read_text(encoding="utf-8"))["targets"][target]
    ledger = {"schema": "bello.installed-wheel-delivery-ledger.v1", "target": target,
              "product_source_sha": "0" * 40, "wheel_sha256": "0" * 64,
              "helper_source_sha": "a" * 40, "bundle": entry["bundle"], "files": entry["files"]}
    # Even with every other identity valid, placeholder pins fail closed.
    with pytest.raises(ValueError, match="Invalid bundle hash"):
        verifier().validate_ledger(ledger)
    ledger["bundle"] = {**entry["bundle"], "archive_sha256": "1" * 64, "manifest_sha256": "2" * 64}
    with pytest.raises(ValueError, match="Invalid helper file identity"):
        verifier().validate_ledger(ledger)


@pytest.mark.parametrize("table", ["BUNDLES", "ASYNC_BUNDLES"])
def test_installer_keeps_published_pins_until_promotion(table):
    bundles = getattr(installer, table)
    assert release.PUBLISHED_VERSION == "0.161.0" != candidate.VERSION
    for bundle in bundles.values():
        assert "PLACEHOLDER" not in json.dumps(bundle.__dict__)
        assert f"/bello-native-codex-{release.PUBLISHED_VERSION}-" in bundle.url
