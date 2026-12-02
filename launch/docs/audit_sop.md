# CiteReady Standard Operating Procedure (Audit, Fix Pack & Outreach)

*Operational playbook for running deterministic CiteReady audits, deploying Fix Packs, and qualifying outreach prospects.*

---

## 1. Running a Single-Site Client Audit

1. **Via Web Dashboard (`/app`)**
   - Start CiteReady with `PYTHONPATH=src python3 -m citeready serve --host 127.0.0.1 --port 8765`.
   - Open `http://127.0.0.1:8765/app`, configure your agency white-label settings (`agency_name`, primary color, logo URL, CTA text/URL, contact email), and run a Standard (`max_pages=1`) or Deep (`max_pages=5`) audit.
2. **Via CLI (`scan` & `export-report`)**
   - Run `PYTHONPATH=src python3 -m citeready scan https://client-domain.test --format json --out-dir ./client_audits`.
   - Export white-label HTML, Markdown, or the Fix-Pack ZIP by `audit_id`:
     - `PYTHONPATH=src python3 -m citeready export-report --audit-id <audit_id> --format html --out ./report.html`
     - `PYTHONPATH=src python3 -m citeready export-report --audit-id <audit_id> --format md --out ./report.md`
     - `PYTHONPATH=src python3 -m citeready export-report --audit-id <audit_id> --format zip --out ./fixpack.zip`

---

## 2. Interpreting the Four Weighted Pillars

| Pillar | Weight | What Score Drops Mean | Primary Fix Action |
|---|---:|---|---|
| **AI-Search (GEO/AEO)** | 35% | AI crawlers blocked, missing `/llms.txt`, missing JSON-LD, or JS SPA shell | Deploy Fix Pack `llms.txt`, `robots.txt` AI patch, JSON-LD, and SSR |
| **Technical SEO** | 25% | Broken canonical, missing `<meta description>`, duplicate `H1`, or missing sitemap | Fix CMS head metadata, canonicals, and `/sitemap.xml` |
| **Conversion & Trust** | 25% | Missing `HSTS`/`CSP`, weak above-fold CTA, or missing GA4/GTM/Meta pixels | Add security headers, hero lead form/`tel:`, and pixel verification |
| **WCAG 2.1 Triage** | 15% | Missing image `alt`, unlabeled form controls, skipped headings, or zoom lock | Remediate DOM labels/alt tags, then schedule manual screen-reader QA |

**Honest Edge-Case Handling**:
- **WAF 403 / 429 Blocks**: CiteReady caps the score at `25` and flags `waf_blocked` rather than inventing DOM failures. Whitelist verified search/AI bots or run behind an approved origin before re-scanning.
- **Empty JS SPA Shells**: CiteReady caps the score at `49` and flags `spa_shell` when raw HTML lacks SSR visible copy. Enable server-side rendering or pre-rendering before expecting AI citation gains.

---

## 3. Deploying the Client Fix-Pack ZIP

Every `fixpack.zip` contains three site-specific files generated from real crawled metadata:

1. **`llms.txt`**: Upload to the website root (`https://domain.com/llms.txt`) as plain UTF-8 text. Verify HTTP `200` and `text/plain` or `text/markdown` content type.
2. **`robots.txt`**: Merge the generated AI crawler directives (`OAI-SearchBot`, `GPTBot`, `ChatGPT-User`, `PerplexityBot`, `Claude-SearchBot`, `ClaudeBot`, `Google-Extended`, `CCBot`) into `/robots.txt` without exposing `/admin` or private staging routes.
3. **`schema.jsonld.html`**: Paste the escaped `<script type="application/ld+json">` block into the global `<head>` template of the client CMS and verify in a JSON-LD validator.

---

## 4. Safe Batch Prospecting & Gmail Draft Workflow

1. Prepare a CSV (`url,email,business_name,contact_name,vertical,city`).
2. Run `PYTHONPATH=src python3 -m citeready batch-outreach --csv ./prospects.csv --out-dir ./outreach_out`.
3. Review `./outreach_out/ranked_prospects.csv` and `./outreach_out/summary.json`. Rows returning `waf_blocked` (HTTP 403/429) or `ssrf_blocked` / `network_error` are isolated without generating fabricated outreach drafts.
4. Preview draft creation commands with `bash launch/create_gmail_drafts.sh --out-dir ./outreach_out`, then pass `--execute` to run `gmail mutate create-draft` for manual review in Gmail Drafts.

---

## 5. Mandatory Client Communication Disclaimer

Always include this exact boundary when presenting WCAG triage findings to clients or prospects:

> Automated WCAG 2.1 Level A/AA checks represent technical readiness triage only (~30-40% automated coverage of WCAG success criteria). This audit is not a legal ADA, Section 508, or European Accessibility Act (EAA) compliance certification and does not replace manual keyboard, screen-reader, or VPAT testing.
