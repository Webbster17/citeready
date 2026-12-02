from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from citeready.models import CheckItem, Pillar, status_from_score
from citeready.scanner.robots import AI_BOTS, LIVE_SEARCH_BOTS
from citeready.scanner.types import (
    FetchResult,
    HtmlExtraction,
    LlmsResult,
    RobotsResult,
    SiteScanBundle,
    SitemapResult,
)
from citeready.scanner.url_guard import safe_hostname, safe_urlsplit

_BCP47_RE = re.compile(r"^[a-zA-Z]{2,3}(-[a-zA-Z0-9]{2,8})*$")

_PRIMARY_SCHEMA_TYPES = frozenset(
    {
        "Organization",
        "LocalBusiness",
        "Product",
        "Service",
        "SoftwareApplication",
        "MedicalBusiness",
        "LegalService",
        "Dentist",
        "ProfessionalService",
        "Store",
        "Restaurant",
    }
)
_SECONDARY_SCHEMA_TYPES = frozenset(
    {
        "WebSite",
        "FAQPage",
        "BreadcrumbList",
        "Service",
        "Article",
        "BlogPosting",
        "WebPage",
        "Offer",
    }
)

# Exact 24 check definitions: (id, pillar, title, weight)
CHECK_SPECS: Tuple[Tuple[str, Pillar, str, float], ...] = (
    # Pillar 1: GEO / AEO (0.35) -> weights sum to 1.00
    ("geo_ai_robots", "geo", "AI Crawler Access in /robots.txt", 0.22),
    ("geo_llms_txt", "geo", "/llms.txt Existence & Substance", 0.18),
    ("geo_json_ld", "geo", "JSON-LD Structured Entity Validation", 0.20),
    ("geo_ssr_extractability", "geo", "SSR HTML Extractability & Non-SPA Content", 0.22),
    ("geo_answer_capsules", "geo", "Answer Capsules & Citability Structure", 0.18),
    # Pillar 2: SEO & Crawl (0.25) -> weights sum to 1.00
    ("seo_http_status", "seo", "HTTP Status & Redirect Hygiene", 0.15),
    ("seo_indexability", "seo", "noindex & X-Robots-Tag Directives", 0.15),
    ("seo_canonical", "seo", "Canonical Tag Presence & Match", 0.15),
    ("seo_title_meta", "seo", "<title> & <meta description> Quality", 0.15),
    ("seo_headings", "seo", "H1 Uniqueness & Hierarchy", 0.15),
    ("seo_sitemap", "seo", "/sitemap.xml Validity & URL Count", 0.15),
    ("seo_internal_links", "seo", "Internal Link Sample Health", 0.10),
    # Pillar 3: Conversion, Trust & Ad-Spend (0.25) -> weights sum to 1.00
    ("conv_https_security", "conversion", "HTTPS & Security Headers", 0.25),
    ("conv_mobile_viewport", "conversion", "Mobile Viewport Meta Tag", 0.15),
    ("conv_cta_contact", "conversion", "Above-Fold CTA, Lead Form & Contact Paths", 0.25),
    ("conv_analytics_pixels", "conversion", "Analytics & Ad-Spend Pixels (GA4, GTM, Meta Pixel)", 0.20),
    ("conv_speed_weight", "conversion", "Server TTFB & HTML Payload Weight", 0.15),
    # Pillar 4: Automated WCAG 2.1 Level A/AA Triage (0.15) -> weights sum to 1.00
    ("wcag_img_alt", "wcag", "Image alt Text Coverage (SC 1.1.1)", 0.20),
    ("wcag_html_lang", "wcag", "Document <html lang> Attribute (SC 3.1.1)", 0.15),
    ("wcag_form_labels", "wcag", "Form Input Accessible Labels (SC 1.3.1 / 4.1.2)", 0.20),
    ("wcag_empty_interactives", "wcag", "Empty Links & Buttons (SC 2.4.4 / 4.1.2)", 0.15),
    ("wcag_heading_order", "wcag", "Skipped Heading Levels (SC 1.3.1 / 2.4.6)", 0.10),
    ("wcag_zoom_lock", "wcag", "Viewport Zoom Lock Check (SC 1.4.4)", 0.10),
    ("wcag_landmarks_skip", "wcag", "<main> Landmark & Skip-Link (SC 2.4.1 / 1.3.1)", 0.10),
)

_SPEC_MAP: Dict[str, Tuple[Pillar, str, float]] = {
    cid: (pillar, title, weight) for cid, pillar, title, weight in CHECK_SPECS
}

DOM_DEPENDENT_CHECK_IDS = frozenset(
    {
        "geo_json_ld",
        "geo_ssr_extractability",
        "geo_answer_capsules",
        "seo_indexability",
        "seo_canonical",
        "seo_title_meta",
        "seo_headings",
        "seo_internal_links",
        "conv_mobile_viewport",
        "conv_cta_contact",
        "conv_analytics_pixels",
        "conv_speed_weight",
        "wcag_img_alt",
        "wcag_html_lang",
        "wcag_form_labels",
        "wcag_empty_interactives",
        "wcag_heading_order",
        "wcag_zoom_lock",
        "wcag_landmarks_skip",
    }
)


def make_check(cid: str, score: int, evidence: str, recommendation: str) -> CheckItem:
    pillar, title, weight = _SPEC_MAP[cid]
    clamped = max(0, min(100, int(score)))
    return CheckItem(
        id=cid,
        pillar=pillar,
        title=title,
        status=status_from_score(clamped),
        score=clamped,
        weight=weight,
        evidence=evidence,
        recommendation=recommendation,
    )


def _eval_geo_ai_robots(robots: Optional[RobotsResult]) -> CheckItem:
    rec = (
        "Add explicit Allow: / rules for OAI-SearchBot, ChatGPT-User, PerplexityBot, "
        "and Claude-SearchBot (see Fix Pack robots.txt patch)."
    )
    if robots is None or robots.error_type or robots.http_status >= 500 or robots.http_status == 0:
        status = robots.http_status if robots else 0
        err = robots.error_type if robots else "unavailable"
        return make_check(
            "geo_ai_robots",
            30,
            f"/robots.txt fetch error (HTTP {status}, error={err})",
            rec,
        )
    if not robots.found:
        return make_check(
            "geo_ai_robots",
            75,
            f"/robots.txt HTTP {robots.http_status} (not found; all 8 AI bots implicitly allowed)",
            rec,
        )

    blocked_live = [b for b in LIVE_SEARCH_BOTS if b in robots.blocked_bots]
    blocked_training = [b for b in AI_BOTS if b not in LIVE_SEARCH_BOTS and b in robots.blocked_bots]
    ev = (
        f"/robots.txt HTTP {robots.http_status}; "
        f"Allowed: {robots.allowed_bots}; Blocked: {robots.blocked_bots}"
    )

    if len(blocked_live) >= 3 or (robots.has_wildcard_disallow_all and len(blocked_live) >= 3):
        score = 0
    elif len(blocked_live) == 2:
        score = 35
    elif len(blocked_live) == 1:
        score = 60
    elif blocked_training:
        score = 85
    elif robots.explicit_ai_rules:
        score = 100
    else:
        score = 90

    return make_check("geo_ai_robots", score, ev, rec)


def _eval_geo_llms_txt(llms: Optional[LlmsResult]) -> CheckItem:
    rec = (
        "Publish a concise Markdown /llms.txt (< 50 KB) summarizing company positioning, "
        "core offerings, and canonical URLs (ready in Fix Pack)."
    )
    if llms is None or llms.error_type:
        return make_check(
            "geo_llms_txt",
            0,
            f"/llms.txt unavailable (error={llms.error_type if llms else 'unavailable'})",
            rec,
        )
    if llms.is_html_soft_404:
        return make_check(
            "geo_llms_txt",
            0,
            f"/llms.txt returned HTTP {llms.http_status} HTML soft-404 instead of Markdown",
            rec,
        )
    if not llms.found:
        return make_check(
            "geo_llms_txt",
            0,
            f"/llms.txt missing (HTTP {llms.http_status})",
            rec,
        )

    ev = (
        f"HTTP {llms.http_status}, {llms.byte_length} bytes, "
        f"{llms.word_count} words, {len(llms.links)} links, {len(llms.sections)} sections"
    )
    if (
        llms.byte_length <= 51200
        and bool(llms.title)
        and llms.word_count >= 20
        and (len(llms.links) >= 1 or len(llms.sections) >= 1)
    ):
        score = 100
    else:
        score = 60
    return make_check("geo_llms_txt", score, ev, rec)


def _as_nonempty_str(val: Any) -> str:
    return val.strip() if isinstance(val, str) else ""


def _eval_geo_json_ld(html: HtmlExtraction) -> CheckItem:
    rec = (
        "Deploy valid Organization/LocalBusiness + WebSite + FAQPage JSON-LD with name, "
        "url, sameAs, and contactPoint (see Fix Pack)."
    )
    blocks = html.json_ld_blocks_count
    objs = html.json_ld_objects
    types = html.json_ld_types
    errs = len(html.json_ld_errors)
    ev = f"Found {blocks} JSON-LD block(s): types={types}; errors={errs}"

    if blocks == 0 or not objs or not types:
        return make_check("geo_json_ld", 0, ev, rec)

    has_valid_primary = False
    has_enriched_primary = False
    has_secondary = False

    for obj in objs:
        if not isinstance(obj, dict):
            continue
        raw_t = obj.get("@type")
        if isinstance(raw_t, str):
            obj_types = [raw_t.strip()] if raw_t.strip() else []
        elif isinstance(raw_t, list):
            obj_types = [t.strip() for t in raw_t if isinstance(t, str) and t.strip()]
        else:
            obj_types = []
        name = _as_nonempty_str(obj.get("name"))
        url_or_id = _as_nonempty_str(obj.get("url")) or _as_nonempty_str(obj.get("@id"))

        if any(t in _PRIMARY_SCHEMA_TYPES for t in obj_types):
            if name and url_or_id:
                has_valid_primary = True
                if any(obj.get(k) for k in ("sameAs", "description", "telephone", "address", "email", "logo")):
                    has_enriched_primary = True
        if any(t in _SECONDARY_SCHEMA_TYPES for t in obj_types):
            if "FAQPage" in obj_types:
                if obj.get("mainEntity"):
                    has_secondary = True
            elif name or url_or_id or obj_types:
                has_secondary = True

    if has_valid_primary and has_enriched_primary and has_secondary and errs == 0:
        score = 100
    elif has_valid_primary and errs == 0:
        score = 85
    elif has_valid_primary or has_secondary:
        score = 60
    elif errs > 0:
        score = 35
    else:
        score = 60

    return make_check("geo_json_ld", score, ev, rec)


def _eval_geo_ssr_extractability(html: HtmlExtraction, raw_html_bytes: int) -> CheckItem:
    rec = (
        "Server-side render (SSR) or pre-render primary copy so AI bots that do not execute "
        "JavaScript can extract core offerings."
    )
    words = html.visible_word_count
    ratio = html.text_to_html_ratio
    html_kb = raw_html_bytes / 1024.0
    ev = (
        f"{words} visible words in raw HTML ({html_kb:.1f} KB HTML, "
        f"text ratio {ratio:.1%}, spa_shell={html.is_spa_shell})"
    )

    if html.is_spa_shell or words < 20:
        score = 0
    elif words < 80:
        score = 25
    elif words < 250:
        score = 60
    elif words >= 400 and ratio >= 0.05:
        score = 100
    elif words >= 250 and ratio >= 0.08:
        score = 100
    elif ratio < 0.04:
        score = 75
    else:
        score = 85

    return make_check("geo_ssr_extractability", score, ev, rec)


def _eval_geo_answer_capsules(html: HtmlExtraction) -> CheckItem:
    rec = (
        "Structure key sections as question-led H2/H3 headings followed by 40-80 word "
        "declarative summary paragraphs and bullet lists."
    )
    h2_h3 = sum(1 for lvl, _ in html.headings if lvl in (2, 3))
    has_og = bool(html.og_tags.get("og:title") and html.og_tags.get("og:description"))
    capsules = html.answer_capsules
    ev = (
        f"{capsules} answer capsule(s), {h2_h3} H2/H3 headings, "
        f"og_tags={'present' if has_og else 'missing'}"
    )

    if html.visible_word_count < 50 or (h2_h3 == 0 and capsules == 0):
        score = 0
    elif capsules >= 4 and (html.question_headings >= 1 or html.faqs) and has_og:
        score = 100
    elif capsules >= 3 or (capsules >= 2 and has_og):
        score = 90
    elif capsules >= 1 or (h2_h3 >= 2 and has_og):
        score = 70
    else:
        score = 45

    return make_check("geo_answer_capsules", score, ev, rec)


def _eval_seo_http_status(fetch: FetchResult) -> CheckItem:
    rec = "Serve HTTP 200 directly with at most 1 canonical redirect (http -> https)."
    hops = len(fetch.redirect_chain)
    ev = f"HTTP {fetch.http_status} after {hops} redirect(s) -> {fetch.final_url}"
    if 200 <= fetch.http_status < 300:
        if hops <= 1:
            score = 100
        elif hops <= 3:
            score = 75
        else:
            score = 50
    else:
        score = 0
    return make_check("seo_http_status", score, ev, rec)


def _eval_seo_indexability(fetch: FetchResult, html: HtmlExtraction) -> CheckItem:
    rec = "Remove noindex/none directives from production pages intended for search and AI citations."
    x_robots = fetch.headers.get("x-robots-tag", "")
    directives = list(html.meta_robots)
    if x_robots:
        directives.append(f"X-Robots-Tag: {x_robots}")
    joined = ", ".join(directives).lower()

    if "noindex" in joined or re.search(r"\bnone\b", joined):
        return make_check("seo_indexability", 0, f"Blocking directives: {', '.join(directives)}", rec)
    if any(tok in joined for tok in ("nofollow", "nosnippet", "noarchive")):
        return make_check("seo_indexability", 50, f"Restrictive directives: {', '.join(directives)}", rec)
    return make_check(
        "seo_indexability",
        100,
        "No noindex meta or X-Robots-Tag blocking directives",
        rec,
    )


def _normalize_compare_url(u: str) -> Optional[Tuple[str, str, str]]:
    p = safe_urlsplit(u)
    if p is None:
        return None
    scheme = p.scheme.lower()
    host = safe_hostname(p)
    if host.startswith("www."):
        host = host[4:]
    path = (p.path or "/").rstrip("/") or "/"
    return scheme, host, path


def _eval_seo_canonical(final_url: str, html: HtmlExtraction) -> CheckItem:
    rec = f"Include a single self-referencing <link rel=\"canonical\" href=\"{final_url}\"> in <head>."
    canonicals = html.canonical_urls
    if not canonicals:
        return make_check("seo_canonical", 40, f"canonical=None vs final_url={final_url!r}", rec)
    if len(canonicals) > 1 or any(not c.strip() for c in canonicals):
        return make_check(
            "seo_canonical",
            0,
            f"Multiple or empty canonical tags ({canonicals!r}) vs final_url={final_url!r}",
            rec,
        )

    can = canonicals[0]
    ev = f"canonical={can!r} vs final_url={final_url!r}"
    can_p = safe_urlsplit(can)
    fin_p = safe_urlsplit(final_url)
    if can_p is None or fin_p is None:
        return make_check("seo_canonical", 0, ev, rec)

    if can.rstrip("/") == final_url.rstrip("/") and can_p.scheme == fin_p.scheme:
        if (can_p.path or "/") == (fin_p.path or "/") and safe_hostname(can_p) == safe_hostname(fin_p):
            return make_check("seo_canonical", 100, ev, rec)

    can_norm = _normalize_compare_url(can)
    fin_norm = _normalize_compare_url(final_url)
    if can_norm is None or fin_norm is None:
        return make_check("seo_canonical", 0, ev, rec)
    _c_scheme, c_host, c_path = can_norm
    _f_scheme, f_host, f_path = fin_norm
    if c_host == f_host and c_path == f_path:
        return make_check("seo_canonical", 75, ev, rec)
    return make_check("seo_canonical", 0, ev, rec)


def _eval_seo_title_meta(html: HtmlExtraction) -> CheckItem:
    rec = (
        "Craft a unique 30-60 char <title> and 120-160 char <meta name=\"description\"> "
        "stating service, niche, and geography."
    )
    t_len = len(html.title)
    d_len = len(html.meta_description)
    if t_len == 0:
        t_pts = 0
    elif 30 <= t_len <= 60:
        t_pts = 50
    elif 20 <= t_len <= 70:
        t_pts = 40
    else:
        t_pts = 30

    if d_len == 0:
        d_pts = 0
    elif 120 <= d_len <= 160:
        d_pts = 50
    elif 50 <= d_len <= 170:
        d_pts = 40
    else:
        d_pts = 30

    ev = f"title={t_len} chars, meta_description={d_len} chars"
    return make_check("seo_title_meta", t_pts + d_pts, ev, rec)


def _eval_seo_headings(html: HtmlExtraction) -> CheckItem:
    rec = "Use exactly one descriptive <h1> per page followed by sequential <h2>/<h3> subheadings."
    h1_count = len(html.h1_texts)
    first_h1 = html.h1_texts[0] if html.h1_texts else ""
    skipped = html.skipped_headings
    h2_before_h1 = bool(html.headings and h1_count >= 1 and html.headings[0][0] != 1)
    ev = f"h1_count={h1_count}, first_h1={first_h1!r}, hierarchy_skips={skipped}"

    if h1_count == 1 and skipped == 0 and not h2_before_h1:
        score = 100
    elif h1_count > 1 or (h1_count == 1 and (skipped > 0 or h2_before_h1)):
        score = 60
    elif len(html.headings) > 0:
        score = 35
    else:
        score = 0

    return make_check("seo_headings", score, ev, rec)


def _eval_seo_sitemap(sitemap: Optional[SitemapResult]) -> CheckItem:
    rec = "Publish a valid XML /sitemap.xml listing all canonical public URLs and reference it in /robots.txt."
    if sitemap is None:
        return make_check("seo_sitemap", 0, "Sitemap not checked", rec)

    ev = (
        f"Sitemap {sitemap.sitemap_url}: HTTP {sitemap.http_status}, "
        f"valid_xml={sitemap.found}, urls={sitemap.url_count}"
    )
    if sitemap.found and sitemap.sitemap_type in ("urlset", "sitemapindex"):
        if sitemap.url_count >= 2 or (sitemap.sitemap_type == "sitemapindex" and sitemap.url_count >= 1):
            score = 100
        elif sitemap.url_count == 1:
            score = 60
        else:
            score = 0
    else:
        score = 0
    return make_check("seo_sitemap", score, ev, rec)


def _eval_seo_internal_links(bundle: SiteScanBundle, html: HtmlExtraction) -> CheckItem:
    rec = "Fix broken internal links returning 4xx/5xx and add contextual links to core service/conversion pages."
    total_links = len(html.internal_links)
    checked = [u for u in bundle.internal_link_probes if u != bundle.final_url]
    broken = [
        u for u in checked
        if bundle.internal_link_probes[u] == 0 or bundle.internal_link_probes[u] >= 400
    ]
    ok_count = len(checked) - len(broken)
    ev = (
        f"{total_links} unique internal links; sampled {len(checked)}: "
        f"{ok_count} OK, {len(broken)} broken ({broken[:3]})"
    )

    if total_links == 0:
        score = 20
    elif len(broken) >= 2 or (len(checked) > 0 and len(broken) / float(len(checked)) > 0.5):
        score = 20
    elif len(broken) == 1:
        score = 55
    elif total_links >= 3:
        score = 100
    else:
        score = 75

    return make_check("seo_internal_links", score, ev, rec)


def _eval_conv_https_security(fetch: FetchResult) -> CheckItem:
    rec = (
        "Enforce HTTPS redirects and send Strict-Transport-Security, "
        "Content-Security-Policy, and X-Frame-Options headers."
    )
    final_parts = safe_urlsplit(fetch.final_url)
    scheme = final_parts.scheme.lower() if final_parts is not None else ""
    is_https = scheme == "https"
    headers = fetch.headers
    has_hsts = "strict-transport-security" in headers
    has_csp = "content-security-policy" in headers
    has_xfo = "x-frame-options" in headers or ("frame-ancestors" in headers.get("content-security-policy", "").lower())
    sec_count = sum([has_hsts, has_csp, has_xfo])

    ev = f"scheme={scheme}; HSTS={has_hsts}, CSP={has_csp}, X-Frame-Options={has_xfo}"
    if not is_https:
        score = 30 if sec_count >= 2 else (15 if sec_count == 1 else 0)
    else:
        if sec_count == 3:
            score = 100
        elif sec_count == 2:
            score = 85
        elif sec_count == 1:
            score = 70
        else:
            score = 50
    return make_check("conv_https_security", score, ev, rec)


def _eval_conv_mobile_viewport(html: HtmlExtraction) -> CheckItem:
    rec = 'Add <meta name="viewport" content="width=device-width, initial-scale=1"> in <head>.'
    if not html.viewport:
        return make_check("conv_mobile_viewport", 0, "Missing <meta name='viewport'>", rec)
    if "width=device-width" in html.viewport.lower():
        return make_check("conv_mobile_viewport", 100, f"viewport={html.viewport!r}", rec)
    return make_check("conv_mobile_viewport", 60, f"viewport={html.viewport!r}", rec)


def _eval_conv_cta_contact(html: HtmlExtraction) -> CheckItem:
    rec = "Place a clear action CTA and clickable tel: / lead form above the fold."
    has_cta = len(html.cta_candidates) > 0
    has_form = html.lead_forms_count > 0
    has_tel = len(html.tel_links) > 0
    has_mailto = len(html.mailto_links) > 0
    has_direct = has_tel or has_mailto

    ev = (
        f"ctas={len(html.cta_candidates)} (above_fold={html.cta_above_fold}), "
        f"lead_form={has_form}, tel={has_tel}, mailto={has_mailto}"
    )

    if (has_cta or has_form) and (has_direct or (has_cta and has_form)):
        score = 100
    elif has_cta or has_form:
        score = 75
    elif has_direct:
        score = 45
    else:
        score = 0

    return make_check("conv_cta_contact", score, ev, rec)


def _eval_conv_analytics_pixels(html: HtmlExtraction) -> CheckItem:
    rec = "Install GA4 via Google Tag Manager and verify conversion events for paid traffic attribution."
    px = html.pixels
    ga4 = bool(px.get("ga4"))
    gtm = bool(px.get("gtm"))
    meta = bool(px.get("meta_pixel"))
    gads = bool(px.get("google_ads"))
    ev = f"Detected: GA4={ga4}, GTM={gtm}, MetaPixel={meta}, GoogleAds={gads}"

    if (ga4 or gtm) and (meta or gads or (ga4 and gtm)):
        score = 100
    elif ga4 or gtm or meta or gads:
        score = 70
    else:
        score = 0
    return make_check("conv_analytics_pixels", score, ev, rec)


def _eval_conv_speed_weight(fetch: FetchResult) -> CheckItem:
    rec = "Keep server TTFB under 400 ms and initial HTML payload under 150 KB via page caching and asset deferral."
    html_bytes = len(fetch.body_bytes)
    ttfb = fetch.ttfb_ms
    html_kb = html_bytes / 1024.0
    ev = f"TTFB={ttfb}ms, HTML={html_kb:.1f}KB"
    if html_bytes == 0:
        return make_check("conv_speed_weight", 0, ev, rec)

    if ttfb <= 400:
        t_pts = 50
    elif ttfb <= 800:
        t_pts = 35
    elif ttfb <= 1500:
        t_pts = 20
    else:
        t_pts = 5

    if html_kb <= 150.0:
        s_pts = 50
    elif html_kb <= 350.0:
        s_pts = 35
    elif html_kb <= 750.0:
        s_pts = 20
    else:
        s_pts = 5

    return make_check("conv_speed_weight", t_pts + s_pts, ev, rec)


def _eval_wcag_img_alt(html: HtmlExtraction) -> CheckItem:
    rec = 'Add descriptive alt text to informative images and alt="" to decorative images.'
    if html.is_spa_shell and html.img_total == 0:
        return make_check("wcag_img_alt", 0, "Cannot verify <img> alt coverage on unrendered JS SPA shell", rec)
    if html.img_total == 0:
        return make_check("wcag_img_alt", 100, "0 <img> elements found", rec)
    score = int(round((html.img_with_alt / float(html.img_total)) * 100))
    return make_check(
        "wcag_img_alt",
        score,
        f"{html.img_missing_alt}/{html.img_total} <img> element(s) missing alt attribute",
        rec,
    )


def _eval_wcag_html_lang(html: HtmlExtraction) -> CheckItem:
    rec = 'Set <html lang="en"> (or appropriate primary language tag) on the root element.'
    lang = html.html_lang.strip()
    if not lang:
        return make_check("wcag_html_lang", 0, "Missing lang attribute on <html>", rec)
    if _BCP47_RE.match(lang):
        return make_check("wcag_html_lang", 100, f"<html lang={lang!r}>", rec)
    return make_check("wcag_html_lang", 40, f"Malformed <html lang={lang!r}>", rec)


def _eval_wcag_form_labels(html: HtmlExtraction) -> CheckItem:
    rec = 'Associate every input/select/textarea with a visible <label for="..."> or aria-label.'
    if html.is_spa_shell and html.form_controls_total == 0:
        return make_check("wcag_form_labels", 0, "Cannot verify form labels on unrendered JS SPA shell", rec)
    if html.form_controls_total == 0:
        return make_check("wcag_form_labels", 100, "0/0 form controls missing programmatic label", rec)
    score = int(round((html.form_controls_labeled / float(html.form_controls_total)) * 100))
    return make_check(
        "wcag_form_labels",
        score,
        f"{html.form_controls_unlabeled}/{html.form_controls_total} form control(s) missing programmatic label",
        rec,
    )


def _eval_wcag_empty_interactives(html: HtmlExtraction) -> CheckItem:
    rec = "Add descriptive link/button text or aria-label to icon-only links and buttons."
    if html.is_spa_shell and len(html.internal_links) == 0 and len(html.cta_candidates) == 0:
        return make_check("wcag_empty_interactives", 0, "Cannot verify interactive controls on unrendered JS SPA shell", rec)
    empty = html.empty_links_count + html.empty_buttons_count
    ev = f"{empty} empty <a>/<button> element(s) lacking accessible text"
    if empty == 0:
        score = 100
    elif empty <= 2:
        score = 60
    else:
        score = max(0, 100 - empty * 20)
    return make_check("wcag_empty_interactives", score, ev, rec)


def _eval_wcag_heading_order(html: HtmlExtraction) -> CheckItem:
    rec = "Maintain sequential heading levels (h1 -> h2 -> h3) without skipping levels."
    total = len(html.headings)
    if html.is_spa_shell and total == 0:
        return make_check("wcag_heading_order", 0, "Cannot verify heading order on unrendered JS SPA shell", rec)
    if total == 0:
        return make_check("wcag_heading_order", 30, "0 skipped heading level(s) across 0 heading(s)", rec)
    jumps = html.skipped_headings
    ev = f"{jumps} skipped heading level(s) across {total} heading(s)"
    if jumps == 0:
        score = 100
    elif jumps == 1:
        score = 65
    else:
        score = 25
    return make_check("wcag_heading_order", score, ev, rec)


def _eval_wcag_zoom_lock(html: HtmlExtraction) -> CheckItem:
    rec = "Remove user-scalable=no and maximum-scale=1 so low-vision users can pinch-zoom to 200%+."
    ev = f"viewport={html.viewport!r}; zoom_locked={html.viewport_zoom_locked}"
    if html.viewport_zoom_locked:
        score = 0
    elif html.viewport_max_scale is not None and 1.0 < html.viewport_max_scale < 2.0:
        score = 60
    else:
        score = 100
    return make_check("wcag_zoom_lock", score, ev, rec)


def _eval_wcag_landmarks_skip(html: HtmlExtraction) -> CheckItem:
    rec = 'Wrap primary content in <main> and add a <a href="#main">Skip to main content</a> link as the first focusable element.'
    if html.is_spa_shell and not html.has_main_landmark and not html.has_skip_link:
        return make_check("wcag_landmarks_skip", 0, "Cannot verify landmarks on unrendered JS SPA shell", rec)
    ev = f"main_landmark={html.has_main_landmark}, skip_link={html.has_skip_link}"
    if html.has_main_landmark and html.has_skip_link:
        score = 100
    elif html.has_main_landmark or html.has_skip_link:
        score = 50
    else:
        score = 0
    return make_check("wcag_landmarks_skip", score, ev, rec)


def evaluate_page_checks(bundle: SiteScanBundle, fetch: FetchResult, html: HtmlExtraction) -> Dict[str, CheckItem]:
    """Evaluate all page-level (HTML/headers) checks for a single fetched HTML page."""
    items = [
        _eval_geo_json_ld(html),
        _eval_geo_ssr_extractability(html, len(fetch.body_bytes)),
        _eval_geo_answer_capsules(html),
        _eval_seo_indexability(fetch, html),
        _eval_seo_canonical(fetch.final_url, html),
        _eval_seo_title_meta(html),
        _eval_seo_headings(html),
        _eval_seo_internal_links(bundle, html),
        _eval_conv_mobile_viewport(html),
        _eval_conv_cta_contact(html),
        _eval_conv_analytics_pixels(html),
        _eval_conv_speed_weight(fetch),
        _eval_wcag_img_alt(html),
        _eval_wcag_html_lang(html),
        _eval_wcag_form_labels(html),
        _eval_wcag_empty_interactives(html),
        _eval_wcag_heading_order(html),
        _eval_wcag_zoom_lock(html),
        _eval_wcag_landmarks_skip(html),
    ]
    return {c.id: c for c in items}


def evaluate_all_checks(bundle: SiteScanBundle) -> Tuple[List[CheckItem], str, Optional[int]]:
    """Evaluate all 24 checks with honest anti-fabrication degradation and multi-page aggregation."""
    fetch = bundle.fetch

    # 1. Network / DNS / Timeout / TLS / Invalid URL errors
    if fetch.error_type:
        fetch_state = "invalid_url" if fetch.error_type == "invalid_url" else "network_error"
        checks = [
            make_check(
                cid,
                0,
                f"Target unreachable ({fetch.error_type}: {fetch.error})",
                "Resolve target DNS/network/TLS availability before re-running audit.",
            )
            for cid, _p, _t, _w in CHECK_SPECS
        ]
        return checks, fetch_state, None

    # 2. WAF block / JS challenge or HTTP 4xx/5xx
    if fetch.waf_detected or fetch.http_status >= 400 or fetch.http_status == 0:
        fetch_state = "waf_blocked" if fetch.waf_detected else "http_error"
        reason = (
            f"Blocked by WAF ({fetch.waf_provider}, HTTP {fetch.http_status})"
            if fetch.waf_detected
            else f"HTTP {fetch.http_status} error response"
        )
        origin_checks = {
            "geo_ai_robots": _eval_geo_ai_robots(bundle.robots),
            "geo_llms_txt": _eval_geo_llms_txt(bundle.llms),
            "seo_http_status": _eval_seo_http_status(fetch),
            "seo_sitemap": _eval_seo_sitemap(bundle.sitemap),
            "conv_https_security": _eval_conv_https_security(fetch),
        }
        checks: List[CheckItem] = []
        for cid, _p, _t, _w in CHECK_SPECS:
            if cid in origin_checks:
                checks.append(origin_checks[cid])
            else:
                checks.append(
                    make_check(
                        cid,
                        0,
                        f"Cannot evaluate: {reason}",
                        "Ensure CiteReadyBot can fetch HTTP 200 HTML without WAF/rate-limit blocking.",
                    )
                )
        return checks, fetch_state, 25

    # 3. Non-HTML response
    if bundle.html is None:
        origin_checks = {
            "geo_ai_robots": _eval_geo_ai_robots(bundle.robots),
            "geo_llms_txt": _eval_geo_llms_txt(bundle.llms),
            "seo_http_status": _eval_seo_http_status(fetch),
            "seo_sitemap": _eval_seo_sitemap(bundle.sitemap),
            "conv_https_security": _eval_conv_https_security(fetch),
        }
        checks = []
        for cid, _p, _t, _w in CHECK_SPECS:
            if cid in origin_checks:
                checks.append(origin_checks[cid])
            else:
                checks.append(
                    make_check(
                        cid,
                        0,
                        f"Non-HTML response (Content-Type={fetch.content_type!r})",
                        "Serve valid text/html for landing pages audited by CiteReady.",
                    )
                )
        return checks, "non_html", 20

    # 4. Valid or SPA / Malformed HTML
    html = bundle.html
    if html.is_spa_shell:
        fetch_state = "spa_shell"
        cap: Optional[int] = 49
    elif html.malformed_html:
        fetch_state = "malformed_html"
        cap = None
    else:
        fetch_state = "ok"
        cap = None

    origin_checks = {
        "geo_ai_robots": _eval_geo_ai_robots(bundle.robots),
        "geo_llms_txt": _eval_geo_llms_txt(bundle.llms),
        "seo_http_status": _eval_seo_http_status(fetch),
        "seo_sitemap": _eval_seo_sitemap(bundle.sitemap),
        "conv_https_security": _eval_conv_https_security(fetch),
    }
    home_page_checks = evaluate_page_checks(bundle, fetch, html)

    # Anti-fabrication on unrendered SPA shell for CTA if none found
    if html.is_spa_shell and home_page_checks["conv_cta_contact"].score == 0:
        home_page_checks["conv_cta_contact"] = make_check(
            "conv_cta_contact",
            0,
            "Cannot verify above-fold CTA or forms on unrendered JS SPA shell",
            home_page_checks["conv_cta_contact"].recommendation,
        )

    # Multi-page aggregation when subpages were crawled
    valid_subs = [
        sp for sp in bundle.subpages
        if sp.get("html") is not None and 200 <= sp["fetch"].http_status < 300 and not sp["fetch"].waf_detected
    ]
    if valid_subs:
        sub_check_maps = [evaluate_page_checks(bundle, sp["fetch"], sp["html"]) for sp in valid_subs]
        page_scoped_ids = (
            "geo_json_ld",
            "geo_ssr_extractability",
            "geo_answer_capsules",
            "seo_indexability",
            "seo_canonical",
            "seo_title_meta",
            "seo_headings",
            "conv_mobile_viewport",
            "conv_cta_contact",
            "conv_analytics_pixels",
            "conv_speed_weight",
            "wcag_img_alt",
            "wcag_html_lang",
            "wcag_form_labels",
            "wcag_empty_interactives",
            "wcag_heading_order",
            "wcag_zoom_lock",
            "wcag_landmarks_skip",
        )
        total_pages = 1 + len(sub_check_maps)
        for cid in page_scoped_ids:
            home_chk = home_page_checks[cid]
            sub_scores = [m[cid].score for m in sub_check_maps]
            mean_sub = sum(sub_scores) / float(len(sub_scores))
            if cid in ("seo_indexability", "wcag_zoom_lock"):
                agg = min(home_chk.score, int(round(0.5 * home_chk.score + 0.5 * min(sub_scores))))
            else:
                agg = int(round(0.5 * home_chk.score + 0.5 * mean_sub))

            worst_idx = min(range(len(sub_scores)), key=lambda idx: sub_scores[idx])
            worst_url = valid_subs[worst_idx]["url"]
            worst_score = sub_scores[worst_idx]
            worst_parts = safe_urlsplit(worst_url)
            worst_path = (worst_parts.path if worst_parts is not None else "") or "/"
            ev = (
                f"{home_chk.evidence} | Across {total_pages} pages "
                f"(home={home_chk.score}, worst={worst_path}={worst_score})"
            )
            home_page_checks[cid] = make_check(cid, agg, ev, home_chk.recommendation)

    ordered: List[CheckItem] = []
    for cid, _p, _t, _w in CHECK_SPECS:
        if cid in origin_checks:
            ordered.append(origin_checks[cid])
        else:
            ordered.append(home_page_checks[cid])

    return ordered, fetch_state, cap
