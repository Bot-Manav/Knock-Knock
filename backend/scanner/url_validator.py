import ipaddress
import re
import socket
from urllib.parse import urljoin, urlparse

# Basic hostname: labels with alphabetic TLD (2+ chars) — blocks obvious garbage and obfuscated IPs
HOSTNAME_RE = re.compile(
    r"^(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,}$"
)

# Explicit schemes allowed for outbound fetches
ALLOWED_SCHEMES = ("http", "https")

# Dangerous hostnames and suffixes (loopback, mDNS, cloud instance metadata)
BLOCKED_HOSTS = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata",
    "metadata.google.internal",
    "metadata.goog",
    "metadata.azure.com",
    "127.0.0.1",
    "0.0.0.0",
    "::1",
    "169.254.169.254",
    "fd00:ec2::254",
}

BLOCKED_SUFFIXES = (".local", ".localhost", ".internal", ".home.arpa")

# Extra non-public ranges (cloud metadata / CGNAT / benchmarking / docs)
EXTRA_BLOCKED_NETWORKS = (
    ipaddress.ip_network("100.64.0.0/10"),   # RFC 6598 CGNAT (incl. Alibaba metadata 100.100.100.200)
    ipaddress.ip_network("169.254.0.0/16"),  # Link-local / AWS, GCP, Azure IMDS
    ipaddress.ip_network("fd00:ec2::/32"),   # AWS EC2 IPv6 metadata
)

# Control chars / backslashes that cause parser mismatches across URL libraries
UNSAFE_URL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f\\]")

# Matches non-path schemes like "javascript:", "file:", "data:", "gopher:"
SCHEME_PREFIX_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


def is_safe_ip(ip_str: str) -> bool:
    """Return True only if ip_str is a publicly routable global unicast IP."""
    try:
        # Strip IPv6 zone identifier if present (e.g., fe80::1%eth0)
        cleaned = ip_str.split("%", 1)[0].strip()
        ip = ipaddress.ip_address(cleaned)
    except ValueError:
        return False

    # Unwrap IPv4-mapped IPv6 addresses (e.g., ::ffff:127.0.0.1, ::ffff:169.254.169.254)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    ):
        return False

    for network in EXTRA_BLOCKED_NETWORKS:
        if ip.version == network.version and ip in network:
            return False

    return True


def _resolve_and_check_ips(host: str, port: int, resolver) -> tuple[bool, str | None]:
    """Resolve host via DNS and reject if any resolved IP is non-public."""
    try:
        addrinfo = resolver(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return False, "Could not resolve domain name. Please check the URL."
    except Exception:
        return False, "Unable to verify destination address."

    if not addrinfo:
        return False, "Could not resolve domain name. Please check the URL."

    seen_ips: set[str] = set()
    for entry in addrinfo:
        sockaddr = entry[4]
        if not sockaddr:
            continue
        ip_str = sockaddr[0]
        if ip_str in seen_ips:
            continue
        seen_ips.add(ip_str)
        if not is_safe_ip(ip_str):
            return False, "Local, private, or reserved IP addresses cannot be scanned."

    if not seen_ips:
        return False, "Could not resolve domain name. Please check the URL."

    return True, None


def validate_scan_url(
    url: str,
    *,
    resolve_dns: bool = True,
    resolver=None,
) -> tuple[bool, str | None]:
    """
    Validate that url is a safe public http(s) URL (SSRF defense).

    Returns (ok, error_message).
    """
    if not isinstance(url, str):
        return False, "Invalid URL format."

    raw = url.strip()
    if not raw or UNSAFE_URL_CHARS_RE.search(raw):
        return False, "Invalid URL format."

    try:
        parsed = urlparse(raw)
    except Exception:
        return False, "Invalid URL format."

    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        return False, "URL must start with http:// or https://"

    if parsed.username is not None or parsed.password is not None:
        return False, "URLs with embedded credentials are not allowed."

    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        return False, "Please enter a valid website address (e.g. example.com)."

    if host in BLOCKED_HOSTS or host.endswith(BLOCKED_SUFFIXES):
        return False, "Local or internal addresses cannot be scanned."

    # Reject raw IP literals (v4 or v6), giving a clearer error for non-public ones
    try:
        ip_literal = ipaddress.ip_address(host.split("%", 1)[0])
        if not is_safe_ip(str(ip_literal)):
            return False, "Local, private, or reserved IP addresses cannot be scanned."
        return False, "Please enter a valid public domain (e.g. example.com)."
    except ValueError:
        pass

    # Catch octal/hex/decimal shorthand IPv4 addresses (e.g. 2130706433, 0177.0.0.1, 0x7f000001)
    try:
        packed = socket.inet_aton(host)
        dotted = socket.inet_ntoa(packed)
        if not is_safe_ip(dotted):
            return False, "Local, private, or reserved IP addresses cannot be scanned."
        return False, "Please enter a valid public domain (e.g. example.com)."
    except OSError:
        pass

    if not HOSTNAME_RE.match(host):
        return False, "Please enter a valid public domain (e.g. example.com)."

    try:
        port = parsed.port
    except ValueError:
        return False, "Invalid port in URL."

    if port is None:
        port = 443 if parsed.scheme.lower() == "https" else 80

    if resolve_dns:
        active_resolver = resolver or socket.getaddrinfo
        return _resolve_and_check_ips(host, port, active_resolver)

    return True, None


def validate_additional_page(
    base_url: str,
    entry: str,
    *,
    resolve_dns: bool = True,
    resolver=None,
) -> tuple[bool, str | None, str | None]:
    """
    Validate a user-supplied entry from additional_pages.

    Returns (ok, error_message, normalized_full_url).
    """
    if not isinstance(entry, str):
        return False, "Invalid additional page entry.", None

    raw = entry.strip()
    if not raw:
        return True, None, None

    if UNSAFE_URL_CHARS_RE.search(raw):
        return False, "Invalid additional page URL.", None

    # Handle explicit scheme or protocol-relative URLs strictly
    if raw.startswith("//"):
        base_scheme = (urlparse(base_url).scheme or "https").lower()
        candidate = f"{base_scheme}:{raw}"
        ok, err = validate_scan_url(candidate, resolve_dns=resolve_dns, resolver=resolver)
        if not ok:
            return False, f"Invalid additional page '{raw}': {err}", None
        return True, None, candidate.rstrip("/")

    if SCHEME_PREFIX_RE.match(raw):
        ok, err = validate_scan_url(raw, resolve_dns=resolve_dns, resolver=resolver)
        if not ok:
            return False, f"Invalid additional page '{raw}': {err}", None
        return True, None, raw.rstrip("/")

    # Relative path: resolve against base_url and ensure it stays on the same host
    candidate = urljoin(base_url.rstrip("/") + "/", raw.lstrip("/"))
    base_host = (urlparse(base_url).hostname or "").lower().rstrip(".")
    cand_host = (urlparse(candidate).hostname or "").lower().rstrip(".")
    if cand_host != base_host:
        return False, f"Relative page '{raw}' must stay on the target domain.", None

    ok, err = validate_scan_url(candidate, resolve_dns=resolve_dns, resolver=resolver)
    if not ok:
        return False, f"Invalid additional page '{raw}': {err}", None
    return True, None, candidate.rstrip("/")


def should_allow_browser_request(
    url: str,
    resource_type: str = "document",
    *,
    resolve_dns: bool = True,
    resolver=None,
) -> bool:
    """
    Decide whether a Playwright browser request/redirect should be permitted.

    Non-navigation data:/blob:/about: subresources are allowed so pages render
    normally, while all http(s) requests are SSRF-validated and other schemes
    (file:, ftp:, gopher:, etc.) are blocked.
    """
    parsed = urlparse((url or "").strip())
    scheme = parsed.scheme.lower()

    if resource_type not in ("document", "frame", "iframe") and scheme in ("data", "blob", "about"):
        return True

    if scheme not in ALLOWED_SCHEMES:
        return False

    ok, _ = validate_scan_url(url, resolve_dns=resolve_dns, resolver=resolver)
    return ok
