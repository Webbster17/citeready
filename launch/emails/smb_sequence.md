# SMB Cold-Audit Email Sequence (Law, MedSpa, Dental & Home Services)

Use these three ready-to-send templates with `gmail mutate create-draft --md` or `--html` (`smb_audit_email.html`) after running `citeready batch-outreach`.

---

## Touch 1 — Personalized AI-Search & WCAG Triage Audit Hook

- **Subject**: Harborview Law Group: 42/100 AI-Search & WCAG Triage Audit (Missing /llms.txt & AI Bot Rules)

Hi Jordan,

I ran a deterministic CiteReady technical readiness scan on Harborview Law Group (https://harborviewlaw.test) and found a **42/100 (Grade F)** score across four revenue-critical pillars:

- **AI-Search (GEO/AEO — 35%)**: 28/100 — `/llms.txt` is missing (HTTP 404), `/robots.txt` does not grant explicit rules for `OAI-SearchBot` / `PerplexityBot` / `Claude-SearchBot`, and no `LegalService` / `FAQPage` JSON-LD entity was detected.
- **Technical SEO & Crawl (25%)**: 54/100 — Homepage `<meta description>` is missing and `/sitemap.xml` returns 404.
- **Conversion & Trust (25%)**: 58/100 — No `Strict-Transport-Security` header and the primary consultation form sits below the initial fold.
- **Automated WCAG 2.1 Triage (15%)**: 35/100 — Multiple hero/attorney images lack `alt` attributes and form inputs lack explicit `<label>` bindings.

AI Overviews already cut #1 organic click-through rates by 58%, and ADA federal web filings exceeded 3,117 cases in 2025. We already generated your site-specific Fix Pack (`llms.txt`, AI crawler `robots.txt` patch, and valid JSON-LD schema):

- **$149 — Standard Readiness Audit + Fix Pack**: Full 4-pillar HTML & Markdown report plus your deployable Fix Pack ZIP.
- **$299 — Deep Multi-Page Audit + Custom Pack**: Up to 5 practice-area pages audited, custom Schema/entity graph, and prioritized implementation brief.

Reply if you want me to send over your full report and Fix Pack ZIP.

Best regards,
CiteReady Audit Team

*Scope Note: Automated WCAG 2.1 Level A/AA checks represent technical readiness triage only (~30-40% automated coverage of WCAG success criteria). This audit is not a legal ADA, Section 508, or European Accessibility Act (EAA) compliance certification and does not replace manual keyboard, screen-reader, or VPAT testing.*

---

## Touch 2 — Day 3 Follow-Up (Deployable Fix-Pack Preview)

- **Subject**: Re: Harborview Law Group — your custom /llms.txt + JSON-LD Fix Pack is ready

Hi Jordan,

Quick follow-up on the 42/100 CiteReady scan for Harborview Law Group. Most audit tools stop at a PDF list of problems—our **$149 Standard Audit + Fix Pack** includes the exact files your web developer needs to deploy in under 30 minutes:

- **Custom `/llms.txt`**: Structured Markdown summary of your firm, practice areas, service regions, and verified contact channels for AI answer engines.
- **AI Crawler `robots.txt` Patch**: Clean directives welcoming `OAI-SearchBot`, `PerplexityBot`, `Claude-SearchBot`, and `ChatGPT-User` while keeping admin paths private.
- **Validated Schema.org JSON-LD**: Ready-to-paste `<script type="application/ld+json">` block for `LegalService` and `FAQPage`.

Want me to send the complete **$149** Standard Pack (or **$299** 5-page Deep Pack) today?

Best regards,
CiteReady Audit Team

---

## Touch 3 — Day 7 Breakup (Free 3-Check Self-Serve Preview)

- **Subject**: Closing the loop on Harborview Law Group's AI-search readiness

Hi Jordan,

I will keep this brief—I know client intake keeps your team busy. If fixing AI-search visibility (`robots.txt`, `/llms.txt`, JSON-LD) and triaging automated WCAG `alt`/label gaps is on your Q2 list, you can also run a free 3-check instant preview anytime on CiteReady or reply here for the **$149** full report + Fix Pack ZIP.

Best regards,
CiteReady Audit Team
