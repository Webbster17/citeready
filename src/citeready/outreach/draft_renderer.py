from __future__ import annotations

import html
import re
from email.message import EmailMessage
from typing import Any, Dict, Sequence

from citeready.models import WCAG_TRIAGE_DISCLAIMER, AuditResult
from citeready.outreach.csv_loader import ProspectRow
from citeready.outreach.ranker import VerifiedDefect

_PILLAR_LABELS = {
    "geo": "AI-Search (GEO/AEO)",
    "seo": "Technical SEO",
    "conversion": "Conversion & Trust",
    "wcag": "WCAG 2.1 Triage",
}


def sanitize_header_value(value: str) -> str:
    """Strip CR/LF control sequences to prevent email header injection."""
    cleaned = re.sub(r"[\r\n\x00]+", " ", str(value or "")).strip()
    return re.sub(r"\s{2,}", " ", cleaned)


def build_subject(
    company: str,
    audit: AuditResult,
    defects: Sequence[VerifiedDefect],
) -> str:
    safe_company = sanitize_header_value(company) or "Your Website"
    real_defects = [d for d in defects if not d.is_optimization]
    if real_defects:
        top_issue = sanitize_header_value(real_defects[0].title)
        subject = (
            f"{safe_company}: {audit.overall_score}/100 AI-Search & WCAG Triage Audit "
            f"({top_issue})"
        )
    else:
        subject = (
            f"{safe_company}: {audit.overall_score}/100 AI-Search & Conversion Readiness Notes"
        )
    return sanitize_header_value(subject)[:140]


def render_markdown_draft(
    prospect: ProspectRow,
    audit: AuditResult,
    defects: Sequence[VerifiedDefect],
    opportunity_score: int,
) -> str:
    target_url = audit.final_url or audit.url
    greeting_name = prospect.contact_name.strip() or f"{prospect.company} team"
    ps = audit.pillar_scores
    real_defects = [d for d in defects if not d.is_optimization]

    lines = [
        f"Hi {greeting_name},",
        "",
        (
            f"I ran a deterministic CiteReady technical readiness scan on **{prospect.company}** "
            f"({target_url}). Your homepage scored **{audit.overall_score}/100 (Grade {audit.grade})** "
            f"(outreach opportunity score: **{opportunity_score}/100**)."
        ),
        "",
        "### Measured Pillar Breakdown",
        f"- **AI-Search (GEO/AEO, 35%)**: {ps.get('geo', 0)}/100",
        f"- **Technical SEO & Crawl (25%)**: {ps.get('seo', 0)}/100",
        f"- **Conversion & Trust (25%)**: {ps.get('conversion', 0)}/100",
        f"- **Automated WCAG 2.1 Triage (15%)**: {ps.get('wcag', 0)}/100",
        "",
    ]

    if real_defects:
        lines.append("### Verified Findings From Your Live Scan")
    else:
        lines.append("### Verified Metrics & Optimization Opportunities")

    for idx, defect in enumerate(defects, start=1):
        pillar_label = _PILLAR_LABELS.get(defect.pillar, defect.pillar.upper())
        tag = "Optimization opportunity" if defect.is_optimization else defect.status.upper()
        lines.extend(
            [
                f"- **{idx}. [{pillar_label} | {tag} | {defect.score}/100] {defect.title}**",
                f"  - Evidence: {defect.evidence}",
                f"  - Fix: {defect.recommendation}",
            ]
        )

    lines.extend(
        [
            "",
            "### Ready-to-Deploy Fix Pack & Remediation Options",
            (
                "We already generated a tailored Fix Pack (`llms.txt`, AI crawler `robots.txt` patch, "
                "and valid Schema.org JSON-LD) matched to your crawled site metadata:"
            ),
            "- **$149 — Standard Readiness Audit + Fix Pack**: Full 4-pillar technical report (HTML/Markdown) plus your ready-to-upload `llms.txt`, `robots.txt`, and JSON-LD ZIP.",
            "- **$299 — Deep Multi-Page Audit + Custom Pack**: Up to 5 key pages audited, custom Schema/entity pack, and prioritized implementation brief.",
            "",
            "Reply to this email if you would like me to send over your full report and Fix Pack.",
            "",
            "Best regards,",
            "CiteReady Audit Team",
            "",
            f"*Scope Note: {WCAG_TRIAGE_DISCLAIMER}*",
        ]
    )
    return "\n".join(lines) + "\n"


def render_html_draft(
    prospect: ProspectRow,
    audit: AuditResult,
    defects: Sequence[VerifiedDefect],
    opportunity_score: int,
) -> str:
    esc = lambda v: html.escape(str(v), quote=True)
    target_url = audit.final_url or audit.url
    greeting_name = prospect.contact_name.strip() or f"{prospect.company} team"
    ps = audit.pillar_scores
    real_defects = [d for d in defects if not d.is_optimization]
    findings_heading = (
        "Verified Findings From Your Live Scan"
        if real_defects
        else "Verified Metrics &amp; Optimization Opportunities"
    )

    defect_items_html = []
    for idx, defect in enumerate(defects, start=1):
        pillar_label = _PILLAR_LABELS.get(defect.pillar, defect.pillar.upper())
        badge_text = "OPTIMIZATION" if defect.is_optimization else defect.status.upper()
        badge_bg = "#EFF6FF" if defect.is_optimization else (
            "#FEF2F2" if defect.status == "fail" else "#FFFBEB"
        )
        badge_fg = "#1D4ED8" if defect.is_optimization else (
            "#B91C1C" if defect.status == "fail" else "#B45309"
        )
        defect_items_html.append(
            f'<div style="margin:0 0 12px 0;padding:12px 14px;border:1px solid #E2E8F0;border-radius:8px;background-color:#FFFFFF;">'
            f'<div style="font-size:14px;font-weight:700;color:#0F172A;margin-bottom:6px;">'
            f'<span style="display:inline-block;padding:2px 8px;border-radius:4px;font-size:11px;font-weight:700;background-color:{badge_bg};color:{badge_fg};margin-right:6px;">{esc(badge_text)}</span>'
            f'{idx}. {esc(defect.title)} '
            f'<span style="color:#64748B;font-weight:600;">({esc(pillar_label)} &middot; {defect.score}/100)</span>'
            f"</div>"
            f'<div style="font-size:13px;line-height:1.5;color:#334155;margin-bottom:4px;"><strong>Evidence:</strong> {esc(defect.evidence)}</div>'
            f'<div style="font-size:13px;line-height:1.5;color:#0F172A;"><strong>Recommended Fix:</strong> {esc(defect.recommendation)}</div>'
            f"</div>"
        )

    return (
        '<!DOCTYPE html><html lang="en"><body style="margin:0;padding:0;background-color:#F8FAFC;font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#0F172A;">'
        '<div style="max-width:640px;margin:0 auto;padding:24px 16px;">'
        '<div style="background-color:#FFFFFF;border:1px solid #E2E8F0;border-radius:10px;padding:24px;">'
        f'<p style="margin:0 0 14px 0;font-size:15px;line-height:1.55;">Hi {esc(greeting_name)},</p>'
        f'<p style="margin:0 0 18px 0;font-size:15px;line-height:1.55;">'
        f'I ran a deterministic <strong>CiteReady</strong> readiness scan on <strong>{esc(prospect.company)}</strong> '
        f'(<span style="color:#2563EB;">{esc(target_url)}</span>). '
        f'Your homepage scored <strong>{audit.overall_score}/100 (Grade {esc(audit.grade)})</strong> '
        f'(outreach opportunity index: {opportunity_score}/100).</p>'
        '<table role="presentation" style="width:100%;border-collapse:collapse;margin:0 0 20px 0;border:1px solid #CBD5E1;">'
        '<thead><tr>'
        '<th style="text-align:left;padding:8px 10px;border:1px solid #CBD5E1;background-color:#0F172A;color:#FFFFFF;font-size:12px;">Readiness Pillar</th>'
        '<th style="text-align:right;padding:8px 10px;border:1px solid #CBD5E1;background-color:#0F172A;color:#FFFFFF;font-size:12px;">Weight</th>'
        '<th style="text-align:right;padding:8px 10px;border:1px solid #CBD5E1;background-color:#0F172A;color:#FFFFFF;font-size:12px;">Score</th>'
        '</tr></thead><tbody>'
        f'<tr><td style="padding:8px 10px;border:1px solid #CBD5E1;font-size:13px;">AI-Search (GEO/AEO)</td><td style="text-align:right;padding:8px 10px;border:1px solid #CBD5E1;font-size:13px;">35%</td><td style="text-align:right;padding:8px 10px;border:1px solid #CBD5E1;font-size:13px;font-weight:700;">{ps.get("geo", 0)}/100</td></tr>'
        f'<tr><td style="padding:8px 10px;border:1px solid #CBD5E1;font-size:13px;background-color:#F8FAFC;">Technical SEO &amp; Crawl</td><td style="text-align:right;padding:8px 10px;border:1px solid #CBD5E1;font-size:13px;background-color:#F8FAFC;">25%</td><td style="text-align:right;padding:8px 10px;border:1px solid #CBD5E1;font-size:13px;font-weight:700;background-color:#F8FAFC;">{ps.get("seo", 0)}/100</td></tr>'
        f'<tr><td style="padding:8px 10px;border:1px solid #CBD5E1;font-size:13px;">Conversion &amp; Trust</td><td style="text-align:right;padding:8px 10px;border:1px solid #CBD5E1;font-size:13px;">25%</td><td style="text-align:right;padding:8px 10px;border:1px solid #CBD5E1;font-size:13px;font-weight:700;">{ps.get("conversion", 0)}/100</td></tr>'
        f'<tr><td style="padding:8px 10px;border:1px solid #CBD5E1;font-size:13px;background-color:#F8FAFC;">Automated WCAG 2.1 Triage</td><td style="text-align:right;padding:8px 10px;border:1px solid #CBD5E1;font-size:13px;background-color:#F8FAFC;">15%</td><td style="text-align:right;padding:8px 10px;border:1px solid #CBD5E1;font-size:13px;font-weight:700;background-color:#F8FAFC;">{ps.get("wcag", 0)}/100</td></tr>'
        '</tbody></table>'
        f'<h2 style="margin:0 0 12px 0;font-size:16px;color:#0F172A;">{findings_heading}</h2>'
        f'{"".join(defect_items_html)}'
        '<div style="margin:18px 0;padding:14px 16px;border-radius:8px;background-color:#EFF6FF;border:1px solid #BFDBFE;">'
        '<div style="font-size:14px;font-weight:700;color:#1E3A8A;margin-bottom:6px;">Ready-to-Deploy Fix Pack &amp; Remediation Options</div>'
        '<p style="margin:0 0 8px 0;font-size:13px;line-height:1.5;color:#1E293B;">'
        'We already generated a site-specific Fix Pack (<code>llms.txt</code>, AI crawler <code>robots.txt</code> patch, and valid Schema.org JSON-LD):</p>'
        '<ul style="margin:0;padding-left:18px;font-size:13px;line-height:1.55;color:#0F172A;">'
        '<li><strong>$149 &mdash; Standard Readiness Audit + Fix Pack</strong>: Full 4-pillar HTML/Markdown report + deployable Fix Pack ZIP.</li>'
        '<li><strong>$299 &mdash; Deep Multi-Page Audit + Custom Pack</strong>: Up to 5 pages audited, custom entity schema, and prioritized rollout brief.</li>'
        '</ul></div>'
        '<p style="margin:0 0 14px 0;font-size:14px;line-height:1.55;">Reply to this email if you would like me to send over your full report and Fix Pack ZIP.</p>'
        '<p style="margin:0 0 18px 0;font-size:14px;line-height:1.5;">Best regards,<br><strong>CiteReady Audit Team</strong></p>'
        f'<div style="padding-top:12px;border-top:1px solid #E2E8F0;font-size:11px;line-height:1.45;color:#64748B;">'
        f'<strong>Scope Note:</strong> {esc(WCAG_TRIAGE_DISCLAIMER)}</div>'
        '</div></div></body></html>'
    )


def render_eml_draft(
    to_email: str,
    subject: str,
    text_body: str,
    html_body: str,
    *,
    audit_id: str,
    opportunity_score: int,
) -> bytes:
    msg = EmailMessage()
    msg["To"] = sanitize_header_value(to_email)
    msg["From"] = "CiteReady Audit Team <hello@citeready.io>"
    msg["Subject"] = sanitize_header_value(subject)
    msg["X-CiteReady-Draft-Only"] = "true"
    msg["X-CiteReady-Audit-Id"] = sanitize_header_value(audit_id)
    msg["X-CiteReady-Opportunity-Score"] = str(int(opportunity_score))
    msg.set_content(text_body, subtype="plain", charset="utf-8")
    msg.add_alternative(html_body, subtype="html", charset="utf-8")
    return msg.as_bytes()


def render_outreach_drafts(
    prospect: ProspectRow,
    normalized_email: str,
    audit: AuditResult,
    defects: Sequence[VerifiedDefect],
    opportunity_score: int,
) -> Dict[str, Any]:
    subject = build_subject(prospect.company, audit, defects)
    markdown_body = render_markdown_draft(prospect, audit, defects, opportunity_score)
    html_body = render_html_draft(prospect, audit, defects, opportunity_score)
    eml_bytes = render_eml_draft(
        normalized_email,
        subject,
        markdown_body,
        html_body,
        audit_id=audit.audit_id,
        opportunity_score=opportunity_score,
    )
    return {
        "subject": subject,
        "markdown": markdown_body,
        "html": html_body,
        "eml_bytes": eml_bytes,
    }
