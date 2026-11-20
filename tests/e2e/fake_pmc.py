"""Stand-in for api.pmccare.in so e2e tests never send a real SMS or file a real complaint.

Serves the paths in spec/pmc_endpoints.json with the example responses in tests/fixtures/pmc.json. Only behaviour that depends on
the request (wrong OTP, unknown category/ward, which mobile format PMC "knows") lives here.
Tests steer it via /_fake/*: user_state, force an HTTP status or a non-JSON body
on a path, reject complaints, and read back every request it received.
"""

import copy
import json
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse

ROOT = Path(__file__).resolve().parents[2]
URLS = json.loads((ROOT / "spec" / "pmc_endpoints.json").read_text(encoding="utf-8"))["pmc_care"]
EP = json.loads((ROOT / "tests" / "fixtures" / "pmc.json").read_text(encoding="utf-8"))
BY_PATH = {URLS[name]: name for name in EP if name in URLS}
JWT = EP["verify_otp"]["response"]["result"]["token"]
OTP = EP["verify_otp"]["request"]["veriCode"]

app = FastAPI()
state: dict = {}


def _reset() -> None:
    state.clear()
    state.update(user_state="registered", fail={}, bad_json=[],
                 reject_complaint=False, requests=[])


_reset()


@app.post("/_fake/reset")
def reset():
    _reset()
    return {"ok": True}


@app.post("/_fake/set")
async def set_state(request: Request):
    state.update(await request.json())
    return {"ok": True}


@app.get("/_fake/requests")
def seen():
    return state["requests"]


def _answer(name: str, body: dict):
    e = EP[name]
    if name in ("verify_otp", "validate_otp") and body.get("veriCode") != OTP:
        return copy.deepcopy(e["response_wrong_otp"])
    if name == "submit_complaint" and state["reject_complaint"]:
        return copy.deepcopy(e["response_rejected"])
    out = copy.deepcopy(e["response"])
    if name == "check_mobile":
        mobile = body.get("mobile", "")
        mobile = mobile if mobile.startswith("+") else "+" + mobile  # what real PMC does
        known = mobile.startswith("+91")
        out["result"] = {"mobile": mobile, "userState": state["user_state"] if known else "unregistered"}
    elif name == "subcategories" and body.get("categoryId") != e["request"]["categoryId"]:
        out["result"]["lstCategoryDetails"] = []
    elif name == "prabhags" and body.get("wardId") != e["request"]["wardId"]:
        out["result"]["lstPrabhag"] = []
    elif name == "my_complaints":
        for c in out["result"]:
            c["citMobileNumber"] = body.get("citMobileNumber")
    return out


@app.api_route("/{path:path}", methods=["GET", "POST"])
async def pmc(path: str, request: Request):
    raw = await request.body()
    body = json.loads(raw) if raw else {}
    auth = request.headers.get("authorization")
    state["requests"].append({"method": request.method, "path": path, "auth": auth, "body": body})

    if path in state["fail"]:
        code = state["fail"][path]
        return JSONResponse({"code": code, "message": "forced"}, status_code=code)
    if path in state["bad_json"]:
        return PlainTextResponse("<html>maintenance</html>")
    name = BY_PATH.get(path)
    if name is None or EP[name]["method"] != request.method:
        return JSONResponse({"code": 404, "message": "no such fake route"}, status_code=404)
    if EP[name]["auth"] and auth != f"jwt {JWT}":
        return JSONResponse({"code": 401, "message": "Unauthorized"}, status_code=401)
    return _answer(name, body)
