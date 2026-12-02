from __future__ import annotations

import csv
import io
import re
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union


class OutreachInputError(ValueError):
    """Raised when batch outreach CSV input is missing, empty, or malformed."""


@dataclass(frozen=True)
class ProspectRow:
    row_index: int
    raw_url: str
    raw_email: str
    company: str
    contact_name: str = ""
    vertical: str = ""
    city: str = ""


_COLUMN_ALIASES: Dict[str, Tuple[str, ...]] = {
    "url": (
        "url",
        "website",
        "website_url",
        "site",
        "site_url",
        "target_url",
        "domain",
    ),
    "email": (
        "email",
        "contact_email",
        "to",
        "to_email",
        "prospect_email",
    ),
    "company": (
        "company",
        "business_name",
        "company_name",
        "business",
        "organization",
        "org",
        "name",
    ),
    "contact_name": (
        "contact_name",
        "contact",
        "first_name",
        "owner",
        "recipient_name",
    ),
    "vertical": (
        "vertical",
        "industry",
        "niche",
        "category",
        "segment",
    ),
    "city": (
        "city",
        "location",
        "market",
        "region",
    ),
}


def _normalize_header(raw_header: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", raw_header.strip().lower()).strip("_")


def _fallback_company_name(raw_url: str) -> str:
    trimmed = raw_url.strip()
    if not trimmed:
        return "Prospect"
    candidate = trimmed if "://" in trimmed else f"https://{trimmed}"
    try:
        parsed = urllib.parse.urlsplit(candidate)
        host = (parsed.hostname or "").strip().lower()
    except ValueError:
        host = ""
    if host.startswith("www."):
        host = host[4:]
    return host or "Prospect"


def load_prospects_csv(csv_path: Union[str, Path]) -> List[ProspectRow]:
    """Load and validate a prospect CSV with BOM support and header aliases."""
    path = Path(csv_path)
    if not path.exists() or not path.is_file():
        raise OutreachInputError(f"Prospects CSV file not found: {csv_path}")

    try:
        raw_text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise OutreachInputError(f"Unable to read prospects CSV {csv_path}: {exc}") from exc

    if not raw_text.strip():
        raise OutreachInputError(f"Prospects CSV file is empty: {csv_path}")

    try:
        reader = csv.DictReader(io.StringIO(raw_text, newline=""))
        fieldnames = reader.fieldnames
        if not fieldnames:
            raise OutreachInputError(f"Prospects CSV is missing header row: {csv_path}")

        norm_to_originals: Dict[str, List[str]] = {}
        for header in fieldnames:
            if header is None:
                continue
            norm = _normalize_header(header)
            if norm:
                norm_to_originals.setdefault(norm, []).append(header)

        canonical_to_header: Dict[str, str] = {}
        for canonical, aliases in _COLUMN_ALIASES.items():
            for alias in aliases:
                matches = norm_to_originals.get(alias)
                if matches:
                    canonical_to_header[canonical] = matches[0]
                    break

        if "url" not in canonical_to_header or "email" not in canonical_to_header:
            raise OutreachInputError(
                "Prospects CSV must include 'url' and 'email' columns "
                f"(found headers: {[h for h in fieldnames if h]})"
            )

        rows: List[ProspectRow] = []
        for idx, raw_row in enumerate(reader, start=1):
            # Ignore None key (overflow cells) when checking blank lines
            values = [
                str(val or "").strip()
                for key, val in raw_row.items()
                if key is not None
            ]
            if not any(values):
                continue

            def _get(field: str) -> str:
                hdr: Optional[str] = canonical_to_header.get(field)
                if hdr is None:
                    return ""
                return str(raw_row.get(hdr) or "").strip()

            raw_url = _get("url")
            raw_email = _get("email")
            company = _get("company") or _fallback_company_name(raw_url)
            contact_name = _get("contact_name")
            vertical = _get("vertical")
            city = _get("city")

            rows.append(
                ProspectRow(
                    row_index=idx,
                    raw_url=raw_url,
                    raw_email=raw_email,
                    company=company,
                    contact_name=contact_name,
                    vertical=vertical,
                    city=city,
                )
            )
    except csv.Error as exc:
        raise OutreachInputError(f"Malformed CSV in {csv_path}: {exc}") from exc

    if not rows:
        raise OutreachInputError(f"Prospects CSV contains no prospect rows: {csv_path}")

    return rows
