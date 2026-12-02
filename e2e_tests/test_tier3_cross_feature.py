"""Tier 3 Opaque-Box E2E Tests: Pairwise Cross-Feature Integration & Headless Chrome.

Strictly Python 3.9.6 stdlib only. Zero imports of citeready internals.
"""
from __future__ import annotations

import csv
import html as html_lib
import io
import json
from pathlib import Path
import re
import tempfile
import unittest
import zipfile

from e2e_tests.fixtures import (
    CiteReadyServer,
    DEFAULT_WEBHOOK_SECRET,
    FixtureSite,
    PROJECT_ROOT,
    assert_wcag_triage_disclaimer,
    http_json,
    http_request,
    run_cli,
    run_headless_chrome_dom,
    sign_stripe_webhook,
)


class TestTier3CrossFeatureIntegration(unittest.TestCase):
    """Pairwise cross-feature flows across HTTP, CLI, SQLite, Reports & Chrome."""

    def test_t3_01_preview_checkout_simulate_entitlement_unlocked_fixpack(self) -> None:
        """F12 -> F8 -> F7 -> F13 -> F11 continuous payment & unlock flow."""
        with FixtureSite("law_firm_smb_site") as site, CiteReadyServer(require_entitlement=True) as srv:
            st_p, _, prev = http_json(srv.url("/api/preview-scan"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(st_p, 200)
            self.assertEqual(len(prev.get("checks") or prev.get("preview_checks") or []), 3)

            st_a, _, audit = http_json(
                srv.url("/api/audits"),
                method="POST",
                payload={"url": site.url("/"), "email": "buyer@lawfirm.test", "deep": False},
            )
            self.assertEqual(st_a, 201)
            aid = audit["audit_id"]

            st_locked, _, _, _ = http_request(srv.url(f"/api/audits/{aid}/fixpack.zip?email=buyer@lawfirm.test"))
            self.assertIn(st_locked, (402, 403))

            st_c, _, sess = http_json(
                srv.url("/api/checkout/sessions"),
                method="POST",
                payload={"plan_id": "audit_standard", "email": "buyer@lawfirm.test", "client_reference_id": aid},
            )
            self.assertEqual(st_c, 201)
            st_s, _, _ = http_json(
                srv.url("/api/checkout/simulate-complete"),
                method="POST",
                payload={"session_id": sess["session_id"]},
            )
            self.assertEqual(st_s, 200)

            st_zip, _, raw_zip, _ = http_request(srv.url(f"/api/audits/{aid}/fixpack.zip?email=buyer@lawfirm.test"))
            self.assertEqual(st_zip, 200)
            with zipfile.ZipFile(io.BytesIO(raw_zip)) as zf:
                self.assertIsNone(zf.testzip())
                robots = zf.read(next(n for n in zf.namelist() if "robots" in n)).decode("utf-8")
                self.assertIn("GPTBot", robots)
                self.assertIn("Allow: /", robots)

    def test_t3_02_preview_checkout_signed_webhook_unlocks_fixpack(self) -> None:
        """F12 -> F8 -> F9 -> F7 -> F11 explicit HMAC-SHA256 webhook path."""
        with FixtureSite("law_firm_smb_site") as site, CiteReadyServer(require_entitlement=True) as srv:
            _, _, audit = http_json(
                srv.url("/api/audits"),
                method="POST",
                payload={"url": site.url("/"), "email": "whbuyer@lawfirm.test"},
            )
            aid = audit["audit_id"]
            _, _, sess = http_json(
                srv.url("/api/checkout/sessions"),
                method="POST",
                payload={"plan_id": "audit_deep", "email": "whbuyer@lawfirm.test", "client_reference_id": aid},
            )
            event = {
                "id": "evt_t3_02",
                "type": "checkout.session.completed",
                "data": {
                    "object": {
                        "id": sess["session_id"],
                        "mode": "payment",
                        "payment_status": "paid",
                        "customer": "cus_t3_02",
                        "customer_email": "whbuyer@lawfirm.test",
                        "metadata": {"plan_id": "audit_deep"},
                    }
                },
            }
            raw = json.dumps(event).encode("utf-8")
            st_wh, _, _ = http_json(
                srv.url("/api/webhooks/stripe"),
                method="POST",
                raw_body=raw,
                headers={"Stripe-Signature": sign_stripe_webhook(raw, DEFAULT_WEBHOOK_SECRET)},
            )
            self.assertEqual(st_wh, 200)
            st_zip, _, raw_zip, _ = http_request(srv.url(f"/api/audits/{aid}/fixpack.zip?email=whbuyer@lawfirm.test"))
            self.assertEqual(st_zip, 200)
            with zipfile.ZipFile(io.BytesIO(raw_zip)) as zf:
                self.assertIsNone(zf.testzip())
                llms = zf.read(next(n for n in zf.namelist() if "llms.txt" in n)).decode("utf-8")
                self.assertIn("Harborview Law Group", llms)

    def test_t3_03_widget_lead_sqlite_persistence_to_dashboard_across_restart(self) -> None:
        """F14 -> F7 -> F13 lead capture survives server restart."""
        with FixtureSite("plumbing_smb_site") as site, tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "t3_widget.db")
            with CiteReadyServer(db_path=db_path) as s1:
                st, _, lead = http_json(
                    s1.url("/api/widget/lead"),
                    method="POST",
                    payload={"url": site.url("/"), "email": "owner@apexplumb.test", "agency_slug": "northstar"},
                )
                self.assertEqual(st, 201)
                self.assertTrue(lead.get("lead_id"))

            with CiteReadyServer(db_path=db_path) as s2:
                st_l, _, leads = http_json(s2.url("/api/leads"))
                self.assertEqual(st_l, 200)
                serialized = json.dumps(leads)
                self.assertIn("owner@apexplumb.test", serialized)
                self.assertIn(site.base_url, serialized)

    def test_t3_04_brand_profile_to_whitelabel_html_and_md_reports(self) -> None:
        """F13 -> F7 -> F11 custom brand persisted and rendered across HTML & MD."""
        with FixtureSite("law_firm_smb_site") as site, CiteReadyServer() as srv:
            http_json(
                srv.url("/api/brand-profile"),
                method="PUT",
                payload={
                    "agency_name": "Beacon AI Visibility",
                    "primary_color": "#0F766E",
                    "logo_url": "https://beacon.test/logo.svg",
                    "cta_text": "Claim Your Fix Sprint",
                    "cta_url": "https://beacon.test/sprint",
                },
            )
            _, _, audit = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            aid = audit["audit_id"]
            _, _, h_raw, _ = http_request(srv.url(f"/api/audits/{aid}/report.html"))
            _, _, m_raw, _ = http_request(srv.url(f"/api/audits/{aid}/report.md"))
            html = h_raw.decode("utf-8")
            md = m_raw.decode("utf-8")
            self.assertIn("Beacon AI Visibility", html)
            self.assertIn("#0F766E", html)
            self.assertIn("Claim Your Fix Sprint", html)
            self.assertIn("Beacon AI Visibility", md)
            self.assertIn("Harborview Law Group", md)

    def test_t3_05_cli_scan_persists_to_cli_export_report(self) -> None:
        """F15 + F6 + F7 + F11 CLI scan -> DB -> CLI export-report (html/md/zip)."""
        with FixtureSite("law_firm_smb_site") as site, tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "cli_pair.db")
            scan_dir = Path(tmp) / "scan"
            scan_dir.mkdir()
            p_scan = run_cli(
                ["scan", site.url("/"), "--allow-private", "--out-dir", str(scan_dir), "--format", "json"],
                db_path=db_path,
            )
            self.assertEqual(p_scan.returncode, 0, p_scan.stderr)
            files = list(scan_dir.rglob("*.json"))
            audit = json.loads(files[0].read_text(encoding="utf-8") if files else p_scan.stdout)
            aid = audit["audit_id"]

            for fmt in ("html", "md", "zip"):
                out_f = Path(tmp) / f"exported.{fmt}"
                p_exp = run_cli(
                    ["export-report", "--audit-id", aid, "--format", fmt, "--out", str(out_f)],
                    db_path=db_path,
                )
                self.assertEqual(p_exp.returncode, 0, p_exp.stderr)
                self.assertTrue(out_f.exists())
                if fmt == "zip":
                    with zipfile.ZipFile(out_f) as zf:
                        self.assertIsNone(zf.testzip())
                        self.assertTrue(any("Harborview" in zf.read(n).decode("utf-8", errors="ignore") for n in zf.namelist()))
                else:
                    self.assertIn("Harborview", out_f.read_text(encoding="utf-8"))

    def test_t3_06_cli_batch_outreach_cites_real_geo_and_wcag_defects(self) -> None:
        """F16 + F1 + F2 + F5 batch-outreach ranking & real defect citation."""
        with (
            FixtureSite("law_firm_smb_site") as law,
            FixtureSite("optimal_site") as opt,
            FixtureSite("waf_403_site") as waf,
            tempfile.TemporaryDirectory() as tmp,
        ):
            csv_path = Path(tmp) / "sprint.csv"
            csv_path.write_text(
                "url,email,business_name\n"
                f"{opt.url('/')},ops@apexcloud.test,ApexCloud Analytics\n"
                f"{law.url('/')},partner@harborviewlaw.test,Harborview Law Group\n"
                f"{waf.url('/')},sec@wafcorp.test,WAF Blocked Corp\n",
                encoding="utf-8",
            )
            out_dir = Path(tmp) / "out"
            proc = run_cli(
                ["batch-outreach", "--csv", str(csv_path), "--out-dir", str(out_dir), "--allow-private"],
                db_path=str(Path(tmp) / "batch_t3.db"),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            emls = list(out_dir.rglob("*.eml"))
            htmls = list(out_dir.rglob("*.html"))
            mds = list(out_dir.rglob("*.md"))
            self.assertGreaterEqual(len(emls), 2)
            self.assertGreaterEqual(len(htmls), 2)
            self.assertGreaterEqual(len(mds), 2)
            law_html = next(h.read_text(encoding="utf-8") for h in htmls if "Harborview" in h.read_text(encoding="utf-8"))
            self.assertIn("style=", law_html)
            hits = sum(1 for k in ("gptbot", "claudebot", "llms.txt", "json-ld", "robots.txt", "alt") if k in law_html.lower())
            self.assertGreaterEqual(hits, 2)

    def test_t3_07_cli_serve_http_audit_to_cli_export_report(self) -> None:
        """F15 + F13 + F11 HTTP POST /api/audits -> CLI export-report ZIP."""
        with FixtureSite("medspa_smb_site") as site, tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "shared_cli_http.db")
            with CiteReadyServer(db_path=db_path) as srv:
                st, _, audit = http_json(
                    srv.url("/api/audits"),
                    method="POST",
                    payload={"url": site.url("/"), "email": "medspa@lumina.test"},
                )
                self.assertEqual(st, 201)
                aid = audit["audit_id"]

            zip_out = Path(tmp) / "medspa_fixpack.zip"
            p_exp = run_cli(
                ["export-report", "--audit-id", aid, "--format", "zip", "--out", str(zip_out)],
                db_path=db_path,
            )
            self.assertEqual(p_exp.returncode, 0, p_exp.stderr)
            with zipfile.ZipFile(zip_out) as zf:
                self.assertIsNone(zf.testzip())
                llms = zf.read(next(n for n in zf.namelist() if "llms.txt" in n)).decode("utf-8")
                self.assertIn("Lumina MedSpa", llms)

    def test_t3_08_cli_verify_webhook_and_http_webhook_parity(self) -> None:
        """F15 + F9 exact parity between CLI verify-webhook and POST /api/webhooks/stripe."""
        event = {
            "id": "evt_t3_parity",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_t3_parity",
                    "mode": "payment",
                    "payment_status": "paid",
                    "customer_email": "parity@test.dev",
                    "metadata": {"plan_id": "audit_standard"},
                }
            },
        }
        raw = json.dumps(event).encode("utf-8")
        good_sig = sign_stripe_webhook(raw, DEFAULT_WEBHOOK_SECRET)
        bad_sig = good_sig[:-1] + ("0" if good_sig[-1] != "0" else "1")

        with tempfile.TemporaryDirectory() as tmp, CiteReadyServer() as srv:
            pfile = Path(tmp) / "evt.json"
            pfile.write_bytes(raw)
            cli_ok = run_cli(
                ["verify-webhook", "--payload", str(pfile), "--signature", good_sig, "--secret", DEFAULT_WEBHOOK_SECRET]
            )
            st_ok, _, _ = http_json(
                srv.url("/api/webhooks/stripe"),
                method="POST",
                raw_body=raw,
                headers={"Stripe-Signature": good_sig},
            )
            self.assertEqual(cli_ok.returncode, 0)
            self.assertEqual(st_ok, 200)

            cli_bad = run_cli(
                ["verify-webhook", "--payload", str(pfile), "--signature", bad_sig, "--secret", DEFAULT_WEBHOOK_SECRET]
            )
            st_bad, _, _ = http_json(
                srv.url("/api/webhooks/stripe"),
                method="POST",
                raw_body=raw,
                headers={"Stripe-Signature": bad_sig},
            )
            self.assertNotEqual(cli_bad.returncode, 0)
            self.assertEqual(st_bad, 400)

    def test_t3_09_chrome_headless_landing_page_dom_and_pricing(self) -> None:
        """F12 + Chrome 148 DOM verification on /."""
        with CiteReadyServer() as srv:
            dom = run_headless_chrome_dom(srv.url("/"))
            self.assertIn("CiteReady", dom)
            for price in ("$149", "$299", "$49", "$99", "$199"):
                self.assertIn(price, dom)
            self.assertIn("<input", dom.lower())
            for bad_artifact in ("{{", "Lorem ipsum", "TODO", "NaN"):
                self.assertNotIn(bad_artifact, dom)

    def test_t3_10_chrome_headless_agency_dashboard_dom_and_js_init(self) -> None:
        """F13 + Chrome 148 DOM verification on /app after JS fetch init."""
        with FixtureSite("optimal_site") as site, CiteReadyServer() as srv:
            http_json(
                srv.url("/api/brand-profile"),
                method="PUT",
                payload={"agency_name": "Chrome Verify Agency"},
            )
            http_json(
                srv.url("/api/widget/lead"),
                method="POST",
                payload={"url": site.url("/"), "email": "chromelead@test.dev"},
            )
            dom = run_headless_chrome_dom(srv.url("/app"))
            self.assertIn("CiteReady", dom)
            self.assertIn("Chrome Verify Agency", dom)
            self.assertIn("chromelead@test.dev", dom)
            self.assertIn("<form", dom.lower())
            for bad_artifact in ("{{", "Lorem ipsum", "NaN"):
                self.assertNotIn(bad_artifact, dom)

    def test_t3_11_chrome_headless_embed_widget_dom(self) -> None:
        """F14 + Chrome 148 DOM verification on /widget."""
        with CiteReadyServer() as srv:
            dom = run_headless_chrome_dom(srv.url("/widget"))
            self.assertIn("<input", dom.lower())
            self.assertIn("email", dom.lower())
            for bad_artifact in ("{{", "Lorem ipsum", "NaN"):
                self.assertNotIn(bad_artifact, dom)

    def test_t3_12_all_local_script_and_stylesheet_assets_return_200(self) -> None:
        """F12 + F13 + F14 asset integrity check across /, /app, /widget."""
        with CiteReadyServer() as srv:
            for page in ("/", "/app", "/widget"):
                st, _, raw, _ = http_request(srv.url(page))
                self.assertEqual(st, 200)
                html = raw.decode("utf-8")
                refs = re.findall(r'(?:src|href)=["\'](/[^"\']+)["\']', html)
                for ref in refs:
                    if ref.startswith("/api/"):
                        continue
                    st_a, _, _, _ = http_request(srv.url(ref))
                    self.assertEqual(st_a, 200, f"Asset {ref} referenced on {page} returned {st_a}")
            st_wj, _, _, _ = http_request(srv.url("/widget.js"))
            self.assertEqual(st_wj, 200)

    def test_t3_13_fetcher_redirects_propagate_final_url_to_fixpack(self) -> None:
        """F1 + F6 redirect destination metadata drives generated FixPack."""
        with FixtureSite("redirect_site") as site, CiteReadyServer() as srv:
            st, _, audit = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/start")})
            self.assertEqual(st, 201)
            self.assertTrue(audit["final_url"].endswith("/final"))
            self.assertIn("Final Destination", json.dumps(audit["fix_pack"]))

    def test_t3_14_pillars_to_synthesizer_to_html_and_md_reports(self) -> None:
        """F2-F5 -> F10 -> F11 defects propagate into summary and client reports."""
        with FixtureSite("wcag_broken_site") as site, CiteReadyServer() as srv:
            _, _, audit = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertTrue(audit["top_defects"])
            self.assertTrue(audit["executive_summary"])
            _, _, h_raw, _ = http_request(srv.url(f"/api/audits/{audit['audit_id']}/report.html"))
            _, _, m_raw, _ = http_request(srv.url(f"/api/audits/{audit['audit_id']}/report.md"))
            snippet = audit["executive_summary"][:35]
            self.assertIn(snippet, html_lib.unescape(h_raw.decode("utf-8")))
            self.assertIn(snippet, m_raw.decode("utf-8"))
            assert_wcag_triage_disclaimer(h_raw.decode("utf-8"))

    def test_t3_15_portal_plus_subscription_deleted_revokes_gated_zip(self) -> None:
        """F8 + F9 + F7 + F11 portal creation + webhook deletion revokes download."""
        with FixtureSite("optimal_site") as site, CiteReadyServer(require_entitlement=True) as srv:
            _, _, audit = http_json(
                srv.url("/api/audits"),
                method="POST",
                payload={"url": site.url("/"), "email": "portal@agency.test"},
            )
            ev_create = {
                "id": "evt_t3_sub_create",
                "type": "checkout.session.completed",
                "data": {
                    "object": {
                        "id": "cs_t3_sub",
                        "mode": "subscription",
                        "payment_status": "paid",
                        "customer": "cus_t3_portal",
                        "subscription": "sub_t3_portal",
                        "customer_email": "portal@agency.test",
                        "metadata": {"plan_id": "agency_pro_monthly"},
                    }
                },
            }
            r1 = json.dumps(ev_create).encode("utf-8")
            http_json(
                srv.url("/api/webhooks/stripe"),
                method="POST",
                raw_body=r1,
                headers={"Stripe-Signature": sign_stripe_webhook(r1, DEFAULT_WEBHOOK_SECRET)},
            )
            st_p, _, portal = http_json(
                srv.url("/api/billing/portal"),
                method="POST",
                payload={"customer_id": "cus_t3_portal", "return_url": srv.url("/app")},
            )
            self.assertEqual(st_p, 200)
            self.assertTrue(portal.get("url") or portal.get("portal_url"))

            ev_del = {
                "id": "evt_t3_sub_del",
                "type": "customer.subscription.deleted",
                "data": {"object": {"id": "sub_t3_portal", "customer": "cus_t3_portal", "status": "canceled"}},
            }
            r2 = json.dumps(ev_del).encode("utf-8")
            http_json(
                srv.url("/api/webhooks/stripe"),
                method="POST",
                raw_body=r2,
                headers={"Stripe-Signature": sign_stripe_webhook(r2, DEFAULT_WEBHOOK_SECRET)},
            )
            st_zip, _, _, _ = http_request(
                srv.url(f"/api/audits/{audit['audit_id']}/fixpack.zip?email=portal@agency.test")
            )
            self.assertIn(st_zip, (402, 403))

    def test_t3_16_entitlement_isolation_between_distinct_emails(self) -> None:
        """F7 + F8 + F11 paying user A unlocks ZIP while unpaid user B stays gated."""
        with FixtureSite("optimal_site") as site, CiteReadyServer(require_entitlement=True) as srv:
            _, _, a_paid = http_json(
                srv.url("/api/audits"),
                method="POST",
                payload={"url": site.url("/"), "email": "paid@user.test"},
            )
            _, _, a_free = http_json(
                srv.url("/api/audits"),
                method="POST",
                payload={"url": site.url("/"), "email": "unpaid@user.test"},
            )
            _, _, sess = http_json(
                srv.url("/api/checkout/sessions"),
                method="POST",
                payload={"plan_id": "audit_standard", "email": "paid@user.test"},
            )
            http_json(
                srv.url("/api/checkout/simulate-complete"),
                method="POST",
                payload={"session_id": sess["session_id"]},
            )
            st_ok, _, _, _ = http_request(srv.url(f"/api/audits/{a_paid['audit_id']}/fixpack.zip?email=paid@user.test"))
            st_no, _, _, _ = http_request(srv.url(f"/api/audits/{a_free['audit_id']}/fixpack.zip?email=unpaid@user.test"))
            self.assertEqual(st_ok, 200)
            self.assertIn(st_no, (402, 403))

    def test_t3_17_sample_prospects_csv_compatible_with_create_gmail_drafts(self) -> None:
        """F16 + F17 launch/sample_prospects.csv schema aligns with outreach pipeline."""
        csv_path = PROJECT_ROOT / "launch" / "sample_prospects.csv"
        script_path = PROJECT_ROOT / "launch" / "create_gmail_drafts.sh"
        with csv_path.open("r", encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
        self.assertGreaterEqual(len(rows), 3)
        for r in rows:
            self.assertTrue(r.get("url") and r.get("email"))
        script_text = script_path.read_text(encoding="utf-8")
        self.assertIn("gmail mutate create-draft", script_text)

    def test_t3_18_pricing_and_wcag_consistency_across_landing_and_docs(self) -> None:
        """F12 + F17 + F18 + F5 consistent pricing across web/docs & WCAG disclaimer in docs."""
        with CiteReadyServer() as srv:
            _, _, raw, _ = http_request(srv.url("/"))
            landing = raw.decode("utf-8")
        monetization = (PROJECT_ROOT / "MONETIZATION.md").read_text(encoding="utf-8")
        for doc in (landing, monetization):
            for price in ("$149", "$299", "$49", "$99", "$199"):
                self.assertIn(price, doc)
        assert_wcag_triage_disclaimer(monetization)

    def test_t3_19_brand_profile_restart_persistence_updates_new_report(self) -> None:
        """F13 + F7 + F11 brand profile survives restart and brands subsequent reports."""
        with FixtureSite("optimal_site") as site, tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "brand_restart.db")
            with CiteReadyServer(db_path=db_path) as s1:
                st_p, _, _ = http_json(
                    s1.url("/api/brand-profile"),
                    method="PUT",
                    payload={"agency_name": "Restart Brand Studio", "primary_color": "#7C3AED"},
                )
                self.assertEqual(st_p, 200)

            with CiteReadyServer(db_path=db_path) as s2:
                _, _, audit = http_json(s2.url("/api/audits"), method="POST", payload={"url": site.url("/")})
                _, _, h_raw, _ = http_request(s2.url(f"/api/audits/{audit['audit_id']}/report.html"))
                html = h_raw.decode("utf-8")
                self.assertIn("Restart Brand Studio", html)
                self.assertIn("#7C3AED", html)


if __name__ == "__main__":
    unittest.main()
