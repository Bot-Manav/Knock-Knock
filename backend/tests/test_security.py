import importlib
import importlib.util
import os
import socket
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from scanner.browser_config import get_chromium_launch_args
from scanner.url_validator import (
    is_safe_ip,
    should_allow_browser_request,
    validate_additional_page,
    validate_scan_url,
)


def _fake_resolver(mapping: dict[str, list[str]]):
    def _resolve(host: str, port: int, type: int = 0):
        ips = mapping.get(host)
        if not ips:
            raise socket.gaierror(f"Name not resolved: {host}")
        results = []
        for ip in ips:
            family = socket.AF_INET6 if ":" in ip else socket.AF_INET
            sockaddr = (ip, port, 0, 0) if family == socket.AF_INET6 else (ip, port)
            results.append((family, type, 0, "", sockaddr))
        return results

    return _resolve


def _load_main_module():
    """
    Import backend/main.py directly when dependencies are installed, or inject
    lightweight stubs for unavailable third-party packages so security logic
    (CORS parsing, rate limiter, API key check, HTTPException propagation)
    can still be regression-tested in minimal environments.
    """
    try:
        if "main" in sys.modules:
            return sys.modules["main"]
        import main  # type: ignore

        return main
    except ModuleNotFoundError:
        pass

    class _HTTPException(Exception):
        def __init__(self, status_code: int, detail=None):
            super().__init__(str(detail))
            self.status_code = status_code
            self.detail = detail

    class _FastAPI:
        def __init__(self, **kwargs):
            self.middlewares = []
            self.routes = {}

        def add_middleware(self, cls, **kwargs):
            self.middlewares.append((cls, kwargs))

        def middleware(self, kind):
            def decorator(fn):
                return fn

            return decorator

        def get(self, path):
            def decorator(fn):
                self.routes[("GET", path)] = fn
                return fn

            return decorator

        def post(self, path):
            def decorator(fn):
                self.routes[("POST", path)] = fn
                return fn

            return decorator

    class _CORSMiddleware:
        pass

    class _BaseModel:
        def __init__(self, **kwargs):
            for k, v in self.__class__.__annotations__.items():
                if k in kwargs:
                    setattr(self, k, kwargs[k])
                elif hasattr(self.__class__, k):
                    setattr(self, k, getattr(self.__class__, k))
                else:
                    setattr(self, k, None)

        def model_dump(self, exclude_none: bool = False):
            data = dict(self.__dict__)
            if exclude_none:
                data = {k: v for k, v in data.items() if v is not None}
            return data

    stub_modules = {}

    fastapi_mod = types.ModuleType("fastapi")
    fastapi_mod.FastAPI = _FastAPI
    fastapi_mod.HTTPException = _HTTPException
    fastapi_mod.Request = object
    stub_modules["fastapi"] = fastapi_mod

    cors_mod = types.ModuleType("fastapi.middleware.cors")
    cors_mod.CORSMiddleware = _CORSMiddleware
    stub_modules["fastapi.middleware.cors"] = cors_mod

    pydantic_mod = types.ModuleType("pydantic")
    pydantic_mod.BaseModel = _BaseModel
    stub_modules["pydantic"] = pydantic_mod

    traffic_mod = types.ModuleType("scanner.traffic_capture")
    traffic_mod.capture_traffic = MagicMock(
        return_value={"reachable": False, "error": "Unreachable", "requests": [], "metadata": {}}
    )
    stub_modules["scanner.traffic_capture"] = traffic_mod

    scraper_mod = types.ModuleType("policy.policy_scraper")
    scraper_mod.scrape_policy = MagicMock(return_value={"status": "NOT_FOUND"})
    scraper_mod.scrape_specific_policy_url = MagicMock(return_value={"status": "NOT_FOUND"})
    stub_modules["policy.policy_scraper"] = scraper_mod

    analyzer_mod = types.ModuleType("policy.policy_analyzer")
    analyzer_mod.analyze_policy = MagicMock(return_value=[])
    analyzer_mod.compare_policy_vs_traffic = MagicMock(return_value=[])
    stub_modules["policy.policy_analyzer"] = analyzer_mod

    tracker_mod = types.ModuleType("analyzer.tracker_detector")
    tracker_mod.detect_trackers = MagicMock(return_value=[])
    stub_modules["analyzer.tracker_detector"] = tracker_mod

    leak_mod = types.ModuleType("analyzer.leak_detector")
    leak_mod.detect_leaks = MagicMock(return_value=[])
    stub_modules["analyzer.leak_detector"] = leak_mod

    risk_mod = types.ModuleType("analyzer.risk_engine")
    risk_mod.calculate_scores = MagicMock(return_value=(0, 100))
    stub_modules["analyzer.risk_engine"] = risk_mod

    comp_mod = types.ModuleType("analyzer.compliance_insights")
    comp_mod.build_compliance_insights = MagicMock(return_value={})
    stub_modules["analyzer.compliance_insights"] = comp_mod

    expl_mod = types.ModuleType("analyzer.explainability")
    expl_mod.build_explainability_report = MagicMock(
        return_value={"plain_language": {}, "data_flow": {}}
    )
    stub_modules["analyzer.explainability"] = expl_mod

    fmt_mod = types.ModuleType("analyzer.report_formatter")
    fmt_mod.format_report_for_mode = lambda mode, report: report
    stub_modules["analyzer.report_formatter"] = fmt_mod

    with patch.dict(sys.modules, stub_modules):
        sys.modules.pop("main", None)
        return importlib.import_module("main")


# ---------------------------------------------------------------------------
# SEC-05: SSRF Validator Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "127.255.255.254",
        "0.0.0.0",
        "10.0.0.1",
        "10.255.255.255",
        "172.16.0.1",
        "172.31.255.255",
        "192.168.0.1",
        "192.168.1.100",
        "169.254.169.254",
        "100.64.0.1",
        "100.100.100.200",
        "224.0.0.1",
        "::1",
        "::",
        "fe80::1",
        "fc00::1",
        "fd00:ec2::254",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
        "::ffff:10.0.0.1",
    ],
)
def test_is_safe_ip_rejects_non_public(ip):
    assert is_safe_ip(ip) is False


@pytest.mark.parametrize("ip", ["93.184.216.34", "1.1.1.1", "2606:2800:220:1:248:1893:25c8:1946"])
def test_is_safe_ip_allows_public(ip):
    assert is_safe_ip(ip) is True


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://localhost",
        "http://localhost:8000/admin",
        "http://127.0.0.1",
        "http://127.0.0.1:8080/health",
        "http://0.0.0.0/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/",
        "http://172.16.0.1/",
        "http://192.168.1.1/",
        "http://100.64.0.1/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://[fd00:ec2::254]/latest/meta-data/",
        "http://2130706433/",
        "http://0x7f000001/",
        "http://0177.0.0.1/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://service.local/",
        "http://internal.localhost/",
        "file:///etc/passwd",
        "ftp://example.com/file",
        "gopher://127.0.0.1:6379/_INFO",
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "http://user:pass@example.com/",
        "https://example.com@127.0.0.1/",
        "https://example.com/\r\nX-Injected: 1",
    ],
)
def test_validate_scan_url_blocks_ssrf_vectors(bad_url):
    resolver = _fake_resolver({"example.com": ["93.184.216.34"]})
    ok, err = validate_scan_url(bad_url, resolver=resolver)
    assert ok is False, f"Expected blocked URL: {bad_url}"
    assert err


@pytest.mark.parametrize(
    "resolved_ips",
    [
        ["127.0.0.1"],
        ["169.254.169.254"],
        ["10.1.2.3"],
        ["192.168.0.10"],
        ["::1"],
        ["fe80::1"],
        ["::ffff:127.0.0.1"],
        ["93.184.216.34", "10.0.0.5"],  # Mixed DNS response must be rejected
    ],
)
def test_validate_scan_url_blocks_dns_to_private_ips(resolved_ips):
    resolver = _fake_resolver({"rebind.example.com": resolved_ips})
    ok, err = validate_scan_url("https://rebind.example.com", resolver=resolver)
    assert ok is False
    assert err


def test_validate_scan_url_allows_public_domain():
    resolver = _fake_resolver({"example.com": ["93.184.216.34"]})
    ok, err = validate_scan_url("https://example.com/privacy", resolver=resolver)
    assert ok is True
    assert err is None


def test_validate_additional_page_hardening():
    resolver = _fake_resolver(
        {
            "example.com": ["93.184.216.34"],
            "internal.example.com": ["10.0.0.5"],
        }
    )

    ok, err, normalized = validate_additional_page(
        "https://example.com", "/privacy", resolver=resolver
    )
    assert ok is True
    assert err is None
    assert normalized == "https://example.com/privacy"

    for bad_entry in [
        "http://169.254.169.254/latest/meta-data/",
        "http://127.0.0.1:8000/",
        "//127.0.0.1/secret",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "https://internal.example.com/admin",
    ]:
        ok, err, normalized = validate_additional_page(
            "https://example.com", bad_entry, resolver=resolver
        )
        assert ok is False, f"Expected blocked additional page: {bad_entry}"
        assert normalized is None


def test_should_allow_browser_request():
    resolver = _fake_resolver({"example.com": ["93.184.216.34"]})
    assert should_allow_browser_request("https://example.com", "document", resolver=resolver) is True
    assert should_allow_browser_request("http://127.0.0.1:8000", "xhr", resolver=resolver) is False
    assert should_allow_browser_request("http://169.254.169.254/latest/meta-data/", "fetch", resolver=resolver) is False
    assert should_allow_browser_request("file:///etc/passwd", "document", resolver=resolver) is False
    assert should_allow_browser_request("data:text/html,<script>", "document", resolver=resolver) is False
    assert should_allow_browser_request("data:image/png;base64,abc", "image", resolver=resolver) is True


# ---------------------------------------------------------------------------
# SEC-15: Chromium --no-sandbox Opt-In Tests
# ---------------------------------------------------------------------------


def test_chromium_no_sandbox_disabled_by_default(monkeypatch):
    monkeypatch.delenv("PLAYWRIGHT_NO_SANDBOX", raising=False)
    args = get_chromium_launch_args()
    assert "--no-sandbox" not in args
    assert "--disable-dev-shm-usage" in args


def test_chromium_no_sandbox_opt_in(monkeypatch):
    monkeypatch.setenv("PLAYWRIGHT_NO_SANDBOX", "true")
    args = get_chromium_launch_args()
    assert "--no-sandbox" in args


# ---------------------------------------------------------------------------
# SEC-06, SEC-13 & Claims Fix: CORS, Rate Limit, API Key, HTTPException
# ---------------------------------------------------------------------------


def test_cors_never_allows_wildcard_with_credentials():
    main_mod = _load_main_module()

    assert "*" not in main_mod.parse_allowed_origins("*")
    assert main_mod.parse_allowed_origins("https://app.example.com, *, https://admin.example.com/") == [
        "https://app.example.com",
        "https://admin.example.com",
    ]
    assert "*" not in main_mod.ALLOWED_ORIGINS

    cors_entries = [
        kwargs
        for cls, kwargs in getattr(main_mod.app, "middlewares", [])
        if cls.__name__ == "CORSMiddleware" or cls.__name__ == "_CORSMiddleware"
    ]
    if cors_entries:
        cors_cfg = cors_entries[0]
        assert not (
            "*" in cors_cfg.get("allow_origins", []) and cors_cfg.get("allow_credentials", False)
        )
        assert cors_cfg.get("allow_credentials") is False


def test_rate_limiter_enforces_limit():
    main_mod = _load_main_module()
    limiter = main_mod.InMemoryRateLimiter(max_requests=2, window_seconds=60)
    assert limiter.allow("1.2.3.4", now=100.0) is True
    assert limiter.allow("1.2.3.4", now=101.0) is True
    assert limiter.allow("1.2.3.4", now=102.0) is False
    assert limiter.allow("5.6.7.8", now=102.0) is True
    assert limiter.allow("1.2.3.4", now=161.0) is True


def test_api_key_enforcement(monkeypatch):
    main_mod = _load_main_module()
    http_exc = main_mod.HTTPException

    monkeypatch.setenv("API_KEY", "test-secret-key")
    req_missing = types.SimpleNamespace(headers={})
    with pytest.raises(http_exc) as exc:
        main_mod._verify_api_key(req_missing)
    assert exc.value.status_code == 401

    req_wrong = types.SimpleNamespace(headers={"X-API-Key": "wrong"})
    with pytest.raises(http_exc) as exc:
        main_mod._verify_api_key(req_wrong)
    assert exc.value.status_code == 401

    req_ok = types.SimpleNamespace(headers={"X-API-Key": "test-secret-key"})
    main_mod._verify_api_key(req_ok)


def test_scan_endpoint_preserves_400_and_422_http_exceptions(monkeypatch):
    main_mod = _load_main_module()
    http_exc = main_mod.HTTPException

    monkeypatch.delenv("API_KEY", raising=False)
    main_mod._rate_limiter = main_mod.InMemoryRateLimiter(max_requests=100, window_seconds=60)

    fake_http_req = types.SimpleNamespace(
        headers={},
        client=types.SimpleNamespace(host="127.0.0.1"),
    )

    # Invalid URL must return 400 (NOT wrapped as 500)
    bad_req = main_mod.ScanRequest(url="http://127.0.0.1:8000")
    with pytest.raises(http_exc) as exc:
        main_mod.scan_website(bad_req, fake_http_req)
    assert exc.value.status_code == 400

    # Invalid policy_url in master mode must return 400
    bad_policy_req = main_mod.ScanRequest(
        url="https://example.com",
        policy_url="http://169.254.169.254/latest/meta-data/",
        website_details=main_mod.WebsiteDetails(scan_mode="master"),
    )
    with patch.object(main_mod, "validate_scan_url") as mock_validate:
        mock_validate.side_effect = lambda u: (u == "https://example.com", "blocked")
        with pytest.raises(http_exc) as exc:
            main_mod.scan_website(bad_policy_req, fake_http_req)
        assert exc.value.status_code == 400

    # Unreachable public site must return 422 (NOT wrapped as 500)
    unreachable_req = main_mod.ScanRequest(url="https://example.com")
    with (
        patch.object(main_mod, "validate_scan_url", return_value=(True, None)),
        patch.object(
            main_mod,
            "capture_traffic",
            return_value={"reachable": False, "error": "Could not reach site", "requests": [], "metadata": {}},
        ),
    ):
        with pytest.raises(http_exc) as exc:
            main_mod.scan_website(unreachable_req, fake_http_req)
        assert exc.value.status_code == 422

    # Unexpected runtime error must return generic 500 without leaking exception text
    with (
        patch.object(main_mod, "validate_scan_url", return_value=(True, None)),
        patch.object(main_mod, "capture_traffic", side_effect=RuntimeError("secret internal detail")),
    ):
        with pytest.raises(http_exc) as exc:
            main_mod.scan_website(unreachable_req, fake_http_req)
        assert exc.value.status_code == 500
        assert "secret internal detail" not in str(exc.value.detail)


def test_policy_scraper_blocks_unsafe_redirect():
    """Verify fetch_html disables auto-redirects and rejects hops to private/metadata IPs."""
    stub_modules = {}
    if importlib.util.find_spec("requests") is None:
        req_mod = types.ModuleType("requests")
        req_mod.get = MagicMock()
        stub_modules["requests"] = req_mod
    if importlib.util.find_spec("bs4") is None:
        bs4_mod = types.ModuleType("bs4")
        bs4_mod.BeautifulSoup = MagicMock()
        stub_modules["bs4"] = bs4_mod
    if importlib.util.find_spec("playwright") is None:
        pw_mod = types.ModuleType("playwright")
        pw_sync_mod = types.ModuleType("playwright.sync_api")
        pw_sync_mod.sync_playwright = MagicMock()
        stub_modules["playwright"] = pw_mod
        stub_modules["playwright.sync_api"] = pw_sync_mod

    with patch.dict(sys.modules, stub_modules):
        sys.modules.pop("policy.policy_scraper", None)
        scraper = importlib.import_module("policy.policy_scraper")

    redirect_resp = types.SimpleNamespace(
        status_code=302,
        headers={"Location": "http://169.254.169.254/latest/meta-data/"},
        text="",
    )

    def fake_validate(url):
        if "169.254.169.254" in url:
            return False, "Local, private, or reserved IP addresses cannot be scanned."
        return True, None

    with (
        patch.object(scraper, "validate_scan_url", side_effect=fake_validate),
        patch.object(scraper.requests, "get", return_value=redirect_resp) as mock_get,
    ):
        html = scraper.fetch_html("https://example.com/privacy")
        assert html == ""
        assert mock_get.call_count == 1
        assert mock_get.call_args.kwargs.get("allow_redirects") is False

