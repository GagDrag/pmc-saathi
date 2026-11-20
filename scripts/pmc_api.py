"""FastAPI routes over pmc_client (api.pmccare.in) and legacy_status (complaint.pmc.gov.in).

Each route is a thin wrapper: validate input, call pmc_client, return. Paths live in
spec/api_routes.json, examples in docs/API.md. Routes are plain `def`, so FastAPI runs them
in its threadpool. Logged-in routes take `Authorization: Bearer <session_token>`, a token this
server signs (HMAC, SESSION_SECRET) holding the PMC JWT + profile.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import time
from pathlib import Path
from typing import Annotated

import requests
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AfterValidator, BaseModel, Field

import legacy_status
import pmc_client
import ward_locator
from report import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
ROUTES = json.loads((ROOT / "spec" / "api_routes.json").read_text(encoding="utf-8"))

SESSION_TTL_S = 179 * 86400  # PMC's JWT lives 180 days; same margin as the CLI cache
OTP_COOLDOWN_S = 60
# ponytail: per-process memory; move to Redis if we ever run more than one worker
_last_otp_at: dict[str, float] = {}

router = APIRouter()
bearer = HTTPBearer()


def _route(name: str, **kw):
    """Register a handler at the "METHOD /path" listed for `name` in spec/api_routes.json,
    tagged by the path's first segment."""
    method, path = ROUTES[name].split()
    return router.api_route(path, methods=[method], tags=[path.split("/")[1]], **kw)


Mobile = Annotated[str, AfterValidator(pmc_client.normalize_mobile)]  # "+91XXXXXXXXXX"


class MobileIn(BaseModel):
    mobile: Mobile


class VerifyIn(BaseModel):
    mobile: Mobile
    otp: Annotated[str, Field(pattern=r"^\d{4,6}$")]


def _strong_password(p: str) -> str:
    """pmccare.in's own signup rule, so PMC doesn't reject what we send."""
    if not re.fullmatch(r"(?=.*[a-z])(?=.*[A-Z])(?=.*\d)(?=.*[@$!%*#?&])[A-Za-z\d@$!%*#?&]{8,}", p):
        raise ValueError("password needs 8+ chars with an uppercase, a lowercase, a digit "
                         "and one of @$!%*#?&")
    return p


class RegisterIn(BaseModel):
    first_name: Annotated[str, Field(min_length=1)]
    mobile: Mobile
    otp: Annotated[str, Field(pattern=r"^\d{4,6}$")]  # from /auth/register/otp
    email: str
    password: Annotated[str, AfterValidator(_strong_password)]
    dob: Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
    gender: Annotated[str, Field(pattern=r"^[MF]$")]
    address: Annotated[str, Field(min_length=1)]
    middle_name: str = ""
    last_name: str = ""
    lat: float = 0.0
    lon: float = 0.0
    referred_by: str = ""
    lang: str = "en"


class ComplaintIn(BaseModel):
    description: Annotated[str, Field(min_length=1)]
    latitude: Annotated[float, Field(ge=-90, le=90)]
    longitude: Annotated[float, Field(ge=-180, le=180)]
    category_id: int
    category_detail_id: int
    ward_id: int
    ward_name: str
    prabhag_id: int
    prabhag_name: str
    image_url: str | None = None
    landmark: str = ""
    location: str | None = None  # defaults to "lat,lon", same as the CLI


# --- sessions -------------------------------------------------------------

def _secret() -> bytes:
    s = os.environ.get("SESSION_SECRET")
    if not s:
        raise HTTPException(500, "SESSION_SECRET is not set (run scripts/init.py or add it to .env)")
    return s.encode()


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _sign(payload: str) -> str:
    return _b64(hmac.new(_secret(), payload.encode(), hashlib.sha256).digest())


def make_session(data: dict) -> str:
    payload = _b64(json.dumps(data, separators=(",", ":")).encode())
    return f"{payload}.{_sign(payload)}"


def read_session(token: str) -> dict:
    payload, _, sig = token.partition(".")
    if not hmac.compare_digest(sig.encode(), _sign(payload).encode()):
        raise HTTPException(401, "invalid session token")
    data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    if data["exp"] < time.time():
        raise HTTPException(401, "session expired, log in again")
    return data


def _session_out(s: dict) -> dict:
    """What /auth/verify and /auth/register hand back for a pmc_client session."""
    exp = int(time.time()) + SESSION_TTL_S
    return {"session_token": make_session({**s, "exp": exp}), "expires_at": exp,
            "first_name": s["first_name"], "email": s["email"]}


def get_session(creds: Annotated[HTTPAuthorizationCredentials, Depends(bearer)]) -> dict:
    return read_session(creds.credentials)


Session = Annotated[dict, Depends(get_session)]


# --- auth -----------------------------------------------------------------

def _cooldown(mobile: str) -> None:
    wait = OTP_COOLDOWN_S - (time.time() - _last_otp_at.get(mobile, 0))
    if wait > 0:
        raise HTTPException(429, f"OTP already sent, retry in {int(wait) + 1}s")


@_route("auth_otp")
def auth_otp(body: MobileIn):
    _cooldown(body.mobile)
    state = pmc_client.user_state(body.mobile)  # don't burn an SMS on a dead number
    if state == "unregistered":
        raise HTTPException(404, {"message": "number not registered with PMC Care",
                                  "registration_url": pmc_client.REGISTRATION_URL})
    if state == "blocked":
        raise HTTPException(403, "number is blocked by PMC Care")
    pmc_client.request_otp(body.mobile)
    _last_otp_at[body.mobile] = time.time()
    return {"sent": True}


@_route("auth_verify")
def auth_verify(body: VerifyIn):
    s = pmc_client.verify_otp(body.mobile, body.otp)
    if s is None:
        raise HTTPException(401, "wrong or expired OTP")
    return _session_out(s)


def _require_unregistered(mobile: str) -> None:
    if pmc_client.user_state(mobile) != "unregistered":
        raise HTTPException(409, "number already registered, log in with /auth/otp")


@_route("auth_register_otp")
def auth_register_otp(body: MobileIn):
    """Step 1 of signup: texts an OTP to a number that has no PMC Care account yet."""
    _cooldown(body.mobile)
    _require_unregistered(body.mobile)
    pmc_client.request_otp(body.mobile)
    _last_otp_at[body.mobile] = time.time()
    return {"sent": True}


@_route("auth_register")
def auth_register(body: RegisterIn):
    """Step 2 of signup: checks the OTP, then creates the account."""
    _require_unregistered(body.mobile)
    if not pmc_client.validate_otp(body.mobile, body.otp):
        raise HTTPException(401, "wrong or expired OTP")
    r = pmc_client.register(**body.model_dump(exclude={"otp"}))
    res = r.get("result")
    if not isinstance(res, dict) or not res.get("token"):
        raise HTTPException(502, {"message": "PMC didn't register it", "pmc_reply": r})
    return _session_out({"mobile": body.mobile, "token": res["token"], "user_id": res.get("userId"),
                         "first_name": body.first_name, "email": body.email})


# --- lookups --------------------------------------------------------------

@_route("categories")
def categories(s: Session):
    return pmc_client.categories(s)


@_route("subcategories")
def subcategories(category_id: int, s: Session):
    return pmc_client.subcategories(s, category_id)


@_route("wards")
def wards(s: Session):
    return pmc_client.wards(s)


@_route("prabhags")
def prabhags(ward_id: int, s: Session):
    return pmc_client.prabhags(s, ward_id)


@_route("locate")
def locate(s: Session, lat: Annotated[float, Query(ge=-90, le=90)],
           lon: Annotated[float, Query(ge=-180, le=180)]):
    hit = ward_locator.detect_chain(s, lat, lon)
    if hit is None:
        raise HTTPException(404, "couldn't match this point to a PMC ward")
    return hit


# --- complaints -----------------------------------------------------------

@_route("my_complaints")
def my_complaints(s: Session):
    return pmc_client.my_complaints(s)


@_route("file_complaint", status_code=201)
def file_complaint(body: ComplaintIn, s: Session):
    return {"token_no": pmc_client.file_complaint(s, **body.model_dump())}


@_route("track")
def track(token_no: Annotated[str, PathParam(pattern=r"^[A-Za-z0-9]{3,20}$")]):
    """Status of any complaint by token number, via the legacy portal. No login."""
    try:
        return legacy_status.check_status(token_no)
    except ValueError:
        raise HTTPException(404, f"no complaint found for token {token_no}")


# --- wiring ---------------------------------------------------------------

def _pmc_error(request: Request, exc: requests.RequestException) -> JSONResponse:
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        code = exc.response.status_code
        if code in (401, 403):
            return JSONResponse(status_code=401,
                                content={"detail": "PMC rejected the session, log in again"})
        return JSONResponse(status_code=502, content={"detail": f"PMC returned HTTP {code}"})
    if isinstance(exc, requests.Timeout):
        return JSONResponse(status_code=504, content={"detail": "PMC timed out"})
    if isinstance(exc, requests.JSONDecodeError):
        return JSONResponse(status_code=502, content={"detail": "PMC sent a non-JSON response"})
    return JSONResponse(status_code=502, content={"detail": "couldn't reach PMC"})


def install(app: FastAPI) -> None:
    """Mount these routes and the PMC error handlers on app."""
    app.include_router(router)
    app.add_exception_handler(requests.RequestException, _pmc_error)
    app.add_exception_handler(pmc_client.PMCError,
                              lambda req, e: JSONResponse(status_code=502, content={"detail": str(e)}))
