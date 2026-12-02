# CiteReady Agency & Investor Pitch Deck

*AI-Search (GEO/AEO), Technical SEO, Conversion & WCAG Triage Audit + Fix-Pack Engine*

---

## Slide 1 — The Revenue Problem

Organic search clicks are shrinking while client expectations are rising:

- **-58% CTR Impact**: Google AI Overviews cut #1 organic click-through rates by **58%** ([InstantPress](https://www.instantpress.co/aeo-statistics)).
- **Broken AI Crawler Access**: Most SMB and mid-market websites block or ignore `OAI-SearchBot`, `PerplexityBot`, and `Claude-SearchBot`, omit `/llms.txt`, and lack validated Schema.org JSON-LD.
- **Accessibility Risk**: Federal ADA web filings topped **3,117 lawsuits in 2025 (+27% YoY)** ([Level Access](https://www.levelaccess.com/blog/2024-u-s-web-accessibility-litigation-key-trends-and-strategies-for-mitigating-risk/)), and **90%–97%** of sites fail initial EAA checks ([EqualWeb](https://www.equalweb.com/blog/european-accessibility-act-one-year-on/)).

---

## Slide 2 — The Market Opportunity

- **Median GEO/AEO Retainers**: Agencies earn **$6,850/mo** median retainers on GEO/AEO engagements—**+45%** above traditional **$4,740/mo** SEO retainers ([First Page Sage](https://firstpagesage.com/seo-blog/geo-aeo-pricing-statistics/)).
- **SMB Audit Demand**: Standalone SMB conversion/website audits cluster at **$99–$499** ([ConversionScore](https://conversionscore.ai/blog/top-website-conversion-audit-services-for-small-businesses)).
- **High-Converting Outbound**: Personalized cold-audit emails citing verified site defects achieve **6%–15%** reply rates ([Beleaded](https://www.beleaded.com/blog/cold-email-benchmarks/)).

---

## Slide 3 — The Product: 4-Pillar Engine + Automated Fix Pack

CiteReady inspects **24 deterministic technical checks** across four weighted pillars and immediately builds a site-specific **Fix Pack ZIP**:

1. **AI-Search Readiness (GEO/AEO — 35%)**: 8 AI crawlers in `/robots.txt`, `/llms.txt` substance, JSON-LD entities, SSR extractability, and answer capsules.
2. **Technical SEO & Crawl (25%)**: HTTP redirects, `noindex` / `X-Robots-Tag`, canonical match, `<title>`/`<meta description>`, `H1` hierarchy, `/sitemap.xml`, internal links.
3. **Conversion & Trust (25%)**: HTTPS + security headers (`HSTS`, `CSP`, `X-Frame-Options`), mobile viewport, above-fold CTA/forms/`tel:`, GA4/GTM/Meta pixels, TTFB & weight.
4. **Automated WCAG 2.1 Level A/AA Triage (15%)**: Image `alt` text, `<html lang>`, form labels, empty links/buttons, heading order, zoom locks, `<main>`/skip-link landmarks.

**Fix-Pack ZIP Deliverables**: Custom `llms.txt`, merged `robots.txt` AI crawler patch, and escaped Schema.org JSON-LD (`Organization`, `LocalBusiness`, `FAQPage`).

---

## Slide 4 — Competitive Differentiation

| Capability | CiteReady | GEO Trackers (Peec / Otterly) | Legacy SEO Tools (SEOptimer / MyWebAudit) |
|---|---|---|---|
| Pricing | **$49–$199/mo** or **$149/$299** | $95–$489/mo | $29–$499/mo |
| 8 AI-Bot `robots.txt` & `/llms.txt` Checks | Yes | Partial / Monitoring only | No |
| Ready-to-Deploy Fix-Pack ZIP | Yes | No | No |
| White-Label Reports & Lead `/widget` | Yes | Limited | Yes |
| Batch CSV Outbound Draft Engine | Yes | No | No |

---

## Slide 5 — Dual-Monetization Model

| Plan SKU | Price | Mode | Target Buyer |
|---|---:|---|---|
| `audit_standard` | **$149** | One-time | High-LTV SMBs (1-page audit + Fix Pack ZIP) |
| `audit_deep` | **$299** | One-time | Multi-location SMBs & SaaS (5-page audit + custom pack) |
| `solo_monthly` | **$49/mo** | Subscription | Freelance SEO & web consultants |
| `agency_pro_monthly` | **$99/mo** | Subscription | Boutique agencies (white-label, `/widget`, batch outreach) |
| `agency_scale_monthly` | **$199/mo** | Subscription | High-volume agencies (unlimited audits, multi-brand, API) |

---

## Slide 6 — Unit Economics & Gross Margin

- **Zero-Dependency Core**: Python 3.9.6 standard library + SQLite WAL + optional Gemini `v1/interactions` (`gemini-4-hydrogen`).
- **Marginal Scan COGS**: **$0.00** deterministic (**< $0.02** with optional Gemini summary).
- **Net Margin After Stripe (`2.9% + $0.30`)**: **96.5%–97.0%** across all five SKUs.
- **Break-Even**: **1 Solo subscriber ($49/mo)** or **1 Standard Audit ($149)** covers monthly VPS + domain overhead (~$21/mo).

---

## Slide 7 — Go-To-Market Funnel & 90-Day Traction Plan

- **Step 1 (Batch Outbound)**: `citeready batch-outreach` scans prospect CSVs, scores opportunity (0–100), and drafts personalized `.eml`, inline-CSS `.html`, and `.md` emails citing 2–3 verified defects.
- **Step 2 (Days 1–30)**: 300 SMB outreaches -> 8% reply rate (24 replies) -> 25% close rate = 6 audits (**$1,194** cash).
- **Step 3 (Days 31–60)**: Add 150 agency outreaches -> 6 audits + 5 Solo + 4 Agency Pro = **$1,685/mo** run-rate.
- **Step 4 (Days 61–90)**: Product Hunt / LinkedIn / Partner referrals -> 10 Solo + 10 Agency Pro + 3 Agency Scale + 6 audits = **$3,271/mo** (**$39k annualized** trajectory).

---

## Slide 8 — Mandatory Accessibility Scope Positioning

Automated WCAG 2.1 Level A/AA checks represent technical readiness triage only (~30-40% automated coverage of WCAG success criteria). CiteReady audits are not legal ADA, Section 508, or European Accessibility Act (EAA) compliance certifications and do not replace manual keyboard, screen-reader, or VPAT testing.
