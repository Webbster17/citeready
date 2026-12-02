# Reddit & Indie Hackers Launch Post — CiteReady

## Title
I built a zero-dependency Python 3.9.6 GEO/AEO + WCAG triage audit & Fix-Pack SaaS ($149/$299 audits + $49–$199/mo agency plans) — here is the architecture and unit economics

## Body
Hey everyone,

Over the last sprint I researched where B2B agencies and local SMBs are actually spending money right now and built **CiteReady** from scratch.

### Why this market?
- **Median GEO/AEO agency retainers hit $6,850/mo** (+45% vs. $4,740/mo traditional SEO retainers), while AI Overviews cut #1 organic CTR by **58%**.
- Incumbent GEO tools (Peec AI at $95–$495/mo, Otterly at $189–$489/mo) monitor prompts but do not generate technical fixes (`robots.txt` AI bot rules, `/llms.txt`, JSON-LD).
- Paid SMB conversion/technical audits cluster at **$99–$499**, and personalized cold-audit outreach citing real site issues sees **6%–15%** reply rates.
- On accessibility, federal ADA web lawsuits exceeded **3,117 filings in 2025 (+27% YoY)** and EAA enforcement showed **90%–97%** initial site failure rates. CiteReady positions its 7 automated WCAG checks honestly as **technical readiness triage (~30-40% automated coverage)**, never legal certification.

### What CiteReady actually ships
1. **4-Pillar Deterministic Audit Engine (24 checks)**:
   - AI-Search / GEO (35%): `OAI-SearchBot`, `GPTBot`, `ChatGPT-User`, `PerplexityBot`, `Claude-SearchBot`, `ClaudeBot`, `Google-Extended`, `CCBot` in `/robots.txt`, `/llms.txt`, JSON-LD validation, SSR extractability, answer capsules.
   - Technical SEO (25%): HTTP/redirect hygiene, `noindex`, canonical, `<title>`/`<meta description>`, `H1`, `/sitemap.xml`, internal links.
   - Conversion & Ad Signals (25%): HTTPS/HSTS/CSP, mobile viewport, above-fold CTA/forms/`tel:`, GA4/GTM/Meta pixels, TTFB/weight.
   - Automated WCAG 2.1 Triage (15%): image `alt`, `<html lang>`, form labels, empty links/buttons, skipped headings, zoom lock, landmarks.
2. **Automated Fix-Pack ZIP**: Generates tailored `llms.txt`, AI `robots.txt` patch, and Schema.org JSON-LD from real crawled site data.
3. **White-Label Web App + Embeddable `/widget`**: Landing page + 3-check free preview (`/`), Agency Dashboard (`/app`), and lead-capture widget (`/widget.js`).
4. **Batch CSV Prospecting & Safe Gmail Drafts**: `python3 -m citeready batch-outreach` scans a CSV of prospects, scores opportunity (0–100), handles WAF 403 / dead hosts / SSRF blocks without crashing or fabricating findings, and writes `.eml`, inline-CSS `.html`, and `.md` drafts plus a dry-run-by-default `gmail mutate create-draft` script.

### Zero-Dependency Stack & Margin
- **100% Python 3.9.6 standard library**: `http.server.ThreadingHTTPServer`, `sqlite3` (WAL mode), pure stdlib HMAC-SHA256 Stripe Checkout/Portal/Webhooks (with a built-in Local Checkout Simulator when unkeyed), and optional Gemini `v1/interactions` (`gemini-4-hydrogen`) executive summaries with deterministic fallback.
- **Unit Economics**: ~$0.00 COGS per deterministic scan; after Stripe's `2.9% + $0.30` fee, gross margins are **96.5%–97.0%** across `$149` Standard Audits, `$299` Deep Audits, `$49/mo` Solo, `$99/mo` Agency Pro, and `$199/mo` Agency Scale.

Happy to answer any questions about the deterministic scoring weights, SSRF protections, or cold-audit outreach workflow!
