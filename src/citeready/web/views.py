from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Dict, Optional

from citeready.billing.plans import list_plans
from citeready.models import WCAG_TRIAGE_DISCLAIMER
from citeready.reports.security import esc, normalize_brand_profile

_COMMON_STYLES = """
:root {
  --bg: #f8fafc;
  --surface: #ffffff;
  --ink: #0f172a;
  --muted: #475569;
  --accent: #2563eb;
  --accent-dark: #1d4ed8;
  --border: #e2e8f0;
  --good-bg: #dcfce7;
  --good-ink: #166534;
  --warn-bg: #fef3c7;
  --warn-ink: #92400e;
  --bad-bg: #fee2e2;
  --bad-ink: #991b1b;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  background: var(--bg);
  color: var(--ink);
  line-height: 1.55;
}
.wrap { max-width: 1100px; margin: 0 auto; padding: 24px 20px 48px; }
.nav {
  background: #0f172a;
  color: #ffffff;
  padding: 14px 22px;
  border-radius: 12px;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  flex-wrap: wrap;
  margin-bottom: 22px;
}
.brand { font-size: 20px; font-weight: 800; letter-spacing: -0.01em; }
.nav-links { display: flex; gap: 14px; align-items: center; flex-wrap: wrap; }
.nav-links a { color: #e2e8f0; text-decoration: none; font-size: 14px; font-weight: 600; }
.nav-links a:hover { color: #ffffff; text-decoration: underline; }
.card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 20px 22px;
  margin-bottom: 18px;
}
.grid-2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }
.grid-3 { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 14px; }
.grid-4 { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }
.btn {
  display: inline-block;
  background: var(--accent);
  color: #ffffff;
  border: 0;
  border-radius: 8px;
  padding: 10px 16px;
  font-size: 14px;
  font-weight: 700;
  cursor: pointer;
  text-decoration: none;
}
.btn:hover { background: var(--accent-dark); }
.btn-secondary { background: #0f172a; }
.btn-secondary:hover { background: #1e293b; }
input[type="text"], input[type="url"], input[type="email"], select {
  width: 100%;
  padding: 10px 12px;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  font-size: 14px;
  background: #ffffff;
  color: var(--ink);
}
label { display: block; font-size: 13px; font-weight: 600; color: var(--muted); margin-bottom: 5px; }
.field { margin-bottom: 12px; }
.disclaimer {
  background: #fffbeb;
  border: 1px solid #fcd34d;
  border-left: 4px solid #d97706;
  border-radius: 8px;
  padding: 12px 14px;
  font-size: 13px;
  color: #78350f;
}
.badge {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 6px;
  font-size: 11px;
  font-weight: 700;
}
.badge-pass { background: var(--good-bg); color: var(--good-ink); }
.badge-warn { background: var(--warn-bg); color: var(--warn-ink); }
.badge-fail { background: var(--bad-bg); color: var(--bad-ink); }
.muted { color: var(--muted); font-size: 13.5px; }
.table { width: 100%; border-collapse: collapse; font-size: 13.5px; }
.table th, .table td { text-align: left; padding: 9px 10px; border-bottom: 1px solid var(--border); word-break: break-word; }
.table th { color: var(--muted); font-weight: 700; font-size: 12px; text-transform: uppercase; }
@media (max-width: 800px) {
  .grid-2, .grid-3, .grid-4 { grid-template-columns: 1fr; }
}
"""


def _safe_script_json(value: Any) -> str:
    """Serialize JSON safely for inline <script> interpolation."""
    return (
        json.dumps(value)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def render_landing_html(config: Any) -> str:
    plans = list_plans()
    plans_json = _safe_script_json(plans)
    stripe_mode = getattr(config, "stripe_mode", "local_simulator")

    plan_cards_html = []
    for p in plans:
        price_str = f"${p['unit_amount'] // 100}"
        if p.get("interval"):
            price_str = f"{price_str}/{p['interval']}"
        plan_cards_html.append(
            f"""
            <div class="card" style="margin-bottom:0; display:flex; flex-direction:column; justify-content:space-between;">
              <div>
                <div style="font-size:13px;font-weight:700;color:#2563eb;text-transform:uppercase;">{esc(p['mode'])}</div>
                <h3 style="margin:6px 0 4px;">{esc(p['name'])}</h3>
                <div style="font-size:28px;font-weight:800;margin:6px 0 10px;">{esc(price_str)}</div>
                <p class="muted" style="margin-top:0;">{esc(p['description'])}</p>
              </div>
              <button type="button" class="btn checkout-plan-btn" data-plan-id="{esc(p['id'])}">Select {esc(price_str)}</button>
            </div>
            """.strip()
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>CiteReady — AI-Search (GEO/AEO), Conversion &amp; WCAG Readiness Audit</title>
  <style>{_COMMON_STYLES}</style>
</head>
<body>
  <div class="wrap">
    <nav class="nav">
      <div class="brand">CiteReady</div>
      <div class="nav-links">
        <a href="/">Landing</a>
        <a href="/app">Agency Dashboard</a>
        <a href="/widget">Embed Widget</a>
        <span class="badge badge-pass" id="health-mode-badge">Mode: {esc(stripe_mode)}</span>
      </div>
    </nav>

    <section class="card" style="background:linear-gradient(135deg,#0f172a,#1e293b);color:#ffffff;">
      <h1 style="margin:0 0 10px;font-size:32px;line-height:1.2;">Turn AI-Search Blind Spots &amp; Accessibility Risks Into Paid Fix-Pack Revenue</h1>
      <p style="margin:0 0 18px;color:#cbd5e1;max-width:780px;">
        CiteReady audits any business website across <strong>AI-Search (GEO/AEO 35%)</strong>,
        <strong>Technical SEO (25%)</strong>, <strong>Conversion &amp; Ad-Spend Signals (25%)</strong>,
        and <strong>Automated WCAG 2.1 Triage (15%)</strong>, then generates a ready-to-deploy Fix Pack
        (<code>llms.txt</code>, AI crawler <code>robots.txt</code> patch, and Schema.org JSON-LD).
      </p>
      <div class="grid-4">
        <div style="background:rgba(255,255,255,0.08);padding:12px;border-radius:8px;">
          <div style="font-size:22px;font-weight:800;">$6,850/mo</div>
          <div style="font-size:12.5px;color:#cbd5e1;">Median GEO/AEO agency retainer (+45% vs. SEO)</div>
        </div>
        <div style="background:rgba(255,255,255,0.08);padding:12px;border-radius:8px;">
          <div style="font-size:22px;font-weight:800;">-58% CTR</div>
          <div style="font-size:12.5px;color:#cbd5e1;">#1 organic click loss when AI Overviews appear</div>
        </div>
        <div style="background:rgba(255,255,255,0.08);padding:12px;border-radius:8px;">
          <div style="font-size:22px;font-weight:800;">3,117+</div>
          <div style="font-size:12.5px;color:#cbd5e1;">2025 federal ADA web suits (+27% YoY); 90%–97% EAA fail rate</div>
        </div>
        <div style="background:rgba(255,255,255,0.08);padding:12px;border-radius:8px;">
          <div style="font-size:22px;font-weight:800;">6%–15%</div>
          <div style="font-size:12.5px;color:#cbd5e1;">Cold-audit reply rate citing real site defects</div>
        </div>
      </div>
    </section>

    <section class="card" id="preview-section">
      <h2 style="margin-top:0;">Free 3-Check Instant Readiness Preview</h2>
      <p class="muted">Run a live check of AI crawler access (<code>robots.txt</code>), <code>/llms.txt</code> readiness, and WCAG image alt coverage.</p>
      <form id="preview-form" style="display:flex;gap:10px;flex-wrap:wrap;align-items:flex-end;">
        <div style="flex:1 1 320px;">
          <label for="preview-url">Website URL</label>
          <input id="preview-url" name="url" type="url" placeholder="https://example.com" required>
        </div>
        <button type="submit" class="btn">Run Free 3-Check Preview</button>
      </form>
      <div id="preview-status" class="muted" style="margin-top:10px;"></div>
      <div id="preview-results" style="margin-top:14px;"></div>
    </section>

    <section class="card">
      <h2 style="margin-top:0;">Grounded Direct-Cash &amp; Agency SaaS Pricing</h2>
      <div class="field" style="max-width:420px;">
        <label for="checkout-email">Customer Email for Checkout &amp; Fix-Pack Delivery</label>
        <input id="checkout-email" type="email" placeholder="founder@company.com" value="">
      </div>
      <div class="grid-3" id="pricing-grid">
        {''.join(plan_cards_html)}
      </div>
      <div id="checkout-status" style="margin-top:14px;"></div>
    </section>

    <div class="disclaimer">
      <strong>Accessibility Triage Scope:</strong> {esc(WCAG_TRIAGE_DISCLAIMER)}
    </div>
  </div>

  <script>
  (function () {{
    const PLANS = {plans_json};
    const previewForm = document.getElementById("preview-form");
    const previewUrl = document.getElementById("preview-url");
    const previewStatus = document.getElementById("preview-status");
    const previewResults = document.getElementById("preview-results");
    const checkoutEmail = document.getElementById("checkout-email");
    const checkoutStatus = document.getElementById("checkout-status");

    function clearNode(node) {{
      while (node.firstChild) {{ node.removeChild(node.firstChild); }}
    }}

    function safeScore(val) {{
      const n = Number(val);
      return Number.isFinite(n) ? String(Math.round(n)) : "0";
    }}

    function badgeClass(status) {{
      if (status === "pass") return "badge badge-pass";
      if (status === "warn") return "badge badge-warn";
      return "badge badge-fail";
    }}

    previewForm.addEventListener("submit", async function (ev) {{
      ev.preventDefault();
      clearNode(previewResults);
      previewStatus.textContent = "Running 3-check readiness preview...";
      try {{
        const resp = await fetch("/api/preview-scan", {{
          method: "POST",
          headers: {{ "Content-Type": "application/json" }},
          body: JSON.stringify({{ url: previewUrl.value.trim() }})
        }});
        const data = await resp.json();
        if (!resp.ok) {{
          previewStatus.textContent = data.error || "Preview scan failed.";
          return;
        }}
        previewStatus.textContent = "Preview complete for " + (data.final_url || data.url || "");
        const summary = document.createElement("div");
        summary.style.marginBottom = "10px";
        summary.style.fontWeight = "700";
        summary.textContent = "Overall Score: " + safeScore(data.overall_score) + "/100 (Grade " + (data.grade || "F") + ")";
        previewResults.appendChild(summary);

        const checks = Array.isArray(data.checks) ? data.checks : [];
        checks.forEach(function (chk) {{
          const row = document.createElement("div");
          row.className = "card";
          row.style.marginBottom = "8px";
          row.style.padding = "12px";

          const head = document.createElement("div");
          head.style.display = "flex";
          head.style.justifyContent = "space-between";
          head.style.gap = "8px";

          const title = document.createElement("strong");
          title.textContent = String(chk.title || chk.id || "Check");
          const badge = document.createElement("span");
          badge.className = badgeClass(chk.status);
          badge.textContent = String(chk.status || "fail").toUpperCase() + " (" + safeScore(chk.score) + "/100)";
          head.appendChild(title);
          head.appendChild(badge);

          const evLine = document.createElement("div");
          evLine.className = "muted";
          evLine.style.marginTop = "4px";
          evLine.textContent = String(chk.evidence || "");

          row.appendChild(head);
          row.appendChild(evLine);
          previewResults.appendChild(row);
        }});
      }} catch (err) {{
        previewStatus.textContent = "Network error running preview scan.";
      }}
    }});

    document.querySelectorAll(".checkout-plan-btn").forEach(function (btn) {{
      btn.addEventListener("click", async function () {{
        const planId = btn.getAttribute("data-plan-id");
        const email = checkoutEmail.value.trim();
        clearNode(checkoutStatus);
        if (!email) {{
          checkoutStatus.textContent = "Please enter your customer email before starting checkout.";
          return;
        }}
        checkoutStatus.textContent = "Creating checkout session for " + planId + "...";
        try {{
          const resp = await fetch("/api/checkout/sessions", {{
            method: "POST",
            headers: {{ "Content-Type": "application/json" }},
            body: JSON.stringify({{ plan_id: planId, email: email }})
          }});
          const data = await resp.json();
          clearNode(checkoutStatus);
          if (!resp.ok) {{
            checkoutStatus.textContent = data.error || "Checkout session creation failed.";
            return;
          }}
          const msg = document.createElement("div");
          msg.textContent = "Session created (" + data.mode + "): " + data.session_id;
          checkoutStatus.appendChild(msg);

          if (data.mode === "local_simulator") {{
            const simBtn = document.createElement("button");
            simBtn.type = "button";
            simBtn.className = "btn btn-secondary";
            simBtn.style.marginTop = "8px";
            simBtn.textContent = "Simulate Payment Completion (Local Test Mode)";
            simBtn.addEventListener("click", async function () {{
              try {{
                const simResp = await fetch("/api/checkout/simulate-complete", {{
                  method: "POST",
                  headers: {{ "Content-Type": "application/json" }},
                  body: JSON.stringify({{ session_id: data.session_id }})
                }});
                const simData = await simResp.json();
                const done = document.createElement("div");
                done.style.marginTop = "8px";
                done.textContent = simResp.ok
                  ? "Entitlement unlocked! Go to /app to download your Fix Pack."
                  : (simData.error || "Simulator error");
                checkoutStatus.appendChild(done);
              }} catch (_) {{
                const done = document.createElement("div");
                done.style.marginTop = "8px";
                done.textContent = "Network error simulating payment completion.";
                checkoutStatus.appendChild(done);
              }}
            }});
            checkoutStatus.appendChild(simBtn);
          }} else if (data.checkout_url && /^https?:\\/\\//i.test(data.checkout_url)) {{
            const link = document.createElement("a");
            link.href = data.checkout_url;
            link.className = "btn";
            link.style.marginTop = "8px";
            link.textContent = "Proceed to Stripe Checkout";
            checkoutStatus.appendChild(link);
          }}
        }} catch (err) {{
          checkoutStatus.textContent = "Error creating checkout session.";
        }}
      }});
    }});

    document.addEventListener("DOMContentLoaded", async function () {{
      try {{
        const resp = await fetch("/api/health");
        if (resp.ok) {{
          const data = await resp.json();
          const badge = document.getElementById("health-mode-badge");
          if (badge) {{
            badge.textContent = "Mode: " + String(data.stripe_mode || "local_simulator") + " | AI: " + String(data.ai_mode || "deterministic");
          }}
        }}
      }} catch (_) {{}}
    }});
  }})();
  </script>
</body>
</html>
"""


def render_dashboard_html(config: Any) -> str:
    plans = list_plans()
    plan_options = "".join(
        f'<option value="{esc(p["id"])}">{esc(p["name"])} (${p["unit_amount"] // 100})</option>'
        for p in plans
    )
    stripe_mode = getattr(config, "stripe_mode", "local_simulator")

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>CiteReady Agency Dashboard</title>
  <style>{_COMMON_STYLES}</style>
</head>
<body>
  <div class="wrap">
    <nav class="nav">
      <div class="brand">CiteReady &mdash; <span id="brand-display-name">CiteReady</span></div>
      <div class="nav-links">
        <a href="/">Landing</a>
        <a href="/app">Agency Dashboard</a>
        <a href="/widget">Embed Widget</a>
        <span class="badge badge-pass" id="dashboard-mode-badge">{esc(stripe_mode)}</span>
      </div>
    </nav>

    <div class="grid-2">
      <section class="card">
        <h2 style="margin-top:0;">Run Full Client Audit</h2>
        <form id="audit-form">
          <div class="field">
            <label for="audit-url">Target Website URL</label>
            <input id="audit-url" name="url" type="url" placeholder="https://client-site.com" required>
          </div>
          <div class="field">
            <label for="audit-email">Customer Email (for entitlement &amp; Fix Pack)</label>
            <input id="audit-email" name="email" type="email" placeholder="client@company.com">
          </div>
          <div class="field">
            <label style="display:flex;align-items:center;gap:8px;cursor:pointer;">
              <input id="audit-deep" name="deep" type="checkbox" style="width:auto;">
              <span>Deep Multi-Page Crawl (up to 5 pages)</span>
            </label>
          </div>
          <button type="submit" class="btn">Run Audit &amp; Generate Fix Pack</button>
        </form>
        <div id="audit-status" class="muted" style="margin-top:10px;"></div>
        <div id="audit-output" style="margin-top:12px;"></div>
      </section>

      <section class="card">
        <h2 style="margin-top:0;">White-Label Brand Profile</h2>
        <form id="brand-form">
          <div class="field">
            <label for="brand-agency-name">Agency Name</label>
            <input id="brand-agency-name" name="agency_name" type="text" value="CiteReady">
          </div>
          <div class="grid-2">
            <div class="field">
              <label for="brand-primary-color">Primary Hex Color</label>
              <input id="brand-primary-color" name="primary_color" type="text" value="#0F172A">
            </div>
            <div class="field">
              <label for="brand-accent-color">Accent Hex Color</label>
              <input id="brand-accent-color" name="accent_color" type="text" value="#2563EB">
            </div>
          </div>
          <div class="field">
            <label for="brand-logo-url">Logo URL (http/https or /relative)</label>
            <input id="brand-logo-url" name="logo_url" type="text" value="">
          </div>
          <div class="grid-2">
            <div class="field">
              <label for="brand-cta-text">Report CTA Text</label>
              <input id="brand-cta-text" name="cta_text" type="text" value="">
            </div>
            <div class="field">
              <label for="brand-cta-url">Report CTA URL</label>
              <input id="brand-cta-url" name="cta_url" type="text" value="">
            </div>
          </div>
          <button type="submit" class="btn">Save Brand Profile</button>
        </form>
        <div id="brand-status" class="muted" style="margin-top:10px;"></div>
      </section>
    </div>

    <section class="card">
      <h2 style="margin-top:0;">Recent Audits &amp; White-Label Exports</h2>
      <div id="audits-list" class="muted">Loading audits...</div>
    </section>

    <section class="card">
      <h2 style="margin-top:0;">Captured Widget Leads</h2>
      <table class="table">
        <thead>
          <tr><th>Email</th><th>Website</th><th>Score</th><th>Grade</th><th>Source</th></tr>
        </thead>
        <tbody id="leads-tbody"></tbody>
      </table>
      <div id="leads-empty" class="muted" style="margin-top:8px;"></div>
    </section>

    <section class="card">
      <h2 style="margin-top:0;">Billing, Checkout &amp; Entitlements</h2>
      <div class="grid-2">
        <form id="billing-checkout-form">
          <div class="field">
            <label for="billing-plan">Plan</label>
            <select id="billing-plan" name="plan_id">{plan_options}</select>
          </div>
          <div class="field">
            <label for="billing-email">Customer Email</label>
            <input id="billing-email" name="email" type="email" placeholder="buyer@agency.com" required>
          </div>
          <button type="submit" class="btn">Create Checkout Session</button>
          <div id="billing-checkout-result" class="muted" style="margin-top:10px;"></div>
        </form>
        <div>
          <form id="entitlement-check-form">
            <div class="field">
              <label for="entitlement-email">Verify Customer Entitlements</label>
              <input id="entitlement-email" type="email" placeholder="buyer@agency.com" required>
            </div>
            <button type="submit" class="btn btn-secondary">Check Entitlements</button>
          </form>
          <div id="entitlement-result" class="muted" style="margin-top:10px;"></div>
        </div>
      </div>
    </section>

    <div class="disclaimer">
      <strong>Accessibility Triage Scope:</strong> {esc(WCAG_TRIAGE_DISCLAIMER)}
    </div>
  </div>

  <script>
  (function () {{
    function setInputValue(el, val) {{
      if (!el) return;
      const safe = val == null ? "" : String(val);
      el.value = safe;
      el.setAttribute("value", safe);
    }}

    function clearNode(node) {{
      while (node && node.firstChild) {{ node.removeChild(node.firstChild); }}
    }}

    function safeNum(val) {{
      const n = Number(val);
      return Number.isFinite(n) ? String(Math.round(n)) : "0";
    }}

    function applyBrandToDom(brand) {{
      if (!brand) return;
      const display = document.getElementById("brand-display-name");
      if (display) {{
        display.textContent = String(brand.agency_name || "CiteReady");
      }}
      setInputValue(document.getElementById("brand-agency-name"), brand.agency_name || "");
      setInputValue(document.getElementById("brand-primary-color"), brand.primary_color || "#0F172A");
      setInputValue(document.getElementById("brand-accent-color"), brand.accent_color || "#2563EB");
      setInputValue(document.getElementById("brand-logo-url"), brand.logo_url || "");
      setInputValue(document.getElementById("brand-cta-text"), brand.cta_text || "");
      setInputValue(document.getElementById("brand-cta-url"), brand.cta_url || "");
    }}

    function renderAuditList(audits) {{
      const box = document.getElementById("audits-list");
      clearNode(box);
      if (!Array.isArray(audits) || audits.length === 0) {{
        box.textContent = "No audits recorded yet.";
        return;
      }}
      audits.forEach(function (a) {{
        const row = document.createElement("div");
        row.style.padding = "10px 0";
        row.style.borderBottom = "1px solid #e2e8f0";
        row.style.display = "flex";
        row.style.justifyContent = "space-between";
        row.style.gap = "12px";
        row.style.flexWrap = "wrap";

        const info = document.createElement("div");
        const title = document.createElement("strong");
        title.textContent = String(a.final_url || a.url || "") + " — " + safeNum(a.overall_score) + "/100 (Grade " + String(a.grade || "F") + ")";
        const meta = document.createElement("div");
        meta.className = "muted";
        meta.textContent = "ID: " + String(a.audit_id || "") + " | Mode: " + String(a.summary_mode || "deterministic");
        info.appendChild(title);
        info.appendChild(meta);

        const links = document.createElement("div");
        links.style.display = "flex";
        links.style.gap = "8px";
        links.style.alignItems = "center";

        const aid = encodeURIComponent(String(a.audit_id || ""));
        const custEmail = String(a.customer_email || "").trim();
        const zipHref = "/api/audits/" + aid + "/fixpack.zip" + (custEmail ? ("?email=" + encodeURIComponent(custEmail)) : "");
        [
          ["HTML Report", "/api/audits/" + aid + "/report.html"],
          ["Markdown", "/api/audits/" + aid + "/report.md"],
          ["Fix Pack ZIP", zipHref]
        ].forEach(function (pair) {{
          const link = document.createElement("a");
          link.href = pair[1];
          link.className = "btn";
          link.style.padding = "6px 10px";
          link.style.fontSize = "12px";
          link.textContent = pair[0];
          links.appendChild(link);
        }});

        row.appendChild(info);
        row.appendChild(links);
        box.appendChild(row);
      }});
    }}

    function renderLeads(leads) {{
      const tbody = document.getElementById("leads-tbody");
      const empty = document.getElementById("leads-empty");
      clearNode(tbody);
      if (!Array.isArray(leads) || leads.length === 0) {{
        empty.textContent = "No widget leads captured yet.";
        return;
      }}
      empty.textContent = "";
      leads.forEach(function (lead) {{
        const tr = document.createElement("tr");
        [
          lead.email || "",
          lead.url || "",
          lead.overall_score == null ? "-" : safeNum(lead.overall_score) + "/100",
          lead.grade || "-",
          lead.source || "widget"
        ].forEach(function (val) {{
          const td = document.createElement("td");
          td.textContent = String(val);
          tr.appendChild(td);
        }});
        tbody.appendChild(tr);
      }});
    }}

    async function loadInitialState() {{
      const results = await Promise.allSettled([
        fetch("/api/brand-profile").then(function (r) {{ return r.ok ? r.json() : null; }}),
        fetch("/api/audits?limit=20").then(function (r) {{ return r.ok ? r.json() : null; }}),
        fetch("/api/leads?limit=50").then(function (r) {{ return r.ok ? r.json() : null; }})
      ]);
      if (results[0].status === "fulfilled" && results[0].value) {{
        applyBrandToDom(results[0].value);
      }}
      if (results[1].status === "fulfilled" && results[1].value) {{
        renderAuditList(results[1].value.audits || []);
      }}
      if (results[2].status === "fulfilled" && results[2].value) {{
        renderLeads(results[2].value.leads || []);
      }}
    }}

    document.addEventListener("DOMContentLoaded", function () {{
      loadInitialState();
    }});

    document.getElementById("audit-form").addEventListener("submit", async function (ev) {{
      ev.preventDefault();
      const statusEl = document.getElementById("audit-status");
      const outEl = document.getElementById("audit-output");
      clearNode(outEl);
      statusEl.textContent = "Running full audit...";
      const payload = {{
        url: document.getElementById("audit-url").value.trim(),
        email: document.getElementById("audit-email").value.trim(),
        deep: Boolean(document.getElementById("audit-deep").checked)
      }};
      try {{
        const resp = await fetch("/api/audits", {{
          method: "POST",
          headers: {{ "Content-Type": "application/json" }},
          body: JSON.stringify(payload)
        }});
        const data = await resp.json();
        if (!resp.ok) {{
          statusEl.textContent = data.error || "Audit failed.";
          return;
        }}
        statusEl.textContent = "Audit saved: " + data.audit_id + " (" + safeNum(data.overall_score) + "/100)";
        const auditsResp = await fetch("/api/audits?limit=20");
        if (auditsResp.ok) {{
          const auditsData = await auditsResp.json();
          renderAuditList(auditsData.audits || []);
        }}
      }} catch (_) {{
        statusEl.textContent = "Network error running audit.";
      }}
    }});

    document.getElementById("brand-form").addEventListener("submit", async function (ev) {{
      ev.preventDefault();
      const statusEl = document.getElementById("brand-status");
      statusEl.textContent = "Saving brand profile...";
      const payload = {{
        agency_name: document.getElementById("brand-agency-name").value,
        primary_color: document.getElementById("brand-primary-color").value,
        accent_color: document.getElementById("brand-accent-color").value,
        logo_url: document.getElementById("brand-logo-url").value,
        cta_text: document.getElementById("brand-cta-text").value,
        cta_url: document.getElementById("brand-cta-url").value
      }};
      try {{
        const resp = await fetch("/api/brand-profile", {{
          method: "PUT",
          headers: {{ "Content-Type": "application/json" }},
          body: JSON.stringify(payload)
        }});
        const data = await resp.json();
        if (!resp.ok) {{
          statusEl.textContent = data.error || "Failed to save brand profile.";
          return;
        }}
        applyBrandToDom(data);
        statusEl.textContent = "Brand profile saved for " + String(data.agency_name || "");
      }} catch (_) {{
        statusEl.textContent = "Network error saving brand profile.";
      }}
    }});

    document.getElementById("billing-checkout-form").addEventListener("submit", async function (ev) {{
      ev.preventDefault();
      const box = document.getElementById("billing-checkout-result");
      clearNode(box);
      const planId = document.getElementById("billing-plan").value;
      const email = document.getElementById("billing-email").value.trim();
      box.textContent = "Creating checkout session...";
      try {{
        const resp = await fetch("/api/checkout/sessions", {{
          method: "POST",
          headers: {{ "Content-Type": "application/json" }},
          body: JSON.stringify({{ plan_id: planId, email: email }})
        }});
        const data = await resp.json();
        clearNode(box);
        if (!resp.ok) {{
          box.textContent = data.error || "Failed to create checkout session.";
          return;
        }}
        const info = document.createElement("div");
        info.textContent = "Session: " + data.session_id + " (" + data.mode + ")";
        box.appendChild(info);
        if (data.mode === "local_simulator") {{
          const simBtn = document.createElement("button");
          simBtn.type = "button";
          simBtn.className = "btn btn-secondary";
          simBtn.style.marginTop = "8px";
          simBtn.textContent = "Simulate Checkout Completion";
          simBtn.addEventListener("click", async function () {{
            try {{
              const sResp = await fetch("/api/checkout/simulate-complete", {{
                method: "POST",
                headers: {{ "Content-Type": "application/json" }},
                body: JSON.stringify({{ session_id: data.session_id }})
              }});
              const sData = await sResp.json();
              const note = document.createElement("div");
              note.style.marginTop = "6px";
              note.textContent = sResp.ok ? ("Entitled: " + String(Boolean(sData.entitled))) : (sData.error || "Error");
              box.appendChild(note);
            }} catch (_) {{
              const note = document.createElement("div");
              note.style.marginTop = "6px";
              note.textContent = "Network error simulating checkout completion.";
              box.appendChild(note);
            }}
          }});
          box.appendChild(simBtn);
        }} else if (data.checkout_url && /^https?:\\/\\//i.test(data.checkout_url)) {{
          const link = document.createElement("a");
          link.href = data.checkout_url;
          link.className = "btn";
          link.style.marginTop = "8px";
          link.textContent = "Proceed to Stripe Checkout";
          box.appendChild(link);
        }}
      }} catch (_) {{
        clearNode(box);
        box.textContent = "Network error creating checkout session.";
      }}
    }});

    document.getElementById("entitlement-check-form").addEventListener("submit", async function (ev) {{
      ev.preventDefault();
      const box = document.getElementById("entitlement-result");
      const email = document.getElementById("entitlement-email").value.trim();
      box.textContent = "Checking entitlements...";
      try {{
        const resp = await fetch("/api/entitlements?email=" + encodeURIComponent(email));
        const data = await resp.json();
        box.textContent = resp.ok
          ? ("Active: " + String(Boolean(data.active)) + " | Grants: " + String((data.entitlements || []).length))
          : (data.error || "Error checking entitlements");
      }} catch (_) {{
        box.textContent = "Network error checking entitlements.";
      }}
    }});
  }})();
  </script>
</body>
</html>
"""


def render_widget_html(
    brand: Optional[Mapping[str, Any]], agency_slug: str = "default"
) -> str:
    b = normalize_brand_profile(brand)
    clean_slug = str(agency_slug or "default").strip() or "default"
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{esc(b["agency_name"])} — Free Website AI-Search &amp; Accessibility Scorecard</title>
  <style>
    {_COMMON_STYLES}
    body {{ background: #ffffff; }}
    .widget-wrap {{ max-width: 540px; margin: 0 auto; padding: 16px; }}
    .widget-head {{
      background: {b["primary_color"]};
      color: #ffffff;
      border-radius: 10px;
      padding: 16px 18px;
      margin-bottom: 14px;
    }}
  </style>
</head>
<body>
  <div class="widget-wrap">
    <div class="widget-head">
      <div style="font-size:18px;font-weight:800;">{esc(b["agency_name"])}</div>
      <div style="font-size:13px;opacity:0.9;">Instant AI-Search (GEO/AEO), Conversion &amp; WCAG Readiness Scorecard</div>
    </div>

    <form id="widget-lead-form" class="card">
      <div class="field">
        <label for="widget-url">Website URL</label>
        <input id="widget-url" name="url" type="url" placeholder="https://yourwebsite.com" required>
      </div>
      <div class="field">
        <label for="widget-email">Work Email</label>
        <input id="widget-email" name="email" type="email" placeholder="you@company.com" required>
      </div>
      <button type="submit" class="btn" style="background:{b["accent_color"]};width:100%;">Get Instant Scorecard</button>
    </form>

    <div id="widget-status" class="muted" style="margin-bottom:10px;"></div>
    <div id="widget-result"></div>

    <div class="disclaimer">
      <strong>Accessibility Triage Scope:</strong> {esc(WCAG_TRIAGE_DISCLAIMER)}
    </div>
  </div>

  <script>
  (function () {{
    const AGENCY_SLUG = {_safe_script_json(clean_slug)};
    const form = document.getElementById("widget-lead-form");
    const statusEl = document.getElementById("widget-status");
    const resultEl = document.getElementById("widget-result");

    function clearNode(node) {{
      while (node.firstChild) {{ node.removeChild(node.firstChild); }}
    }}

    function safeNum(val) {{
      const n = Number(val);
      return Number.isFinite(n) ? String(Math.round(n)) : "0";
    }}

    form.addEventListener("submit", async function (ev) {{
      ev.preventDefault();
      clearNode(resultEl);
      statusEl.textContent = "Scanning site and preparing scorecard...";
      try {{
        const resp = await fetch("/api/widget/lead", {{
          method: "POST",
          headers: {{ "Content-Type": "application/json" }},
          body: JSON.stringify({{
            url: document.getElementById("widget-url").value.trim(),
            email: document.getElementById("widget-email").value.trim(),
            agency_slug: AGENCY_SLUG
          }})
        }});
        const data = await resp.json();
        if (!resp.ok) {{
          statusEl.textContent = data.error || "Unable to score URL.";
          return;
        }}
        statusEl.textContent = "Scorecard ready for " + String(data.final_url || data.url || "");
        const card = document.createElement("div");
        card.className = "card";

        const score = document.createElement("div");
        score.style.fontSize = "24px";
        score.style.fontWeight = "800";
        score.textContent = "Score: " + safeNum(data.overall_score) + "/100 (Grade " + String(data.grade || "F") + ")";
        card.appendChild(score);

        const defects = Array.isArray(data.top_defects) ? data.top_defects : [];
        if (defects.length > 0) {{
          const list = document.createElement("ul");
          defects.forEach(function (d) {{
            const li = document.createElement("li");
            li.textContent = String(d);
            list.appendChild(li);
          }});
          card.appendChild(list);
        }}
        resultEl.appendChild(card);
      }} catch (_) {{
        statusEl.textContent = "Network error submitting widget scan.";
      }}
    }});
  }})();
  </script>
</body>
</html>
"""


def render_widget_js() -> str:
    return """(function () {
  "use strict";
  var scriptEl = document.currentScript;
  var origin = "";
  var agencySlug = "default";
  var targetId = "";
  if (scriptEl && scriptEl.src) {
    try {
      var parsed = new URL(scriptEl.src, window.location.href);
      origin = parsed.origin;
      agencySlug = parsed.searchParams.get("agency_slug") || scriptEl.getAttribute("data-agency-slug") || "default";
      targetId = scriptEl.getAttribute("data-target-id") || "";
    } catch (_) {
      origin = "";
    }
  }
  if (!origin && typeof window !== "undefined" && window.location) {
    origin = window.location.origin;
  }
  var iframe = document.createElement("iframe");
  iframe.src = origin + "/widget?agency_slug=" + encodeURIComponent(agencySlug);
  iframe.title = "CiteReady Website Readiness Scorecard";
  iframe.style.width = "100%";
  iframe.style.minHeight = "560px";
  iframe.style.border = "1px solid #e2e8f0";
  iframe.style.borderRadius = "12px";
  iframe.setAttribute("loading", "lazy");

  var mount = targetId ? document.getElementById(targetId) : null;
  if (mount) {
    mount.appendChild(iframe);
  } else if (scriptEl && scriptEl.parentNode) {
    scriptEl.parentNode.insertBefore(iframe, scriptEl.nextSibling);
  } else if (document.body) {
    document.body.appendChild(iframe);
  }
})();
"""
