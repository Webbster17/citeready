from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Dict, List, Optional, Tuple

from citeready.models import AuditResult, CheckItem
from citeready.reports.security import (
    esc,
    normalize_audit,
    normalize_brand_profile,
    sanitize_safe_url,
)

_PILLAR_META: Tuple[Tuple[str, str, str], ...] = (
    ("geo", "AI-Search (GEO/AEO)", "35%"),
    ("seo", "Technical SEO & Crawl", "25%"),
    ("conversion", "Conversion & Trust", "25%"),
    ("wcag", "WCAG 2.1 Triage", "15%"),
)


def _grade_class(grade: str) -> str:
    g = (grade or "F").strip().upper()
    if g in ("A", "B"):
        return "grade-good"
    if g == "C":
        return "grade-warn"
    return "grade-bad"


def _status_badge(status: str) -> str:
    s = (status or "fail").strip().lower()
    if s == "pass":
        return '<span class="badge badge-pass">PASS</span>'
    if s == "warn":
        return '<span class="badge badge-warn">WARN</span>'
    return '<span class="badge badge-fail">FAIL</span>'


def render_html_report(
    audit: Any, brand: Optional[Mapping[str, Any]] = None
) -> str:
    """Render a self-contained, print-PDF ready, XSS-safe white-label HTML5 audit report."""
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
    site_title_html = f"<div>Page Title: {esc(site_title)}</div>\n        " if site_title else ""

    display_url = res.final_url or res.url
    safe_link_url = sanitize_safe_url(display_url, allow_relative=False)

    logo_html = ""
    if b["logo_url"]:
        logo_html = (
            f'<img class="brand-logo" src="{esc(b["logo_url"])}" '
            f'alt="{esc(b["agency_name"])} logo">'
        )

    if safe_link_url:
        target_html = (
            f'<a class="target-link" href="{esc(safe_link_url)}" '
            f'rel="noopener noreferrer">{esc(display_url)}</a>'
        )
    else:
        target_html = f'<span class="target-link">{esc(display_url)}</span>'

    pillar_cards_html: List[str] = []
    checks_by_pillar: Dict[str, List[CheckItem]] = {
        key: [] for key, _, _ in _PILLAR_META
    }
    for chk in res.checks:
        checks_by_pillar.setdefault(chk.pillar, []).append(chk)

    for key, label, weight_lbl in _PILLAR_META:
        p_score = int(res.pillar_scores.get(key, 0))
        pillar_cards_html.append(
            f"""
            <div class="pillar-card">
              <div class="pillar-head">
                <span class="pillar-name">{esc(label)}</span>
                <span class="pillar-weight">{esc(weight_lbl)}</span>
              </div>
              <div class="pillar-score">{p_score}<span>/100</span></div>
              <div class="bar-track"><div class="bar-fill" style="width: {max(0, min(100, p_score))}%"></div></div>
            </div>
            """.strip()
        )

    defects_html: str
    if res.top_defects:
        items = "\n".join(f"<li>{esc(d)}</li>" for d in res.top_defects)
        defects_html = f'<ol class="defect-list">{items}</ol>'
    else:
        defects_html = '<p class="muted">No critical priority defects detected.</p>'

    pillar_sections_html: List[str] = []
    for key, label, weight_lbl in _PILLAR_META:
        p_checks = checks_by_pillar.get(key, [])
        if not p_checks:
            continue
        rows: List[str] = []
        for chk in p_checks:
            rows.append(
                f"""
                <div class="check-item">
                  <div class="check-top">
                    <div class="check-title">{esc(chk.title)}</div>
                    <div class="check-meta">{_status_badge(chk.status)} <span class="check-score">{int(chk.score)}/100</span></div>
                  </div>
                  <div class="check-detail"><strong>Evidence:</strong> {esc(chk.evidence)}</div>
                  <div class="check-detail"><strong>Recommendation:</strong> {esc(chk.recommendation)}</div>
                </div>
                """.strip()
            )
        pillar_sections_html.append(
            f"""
            <section class="card pillar-section">
              <h3>{esc(label)} <span class="pillar-weight-pill">Weight {esc(weight_lbl)}</span></h3>
              <div class="checks-stack">
                {''.join(rows)}
              </div>
            </section>
            """.strip()
        )

    if b["cta_url"]:
        cta_action_html = (
            f'<a class="cta-btn" href="{esc(b["cta_url"])}" '
            f'rel="noopener noreferrer">{esc(b["cta_text"])}</a>'
        )
    else:
        cta_action_html = f'<span class="cta-pill">{esc(b["cta_text"])}</span>'

    if fix_pack_locked:
        fix_pack_html = (
            '      <p class="muted">'
            "Fix-Pack artifacts are locked. Purchase an audit or subscription and "
            "download via <code>/fixpack.zip</code> to unlock."
            "</p>"
        )
    else:
        fix_pack_html = f"""      <div class="fixpack-head"><h3>1. <code>llms.txt</code></h3><button type="button" class="copy-fixpack-btn no-print" data-target="fp-llms">Copy</button></div>
      <pre><code id="fp-llms">{esc(res.fix_pack.llms_txt)}</code></pre>
      <div class="fixpack-head"><h3>2. <code>robots.txt</code> AI Crawler Patch</h3><button type="button" class="copy-fixpack-btn no-print" data-target="fp-robots">Copy</button></div>
      <pre><code id="fp-robots">{esc(res.fix_pack.robots_txt_patch)}</code></pre>
      <div class="fixpack-head"><h3>3. <code>schema.jsonld.html</code></h3><button type="button" class="copy-fixpack-btn no-print" data-target="fp-jsonld">Copy</button></div>
      <pre><code id="fp-jsonld">{esc(res.fix_pack.json_ld_html)}</code></pre>"""

    contact_html = (
        f'<div class="contact-line">Contact: {esc(b["contact_email"])}</div>'
        if b["contact_email"]
        else ""
    )

    mode_label = (
        "Gemini AI Synthesis" if res.summary_mode == "gemini" else "Deterministic Analysis"
    )

    copy_css_html = ""
    copy_script_html = ""
    if not fix_pack_locked:
        copy_css_html = """    .fixpack-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      margin-top: 12px;
    }
    .fixpack-head h3 {
      margin: 0;
    }
    .copy-fixpack-btn {
      background: #f1f5f9;
      color: #0f172a;
      border: 1px solid #cbd5e1;
      border-radius: 6px;
      padding: 4px 12px;
      font-size: 12px;
      font-weight: 600;
      cursor: pointer;
    }
    .copy-fixpack-btn:hover {
      background: #e2e8f0;
    }"""
        copy_script_html = """  <script>
    (function () {
      document.querySelectorAll(".copy-fixpack-btn").forEach(function (btn) {
        btn.addEventListener("click", function () {
          var id = btn.getAttribute("data-target") || "";
          var el = id ? document.getElementById(id) : null;
          if (!el) return;
          var txt = el.textContent || "";
          if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(txt).then(function () {
              btn.textContent = "Copied!";
              setTimeout(function () { btn.textContent = "Copy"; }, 1800);
            }).catch(function () {});
          }
        });
      });
    })();
  </script>"""

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{esc(b["agency_name"])} — Audit Report ({esc(display_url)})</title>
  <style>
    :root {{
      --brand-primary: {b["primary_color"]};
      --brand-accent: {b["accent_color"]};
      --bg: #f8fafc;
      --surface: #ffffff;
      --text: #0f172a;
      --muted: #475569;
      --border: #e2e8f0;
    }}
    * {{
      box-sizing: border-box;
    }}
    body {{
      margin: 0;
      padding: 24px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.55;
    }}
    .container {{
      max-width: 980px;
      margin: 0 auto;
    }}
    .header {{
      background: var(--brand-primary);
      color: #ffffff;
      border-radius: 12px;
      padding: 24px 28px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 20px;
      flex-wrap: wrap;
      margin-bottom: 20px;
    }}
    .brand-block {{
      display: flex;
      align-items: center;
      gap: 14px;
    }}
    .brand-logo {{
      max-height: 44px;
      max-width: 160px;
      object-fit: contain;
      background: #ffffff;
      border-radius: 6px;
      padding: 4px;
    }}
    .agency-name {{
      font-size: 22px;
      font-weight: 700;
      letter-spacing: -0.01em;
    }}
    .report-subtitle {{
      font-size: 13px;
      opacity: 0.85;
      margin-top: 2px;
    }}
    .header-meta {{
      text-align: right;
      font-size: 13px;
      opacity: 0.92;
    }}
    .target-link {{
      color: #ffffff;
      font-weight: 600;
      word-break: break-all;
    }}
    .print-btn {{
      margin-top: 8px;
      background: var(--brand-accent);
      color: #ffffff;
      border: 0;
      border-radius: 6px;
      padding: 7px 14px;
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
    }}
    .card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 20px 24px;
      margin-bottom: 18px;
    }}
    .hero-grid {{
      display: grid;
      grid-template-columns: 220px 1fr;
      gap: 20px;
      align-items: center;
    }}
    .score-box {{
      text-align: center;
      padding: 16px;
      border-radius: 10px;
      background: #f1f5f9;
      border: 1px solid var(--border);
    }}
    .score-num {{
      font-size: 46px;
      font-weight: 800;
      color: var(--brand-primary);
      line-height: 1.05;
    }}
    .score-denom {{
      font-size: 16px;
      color: var(--muted);
      font-weight: 600;
    }}
    .grade-pill {{
      display: inline-block;
      margin-top: 8px;
      padding: 4px 12px;
      border-radius: 999px;
      font-weight: 700;
      font-size: 14px;
    }}
    .grade-good {{ background: #dcfce7; color: #166534; }}
    .grade-warn {{ background: #fef3c7; color: #92400e; }}
    .grade-bad {{ background: #fee2e2; color: #991b1b; }}
    .pillar-grid {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 12px;
    }}
    .pillar-card {{
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 12px 14px;
      background: #ffffff;
    }}
    .pillar-head {{
      display: flex;
      justify-content: space-between;
      font-size: 13px;
      font-weight: 600;
      color: var(--muted);
    }}
    .pillar-score {{
      font-size: 24px;
      font-weight: 700;
      margin: 4px 0 8px;
      color: var(--text);
    }}
    .pillar-score span {{
      font-size: 13px;
      color: var(--muted);
      font-weight: 500;
    }}
    .bar-track {{
      height: 7px;
      background: #e2e8f0;
      border-radius: 999px;
      overflow: hidden;
    }}
    .bar-fill {{
      height: 100%;
      background: var(--brand-accent);
    }}
    .disclaimer-box {{
      background: #fffbeb;
      border: 1px solid #fcd34d;
      border-left: 5px solid #d97706;
      border-radius: 10px;
      padding: 14px 18px;
      margin-bottom: 18px;
      font-size: 13.5px;
      color: #78350f;
    }}
    .section-head {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      margin-bottom: 10px;
    }}
    h2, h3 {{
      margin: 0 0 10px;
      color: var(--brand-primary);
    }}
    .mode-badge {{
      font-size: 12px;
      font-weight: 600;
      padding: 3px 10px;
      border-radius: 999px;
      background: #eff6ff;
      color: var(--brand-accent);
      border: 1px solid #bfdbfe;
    }}
    .executive-summary {{
      white-space: pre-wrap;
      font-size: 14.5px;
      color: #1e293b;
    }}
    .defect-list {{
      margin: 0;
      padding-left: 20px;
    }}
    .defect-list li {{
      margin-bottom: 6px;
    }}
    .checks-stack {{
      display: flex;
      flex-direction: column;
      gap: 10px;
    }}
    .check-item {{
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 12px 14px;
      background: #f8fafc;
    }}
    .check-top {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
      margin-bottom: 6px;
    }}
    .check-title {{
      font-weight: 600;
      font-size: 14.5px;
    }}
    .check-meta {{
      display: flex;
      align-items: center;
      gap: 8px;
      white-space: nowrap;
    }}
    .badge {{
      display: inline-block;
      padding: 2px 8px;
      border-radius: 6px;
      font-size: 11px;
      font-weight: 700;
      letter-spacing: 0.03em;
    }}
    .badge-pass {{ background: #dcfce7; color: #166534; }}
    .badge-warn {{ background: #fef3c7; color: #92400e; }}
    .badge-fail {{ background: #fee2e2; color: #991b1b; }}
    .check-score {{
      font-size: 12.5px;
      font-weight: 600;
      color: var(--muted);
    }}
    .check-detail {{
      font-size: 13px;
      color: #334155;
      margin-top: 3px;
      word-break: break-word;
    }}
    .pillar-weight-pill {{
      font-size: 12px;
      font-weight: 500;
      color: var(--muted);
    }}
    pre {{
      background: #0f172a;
      color: #e2e8f0;
      padding: 14px;
      border-radius: 8px;
      overflow-x: auto;
      font-size: 12.5px;
      line-height: 1.45;
      white-space: pre-wrap;
      word-break: break-word;
    }}
{copy_css_html}
    .cta-box {{
      background: var(--brand-primary);
      color: #ffffff;
      border-radius: 12px;
      padding: 22px 26px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 16px;
      flex-wrap: wrap;
      margin-top: 18px;
    }}
    .cta-btn {{
      display: inline-block;
      background: var(--brand-accent);
      color: #ffffff;
      text-decoration: none;
      padding: 11px 18px;
      border-radius: 8px;
      font-weight: 700;
      font-size: 14px;
    }}
    .cta-pill {{
      display: inline-block;
      background: var(--brand-accent);
      color: #ffffff;
      padding: 10px 16px;
      border-radius: 8px;
      font-weight: 700;
      font-size: 14px;
    }}
    .contact-line {{
      font-size: 13px;
      opacity: 0.9;
      margin-top: 4px;
    }}
    .footer-note {{
      margin-top: 14px;
      font-size: 12.5px;
      color: var(--muted);
      text-align: center;
    }}
    .muted {{
      color: var(--muted);
    }}
    @media (max-width: 720px) {{
      .hero-grid, .pillar-grid {{
        grid-template-columns: 1fr;
      }}
      .header-meta {{
        text-align: left;
      }}
    }}
    @media print {{
      @page {{
        margin: 14mm;
        size: letter;
      }}
      * {{
        -webkit-print-color-adjust: exact;
        print-color-adjust: exact;
      }}
      body {{
        background: #ffffff;
        padding: 0;
      }}
      .no-print {{
        display: none !important;
      }}
      .card, .pillar-card, .check-item, .disclaimer-box, .cta-box {{
        break-inside: avoid;
        page-break-inside: avoid;
      }}
    }}
  </style>
</head>
<body>
  <div class="container">
    <header class="header">
      <div class="brand-block">
        {logo_html}
        <div>
          <div class="agency-name">{esc(b["agency_name"])}</div>
          <div class="report-subtitle">AI-Search (GEO/AEO), Technical SEO, Conversion &amp; WCAG Triage Audit</div>
        </div>
      </div>
      <div class="header-meta">
        <div>Target: {target_html}</div>
        {site_title_html}<div>Audit ID: {esc(res.audit_id)} &middot; HTTP {res.http_status} &middot; {res.ttfb_ms} ms</div>
        <div>Generated: {esc(res.created_at)}</div>
        <button type="button" class="print-btn no-print" onclick="window.print()">Print / Save PDF</button>
      </div>
    </header>

    <section class="card">
      <div class="hero-grid">
        <div class="score-box">
          <div class="score-num">{res.overall_score}<span class="score-denom">/100</span></div>
          <div class="grade-pill {_grade_class(res.grade)}">Grade {esc(res.grade)}</div>
        </div>
        <div class="pillar-grid">
          {''.join(pillar_cards_html)}
        </div>
      </div>
    </section>

    <aside class="disclaimer-box" role="note">
      <strong>Accessibility Triage Scope:</strong> {esc(res.disclaimer)}
    </aside>

    <section class="card">
      <div class="section-head">
        <h2>Executive Summary</h2>
        <span class="mode-badge">{esc(mode_label)} ({esc(res.summary_mode)})</span>
      </div>
      <div class="executive-summary">{esc(res.executive_summary)}</div>
    </section>

    <section class="card">
      <h2>Top Priority Defects</h2>
      {defects_html}
    </section>

    {''.join(pillar_sections_html)}

    <section class="card">
      <h2>Generated Fix-Pack Artifacts</h2>
{fix_pack_html}
    </section>

    <footer class="cta-box">
      <div>
        <div class="agency-name">{esc(b["agency_name"])}</div>
        {contact_html}
      </div>
      <div>
        {cta_action_html}
      </div>
    </footer>
    <div class="footer-note">
      {esc(b["footer_note"])}<br>
      {esc(res.disclaimer)}
    </div>
  </div>
{copy_script_html}
</body>
</html>
"""
