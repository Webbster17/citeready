# CiteReady — AI-Search (GEO/AEO), SEO, Conversion & WCAG Readiness Audit + Agency Sales Engine

**CiteReady** (`v0.1.0`) is a dual-monetized B2B micro-SaaS and productized-audit engine built for solo consultants and boutique agencies. It audits any website across four weighted pillars, generates a site-specific Fix Pack (`llms.txt`, AI `robots.txt` patch, and Schema.org JSON-LD), and powers personalized cold-audit outreach and white-label client reporting.

## Four-Pillar Scoring Model

1. **AI-Search Readiness (GEO/AEO — 35%)**: Inspects `/robots.txt` for 8 AI crawlers (`OAI-SearchBot`, `GPTBot`, `ChatGPT-User`, `PerplexityBot`, `Claude-SearchBot`, `ClaudeBot`, `Google-Extended`, `CCBot`), `/llms.txt`, Schema.org JSON-LD entities, SSR HTML extractability, and answer capsules.
2. **Technical SEO & Crawl Hygiene (25%)**: Checks HTTP status/redirects, `noindex`/`X-Robots-Tag` traps, canonical tags, `<title>`/`<meta description>`, `H1` hierarchy, `/sitemap.xml`, and internal link health.
3. **Conversion, Trust & Ad-Spend Signals (25%)**: Checks HTTPS/security headers (`HSTS`, `CSP`, `X-Frame-Options`), mobile viewport, above-the-fold CTA/lead forms/`tel:`/`mailto:`, analytics/ad pixels (GA4, GTM, Meta Pixel), and TTFB/payload weight.
4. **Automated WCAG 2.1 Level A/AA Triage (15%)**: Checks `<img>` `alt` coverage, `<html lang>`, form input labels, empty links/buttons, skipped headings, viewport zoom locks, and `<main>`/skip-link landmarks.

> **Scope Disclaimer**: Automated WCAG 2.1 Level A/AA checks represent technical readiness triage only (~30-40% automated coverage of WCAG success criteria). This audit is not a legal ADA, Section 508, or European Accessibility Act (EAA) compliance certification and does not replace manual keyboard, screen-reader, or VPAT testing.

## Architecture (Zero External Dependencies)

- **Runtime**: Python **3.9.6+** using 100% standard library modules (zero `pip` installs needed).
- **Persistence**: SQLite WAL mode (`sqlite3`) with migrations and repositories for `audits`, `leads`, `brand_profiles`, `checkout_sessions`, `webhook_events`, and `entitlements`.
- **Web Server & UI**: `http.server.ThreadingHTTPServer` on `127.0.0.1:8765` (ports `5000` and `7000` are explicitly avoided on macOS). Serves `/` (landing page + free 3-check preview), `/app` (agency dashboard), and `/widget` + `/widget.js` (embeddable lead-capture widget).
- **Monetization Scaffolding**: Pure stdlib Stripe Checkout & Billing Portal adapter plus raw-body HMAC-SHA256 `Stripe-Signature` webhook verification (`300s` replay window, idempotent `event.id` deduplication). Automatically runs in **Local Checkout Simulator** mode when `STRIPE_SECRET_KEY` is unset.
- **Optional AI Narrative Synthesis**: Pure stdlib REST client for Gemini `v1/interactions` (`gemini-4-hydrogen` / `gemini-3.5-flash-lite`) when `GEMINI_API_KEY` is set; deterministic rule-based synthesis when unset.

## Pricing & Plan SKUs

| Plan ID | Offer | Price | Billing Mode | Included Deliverables |
|---|---|---:|---|---|
| `audit_standard` | CiteReady Standard Readiness Audit | **$149** | One-time | Full 1-page 4-pillar audit, HTML/MD export, tailored Fix Pack ZIP |
| `audit_deep` | CiteReady Deep Multi-Page Audit & Custom Pack | **$299** | One-time | Up to 5 pages audited, custom Schema/`llms.txt` Fix Pack, executive brief |
| `solo_monthly` | CiteReady Solo Monthly | **$49/mo** | Subscription | Full audits, Fix Packs, HTML/Markdown report exports |
| `agency_pro_monthly` | CiteReady Agency Pro Monthly | **$99/mo** | Subscription | White-label reports, embeddable `/widget`, deep audits, batch prospecting |
| `agency_scale_monthly` | CiteReady Agency Scale Monthly | **$199/mo** | Subscription | Unlimited audits, multi-brand profiles, API/webhooks, lead widget, batch outreach |

## Quickstart & CLI Reference

```bash
# 1. Start the web server (default http://127.0.0.1:8765)
PYTHONPATH=src python3 -m citeready serve --host 127.0.0.1 --port 8765

# 2. Run a single-site audit and save JSON/Markdown/HTML + persist to SQLite
PYTHONPATH=src python3 -m citeready scan https://harborviewlaw.test --format json --out-dir ./reports_out

# 3. Export a persisted audit as HTML, Markdown, or Fix-Pack ZIP
PYTHONPATH=src python3 -m citeready export-report --audit-id aud_1234567890abcdef --format zip --out ./fixpack.zip

# 4. Run batch prospect scanning & generate draft-only outreach (.eml, inline-CSS .html, .md)
PYTHONPATH=src python3 -m citeready batch-outreach --csv launch/sample_prospects.csv --out-dir ./outreach_out

# 5. Verify a raw Stripe webhook payload signature
PYTHONPATH=src python3 -m citeready verify-webhook --payload ./event.json --signature "t=...,v1=..." --secret "whsec_..."
```

## HTTP API Endpoints

- `GET /`, `GET /app`, `GET /widget`, `GET /widget.js` — Public landing page, agency dashboard, and embeddable lead widget
- `GET /api/health` — Server status, active `stripe_mode`, and `ai_mode`
- `POST /api/preview-scan` — Free 3-check preview (`geo_ai_robots`, `geo_llms_txt`, `wcag_img_alt`)
- `POST /api/audits`, `GET /api/audits`, `GET /api/audits/<audit_id>` — Run and retrieve audits
- `GET /api/audits/<audit_id>/report.html`, `/report.md`, `/fixpack.zip` — White-label exports & Fix Pack ZIP
- `GET /api/brand-profile`, `PUT /api/brand-profile` — Agency white-label settings
- `POST /api/widget/lead`, `GET /api/leads` — Lead capture & listing
- `POST /api/checkout/sessions`, `POST /api/checkout/simulate-complete`, `POST /api/billing/portal`, `POST /api/webhooks/stripe`, `GET /api/entitlements` — Stripe Checkout, local simulator, Customer Portal, webhooks, and entitlements

## Running Tests

```bash
# Unit & module integration suite (M1-M4)
PYTHONPATH=src python3 -m unittest discover -s tests -v

# Full opaque-box E2E test suite
python3 -m unittest discover -s e2e_tests -v
```

## Safety Boundary

CiteReady never sends live emails, initiates real financial charges without user-configured Stripe keys, or publishes content externally. `launch/create_gmail_drafts.sh` runs in dry-run mode by default and only creates Gmail drafts (`gmail mutate create-draft`) when `--execute` is explicitly supplied.
