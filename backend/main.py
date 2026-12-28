from collections import deque
from datetime import datetime, timezone
import hmac
import logging
import os
import threading
import time
from typing import Literal, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from scanner.traffic_capture import capture_traffic
from scanner.url_validator import validate_additional_page, validate_scan_url
from policy.policy_scraper import scrape_policy
from policy.policy_analyzer import analyze_policy, compare_policy_vs_traffic
from analyzer.tracker_detector import detect_trackers
from analyzer.leak_detector import detect_leaks
from analyzer.risk_engine import calculate_scores
from analyzer.compliance_insights import build_compliance_insights
from analyzer.explainability import build_explainability_report
from analyzer.report_formatter import format_report_for_mode

logger = logging.getLogger(__name__)

DEFAULT_ALLOWED_ORIGINS = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:4173",
    "http://127.0.0.1:4173",
    "http://localhost:80",
    "http://localhost",
    "http://localhost:8080",
    "http://127.0.0.1:8080",
]


def parse_allowed_origins(raw: str | None) -> list[str]:
    """Parse ALLOWED_ORIGINS env var into an explicit non-wildcard allowlist."""
    if not raw or not raw.strip():
        return list(DEFAULT_ALLOWED_ORIGINS)
    origins = [
        origin.strip().rstrip("/")
        for origin in raw.split(",")
        if origin.strip() and origin.strip() != "*"
    ]
    return origins or list(DEFAULT_ALLOWED_ORIGINS)


class InMemoryRateLimiter:
    """Thread-safe sliding-window per-client-IP rate limiter."""

    def __init__(self, max_requests: int, window_seconds: int) -> None:
        self.max_requests = max(1, max_requests)
        self.window_seconds = max(1, window_seconds)
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = {}

    def allow(self, client_key: str, now: float | None = None) -> bool:
        ts = time.monotonic() if now is None else now
        cutoff = ts - self.window_seconds
        with self._lock:
            bucket = self._hits.get(client_key)
            if bucket is None:
                bucket = deque()
                self._hits[client_key] = bucket
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                return False
            bucket.append(ts)
            # Opportunistic cleanup of stale keys
            if len(self._hits) > 1000:
                stale = [k for k, v in self._hits.items() if not v or v[-1] <= cutoff]
                for k in stale:
                    del self._hits[k]
            return True


def _verify_api_key(request: Request) -> None:
    """Enforce optional X-API-Key authentication when API_KEY env var is configured."""
    expected = os.getenv("API_KEY", "").strip()
    if not expected:
        return
    provided = request.headers.get("X-API-Key", "")
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail="Invalid or missing API key.")


ALLOWED_ORIGINS = parse_allowed_origins(os.getenv("ALLOWED_ORIGINS"))
MAX_CONCURRENT_SCANS = max(1, int(os.getenv("MAX_CONCURRENT_SCANS", "2")))
RATE_LIMIT_REQUESTS = max(1, int(os.getenv("RATE_LIMIT_REQUESTS", "10")))
RATE_LIMIT_WINDOW_SECONDS = max(1, int(os.getenv("RATE_LIMIT_WINDOW_SECONDS", "60")))

_scan_semaphore = threading.BoundedSemaphore(MAX_CONCURRENT_SCANS)
_rate_limiter = InMemoryRateLimiter(RATE_LIMIT_REQUESTS, RATE_LIMIT_WINDOW_SECONDS)

app = FastAPI(title="Privacy Leak Scanner API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "X-API-Key"],
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response


@app.get("/health")
def health_check():
    return {"status": "ok"}


class WebsiteDetails(BaseModel):
    name: Optional[str] = None
    category: Optional[str] = None
    scan_purpose: Optional[str] = None
    notes: Optional[str] = None
    additional_pages: Optional[list[str]] = None
    scan_depth: Literal["standard", "thorough"] = "standard"
    scan_mode: Literal["simple", "master"] = "simple"


def _apply_scan_mode(details: WebsiteDetails) -> WebsiteDetails:
    """Simple scan: homepage only, standard depth. Master: full user options."""
    if details.scan_mode == "master":
        return details
    return WebsiteDetails(
        name=details.name,
        category=details.category,
        scan_purpose=details.scan_purpose,
        notes=details.notes,
        additional_pages=None,
        scan_depth="standard",
        scan_mode="simple",
    )


class ScanRequest(BaseModel):
    url: str
    policy_url: Optional[str] = None
    policy_text: Optional[str] = None
    website_details: Optional[WebsiteDetails] = None


@app.post("/api/scan")
def scan_website(request: ScanRequest, http_request: Request):
    _verify_api_key(http_request)

    client_ip = http_request.client.host if http_request.client else "unknown"
    if not _rate_limiter.allow(client_ip):
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded. Please wait before starting another scan.",
        )

    if not _scan_semaphore.acquire(blocking=False):
        raise HTTPException(
            status_code=429,
            detail="Scanner is busy handling other requests. Please try again shortly.",
        )

    try:
        url = request.url.strip()
        raw_details = request.website_details or WebsiteDetails()
        details = _apply_scan_mode(raw_details)
        scan_mode = details.scan_mode

        ok, validation_error = validate_scan_url(url)
        if not ok:
            raise HTTPException(status_code=400, detail=validation_error)

        validated_policy_url: str | None = None
        if request.policy_url and scan_mode == "master":
            candidate_policy_url = request.policy_url.strip()
            policy_ok, policy_err = validate_scan_url(candidate_policy_url)
            if not policy_ok:
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid policy URL: {policy_err}",
                )
            validated_policy_url = candidate_policy_url

        validated_additional_pages: list[str] | None = None
        if details.additional_pages and scan_mode == "master":
            normalized_pages: list[str] = []
            for entry in details.additional_pages:
                page_ok, page_err, full_url = validate_additional_page(url, entry)
                if not page_ok:
                    raise HTTPException(status_code=400, detail=page_err)
                if full_url:
                    normalized_pages.append(full_url)
            validated_additional_pages = normalized_pages or None

        print(f"Starting {scan_mode} scan for: {url}")

        traffic_result = capture_traffic(
            url,
            additional_pages=validated_additional_pages,
            scan_depth=details.scan_depth,
        )
        if not traffic_result.get("reachable", False):
            raise HTTPException(
                status_code=422,
                detail=traffic_result.get("error")
                or "We could not reach this website. Check the URL and try again.",
            )

        traffic_data = traffic_result["requests"]
        scan_metadata = traffic_result["metadata"]

        policy_result = None
        policy_text = ""
        
        if request.policy_text and scan_mode == "master":
            print("Using provided raw policy text.")
            policy_text = request.policy_text
            policy_result = {"status": "FOUND", "content": policy_text}
        elif validated_policy_url and scan_mode == "master":
            print(f"Scraping specific provided policy URL: {validated_policy_url}")
            from policy.policy_scraper import scrape_specific_policy_url
            policy_result = scrape_specific_policy_url(validated_policy_url)
            if policy_result and policy_result.get("status") == "FOUND":
                policy_text = policy_result.get("content", "")
        else:
            policy_result = scrape_policy(url)
            if policy_result and policy_result.get("status") == "FOUND":
                policy_text = policy_result.get("content", "")
        
        # 2. Detect Trackers
        detected_trackers = detect_trackers(traffic_data)
        
        # 3. Detect Leaks
        leaks = detect_leaks(traffic_data)
        
        # 5. Analyze Policy
        policy_claims = analyze_policy(policy_text)
        
        # Append insight if policy wasn't found
        if policy_result and policy_result.get("status") == "NOT_FOUND" and policy_result.get("insight"):
            policy_claims.append(policy_result.get("insight"))
        
        # 6. Compare Policy vs Traffic
        mismatches = compare_policy_vs_traffic(detected_trackers, policy_claims)
        
        policy_found = not any(
            "Could not analyze privacy policy" in c for c in policy_claims
        )

        risk_score, transparency_score = calculate_scores(
            detected_trackers, leaks, mismatches, policy_claims
        )

        compliance_insights = build_compliance_insights(
            detected_trackers,
            mismatches,
            policy_claims,
            policy_found,
            scan_metadata.get("pages_scanned", []),
            scan_mode=scan_mode,
        )

        explainability = build_explainability_report(
            detected_trackers,
            leaks,
            mismatches,
            policy_claims,
            policy_found,
            risk_score,
            transparency_score,
            url,
            scan_mode=scan_mode,
        )

        full_report = {
            "scan_status": "success",
            "scan_mode": scan_mode,
            "risk_score": risk_score,
            "transparency_score": transparency_score,
            "trackers": [t.model_dump() if hasattr(t, "model_dump") else t for t in detected_trackers],
            "leaks": leaks,
            "policy_summary": policy_claims,
            "mismatches": mismatches,
            "compliance_insights": compliance_insights,
            "plain_language": explainability["plain_language"],
            "data_flow": explainability["data_flow"],
            "website_details": details.model_dump(exclude_none=True),
            "scan_metadata": {
                **scan_metadata,
                "scanned_at": datetime.now(timezone.utc).isoformat(),
                "target_url": url,
                "scan_mode": scan_mode,
            },
        }

        return format_report_for_mode(scan_mode, full_report)
    except HTTPException:
        raise
    except Exception:
        logger.exception("Unhandled error during scan")
        raise HTTPException(
            status_code=500,
            detail="An unexpected error occurred during the scan.",
        )
    finally:
        _scan_semaphore.release()


if __name__ == "__main__":
    import uvicorn

    reload_enabled = os.getenv("UVICORN_RELOAD", "false").lower() in ("1", "true", "yes")
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", "8000"))
    uvicorn.run("main:app", host=host, port=port, reload=reload_enabled)
