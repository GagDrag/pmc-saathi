 #!/usr/bin/env python3
"""One-time setup: write .env with your PMC Care mobile number."""

from __future__ import annotations

import secrets
import sys
from pathlib import Path

from pmc_client import normalize_mobile

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


def prompt_mobile() -> str:
    """Prompt until an Indian mobile number is entered; return it as +91XXXXXXXXXX."""
    while True:
        raw = input("Mobile number registered with PMC Care (10 digits): ")
        try:
            return normalize_mobile(raw)
        except ValueError:
            print("  That doesn't look like an Indian 10-digit mobile number, try again.")


def main() -> int:
    """Prompt for a mobile number and write .env, keeping any other settings in it."""
    if ENV_PATH.exists():
        overwrite = input(f"{ENV_PATH} already exists. Change the mobile number? "
                          f"(other settings are kept) [y/N] ").strip().lower()
        if overwrite != "y":
            print("Left .env unchanged.")
            return 0

    mobile = prompt_mobile()
    old = ENV_PATH.read_text().splitlines() if ENV_PATH.exists() else []
    keep = [l for l in old if not l.startswith(("PMCCARE_MOBILE=", "PMCCARE_BASE_URL="))]
    if not any(l.startswith("SESSION_SECRET=") for l in keep):
        keep.append(f'SESSION_SECRET="{secrets.token_urlsafe(32)}"')  # for the API server
    ENV_PATH.write_text("\n".join([f'PMCCARE_MOBILE="{mobile}"',
                                   'PMCCARE_BASE_URL="https://api.pmccare.in"', *keep]) + "\n")
    print(f"Wrote {ENV_PATH}. You're ready to run scripts/report.py or the API.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())