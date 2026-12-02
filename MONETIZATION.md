# CiteReady Monetization Model & Go-To-Market Economics

## 1. Dual-Monetization Offer & SKU Catalog

CiteReady pairs **Day-1 Direct Cash Audits** (fast cash flow sold via personalized cold-audit outreach to high-LTV local SMBs) with **Recurring B2B SaaS** (compounding MRR sold to solo consultants and boutique marketing/SEO agencies). All five SKUs map 1:1 to `src/citeready/billing/plans.py`:

| SKU (`plan_id`) | Offer Name | Price | Mode | Target Buyer & Deliverables |
|---|---|---:|---|---|
| `audit_standard` | CiteReady Standard Readiness Audit | **$149** | One-time | High-LTV SMBs; full 1-page 4-pillar audit, white-label HTML/MD report, and ready-to-upload Fix Pack ZIP (`llms.txt`, `robots.txt` AI patch, Schema.org JSON-LD). |
| `audit_deep` | CiteReady Deep Multi-Page Audit & Custom Pack | **$299** | One-time | Multi-location SMBs & B2B SaaS; up to 5 crawled pages, custom JSON-LD entity graph + `llms.txt` pack, and executive outreach brief. |
| `solo_monthly` | CiteReady Solo Monthly | **$49/mo** | Subscription | Freelance SEO/web consultants; recurring full audits, Fix Packs, and HTML/Markdown client exports. |
| `agency_pro_monthly` | CiteReady Agency Pro Monthly | **$99/mo** | Subscription | Boutique agencies (3–25 clients); white-label reports, embeddable `/widget` lead-capture tool, 5-page deep audits, and `batch-outreach` prospecting. |
| `agency_scale_monthly` | CiteReady Agency Scale Monthly | **$199/mo** | Subscription | High-volume agencies; unlimited audits, multi-brand profiles, API/webhooks, lead widget, and batch outreach. |

---

## 2. Verifiable Market Evidence & Pricing Grounding

CiteReady's positioning and price points are grounded in documented B2B market benchmarks:

1. **AI-Search Retainer Expansion & Organic CTR Erosion**
   - Median GEO/AEO agency retainers reach **$6,850/mo** (+45% higher than the **$4,740/mo** traditional SEO median retainer): [First Page Sage GEO/AEO Pricing Statistics](https://firstpagesage.com/seo-blog/geo-aeo-pricing-statistics/).
   - Google AI Overviews reduce #1 organic click-through rates by **58%**: [InstantPress AEO Statistics](https://www.instantpress.co/aeo-statistics).

2. **GEO Prompt-Tracker Incumbents Lack Technical Fix Generation**
   - **Peec AI** charges **$95–$495/mo** (`https://peec.ai/pricing`), **Otterly** charges **$189–$489/mo** (`https://otterly.ai/pricing`), and **Profound** is enterprise-only (`https://www.tryprofound.com/pricing`). All focus on brand/prompt monitoring without generating deployable `robots.txt` AI patches, `/llms.txt`, or validated Schema.org JSON-LD.

3. **Legacy White-Label Audit SaaS & SMB Audit Pricing**
   - Legacy white-label SEO audit tools price at **$29–$499/mo**: **SEOptimer** **$29–$59/mo** (`https://www.seoptimer.com/white-label/`), **MyWebAudit** **$69.99–$199.99/mo** (`https://www.mywebaudit.com/`), and **Vendasta** **$99–$499/mo** (`https://www.vendasta.com/pricing/`). CiteReady's **$49 / $99 / $199/mo** SaaS tiers undercut legacy suites while adding AI-search (GEO/AEO) + Fix-Pack generation.
   - Paid SMB conversion/website audits cluster at **$99–$499** (`https://conversionscore.ai/blog/top-website-conversion-audit-services-for-small-businesses`), placing CiteReady's **$149** Standard and **$299** Deep packs squarely in the impulse-buy B2B sweet spot for businesses with $1,000–$15,000+ customer LTV (law firms, dental/MedSpa clinics, HVAC/plumbing, B2B SaaS).
   - Personalized cold-audit emails citing specific, verified site findings achieve **6%–15%** reply rates (`https://www.beleaded.com/blog/cold-email-benchmarks/`).

4. **Accessibility Triage Urgency (ADA & EAA)**
   - Federal ADA website lawsuits exceeded **3,117 filings in 2025 (+27% YoY)**: [Level Access Web Accessibility Litigation Trends](https://www.levelaccess.com/blog/2024-u-s-web-accessibility-litigation-key-trends-and-strategies-for-mitigating-risk/).
   - European Accessibility Act (EAA) enforcement began June 2025 with **90%–97%** site failure rates: [EqualWeb EAA One Year On](https://www.equalweb.com/blog/european-accessibility-act-one-year-on/).

---

## 3. Unit Economics, Gross Margin, CAC/LTV & Break-Even

Because CiteReady's core runtime is 100% Python 3.9.6 stdlib with deterministic scoring and Fix-Pack synthesis, marginal per-audit compute cost is effectively **$0.00**:

| SKU | Gross Price | Deterministic AI COGS | Optional Gemini COGS | Stripe Fee (`2.9% + $0.30`) | Net Contribution | Gross Margin |
|---|---:|---:|---:|---:|---:|---:|
| `audit_standard` | $149.00 | $0.00 | < $0.02 | $4.62 | **$144.38** | **96.9%** |
| `audit_deep` | $299.00 | $0.00 | < $0.02 | $8.97 | **$290.03** | **97.0%** |
| `solo_monthly` | $49.00/mo | $0.00 | < $0.05/mo | $1.72 | **$47.28/mo** | **96.5%** |
| `agency_pro_monthly` | $99.00/mo | $0.00 | < $0.10/mo | $3.17 | **$95.83/mo** | **96.8%** |
| `agency_scale_monthly` | $199.00/mo | $0.00 | < $0.25/mo | $6.07 | **$192.93/mo** | **96.9%** |

- **Fixed Overhead & Break-Even**: Hosting on a single $20/mo Linux VPS + $12/yr domain (~$21/mo fixed overhead) breaks even after **1 Solo subscriber ($49/mo)** or **1 Standard Audit ($149)**.
- **CAC & LTV**: Founder-led outbound using `citeready batch-outreach` + Gmail drafts has near-$0 cash CAC. At a conservative 10-month boutique B2B SaaS retention, **Agency Pro LTV = $990** (~$958 gross profit) and **Agency Scale LTV = $1,990** (~$1,929 gross profit). Agencies that convert even 1 client to a $1,500–$6,850/mo GEO/AEO retainer realize a **15x–69x ROI** on the $99/mo Pro subscription.

---

## 4. 90-Day Revenue Execution Plan

- **Days 1–30 — Direct Cash Audit Sprint (Target: $1,194 cash)**
  - Export 300 high-LTV SMB targets (Personal Injury Law, Cosmetic Dentistry, MedSpas, HVAC/Plumbing) into CSV and run `citeready batch-outreach` to rank prospects by opportunity score and cite 2–3 real site defects.
  - Review and send drafts via Gmail. At an **8% reply rate** (conservative midpoint of the 6%–15% cold-audit benchmark) = 24 prospect replies; at a **25% close rate** = 6 paid audits (4 × $149 + 2 × $299 = **$1,194** Day-30 cash).
- **Days 31–60 — Agency SaaS & Lead-Widget Rollout (Target: $1,685/mo run-rate)**
  - Pitch 150 boutique SEO/PPC agencies using the `launch/emails/agency_sequence.md` sequence and white-label `/widget` demo, while maintaining 200 SMB audit outreaches.
  - Target milestone: 6 additional one-time audits ($1,044) + 5 Solo ($245/mo) + 4 Agency Pro ($396/mo) = **$641 MRR + $1,044 cash ($1,685/mo run-rate)**.
- **Days 61–90 — Compound Retainer & Launch Amplification (Target: $3,271/mo / $39k annualized run-rate)**
  - Publish Product Hunt, LinkedIn, X/Twitter, and Indie Hackers/Reddit launches (`launch/social/`) and turn one-time SMB buyers into agency referrals.
  - Target milestone: 10 Solo ($490) + 10 Agency Pro ($990) + 3 Agency Scale ($597) = **$2,077 MRR** plus 6 monthly direct audits ($1,194) = **$3,271/mo**.

---

## 5. Mandatory Compliance & Scope Positioning

**Automated WCAG 2.1 Level A/AA checks represent technical readiness triage only (~30-40% automated coverage of WCAG success criteria).** CiteReady audits are **not** legal ADA, Section 508, or European Accessibility Act (EAA) compliance certifications and do not replace manual keyboard, screen-reader, or VPAT testing. All reports, emails, and sales decks must preserve this explicit scope boundary.
