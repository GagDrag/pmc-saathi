# API reference

One place for every route we serve and every PMC endpoint we call, with examples.
The JSON files only hold URLs:

| File | What | Read by |
|---|---|---|
| `spec/api_routes.json` | our routes, `"name": "METHOD /path"` | `scripts/pmc_api.py` |
| `spec/pmc_endpoints.json` | PMC's base URLs + endpoint paths | `scripts/pmc_client.py`, `scripts/legacy_status.py` |
| `tests/fixtures/*.json` | the examples below, as test data | the tests + fake PMC |

**PMC changed a URL?** Edit `spec/pmc_endpoints.json`. **Changed a reply shape?** Edit
`tests/fixtures/pmc.json`, run `pytest tests`, fix what breaks in `scripts/pmc_client.py`.

**Mobile numbers:** 10 digits, `91…` or `+91…` (spaces/dashes ok) → always `+91XXXXXXXXXX`.
Any other country code is a `422`. PMC only understands `+91…`: send it the bare 10 digits and it
looks up `+74…` (checked on real PMC, 2026-09-21).

---

## Our routes

Login: `POST /auth/otp` → `POST /auth/verify` → send the `session_token` as
`Authorization: Bearer <session_token>` on every ✓ route. PMC errors map to: `401` PMC
rejected the session, `502` PMC error / unreachable / non-JSON, `504` PMC timed out.

| Route | Login | Body / params | Returns | Errors |
|---|---|---|---|---|
| `POST /auth/otp` | – | `{"mobile": "9876543210"}` | `{"sent": true}`, **real SMS** | `404` not registered (`detail.registration_url`), `403` blocked, `429` 60s cooldown per number, `422` bad number |
| `POST /auth/verify` | – | `{"mobile": "9876543210", "otp": "4321"}` | `{"session_token", "expires_at", "first_name", "email"}`, 179 days | `401` wrong/expired OTP, `422` bad number or otp not 4-6 digits, `500` no `SESSION_SECRET` |
| `POST /auth/register/otp` | – | `{"mobile": "9876543210"}` | `{"sent": true}`, **real SMS** | `409` already registered, `429` 60s cooldown, `422` bad number |
| `POST /auth/register` | – | see below (incl. the SMS `otp`) | same as `/auth/verify` | `401` wrong/expired OTP, `409` already registered, `502` PMC refused (`detail.pmc_reply` has PMC's reply), `422` bad field |
| `GET /categories` | ✓ | – | `[{"id": 48, "name": "Road, pavement, divider, pits…"}, {"id": 12, "name": "Water Supply"}]` | |
| `GET /categories/{category_id}/subcategories` | ✓ | `category_id=48` | `[{"id": 252, "name": "Repair/re-sufacing of roads/footpaths"}, …]` | `422` not a number |
| `GET /wards` | ✓ | – | `[{"id": 4, "name": "Kothrud - Bavdhan"}, {"id": 6, "name": "Bibwewadi"}]` (deduped) | |
| `GET /wards/{ward_id}/prabhags` | ✓ | `ward_id=4` | `[{"id": 70, "name": "Bavdhan - Kothrud Depot"}, …]` | `422` not a number |
| `GET /locate` | ✓ | `?lat=18.508746&lon=73.783262` | `{"ward_id": 4, "ward_name": "Kothrud - Bavdhan", "prabhag_id": 70, "prabhag_name": "Bavdhan - Kothrud Depot", "distance_km": 0.0}` | `404` no ward match, `422` lat/lon missing/out of range |
| `GET /complaints` | ✓ | – | PMC's list as-is: `[{"tokenNo": "PC45011", "grievanceStatus": "InProcess", …}]` | |
| `POST /complaints` | ✓ | see below | `201 {"token_no": "PC45011"}`, **real complaint** | `502` PMC refused it, `422` bad field |
| `GET /track/{token_no}` | – | `token_no=WA256398` | `{"token_no", "status": "open"/"resolved"/"rejected", "category", "ward", "prabhag", "expected_date", "timeline": [{"date", "status", "action", "department", "remark"}]}`. Trimmed on purpose: the portal's full record carries the complainant's name, mobile, email, Aadhaar and DOB | `404` no such token, `422` not 3-20 letters/digits |

`/locate` is a suggestion from third-party boundary data, matched to PMC's live ward names.
`prabhag_id` is `null` if only the ward matched. Its keys are the same ones `POST /complaints` takes.

**Signup** (confirmed on real PMC, 2026-09-21): `POST /auth/register/otp` texts an OTP, then `POST /auth/register`
checks it and creates the account. Same flow and body as pmccare.in's own signup form; without the OTP step PMC answers `{"code": 202}` ("Please try again"). Same rules as that form: `gender` is `M`/`F`,
`address` is required, and `password` needs 8+ chars with an uppercase, a lowercase, a digit and one of `@$!%*#?&`.

```json
{"first_name": "Ojas", "mobile": "9876543210", "otp": "4321", "email": "ojas@example.com", "password": "Example#123",
 "dob": "2000-01-31", "gender": "M", "address": "Kothrud, Pune",
 "middle_name": "", "last_name": "", "lat": 0, "lon": 0, "referred_by": "", "lang": "en"}
```

**`POST /complaints`** (`image_url`, `landmark`, `location` optional; `location` defaults to `"lat,lon"`)

```json
{"description": "Deep pothole near the bus stop", "latitude": 18.508746, "longitude": 73.783262,
 "category_id": 48, "category_detail_id": 252,
 "ward_id": 4, "ward_name": "Kothrud - Bavdhan", "prabhag_id": 70, "prabhag_name": "Bavdhan - Kothrud Depot",
 "image_url": "https://bucket.example.com/potholes/IMG_1.jpg", "landmark": "near bus stop"}
```

---

## PMC endpoints we call

### `api.pmccare.in` (PMC Care app backend)

Logged-in calls send `authorization: jwt <token>` (lowercase header, `jwt` not `Bearer`).
The JWT from `verify_otp` lives 180 days.

| Name | Call | Body | Reply |
|---|---|---|---|
| `check_mobile` | `POST authenticationConfiguration/v1/loginWithPassword` | `{"mobile": "+919876543210", "facebookId": null, "googleId": null, "twitterId": null}` | `{"code": 200, "result": {"mobile": "+919876543210", "userState": "registered"}}`; `userState` = `registered` / `unregistered` / `blocked`. Lookup only, no SMS |
| `request_otp` | `POST authenticationConfiguration/v1/verification` | `{"mobile": "+919876543210"}` | `{"code": 200, "result": {}, "message": "generateVerfCode"}`, **real SMS** |
| `verify_otp` | `POST authenticationConfiguration/v1/verification/verify/login` | `{"mobile": "+919876543210", "veriCode": "4321", "fcmToken": ""}` | `{"code": 200, "result": {"token": "eyJ…", "userId": "U3886…", "userState": "registered", "firstName": "Ojas", "emailId": "ojas@example.com"}}`. Wrong OTP: unverified, we treat any 4xx or reply without a token as wrong |
| `validate_otp` | `POST authenticationConfiguration/v1/verification/verify` | `{"mobile": "+919876543210", "veriCode": "4321"}` | `{"code": 200}` right, `{"code": "Error"}` wrong. Signup only, before `register` |
| `register` | `POST user/v1/registerUser` | same as pmccare.in's signup form: `{"firstName", "middleName", "lastName", "gender": "M", "DOB": "MM-DD-YYYY", "mobile": "+91…", "address": ["…"], "area": "", "zone": "", "city": "", "state": "", "country": "", "pinCode": "", "emailId", "drivingLicence": "", "referredBy": "", "aadharCard": "", "password": <AES-128-CBC key=iv=0123456789abcdef0123456789abcdef, base64>, "createdSource": "Web", "sourceLocation": "Web", "lang": "en", "lat", "long", "fcmToken": []}` | `{"code": 200, "result": {"token", "userId", …}}`; `{"code": 202}` if the OTP wasn't validated first |
| `categories` | `GET user/v1/GrievanceCtrl/getNewCategoryList` | – | `{"result": {"lstCategory": [{"ccmId": 48, "ccmName": "Road, …"}]}}` |
| `subcategories` | `POST user/v1/GrievanceCtrl/getNewSubCategoryList` | `{"categoryId": "48"}` | `{"result": {"lstCategoryDetails": [{"ccdId": 252, "ccdName": "Repair/re-sufacing of roads/footpaths"}]}}` |
| `wards` | `POST user/v1/getWardList` | `{}` | `{"result": [{"wardId": 4, "wardName": "Kothrud - Bavdhan"}, …]}`, with repeats |
| `prabhags` | `POST user/v1/GrievanceCtrl/getNewPrabhag` | `{"wardId": "4"}` | `{"result": {"lstPrabhag": [{"prmId": 70, "prmName": "Bavdhan - Kothrud Depot"}]}}` |
| `my_complaints` | `POST user/v1/GrievanceCtrl/getGrievanceListByMobile` | `{"citMobileNumber": "+919876543210"}` | `{"result": [{"tokenNo": "PC45011", "grievanceStatus": "InProcess", …}]}` |
| `submit_complaint` | `POST user/v1/GrievanceCtrl/addGrievanceDirectly` | see below | `{"code": 200, "result": "PC45011", "message": "Girevance added successfully"}` (PMC's typo); anything but `code: 200` = refused. **Real complaint** |

`submit_complaint` body (`scripts/pmc_client.py:file_complaint` builds it):

```json
{"userId": "U38861781455196256", "citMobileNumber": "+919876543210",
 "citEmail": "ojas@example.com", "citFirstName": "Ojas", "citMiddleName": "NA", "citLastName": "NA",
 "categoryDetailId": 252, "categoryId": 48,
 "wardOfficeId1": 4, "gisWardName": "Kothrud - Bavdhan", "gisWardName_mar": "",
 "prabhagId1": 70, "gisPrabhagName": "Bavdhan - Kothrud Depot", "gisPrabhagName_mar": "",
 "pethId1": null, "gisPethName": "Select", "gisPethName_mar": "", "gisBPPethNo": "",
 "description": "Deep pothole near the bus stop", "currentLocation": "Pune",
 "location": "18.508746,73.783262", "landmark": "near bus stop",
 "latitude": 18.508746, "longitude": 73.783262, "image": "", "image1": "",
 "attachment": [{"type": "image", "uri": "https://bucket.example.com/potholes/IMG_1.jpg"}],
 "applicationType": 1, "startFrom": "", "handleAt": "", "artId": 1, "startArtId": 1}
```

PMC never fetches `attachment.uri`. Any public photo URL works.

### `complaint.pmc.gov.in` (old status portal, no login)

| Name | Call | Body (form-encoded) | Reply |
|---|---|---|---|
| `token_to_com_id` | `POST rptTokenDetailsByTokenCitizen` | `tokenNo=WA256398&comId=&pageMode=&reopenFlag=&reopenReasonId=&reopenRemark=` | HTML; the internal `comId` is scraped from the `btnTrack` button's id |
| `track` | `POST fetchComplaintTrack` (header `X-Requested-With: XMLHttpRequest`) | `comId=617929` | `{"complaintMaster": {"tokenNo": "WA256398", "isResolved": null, …}, "lstTrack": [{"date": "30/07/2026 01:37:33 PM", "action": "Assigned"}, …]}`; `isResolved`: `null` open, `"Y"` resolved, `"R"` rejected |

The portal doesn't send its intermediate TLS cert, so `scripts/legacy_status.py` verifies
against certifi + the public GlobalSign intermediate in `scripts/data/` (override with
`PMC_LEGACY_CA_CERT`).
