"""API tests with PMC faked in-process: no real SMS, no network. Run: python tests/test_api.py
PMC's responses and our example bodies come from tests/fixtures/*.json."""

import copy
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
os.environ["SESSION_SECRET"] = "test-secret"

import requests
from fastapi.testclient import TestClient

import legacy_status
import main
import pmc_api
import pmc_client

PMC = json.loads((ROOT / "tests" / "fixtures" / "pmc.json").read_text(encoding="utf-8"))
API = json.loads((ROOT / "tests" / "fixtures" / "api.json").read_text(encoding="utf-8"))
ROUTES = json.loads((ROOT / "spec" / "api_routes.json").read_text(encoding="utf-8"))
MOBILE = "9000000000"

api = TestClient(main.app)
calls: list[tuple[str, dict | None]] = []
FAKE: dict[str, object] = {}


def _fake(name, body=None, s=None):
    calls.append((name, body))
    out = FAKE[name]
    if isinstance(out, Exception):
        raise out
    return copy.deepcopy(out)


def _http_error(code: int) -> requests.HTTPError:
    r = requests.Response()
    r.status_code = code
    return requests.HTTPError(response=r)


pmc_client._call = _fake


def reset(state="registered"):
    calls.clear()
    pmc_api._last_otp_at.clear()
    FAKE.clear()
    FAKE.update({n: e["response"] for n, e in PMC.items()})
    FAKE["check_mobile"] = {**PMC["check_mobile"]["response"],
                            "result": {"mobile": "+91" + MOBILE, "userState": state}}


def login() -> dict:
    reset()
    tok = api.post("/auth/verify", json={"mobile": MOBILE, "otp": "1234"}).json()
    return {"Authorization": f"Bearer {tok['session_token']}"}


def test_server_routes_match_api_routes_json():
    served = {f"{m.upper()} {p}" for p, ops in api.get("/openapi.json").json()["paths"].items()
              for m in ops}
    assert served == set(ROUTES.values())


def test_login_flow_and_otp_cooldown():
    reset()
    assert api.post("/auth/otp", json={"mobile": MOBILE}).json() == {"sent": True}
    assert api.post("/auth/otp", json={"mobile": "+91" + MOBILE}).status_code == 429
    r = api.post("/auth/verify", json={"mobile": MOBILE, "otp": "1234"})
    assert r.status_code == 200 and r.json()["first_name"] == PMC["verify_otp"]["response"]["result"]["firstName"]


def test_unregistered_asks_plus91_once_gets_link_and_no_sms():
    reset("unregistered")
    r = api.post("/auth/otp", json={"mobile": MOBILE})
    assert r.status_code == 404 and "registration_url" in r.json()["detail"]
    assert [b["mobile"] for n, b in calls if n == "check_mobile"] == ["+91" + MOBILE]
    assert "request_otp" not in [n for n, _ in calls]


def test_wrong_otp_is_401():
    reset()
    FAKE["verify_otp"] = _http_error(400)
    assert api.post("/auth/verify", json={"mobile": MOBILE, "otp": "0000"}).status_code == 401
    FAKE["verify_otp"] = PMC["verify_otp"]["response_wrong_otp"]
    assert api.post("/auth/verify", json={"mobile": MOBILE, "otp": "0000"}).status_code == 401


def test_bad_input_is_422():
    for bad in ("12345", "+929000000000", "+19000000000"):
        assert api.post("/auth/otp", json={"mobile": bad}).status_code == 422
    assert api.get("/track/bad token!").status_code in (404, 422)


def test_session_required_and_tamper_proof():
    assert api.get("/categories").status_code == 401
    h = login()
    payload, sig = h["Authorization"].removeprefix("Bearer ").split(".")
    assert api.get("/categories", headers={"Authorization": f"Bearer {payload}x.{sig}"}).status_code == 401
    expired = pmc_api.make_session({"mobile": "+919000000000", "token": "t", "user_id": "u",
                                    "first_name": "", "email": "", "exp": int(time.time()) - 1})
    assert api.get("/categories", headers={"Authorization": f"Bearer {expired}"}).status_code == 401


def test_lookups_are_clean_lists():
    h = login()
    for name in ("categories", "wards"):
        assert api.get(f"/{name}", headers=h).json() == API[name]["response"]
    assert api.get("/categories/48/subcategories", headers=h).json() == API["subcategories"]["response"]
    assert api.get("/wards/4/prabhags", headers=h).json() == API["prabhags"]["response"]


def test_file_complaint_sends_exactly_the_fixture_body():
    h = login()
    r = api.post("/complaints", headers=h, json=API["file_complaint"]["request"])
    assert r.status_code == 201 and r.json() == API["file_complaint"]["response"]
    assert calls[-1] == ("submit_complaint",
                         {**PMC["submit_complaint"]["request"], "citMobileNumber": "+91" + MOBILE})


def test_pmc_refusing_complaint_is_502():
    h = login()
    FAKE["submit_complaint"] = PMC["submit_complaint"]["response_rejected"]
    r = api.post("/complaints", headers=h, json=API["file_complaint"]["request"])
    assert r.status_code == 502 and "Something went wrong" in r.json()["detail"]


def test_pmc_401_asks_for_relogin():
    h = login()
    FAKE["my_complaints"] = _http_error(401)
    assert api.get("/complaints", headers=h).status_code == 401


def test_register():
    body = API["auth_register"]["request"]
    reset("registered")
    assert api.post("/auth/register", json=body).status_code == 409
    assert api.post("/auth/register/otp", json={"mobile": body["mobile"]}).status_code == 409
    assert "request_otp" not in [n for n, _ in calls]  # no SMS to a registered number
    reset("unregistered")
    assert api.post("/auth/register/otp", json={"mobile": body["mobile"]}).json() == {"sent": True}
    assert api.post("/auth/register/otp", json={"mobile": body["mobile"]}).status_code == 429
    FAKE["validate_otp"] = PMC["validate_otp"]["response_wrong_otp"]
    assert api.post("/auth/register", json=body).status_code == 401
    assert "register" not in [n for n, _ in calls]
    FAKE["validate_otp"] = PMC["validate_otp"]["response"]
    r = api.post("/auth/register", json=body)
    assert r.status_code == 200 and r.json()["first_name"] == "Ojas"
    assert [n for n, _ in calls][-2:] == ["validate_otp", "register"]
    assert calls[-2][1] == {"mobile": "+919876543210", "veriCode": "4321"}
    sent = calls[-1][1]
    assert sent == {**PMC["register"]["request"], "password": sent["password"]}  # same body as pmccare.in
    assert pmc_client._encrypt_password("Example#123") == sent["password"] != body["password"]
    reset("unregistered")
    FAKE["register"] = {"code": 400, "message": "email exists", "result": {}}
    r = api.post("/auth/register", json=body)
    assert r.status_code == 502 and r.json()["detail"]["pmc_reply"]["message"] == "email exists"
    for bad in ({"otp": "12"}, {"dob": "31-01-2000"}, {"gender": "Male"}, {"address": ""},
                {"password": "secret123"}, {"password": "Short#1"}):
        assert api.post("/auth/register", json={**body, **bad}).status_code == 422, bad


def test_track():
    orig = (legacy_status.token_to_com_id, legacy_status.track_by_com_id)
    legacy_status.token_to_com_id = lambda t: None
    assert api.get("/track/ZZ000").status_code == 404
    legacy_status.token_to_com_id = lambda t: "617929"
    legacy_status.track_by_com_id = lambda c: {  # trimmed-down shape of the real portal record
        "complaintMaster": {"tokenNo": "WA256398", "isResolved": "Y",
                            "citizenId": {"citFirstName": "Secret Name", "citMobileNumber": "9000000001",
                                          "citEmail": "x@y.z", "aadhar": "123412341234", "dob": "1990-01-01"},
                            "categoryDetailId": {"ccdName": "Pothole"}, "wardId": {"wamName": "Bibwewadi"},
                            "prabhagId": {"prmName": "39 Uppar"}},
        "expected_date": "01/08/2026",
        "lstTrack": [{"date": "30/07/2026", "status": "Assigned", "action": "Assigned",
                      "department": "Road", "remark": "", "user": "Officer Name"}]}
    r = api.get("/track/WA256398")
    assert r.json() == {"token_no": "WA256398", "status": "resolved", "category": "Pothole",
                        "ward": "Bibwewadi", "prabhag": "39 Uppar", "expected_date": "01/08/2026",
                        "timeline": [{"date": "30/07/2026", "status": "Assigned", "action": "Assigned",
                                      "department": "Road", "remark": ""}]}
    for secret in ("Secret Name", "9000000001", "x@y.z", "123412341234", "Officer Name"):
        assert secret not in r.text
    legacy_status.token_to_com_id, legacy_status.track_by_com_id = orig


if __name__ == "__main__":
    tests = [f for n, f in sorted(globals().items()) if n.startswith("test_")]
    for t in tests:
        t()
        print("ok ", t.__name__)
    print(f"{len(tests)} passed")
