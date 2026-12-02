from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Dict, List, Optional, Tuple

from citeready.models import AuditResult, CheckItem
from citeready.reports.security import normalize_audit, normalize_brand_profile

_PILLAR_META: Tuple[Tuple[str, str, str], ...] = (
    ("geo", "AI-Search (GEO/AEO)", "35%"),
    ("seo", "Technical SEO & Crawl", "25%"),
    ("conversion", "Conversion & Trust", "25%"),
    ("wcag", "WCAG 2.1 Triage", "15%"),
)


def _fence_block(content: str, lang: str = "") -> str:
    text = str(content or "")
    matches = re.findall(r"`+", text)
    max_ticks = max((len(m) for m in matches), default=0)
    fence = "`" * max(3, max_ticks + 1)
    return f"{fence}{lang}\n{text}\n{fence}"


def _clean_inline(text: str) -> str:
    return str(text or "").replace("\r", " ").replace("\n", " ").strip()


def _escape_md_html(text: str) -> str:
    return text.replace("<", "&lt;").replace(">", "&gt;")


def _safe_md_label(text: str) -> str:
    cleaned = _escape_md_html(_clean_inline(text))
    for ch in ("[", "]", "(", ")"):
        cleaned = cleaned.replace(ch, "")
    return cleaned or "Learn More"


def _safe_md_url(url: str) -> str:
    return (
        str(url or "")
        .strip()
        .replace(" ", "%20")
        .replace("(", "%28")
        .replace(")", "%29")
        .replace("<", "%3C")
        .replace(">", "%3E")
    )


def render_markdown_report(
    audit: Any, brand: Optional[Mapping[str, Any]] = None
) -> str:
    """Render a structured Markdown audit report with white-label branding and WCAG disclaimer."""
    res: AuditResult = normalize_audit(audit)
    b: Dict[str, str] = normalize_brand_profile(brand)
    raw_fp = audit.get("fix_pack") if isinstance(audit, Mapping) else None
    fix_pack_locked = isinstance(raw_fp, Mapping) and bool(raw_fp.get("locked"))
    page_meta = res.signals.get("page_meta") if isinstance(res.signals, Mapping) else None
    site_title = (
        str(page_meta.get("title") or "").strip()
        if isinstance(page_meta, Mapping)
        else ""
    )

    display_url = _escape_md_html(_clean_inline(res.final_url or res.url))
    orig_url = _escape_md_html(_clean_inline(res.url))
    safe_audit_id = _escape_md_html(_clean_inline(res.audit_id)).replace("`", "")
    safe_created_at = _escape_md_html(_clean_inline(res.created_at)).replace("`", "")
    safe_grade = _escape_md_html(_clean_inline(res.grade))
    safe_summary_mode = _escape_md_html(_clean_inline(res.summary_mode)).replace("`", "")
    safe_disclaimer = _escape_md_html(_clean_inline(res.disclaimer))
    safe_exec_summary = _escape_md_html(str(res.executive_summary or ""))
    agency_title = _escape_md_html(_clean_inline(b["agency_name"]))

    lines: List[str] = [
        f"# {agency_title} — Website Readiness Audit Report",
        "",
        f"- **Target URL:** {display_url}",
        f"- **Original Input URL:** {orig_url}",
        *([f"- **Page Title:** {_escape_md_html(_clean_inline(site_title))}"] if site_title else []),
        f"- **Audit ID:** `{safe_audit_id}`",
        f"- **Audited At:** `{safe_created_at}`",
        f"- **HTTP Status:** {res.http_status} ({res.ttfb_ms} ms TTFB)",
        f"- **Overall Score:** {res.overall_score}/100 (Grade {safe_grade})",
        f"- **Summary Mode:** `{safe_summary_mode}`",
        "",
        f"> **Accessibility Scope Disclaimer:** {safe_disclaimer}",
        "",
        "## Executive Summary",
        "",
        safe_exec_summary,
        "",
        "## Pillar Scores",
        "",
        "| Pillar | Weight | Score |",
        "|---|---:|---:|",
    ]

    for key, label, weight_lbl in _PILLAR_META:
        p_score = int(res.pillar_scores.get(key, 0))
        lines.append(f"| {label} | {weight_lbl} | {p_score}/100 |")

    lines.extend(["", "## Top Defects", ""])
    if res.top_defects:
        for defect in res.top_defects:
            lines.append(f"- {_escape_md_html(_clean_inline(defect))}")
    else:
        lines.append("- No priority defects detected.")

    checks_by_pillar: Dict[str, List[CheckItem]] = {
        key: [] for key, _, _ in _PILLAR_META
    }
    for chk in res.checks:
        checks_by_pillar.setdefault(chk.pillar, []).append(chk)

    lines.extend(["", "## Detailed Findings", ""])
    for key, label, weight_lbl in _PILLAR_META:
        p_checks = checks_by_pillar.get(key, [])
        if not p_checks:
            continue
        lines.append(f"### {label} ({weight_lbl})")
        lines.append("")
        for chk in p_checks:
            status_tag = _escape_md_html(_clean_inline(str(chk.status).upper()))
            chk_title = _escape_md_html(_clean_inline(chk.title))
            chk_evidence = _escape_md_html(_clean_inline(chk.evidence))
            chk_rec = _escape_md_html(_clean_inline(chk.recommendation))
            lines.append(
                f"- **[{status_tag}] {chk_title}** ({int(chk.score)}/100)"
            )
            lines.append(f"  - Evidence: {chk_evidence}")
            lines.append(f"  - Recommendation: {chk_rec}")
        lines.append("")

    lines.extend(["## Fix-Pack Artifacts", ""])
    if fix_pack_locked:
        lines.extend(
            [
                "_Fix-Pack artifacts are locked. Purchase an audit or subscription and download via `/fixpack.zip` to unlock._",
                "",
            ]
        )
    else:
        lines.extend(
            [
                "### `llms.txt`",
                "",
                _fence_block(res.fix_pack.llms_txt, "markdown"),
                "",
                "### `robots.txt`",
                "",
                _fence_block(res.fix_pack.robots_txt_patch, "text"),
                "",
                "### `schema.jsonld.html`",
                "",
                _fence_block(res.fix_pack.json_ld_html, "html"),
                "",
            ]
        )
    lines.extend(["## Next Steps", ""])

    if b["cta_url"]:
        lines.append(
            f"- [{_safe_md_label(b['cta_text'])}]({_safe_md_url(b['cta_url'])})"
        )
    else:
        safe_cta = (
            _escape_md_html(_clean_inline(b["cta_text"]))
            .replace("[", "\\[")
            .replace("]", "\\]")
        )
        lines.append(f"- {safe_cta}")

    if b["contact_email"]:
        lines.append(f"- Contact: {_escape_md_html(_clean_inline(b['contact_email']))}")
    if b["footer_note"]:
        lines.append("")
        lines.append(f"_{_escape_md_html(_clean_inline(b['footer_note']))}_")

    lines.append("")
    return "\n".join(lines)
