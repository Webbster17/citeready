"""Tier 4 Opaque-Box E2E Tests: 9 End-to-End Real-World User Workloads.

Strictly Python 3.9.6 stdlib only. Zero imports of citeready internals.
"""
from __future__ import annotations

import csv
import email
import io
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
import zipfile

from e2e_tests.fixtures import (
    CiteReadyServer,
    DEFAULT_WEBHOOK_SECRET,
    FixtureSite,
    NetworkTrapProxy,
    PROJECT_ROOT,
    assert_wcag_triage_disclaimer,
    http_json,
    http_request,
    run_cli,
    run_headless_chrome_dom,
    sign_stripe_webhook,
)


def _has_active_plan(payload: dict, plan_id: str = "") -> bool:
    ents = payload.get("entitlements")
    if isinstance(ents, list):
        for ent in ents:
            if isinstance(ent, dict) and str(ent.get("status", "")).lower() in ("active", "trialing"):
                if not plan_id or ent.get("plan_id") == plan_id:
                    return True
        return False
    for key in ("active", "entitled", "has_full_audit"):
        if key in payload:
            return bool(payload[key])
    return False


class TestTier4RealWorldWorkflows(unittest.TestCase):
    """All 9 realistic end-to-end user scenarios defined in TEST_INFRA.md."""

    def test_scenario_01_local_law_firm_paid_audit_purchase_149(self) -> None:
        """Scenario 1: Local Law Firm Paid Audit Purchase ($149 + FixPack ZIP)."""
        with FixtureSite("law_firm_smb_site") as law, CiteReadyServer(require_entitlement=True) as srv:
            # 1. Free preview scan
            st_prev, _, prev = http_json(srv.url("/api/preview-scan"), method="POST", payload={"url": law.url("/")})
            self.assertEqual(st_prev, 200)
            self.assertEqual(len(prev.get("checks") or prev.get("preview_checks") or []), 3)

            # 2. Create audit for buyer
            buyer = "partner@harborviewlaw.test"
            st_a, _, audit = http_json(
                srv.url("/api/audits"),
                method="POST",
                payload={"url": law.url("/"), "email": buyer, "deep": False},
            )
            self.assertEqual(st_a, 201)
            aid = audit["audit_id"]

            # 3. Confirm unentitled pre-payment
            _, _, ent_before = http_json(srv.url(f"/api/entitlements?email={buyer}"))
            self.assertFalse(_has_active_plan(ent_before))
            st_gated, _, _, _ = http_request(srv.url(f"/api/audits/{aid}/fixpack.zip?email={buyer}"))
            self.assertIn(st_gated, (402, 403))

            # 4. Create $149 Checkout session & complete via simulator
            st_c, _, sess = http_json(
                srv.url("/api/checkout/sessions"),
                method="POST",
                payload={"plan_id": "audit_standard", "email": buyer, "client_reference_id": aid},
            )
            self.assertEqual(st_c, 201)
            self.assertEqual(sess["mode"], "local_simulator")
            self.assertIn("14900", json.dumps(sess))
            self.assertIn("payment", json.dumps(sess))

            st_sim, _, _ = http_json(
                srv.url("/api/checkout/simulate-complete"),
                method="POST",
                payload={"session_id": sess["session_id"]},
            )
            self.assertEqual(st_sim, 200)

            # 5. Verify active entitlement + unlocked reports + customized FixPack ZIP
            _, _, ent_after = http_json(srv.url(f"/api/entitlements?email={buyer}"))
            self.assertTrue(_has_active_plan(ent_after, "audit_standard"))

            st_h, _, html_raw, _ = http_request(srv.url(f"/api/audits/{aid}/report.html"))
            st_m, _, md_raw, _ = http_request(srv.url(f"/api/audits/{aid}/report.md"))
            st_z, _, zip_raw, _ = http_request(srv.url(f"/api/audits/{aid}/fixpack.zip?email={buyer}"))
            self.assertEqual(st_h, 200)
            self.assertEqual(st_m, 200)
            self.assertEqual(st_z, 200)

            html_txt = html_raw.decode("utf-8")
            md_txt = md_raw.decode("utf-8")
            self.assertIn("Harborview Law Group", html_txt)
            self.assertIn("Harborview Law Group", md_txt)
            assert_wcag_triage_disclaimer(html_txt)
            assert_wcag_triage_disclaimer(md_txt)

            with zipfile.ZipFile(io.BytesIO(zip_raw)) as zf:
                self.assertIsNone(zf.testzip())
                names = zf.namelist()
                llms_txt = zf.read(next(n for n in names if "llms.txt" in n)).decode("utf-8")
                robots_txt = zf.read(next(n for n in names if "robots" in n)).decode("utf-8")
                jsonld_html = zf.read(next(n for n in names if "jsonld" in n or "schema" in n)).decode("utf-8")
                self.assertIn("Harborview Law Group", llms_txt)
                self.assertIn("GPTBot", robots_txt)
                self.assertIn("Allow: /", robots_txt)
                inner = re.sub(r"^\s*<script[^>]*>|</script>\s*$", "", jsonld_html, flags=re.I | re.S)
                self.assertIn("schema.org", json.dumps(json.loads(inner)))

    def test_scenario_02_boutique_agency_whitelabel_saas_99_mo_portal_and_cancel(self) -> None:
        """Scenario 2: Boutique Agency $99/mo Subscription + Brand + Portal + Cancel."""
        with FixtureSite("medspa_smb_site") as client_site, CiteReadyServer(require_entitlement=True) as srv:
            agency_email = "ops@northstar-agency.test"
            st_c, _, sess = http_json(
                srv.url("/api/checkout/sessions"),
                method="POST",
                payload={"plan_id": "agency_pro_monthly", "email": agency_email},
            )
            self.assertEqual(st_c, 201)
            self.assertIn("9900", json.dumps(sess))
            self.assertIn("subscription", json.dumps(sess))

            st_sim, _, sim_res = http_json(
                srv.url("/api/checkout/simulate-complete"),
                method="POST",
                payload={"session_id": sess["session_id"]},
            )
            self.assertEqual(st_sim, 200)
            _, _, ent = http_json(srv.url(f"/api/entitlements?email={agency_email}"))
            self.assertTrue(_has_active_plan(ent, "agency_pro_monthly"))

            # Customize brand profile
            st_bp, _, bp = http_json(
                srv.url("/api/brand-profile"),
                method="PUT",
                payload={
                    "agency_name": "Northstar Digital",
                    "primary_color": "#0F766E",
                    "logo_url": "https://northstar-agency.test/logo.png",
                    "cta_text": "Book Strategy Call",
                    "cta_url": "https://northstar-agency.test/book",
                },
            )
            self.assertEqual(st_bp, 200)
            self.assertEqual(bp["agency_name"], "Northstar Digital")

            # Run deep client audit & verify white-labeled reports
            st_a, _, audit = http_json(
                srv.url("/api/audits"),
                method="POST",
                payload={"url": client_site.url("/"), "email": agency_email, "deep": True},
            )
            self.assertEqual(st_a, 201)
            aid = audit["audit_id"]
            _, _, h_raw, _ = http_request(srv.url(f"/api/audits/{aid}/report.html"))
            _, _, m_raw, _ = http_request(srv.url(f"/api/audits/{aid}/report.md"))
            html = h_raw.decode("utf-8")
            md = m_raw.decode("utf-8")
            self.assertIn("Northstar Digital", html)
            self.assertIn("#0F766E", html)
            self.assertIn("Book Strategy Call", html)
            self.assertIn("Northstar Digital", md)
            assert_wcag_triage_disclaimer(html)

            # Billing portal session
            cust_id = "cus_northstar_1"
            ents = ent.get("entitlements") or []
            for row in ents:
                if isinstance(row, dict) and (row.get("stripe_customer_id") or row.get("customer_id")):
                    cust_id = row.get("stripe_customer_id") or row.get("customer_id") or cust_id
                    break
            sub_id = ""
            for row in ents:
                if isinstance(row, dict) and (row.get("stripe_subscription_id") or row.get("subscription_id")):
                    sub_id = row.get("stripe_subscription_id") or row.get("subscription_id") or ""
                    break
            self.assertTrue(
                sub_id,
                f"Expected subscription_id / stripe_subscription_id in /api/entitlements: {ent!r}",
            )

            st_p, _, portal = http_json(
                srv.url("/api/billing/portal"),
                method="POST",
                payload={"customer_id": cust_id, "return_url": srv.url("/app")},
            )
            self.assertEqual(st_p, 200)
            self.assertTrue(portal.get("url") or portal.get("portal_url"))

            # Cancel via signed customer.subscription.deleted webhook
            ev_del = {
                "id": "evt_sc2_cancel",
                "type": "customer.subscription.deleted",
                "data": {"object": {"id": sub_id, "customer": cust_id, "status": "canceled"}},
            }
            raw_del = json.dumps(ev_del).encode("utf-8")
            st_wh, _, _ = http_json(
                srv.url("/api/webhooks/stripe"),
                method="POST",
                raw_body=raw_del,
                headers={"Stripe-Signature": sign_stripe_webhook(raw_del, DEFAULT_WEBHOOK_SECRET)},
            )
            self.assertEqual(st_wh, 200)
            _, _, ent_after = http_json(srv.url(f"/api/entitlements?email={agency_email}"))
            self.assertFalse(_has_active_plan(ent_after))

    def test_scenario_03_agency_embed_widget_lead_capture_and_chrome_dom(self) -> None:
        """Scenario 3: Embed Widget Lead Capture (HTTP + Headless Chrome + Follow-Up Audit)."""
        with FixtureSite("plumbing_smb_site") as plumbing, CiteReadyServer() as srv:
            st_w, _, _, _ = http_request(srv.url("/widget"))
            st_js, _, _, _ = http_request(srv.url("/widget.js"))
            self.assertEqual(st_w, 200)
            self.assertEqual(st_js, 200)

            widget_dom = run_headless_chrome_dom(srv.url("/widget"))
            self.assertIn("<input", widget_dom.lower())
            self.assertIn("email", widget_dom.lower())

            st_l, _, lead = http_json(
                srv.url("/api/widget/lead"),
                method="POST",
                payload={
                    "url": plumbing.url("/"),
                    "email": "owner@apexplumbing.test",
                    "agency_slug": "northstar-digital",
                },
            )
            self.assertEqual(st_l, 201)
            self.assertTrue(lead.get("lead_id"))
            self.assertIn("overall_score", lead)

            st_leads, _, leads = http_json(srv.url("/api/leads"))
            self.assertEqual(st_leads, 200)
            self.assertIn("owner@apexplumbing.test", json.dumps(leads))

            app_dom = run_headless_chrome_dom(srv.url("/app"))
            self.assertIn("CiteReady", app_dom)
            self.assertNotIn("{{", app_dom)

            st_a, _, audit = http_json(
                srv.url("/api/audits"),
                method="POST",
                payload={"url": plumbing.url("/"), "email": "ops@northstar-agency.test", "deep": False},
            )
            self.assertEqual(st_a, 201)
            self.assertIn("fix_pack", audit)

    def test_scenario_04_cold_outreach_batch_prospecting_sprint(self) -> None:
        """Scenario 4: Cold Outreach Batch Prospecting Sprint under NetworkTrapProxy."""
        with (
            NetworkTrapProxy() as trap,
            FixtureSite("law_firm_smb_site") as law,
            FixtureSite("optimal_site") as opt,
            FixtureSite("waf_403_site") as waf,
            tempfile.TemporaryDirectory() as tmp,
        ):
            csv_path = Path(tmp) / "prospects.csv"
            csv_path.write_text(
                "url,email,business_name\n"
                f"{opt.url('/')},growth@apexcloud.test,ApexCloud Analytics\n"
                f"{law.url('/')},partner@harborviewlaw.test,Harborview Law Group\n"
                f"{waf.url('/')},sec@wafblocked.test,WAF Blocked Corp\n",
                encoding="utf-8",
            )
            out_dir = Path(tmp) / "sprint_out"
            proc = run_cli(
                ["batch-outreach", "--csv", str(csv_path), "--out-dir", str(out_dir), "--allow-private"],
                db_path=str(Path(tmp) / "sprint.db"),
                env_overrides=trap.env_overlay(),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            trap.assert_no_external_calls()

            emls = list(out_dir.rglob("*.eml"))
            htmls = list(out_dir.rglob("*.html"))
            mds = [m for m in out_dir.rglob("*.md") if "rank" not in m.name.lower() and "summary" not in m.name.lower()]
            self.assertGreaterEqual(len(emls), 2)
            self.assertGreaterEqual(len(htmls), 2)
            self.assertGreaterEqual(len(mds), 2)

            for eml_p in emls:
                msg = email.message_from_bytes(eml_p.read_bytes())
                self.assertTrue(msg.get("To") and msg.get("Subject"))

            law_html = next(h.read_text(encoding="utf-8") for h in htmls if "Harborview" in h.read_text(encoding="utf-8"))
            self.assertIn("style=", law_html)
            self.assertNotIn("| --- |", law_html)
            hits = sum(1 for k in ("gptbot", "claudebot", "llms.txt", "json-ld", "robots.txt", "alt") if k in law_html.lower())
            self.assertGreaterEqual(hits, 2)

            summary_candidates = []
            for pat in ("*rank*", "*summary*", "*opportunity*", "*prospect*", "*index*"):
                for ext in (".json", ".csv", ".md"):
                    summary_candidates.extend(f for f in out_dir.rglob(f"{pat}{ext}") if f.is_file())
            if not summary_candidates:
                for ext in (".json", ".csv"):
                    summary_candidates.extend(f for f in out_dir.rglob(f"*{ext}") if f.is_file())
            seen_summary = []
            for cand in summary_candidates:
                if cand not in seen_summary:
                    seen_summary.append(cand)
            summary_txt = "\n".join(j.read_text(encoding="utf-8", errors="ignore") for j in seen_summary)
            if "Harborview" not in summary_txt or "ApexCloud" not in summary_txt:
                summary_txt = (summary_txt + "\n" + proc.stdout).strip()
            self.assertTrue(summary_txt, "Expected ranking/summary output in batch-outreach out_dir or stdout")
            self.assertIn("Harborview", summary_txt)
            self.assertIn("ApexCloud", summary_txt)
            self.assertTrue("403" in summary_txt or "waf" in summary_txt.lower())
            self.assertLess(summary_txt.find("Harborview"), summary_txt.find("ApexCloud"))

    def test_scenario_05_commercial_assets_grounding_and_safety_rubric(self) -> None:
        """Scenario 5: Commercial Assets, Market Grounding & External Safety Rubric Audit."""
        required_root_files = ("MONETIZATION.md", "LAUNCH_GUIDE.md", "README.md", ".env.example", "requirements.txt")
        for fname in required_root_files:
            p = PROJECT_ROOT / fname
            self.assertTrue(p.exists() and p.stat().st_size > 0, f"Missing {p}")

        monetization = (PROJECT_ROOT / "MONETIZATION.md").read_text(encoding="utf-8")
        for price in ("$149", "$299", "$49", "$99", "$199"):
            self.assertIn(price, monetization)
        assert_wcag_triage_disclaimer(monetization)
        canonical = ("firstpagesage.com", "instantpress.co", "peec.ai", "otterly.ai", "seoptimer.com", "mywebaudit.com", "levelaccess.com", "equalweb.com")
        self.assertGreaterEqual(sum(1 for d in canonical if d in monetization), 6)

        guide = (PROJECT_ROOT / "LAUNCH_GUIDE.md").read_text(encoding="utf-8").lower()
        for item in ("stripe", "gmail", "docs", "canva", "gemini", "rasoliver17@gmail.com"):
            self.assertIn(item, guide)

        env_ex = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
        for k in ("PORT", "HOST", "CITEREADY_DB_PATH", "STRIPE_SECRET_KEY", "STRIPE_WEBHOOK_SECRET", "APP_BASE_URL", "GEMINI_API_KEY", "ALLOW_PRIVATE_NETWORKS"):
            self.assertIn(k, env_ex)
        for prefix in ("sk_live_", "rk_live_", "AIzaSy"):
            self.assertNotIn(prefix, env_ex)

        creatives_dir = PROJECT_ROOT / "launch" / "creatives"
        for svg in creatives_dir.rglob("*.svg"):
            ET.parse(str(svg))
        creatives_all = "\n".join(f.read_text(encoding="utf-8", errors="ignore") for f in creatives_dir.rglob("*") if f.is_file())
        for dim in ("1200x627", "1080x1350", "1080x1920", "1920x1080"):
            self.assertIn(dim, creatives_all)

        for doc in (PROJECT_ROOT / "launch" / "docs").rglob("*.md"):
            txt = doc.read_text(encoding="utf-8")
            self.assertNotIn("<div", txt.lower())
            self.assertNotIn("<table", txt.lower())

        script = PROJECT_ROOT / "launch" / "create_gmail_drafts.sh"
        self.assertEqual(subprocess.run(["bash", "-n", str(script)], capture_output=True).returncode, 0)
        script_txt = script.read_text(encoding="utf-8")
        self.assertIn("gmail mutate create-draft", script_txt)
        for bad in ("mutate send", "send-draft", "sendmail", "smtplib"):
            self.assertNotIn(bad, script_txt)

        launch_dir = PROJECT_ROOT / "launch"
        placeholder_re = re.compile(
            r"(\bTODO\b|\bTBD\b|\bFIXME\b|\[INSERT|\[YOUR[ _]|<YOUR_|LOREM IPSUM|YOUR_COMPANY_HERE|\[COMPANY|\[NAME\]|\[URL\]|\[EMAIL\]|coming soon|\{\{)",
            re.I,
        )
        example_re = re.compile(r"example\.com", re.I)
        for f in launch_dir.rglob("*"):
            if f.is_file() and f.suffix.lower() in (".md", ".html", ".txt", ".csv", ".svg", ".sh"):
                rel = f.relative_to(launch_dir).as_posix()
                content = f.read_text(encoding="utf-8", errors="ignore")
                self.assertIsNone(placeholder_re.search(content), f"Placeholder in {f}")
                if rel.startswith(("emails/", "creatives/")) or rel == "sample_prospects.csv":
                    self.assertIsNone(example_re.search(content), f"example.com found in {f}")

    def test_scenario_06_webhook_replay_tamper_and_idempotency_lifecycle(self) -> None:
        """Scenario 6: Stripe Webhook Replay, Tamper Rejection, Idempotency & Revocation."""
        with CiteReadyServer() as srv:
            email_addr = "founder@solo-seo.test"
            st_c, _, sess = http_json(
                srv.url("/api/checkout/sessions"),
                method="POST",
                payload={"plan_id": "solo_monthly", "email": email_addr},
            )
            self.assertEqual(st_c, 201)

            evt = {
                "id": "evt_idempotency_001",
                "type": "checkout.session.completed",
                "data": {
                    "object": {
                        "id": sess["session_id"],
                        "mode": "subscription",
                        "payment_status": "paid",
                        "customer": "cus_sc6_1",
                        "subscription": "sub_sc6_1",
                        "customer_email": email_addr,
                        "metadata": {"plan_id": "solo_monthly"},
                    }
                },
            }
            raw = json.dumps(evt).encode("utf-8")
            sig = sign_stripe_webhook(raw, DEFAULT_WEBHOOK_SECRET)

            # First delivery + replay
            st1, _, _ = http_json(srv.url("/api/webhooks/stripe"), method="POST", raw_body=raw, headers={"Stripe-Signature": sig})
            st2, _, _ = http_json(srv.url("/api/webhooks/stripe"), method="POST", raw_body=raw, headers={"Stripe-Signature": sig})
            self.assertEqual(st1, 200)
            self.assertEqual(st2, 200)
            _, _, ent_active = http_json(srv.url(f"/api/entitlements?email={email_addr}"))
            self.assertTrue(_has_active_plan(ent_active, "solo_monthly"))

            conn = sqlite3.connect(f"file:{srv.db_path}?mode=ro", uri=True)
            try:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM webhook_events WHERE event_id='evt_idempotency_001'").fetchone()[0], 1)
            finally:
                conn.close()

            # Tampered body & expired timestamp
            st_tamper, _, _ = http_json(srv.url("/api/webhooks/stripe"), method="POST", raw_body=raw + b" ", headers={"Stripe-Signature": sig})
            self.assertEqual(st_tamper, 400)
            expired_sig = sign_stripe_webhook(raw, DEFAULT_WEBHOOK_SECRET, timestamp=int(time.time()) - 400)
            st_exp, _, _ = http_json(srv.url("/api/webhooks/stripe"), method="POST", raw_body=raw, headers={"Stripe-Signature": expired_sig})
            self.assertEqual(st_exp, 400)

            # payment_failed -> deleted
            for ev_id, ev_type, obj in (
                ("evt_sc6_pf", "invoice.payment_failed", {"id": "in_sc6", "customer": "cus_sc6_1", "subscription": "sub_sc6_1"}),
                ("evt_sc6_del", "customer.subscription.deleted", {"id": "sub_sc6_1", "customer": "cus_sc6_1", "status": "canceled"}),
            ):
                b = json.dumps({"id": ev_id, "type": ev_type, "data": {"object": obj}}).encode("utf-8")
                st_u, _, _ = http_json(
                    srv.url("/api/webhooks/stripe"),
                    method="POST",
                    raw_body=b,
                    headers={"Stripe-Signature": sign_stripe_webhook(b, DEFAULT_WEBHOOK_SECRET)},
                )
                self.assertEqual(st_u, 200)
                _, _, ent_now = http_json(srv.url(f"/api/entitlements?email={email_addr}"))
                self.assertFalse(_has_active_plan(ent_now))

    def test_scenario_07_medspa_deep_audit_299_and_cli_export(self) -> None:
        """Scenario 7: Dental/MedSpa Deep Audit Purchase ($299 + CLI export-report)."""
        with FixtureSite("medspa_smb_site") as medspa, tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "medspa_299.db")
            buyer = "director@luminamedspa.test"
            with CiteReadyServer(db_path=db_path, require_entitlement=True) as srv:
                st_a, _, audit = http_json(
                    srv.url("/api/audits"),
                    method="POST",
                    payload={"url": medspa.url("/"), "email": buyer, "deep": True},
                )
                self.assertEqual(st_a, 201)
                aid = audit["audit_id"]
                self.assertEqual(audit["summary_mode"], "deterministic")

                st_c, _, sess = http_json(
                    srv.url("/api/checkout/sessions"),
                    method="POST",
                    payload={"plan_id": "audit_deep", "email": buyer, "client_reference_id": aid},
                )
                self.assertEqual(st_c, 201)
                self.assertIn("29900", json.dumps(sess))
                st_s, _, _ = http_json(
                    srv.url("/api/checkout/simulate-complete"),
                    method="POST",
                    payload={"session_id": sess["session_id"]},
                )
                self.assertEqual(st_s, 200)

            # Export via CLI from same DB
            zip_path = Path(tmp) / "medspa.zip"
            html_path = Path(tmp) / "medspa.html"
            for fmt, out_p in (("zip", zip_path), ("html", html_path)):
                proc = run_cli(["export-report", "--audit-id", aid, "--format", fmt, "--out", str(out_p)], db_path=db_path)
                self.assertEqual(proc.returncode, 0, proc.stderr)
            with zipfile.ZipFile(zip_path) as zf:
                self.assertIsNone(zf.testzip())
                llms = zf.read(next(n for n in zf.namelist() if "llms.txt" in n)).decode("utf-8")
                self.assertIn("Lumina MedSpa", llms)
            assert_wcag_triage_disclaimer(html_path.read_text(encoding="utf-8"))

    def test_scenario_08_agency_scale_199_multi_client_persistence_across_restart(self) -> None:
        """Scenario 8: Agency Scale ($199/mo) Multi-Client Audits & Cross-Restart Persistence."""
        with (
            FixtureSite("law_firm_smb_site") as law,
            FixtureSite("medspa_smb_site") as medspa,
            FixtureSite("plumbing_smb_site") as plumbing,
            tempfile.TemporaryDirectory() as tmp,
        ):
            db_path = str(Path(tmp) / "scale_199.db")
            agency_email = "cto@scaleagency.test"
            audit_ids = []
            with CiteReadyServer(db_path=db_path) as s1:
                st_c, _, sess = http_json(
                    s1.url("/api/checkout/sessions"),
                    method="POST",
                    payload={"plan_id": "agency_scale_monthly", "email": agency_email},
                )
                self.assertEqual(st_c, 201)
                self.assertIn("19900", json.dumps(sess))
                http_json(s1.url("/api/checkout/simulate-complete"), method="POST", payload={"session_id": sess["session_id"]})
                http_json(s1.url("/api/brand-profile"), method="PUT", payload={"agency_name": "ScaleRank Agency"})
                for site in (law, medspa, plumbing):
                    st_a, _, a = http_json(s1.url("/api/audits"), method="POST", payload={"url": site.url("/"), "email": agency_email})
                    self.assertEqual(st_a, 201)
                    audit_ids.append(a["audit_id"])

            with CiteReadyServer(db_path=db_path) as s2:
                _, _, ent = http_json(s2.url(f"/api/entitlements?email={agency_email}"))
                self.assertTrue(_has_active_plan(ent, "agency_scale_monthly"))
                _, _, bp = http_json(s2.url("/api/brand-profile"))
                self.assertEqual(bp["agency_name"], "ScaleRank Agency")
                for aid in audit_ids:
                    st_g, _, got = http_json(s2.url(f"/api/audits/{aid}"))
                    self.assertEqual(st_g, 200)
                    self.assertEqual(got["audit_id"], aid)

    def test_scenario_09_unkeyed_vs_keyed_health_and_offline_trap_resilience(self) -> None:
        """Scenario 9: Unkeyed Deterministic vs Keyed Health & Offline Network-Trap Resilience."""
        with NetworkTrapProxy() as trap, FixtureSite("optimal_site") as site:
            # Phase A: Unkeyed offline run under trap proxy
            with CiteReadyServer(env_overrides=trap.env_overlay()) as s_unkeyed:
                st_h1, _, h1 = http_json(s_unkeyed.url("/api/health"))
                self.assertEqual(st_h1, 200)
                self.assertEqual(h1["stripe_mode"], "local_simulator")
                self.assertEqual(h1["ai_mode"], "deterministic")
                st_a1, _, a1 = http_json(s_unkeyed.url("/api/audits"), method="POST", payload={"url": site.url("/")})
                self.assertEqual(st_a1, 201)
                self.assertEqual(a1["summary_mode"], "deterministic")
            trap.assert_no_external_calls()

            # Phase B: Keyed health & safety-gated simulator + graceful AI fallback under trap
            keyed_env = {
                **trap.env_overlay(),
                "STRIPE_SECRET_KEY": "sk_test_dummy_keyed_health",
                "GEMINI_API_KEY": "AIzaDummyKeyedHealthCheck",
            }
            with CiteReadyServer(env_overrides=keyed_env) as s_keyed:
                st_h2, _, h2 = http_json(s_keyed.url("/api/health"))
                self.assertEqual(st_h2, 200)
                self.assertEqual(h2["stripe_mode"], "stripe_live")
                self.assertEqual(h2["ai_mode"], "gemini")

                st_sim, _, _ = http_json(
                    s_keyed.url("/api/checkout/simulate-complete"),
                    method="POST",
                    payload={"session_id": "cs_blocked"},
                )
                self.assertEqual(st_sim, 403)

                st_a2, _, a2 = http_json(s_keyed.url("/api/audits"), method="POST", payload={"url": site.url("/")})
                self.assertEqual(st_a2, 201)
                self.assertEqual(a2["summary_mode"], "deterministic")


if __name__ == "__main__":
    unittest.main()
