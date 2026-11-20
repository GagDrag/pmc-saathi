"""Every route and error path over real HTTP, through Playwright's APIRequestContext.

PMC is tests/e2e/fake_pmc.py answering from tests/fixtures/pmc.json, so nothing reaches
api.pmccare.in. Our routes come from spec/api_routes.json, example bodies from tests/fixtures/api.json.
Only the `live` tests touch the real (public, read-only) complaint.pmc.gov.in.
"""

import copy
import sys
import time

import pytest

from conftest import API, OTP, PMC, ROOT, ROUTES, SECRET, URLS

sys.path.insert(0, str(ROOT / "scripts"))
import pmc_api  # noqa: E402  (only for make_session in the expiry test)

EP = PMC
R = API
COMPLAINT = R["file_complaint"]["request"]
JWT = EP["verify_otp"]["response"]["result"]["token"]
PROTECTED = [n for n in ROUTES if not n.startswith("auth_") and n != "track"]


def url(name: str) -> str:
    """Route path from spec/api_routes.json with its example path params and query filled in."""
    r = R.get(name, {})
    path = ROUTES[name].split()[1].format(**r.get("path_params", {}))
    if r.get("query"):
        path += "?" + "&".join(f"{k}={v}" for k, v in r["query"].items())
    return path


def call(api, name: str, **kw):
    return getattr(api, ROUTES[name].split()[0].lower())(url(name), **kw)


def pmc_calls(fake, name: str) -> list[dict]:
    """Requests the fake PMC got for one endpoint of spec/pmc_endpoints.json."""
    return [r for r in fake.get("/_fake/requests").json() if r["path"] == URLS[name]]


def detail(r) -> str:
    return str(r.json()["detail"])


def plus91(mobile: str) -> str:
    return "+91" + mobile


# --- spec/api_routes.json is the source of truth ------------------------------

def test_server_routes_match_api_routes_json(api):
    served = {f"{m.upper()} {p}" for p, ops in api.get("/openapi.json").json()["paths"].items() for m in ops}
    assert served == set(ROUTES.values())


# --- mobile numbers (checked through /auth/verify, which has no SMS cooldown) ---

def test_pmc_is_only_ever_asked_with_plus91(api, fake, mobile):
    call(api, "auth_otp", data={"mobile": mobile})
    call(api, "auth_verify", data={"mobile": mobile, "otp": OTP})
    for name in ("check_mobile", "request_otp", "verify_otp"):
        assert [c["body"]["mobile"] for c in pmc_calls(fake, name)] == [plus91(mobile)], name


@pytest.mark.parametrize("raw", ["9000000999", "+919000000999", "919000000999",
                                 "90000 00999", "+91 90000-00999"])
def test_indian_formats_all_become_plus91(api, fake, raw):
    assert call(api, "auth_verify", data={"mobile": raw, "otp": OTP}).status == 200
    assert pmc_calls(fake, "verify_otp")[0]["body"]["mobile"] == "+919000000999"


@pytest.mark.parametrize("bad", [
    "+929000000001", "+19000000001", "+449000000001", "+9779000000001", "00919000000001",
    "12345", "90000000011", "+91900000000", "5000000001", "abcdefghij", "",
])
def test_other_country_codes_and_junk_rejected_before_pmc(api, fake, bad):
    for name in ("auth_otp", "auth_verify", "auth_register"):
        body = {**R["auth_register"]["request"], "mobile": bad, "otp": OTP}
        assert call(api, name, data=body).status == 422, (name, bad)
    assert fake.get("/_fake/requests").json() == []


def test_missing_or_malformed_body_is_422(api):
    assert api.post("/auth/otp").status == 422
    assert api.post("/auth/otp", data={"phone": "9000000001"}).status == 422
    assert api.post("/auth/otp", data="not json",
                    headers={"Content-Type": "application/json"}).status == 422


# --- /auth/otp --------------------------------------------------------------

def test_otp_sends_one_sms_then_cooldown_in_any_format(api, fake, mobile):
    r = call(api, "auth_otp", data={"mobile": mobile})
    assert r.status == 200 and r.json() == R["auth_otp"]["response"]
    for again in (mobile, plus91(mobile)):
        r2 = call(api, "auth_otp", data={"mobile": again})
        assert r2.status == 429 and "retry in" in detail(r2)
    assert [c["body"] for c in pmc_calls(fake, "request_otp")] == [{"mobile": plus91(mobile)}]


def test_cooldown_is_per_number(api, mobile):
    assert call(api, "auth_otp", data={"mobile": mobile}).status == 200
    assert call(api, "auth_otp", data={"mobile": str(int(mobile) + 500)}).status == 200


def test_otp_unregistered_gives_link_and_sends_no_sms(api, fake, mobile):
    fake.post("/_fake/set", data={"user_state": "unregistered"})
    r = call(api, "auth_otp", data={"mobile": mobile})
    assert r.status == 404
    assert r.json()["detail"]["registration_url"] == \
        "https://www.pmccare.in/Login/enter-mobile-number/register"
    assert pmc_calls(fake, "request_otp") == []


def test_otp_blocked_is_403_no_sms(api, fake, mobile):
    fake.post("/_fake/set", data={"user_state": "blocked"})
    assert call(api, "auth_otp", data={"mobile": mobile}).status == 403
    assert pmc_calls(fake, "request_otp") == []


def test_failed_otp_doesnt_start_cooldown(api, fake, mobile):
    fake.post("/_fake/set", data={"user_state": "unregistered"})
    assert call(api, "auth_otp", data={"mobile": mobile}).status == 404
    fake.post("/_fake/set", data={"user_state": "registered"})
    assert call(api, "auth_otp", data={"mobile": mobile}).status == 200


def test_otp_pmc_error_is_502_no_cooldown(api, fake, mobile):
    fake.post("/_fake/set", data={"fail": {URLS["request_otp"]: 500}})
    assert call(api, "auth_otp", data={"mobile": mobile}).status == 502
    fake.post("/_fake/set", data={"fail": {}})
    assert call(api, "auth_otp", data={"mobile": mobile}).status == 200


# --- /auth/verify -----------------------------------------------------------

def test_verify_returns_session(api, fake, mobile):
    call(api, "auth_otp", data={"mobile": mobile})
    r = call(api, "auth_verify", data={"mobile": mobile, "otp": OTP})
    assert r.status == 200
    body = r.json()
    assert body.keys() == R["auth_verify"]["response"].keys()
    profile = EP["verify_otp"]["response"]["result"]
    assert (body["first_name"], body["email"]) == (profile["firstName"], profile["emailId"])
    assert abs(body["expires_at"] - (time.time() + 179 * 86400)) < 120
    assert body["session_token"].count(".") == 1
    assert pmc_calls(fake, "verify_otp")[0]["body"] == \
        {**EP["verify_otp"]["request"], "mobile": plus91(mobile), "veriCode": OTP}


def test_verify_wrong_otp_is_401(api, mobile):
    r = call(api, "auth_verify", data={"mobile": mobile, "otp": "000000"})
    assert r.status == 401 and "wrong or expired OTP" in detail(r)


@pytest.mark.parametrize("code,expected", [(400, 401), (404, 401), (500, 502), (503, 502)])
def test_verify_pmc_http_errors(api, fake, mobile, code, expected):
    fake.post("/_fake/set", data={"fail": {URLS["verify_otp"]: code}})
    assert call(api, "auth_verify", data={"mobile": mobile, "otp": OTP}).status == expected


@pytest.mark.parametrize("otp", ["12", "1234567", "abcd", "12 4", ""])
def test_verify_otp_format(api, fake, mobile, otp):
    assert call(api, "auth_verify", data={"mobile": mobile, "otp": otp}).status == 422
    assert pmc_calls(fake, "verify_otp") == []


def test_server_never_writes_token_cache(api, mobile):
    cache = ROOT / ".token_cache.json"
    before = cache.stat().st_mtime if cache.exists() else None
    call(api, "auth_otp", data={"mobile": mobile})
    assert call(api, "auth_verify", data={"mobile": mobile, "otp": OTP}).status == 200
    after = cache.stat().st_mtime if cache.exists() else None
    assert before == after


# --- /auth/register (experimental) ---------------------------------------------

def test_register_new_number_gets_session(api, fake, mobile):
    fake.post("/_fake/set", data={"user_state": "unregistered"})
    assert call(api, "auth_register_otp", data={"mobile": mobile}).status == 200
    assert [c["body"] for c in pmc_calls(fake, "request_otp")] == [{"mobile": plus91(mobile)}]
    wrong = call(api, "auth_register", data={**R["auth_register"]["request"], "mobile": mobile, "otp": "000000"})
    assert wrong.status == 401 and pmc_calls(fake, "register") == []
    r = call(api, "auth_register", data={**R["auth_register"]["request"], "mobile": mobile, "otp": OTP})
    assert r.status == 200 and r.json()["first_name"] == "Ojas"
    sent = pmc_calls(fake, "register")[0]["body"]
    assert sent.keys() == EP["register"]["request"].keys() and sent["mobile"] == plus91(mobile)
    assert sent["password"] != R["auth_register"]["request"]["password"]  # encrypted
    h = {"Authorization": f"Bearer {r.json()['session_token']}"}
    assert call(api, "categories", headers=h).status == 200


def test_register_existing_number_is_409(api, fake, mobile):
    r = call(api, "auth_register", data={**R["auth_register"]["request"], "mobile": mobile})
    assert r.status == 409 and pmc_calls(fake, "register") == []
    assert call(api, "auth_register_otp", data={"mobile": mobile}).status == 409
    assert pmc_calls(fake, "request_otp") == []


# --- sessions ---------------------------------------------------------------

@pytest.mark.parametrize("name", PROTECTED)
def test_protected_routes_need_session(api, fake, name):
    assert call(api, name).status == 401
    assert fake.get("/_fake/requests").json() == []


@pytest.mark.parametrize("header", [
    "Bearer garbage", "Bearer a.b", "Bearer ", "Basic dXNlcjpwYXNz", "garbage", "Bearer éé.éé",
])
def test_bad_session_headers_are_401(api, header):
    try:
        r = api.get("/categories", headers={"Authorization": header})
    except Exception:  # client refuses to send a non-latin-1 header; nothing to test then
        return
    assert r.status == 401


def test_tampered_session_is_401(api, auth):
    payload, sig = auth["Authorization"].removeprefix("Bearer ").split(".")
    flipped = payload[:-1] + ("A" if payload[-1] != "A" else "B")
    for token in (f"{flipped}.{sig}", f"{payload}.{sig[:-1]}x", f"{payload}.", f".{sig}"):
        assert api.get("/categories", headers={"Authorization": f"Bearer {token}"}).status == 401


def test_expired_and_foreign_sessions_are_401(api, monkeypatch):
    profile = {"mobile": "+919000000001", "token": JWT, "user_id": "U1", "first_name": "", "email": ""}
    monkeypatch.setenv("SESSION_SECRET", SECRET)
    expired = pmc_api.make_session({**profile, "exp": int(time.time()) - 5})
    r = api.get("/categories", headers={"Authorization": f"Bearer {expired}"})
    assert r.status == 401 and "expired" in detail(r)
    monkeypatch.setenv("SESSION_SECRET", "someone-elses-secret")
    foreign = pmc_api.make_session({**profile, "exp": int(time.time()) + 999})
    assert api.get("/categories", headers={"Authorization": f"Bearer {foreign}"}).status == 401


def test_session_forwards_pmc_jwt(api, fake, auth):
    assert call(api, "categories", headers=auth).status == 200
    assert pmc_calls(fake, "categories")[-1]["auth"] == f"jwt {JWT}"


# --- lookups ----------------------------------------------------------------

@pytest.mark.parametrize("name", ["categories", "subcategories", "wards", "prabhags"])
def test_lookups_match_both_specs(api, fake, auth, name):
    r = call(api, name, headers=auth)  # same name in both spec files
    assert r.status == 200 and r.json() == R[name]["response"]
    assert pmc_calls(fake, name)[-1]["body"] == (EP[name]["request"] or {})


def test_lookup_unknown_ids_are_empty_and_bad_ids_422(api, auth):
    assert api.get("/categories/999/subcategories", headers=auth).json() == []
    assert api.get("/wards/99/prabhags", headers=auth).json() == []
    assert api.get("/categories/abc/subcategories", headers=auth).status == 422
    assert api.get("/wards/x/prabhags", headers=auth).status == 422


# --- /locate (real boundary map, fake live ward list) -----------------------

def test_locate_full_match(api, auth):
    r = call(api, "locate", headers=auth)
    assert r.status == 200 and r.json() == R["locate"]["response"]


def test_locate_ward_only_when_prabhag_unknown(api, auth):
    r = api.get("/locate?lat=18.5074&lon=73.8077", headers=auth)  # Mayur Colony, not in PMC's list
    assert r.status == 200
    assert r.json()["ward_id"] == 4 and r.json()["prabhag_id"] is None


@pytest.mark.parametrize("lat,lon", [(18.489888, 73.94062),   # Hadapsar: ward not in PMC's list
                                     (19.0760, 72.8777)])      # Mumbai: outside every boundary
def test_locate_no_match_is_404(api, auth, lat, lon):
    assert api.get(f"/locate?lat={lat}&lon={lon}", headers=auth).status == 404


@pytest.mark.parametrize("query", ["lat=91&lon=73.8", "lat=18.5&lon=181", "lat=18.5",
                                   "lon=73.8", "lat=abc&lon=73.8", ""])
def test_locate_validation(api, auth, query):
    assert api.get(f"/locate?{query}", headers=auth).status == 422


# --- complaints -------------------------------------------------------------

def test_file_complaint_sends_exactly_the_spec_body(api, fake, auth, mobile):
    r = call(api, "file_complaint", headers=auth, data=COMPLAINT)
    assert r.status == 201
    assert r.json() == R["file_complaint"]["response"]
    sent = pmc_calls(fake, "submit_complaint")[-1]
    assert sent["auth"] == f"jwt {JWT}"
    assert sent["body"] == {**EP["submit_complaint"]["request"], "citMobileNumber": plus91(mobile)}


def test_file_complaint_without_photo_and_custom_location(api, fake, auth):
    body = {**COMPLAINT, "image_url": None, "location": "Near FC Road signal"}
    assert call(api, "file_complaint", headers=auth, data=body).status == 201
    sent = pmc_calls(fake, "submit_complaint")[-1]["body"]
    assert sent["attachment"] == [] and sent["location"] == "Near FC Road signal"


def test_pmc_refusing_complaint_is_502(api, fake, auth):
    fake.post("/_fake/set", data={"reject_complaint": True})
    r = call(api, "file_complaint", headers=auth, data=COMPLAINT)
    assert r.status == 502 and EP["submit_complaint"]["response_rejected"]["message"] in detail(r)


@pytest.mark.parametrize("change", [
    {"description": ""}, {"latitude": 91}, {"latitude": -91}, {"longitude": 181},
    {"category_id": "abc"}, {"ward_id": None},
])
def test_complaint_validation(api, fake, auth, change):
    assert call(api, "file_complaint", headers=auth, data={**COMPLAINT, **change}).status == 422
    assert pmc_calls(fake, "submit_complaint") == []


@pytest.mark.parametrize("missing", ["description", "category_detail_id", "prabhag_name"])
def test_complaint_missing_field(api, auth, missing):
    body = {k: v for k, v in COMPLAINT.items() if k != missing}
    assert call(api, "file_complaint", headers=auth, data=body).status == 422


def test_my_complaints(api, fake, auth, mobile):
    r = call(api, "my_complaints", headers=auth)
    expected = copy.deepcopy(R["my_complaints"]["response"])
    for c in expected:
        c["citMobileNumber"] = plus91(mobile)
    assert r.status == 200 and r.json() == expected
    assert pmc_calls(fake, "my_complaints")[-1]["body"] == {"citMobileNumber": plus91(mobile)}


# --- PMC failures -----------------------------------------------------------

@pytest.mark.parametrize("code,expected,text", [
    (401, 401, "log in again"), (403, 401, "log in again"),
    (500, 502, "HTTP 500"), (502, 502, "HTTP 502"), (429, 502, "HTTP 429"),
])
def test_pmc_http_errors_mapped(api, fake, auth, code, expected, text):
    fake.post("/_fake/set", data={"fail": {URLS["categories"]: code}})
    r = call(api, "categories", headers=auth)
    assert r.status == expected and text in detail(r)


def test_pmc_non_json_is_502(api, fake, auth):
    fake.post("/_fake/set", data={"bad_json": [URLS["wards"]]})
    r = call(api, "wards", headers=auth)
    assert r.status == 502 and "non-JSON" in detail(r)


def test_pmc_down_is_502_then_recovers(api, auth, pmc):
    pmc.stop()
    try:
        r = call(api, "categories", headers=auth)
        assert r.status == 502 and "couldn't reach PMC" in detail(r)
        assert call(api, "auth_verify", data={"mobile": "9000000777", "otp": OTP}).status == 502
    finally:
        pmc.start()
    assert call(api, "categories", headers=auth).status == 200


# --- /track (legacy portal) -------------------------------------------------

@pytest.mark.parametrize("token", ["ab", "WA 256398", "WA256398!", "x" * 21])
def test_track_token_validation(api, token):
    assert api.get(f"/track/{token}").status in (404, 422)


@pytest.mark.live
def test_track_live_known_token(api):
    r = call(api, "track")
    assert r.status == 200
    body = r.json()
    assert body["token_no"] == R["track"]["path_params"]["token_no"] and body["status"] in ("open", "resolved", "rejected")
    assert body["timeline"] and "citizenId" not in r.text() and "citMobileNumber" not in r.text()


@pytest.mark.live
def test_track_live_unknown_token_is_404(api):
    r = api.get("/track/ZZ999999")
    assert r.status == 404 and "ZZ999999" in detail(r)


def test_track_needs_no_session(api):
    assert api.get("/track/ab").status == 422  # validation runs, no 401


def test_unknown_route_is_404(api):
    assert api.get("/nope").status == 404
