# CiteReady Manual Launch Guide (`rasoliver17@gmail.com`)

CiteReady is fully built, tested locally, and safeguarded against accidental live emails or charges. Follow these concise manual steps to connect your live accounts and launch.

---

## 1. Local Environment & Verification

1. Copy the environment template:
   ```bash
   cp .env.example .env
   ```
2. Verify Python 3.9.6+ and run both test suites from the repository root:
   ```bash
   PYTHONPATH=src python3 -m unittest discover -s tests -v
   python3 -m unittest discover -s e2e_tests -v
   ```
3. Start the server locally and inspect the UI:
   ```bash
   PYTHONPATH=src python3 -m citeready serve --host 127.0.0.1 --port 8765
   ```
   Open `http://127.0.0.1:8765/` (landing page & 3-check preview), `http://127.0.0.1:8765/app` (agency dashboard), and `http://127.0.0.1:8765/api/health`.

---

## 2. Stripe Account, API Keys, Webhooks & Payouts

Until `STRIPE_SECRET_KEY` is configured, CiteReady runs safely in `local_simulator` mode. To accept real `$149` / `$299` audits and `$49` / `$99` / `$199` monthly subscriptions:

1. Sign in to the Stripe Dashboard (`https://dashboard.stripe.com`) under `rasoliver17@gmail.com`.
2. Complete business verification and bank payout onboarding under **Settings -> Payouts**.
3. Copy your **Secret Key** (Test key first, then Live key when ready) into `STRIPE_SECRET_KEY` in `.env` (never commit `.env`).
4. Under **Developers -> Webhooks -> Add endpoint**, set the Endpoint URL to `<APP_BASE_URL>/api/webhooks/stripe` and subscribe to:
   - `checkout.session.completed`
   - `checkout.session.async_payment_succeeded`
   - `customer.subscription.created`
   - `customer.subscription.updated`
   - `customer.subscription.deleted`
   - `invoice.payment_failed`
   - `invoice.payment_succeeded`
5. Copy the endpoint **Signing secret** into `STRIPE_WEBHOOK_SECRET` in `.env`.
6. Verify webhook HMAC verification locally using the CLI:
   ```bash
   PYTHONPATH=src python3 -m citeready verify-webhook --payload ./sample_event.json --signature "t=...,v1=..." --secret "$STRIPE_WEBHOOK_SECRET"
   ```

---

## 3. Optional `GEMINI_API_KEY` Setup

CiteReady generates 100% deterministic executive summaries out of the box. To enable optional Gemini `v1/interactions` synthesis:

1. Sign in to Google AI Studio (`https://aistudio.google.com/`) with `rasoliver17@gmail.com` and create an API key.
2. Add `GEMINI_API_KEY` and `GEMINI_MODEL=gemini-4-hydrogen` (or `gemini-3.5-flash-lite`) to `.env`.
3. Restart `citeready serve` and confirm `/api/health` reports `"ai_mode": "gemini"`.

---

## 4. Batch Prospecting & Gmail Draft Approval (`rasoliver17@gmail.com`)

CiteReady never sends outbound email automatically. All outreach is generated as `.eml`, inline-CSS `.html`, and `.md` drafts for your manual review:

1. Prepare a real prospect CSV (`url,email,business_name,contact_name,vertical,city`) modeled after `launch/sample_prospects.csv`.
2. Run batch scanning and draft generation:
   ```bash
   PYTHONPATH=src python3 -m citeready batch-outreach --csv ./my_prospects.csv --out-dir ./outreach_drafts
   ```
3. Inspect `./outreach_drafts/ranked_prospects.csv`, `./outreach_drafts/summary.json`, and the generated `.html` / `.md` drafts.
4. Preview the draft creation commands (dry-run by default), then create Gmail drafts for `rasoliver17@gmail.com`:
   ```bash
   bash launch/create_gmail_drafts.sh --out-dir ./outreach_drafts
   bash launch/create_gmail_drafts.sh --out-dir ./outreach_drafts --execute
   ```
   *(This script invokes `gmail mutate create-draft` only.)*
5. Open **Gmail Drafts** (`https://mail.google.com/#drafts`) signed in as `rasoliver17@gmail.com`, verify every recipient, score, and link, and click **Send** manually on each approved message.

---

## 5. Importing Commercial Docs into Google Docs (`gdocs`)

The Markdown documents in `launch/docs/` are formatted cleanly for Google Docs import (no raw HTML tables or unsupported syntax):

```bash
gdocs mutate import-md launch/docs/pitch_deck.md --title "CiteReady Agency Pitch Deck" --auto-fit-tables
gdocs mutate import-md launch/docs/pricing_sheet.md --title "CiteReady Pricing & Deliverables Sheet" --auto-fit-tables
gdocs mutate import-md launch/docs/audit_sop.md --title "CiteReady Audit & Fix-Pack SOP" --auto-fit-tables
```

Open each returned Google Docs URL to review formatting and share with clients.

---

## 6. Importing Social Creatives into Canva

1. Review all four vector sizes in `launch/creatives/preview_gallery.html` (`1200x627`, `1080x1350`, `1080x1920`, `1920x1080`).
2. Upload the `.svg` files from `launch/creatives/` directly into Canva (`https://www.canva.com`) to customize logos/photography, or authenticate the Canva CLI (`canva login`) and map `launch/creatives/canva_bulk_matrix.csv` to a Canva Brand Template via `canva-bulk-create`.
3. Manually publish the approved posts from `launch/social/` to Product Hunt, LinkedIn, X, and Reddit/Indie Hackers.

---

## 7. Production Deployment Checklist

1. Provision a Linux VPS or cloud container running Python 3.9.6+.
2. Put Caddy or Nginx with TLS in front of `127.0.0.1:8765`.
3. Set production environment flags in `.env`:
   - `APP_BASE_URL=https://app.citeready.io` (your live HTTPS domain)
   - `ALLOW_PRIVATE_NETWORKS=0` (strict SSRF protection)
   - `CITEREADY_REQUIRE_ENTITLEMENT=1` (gates `/fixpack.zip` behind paid Stripe entitlements)
4. Schedule daily SQLite backups:
   ```bash
   sqlite3 ./data/citeready.db ".backup ./backups/citeready_$(date +%F).db"
   ```
