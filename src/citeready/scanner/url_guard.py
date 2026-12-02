from __future__ import annotations

import ipaddress
import re
import socket
import urllib.parse
from typing import Callable, List, Optional, Tuple, Union

from citeready.scanner.types import FetchError, SSRFError

_SCHEME_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):")
_ALLOWED_SCHEMES = frozenset({"http", "https"})

ResolveHostFn = Callable[[str, int], List[str]]


def _is_single_ip_public(ip_obj: ipaddress._BaseAddress) -> bool:
    return bool(
        ip_obj.is_global
        and not ip_obj.is_private
        and not ip_obj.is_loopback
        and not ip_obj.is_link_local
        and not ip_obj.is_multicast
        and not ip_obj.is_reserved
        and not ip_obj.is_unspecified
    )


def is_ip_public(ip_str: str) -> bool:
    """Return True iff ip_str represents a publicly routable unicast IP."""
    clean = ip_str.strip().split("%", 1)[0]
    if not clean:
        return False
    try:
        ip_obj = ipaddress.ip_address(clean)
    except ValueError:
        return False

    mapped = getattr(ip_obj, "ipv4_mapped", None)
    if mapped is not None:
        return _is_single_ip_public(mapped)

    sixtofour = getattr(ip_obj, "sixtofour", None)
    if sixtofour is not None and not _is_single_ip_public(sixtofour):
        return False

    teredo = getattr(ip_obj, "teredo", None)
    if teredo is not None:
        for part in teredo:
            if not _is_single_ip_public(part):
                return False

    return _is_single_ip_public(ip_obj)


def normalize_url(raw_url: str) -> str:
    """Validate and canonicalize an HTTP(S) target URL."""
    if not isinstance(raw_url, str):
        raise ValueError("URL must be a string")
    stripped = raw_url.strip()
    if not stripped:
        raise ValueError("URL cannot be empty")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in stripped):
        raise ValueError("URL contains control characters")

    scheme_match = _SCHEME_RE.match(stripped)
    if scheme_match:
        scheme = scheme_match.group(1).lower()
        if scheme not in _ALLOWED_SCHEMES:
            raise SSRFError(f"Disallowed URL scheme {scheme!r}: only http and https are allowed")
        candidate = stripped
    else:
        if stripped.startswith("//"):
            candidate = "https:" + stripped
        else:
            candidate = "https://" + stripped

    parts = urllib.parse.urlsplit(candidate)
    scheme = parts.scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise SSRFError(f"Disallowed URL scheme {scheme!r}: only http and https are allowed")

    if parts.username is not None or parts.password is not None:
        raise SSRFError("URL userinfo credentials are not allowed")

    hostname = parts.hostname
    if not hostname:
        raise ValueError(f"URL is missing a valid hostname: {raw_url!r}")

    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"Invalid port in URL: {raw_url!r}") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError(f"Port out of range: {port}")

    host_clean = hostname.split("%", 1)[0]
    is_ip_literal = False
    try:
        ip_obj = ipaddress.ip_address(host_clean)
        ascii_host = str(ip_obj)
        is_ip_literal = True
    except ValueError:
        trimmed = host_clean.rstrip(".")
        if not trimmed or ".." in trimmed:
            raise ValueError(f"Invalid hostname: {hostname!r}")
        for label in trimmed.split("."):
            if not label or len(label) > 63:
                raise ValueError(f"Invalid hostname label {label!r} in {hostname!r}")
        try:
            ascii_host = trimmed.encode("idna").decode("ascii").lower()
        except UnicodeError as exc:
            raise ValueError(f"Invalid IDNA hostname {hostname!r}") from exc

    if is_ip_literal and ":" in ascii_host:
        netloc_host = f"[{ascii_host}]"
    else:
        netloc_host = ascii_host

    default_port = 80 if scheme == "http" else 443
    if port is not None and port != default_port:
        netloc = f"{netloc_host}:{port}"
    else:
        netloc = netloc_host

    raw_path = parts.path or "/"
    path = urllib.parse.quote(urllib.parse.unquote(raw_path), safe="/:@-._~!$&'()*+,;=")
    if not path.startswith("/"):
        path = "/" + path
    query = urllib.parse.quote(urllib.parse.unquote(parts.query), safe="=&/:@-._~!$'()*+,;?")
    return urllib.parse.urlunsplit((scheme, netloc, path, query, ""))


def safe_urlsplit(url: str) -> Optional[urllib.parse.SplitResult]:
    """Split URL safely, returning None on ValueError (e.g., malformed IPv6 brackets)."""
    if not isinstance(url, str):
        return None
    try:
        return urllib.parse.urlsplit(url)
    except ValueError:
        return None


def safe_urljoin(base: str, url: str) -> Optional[str]:
    """Join base and target URL safely, returning None on ValueError (e.g., malformed IPv6 brackets)."""
    if not isinstance(base, str) or not isinstance(url, str):
        return None
    try:
        return urllib.parse.urljoin(base, url)
    except ValueError:
        return None


def safe_hostname(parsed_or_url: Union[urllib.parse.SplitResult, str]) -> str:
    """Extract lowercase hostname safely from a SplitResult or URL string, returning '' on ValueError."""
    if isinstance(parsed_or_url, str):
        parsed = safe_urlsplit(parsed_or_url)
        if parsed is None:
            return ""
    else:
        parsed = parsed_or_url
    try:
        return (parsed.hostname or "").lower()
    except ValueError:
        return ""


def url_origin(url: str) -> str:
    parts = safe_urlsplit(url)
    if parts is None or not parts.scheme or not parts.netloc:
        return ""
    return f"{parts.scheme.lower()}://{parts.netloc}"


def resolve_and_validate(
    url: str,
    *,
    allow_private_networks: bool = False,
    resolve_host: Optional[ResolveHostFn] = None,
) -> Tuple[str, str, int, str]:
    """Normalize URL, resolve host DNS, validate all IPs against SSRF policy, return pinned IP."""
    normalized = normalize_url(url)
    parts = urllib.parse.urlsplit(normalized)
    scheme = parts.scheme.lower()
    ascii_host = parts.hostname or ""
    port = parts.port or (80 if scheme == "http" else 443)

    # Direct IP literal check before DNS
    try:
        ip_obj = ipaddress.ip_address(ascii_host)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        ip_str = str(ip_obj)
        if not allow_private_networks and not is_ip_public(ip_str):
            raise SSRFError(f"Blocked non-public IP literal {ip_str}")
        return normalized, ascii_host, port, ip_str

    # Hostname DNS resolution
    if resolve_host is not None:
        try:
            resolved_ips = list(resolve_host(ascii_host, port))
        except socket.gaierror as exc:
            raise FetchError("dns_error", f"DNS resolution failed for {ascii_host}: {exc}") from exc
    else:
        try:
            infos = socket.getaddrinfo(ascii_host, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise FetchError("dns_error", f"DNS resolution failed for {ascii_host}: {exc}") from exc
        resolved_ips = []
        seen = set()
        for _family, _socktype, _proto, _canonname, sockaddr in infos:
            ip_raw = str(sockaddr[0]).split("%", 1)[0]
            if ip_raw not in seen:
                seen.add(ip_raw)
                resolved_ips.append(ip_raw)

    if not resolved_ips:
        raise FetchError("dns_error", f"No addresses resolved for {ascii_host}")

    if not allow_private_networks:
        for ip_str in resolved_ips:
            if not is_ip_public(ip_str):
                raise SSRFError(f"Blocked non-public IP {ip_str} resolved for host {ascii_host}")

    # Prefer IPv4 when dual-stack is returned (prevents unreachable IPv6 timeouts on local/macOS hosts)
    ipv4_candidates = [ip for ip in resolved_ips if ":" not in ip]
    pinned_ip = ipv4_candidates[0] if ipv4_candidates else resolved_ips[0]
    return normalized, ascii_host, port, pinned_ip
