"""legacy_status trusts certifi + the portal's public intermediate; PMC_LEGACY_CA_CERT swaps the cert."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import legacy_status  # noqa: E402


def _bundle_text() -> str:
    legacy_status._ca_bundle.cache_clear()
    try:
        return Path(legacy_status._ca_bundle()).read_text(encoding="utf-8")
    finally:
        legacy_status._ca_bundle.cache_clear()


def test_default_bundle_is_certifi_plus_bundled_intermediate(monkeypatch):
    monkeypatch.delenv("PMC_LEGACY_CA_CERT", raising=False)
    text = _bundle_text()
    assert "GlobalSign Root CA - R6" in text  # the root, from certifi
    assert "AlphaSSL CA 2025" in text          # the intermediate PMC doesn't send


def test_env_var_points_at_a_different_cert(monkeypatch, tmp_path):
    cert = tmp_path / "rotated.pem"
    cert.write_text("# rotated-intermediate-marker\n", encoding="utf-8")
    monkeypatch.setenv("PMC_LEGACY_CA_CERT", str(cert))
    text = _bundle_text()
    assert "rotated-intermediate-marker" in text and "AlphaSSL CA 2025" not in text
