"""Click through Swagger UI (/docs) in a real browser, the way a person trying the API would."""

import json
import re

import pytest
from playwright.sync_api import Page, expect

from conftest import API, OTP, ROUTES

R = API
ALL_ROUTES = [(m.lower(), p) for m, p in (r.split() for r in ROUTES.values())]


def op(page: Page, method: str, path: str):
    return page.locator(f"div.opblock-{method}").filter(
        has=page.locator(f".opblock-summary-path[data-path='{path}']"))


def run(page: Page, name: str, body: dict | None = None, params: dict | None = None) -> tuple[str, str]:
    """Expand the route named in spec/api_routes.json, Try it out, fill, Execute. Returns (status, body)."""
    method, path = ROUTES[name].split()
    block = op(page, method.lower(), path)
    block.locator(".opblock-summary").first.click()
    block.get_by_role("button", name="Try it out").click()
    if body is not None:
        block.locator("textarea.body-param__text").fill(json.dumps(body))
    for key, value in (params or {}).items():
        block.locator(f"tr[data-param-name='{key}'] input").fill(str(value))
    block.get_by_role("button", name="Execute").click()
    live = block.locator(".live-responses-table .response").first
    expect(live.locator(".response-col_status")).to_have_text(re.compile(r"\d{3}"), timeout=60_000)
    # undocumented codes render as "401\nUndocumented"
    status = re.search(r"\d{3}", live.locator(".response-col_status").inner_text()).group()
    text = live.locator(".highlight-code pre, pre.microlight").first.inner_text()
    return status, text


@pytest.fixture
def docs(page: Page, api_server) -> Page:
    page.goto(api_server.url + "/docs")
    expect(page.locator(".swagger-ui .info .title")).to_be_visible(timeout=30_000)
    return page


def test_docs_lists_every_route_under_its_tag(docs):
    for method, path in ALL_ROUTES:
        expect(op(docs, method, path)).to_have_count(1)
    for tag in {p.split("/")[1] for _, p in ALL_ROUTES}:
        expect(docs.locator(f"#operations-tag-{tag}")).to_be_visible()
    expect(docs.locator("button.authorize")).to_be_visible()  # HTTPBearer shows up


def test_login_authorize_lookup_and_file_in_swagger(docs, mobile, fake):
    status, text = run(docs, "auth_otp", body={"mobile": mobile})
    assert status == "200" and json.loads(text) == R["auth_otp"]["response"]

    status, text = run(docs, "auth_verify", body={"mobile": mobile, "otp": OTP})
    assert status == "200"
    token = json.loads(text)["session_token"]

    docs.locator("button.authorize").first.click()
    modal = docs.locator(".modal-ux")
    modal.locator("input").first.fill(token)
    # modal buttons carry aria-labels ("Apply credentials"...), so match by class/text
    modal.locator("button.modal-btn.authorize").click()
    expect(modal.locator("button.modal-btn", has_text="Logout")).to_be_visible()
    modal.locator("button.btn-done").click()

    status, text = run(docs, "categories")
    assert status == "200" and json.loads(text) == R["categories"]["response"]

    status, text = run(docs, "prabhags", params=R["prabhags"]["path_params"])
    assert status == "200" and json.loads(text) == R["prabhags"]["response"]

    status, text = run(docs, "locate", params=R["locate"]["query"])
    assert status == "200" and json.loads(text) == R["locate"]["response"]

    complaint = {**R["file_complaint"]["request"], "description": "Pothole filed from Swagger UI"}
    status, text = run(docs, "file_complaint", body=complaint)
    assert status == "201" and json.loads(text) == R["file_complaint"]["response"]
    filed = [r for r in fake.get("/_fake/requests").json() if r["path"].endswith("addGrievanceDirectly")]
    assert filed[-1]["body"]["description"] == "Pothole filed from Swagger UI"
    assert filed[-1]["body"]["citMobileNumber"] == "+91" + mobile


def test_protected_route_without_authorize_is_401(docs):
    status, text = run(docs, "wards")
    assert status == "401" and "Not authenticated" in text


def test_other_country_code_is_rejected(docs):
    status, text = run(docs, "auth_otp", body={"mobile": "+923001234567"})
    assert status == "422" and "Indian mobile" in text


def test_unregistered_number_shows_registration_link(docs, fake, mobile):
    fake.post("/_fake/set", data={"user_state": "unregistered"})
    status, text = run(docs, "auth_otp", body={"mobile": mobile})
    assert status == "404" and "pmccare.in/Login/enter-mobile-number/register" in text


@pytest.mark.live
def test_track_in_swagger_live(docs):
    status, text = run(docs, "track", params=R["track"]["path_params"])
    assert status == "200" and R["track"]["path_params"]["token_no"] in text
