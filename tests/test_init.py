"""init.py: numbers saved as +91, other settings (SESSION_SECRET etc.) kept when the number changes."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import init  # noqa: E402


def run(monkeypatch, env: Path, answers: list[str]) -> str:
    monkeypatch.setattr(init, "ENV_PATH", env)
    it = iter(answers)
    monkeypatch.setattr("builtins.input", lambda _="": next(it))
    assert init.main() == 0
    return env.read_text()


def test_fresh_env_gets_plus91_mobile_and_secret(monkeypatch, tmp_path):
    text = run(monkeypatch, tmp_path / ".env", ["98765 43210"])
    assert 'PMCCARE_MOBILE="+919876543210"' in text
    assert 'PMCCARE_BASE_URL="https://api.pmccare.in"' in text
    assert text.count("SESSION_SECRET=") == 1 and len(text.split('SESSION_SECRET="')[1]) > 40


def test_other_country_code_is_asked_again(monkeypatch, tmp_path):
    text = run(monkeypatch, tmp_path / ".env", ["+923001234567", "12345", "9876543210"])
    assert 'PMCCARE_MOBILE="+919876543210"' in text


def test_changing_mobile_keeps_secret_and_other_lines(monkeypatch, tmp_path):
    env = tmp_path / ".env"
    env.write_text('PMCCARE_MOBILE="9111111111"\nSESSION_SECRET="keep-me"\nMY_FLAG=1\n')
    text = run(monkeypatch, env, ["y", "9222222222"])
    assert 'PMCCARE_MOBILE="+919222222222"' in text and "9111111111" not in text
    assert 'SESSION_SECRET="keep-me"' in text and text.count("SESSION_SECRET=") == 1
    assert "MY_FLAG=1" in text and text.count("PMCCARE_BASE_URL=") == 1


def test_saying_no_leaves_env_untouched(monkeypatch, tmp_path):
    env = tmp_path / ".env"
    env.write_text('PMCCARE_MOBILE="9111111111"\n')
    assert run(monkeypatch, env, ["n"]) == 'PMCCARE_MOBILE="9111111111"\n'
