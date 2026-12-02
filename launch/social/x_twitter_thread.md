# X / Twitter 7-Post Launch Thread — CiteReady

**1/7**
AI Overviews already cut #1 organic CTR by 58%, and most SMB websites are accidentally invisible to AI answer engines.
They block `OAI-SearchBot` or `PerplexityBot` in `robots.txt`, ship zero `/llms.txt`, and omit Schema.org JSON-LD.
So we built **CiteReady** — an AI-Search (GEO/AEO), SEO, Conversion & WCAG triage audit + Fix-Pack engine.

**2/7**
GEO prompt trackers charge $95–$489/mo to tell you what ChatGPT or Perplexity wrote yesterday.
They do NOT generate the technical fixes your client's developer actually needs.
CiteReady inspects 24 deterministic checks across 4 pillars (GEO 35%, SEO 25%, Conversion 25%, WCAG Triage 15%) and immediately builds the Fix Pack ZIP.

**3/7**
What is inside every CiteReady Fix-Pack ZIP?
- Custom `/llms.txt` built from crawled headings, services, and contact info
- Merged `/robots.txt` AI crawler patch (8 AI bots evaluated explicitly)
- Validated Schema.org JSON-LD (`Organization` / `LocalBusiness` / `FAQPage`) with safe escaping

**4/7**
On the accessibility side: ADA federal web filings passed 3,117 in 2025 (+27% YoY), and 90%–97% of sites fail initial EAA checks.
CiteReady runs fast automated WCAG 2.1 triage (~30–40% automated coverage—explicitly framed as technical triage, never fake legal certification) to surface missing `alt` text, unlabeled inputs, and zoom locks.

**5/7**
Built for Day-1 cash AND compounding agency MRR:
- **$149** Standard Readiness Audit + Fix Pack (one-time)
- **$299** Deep 5-Page Audit + Custom Pack (one-time)
- **$49/mo** Solo | **$99/mo** Agency Pro (white-label + `/widget` + batch outreach) | **$199/mo** Agency Scale

**6/7**
Best part for agencies: `citeready batch-outreach` scans a prospect CSV, skips SSRF/dead URLs safely, flags WAF 403 blocks honestly without fabricating defects, ranks prospects by opportunity score, and writes personalized `.eml` / inline-CSS `.html` / `.md` drafts ready for Gmail review.

**7/7**
Tech stack nerd note: 100% Python 3.9.6 standard library + SQLite WAL + `ThreadingHTTPServer` + raw-body HMAC Stripe webhooks + optional Gemini `v1/interactions` synthesis. Zero third-party dependencies, ~$0.00 marginal scan cost, 96%+ gross margin.
