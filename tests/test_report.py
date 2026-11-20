"""CLI (report.py): login via cache or OTP, and pickers returning pmc_client's clean lists."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import pmc_client  # noqa: E402
import report  # noqa: E402

S = {"mobile": "+919876543210", "token": "jwt", "user_id": "U1", "first_name": "Ojas", "email": "o@x"}


@pytest.fixture
def cli(monkeypatch, tmp_path):
    """Fake PMC + scripted input(); returns (answers list to fill, list of PMC calls made)."""
    monkeypatch.setattr(report, "TOKEN_CACHE_PATH", tmp_path / "cache.json")
    answers: list[str] = []
    monkeypatch.setattr("builtins.input", lambda _="": answers.pop(0))
    seen: list[tuple] = []
    monkeypatch.setattr(pmc_client, "user_state", lambda m: (seen.append(("state", m)), "registered")[1])
    monkeypatch.setattr(pmc_client, "request_otp", lambda m: seen.append(("otp", m)))
    monkeypatch.setattr(pmc_client, "verify_otp", lambda m, c: {**S, "mobile": m} if c == "1234" else None)
    return answers, seen


def test_otp_login_then_cached(cli):
    answers, seen = cli
    answers.append("1234")
    assert report.login("+919876543210") == S
    assert seen == [("state", "+919876543210"), ("otp", "+919876543210")]
    assert json.loads(report.TOKEN_CACHE_PATH.read_text())["token"] == "jwt"
    seen.clear()
    assert report.login("9876543210") == S and seen == []  # from cache, no SMS


def test_wrong_otp_and_blocked_return_none(cli, monkeypatch):
    answers, _ = cli
    answers.append("0000")
    assert report.login("+919876543210") is None and not report.TOKEN_CACHE_PATH.exists()
    monkeypatch.setattr(pmc_client, "user_state", lambda m: "blocked")
    assert report.login("+919876543210") is None


def test_unregistered_waits_for_signup_then_retries(cli, monkeypatch):
    answers, _ = cli
    states = iter(["unregistered", "registered"])
    monkeypatch.setattr(pmc_client, "user_state", lambda m: next(states))
    answers += ["", "1234"]  # Enter after registering, then the OTP
    assert report.login("+919876543210") == S


def test_pickers_use_clean_lists(cli, monkeypatch):
    answers, _ = cli
    monkeypatch.setattr(pmc_client, "categories", lambda s: [{"id": 48, "name": "Road"}, {"id": 12, "name": "Water"}])
    monkeypatch.setattr(pmc_client, "subcategories", lambda s, c: [{"id": 252, "name": f"pothole in {c}"}])
    monkeypatch.setattr(pmc_client, "wards", lambda s: [{"id": 4, "name": "Kothrud"}])
    monkeypatch.setattr(pmc_client, "prabhags", lambda s, w: [{"id": 70, "name": "Bavdhan"}])
    answers += ["9", "1", "1"]  # out of range is asked again
    assert report.resolve_category_subcategory(S) == {"category_id": 48, "category_detail_id": 252}
    answers += ["1", "1"]
    assert report.manual_ward_prabhag(S) == {"ward_id": 4, "ward_name": "Kothrud",
                                             "prabhag_id": 70, "prabhag_name": "Bavdhan"}
