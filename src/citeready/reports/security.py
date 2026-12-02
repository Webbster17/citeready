from __future__ import annotations

import html
import re
import urllib.parse
from collections.abc import Mapping
from typing import Any, Dict, Optional

from citeready.models import WCAG_TRIAGE_DISCLAIMER, AuditResult

_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_SAFE_URL_SCHEMES = frozenset({"http", "https"})

_DEFAULT_FOOTER_NOTE = (
    "Automated WCAG 2.1 Level A/AA triage covers ~30-40% of criteria and is not "
    "legal compliance certification."
)

_WCAG_RANGE_RE = re.compile(r"30\s*(?:%|percent)?\s*(?:-|–|—|to)\s*40\s*%")
_WCAG_NEG_RE = re.compile(
    r"\b(?:not|never|no|cannot|can't|doesn't|does\s+not|without|only)\b",
    re.IGNORECASE,
)


def esc(value: Any) -> str:
    """HTML-escape text/attribute values while preserving raw UTF-8 characters."""
    if value is None:
        return ""
    return html.escape(str(value), quote=True)


def sanitize_hex_color(value: Any, default: str = "#0F172A") -> str:
    """Allow strictly #RGB or #RRGGBB hex colors to prevent CSS injection."""
    if not isinstance(value, str):
        return default
    cleaned = value.strip()
    if _HEX_COLOR_RE.match(cleaned):
        return cleaned
    return default


def sanitize_safe_url(value: Any, *, allow_relative: bool = True) -> str:
    """Allow only http://, https://, or safe single-slash relative URLs."""
    if not isinstance(value, str):
        return ""
    cleaned = value.strip()
    if not cleaned:
        return ""
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        return ""
    if "\\" in cleaned:
        return ""

    try:
        parsed = urllib.parse.urlsplit(cleaned)
    except ValueError:
        return ""

    if parsed.scheme:
        if parsed.scheme.lower() not in _SAFE_URL_SCHEMES:
            return ""
        if not parsed.netloc:
            return ""
        return cleaned

    if allow_relative and cleaned.startswith("/") and not cleaned.startswith("//"):
        return cleaned

    return ""


def ensure_wcag_disclaimer(disclaimer: Any) -> str:
    """Ensure the WCAG ~30-40% automated triage non-certification caveat is intact."""
    text = str(disclaimer or "").strip()
    if not text:
        return WCAG_TRIAGE_DISCLAIMER
    lowered = text.lower()
    has_scope_term = "wcag" in lowered or "accessibility" in lowered
    has_range = bool(_WCAG_RANGE_RE.search(lowered))
    has_triage = "triage" in lowered or "automated" in lowered
    has_neg = bool(_WCAG_NEG_RE.search(lowered))
    has_legal = any(
        tok in lowered for tok in ("legal", "certification", "compliance")
    )
    if has_scope_term and has_range and has_triage and has_neg and has_legal:
        return text
    return WCAG_TRIAGE_DISCLAIMER


def normalize_brand_profile(
    brand: Optional[Mapping[str, Any]] = None,
) -> Dict[str, str]:
    """Normalize and sanitize white-label brand profile fields."""
    src: Mapping[str, Any] = brand if isinstance(brand, Mapping) else {}

    agency_name = str(src.get("agency_name") or "").strip() or "CiteReady"

    raw_primary = src.get("primary_color")
    if raw_primary is None or str(raw_primary).strip() == "":
        raw_primary = src.get("brand_color")
    primary_color = sanitize_hex_color(raw_primary, default="#0F172A")

    accent_color = sanitize_hex_color(src.get("accent_color"), default="#2563EB")
    logo_url = sanitize_safe_url(src.get("logo_url"), allow_relative=True)
    cta_text = (
        str(src.get("cta_text") or "").strip()
        or "Book Your AI-Search & Conversion Fix Call"
    )
    cta_url = sanitize_safe_url(src.get("cta_url"), allow_relative=True)
    contact_email = str(src.get("contact_email") or "").strip()
    footer_note = str(src.get("footer_note") or "").strip() or _DEFAULT_FOOTER_NOTE

    return {
        "agency_name": agency_name,
        "primary_color": primary_color,
        "accent_color": accent_color,
        "logo_url": logo_url,
        "cta_text": cta_text,
        "cta_url": cta_url,
        "contact_email": contact_email,
        "footer_note": footer_note,
    }


def normalize_audit(audit: Any) -> AuditResult:
    """Normalize an AuditResult instance or Mapping into an AuditResult."""
    if isinstance(audit, AuditResult):
        normalized = AuditResult.from_dict(audit.to_dict())
    elif isinstance(audit, Mapping):
        payload = dict(audit)
        payload.setdefault("audit_id", "aud_unknown")
        payload.setdefault("url", str(payload.get("final_url") or "https://example.com/"))
        normalized = AuditResult.from_dict(payload)
    else:
        raise TypeError(
            f"Expected AuditResult or Mapping, got {type(audit).__name__}"
        )

    normalized.disclaimer = ensure_wcag_disclaimer(normalized.disclaimer)
    return normalized
