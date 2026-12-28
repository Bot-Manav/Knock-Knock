# Knock-Knock — Privacy Leak Scanner

A full-stack web privacy transparency scanner (**FastAPI + Playwright + BeautifulSoup + React**) that compares what a public website's privacy policy claims against the outbound third-party requests it makes in a headless browser.

> **Clarification:** Knock-Knock is a **Privacy Leak Scanner**, *not* a WebSocket chat or real-time communication platform. This repository contains zero WebSocket code.

> **Live Demo Status:** An Azure Container Apps URL was previously referenced for this project (`https://knock-knock-frontend.ashydune-0ee80f94.southeastasia.azurecontainerapps.io`), but requests timed out during the 2026-12-28 audit. Treat the hosted demo as **unverified / currently offline** unless redeployed and confirmed.

---

## Problem Statement

Modern websites commonly contact third-party analytics, advertising, and tracking domains when a page loads. Site owners and visitors often have no quick way to check whether those observed outbound connections are actually disclosed in the site's published privacy policy. Knock-Knock loads a user-supplied URL in headless Chromium, inspects the captured requests alongside the privacy policy text, and summarizes potential transparency gaps in plain language.

---

## What It Really Does

### Scan Modes

Mode behavior is enforced in `backend/main.py` and shaped in `backend/analyzer/report_formatter.py`:

| Mode | Scope | Returned Data |
| --- | --- | --- |
| **Simple scan** (default) | Homepage only, `standard` depth (15s timeout) | Scores, up to 5 trackers (`domain`, `company`, `type`), up to 2 policy highlights, up to 2 plain-language insights, up to 2 compliance insights, and a summary-only `data_flow` count. Specific mismatch messages, leak strings, and third-party partner domains are withheld (`mismatches_hidden`, `leak_alert`, `summary_only`). |
| **Master scan** (authorized audits) | Homepage + user-supplied `additional_pages`, optional `policy_url` or pasted `policy_text`, `standard` (15s/page) or `thorough` (25s/page) depth | Full detected tracker list, mismatch list, leak-signal notes, full `data_flow` partner domains, compliance insights, website profile details, and scan metadata. |

### Verified Capabilities

- **Traffic capture (`backend/scanner/traffic_capture.py`)** — Launches headless Chromium via Playwright, navigates only to user-supplied URLs, and records outbound request URL, domain, method, POST body, payload size, and timestamp.
- **Tracker detection (`backend/analyzer/tracker_detector.py`, `behavior_classifier.py`)** — Substring-matches observed domains against a 42-entry `backend/data/tracker_db.json`, then falls back to heuristic behavior classification for unknown domains.
- **Passive leak-signal checks (`backend/analyzer/leak_detector.py`)** — Scans captured URLs and POST bodies using regex/keyword matching for email-like values, location keywords (`latitude`, `longitude`, `lat=`, `lon=`), and cookie/session keywords (`cookie`, `set-cookie`, `_ga`, `_fbp`, `sessionid`). Reports at most one summary note per category.
- **Privacy policy scraping & comparison (`backend/policy/policy_scraper.py`, `policy_analyzer.py`)** — Fetches policies with `requests` + BeautifulSoup (with Playwright fallback for dynamic pages) or accepts raw `policy_text` in Master mode, extracts disclosure claims via regex, and flags mismatches against observed tracker types.
- **Heuristic scoring (`backend/analyzer/risk_engine.py`)** — Computes a 0–100 `risk_score` (based on tracker count and leak-signal count) and a 0–100 `transparency_score` (starting at 100, deducting 50 if no policy is analyzed and 20 per mismatch).
- **Explainability & dashboard (`backend/analyzer/explainability.py`, `compliance_insights.py`, `frontend/src/`)** — Renders summary charts, tracker table, policy insights, data-flow overview, plain-language notes, and compliance suggestions.

Invalid or unreachable URLs return HTTP error responses rather than generating placeholder reports.

---

## Screenshots

No screenshots are currently saved in this repository. During the 2026-12-28 verification pass, `fastapi`, `uvicorn`, `playwright`, and Docker were not installed on the verification host, so the app could not be launched locally to capture UI screenshots.

---

## Tech Stack

Verified from `backend/requirements.txt`, `frontend/package.json`, `backend/Dockerfile`, `frontend/Dockerfile`, `docker-compose.yml`, and `.github/workflows/azure-deploy.yml`:

| Layer | Technologies |
| --- | --- |
| **Backend** | Python (3.11 in Docker), FastAPI `0.136.1`, Uvicorn `0.46.0`, Gunicorn `23.0.0`, Pydantic `2.13.3`, Playwright `1.59.0` (Chromium), BeautifulSoup4 `4.14.3`, Requests `2.33.1` |
| **Frontend** | React `19.2.5`, Vite `8.x`, Tailwind CSS `4.x`, Chart.js `4.5.1` (`react-chartjs-2`), React Router `7.x`, Axios `1.x`, Lucide React |
| **Containers & Proxy** | Docker, Docker Compose, unprivileged Nginx (`nginxinc/nginx-unprivileged:1.27-alpine` on port `8080`) |
| **CI/CD** | GitHub Actions workflow targeting Docker Hub + Azure Container Apps (`.github/workflows/azure-deploy.yml`) |

*Note:* `frontend/README.md` is the unmodified default Vite + React template.

---

## Project Structure

```text
Knock-Knock/
├── .github/workflows/
│   └── azure-deploy.yml        # Docker build & Azure Container Apps deploy workflow
├── backend/
│   ├── analyzer/               # Tracker, behavior, leak, risk, explainability, formatting
│   ├── data/
│   │   └── tracker_db.json     # 42-entry known tracker database
│   ├── policy/                 # Policy scraper & regex claim analyzer
│   ├── scanner/                # Playwright capture, SSRF validator, Chromium flags
│   ├── tests/
│   │   └── test_security.py    # 69 security & SSRF unit tests
│   ├── Dockerfile              # Non-root Python 3.11 + Chromium image (UID 10001)
│   ├── main.py                 # FastAPI app, middleware, rate limiter, API endpoints
│   ├── requirements.txt
│   └── test_analyzer.py        # Legacy analyzer script (see Known Limitations)
├── frontend/
│   ├── src/
│   │   ├── components/         # RiskScore, TrackerTable, DataFlowView, PolicyInsights, etc.
│   │   ├── pages/              # Home.jsx, Report.jsx
│   │   ├── utils/              # validateUrl.js
│   │   └── App.jsx             # Router, Header, Footer ("team Falcons")
│   ├── .env.example
│   ├── Dockerfile              # Multi-stage Node 20 build -> unprivileged Nginx (port 8080)
│   ├── nginx.conf              # Port 8080, server_tokens off, security headers
│   ├── package.json
│   └── package-lock.json
├── .env.example                # Backend environment variable template
└── docker-compose.yml          # Local backend (8000) + frontend (80 -> 8080)
```

---

## API Reference

### `GET /health`

Returns `200 OK` with `{"status": "ok"}`.

### `POST /api/scan`

Request body (`ScanRequest` in `backend/main.py`):

```json
{
  "url": "https://example.com",
  "policy_url": null,
  "policy_text": null,
  "website_details": {
    "scan_mode": "simple",
    "scan_depth": "standard",
    "additional_pages": null,
    "name": null,
    "category": null,
    "scan_purpose": null,
    "notes": null
  }
}
```

Response codes (verified in `backend/main.py`):

| Status | Meaning |
| --- | --- |
| `200` | Scan completed; returns report shaped for `simple` or `master` mode. |
| `400` | Invalid URL, blocked local/private/reserved destination, invalid `policy_url`, or invalid `additional_pages` entry. |
| `401` | Missing or invalid `X-API-Key` header (enforced when `API_KEY` is set). |
| `422` | Target website could not be reached by Playwright (or request payload failed Pydantic validation). |
| `429` | Per-client-IP rate limit exceeded or concurrent scan cap reached. |
| `500` | Unexpected server error. Returns a generic message (`"An unexpected error occurred during the scan."`); details are logged server-side. |

---

## Setup & Environment Variables

### Option 1: Docker Compose (Recommended for full local stack)

```bash
cp .env.example .env
# Edit .env if needed (set API_KEY for non-local exposure)
docker compose up --build
```

- Backend API: `http://localhost:8000` (Swagger UI: `http://localhost:8000/docs`)
- Frontend UI: `http://localhost` (host port `80` mapped to container unprivileged port `8080`)

*Untested on this host:* Docker builds were not executed during the 2026-12-28 verification pass.

### Option 2: Manual Local Development

**Backend** (Python 3.10+ locally; Dockerfile uses 3.11):

```bash
cd backend
python -m venv venv
# Windows PowerShell: venv\Scripts\Activate.ps1
# macOS/Linux:        source venv/bin/activate
pip install -r requirements.txt
playwright install chromium
uvicorn main:app --reload
```

Or run `python main.py` with `UVICORN_RELOAD=true` in your environment.

**Frontend** (Node.js 18+):

```bash
cd frontend
npm ci
npm run dev
```

Frontend dev server defaults to `http://localhost:5173`. Copy `frontend/.env.example` to `frontend/.env` to override `VITE_API_BASE_URL`.

*Untested on this host:* `fastapi`, `uvicorn`, and `playwright` were not installed on the verification host, so starting the live backend/browser scan flow could not be tested here.

### Environment Variables

See `.env.example` (backend) and `frontend/.env.example` (frontend):

| Variable | Scope | Default | Description |
| --- | --- | --- | --- |
| `ALLOWED_ORIGINS` | Backend | Localhost origins (`5173`, `4173`, `80`, `8080`) | Comma-separated explicit CORS allowlist. Wildcard `*` entries are rejected. |
| `API_KEY` | Backend | *(empty)* | Optional shared secret required in the `X-API-Key` header on `POST /api/scan`. Leave empty for local dev; set a strong random value for public deployments. |
| `HOST` | Backend | `0.0.0.0` | Bind host when running `python backend/main.py`. |
| `PORT` | Backend | `8000` | Bind port when running `python backend/main.py`. |
| `UVICORN_RELOAD` | Backend | `false` | Enables auto-reload when running `python backend/main.py` (`true`/`1`/`yes`). Keep `false` outside dev. |
| `MAX_CONCURRENT_SCANS` | Backend | `2` | Per-process `BoundedSemaphore` limit on simultaneous Playwright scans. |
| `RATE_LIMIT_REQUESTS` | Backend | `10` | Maximum `POST /api/scan` requests per client IP per window. |
| `RATE_LIMIT_WINDOW_SECONDS` | Backend | `60` | Sliding window duration in seconds for the per-IP rate limiter. |
| `PLAYWRIGHT_NO_SANDBOX` | Backend | `false` | Adds `--no-sandbox` to Chromium only when set to `true`/`1`/`yes`. Keep `false` when container seccomp/user namespaces are configured. |
| `VITE_API_BASE_URL` | Frontend | `http://localhost:8000` | Base URL for backend API requests (baked in at Vite build time). |

---

## Verified Tests & Checks

Run on the `cleanup/recruiter-ready` branch:

- `python -m pytest tests/test_security.py -q` (in `backend/`): **69 passed in 0.10s**
- `npm audit --package-lock-only` (in `frontend/`): **found 0 vulnerabilities** *(down from 18 vulnerabilities in the initial 2026-12-28 audit: 2 critical, 10 high, 6 moderate)*
- `python -m py_compile` (recorded in independent verification report): **6 / 6 files passed**
- `python test_analyzer.py` (in `backend/`): **fails (pre-existing)** — exits 1 with `AssertionError` (see Known Limitations below)

---

## Security Notes & Ethical Use

### Ethical Use

Only run Knock-Knock against websites you **own**, operate, or have **written permission** to inspect. Simple scan performs a brief homepage transparency check; Master scan is intended for authorized audits. Do not use this tool to probe internal networks, enumerate hidden paths, or scan targets without authorization.

### Security Hardening Implemented on `cleanup/recruiter-ready`

- **Strict SSRF validation (`backend/scanner/url_validator.py`)** — Allows only `http`/`https` schemes; rejects embedded credentials, control characters/backslashes, internal hostnames/suffixes (`.local`, `.localhost`, `.internal`, `.home.arpa`), raw IPv4/IPv6/mapped-IPv6 literals, octal/hex/decimal `inet_aton` shorthand IPs, RFC1918, loopback, link-local/`169.254.0.0/16`, CGNAT/`100.64.0.0/10`, and `fd00:ec2::/32`. Resolves DNS and rejects destinations resolving to any non-public IP. Applied to `url`, `policy_url`, and `additional_pages`.
- **Redirect & Playwright route guards** — `policy_scraper.py` fetches with `allow_redirects=False`, validates up to `MAX_REDIRECTS = 5` hops individually, and validates extracted policy links. Both Playwright flows (`traffic_capture.py` and `policy_scraper.py`) attach `page.route("**/*", guard_route)` using `should_allow_browser_request()`.
- **Explicit CORS allowlist** — `CORSMiddleware` uses `ALLOWED_ORIGINS` with `*` stripped, `allow_credentials=False`, explicit methods (`GET`, `POST`, `OPTIONS`), and explicit headers (`Content-Type`, `X-API-Key`).
- **Rate limiting, concurrency cap & optional API key** — Per-IP sliding-window rate limiter, `BoundedSemaphore(MAX_CONCURRENT_SCANS)`, optional `API_KEY` verified via `hmac.compare_digest`, and `UVICORN_RELOAD` defaulting to `false`.
- **Security headers & sanitized errors** — Sets `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and `Referrer-Policy: strict-origin-when-cross-origin` on both FastAPI responses and `frontend/nginx.conf` (`server_tokens off`). Unhandled exceptions return a generic `500` message instead of leaking tracebacks.
- **Non-root containers & Chromium sandboxing** — Backend runs as `appuser` (UID `10001`); frontend runs `nginxinc/nginx-unprivileged:1.27-alpine` on port `8080`. Chromium launches without `--no-sandbox` by default.
- **Dependency & repo hygiene** — `frontend/package-lock.json` updated to resolve 18 audited advisories (`npm audit --package-lock-only`: 0 vulnerabilities). Previously tracked `backend/**/__pycache__/*.pyc` files are staged for removal and `.gitignore` was added.

*Note:* If deploying publicly, configure egress firewall/proxy rules blocking RFC1918 and `169.254.169.254` to defend against theoretical DNS-rebinding TOCTOU between validation and browser/socket connection.

---

## Known Limitations

- **In-memory rate limiter & concurrency cap** — `InMemoryRateLimiter` and `BoundedSemaphore` live in process memory. Limits are not shared across multiple Gunicorn workers (`--workers 2` in `backend/Dockerfile`) or container replicas, and reset on restart.
- **Pre-existing `backend/test_analyzer.py` mismatch** — `test_analyzer.py` asserts `len(mismatches) == 2` for `claims2 = ["Specifies data retention policies"]` with Advertising and Analytics trackers, whereas `compare_policy_vs_traffic()` returns **3** mismatches (analytics, third-party sharing, and advertising).
- **CI/CD workflow hardening still pending** — `.github/workflows/azure-deploy.yml` has least-privilege `permissions: { contents: read }`, immutable `${{ github.sha }}` image tags, `env:` binding, and frontend target port `8080`, but action references still use mutable version tags (`@v4`, `@v3`, `@v5`, `@v2`) instead of pinned commit SHAs, and `azure/login@v2` still uses the legacy `AZURE_CREDENTIALS` secret rather than OIDC federated identity.
- **Missing CSP in Nginx** — `frontend/nginx.conf` sets `X-Content-Type-Options`, `X-Frame-Options`, and `Referrer-Policy`, but does not yet define a `Content-Security-Policy` header.
- **DNS-rebinding TOCTOU** — `url_validator.py` validates DNS before navigation/fetch but does not pin the resolved IP at connection time.
- **Heuristic analysis only** — Tracker matching (`tracker_db.json` has 42 entries), leak keyword regexes, policy claim regexes, and point-based scores are heuristic indicators. They are not legal advice and do not guarantee GDPR/CCPA compliance.
- **Runtime not verified on audit host** — Because `fastapi`, `uvicorn`, `playwright`, and Docker were unavailable on the verification host, full end-to-end browser scans and Docker builds were not executed during the 2026-12-28 review.
- **Live deployment unverified** — The previously linked Azure Container Apps URL timed out during the audit.

---

## My Role & Team

Knock-Knock is a **team project** attributed in the app footer (`frontend/src/App.jsx:48`) to **team Falcons** (`Bot-Manav` & `garachviraj`).

---

## License

Provided under the [MIT License](LICENSE).
