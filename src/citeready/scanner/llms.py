from __future__ import annotations

import re
import urllib.parse
from typing import Dict, List, Optional

from citeready.scanner.fetcher import ConnectionFactoryFn, fetch_url
from citeready.scanner.types import LlmsResult
from citeready.scanner.url_guard import ResolveHostFn, safe_urljoin

_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")


def _looks_like_html(content_type: str, text: str) -> bool:
    ct = (content_type or "").lower()
    if "text/html" in ct or "application/xhtml" in ct:
        return True
    head = text.lstrip()[:256].lower()
    return head.startswith("<!doctype html") or head.startswith("<html") or "<head>" in head


def parse_llms_txt(raw_text: str, *, byte_length: Optional[int] = None) -> LlmsResult:
    clean = raw_text.lstrip("\ufeff")
    blen = byte_length if byte_length is not None else len(clean.encode("utf-8"))
    words = len(re.findall(r"\S+", clean))

    title = ""
    summary = ""
    sections: List[str] = []
    links: List[Dict[str, str]] = []

    for line in clean.splitlines():
        stripped = line.strip()
        if not title and stripped.startswith("# ") and not stripped.startswith("##"):
            title = stripped[2:].strip()
        elif not summary and stripped.startswith(">"):
            summary = stripped[1:].strip()
        elif stripped.startswith("## "):
            sec = stripped[3:].strip()
            if sec:
                sections.append(sec)
        for m in _MD_LINK_RE.finditer(line):
            links.append({"label": m.group(1).strip(), "url": m.group(2).strip()})

    return LlmsResult(
        found=True,
        http_status=200,
        is_html_soft_404=False,
        byte_length=blen,
        word_count=words,
        title=title,
        summary=summary,
        sections=sections,
        links=links,
        raw_text=clean,
    )


def fetch_and_parse_llms(
    origin: str,
    *,
    allow_private_networks: bool = False,
    timeout_s: float = 5.0,
    max_bytes: int = 524_288,
    resolve_host: Optional[ResolveHostFn] = None,
    connection_factory: Optional[ConnectionFactoryFn] = None,
) -> LlmsResult:
    llms_url = safe_urljoin(origin.rstrip("/") + "/", "llms.txt") or (origin.rstrip("/") + "/llms.txt")
    res = fetch_url(
        llms_url,
        allow_private_networks=allow_private_networks,
        timeout_s=timeout_s,
        max_bytes=max_bytes,
        resolve_host=resolve_host,
        connection_factory=connection_factory,
    )

    if res.error_type:
        return LlmsResult(
            found=False,
            http_status=res.http_status,
            error_type=res.error_type,
        )

    if res.http_status != 200:
        return LlmsResult(
            found=False,
            http_status=res.http_status,
        )

    if _looks_like_html(res.content_type, res.body_text):
        return LlmsResult(
            found=False,
            http_status=res.http_status,
            is_html_soft_404=True,
            byte_length=res.decoded_bytes,
        )

    parsed = parse_llms_txt(res.body_text, byte_length=res.decoded_bytes)
    parsed.http_status = res.http_status
    return parsed
