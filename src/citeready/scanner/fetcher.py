from __future__ import annotations

import codecs
import email.message
import http.client
import re
import socket
import ssl
import time
import urllib.parse
import zlib
from typing import Any, Callable, Dict, List, Optional, Tuple

from citeready.scanner.types import FetchError, FetchResult, SSRFError
from citeready.scanner.url_guard import ResolveHostFn, resolve_and_validate, safe_urljoin, url_origin

DEFAULT_USER_AGENT = "Mozilla/5.0 (compatible; CiteReadyBot/0.1; +https://citeready.local)"
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_META_CHARSET_RE = re.compile(rb'<meta[^>]+charset=["\']?\s*([a-zA-Z0-9._-]+)', re.IGNORECASE)
_META_CONTENT_TYPE_RE = re.compile(
    rb'<meta[^>]+content=["\'][^"\']*charset=([a-zA-Z0-9._-]+)', re.IGNORECASE
)

ConnectionFactoryFn = Callable[[str, str, int, str, float], http.client.HTTPConnection]


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(
        self,
        host: str,
        port: int,
        connect_ip: str,
        timeout: float = 10.0,
    ) -> None:
        super().__init__(host=host, port=port, timeout=timeout)
        self._connect_ip = connect_ip

    def connect(self) -> None:
        self.sock = socket.create_connection(
            (self._connect_ip, self.port),
            self.timeout,
            self.source_address,
        )
        if self._tunnel_host:
            self._tunnel()


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(
        self,
        host: str,
        port: int,
        connect_ip: str,
        timeout: float = 10.0,
        context: Optional[ssl.SSLContext] = None,
    ) -> None:
        if context is None:
            context = ssl.create_default_context()
        super().__init__(host=host, port=port, timeout=timeout, context=context)
        self._connect_ip = connect_ip

    def connect(self) -> None:
        raw_sock = socket.create_connection(
            (self._connect_ip, self.port),
            self.timeout,
            self.source_address,
        )
        try:
            if self._tunnel_host:
                self.sock = raw_sock
                self._tunnel()
                server_hostname = self._tunnel_host
            else:
                server_hostname = self.host
            if server_hostname:
                server_hostname = server_hostname.strip("[]")
            self.sock = self._context.wrap_socket(raw_sock, server_hostname=server_hostname)
        except Exception:
            try:
                raw_sock.close()
            except OSError:
                pass
            raise


def _default_connection_factory(
    scheme: str,
    ascii_host: str,
    port: int,
    pinned_ip: str,
    timeout: float,
) -> http.client.HTTPConnection:
    formatted_host = f"[{ascii_host}]" if ":" in ascii_host else ascii_host
    if scheme == "https":
        return _PinnedHTTPSConnection(formatted_host, port, pinned_ip, timeout=timeout)
    return _PinnedHTTPConnection(formatted_host, port, pinned_ip, timeout=timeout)


def _decompress_body(raw: bytes, content_encoding: str, max_bytes: int) -> Tuple[bytes, bool, bool]:
    if not raw:
        return raw, False, False
    if max_bytes <= 0:
        return b"", False, bool(raw)
    enc = (content_encoding or "").strip().lower()
    if not enc or enc == "identity":
        return raw, False, False
    if "gzip" in enc:
        try:
            decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
            out = decomp.decompress(raw, max_bytes)
            decomp_truncated = len(out) >= max_bytes and bool(decomp.unconsumed_tail)
            return out, False, decomp_truncated
        except zlib.error:
            return raw, True, False
    if "deflate" in enc:
        for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
            try:
                decomp = zlib.decompressobj(wbits)
                out = decomp.decompress(raw, max_bytes)
                decomp_truncated = len(out) >= max_bytes and bool(decomp.unconsumed_tail)
                return out, False, decomp_truncated
            except zlib.error:
                continue
        return raw, True, False
    return raw, False, False


def _decode_body(body_bytes: bytes, content_type: str) -> Tuple[str, str]:
    if not body_bytes:
        return "", "utf-8"

    candidates: List[str] = []
    if content_type:
        msg = email.message.Message()
        msg["content-type"] = content_type
        hdr_charset = msg.get_content_charset()
        if hdr_charset:
            candidates.append(hdr_charset)

    if body_bytes.startswith(b"\xef\xbb\xbf"):
        candidates.insert(0, "utf-8-sig")
    elif body_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        candidates.insert(0, "utf-16")

    head_slice = body_bytes[:2048]
    for pattern in (_META_CHARSET_RE, _META_CONTENT_TYPE_RE):
        m = pattern.search(head_slice)
        if m:
            try:
                candidates.append(m.group(1).decode("ascii", errors="ignore"))
            except Exception:
                pass

    candidates.extend(["utf-8", "latin-1"])

    chosen = "utf-8"
    for enc in candidates:
        clean_enc = enc.strip()
        if not clean_enc:
            continue
        try:
            info = codecs.lookup(clean_enc)
            chosen = info.name
            break
        except LookupError:
            continue

    try:
        return body_bytes.decode(chosen, errors="replace"), chosen
    except Exception:
        return body_bytes.decode("utf-8", errors="replace"), "utf-8"


def detect_waf(status: int, headers: Dict[str, str], body_text: str) -> Tuple[bool, str]:
    lower_body = (body_text[:16384] or "").lower()
    cf_mitigated = headers.get("cf-mitigated", "").lower()
    cf_ray = headers.get("cf-ray", "")

    if "challenge" in cf_mitigated:
        return True, "cloudflare"
    if (
        "attention required! | cloudflare" in lower_body
        or "cf-browser-verification" in lower_body
        or ("just a moment" in lower_body and ("cloudflare" in lower_body or "turnstile" in lower_body or bool(cf_ray)))
    ):
        return True, "cloudflare"
    if "x-sucuri-id" in headers or "sucuri website firewall" in lower_body:
        return True, "sucuri"
    if "x-iinfo" in headers or "incapsula incident id" in lower_body:
        return True, "imperva"
    if any(k.startswith("x-akamai-") for k in headers):
        if status in (403, 429):
            return True, "akamai"
    if "datadome" in headers or "geo.captcha-delivery.com" in lower_body:
        return True, "datadome"
    if "perimeterx" in lower_body or "_pxhd" in headers.get("set-cookie", "").lower():
        return True, "perimeterx"

    if status == 429:
        return True, "rate_limit"
    if status == 403:
        if any(
            marker in lower_body
            for marker in ("access denied", "request blocked", "g-recaptcha", "hcaptcha", "bot detection", "forbidden")
        ) or len(lower_body.strip()) < 1500:
            return True, "waf_403"
        return True, "generic_403"

    if status == 503 and any(
        marker in lower_body for marker in ("just a moment", "checking your browser", "g-recaptcha", "hcaptcha")
    ):
        return True, "js_challenge"

    return False, ""


def fetch_url(
    url: str,
    *,
    method: str = "GET",
    allow_private_networks: bool = False,
    timeout_s: float = 10.0,
    max_bytes: int = 2_097_152,
    max_redirects: int = 5,
    resolve_host: Optional[ResolveHostFn] = None,
    connection_factory: Optional[ConnectionFactoryFn] = None,
) -> FetchResult:
    """Safely fetch URL with pinned-IP connections and hop-by-hop SSRF validation."""
    factory = connection_factory or _default_connection_factory
    effective_max = max(1, int(max_bytes))
    t_start = time.monotonic()
    deadline = t_start + max(0.05, float(timeout_s))

    current_url = url
    redirect_chain: List[Dict[str, Any]] = []
    visited = set()

    # Initial normalization/SSRF check happens inside resolve_and_validate and propagates SSRFError
    for hop in range(max_redirects + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return FetchResult(
                url=url,
                final_url=current_url,
                origin=url_origin(current_url) if "://" in current_url else "",
                redirect_chain=redirect_chain,
                total_ms=int((time.monotonic() - t_start) * 1000),
                error_type="timeout",
                error="Request deadline exceeded",
            )

        try:
            normalized_url, ascii_host, port, pinned_ip = resolve_and_validate(
                current_url,
                allow_private_networks=allow_private_networks,
                resolve_host=resolve_host,
            )
        except SSRFError:
            raise
        except FetchError as exc:
            return FetchResult(
                url=url,
                final_url=current_url,
                origin="",
                redirect_chain=redirect_chain,
                total_ms=int((time.monotonic() - t_start) * 1000),
                error_type=exc.error_type,
                error=exc.message,
            )
        except ValueError as exc:
            return FetchResult(
                url=url,
                final_url=current_url,
                origin="",
                redirect_chain=redirect_chain,
                total_ms=int((time.monotonic() - t_start) * 1000),
                error_type="invalid_url",
                error=str(exc),
            )

        current_url = normalized_url
        origin = url_origin(current_url)
        parts = urllib.parse.urlsplit(current_url)
        target_path = parts.path or "/"
        if parts.query:
            target_path = f"{target_path}?{parts.query}"

        conn: Optional[http.client.HTTPConnection] = None
        t_req = time.monotonic()
        try:
            conn = factory(parts.scheme.lower(), ascii_host, port, pinned_ip, remaining)
            req_headers = {
                "User-Agent": DEFAULT_USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Encoding": "gzip, deflate",
                "Connection": "close",
            }
            conn.request(method.upper(), target_path, headers=req_headers)
            resp = conn.getresponse()
            hop_ttfb_ms = int((time.monotonic() - t_req) * 1000)

            raw_header_list = [(k, v) for k, v in resp.getheaders()]
            headers_map: Dict[str, str] = {}
            for k, v in raw_header_list:
                lk = k.lower()
                if lk in headers_map:
                    headers_map[lk] = f"{headers_map[lk]}, {v}"
                else:
                    headers_map[lk] = v

            status = int(resp.status)
            location = headers_map.get("location", "").strip()

            if status in _REDIRECT_STATUSES and location:
                # Drain minimally or close immediately
                conn.close()
                conn = None
                next_url = safe_urljoin(current_url, location)
                if next_url is None:
                    return FetchResult(
                        url=url,
                        final_url=current_url,
                        origin=origin,
                        http_status=status,
                        ttfb_ms=hop_ttfb_ms,
                        total_ms=int((time.monotonic() - t_start) * 1000),
                        headers=headers_map,
                        header_list=raw_header_list,
                        redirect_chain=redirect_chain,
                        error_type="invalid_url",
                        error=f"Invalid redirect Location URL: {location!r}",
                    )
                redirect_chain.append(
                    {"url": current_url, "status": status, "location": next_url}
                )
                if hop >= max_redirects:
                    return FetchResult(
                        url=url,
                        final_url=current_url,
                        origin=origin,
                        http_status=status,
                        ttfb_ms=hop_ttfb_ms,
                        total_ms=int((time.monotonic() - t_start) * 1000),
                        headers=headers_map,
                        header_list=raw_header_list,
                        redirect_chain=redirect_chain,
                        error_type="too_many_redirects",
                        error=f"Exceeded {max_redirects} redirects",
                    )
                if next_url in visited:
                    return FetchResult(
                        url=url,
                        final_url=current_url,
                        origin=origin,
                        http_status=status,
                        ttfb_ms=hop_ttfb_ms,
                        total_ms=int((time.monotonic() - t_start) * 1000),
                        headers=headers_map,
                        header_list=raw_header_list,
                        redirect_chain=redirect_chain,
                        error_type="redirect_loop",
                        error=f"Redirect loop detected at {next_url}",
                    )
                visited.add(current_url)
                current_url = next_url
                continue

            if method.upper() == "HEAD":
                raw_body = b""
                truncated = False
            else:
                raw_body = resp.read(effective_max + 1)
                truncated = len(raw_body) > effective_max
                if truncated:
                    raw_body = raw_body[:effective_max]

            wire_bytes = len(raw_body)
            content_encoding = headers_map.get("content-encoding", "")
            content_type = headers_map.get("content-type", "")
            decoded_bytes, decomp_err, decomp_truncated = _decompress_body(raw_body, content_encoding, effective_max)
            truncated = truncated or decomp_truncated
            body_text, used_encoding = _decode_body(decoded_bytes, content_type)
            waf_detected, waf_provider = detect_waf(status, headers_map, body_text)

            return FetchResult(
                url=url,
                final_url=current_url,
                origin=origin,
                http_status=status,
                ttfb_ms=hop_ttfb_ms,
                total_ms=int((time.monotonic() - t_start) * 1000),
                wire_bytes=wire_bytes,
                decoded_bytes=len(decoded_bytes),
                headers=headers_map,
                header_list=raw_header_list,
                content_type=content_type,
                encoding=used_encoding,
                body_bytes=decoded_bytes,
                body_text=body_text,
                redirect_chain=redirect_chain,
                truncated=truncated,
                decompression_error=decomp_err,
                waf_detected=waf_detected,
                waf_provider=waf_provider,
            )

        except SSRFError:
            raise
        except (socket.timeout, TimeoutError) as exc:
            return FetchResult(
                url=url,
                final_url=current_url,
                origin=origin,
                redirect_chain=redirect_chain,
                total_ms=int((time.monotonic() - t_start) * 1000),
                error_type="timeout",
                error=f"Request timed out: {exc}",
            )
        except ssl.SSLError as exc:
            return FetchResult(
                url=url,
                final_url=current_url,
                origin=origin,
                redirect_chain=redirect_chain,
                total_ms=int((time.monotonic() - t_start) * 1000),
                error_type="tls_error",
                error=f"TLS/SSL error: {exc}",
            )
        except (OSError, http.client.HTTPException) as exc:
            return FetchResult(
                url=url,
                final_url=current_url,
                origin=origin,
                redirect_chain=redirect_chain,
                total_ms=int((time.monotonic() - t_start) * 1000),
                error_type="connection_error",
                error=f"Connection error: {exc}",
            )
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    return FetchResult(
        url=url,
        final_url=current_url,
        origin=url_origin(current_url),
        redirect_chain=redirect_chain,
        total_ms=int((time.monotonic() - t_start) * 1000),
        error_type="too_many_redirects",
        error=f"Exceeded {max_redirects} redirects",
    )
