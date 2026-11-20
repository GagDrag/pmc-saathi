"""Boots a fake PMC (tests/e2e/fake_pmc.py) and the real API as subprocesses.

Run: pytest tests/e2e          (browser defaults to installed Edge, override with --browser-channel)
     pytest tests/e2e -m "not live"   to skip the tests that hit the real complaint.pmc.gov.in
"""

import itertools
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
import requests

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SECRET = "e2e-secret"
PMC = json.loads((ROOT / "tests" / "fixtures" / "pmc.json").read_text(encoding="utf-8"))
API = json.loads((ROOT / "tests" / "fixtures" / "api.json").read_text(encoding="utf-8"))
ROUTES = json.loads((ROOT / "spec" / "api_routes.json").read_text(encoding="utf-8"))
URLS = json.loads((ROOT / "spec" / "pmc_endpoints.json").read_text(encoding="utf-8"))["pmc_care"]
OTP = PMC["verify_otp"]["request"]["veriCode"]  # what the fake PMC accepts


def pytest_configure(config):
    config.addinivalue_line("markers", "live: hits the real complaint.pmc.gov.in (read-only)")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    """A uvicorn subprocess that can be stopped and restarted on the same port."""

    def __init__(self, app: str, cwd: Path, env: dict | None = None):
        self.app, self.cwd, self.env = app, cwd, env or {}
        self.port = _free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.start()

    def start(self) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", self.app, "--port", str(self.port),
             "--log-level", "warning"],
            cwd=self.cwd, env={**os.environ, **self.env})
        for _ in range(80):
            try:
                requests.get(self.url + "/openapi.json", timeout=1)
                return
            except requests.ConnectionError:
                time.sleep(0.25)
        self.stop()
        raise RuntimeError(f"{self.app} didn't start")

    def stop(self) -> None:
        self.proc.terminate()
        self.proc.wait(10)


@pytest.fixture(scope="session")
def pmc():
    s = Server("fake_pmc:app", HERE)
    yield s
    s.stop()


@pytest.fixture(scope="session")
def api_server(pmc):
    s = Server("main:app", ROOT / "scripts",
               {"PMCCARE_BASE_URL": pmc.url, "SESSION_SECRET": SECRET})
    yield s
    s.stop()


@pytest.fixture(scope="session")
def api(playwright, api_server):
    ctx = playwright.request.new_context(base_url=api_server.url)
    yield ctx
    ctx.dispose()


@pytest.fixture(scope="session")
def fake(playwright, pmc):
    ctx = playwright.request.new_context(base_url=pmc.url)
    yield ctx
    ctx.dispose()


@pytest.fixture(autouse=True)
def _reset_fake(fake):
    fake.post("/_fake/reset")


_numbers = itertools.count(9000000001)


@pytest.fixture
def mobile() -> str:
    """A fresh number per test, so the API's 60s OTP cooldown never leaks across tests."""
    return str(next(_numbers))


@pytest.fixture
def auth(api, mobile) -> dict:
    """Log in through the real flow and return the Authorization header."""
    assert api.post("/auth/otp", data={"mobile": mobile}).status == 200
    r = api.post("/auth/verify", data={"mobile": mobile, "otp": OTP})
    assert r.status == 200, r.text()
    return {"Authorization": f"Bearer {r.json()['session_token']}"}


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args):
    return {"channel": "msedge", **browser_type_launch_args}
