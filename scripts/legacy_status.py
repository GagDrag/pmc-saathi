"""Client for the legacy PMC complaint status portal (complaint.pmc.gov.in).

This is a separate system from PMC Care (api.pmccare.in) — no login, no
token, just a public token-number lookup."""

from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

import certifi
import requests

# base URL + paths live in spec/pmc_endpoints.json (legacy_portal)
EP = json.loads((Path(__file__).resolve().parent.parent / "spec" / "pmc_endpoints.json")
                .read_text(encoding="utf-8"))["legacy_portal"]
BASE_URL = EP["base_url"]

# complaint.pmc.gov.in doesn't send its intermediate TLS cert (browsers fetch it themselves,
# Python doesn't), so we verify against certifi + that intermediate. It's GlobalSign's public
# cert that every browser downloads anyway, nothing secret, so copying it is harmless.
# Expires 2027-05-21; if PMC switches certs, point PMC_LEGACY_CA_CERT at the new one.
DEFAULT_CERT = Path(__file__).resolve().parent / "data" / "globalsign_alphassl_ca_2025.pem"


@functools.cache
def _ca_bundle() -> str:
    """Write certifi's roots + the portal's intermediate to a temp file once; return its path."""
    cert = Path(os.environ.get("PMC_LEGACY_CA_CERT") or DEFAULT_CERT)
    text = Path(certifi.where()).read_text(encoding="utf-8") + cert.read_text(encoding="utf-8")
    name = f"pmc_legacy_ca_{hashlib.sha256(text.encode()).hexdigest()[:12]}.pem"
    bundle = Path(tempfile.gettempdir()) / name
    if not bundle.exists():
        bundle.write_text(text, encoding="utf-8")
    return str(bundle)


def token_to_com_id(token_no: str) -> str | None:
    """Resolve a token number (e.g. 'WA256398') to its internal comId.

    curl -s -X POST https://complaint.pmc.gov.in/rptTokenDetailsByTokenCitizen \\
      -d 'tokenNo=WA256398&comId=&pageMode=&reopenFlag=&reopenReasonId=&reopenRemark='
    """
    r = requests.post(
        f"{BASE_URL}/{EP['token_to_com_id']}",
        data={
            "tokenNo": token_no, "comId": "", "pageMode": "",
            "reopenFlag": "", "reopenReasonId": "", "reopenRemark": "",
        },
        timeout=30,
        verify=_ca_bundle(),
    )
    r.raise_for_status()
    m = re.search(r'id="(\d{4,})"[^>]*name="btnTrack"|name="btnTrack"[^>]*id="(\d{4,})"', r.text)
    if not m:
        return None
    return m.group(1) or m.group(2)


def track_by_com_id(com_id: str) -> dict[str, Any]:
    """Fetch full status and history for a comId.

    curl -s -X POST https://complaint.pmc.gov.in/fetchComplaintTrack \\
      -H 'X-Requested-With: XMLHttpRequest' -d 'comId=617929'
    """
    r = requests.post(
        f"{BASE_URL}/{EP['track']}",
        headers={"X-Requested-With": "XMLHttpRequest"},
        data={"comId": com_id},
        timeout=30,
        verify=_ca_bundle(),
    )
    r.raise_for_status()
    return r.json()


_STATUS = {None: "open", "Y": "resolved", "R": "rejected"}


def check_status(token_no: str) -> dict[str, Any]:
    """A complaint's status and timeline by token number. Only that: the portal's full record
    also hands out the complainant's name, mobile, email, Aadhaar and DOB to anyone with the token."""
    com_id = token_to_com_id(token_no)
    if not com_id:
        raise ValueError(f"No complaint found for token {token_no!r}")
    d = track_by_com_id(com_id)
    cm = d.get("complaintMaster") or {}
    return {
        "token_no": cm.get("tokenNo"),
        "status": _STATUS.get(cm.get("isResolved"), cm.get("isResolved")),
        "category": (cm.get("categoryDetailId") or {}).get("ccdName"),
        "ward": (cm.get("wardId") or {}).get("wamName"),
        "prabhag": (cm.get("prabhagId") or {}).get("prmName"),
        "expected_date": d.get("expected_date"),
        "timeline": [{k: t.get(k) for k in ("date", "status", "action", "department", "remark")}
                     for t in d.get("lstTrack") or []],
    }