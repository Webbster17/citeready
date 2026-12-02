from __future__ import annotations

import urllib.parse
from typing import List, Optional
from xml.etree import ElementTree as ET
from xml.parsers import expat

from citeready.scanner.fetcher import ConnectionFactoryFn, fetch_url
from citeready.scanner.types import SSRFError, SitemapResult
from citeready.scanner.url_guard import ResolveHostFn, safe_urljoin, safe_urlsplit


def safe_parse_xml(raw_bytes: bytes) -> ET.Element:
    """Parse XML bytes using expat while blocking DOCTYPE/ENTITY (XXE/Billion Laughs)."""
    if not raw_bytes or not raw_bytes.strip():
        raise ValueError("Empty XML document")

    builder = ET.TreeBuilder()
    parser = expat.ParserCreate(namespace_separator="}")

    def _forbid_dtd(*_args: object) -> None:
        raise ValueError("DTD declarations are forbidden in sitemap XML")

    def _forbid_entity(*_args: object) -> None:
        raise ValueError("Entity declarations are forbidden in sitemap XML")

    parser.StartDoctypeDeclHandler = _forbid_dtd
    parser.EntityDeclHandler = _forbid_entity
    parser.UnparsedEntityDeclHandler = _forbid_entity
    parser.ExternalEntityRefHandler = lambda *_args: 0

    parser.StartElementHandler = builder.start
    parser.EndElementHandler = builder.end
    parser.CharacterDataHandler = builder.data

    parser.Parse(raw_bytes, True)
    root = builder.close()
    if root is None:
        raise ValueError("XML document produced no root element")
    return root


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _parse_sitemap_xml(raw_bytes: bytes, sitemap_url: str, http_status: int) -> SitemapResult:
    try:
        root = safe_parse_xml(raw_bytes)
    except (expat.ExpatError, ValueError) as exc:
        return SitemapResult(
            found=False,
            sitemap_url=sitemap_url,
            http_status=http_status,
            sitemap_type="invalid",
            parse_error=str(exc),
        )

    root_name = _local_tag(root.tag)
    if root_name == "urlset":
        sample_urls: List[str] = []
        url_count = 0
        lastmod_count = 0
        for child in root:
            if _local_tag(child.tag) == "url":
                url_count += 1
                for sub in child:
                    sub_name = _local_tag(sub.tag)
                    if sub_name == "loc" and sub.text and sub.text.strip():
                        if len(sample_urls) < 20:
                            sample_urls.append(sub.text.strip())
                    elif sub_name == "lastmod" and sub.text and sub.text.strip():
                        lastmod_count += 1
        return SitemapResult(
            found=True,
            sitemap_url=sitemap_url,
            http_status=http_status,
            sitemap_type="urlset",
            url_count=url_count,
            lastmod_count=lastmod_count,
            sample_urls=sample_urls,
        )

    if root_name == "sitemapindex":
        child_sitemaps: List[str] = []
        lastmod_count = 0
        sitemap_count = 0
        for child in root:
            if _local_tag(child.tag) == "sitemap":
                sitemap_count += 1
                for sub in child:
                    sub_name = _local_tag(sub.tag)
                    if sub_name == "loc" and sub.text and sub.text.strip():
                        if len(child_sitemaps) < 20:
                            child_sitemaps.append(sub.text.strip())
                    elif sub_name == "lastmod" and sub.text and sub.text.strip():
                        lastmod_count += 1
        return SitemapResult(
            found=True,
            sitemap_url=sitemap_url,
            http_status=http_status,
            sitemap_type="sitemapindex",
            url_count=sitemap_count,
            lastmod_count=lastmod_count,
            sample_urls=child_sitemaps,
        )

    return SitemapResult(
        found=False,
        sitemap_url=sitemap_url,
        http_status=http_status,
        sitemap_type="invalid",
        parse_error=f"Unexpected root element <{root_name}>",
    )


def fetch_and_parse_sitemap(
    origin: str,
    *,
    robots_sitemaps: Optional[List[str]] = None,
    allow_private_networks: bool = False,
    timeout_s: float = 5.0,
    max_bytes: int = 2_097_152,
    resolve_host: Optional[ResolveHostFn] = None,
    connection_factory: Optional[ConnectionFactoryFn] = None,
) -> SitemapResult:
    candidates: List[str] = []
    if robots_sitemaps:
        for sm in robots_sitemaps:
            if sm and sm not in candidates:
                candidates.append(sm)
    default_sm = safe_urljoin(origin.rstrip("/") + "/", "sitemap.xml") or (origin.rstrip("/") + "/sitemap.xml")
    if default_sm not in candidates:
        candidates.append(default_sm)

    last_result = SitemapResult(
        found=False,
        sitemap_url=default_sm,
        http_status=0,
        sitemap_type="missing",
    )

    for cand in candidates[:3]:
        try:
            res = fetch_url(
                cand,
                allow_private_networks=allow_private_networks,
                timeout_s=timeout_s,
                max_bytes=max_bytes,
                resolve_host=resolve_host,
                connection_factory=connection_factory,
            )
        except SSRFError:
            # Do not fail the entire audit if a third-party robots.txt lists an invalid Sitemap URL; skip it.
            continue

        if res.error_type or res.http_status != 200:
            last_result = SitemapResult(
                found=False,
                sitemap_url=cand,
                http_status=res.http_status,
                sitemap_type="missing",
                parse_error=res.error or "",
            )
            continue

        ct = (res.content_type or "").lower()
        head = res.body_text.lstrip()[:200].lower()
        if "text/html" in ct or head.startswith("<!doctype html") or head.startswith("<html"):
            last_result = SitemapResult(
                found=False,
                sitemap_url=cand,
                http_status=res.http_status,
                sitemap_type="invalid",
                parse_error="HTML soft-404 returned for sitemap URL",
            )
            continue

        parsed = _parse_sitemap_xml(res.body_bytes, cand, res.http_status)
        if parsed.found:
            # If sitemapindex, attempt to fetch first child sitemap on same origin to gather sample URLs
            if parsed.sitemap_type == "sitemapindex" and parsed.sample_urls:
                child_url = parsed.sample_urls[0]
                child_parts = safe_urlsplit(child_url)
                origin_parts = safe_urlsplit(origin)
                if child_parts is not None and origin_parts is not None and child_parts.netloc == origin_parts.netloc:
                    try:
                        child_res = fetch_url(
                            child_url,
                            allow_private_networks=allow_private_networks,
                            timeout_s=min(timeout_s, 3.0),
                            max_bytes=max_bytes,
                            resolve_host=resolve_host,
                            connection_factory=connection_factory,
                        )
                        if not child_res.error_type and child_res.http_status == 200:
                            child_parsed = _parse_sitemap_xml(child_res.body_bytes, child_url, child_res.http_status)
                            if child_parsed.found and child_parsed.url_count > 0:
                                parsed.sample_urls = child_parsed.sample_urls
                                parsed.url_count = max(parsed.url_count, child_parsed.url_count)
                    except SSRFError:
                        pass
            return parsed
        last_result = parsed

    return last_result
