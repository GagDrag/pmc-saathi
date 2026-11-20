# Real PMC test

Every automated test runs against a **fake** PMC. This checklist proves the code against the
**real** `api.pmccare.in`. Part A takes ~10 minutes and sends **one SMS** to your phone.
Part B (registration) is optional and creates a **real PMC Care account**.

It answers the open questions:
- ~~does PMC want the mobile as `9876543210` or `+919876543210`?~~ `+91` only (2026-09-21)
- what does PMC send back for a wrong OTP?
- ~~can someone register fully through our API, without visiting pmccare.in?~~ yes (2026-09-21, Part B)

---

## 0. Setup (once)

```bash
cd pmc-saathi
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe scripts\init.py
```

`init.py` asks for your PMC Care mobile and writes `.env` (git-ignored) with it and a `SESSION_SECRET`.

## 1. Start the server with PMC logging on

```powershell
cd scripts
$env:PMCCARE_DEBUG = "1"
..\.venv\Scripts\python.exe -m uvicorn main:app
```

`PMCCARE_DEBUG` makes the server print every call to PMC and PMC's raw reply in this window
(passwords, tokens and OTPs are masked). **Keep this window visible.** Open
**http://127.0.0.1:8000/docs**. On each route: click it → **Try it out** → fill in → **Execute**.

## Part A: login + lookups (your registered number)

| # | Route | Body / input | Expected | Proves |
|---|---|---|---|---|
| 1 | `POST /auth/otp` | `{"mobile": "+923001234567"}` | **422** | other country codes are rejected before PMC is called |
| 2 | `POST /auth/otp` | `{"mobile": "<your 10 digits>"}` | `{"sent": true}` **and an SMS** | OTP works |
| 3 | `POST /auth/verify` | `{"mobile": "...", "otp": "000000"}` (deliberately wrong) | **401** "wrong or expired OTP" | **copy PMC's raw reply** from the server window |
| 4 | `POST /auth/verify` | `{"mobile": "...", "otp": "<code from SMS>"}` | `session_token`, `expires_at`, your `first_name` / `email` | real login works |
| 5 | **Authorize** (top right) | paste `session_token` → Authorize → Close | lock icons close | |
| 6 | `GET /categories` | – | list incl. "Road, pavement…", "Water Supply" | PMC accepts our token |
| 7 | `GET /categories/{category_id}/subcategories` | an `id` from step 6 | list | |
| 8 | `GET /wards` | – | wards, no duplicates | |
| 9 | `GET /wards/{ward_id}/prabhags` | an `id` from step 8 | list | |
| 10 | `GET /locate` | `lat` / `lon` of your home (Google Maps → right-click → copy coords) | your ward + prabhag | ward matching works on real names |
| 11 | `GET /complaints` | – | your past complaints, or `[]` | |
| 12 | `GET /track/{token_no}` | a token from step 11 (or `WA256398`) | status + timeline | legacy portal works |

**Do NOT run `POST /complaints`**: it files a **real** complaint.
Steps 2/3 share a **60s cooldown** per number (`429` = wait a minute). Do step 4 soon after step 2, because the OTP expires.

## Part B: registration (optional, needs a number with NO PMC Care account)

Only with the number owner's OK: this creates a **real government account** in their name.

| # | Route | Body | Expected |
|---|---|---|---|
| B0 | `POST /auth/register/otp` | `{"mobile": "<new number>"}` | `{"sent": true}` + SMS |
| B1 | `POST /auth/register` | `{"first_name": "...", "mobile": "<new number>", "otp": "<from SMS>", "email": "...", "password": "<8+ chars, Aa1 + one of @$!%*#?&>", "dob": "YYYY-MM-DD", "gender": "M", "address": "<area>, Pune"}` | `session_token`. If `502`, `detail.pmc_reply` has PMC's reply |
| B2 | `POST /auth/otp` → `POST /auth/verify` | the new number | SMS + `session_token`, so the account works for normal login |
| B3 | pmccare.in website | log in with the new number | the account shows up there too |

With a number that's already registered, `/auth/register` just returns `409` and PMC's `registerUser` is never called.

---

## Report back

```
Real PMC test — date: ____   tester: ____

1  +92 rejected:            ✅ / ❌
2  /auth/otp:               ✅ / ❌  SMS? yes / no
3  wrong OTP:               status = ____  PMC raw reply = ____
4  /auth/verify real OTP:   ✅ / ❌
6-9 lookups:                ✅ / ❌  ward duplicates? yes / no
10 /locate:                 ✅ / ❌  detected = ____  correct? yes / no
11 /complaints:             ✅ / ❌
12 /track:                  ✅ / ❌
B  register:                skipped / ✅ / ❌  PMC raw reply = ____

Anything ❌ → paste the full response + server window lines here:
```

## If something fails

| Symptom | Likely cause | Fix |
|---|---|---|
| `404` not registered, but you are on pmccare.in | PMC stores the number in a third form | paste the `loginWithPassword` lines + the number as the website shows it |
| Step 3 gives `502`, not `401` | PMC reports a wrong OTP in a shape we didn't expect | handle it in `verify_otp` (`scripts/pmc_client.py`) |
| Step 4 `401` with the right OTP | OTP expired, or PMC's success reply looks different | retry quickly, else paste the reply |
| Step 6+ `401` "log in again" | PMC rejected the token | check the `authorization: jwt` header in `pmc_client._call` |
| `500` "SESSION_SECRET is not set" | `.env` missing the secret | re-run `scripts\init.py` |
| `/locate` `404` for a Pune address | map ward names don't match PMC's | loosen the matching in `ward_locator.py` |
| B1 `502` with `code: 202` | PMC didn't see a validated OTP | redo B0, use the new code quickly |
