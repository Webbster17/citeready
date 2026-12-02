from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
from dataclasses import dataclass
from typing import Any, Dict, List

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from citeready.db import Database, DatabaseError


@dataclass
class _MockCheck:
    id: str
    pillar: str
    title: str
    status: str
    score: int
    weight: float
    evidence: str
    recommendation: str


@dataclass
class _MockFixPack:
    llms_txt: str
    robots_txt_patch: str
    json_ld: Dict[str, Any]
    json_ld_html: str


@dataclass
class _MockAuditResult:
    audit_id: str
    url: str
    final_url: str
    http_status: int
    ttfb_ms: int
    overall_score: int
    grade: str
    pillar_scores: Dict[str, int]
    checks: List[_MockCheck]
    top_defects: List[str]
    signals: Dict[str, Any]
    fix_pack: _MockFixPack
    executive_summary: str
    summary_mode: str
    disclaimer: str
    created_at: str


class TestDatabaseM2(unittest.TestCase):
    def test_schema_pragmas_and_nested_directory_creation(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            nested_path = os.path.join(tmpdir, "nested", "dir", "citeready.db")
            db = Database(nested_path)
            try:
                self.assertTrue(os.path.exists(nested_path))
                self.assertEqual(db.get_schema_version(), 1)

                jm = db.fetchone("PRAGMA journal_mode;")
                fk = db.fetchone("PRAGMA foreign_keys;")
                bt = db.fetchone("PRAGMA busy_timeout;")
                self.assertEqual(jm[0].lower(), "wal")
                self.assertEqual(fk[0], 1)
                self.assertEqual(bt[0], 5000)

                # Default brand profile should be seeded idempotently
                default_bp = db.get_brand_profile("default")
                self.assertIsNotNone(default_bp)
                self.assertEqual(default_bp["agency_name"], "CiteReady")
            finally:
                db.close()

            # Re-opening existing DB is idempotent
            db2 = Database.from_config({"db_path": nested_path})
            try:
                self.assertEqual(db2.get_schema_version(), 1)
            finally:
                db2.close()

    def test_duck_typed_audits_save_get_list_and_upsert(self) -> None:
        db = Database(":memory:")
        try:
            dc_audit = _MockAuditResult(
                audit_id="aud_dc_001",
                url="https://acme-dental.example",
                final_url="https://acme-dental.example/",
                http_status=200,
                ttfb_ms=142,
                overall_score=68,
                grade="D",
                pillar_scores={"geo": 45, "seo": 80, "conversion": 72, "wcag": 75},
                checks=[
                    _MockCheck(
                        id="geo_llms",
                        pillar="geo",
                        title="Missing /llms.txt",
                        status="fail",
                        score=0,
                        weight=1.5,
                        evidence="GET /llms.txt returned 404",
                        recommendation="Publish /llms.txt at site root",
                    )
                ],
                top_defects=["Missing /llms.txt"],
                signals={"word_count": 420},
                fix_pack=_MockFixPack(
                    llms_txt="# Acme Dental",
                    robots_txt_patch="User-agent: GPTBot\nAllow: /",
                    json_ld={"@type": "Dentist"},
                    json_ld_html='<script type="application/ld+json">{}</script>',
                ),
                executive_summary="Summary text",
                summary_mode="deterministic",
                disclaimer="Automated WCAG triage ~30-40%.",
                created_at="2026-11-25T10:00:00Z",
            )
            saved = db.save_audit(dc_audit, customer_email="  Alice@Example.COM ")
            self.assertEqual(saved["audit_id"], "aud_dc_001")
            self.assertEqual(saved["customer_email"], "alice@example.com")
            self.assertEqual(saved["pillar_scores"]["geo"], 45)
            self.assertEqual(saved["checks"][0]["id"], "geo_llms")
            self.assertEqual(saved["fix_pack"]["json_ld"]["@type"], "Dentist")

            # Upsert without customer_email preserves existing customer_email
            dc_audit.overall_score = 74
            updated = db.save_audit(dc_audit)
            self.assertEqual(updated["overall_score"], 74)
            self.assertEqual(updated["customer_email"], "alice@example.com")

            # Raw dict without audit_id or created_at generates defaults
            dict_saved = db.save_audit(
                {
                    "url": "https://beta-law.example",
                    "overall_score": 88,
                    "grade": "B",
                    "pillar_scores": {"geo": 90, "seo": 88, "conversion": 85, "wcag": 90},
                    "customer_email": "bob@example.com",
                }
            )
            self.assertTrue(dict_saved["audit_id"].startswith("aud_"))
            self.assertTrue(dict_saved["created_at"].endswith("Z"))

            alice_audits = db.list_audits(customer_email="ALICE@example.com")
            self.assertEqual(len(alice_audits), 1)
            self.assertEqual(alice_audits[0]["audit_id"], "aud_dc_001")
        finally:
            db.close()

    def test_leads_and_brand_profiles(self) -> None:
        db = Database(":memory:")
        try:
            lead = db.create_lead(
                url="https://prospect.example",
                email="  Founder@Prospect.COM ",
                agency_slug="acme-agency",
                overall_score=54,
                grade="F",
                top_defects=["GPTBot blocked", "No above-fold CTA"],
                source="widget",
            )
            self.assertEqual(lead["email"], "founder@prospect.com")
            self.assertEqual(lead["top_defects"], ["GPTBot blocked", "No above-fold CTA"])

            with self.assertRaises(ValueError):
                db.create_lead(url="https://x.com", email="not-an-email")
            with self.assertRaises(ValueError):
                db.create_lead(url="https://x.com", email="a@b.com", source="invalid")

            # Fallback to default brand profile if slug missing
            fallback = db.get_brand_profile("nonexistent", fallback_to_default=True)
            self.assertIsNotNone(fallback)
            self.assertEqual(fallback["agency_slug"], "default")

            # Partial brand profile update preserves untouched fields
            db.upsert_brand_profile(
                {
                    "agency_slug": "acme-agency",
                    "agency_name": "Acme Growth",
                    "accent_color": "#10B981",
                    "contact_email": "Team@Acme.IO",
                }
            )
            partial = db.upsert_brand_profile(
                agency_slug="acme-agency", cta_text="Book Free AI Audit"
            )
            self.assertEqual(partial["agency_name"], "Acme Growth")
            self.assertEqual(partial["accent_color"], "#10B981")
            self.assertEqual(partial["contact_email"], "team@acme.io")
            self.assertEqual(partial["cta_text"], "Book Free AI Audit")
        finally:
            db.close()

    def test_webhook_idempotency_concurrency_and_tx_rollback(self) -> None:
        db = Database(":memory:")
        try:
            # 10 threads race to claim the same event_id
            results: List[bool] = []
            lock = threading.Lock()
            barrier = threading.Barrier(10)

            def _worker() -> None:
                barrier.wait()
                claimed, _ = db.claim_webhook_event(
                    event_id="evt_race_123",
                    event_type="checkout.session.completed",
                    livemode=False,
                    payload={"id": "evt_race_123"},
                    signature_verified=True,
                )
                with lock:
                    results.append(claimed)

            threads = [threading.Thread(target=_worker) for _ in range(10)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(results.count(True), 1)
            self.assertEqual(results.count(False), 9)

            # Exception inside outer transaction rolls back webhook claim cleanly
            with self.assertRaises(RuntimeError):
                with db.transaction(immediate=True):
                    claimed, _ = db.claim_webhook_event(
                        event_id="evt_rollback_456",
                        event_type="invoice.payment_failed",
                        payload={"id": "evt_rollback_456"},
                        signature_verified=True,
                    )
                    self.assertTrue(claimed)
                    raise RuntimeError("Simulated mid-webhook failure")

            self.assertIsNone(db.webhook_events.get("evt_rollback_456"))
        finally:
            db.close()

    def test_entitlements_credits_and_subscription_convergence(self) -> None:
        db = Database(":memory:")
        try:
            # One-time credit grant
            db.upsert_entitlement(
                customer_email="Buyer@Example.com",
                plan_id="audit_standard",
                grant_type="one_time",
                status="active",
                features=["full_audit", "fix_pack"],
                credits_remaining=1,
                source_session_id="cs_one_1",
            )
            # Duplicate upsert on same source_session_id does not duplicate row
            db.upsert_entitlement(
                customer_email="buyer@example.com",
                plan_id="audit_standard",
                grant_type="one_time",
                status="active",
                features=["full_audit", "fix_pack"],
                credits_remaining=1,
                source_session_id="cs_one_1",
            )
            self.assertEqual(len(db.get_entitlements("buyer@example.com")), 1)
            self.assertTrue(db.has_active_entitlement("BUYER@EXAMPLE.COM", "fix_pack"))
            self.assertTrue(db.entitlements.consume_credit("buyer@example.com", "full_audit"))
            self.assertFalse(db.entitlements.consume_credit("buyer@example.com", "full_audit"))
            self.assertFalse(db.has_active_entitlement("buyer@example.com", "full_audit"))

            # Subscription convergence on stripe_subscription_id
            db.upsert_entitlement(
                customer_email="agency@example.com",
                plan_id="agency_pro_monthly",
                grant_type="subscription",
                status="active",
                features=["full_audit", "white_label"],
                stripe_customer_id="cus_ag_1",
                stripe_subscription_id="sub_ag_1",
                credits_remaining=None,
                source_session_id="cs_sub_1",
            )
            # Update without email preserves existing customer_email
            db.upsert_entitlement(
                customer_email="",
                plan_id="agency_pro_monthly",
                grant_type="subscription",
                status="trialing",
                features=["full_audit", "white_label"],
                stripe_customer_id="cus_ag_1",
                stripe_subscription_id="sub_ag_1",
                credits_remaining=None,
            )
            ents = db.get_entitlements("agency@example.com")
            self.assertEqual(len(ents), 1)
            self.assertEqual(ents[0]["status"], "trialing")
            self.assertTrue(db.entitlements.consume_credit("agency@example.com", "white_label"))
            self.assertTrue(db.has_active_entitlement("agency@example.com", "white_label"))

            # Fail-closed empty features=[] vs explicit wildcard ["*"]
            db.upsert_entitlement(
                customer_email="empty-features@example.com",
                plan_id="custom_empty",
                grant_type="one_time",
                status="active",
                features=[],
                credits_remaining=1,
                source_session_id="cs_empty_feat_1",
            )
            self.assertFalse(
                db.has_active_entitlement("empty-features@example.com", "full_audit")
            )
            self.assertFalse(
                db.has_active_entitlement("empty-features@example.com", "multi_brand")
            )
            self.assertFalse(
                db.entitlements.consume_credit("empty-features@example.com", "full_audit")
            )

            db.upsert_entitlement(
                customer_email="wildcard@example.com",
                plan_id="custom_wildcard",
                grant_type="subscription",
                status="active",
                features=["*"],
                stripe_subscription_id="sub_wildcard_1",
                credits_remaining=None,
            )
            self.assertTrue(
                db.has_active_entitlement("wildcard@example.com", "full_audit")
            )
            self.assertTrue(
                db.has_active_entitlement("wildcard@example.com", "multi_brand")
            )
        finally:
            db.close()

    def test_concurrent_file_backed_wal_stress(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "stress.db")
            db = Database(db_path)
            errors: List[Exception] = []
            lock = threading.Lock()

            def _stress_worker(idx: int) -> None:
                try:
                    for j in range(5):
                        db.save_audit(
                            {
                                "url": f"https://site-{idx}-{j}.example",
                                "overall_score": 50 + j,
                                "grade": "C",
                            },
                            customer_email=f"user{idx}@example.com",
                        )
                        db.create_lead(
                            url=f"https://site-{idx}-{j}.example",
                            email=f"lead{idx}_{j}@example.com",
                            source="preview",
                        )
                        db.upsert_entitlement(
                            customer_email=f"user{idx}@example.com",
                            plan_id="solo_monthly",
                            grant_type="subscription",
                            status="active",
                            features=["full_audit"],
                            stripe_subscription_id=f"sub_stress_{idx}",
                        )
                        _ = db.has_active_entitlement(f"user{idx}@example.com")
                except Exception as exc:
                    with lock:
                        errors.append(exc)

            try:
                threads = [
                    threading.Thread(target=_stress_worker, args=(i,))
                    for i in range(16)
                ]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()

                self.assertEqual(errors, [])
                self.assertEqual(len(db.list_audits(limit=200)), 80)
                self.assertEqual(len(db.list_leads(limit=200)), 80)
            finally:
                db.close()

            with self.assertRaises(DatabaseError):
                db.execute("SELECT 1")


if __name__ == "__main__":
    unittest.main()
