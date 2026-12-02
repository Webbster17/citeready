from __future__ import annotations

import ipaddress
import json
import re
import urllib.parse
from collections.abc import Mapping
from typing import Any, Dict, List, Optional, Sequence, Tuple

from citeready.billing.exceptions import (
    SimulatorDisabledError,
    StripeAPIError,
    UnknownPlanError,
    WebhookSignatureError,
)
from citeready.scanner.types import SSRFError
from citeready.scanner.url_guard import normalize_url

MAX_BODY_BYTES = 1_048_576
_TRUTHY = frozenset({"1", "true", "yes", "on"})
_SCHEME_PREFIX_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):")


class RequestValidationError(ValueError):
    """Structured HTTP validation error with status code."""

    def __init__(self, status_code: int, message: str, *, code: str = "") -> None:
        super().__init__(message)
        self.status_code = int(status_code)
        self.message = message
        self.code = code


def is_truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in _TRUTHY


def parse_query_params(raw_query: str) -> Dict[str, str]:
    parsed = urllib.parse.parse_qs(raw_query or "", keep_blank_values=True)
    return {k: vals[-1] if vals else "" for k, vals in parsed.items()}


def read_raw_body(handler: Any, *, max_bytes: int = MAX_BODY_BYTES) -> bytes:
    te_headers = (
        handler.headers.get_all("Transfer-Encoding")
        if hasattr(handler.headers, "get_all")
        else (
            [handler.headers.get("Transfer-Encoding")]
            if handler.headers.get("Transfer-Encoding") is not None
            else []
        )
    )
    for raw_te in te_headers or []:
        tokens = [tok.strip().lower() for tok in str(raw_te).split(",") if tok.strip()]
        if any(tok != "identity" for tok in tokens):
            handler.close_connection = True
            raise RequestValidationError(400, "Unsupported Transfer-Encoding header")

    cl_headers = (
        handler.headers.get_all("Content-Length")
        if hasattr(handler.headers, "get_all")
        else (
            [handler.headers.get("Content-Length")]
            if handler.headers.get("Content-Length") is not None
            else []
        )
    )
    cl_tokens: List[str] = []
    for raw_cl in cl_headers or []:
        for part in str(raw_cl).split(","):
            stripped = part.strip()
            if stripped:
                cl_tokens.append(stripped)

    if not cl_tokens:
        return b""

    parsed_lengths: List[int] = []
    for tok in cl_tokens:
        if not (tok.isascii() and tok.isdigit()):
            handler.close_connection = True
            raise RequestValidationError(400, "Invalid Content-Length header")
        try:
            parsed_lengths.append(int(tok))
        except ValueError as exc:
            handler.close_connection = True
            raise RequestValidationError(400, "Invalid Content-Length header") from exc

    if len(set(parsed_lengths)) > 1:
        handler.close_connection = True
        raise RequestValidationError(400, "Conflicting duplicate Content-Length headers")

    content_length = parsed_lengths[0]
    if content_length < 0:
        raise RequestValidationError(400, "Negative Content-Length header")
    if content_length > max_bytes:
        # Drain moderate oversized payloads in bounded chunks so synchronous HTTP/1.1
        # clients (like urllib.request) finish sendall() and read the 413 JSON cleanly.
        remaining = min(content_length, max_bytes * 4)
        while remaining > 0:
            chunk = handler.rfile.read(min(remaining, 65536))
            if not chunk:
                break
            remaining -= len(chunk)
        handler.close_connection = True
        raise RequestValidationError(
            413, f"Request body exceeds maximum allowed size of {max_bytes} bytes"
        )
    if content_length == 0:
        return b""
    data = handler.rfile.read(content_length)
    if len(data) > max_bytes:
        raise RequestValidationError(
            413, f"Request body exceeds maximum allowed size of {max_bytes} bytes"
        )
    return data


def read_json_body(handler: Any, *, max_bytes: int = MAX_BODY_BYTES) -> Dict[str, Any]:
    raw = read_raw_body(handler, max_bytes=max_bytes)
    if not raw.strip():
        raise RequestValidationError(400, "Invalid JSON request body: empty body")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RequestValidationError(400, "Request body must be valid UTF-8") from exc
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RequestValidationError(400, f"Invalid JSON request body: {exc.msg}") from exc
    if not isinstance(parsed, dict):
        raise RequestValidationError(400, "JSON request body must be an object")
    return parsed


def _is_ip_literal(host: str) -> bool:
    clean = host.strip("[]").split("%", 1)[0]
    try:
        ipaddress.ip_address(clean)
        return True
    except ValueError:
        return False


def validate_target_url(raw_url: Any, *, scheme_error_status: int = 403) -> str:
    """Strict web-layer URL validation before invoking M1 run_audit."""
    if not isinstance(raw_url, str):
        raise RequestValidationError(400, "Field 'url' must be a string")
    stripped = raw_url.strip()
    if not stripped:
        raise RequestValidationError(400, "Field 'url' is required")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in stripped):
        raise RequestValidationError(400, "URL contains invalid whitespace or control characters")

    scheme_match = _SCHEME_PREFIX_RE.match(stripped)
    if scheme_match and scheme_match.group(1).lower() not in ("http", "https"):
        try:
            return normalize_url(stripped)
        except SSRFError as exc:
            code = "invalid_url" if scheme_error_status in (400, 422) else "ssrf_blocked"
            raise RequestValidationError(scheme_error_status, str(exc), code=code) from exc
        except ValueError as exc:
            raise RequestValidationError(400, str(exc), code="invalid_url") from exc

    # Reject single-label bare words (e.g., "not-a-url", "invalid", "//not-a-url")
    # before normalize_url prepends "https://", while allowing "localhost[:port]",
    # IP literals, and userinfo (handled as SSRFError by normalize_url).
    if not scheme_match:
        host_source = stripped[2:] if stripped.startswith("//") else stripped
        host_token = host_source.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
        if "@" not in host_token:
            if host_token.startswith("["):
                host_only = host_token.split("]", 1)[0].lstrip("[")
            else:
                host_only = host_token.rsplit(":", 1)[0] if ":" in host_token else host_token
            if (
                "." not in host_only
                and host_only.lower() != "localhost"
                and not _is_ip_literal(host_only)
            ):
                raise RequestValidationError(400, f"Invalid URL: {raw_url!r}")

    try:
        return normalize_url(stripped)
    except SSRFError as exc:
        raise RequestValidationError(403, str(exc), code="ssrf_blocked") from exc
    except ValueError as exc:
        raise RequestValidationError(400, str(exc), code="invalid_url") from exc


def validate_email(raw_email: Any, *, required: bool = True) -> str:
    if raw_email is None:
        if required:
            raise RequestValidationError(400, "Field 'email' is required")
        return ""
    if not isinstance(raw_email, str):
        raise RequestValidationError(400, "Field 'email' must be a string")
    norm = raw_email.strip().lower()
    if not norm:
        if required:
            raise RequestValidationError(400, "Field 'email' is required")
        return ""
    if (
        len(norm) > 320
        or any(
            ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F or ch.isspace()
            for ch in norm
        )
        or "@" not in norm
    ):
        raise RequestValidationError(400, f"Invalid email address: {raw_email!r}")
    local, _, domain = norm.partition("@")
    if (
        not local
        or not domain
        or "@" in domain
        or any(ch in local for ch in '<>()[]\\,;:"\'')
        or any(ch in domain for ch in '<>()[]\\,;:"\'')
        or "." not in domain
        or domain.startswith(".")
        or domain.endswith(".")
        or ".." in domain
        or ".." in local
        or local.startswith(".")
        or local.endswith(".")
        or any(not lbl or lbl.startswith("-") or lbl.endswith("-") for lbl in domain.split("."))
    ):
        raise RequestValidationError(400, f"Invalid email address: {raw_email!r}")
    return norm


def _origin_key(url_or_origin: str) -> Optional[Tuple[str, str, int]]:
    try:
        parsed = urllib.parse.urlsplit(str(url_or_origin or "").strip())
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.netloc:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    host = (parsed.hostname or "").lower()
    if not host:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    effective_port = port if port is not None else (443 if scheme == "https" else 80)
    return (scheme, host, effective_port)


def validate_same_origin_url(
    raw_url: Any,
    *,
    allowed_origins: Sequence[str],
    default_origin: str,
    field_name: str,
) -> str:
    if raw_url is None:
        return ""
    if not isinstance(raw_url, str):
        raise RequestValidationError(400, f"Field {field_name!r} must be a string")
    clean = raw_url.strip()
    if not clean:
        return ""
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in clean):
        raise RequestValidationError(
            400, f"Field {field_name!r} contains invalid control or whitespace characters"
        )
    if clean.startswith("/") and not clean.startswith("//") and not clean.startswith("/\\"):
        return f"{default_origin.rstrip('/')}{clean}"

    target_key = _origin_key(clean)
    if target_key is None:
        raise RequestValidationError(
            400, f"Field {field_name!r} must be a valid http(s) URL or relative path"
        )
    allowed_keys = {k for origin in allowed_origins for k in (_origin_key(origin),) if k is not None}
    if target_key not in allowed_keys:
        raise RequestValidationError(
            400, f"Field {field_name!r} must match the application origin"
        )
    return clean


def validate_brand_profile_patch(data: Mapping[str, Any]) -> Dict[str, Any]:
    allowed_fields = (
        "agency_slug",
        "agency_name",
        "primary_color",
        "accent_color",
        "logo_url",
        "cta_text",
        "cta_url",
        "contact_email",
        "footer_note",
    )
    cleaned: Dict[str, Any] = {}
    for field in allowed_fields:
        if field in data and data[field] is not None:
            val = data[field]
            if not isinstance(val, str):
                raise RequestValidationError(400, f"Field {field!r} must be a string")
            cleaned[field] = val

    if (
        "brand_color" in data
        and data["brand_color"] is not None
        and not cleaned.get("primary_color")
    ):
        if not isinstance(data["brand_color"], str):
            raise RequestValidationError(400, "Field 'brand_color' must be a string")
        cleaned["primary_color"] = data["brand_color"]

    if "contact_email" in cleaned and cleaned["contact_email"].strip():
        cleaned["contact_email"] = validate_email(
            cleaned["contact_email"], required=False
        )

    return cleaned


def pick_preview_checks(checks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    preferred_ids = ("geo_ai_robots", "geo_llms_txt", "wcag_img_alt")
    by_id = {str(chk.get("id") or ""): chk for chk in checks if isinstance(chk, Mapping)}
    selected: List[Dict[str, Any]] = []
    seen_ids = set()

    for cid in preferred_ids:
        if cid in by_id:
            selected.append(dict(by_id[cid]))
            seen_ids.add(cid)

    for chk in checks:
        if len(selected) >= 3:
            break
        cid = str(chk.get("id") or "")
        if cid not in seen_ids:
            selected.append(dict(chk))
            seen_ids.add(cid)

    return selected[:3]


def map_exception_to_http(exc: Exception) -> Tuple[int, Dict[str, Any]]:
    if isinstance(exc, RequestValidationError):
        payload: Dict[str, Any] = {"error": exc.message}
        if exc.code:
            payload["code"] = exc.code
        return exc.status_code, payload
    if isinstance(exc, SSRFError):
        return 403, {"error": str(exc), "code": "ssrf_blocked"}
    if isinstance(exc, SimulatorDisabledError):
        return 403, {"error": str(exc), "code": "simulator_disabled"}
    if isinstance(exc, WebhookSignatureError):
        return 400, {"error": str(exc), "code": "invalid_webhook_signature"}
    if isinstance(exc, UnknownPlanError):
        return 400, {"error": str(exc), "code": "unknown_plan"}
    if isinstance(exc, StripeAPIError):
        return 502, {"error": str(exc), "code": "stripe_api_error"}
    if isinstance(exc, ValueError):
        return 400, {"error": str(exc)}
    return 500, {"error": "Internal server error"}
