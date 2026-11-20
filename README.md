# pmc-saathi
file and track Pune (PMC) civic complaints from a CLI or an API, WhatsApp bot next

## API server

```bash
pip install -r requirements.txt
cp .env.example .env   # set SESSION_SECRET
cd scripts && uvicorn main:app --reload
```

Docs at http://127.0.0.1:8000/docs. Login: `/auth/otp` → `/auth/verify` gives a
`session_token`; send it as `Authorization: Bearer <session_token>` on the rest.

Examples for every route and every PMC endpoint we call: [`docs/API.md`](docs/API.md).
All PMC calls go through one file, `scripts/pmc_client.py` (plain functions), which the API
and the CLI (`scripts/report.py`) both use. Mobile numbers can be 10 digits or `+91`, and are always
sent to PMC as `+91`. Other country codes get a 422.

| Route | Login | What |
|---|---|---|
| `POST /auth/otp` `{mobile}` | – | texts an OTP (60s cooldown per number) |
| `POST /auth/verify` `{mobile, otp}` | – | returns `session_token` (179 days) |
| `POST /auth/register/otp` `{mobile}` | – | signup step 1: texts an OTP to an unregistered number |
| `POST /auth/register` `{first_name, mobile, otp, email, password, dob, gender, address}` | – | signup step 2: creates the PMC account, returns `session_token` |
| `GET /categories` | ✓ | `[{id, name}]` |
| `GET /categories/{id}/subcategories` | ✓ | `[{id, name}]` |
| `GET /wards` | ✓ | `[{id, name}]` |
| `GET /wards/{id}/prabhags` | ✓ | `[{id, name}]` |
| `GET /locate?lat=&lon=` | ✓ | suggested ward/prabhag for a GPS point |
| `GET /complaints` | ✓ | your complaints |
| `POST /complaints` | ✓ | file one, returns `{token_no}` |
| `GET /track/{token_no}` | – | status of any complaint (legacy portal) |

Tests (PMC faked, no SMS, nothing filed):

```bash
pip install -r requirements-dev.txt
pytest tests                  # unit + Playwright e2e (API over HTTP + Swagger UI in Edge)
pytest tests -m "not live"    # skip the read-only calls to the real complaint.pmc.gov.in
```
