"""The one place that talks to PMC Care (api.pmccare.in). Plain functions, no FastAPI, no
input(), no file writes: the API (pmc_api.py) and the CLI (report.py) both call these.

Logged-in calls take `s`, the session dict verify_otp() returns:
{"mobile", "token", "user_id", "first_name", "email"}.
Lookups come back as clean [{"id", "name"}] lists, not PMC's nested shapes.
URLs live in spec/pmc_endpoints.json, request/response examples in docs/API.md.
"""

from __future__ import annotations

import base64
import json
import os
import re
import sys
from pathlib import Path

import requests
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

URLS = json.loads((Path(__file__).resolve().parent.parent / "spec" / "pmc_endpoints.json")
                  .read_text(encoding="utf-8"))["pmc_care"]
REGISTRATION_URL = "https://www.pmccare.in/Login/enter-mobile-number/register"
# prints every PMC call, secrets masked. report.py --debug, or PMCCARE_DEBUG=1 for the server
DEBUG = bool(os.environ.get("PMCCARE_DEBUG"))


class PMCError(RuntimeError):
    """PMC answered, but said no (e.g. refused a complaint)."""


def normalize_mobile(raw: str) -> str:
    """Return an Indian mobile as '+91XXXXXXXXXX'. Accepts 10 digits, 91XXXXXXXXXX or
    +91XXXXXXXXXX, spaces/dashes ok. Raises ValueError for anything else, other country
    codes included."""
    m = re.fullmatch(r"(?:\+?91)?([6-9]\d{9})", re.sub(r"[\s-]", "", raw))
    if not m:
        raise ValueError(f"{raw!r} isn't an Indian mobile number (10 digits, optional +91)")
    return "+91" + m.group(1)


def _call(name: str, body: dict | None = None, s: dict | None = None) -> dict:
    """POST body (or GET if body is None) to PMC endpoint `name`; jwt auth if s is given."""
    base = os.environ.get("PMCCARE_BASE_URL") or URLS["base_url"]
    url = f"{base.rstrip('/')}/{URLS[name]}"
    headers = {"authorization": f"jwt {s['token']}"} if s else {}
    if DEBUG:
        print(f"--> {url} {_redact(body)}", file=sys.stderr)
    r = requests.request("GET" if body is None else "POST", url, json=body,
                         headers=headers, timeout=30)
    if DEBUG:
        try:
            shown = _redact(r.json())  # replies carry the PMC JWT too
        except ValueError:
            shown = r.text[:800]
        print(f"<-- {r.status_code} {shown}", file=sys.stderr)
    r.raise_for_status()
    return r.json()


# --- auth -----------------------------------------------------------------

def user_state(mobile: str) -> str:
    """'registered' | 'unregistered' | 'blocked'. Lookup only, no SMS. mobile must be +91XXXXXXXXXX:
    PMC puts a '+' in front of whatever it gets, so bare 10 digits become a different number."""
    body = {"mobile": mobile, "facebookId": None, "googleId": None, "twitterId": None}
    return _call("check_mobile", body)["result"]["userState"]


def request_otp(mobile: str) -> None:
    """Send an OTP SMS. Sends a REAL SMS."""
    _call("request_otp", {"mobile": mobile})


def verify_otp(mobile: str, code: str) -> dict | None:
    """Session dict for a correct OTP, None for a wrong or expired one."""
    try:
        r = _call("verify_otp", {"mobile": mobile, "veriCode": code.strip(), "fcmToken": ""})
    except requests.HTTPError as e:
        if e.response is not None and 400 <= e.response.status_code < 500:
            return None
        raise
    # ponytail: PMC's wrong-OTP body shape is unverified; anything without a token counts as wrong
    res = r.get("result")
    if not isinstance(res, dict) or not res.get("token"):
        return None
    return {"mobile": mobile, "token": res["token"], "user_id": res.get("userId"),
            "first_name": res.get("firstName", ""), "email": res.get("emailId", "")}


def validate_otp(mobile: str, code: str) -> bool:
    """Signup OTP check. pmccare.in calls this (not verify_otp) before registerUser."""
    try:
        r = _call("validate_otp", {"mobile": mobile, "veriCode": code.strip()})
    except requests.HTTPError as e:
        if e.response is not None and 400 <= e.response.status_code < 500:
            return False
        raise
    return r.get("code") == 200  # a wrong OTP comes back as code "Error"


def register(*, first_name: str, mobile: str, email: str, password: str, dob: str,
             gender: str, middle_name: str = "", last_name: str = "", address: str = "",
             lat: float = 0.0, lon: float = 0.0, referred_by: str = "", lang: str = "en") -> dict:
    """Create a PMC Care account; returns PMC's raw reply. Same flow and body as pmccare.in's
    signup: request_otp + validate_otp first, else PMC answers {"code": 202}. dob 'YYYY-MM-DD'
    in, PMC wants MM-DD-YYYY. Confirmed on real PMC 2026-09-21."""
    y, m, d = dob.split("-")
    return _call("register", {
        "firstName": first_name, "middleName": middle_name, "lastName": last_name,
        "gender": gender, "DOB": f"{m}-{d}-{y}", "mobile": mobile, "address": [address],
        "area": "", "zone": "", "city": "", "state": "", "country": "", "pinCode": "",
        "emailId": email, "drivingLicence": "", "referredBy": referred_by, "aadharCard": "",
        "password": _encrypt_password(password), "createdSource": "Web", "sourceLocation": "Web",
        "lang": lang, "lat": lat, "long": lon, "fcmToken": [],
    })


# --- lookups --------------------------------------------------------------

def categories(s: dict) -> list[dict]:
    return [{"id": c["ccmId"], "name": c["ccmName"]}
            for c in _call("categories", s=s)["result"]["lstCategory"]]


def subcategories(s: dict, category_id: int) -> list[dict]:
    return [{"id": c["ccdId"], "name": c["ccdName"]}
            for c in _call("subcategories", {"categoryId": str(category_id)}, s)["result"]["lstCategoryDetails"]]


def wards(s: dict) -> list[dict]:
    seen = {w["wardId"]: w["wardName"] for w in _call("wards", {}, s)["result"]}  # PMC repeats wards
    return [{"id": k, "name": v} for k, v in seen.items()]


def prabhags(s: dict, ward_id: int) -> list[dict]:
    return [{"id": p["prmId"], "name": p["prmName"]}
            for p in _call("prabhags", {"wardId": str(ward_id)}, s)["result"]["lstPrabhag"]]


# --- complaints -----------------------------------------------------------

def my_complaints(s: dict) -> list[dict]:
    """PMC's list of complaints filed from s's number, as-is."""
    return _call("my_complaints", {"citMobileNumber": s["mobile"]}, s)["result"]


def file_complaint(s: dict, *, description: str, latitude: float, longitude: float,
                   category_id: int, category_detail_id: int, ward_id: int, ward_name: str,
                   prabhag_id: int, prabhag_name: str, image_url: str | None = None,
                   landmark: str = "", location: str | None = None) -> str:
    """File a REAL complaint; returns its token number. image_url = a public photo URL."""
    r = _call("submit_complaint", {
        "userId": s["user_id"], "citMobileNumber": s["mobile"], "citEmail": s["email"],
        "citFirstName": s["first_name"], "citMiddleName": "NA", "citLastName": "NA",
        "categoryDetailId": category_detail_id, "categoryId": category_id,
        "wardOfficeId1": ward_id, "gisWardName": ward_name, "gisWardName_mar": "",
        "prabhagId1": prabhag_id, "gisPrabhagName": prabhag_name, "gisPrabhagName_mar": "",
        "pethId1": None, "gisPethName": "Select", "gisPethName_mar": "", "gisBPPethNo": "",
        "description": description, "currentLocation": "Pune",
        "location": location or f"{latitude:.6f},{longitude:.6f}",
        "landmark": landmark, "latitude": latitude, "longitude": longitude,
        "image": "", "image1": "",
        "attachment": [{"type": "image", "uri": image_url}] if image_url else [],
        "applicationType": 1, "startFrom": "", "handleAt": "", "artId": 1, "startArtId": 1,
    }, s)
    if r.get("code") != 200:
        raise PMCError(f"PMC didn't file it: {r.get('message')}")
    return r["result"]


# --- helpers --------------------------------------------------------------

def _encrypt_password(password: str) -> str:
    """AES-128-CBC with the app's fixed key/IV, base64. What registerUser expects."""
    key = bytes.fromhex("0123456789abcdef0123456789abcdef")
    padder = padding.PKCS7(128).padder()
    enc = Cipher(algorithms.AES(key), modes.CBC(key)).encryptor()
    return base64.b64encode(enc.update(padder.update(password.encode()) + padder.finalize())
                            + enc.finalize()).decode()


def _redact(obj):
    """Copy of obj with password/token/otp values masked, for debug logs."""
    if isinstance(obj, dict):
        return {k: "***" if any(x in k.lower() for x in ("password", "token", "otp", "vericode"))
                else _redact(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redact(x) for x in obj]
    return obj
