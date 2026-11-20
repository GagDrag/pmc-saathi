"""+91 normalization and cached logins across number formats."""

import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import pmc_client as pc  # noqa: E402
import report  # noqa: E402


@pytest.mark.parametrize("raw,expected", [
    ("9876543210", "+919876543210"), ("+919876543210", "+919876543210"),
    ("919876543210", "+919876543210"), ("98765 43210", "+919876543210"),
    ("+91 98765-43210", "+919876543210"), ("6000000000", "+916000000000"),
    ("9198765432", "+919198765432"),  # a 10-digit number that happens to start with 91
])
def test_accepts_indian_numbers(raw, expected):
    assert pc.normalize_mobile(raw) == expected


@pytest.mark.parametrize("raw", [
    "+929876543210", "+19876543210", "+449876543210", "+9779876543210", "00919876543210",
    "5876543210", "987654321", "98765432101", "+9198765432", "abcdefghij", "",
])
def test_rejects_other_country_codes_and_junk(raw):
    with pytest.raises(ValueError):
        pc.normalize_mobile(raw)


def test_cached_login_found_whichever_format_was_saved(monkeypatch, tmp_path):
    cache = tmp_path / "cache.json"
    monkeypatch.setattr(report, "TOKEN_CACHE_PATH", cache)
    cache.write_text(json.dumps({"mobile": "9876543210", "token": "jwt", "user_id": "U1",
                                 "first_name": "Ojas", "email": "o@x", "cached_at": time.time()}))
    assert report.load_cached_session("+919876543210") == {
        "mobile": "9876543210", "token": "jwt", "user_id": "U1", "first_name": "Ojas", "email": "o@x"}
    assert report.load_cached_session("+919999999999") is None
    cache.write_text(json.dumps({"mobile": "9876543210", "token": "jwt", "cached_at": 0}))
    assert report.load_cached_session("+919876543210") is None  # older than 179 days



def test_debug_log_masks_secrets_in_replies_too(monkeypatch, capsys):
    import importlib.util
    import requests
    path = Path(__file__).resolve().parent.parent / "scripts" / "pmc_client.py"
    spec = importlib.util.spec_from_file_location("pmc_client_fresh", path)  # test_api fakes _call
    fresh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fresh)
    r = requests.Response()
    r.status_code, r._content = 200, b'{"code": 200, "result": {"token": "REALJWT", "userId": "U1"}}'
    monkeypatch.setattr(requests, "request", lambda *a, **k: r)
    monkeypatch.setattr(fresh, "DEBUG", True)
    fresh.verify_otp("+919876543210", "8888")
    err = capsys.readouterr().err
    assert "REALJWT" not in err and "8888" not in err and "U1" in err
