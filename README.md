# CivicShield

**A prototype for exploring food-safety reporting workflows.**

CivicShield is an experimental Hyderabad venue-directory and citizen-observation prototype. It demonstrates venue browsing, a sample area score map, a citizen hygiene checklist, and persistence of unverified reports through a Flask API.

## Important data and safety notice

The bundled venue catalogue is a **demonstration dataset**. Venue names, contact details, licence numbers/statuses, inspection records, inspector identities, dishes and safety scores have not been independently verified against official or venue sources. They are not official findings and must not be used to make claims about a real establishment.

Citizen reports are stored with `verification_status: "unverified"`. They do not change venue scores, licence fields or inspection records. Public report views show selected checklist concerns and metadata only; free-text notes are kept out of public API responses.

This repository is not an official food-safety authority, an FSSAI verification service, a certified safety rating, or a public blacklist.

## Current functionality

| Feature | Current status |
|---|---|
| Venue directory and search | Works from bundled sample records |
| Area score map and filters | Calculated from sample scores; not measured safety data |
| Licence and inspection panels | Display unverified sample fields only |
| Citizen report form | Connected to Flask API and persisted to a local JSON file |
| Public report list | Shows unverified report metadata and checklist concerns; omits notes |
| Report summary | Returns aggregate counts by venue |
| Inspector audit submissions | Disabled until a real authenticated authority workflow exists |
| Photo/video evidence | Not connected |
| Official FSSAI verification or authority forwarding | Not implemented |

## Run locally

Requires Python 3.11 or newer.

```bash
git clone https://github.com/Gitcoder12/Civicshield.git
cd Civicshield
python -m venv .venv
```

Activate the virtual environment, then install dependencies and start Flask:

```bash
# Windows PowerShell
.venv\Scripts\Activate.ps1

# macOS / Linux
source .venv/bin/activate

python -m pip install -r requirements.txt
python backend_app.py
```

Open http://127.0.0.1:5000. Use the Flask server rather than opening `index.html` directly, because the citizen report interface calls the API.

The optional CORS allowlist is empty by default. To permit a separately hosted frontend, set `CIVICSHIELD_ALLOWED_ORIGINS` to a comma-separated list of exact origins. Do not use wildcard origins for a public deployment.

## API

| Method and route | Purpose |
|---|---|
| `GET /` | Serves the dashboard |
| `GET /hotels` | Returns the bundled venue catalogue |
| `GET /hotel/<hotel_id>` | Returns one catalogue entry |
| `POST /submit_report` | Validates and persists a citizen observation |
| `GET /reports/summary` | Returns aggregate report counts by venue |
| `GET /reports?hotel_id=<id>&limit=<n>` | Returns public, redacted reports |
| `GET /report/<report_id>` | Returns a single public, redacted report |

Example citizen report:

```json
{
  "hotel_id": 1,
  "mode": "customer",
  "checklist": {
    "clean_dining_area": false,
    "staff_hygiene": true,
    "food_freshness": true,
    "bad_smell": false,
    "pests_seen": false,
    "dirty_utensils": false,
    "food_adulteration": false,
    "food_poisoning": false,
    "foreign_object": false,
    "overcharging": false,
    "no_bill": false
  },
  "notes": "Private reporter note"
}
```

The service marks accepted citizen reports as unverified. It does not authenticate inspector identities or turn an allegation into a confirmed violation.

## Report storage

Reports are stored in `reports.json`, created beside `backend_app.py` when the first report is submitted. Writes use a temporary file and atomic replacement protected by an in-process lock.

This JSON store is suitable only for a local, single-process prototype. Multi-process or public deployments need a transactional database, authentication/authorization, rate limiting, abuse controls, audit history, retention rules, and a reviewed process for corrections and appeals.

## Tests

```bash
python -m pip install -r requirements.txt pytest
python -m pytest -q
```

The GitHub Actions workflow also compiles the backend and tests, checks the embedded dashboard JavaScript with Node.js, and runs the pytest suite for pushes and pull requests targeting `main` or `unified`.

## Next development stage

1. Replace the sample catalogue with traceable, permissioned and dated source data.
2. Add a proper transactional persistence layer and migration strategy.
3. Build evidence review, correction, appeal and expiry workflows before publishing any venue allegation.
4. Add rate limiting and deployment hardening.
5. Implement official inspector authentication only through a verifiable authority integration.

## License

MIT.
