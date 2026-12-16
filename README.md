# CivicShield 🛡️

**Food Safety, Made Public.**

A citizen-powered food safety transparency platform for Hyderabad — combining FSSAI license verification, anonymous citizen reports, official inspector audits, and dish safety ratings in one working demo.

> M.Tech Project · Computer Science & Engineering · Amity University Hyderabad · Mar 2026
> **D Satvik (15) · C Ajay (32)** · Guide: Dr Ratnanjali Tiwari

---

## Live Demo

Open `index.html` directly in any browser. No server, no setup, no installation required.

---

## What It Does

| Feature | Description |
|---|---|
| **FSSAI Verification** | 14-digit license number and validity status per venue |
| **Area Safety Heatmap** | 15 Hyderabad areas color-coded by average safety score |
| **Citizen Reports** | Anonymous 11-item hygiene checklist with adulteration alerts |
| **Inspector Audits** | Official FSSAI inspector reports with public attribution |
| **Dish Ratings** | Best dishes, healthy options, popular picks per venue |
| **Chain Branches** | All branches ranked — best branch auto-highlighted |
| **Owner Contacts** | Public contact info per establishment |
| **Healthy Filter** | One-click filter for venues with healthy menu options |

---

## Dataset

- **114 venues** across **15 Hyderabad areas**
- Areas: Banjara Hills, Jubilee Hills, Hitech City, Gachibowli, Kukatpally, Ameerpet, Secunderabad, Begumpet, Charminar, Abids, LB Nagar, Dilsukhnagar, Uppal, Kondapur, Himayatnagar
- **65 FSSAI verified** · **8 expired** · **19 unregistered**
- **8 named FSSAI inspectors** with designations and audit verdicts
- **14 restaurant chains** with branch comparison
- **400+ dishes** catalogued with best/healthy/popular tags

---

## Project Structure

```
CivicShield/
├── index.html          # Complete self-contained demo (no build step)
├── backend_app.py      # Flask REST API (for production deployment)
├── hotels.json         # Venue dataset
└── README.md
```

---

## Running the Demo

**Browser (instant — no setup):**
```bash
# Just open index.html in Chrome, Firefox, or Edge
```

**Flask backend (production):**
```bash
pip install flask flask-cors
python backend_app.py
# API at http://localhost:5000
```

---

## Tech Stack

| Layer | Technology |
|---|---|
| Frontend | HTML5 · CSS3 · Vanilla JavaScript |
| Fonts | Montserrat (body) · Syne (headings) |
| Backend | Python · Flask · Flask-CORS |
| Database | JSON (demo) → PostgreSQL (production) |
| Data Source | FSSAI FOSCOS API · Manual curation |

---

## ICEDIP Model

| Phase | Action | Outcome |
|---|---|---|
| **I — Identify** | Mapped India's food safety reporting gap | 87,000+ annual complaints, <2% resolved publicly |
| **C — Collect** | FSSAI FOSCOS API, Hyderabad venue data | 114 venues, 400+ dishes, 8 inspectors |
| **E — Evaluate** | Assessed Zomato, Swiggy, FSSAI portal | No platform merges citizen + inspector + FSSAI |
| **D — Design** | Flask + PostgreSQL, dual reporting UI | Orange-red civic palette, FSSAI blocks per venue |
| **I — Implement** | Full working browser demo | Heatmap, chain tracking, dish ratings, reports |
| **P — Promote** | M.Tech poster, AUH Mar 2026 | GitHub open source, India-wide roadmap |

---

## Scaling Roadmap

```
Phase 1 (Now)      → Hyderabad demo, 114 venues, static HTML      ✓ Done
Phase 2 (3-6 mo)   → Flask + PostgreSQL, city selector, live API
Phase 3 (6-18 mo)  → India-wide, crowd-sourced, mobile app
Phase 4 (18+ mo)   → Global, FDA/FSA APIs, AI violation detection
```

---

## FSSAI License Status

| Status | Meaning |
|---|---|
| 🟢 Active | Valid license, number displayed publicly |
| 🟡 Expired | License exists, renewal overdue |
| 🔴 Unregistered | Operating without mandatory FSSAI registration |

Live verification via **FSSAI FOSCOS Open API**: `foscos.fssai.gov.in`

---

## Report System

| Reporter | Identity | Checklist |
|---|---|---|
| Citizen | **Anonymous** | 11-item hygiene checklist |
| FSSAI Inspector | **Public** (name + ID + designation) | 12-item audit + official verdict |

---

## License

MIT — open source, free to use and extend.

---

**D Satvik** · [github.com/gitcoder12](https://github.com/gitcoder12) · M.Tech CSE, Amity University Hyderabad


---

## AI-maintained project notes (secondary — 2026-11-13)

This section supplements the maintainer-authored README above. The original text has been restored verbatim from Git-history baseline `d086e5605aeed282215219abf1c96fb46f8aba6e`; this addendum does not replace or certify the original claims.

- The source tree, runtime data and tests are the implementation source of truth. Do not treat roadmap items, draft PRs or AI-generated descriptions as shipped features.
- Preserve existing maintainer-provided data. Never replace real data with synthetic or placeholder records. Any test fixture must be clearly labelled and isolated from runtime data.
- Mark unverified sources, IDs, records, metrics and external claims as unknown/unverified rather than guessing.
- Verify installation, execution, tests and public claims against the exact current commit before presenting this project to recruiters, researchers or professors.
- See [MODEL_AUDIT_ROUTER.md](MODEL_AUDIT_ROUTER.md) for the independent multi-model review and merge gate.

### Data-provenance warning
The original README's claims about FSSAI records, inspection counts, and live API verification are preserved from the maintainer-authored version; they have not been independently verified in this audit. Do not present any official-looking ID, score, inspection, inspector, owner or phone field as verified without a traceable source. Draft PR #1 was closed without merging and substituted synthetic placeholder venue rows; that PR is not an approved data source or replacement dataset.

---

## Engineering Audit & Handover — 2026-11-17

**Review scope:** default branch `main`; static inspection of `backend_app.py`. Runtime tests were not executed.

### Confirmed findings — updated on 2026-12-16

- Public citizen reports are stored as `unverified` observations and do not change venue scores, licence status, inspection records, or the source `hotels.json` catalogue.
- Inspector-mode submissions are rejected until a real authentication and authorization system exists.
- Request validation bounds hotel IDs, checklist fields/types, and free-text note length.
- CORS is disabled unless explicit origins are supplied through `CIVICSHIELD_ALLOWED_ORIGINS`.
- Flask's automatic static-file route is disabled. Backend source, venue JSON and report JSON are not served as static assets.
- The public report view omits free-text notes to reduce accidental disclosure.
- The local JSON report store uses atomic replacement and an in-process lock, but it is not safe for multi-process production deployments. Use a transactional database before public scale.

### Remaining limitations

1. No authenticated inspector workflow or official FSSAI verification integration is implemented.
2. Citizen reports remain unverified and must not be presented as confirmed hotel violations.
3. The local JSON store has no cross-process transaction/locking guarantee.
4. Rate limiting, abuse controls, appeals, evidence review, correction and expiry workflows remain to be implemented.
5. Frontend integration and production deployment have not been independently verified.

**Verification status:** backend regression tests cover the trust boundary, input validation, non-mutation of venue data, static-file exposure and public-note redaction. This is still an experimental prototype, not an official food-safety authority or production hotel-blacklist service.

---

## Examples Used
- Checking a restaurant's food-safety licence
- Comparing citizen hygiene reports with inspector audits
- Exploring food-safety patterns across Hyderabad areas

---

## Repository navigation

[Alphabetical file index](FILE_INDEX.md)
