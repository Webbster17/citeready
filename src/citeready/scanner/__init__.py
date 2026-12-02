from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from citeready.scanner.fetcher import ConnectionFactoryFn, detect_waf, fetch_url
from citeready.scanner.html_parser import parse_html
from citeready.scanner.llms import fetch_and_parse_llms
from citeready.scanner.robots import AI_BOTS, LIVE_SEARCH_BOTS, fetch_and_parse_robots
from citeready.scanner.sitemap import fetch_and_parse_sitemap
from citeready.scanner.types import (
    FetchError,
    FetchResult,
    HtmlExtraction,
    LlmsResult,
    RobotsResult,
    SSRFError,
    SiteScanBundle,
    SitemapResult,
)
from citeready.scanner.url_guard import (
    ResolveHostFn,
    is_ip_public,
    normalize_url,
    resolve_and_validate,
    safe_hostname,
    safe_urljoin,
    safe_urlsplit,
)

__all__ = [
    "AI_BOTS",
    "LIVE_SEARCH_BOTS",
    "SSRFError",
    "FetchError",
    "FetchResult",
    "RobotsResult",
    "LlmsResult",
    "SitemapResult",
    "HtmlExtraction",
    "SiteScanBundle",
    "normalize_url",
    "is_ip_public",
    "resolve_and_validate",
    "safe_hostname",
    "safe_urljoin",
    "safe_urlsplit",
    "fetch_url",
    "detect_waf",
    "parse_html",
    "scan_site",
]

_ASSET_EXTS = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".webp",
    ".ico",
    ".css",
    ".js",
    ".pdf",
    ".zip",
    ".woff",
    ".woff2",
    ".ttf",
    ".mp4",
    ".mp3",
    ".xml",
    ".json",
)


def _is_html_response(res: FetchResult) -> bool:
    ct = (res.content_type or "").lower()
    if "text/html" in ct or "application/xhtml" in ct:
        return True
    if not ct:
        head = res.body_text.lstrip()[:256].lower()
        return head.startswith("<!doctype") or head.startswith("<html") or "<body" in head or "<head" in head or "<div" in head
    return False


def _looks_like_html_url(url: str) -> bool:
    parts = safe_urlsplit(url)
    if parts is None:
        return False
    path = parts.path.lower()
    return not any(path.endswith(ext) for ext in _ASSET_EXTS)


def scan_site(
    url: str,
    *,
    allow_private_networks: bool = False,
    timeout_s: float = 10.0,
    max_pages: int = 1,
    max_bytes: int = 2_097_152,
    resolve_host: Optional[ResolveHostFn] = None,
    connection_factory: Optional[ConnectionFactoryFn] = None,
) -> SiteScanBundle:
    """Safely fetch primary target page, /robots.txt, /llms.txt, /sitemap.xml, and optional subpages."""
    effective_max = max(1, min(int(max_pages), 10))
    total_budget = min(max(timeout_s, 0.2) * effective_max, 45.0)
    deadline = time.monotonic() + total_budget

    primary = fetch_url(
        url,
        allow_private_networks=allow_private_networks,
        timeout_s=timeout_s,
        max_bytes=max_bytes,
        resolve_host=resolve_host,
        connection_factory=connection_factory,
    )

    if primary.error_type:
        return SiteScanBundle(
            target_url=url,
            final_url=primary.final_url,
            origin=primary.origin,
            fetch=primary,
        )

    final_parts = safe_urlsplit(primary.final_url)
    target_path = (final_parts.path if final_parts is not None else "") or "/"

    html_ext: Optional[HtmlExtraction] = None
    if _is_html_response(primary) and primary.body_text:
        html_ext = parse_html(primary.body_text, primary.final_url)

    # Origin probes (robots.txt, llms.txt, sitemap.xml)
    robots_res = fetch_and_parse_robots(
        primary.origin,
        target_path=target_path,
        allow_private_networks=allow_private_networks,
        timeout_s=max(0.2, min(4.0, deadline - time.monotonic())),
        resolve_host=resolve_host,
        connection_factory=connection_factory,
    )
    llms_res = fetch_and_parse_llms(
        primary.origin,
        allow_private_networks=allow_private_networks,
        timeout_s=max(0.2, min(4.0, deadline - time.monotonic())),
        resolve_host=resolve_host,
        connection_factory=connection_factory,
    )
    sitemap_res = fetch_and_parse_sitemap(
        primary.origin,
        robots_sitemaps=robots_res.sitemaps if robots_res else None,
        allow_private_networks=allow_private_networks,
        timeout_s=max(0.2, min(4.0, deadline - time.monotonic())),
        resolve_host=resolve_host,
        connection_factory=connection_factory,
    )

    probes: Dict[str, int] = {primary.final_url: primary.http_status}
    subpages: List[Dict[str, Any]] = []

    if html_ext is not None and not primary.waf_detected and 200 <= primary.http_status < 300:
        # Multi-page crawl if requested
        candidate_urls: List[str] = []
        seen = {primary.final_url}
        for link in html_ext.internal_links:
            lu = link["url"]
            if lu not in seen and _looks_like_html_url(lu):
                seen.add(lu)
                candidate_urls.append(lu)
        if sitemap_res and sitemap_res.sample_urls and final_parts is not None:
            for su in sitemap_res.sample_urls:
                su_parts = safe_urlsplit(su)
                if su_parts is not None and su_parts.netloc == final_parts.netloc and su not in seen and _looks_like_html_url(su):
                    seen.add(su)
                    candidate_urls.append(su)

        if effective_max > 1 and not html_ext.is_spa_shell:
            for sub_url in candidate_urls[: effective_max - 1]:
                remaining = deadline - time.monotonic()
                if remaining <= 0.15:
                    break
                try:
                    sub_fetch = fetch_url(
                        sub_url,
                        allow_private_networks=allow_private_networks,
                        timeout_s=min(timeout_s, remaining),
                        max_bytes=max_bytes,
                        resolve_host=resolve_host,
                        connection_factory=connection_factory,
                    )
                except SSRFError:
                    continue
                probes[sub_url] = sub_fetch.http_status
                if sub_fetch.final_url:
                    probes[sub_fetch.final_url] = sub_fetch.http_status
                sub_html = None
                if not sub_fetch.error_type and _is_html_response(sub_fetch) and sub_fetch.body_text:
                    sub_html = parse_html(sub_fetch.body_text, sub_fetch.final_url)
                subpages.append({"url": sub_url, "fetch": sub_fetch, "html": sub_html})

        # Sample up to 5 internal links for SEO internal link health
        probe_candidates = [
            link["url"]
            for link in html_ext.internal_links
            if link["url"] not in probes and _looks_like_html_url(link["url"])
        ]
        for p_url in probe_candidates[:5]:
            remaining = deadline - time.monotonic()
            if remaining <= 0.15:
                break
            try:
                head_res = fetch_url(
                    p_url,
                    method="HEAD",
                    allow_private_networks=allow_private_networks,
                    timeout_s=min(3.0, remaining),
                    resolve_host=resolve_host,
                    connection_factory=connection_factory,
                )
                if head_res.http_status in (405, 501):
                    head_res = fetch_url(
                        p_url,
                        method="GET",
                        allow_private_networks=allow_private_networks,
                        timeout_s=min(3.0, remaining),
                        max_bytes=65_536,
                        resolve_host=resolve_host,
                        connection_factory=connection_factory,
                    )
                probes[p_url] = head_res.http_status
            except SSRFError:
                continue

    return SiteScanBundle(
        target_url=url,
        final_url=primary.final_url,
        origin=primary.origin,
        fetch=primary,
        html=html_ext,
        robots=robots_res,
        llms=llms_res,
        sitemap=sitemap_res,
        internal_link_probes=probes,
        subpages=subpages,
    )
