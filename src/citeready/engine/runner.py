from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from citeready.engine.checks import evaluate_all_checks
from citeready.engine.scorer import compute_overall_score, compute_pillar_scores, rank_top_defects
from citeready.fixpack.generator import generate_fix_pack
from citeready.models import WCAG_TRIAGE_DISCLAIMER, AuditResult, CheckItem, score_to_grade
from citeready.scanner import ConnectionFactoryFn, ResolveHostFn, scan_site
from citeready.scanner.types import SiteScanBundle


def _build_page_meta(bundle: SiteScanBundle) -> Dict[str, Any]:
    html = bundle.html
    robots = bundle.robots
    sitemap = bundle.sitemap
    meta: Dict[str, Any] = {
        "url": bundle.target_url,
        "final_url": bundle.final_url or bundle.target_url,
        "robots_txt": robots.raw_text if robots else "",
        "sitemap_urls": [],
    }
    if sitemap and sitemap.found:
        meta["sitemap_urls"].append(sitemap.sitemap_url)
    elif robots and robots.sitemaps:
        meta["sitemap_urls"].extend(robots.sitemaps)

    if html is None:
        return meta

    # Collect crawled pages & internal links (merging subpage titles/descriptions)
    crawled_pages: List[Dict[str, str]] = [
        {
            "url": bundle.final_url,
            "title": html.title,
            "description": html.meta_description or html.first_paragraph,
        }
    ]
    subpage_meta_by_url: Dict[str, Dict[str, str]] = {}
    all_headings = list(html.headings)
    all_faqs = list(html.faqs)

    for sp in bundle.subpages:
        sp_html = sp.get("html")
        sp_url = sp.get("url", "")
        if sp_html is not None and 200 <= sp["fetch"].http_status < 300 and not sp["fetch"].waf_detected:
            sp_entry = {
                "url": sp["fetch"].final_url or sp_url,
                "title": sp_html.title,
                "description": sp_html.meta_description or sp_html.first_paragraph,
            }
            crawled_pages.append(sp_entry)
            subpage_meta_by_url[sp_url] = sp_entry
            subpage_meta_by_url[sp["fetch"].final_url] = sp_entry
            all_headings.extend(sp_html.headings)
            for faq in sp_html.faqs:
                if faq not in all_faqs:
                    all_faqs.append(faq)

    enriched_links: List[Dict[str, str]] = []
    for link in html.internal_links:
        lu = link["url"]
        if lu in subpage_meta_by_url:
            sm = subpage_meta_by_url[lu]
            enriched_links.append(
                {
                    "url": lu,
                    "title": sm.get("title") or link.get("text", ""),
                    "description": sm.get("description", ""),
                }
            )
        else:
            enriched_links.append({"url": lu, "title": link.get("text", ""), "description": ""})

    meta.update(
        {
            "title": html.title,
            "og_site_name": html.og_site_name,
            "description": html.meta_description or html.og_tags.get("og:description", "") or html.first_paragraph,
            "meta_description": html.meta_description,
            "og_description": html.og_tags.get("og:description", ""),
            "first_paragraph": html.first_paragraph,
            "h1": html.h1_texts[0] if html.h1_texts else "",
            "headings": all_headings,
            "crawled_pages": crawled_pages,
            "internal_links": enriched_links,
            "phones": html.tel_links,
            "emails": html.mailto_links,
            "addresses": html.addresses,
            "opening_hours": html.opening_hours,
            "social_links": html.social_links,
            "logo_url": html.logo_url,
            "language": html.html_lang,
            "faqs": all_faqs,
        }
    )
    return meta


def _build_signals(
    bundle: SiteScanBundle,
    fetch_state: str,
    score_cap: Optional[int],
    page_meta: Dict[str, Any],
) -> Dict[str, Any]:
    fetch = bundle.fetch
    html = bundle.html
    robots = bundle.robots
    llms = bundle.llms
    sitemap = bundle.sitemap

    page_summaries = [
        {
            "url": bundle.final_url,
            "http_status": fetch.http_status,
            "visible_word_count": html.visible_word_count if html else 0,
        }
    ]
    crawled_urls = [bundle.final_url] if fetch.http_status > 0 else []
    for sp in bundle.subpages:
        sp_fetch = sp["fetch"]
        sp_html = sp.get("html")
        u = sp_fetch.final_url or sp["url"]
        crawled_urls.append(u)
        page_summaries.append(
            {
                "url": u,
                "http_status": sp_fetch.http_status,
                "visible_word_count": sp_html.visible_word_count if sp_html else 0,
            }
        )

    return {
        "fetch_state": fetch_state,
        "error": fetch.error or fetch.error_type or "",
        "error_type": fetch.error_type,
        "waf_detected": fetch.waf_detected,
        "waf_provider": fetch.waf_provider,
        "score_cap_applied": score_cap,
        "pages_audited": len(crawled_urls),
        "crawled_urls": crawled_urls,
        "page_summaries": page_summaries,
        "redirect_count": len(fetch.redirect_chain),
        "html_bytes": len(fetch.body_bytes),
        "wire_bytes": fetch.wire_bytes,
        "visible_word_count": html.visible_word_count if html else 0,
        "text_to_html_ratio": round(html.text_to_html_ratio, 4) if html else 0.0,
        "spa_shell_detected": html.is_spa_shell if html else False,
        "malformed_html": html.malformed_html if html else False,
        "robots_txt_status": robots.http_status if robots else 0,
        "ai_bots": robots.bot_statuses if robots else {},
        "llms_txt_status": llms.http_status if llms else 0,
        "llms_txt_bytes": llms.byte_length if llms else 0,
        "sitemap_status": sitemap.http_status if sitemap else 0,
        "sitemap_url_count": sitemap.url_count if sitemap else 0,
        "json_ld_types": html.json_ld_types if html else [],
        "json_ld_errors": html.json_ld_errors if html else [],
        "pixels": html.pixels if html else {},
        "security_headers": {
            "hsts": "strict-transport-security" in fetch.headers,
            "csp": "content-security-policy" in fetch.headers,
            "x_frame_options": "x-frame-options" in fetch.headers,
        },
        "contacts": {
            "tel_count": len(html.tel_links) if html else 0,
            "mailto_count": len(html.mailto_links) if html else 0,
            "lead_forms_count": html.lead_forms_count if html else 0,
            "cta_count": len(html.cta_candidates) if html else 0,
        },
        "wcag_summary": {
            "img_total": html.img_total if html else 0,
            "img_missing_alt": html.img_missing_alt if html else 0,
            "form_controls_total": html.form_controls_total if html else 0,
            "form_controls_unlabeled": html.form_controls_unlabeled if html else 0,
            "empty_links": html.empty_links_count if html else 0,
            "empty_buttons": html.empty_buttons_count if html else 0,
            "zoom_locked": html.viewport_zoom_locked if html else False,
        },
        "page_meta": page_meta,
    }


def _build_executive_summary(
    final_url: str,
    overall_score: int,
    grade: str,
    pillar_scores: Dict[str, int],
    fetch_state: str,
    bundle: SiteScanBundle,
    top_defects: List[str],
) -> str:
    p_str = (
        f"GEO {pillar_scores['geo']}/100, SEO {pillar_scores['seo']}/100, "
        f"Conversion {pillar_scores['conversion']}/100, WCAG triage {pillar_scores['wcag']}/100"
    )
    if fetch_state == "network_error":
        return (
            f"Audit of {final_url} scored {overall_score}/100 (Grade {grade}) because the site "
            f"could not be reached ({bundle.fetch.error_type}: {bundle.fetch.error}). "
            f"Pillar scores: {p_str}. Restore host reachability and TLS/DNS configuration, then re-run."
        )
    if fetch_state in ("waf_blocked", "http_error"):
        return (
            f"Audit of {final_url} scored {overall_score}/100 (Grade {grade}; capped at 25) due to "
            f"HTTP {bundle.fetch.http_status} / {fetch_state} blocking automated retrieval. "
            f"Pillar scores: {p_str}. Allow verified search/AI crawlers and inspect origin rules before re-auditing."
        )
    if fetch_state == "spa_shell":
        return (
            f"Audit of {final_url} scored {overall_score}/100 (Grade {grade}; capped at 49) because "
            f"the raw HTML appears to be an unrendered JavaScript SPA shell ({bundle.html.visible_word_count if bundle.html else 0} visible words). "
            f"Pillar scores: {p_str}. Enable SSR/pre-rendering and deploy the generated Fix Pack."
        )

    fix_hint = f" Top priority: {top_defects[0]}." if top_defects else " All core readiness checks passed."
    return (
        f"CiteReady audit of {final_url} achieved {overall_score}/100 (Grade {grade}) across "
        f"{p_str}.{fix_hint}"
    )


def run_audit(
    url: str,
    *,
    allow_private_networks: bool = False,
    timeout_s: float = 10.0,
    max_pages: int = 1,
    max_bytes: Optional[int] = None,
    resolve_host: Optional[ResolveHostFn] = None,
    connection_factory: Optional[ConnectionFactoryFn] = None,
) -> AuditResult:
    """Execute a complete 4-pillar CiteReady audit and generate a tailored FixPack."""
    # SSRFError from scan_site propagates strictly per fail-closed security contract.
    effective_max_bytes = 2_097_152 if max_bytes is None else int(max_bytes)
    bundle = scan_site(
        url,
        allow_private_networks=allow_private_networks,
        timeout_s=timeout_s,
        max_pages=max_pages,
        max_bytes=effective_max_bytes,
        resolve_host=resolve_host,
        connection_factory=connection_factory,
    )

    checks, fetch_state, score_cap = evaluate_all_checks(bundle)
    pillar_scores = compute_pillar_scores(checks)

    if fetch_state == "spa_shell":
        pillar_scores["geo"] = min(pillar_scores["geo"], 35)

    overall_score = compute_overall_score(pillar_scores)
    if score_cap is not None:
        overall_score = min(overall_score, score_cap)

    grade = score_to_grade(overall_score)
    top_defects = rank_top_defects(checks, limit=5)

    page_meta = _build_page_meta(bundle)
    fix_pack = generate_fix_pack(bundle.final_url or url, page_meta, checks)
    signals = _build_signals(bundle, fetch_state, score_cap, page_meta)
    executive_summary = _build_executive_summary(
        bundle.final_url or url,
        overall_score,
        grade,
        pillar_scores,
        fetch_state,
        bundle,
        top_defects,
    )

    return AuditResult(
        audit_id=f"aud_{uuid.uuid4().hex[:16]}",
        url=url,
        final_url=bundle.final_url or url,
        http_status=bundle.fetch.http_status,
        ttfb_ms=bundle.fetch.ttfb_ms,
        overall_score=overall_score,
        grade=grade,
        pillar_scores=pillar_scores,
        checks=checks,
        top_defects=top_defects,
        signals=signals,
        fix_pack=fix_pack,
        executive_summary=executive_summary,
        summary_mode="deterministic",
        disclaimer=WCAG_TRIAGE_DISCLAIMER,
        created_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
