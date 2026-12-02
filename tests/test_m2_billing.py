from __future__ import annotations

import io
import json
import os
import sys
import unittest
import urllib.error
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from citeready.billing import (
    PLANS,
    SIMULATOR_WEBHOOK_SECRET,
    SimulatorDisabledError,
    StripeAPIError,
    StripeService,
    UnknownPlanError,
    WebhookSignatureError,
    get_plan,
    list_plans,
)
from citeready.db import Database


class _FakeHTTPResponse:
    def __init__(self, body_dict: dict) -> None:
        self._raw = json.dumps(body_dict).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


class TestBillingM2(unittest.TestCase):
    def test_plan_catalog_and_defensive_copy(self) -> None:
        plans = list_plans()
        self.assertEqual(
            [p["id"] for p in plans],
            [
                "audit_standard",
                "audit_deep",
                "solo_monthly",
                "agency_pro_monthly",
                "agency_scale_monthly",
            ],
        )
        self.assertEqual(PLANS["audit_standard"]["unit_amount"], 14900)
        self.assertEqual(PLANS["audit_deep"]["unit_amount"], 29900)
        self.assertEqual(PLANS["solo_monthly"]["unit_amount"], 4900)
        self.assertEqual(PLANS["agency_pro_monthly"]["unit_amount"], 9900)
        self.assertEqual(PLANS["agency_scale_monthly"]["unit_amount"], 19900)

        copy_plan = get_plan("audit_standard")
        copy_plan["features"].append("mutated")
        self.assertNotIn("mutated", PLANS["audit_standard"]["features"])

        with self.assertRaises(UnknownPlanError):
            get_plan("nonexistent_plan")

    def test_checkout_form_payloads_offline_spy(self) -> None:
        captured_requests = []

        def _fake_transport(req, timeout=15.0):
            captured_requests.append(req)
            parsed = urllib.parse.parse_qs(req.data.decode("utf-8"))
            mode = parsed["mode"][0]
            return _FakeHTTPResponse(
                {
                    "id": f"cs_test_{mode}",
                    "url": f"https://checkout.stripe.com/c/pay/cs_test_{mode}",
                    "customer": "cus_live_123",
                }
            )

        db = Database(":memory:")
        try:
            svc = StripeService(
                {
                    "STRIPE_SECRET_KEY": "sk_test_fake_123456",
                    "STRIPE_WEBHOOK_SECRET": "whsec_live_test_123",
                    "APP_BASE_URL": "https://app.citeready.example",
                },
                db,
                transport=_fake_transport,
            )
            self.assertEqual(svc.stripe_mode, "stripe_live")
            self.assertEqual(svc.key_tier, "test")

            # One-time payment MUST NOT include recurring or subscription_data
            one_time = svc.create_checkout_session(
                "audit_standard",
                "Alice@Example.COM",
                client_reference_id="aud_123",
            )
            self.assertEqual(one_time["mode"], "stripe_live")
            self.assertEqual(one_time["session_id"], "cs_test_payment")

            req1 = captured_requests[0]
            self.assertEqual(
                req1.full_url, "https://api.stripe.com/v1/checkout/sessions"
            )
            self.assertEqual(
                req1.get_header("Content-type"), "application/x-www-form-urlencoded"
            )
            self.assertEqual(
                req1.get_header("Authorization"), "Bearer sk_test_fake_123456"
            )
            raw_form_1 = req1.data.decode("utf-8")
            form_1 = urllib.parse.parse_qs(raw_form_1)
            self.assertEqual(form_1["mode"], ["payment"])
            self.assertEqual(form_1["line_items[0][price_data][unit_amount]"], ["14900"])
            self.assertEqual(
                form_1["payment_intent_data[metadata][plan_id]"], ["audit_standard"]
            )
            self.assertNotIn("line_items[0][price_data][recurring][interval]", form_1)
            self.assertNotIn("subscription_data[metadata][plan_id]", form_1)
            self.assertIn("%7BCHECKOUT_SESSION_ID%7D", raw_form_1)

            # Subscription mode MUST include recurring[interval]=month & subscription_data
            sub = svc.create_checkout_session(
                "agency_pro_monthly",
                "agency@example.com",
            )
            self.assertEqual(sub["session_id"], "cs_test_subscription")
            form_2 = urllib.parse.parse_qs(captured_requests[1].data.decode("utf-8"))
            self.assertEqual(form_2["mode"], ["subscription"])
            self.assertEqual(
                form_2["line_items[0][price_data][recurring][interval]"], ["month"]
            )
            self.assertEqual(
                form_2["subscription_data[metadata][plan_id]"], ["agency_pro_monthly"]
            )
            self.assertNotIn("payment_intent_data[metadata][plan_id]", form_2)

            # Simulator MUST be disabled when STRIPE_SECRET_KEY is configured
            with self.assertRaises(SimulatorDisabledError):
                svc.simulate_checkout_completion("cs_test_payment")
        finally:
            db.close()

    def test_billing_portal_and_stripe_api_error_handling(self) -> None:
        def _ok_portal_transport(req, timeout=15.0):
            return _FakeHTTPResponse(
                {
                    "id": "bps_test_999",
                    "object": "billing_portal.session",
                    "url": "https://billing.stripe.com/session/bps_test_999",
                }
            )

        def _err_transport(req, timeout=15.0):
            body = json.dumps(
                {
                    "error": {
                        "type": "invalid_request_error",
                        "code": "resource_missing",
                        "param": "customer",
                        "message": "No such customer: cus_bad",
                    }
                }
            ).encode("utf-8")
            raise urllib.error.HTTPError(
                req.full_url, 404, "Not Found", {}, io.BytesIO(body)
            )

        db = Database(":memory:")
        try:
            sim_svc = StripeService({"STRIPE_SECRET_KEY": "sk_test_placeholder"}, db)
            self.assertEqual(sim_svc.stripe_mode, "local_simulator")
            sim_portal = sim_svc.create_billing_portal_session("cus_sim_1")
            self.assertTrue(sim_portal["portal_session_id"].startswith("bps_sim_"))
            self.assertEqual(sim_portal["mode"], "local_simulator")

            live_svc = StripeService(
                {"STRIPE_SECRET_KEY": "sk_test_real_abc"},
                db,
                transport=_ok_portal_transport,
            )
            live_portal = live_svc.create_billing_portal_session("cus_live_1")
            self.assertEqual(live_portal["id"], "bps_test_999")
            self.assertEqual(live_portal["mode"], "stripe_live")

            err_svc = StripeService(
                {"STRIPE_SECRET_KEY": "sk_test_real_abc"},
                db,
                transport=_err_transport,
            )
            with self.assertRaises(StripeAPIError) as ctx:
                err_svc.create_billing_portal_session("cus_bad")
            self.assertEqual(ctx.exception.status_code, 404)
            self.assertEqual(ctx.exception.error_code, "resource_missing")
            self.assertEqual(ctx.exception.param, "customer")
        finally:
            db.close()

    def test_raw_body_hmac_signature_verification_and_replay_window(self) -> None:
        db = Database(":memory:")
        try:
            secret = "whsec_unit_test_secret_123"
            svc = StripeService({"STRIPE_WEBHOOK_SECRET": secret}, db)

            # Deliberate whitespace & unsorted keys to prove raw bytes are verified
            raw_bytes = (
                b'{\n  "type": "checkout.session.completed",\n'
                b'  "id": "evt_raw_1",\n'
                b'  "data": { "object": { "id": "cs_raw_1", "mode": "payment", '
                b'"payment_status": "paid", "customer_email": "RawUser@Example.COM", '
                b'"metadata": { "plan_id": "audit_standard" } } }\n}'
            )
            now_ts = 1_750_000_000
            sig = svc.sign_test_payload(raw_bytes, secret, timestamp=now_ts)

            # Supports rotation (multiple v1=), v0= ignored, and spaces around commas
            sig_rotated = f"t={now_ts}, v0=deadbeef, v1=0000bad, {sig.split(',', 1)[1]}"
            res = svc.handle_webhook(raw_bytes, sig_rotated, now=now_ts + 120)
            self.assertTrue(res["received"])
            self.assertFalse(res["duplicate"])
            self.assertTrue(svc.has_active_entitlement("rawuser@example.com", "fix_pack"))

            # Duplicate event.id is ignored idempotently
            dup_res = svc.handle_webhook(raw_bytes, sig, now=now_ts + 10)
            self.assertTrue(dup_res["received"])
            self.assertTrue(dup_res["duplicate"])
            self.assertEqual(dup_res["action"], "ignored_duplicate")

            # Replay window checks (> 300s old or > 60s future rejected; minor <= 60s clock skew allowed)
            with self.assertRaises(WebhookSignatureError):
                svc.handle_webhook(raw_bytes, sig, now=now_ts + 301)
            with self.assertRaises(WebhookSignatureError):
                svc.handle_webhook(raw_bytes, sig, now=now_ts - 301)
            with self.assertRaises(WebhookSignatureError):
                svc.handle_webhook(raw_bytes, sig, now=now_ts - 61)
            skew_ts = StripeService.verify_webhook_signature(
                raw_bytes, sig, secret, now=now_ts - 10
            )
            self.assertEqual(skew_ts, now_ts)

            # Tampered body, bad signature, malformed headers, malformed JSON
            with self.assertRaises(WebhookSignatureError):
                svc.handle_webhook(raw_bytes + b" ", sig, now=now_ts)
            with self.assertRaises(WebhookSignatureError):
                svc.handle_webhook(raw_bytes, f"t={now_ts},v1=badhex", now=now_ts)
            with self.assertRaises(WebhookSignatureError):
                svc.handle_webhook(raw_bytes, "v1=abc", now=now_ts)
            with self.assertRaises(WebhookSignatureError):
                svc.handle_webhook(raw_bytes, "t=-5,v1=abc", now=now_ts)

            bad_json = b"{not valid json"
            bad_sig = svc.sign_test_payload(bad_json, secret, timestamp=now_ts)
            with self.assertRaises(WebhookSignatureError):
                svc.handle_webhook(bad_json, bad_sig, now=now_ts)
        finally:
            db.close()

    def test_simulator_checkout_and_full_subscription_lifecycle_basil(self) -> None:
        db = Database(":memory:")
        try:
            svc = StripeService(None, db)
            self.assertEqual(svc.stripe_mode, "local_simulator")
            self.assertEqual(svc.effective_webhook_secret, SIMULATOR_WEBHOOK_SECRET)

            # 1. Simulator one-time purchase for Alice
            cs_one = svc.create_checkout_session("audit_deep", "Alice@Agency.IO")
            sim_res = svc.simulate_checkout_completion(cs_one["session_id"], now=1_750_000_000)
            self.assertTrue(sim_res["entitled"])
            self.assertTrue(svc.has_active_entitlement("alice@agency.io", "outreach_brief"))
            self.assertEqual(
                db.get_checkout_session(cs_one["session_id"])["status"], "completed"
            )

            # 2. Async unpaid checkout does NOT grant entitlement until async_payment_succeeded
            cs_async = svc.create_checkout_session("audit_standard", "Async@User.IO")
            unpaid_ev = json.dumps(
                {
                    "id": "evt_async_unpaid",
                    "type": "checkout.session.completed",
                    "data": {
                        "object": {
                            "id": cs_async["session_id"],
                            "mode": "payment",
                            "payment_status": "unpaid",
                            "customer": "cus_async_1",
                            "customer_email": "async@user.io",
                            "metadata": {"plan_id": "audit_standard"},
                        }
                    },
                }
            ).encode("utf-8")
            svc.handle_webhook(
                unpaid_ev,
                svc.sign_test_payload(unpaid_ev, SIMULATOR_WEBHOOK_SECRET, 1_750_000_100),
                now=1_750_000_100,
            )
            self.assertEqual(
                db.get_checkout_session(cs_async["session_id"])["status"],
                "pending_payment",
            )
            self.assertFalse(svc.has_active_entitlement("async@user.io"))

            paid_ev = json.dumps(
                {
                    "id": "evt_async_paid",
                    "type": "checkout.session.async_payment_succeeded",
                    "data": {
                        "object": {
                            "id": cs_async["session_id"],
                            "mode": "payment",
                            "payment_status": "paid",
                            "customer": "cus_async_1",
                            "customer_email": "async@user.io",
                            "metadata": {"plan_id": "audit_standard"},
                        }
                    },
                }
            ).encode("utf-8")
            svc.handle_webhook(
                paid_ev,
                svc.sign_test_payload(paid_ev, SIMULATOR_WEBHOOK_SECRET, 1_750_000_200),
                now=1_750_000_200,
            )
            self.assertEqual(
                db.get_checkout_session(cs_async["session_id"])["status"], "completed"
            )
            self.assertTrue(svc.has_active_entitlement("async@user.io"))

            # 3. Subscription lifecycle + 2025-03-31.basil invoice.payment_failed
            cs_sub = svc.create_checkout_session("agency_scale_monthly", "pro@firm.io")
            sub_complete = json.dumps(
                {
                    "id": "evt_sub_checkout",
                    "type": "checkout.session.completed",
                    "data": {
                        "object": {
                            "id": cs_sub["session_id"],
                            "mode": "subscription",
                            "payment_status": "paid",
                            "customer": "cus_firm_1",
                            "subscription": "sub_firm_1",
                            "customer_email": "pro@firm.io",
                            "metadata": {"plan_id": "agency_scale_monthly"},
                        }
                    },
                }
            ).encode("utf-8")
            svc.handle_webhook(
                sub_complete,
                svc.sign_test_payload(sub_complete, SIMULATOR_WEBHOOK_SECRET, 1_750_000_300),
                now=1_750_000_300,
            )

            sub_created = json.dumps(
                {
                    "id": "evt_sub_created",
                    "type": "customer.subscription.created",
                    "data": {
                        "object": {
                            "id": "sub_firm_1",
                            "customer": "cus_firm_1",
                            "status": "active",
                            "current_period_end": 1_752_592_000,
                            "cancel_at_period_end": False,
                            "metadata": {"plan_id": "agency_scale_monthly"},
                        }
                    },
                }
            ).encode("utf-8")
            svc.handle_webhook(
                sub_created,
                svc.sign_test_payload(sub_created, SIMULATOR_WEBHOOK_SECRET, 1_750_000_310),
                now=1_750_000_310,
            )
            self.assertEqual(len(svc.get_entitlements("pro@firm.io")), 1)
            self.assertTrue(svc.has_active_entitlement("pro@firm.io", "multi_brand"))

            # Stripe 2025-03-31.basil invoice.payment_failed (parent.subscription_details)
            inv_failed_basil = json.dumps(
                {
                    "id": "evt_inv_fail_basil",
                    "type": "invoice.payment_failed",
                    "data": {
                        "object": {
                            "id": "in_123",
                            "customer": "cus_firm_1",
                            "parent": {
                                "type": "subscription_details",
                                "subscription_details": {"subscription": "sub_firm_1"},
                            },
                        }
                    },
                }
            ).encode("utf-8")
            svc.handle_webhook(
                inv_failed_basil,
                svc.sign_test_payload(inv_failed_basil, SIMULATOR_WEBHOOK_SECRET, 1_750_000_400),
                now=1_750_000_400,
            )
            self.assertFalse(svc.has_active_entitlement("pro@firm.io", "multi_brand"))
            self.assertTrue(
                svc.has_active_entitlement(
                    "pro@firm.io", "multi_brand", allow_past_due=True
                )
            )
            # One-time purchases remain unaffected
            self.assertTrue(svc.has_active_entitlement("alice@agency.io"))

            # invoice.payment_succeeded restores active
            inv_ok_basil = json.dumps(
                {
                    "id": "evt_inv_ok_basil",
                    "type": "invoice.payment_succeeded",
                    "data": {
                        "object": {
                            "id": "in_124",
                            "customer": "cus_firm_1",
                            "parent": {
                                "type": "subscription_details",
                                "subscription_details": {"subscription": "sub_firm_1"},
                            },
                        }
                    },
                }
            ).encode("utf-8")
            svc.handle_webhook(
                inv_ok_basil,
                svc.sign_test_payload(inv_ok_basil, SIMULATOR_WEBHOOK_SECRET, 1_750_000_500),
                now=1_750_000_500,
            )
            self.assertTrue(svc.has_active_entitlement("pro@firm.io", "multi_brand"))

            # customer.subscription.deleted cancels entitlement
            sub_del = json.dumps(
                {
                    "id": "evt_sub_del",
                    "type": "customer.subscription.deleted",
                    "data": {
                        "object": {
                            "id": "sub_firm_1",
                            "customer": "cus_firm_1",
                            "status": "canceled",
                        }
                    },
                }
            ).encode("utf-8")
            svc.handle_webhook(
                sub_del,
                svc.sign_test_payload(sub_del, SIMULATOR_WEBHOOK_SECRET, 1_750_000_600),
                now=1_750_000_600,
            )
            self.assertFalse(svc.has_active_entitlement("pro@firm.io", "multi_brand"))
        finally:
            db.close()

    def test_legacy_invoice_subscription_customer_fallback_and_atomic_rollback(self) -> None:
        db = Database(":memory:")
        try:
            svc = StripeService(None, db)
            db.upsert_entitlement(
                customer_email="legacy@firm.io",
                plan_id="solo_monthly",
                grant_type="subscription",
                status="active",
                features=["full_audit"],
                stripe_customer_id="cus_leg_1",
                stripe_subscription_id="sub_leg_1",
            )

            # Legacy invoice.subscription field
            leg_fail = json.dumps(
                {
                    "id": "evt_leg_fail",
                    "type": "invoice.payment_failed",
                    "data": {
                        "object": {
                            "id": "in_leg_1",
                            "customer": "cus_leg_1",
                            "subscription": "sub_leg_1",
                        }
                    },
                }
            ).encode("utf-8")
            svc.handle_webhook(
                leg_fail,
                svc.sign_test_payload(leg_fail, SIMULATOR_WEBHOOK_SECRET, 1_750_001_000),
                now=1_750_001_000,
            )
            self.assertFalse(svc.has_active_entitlement("legacy@firm.io"))

            # Customer-only invoice.payment_succeeded fallback (no subscription field)
            cust_ok = json.dumps(
                {
                    "id": "evt_cust_ok",
                    "type": "invoice.payment_succeeded",
                    "data": {
                        "object": {
                            "id": "in_leg_2",
                            "customer": "cus_leg_1",
                        }
                    },
                }
            ).encode("utf-8")
            svc.handle_webhook(
                cust_ok,
                svc.sign_test_payload(cust_ok, SIMULATOR_WEBHOOK_SECRET, 1_750_001_100),
                now=1_750_001_100,
            )
            self.assertTrue(svc.has_active_entitlement("legacy@firm.io"))

            # Atomic rollback inside handle_webhook when entitlement update fails
            orig_apply = svc._apply_webhook_event

            def _boom(event_type, obj):
                raise RuntimeError("Simulated DB write failure during webhook")

            svc._apply_webhook_event = _boom  # type: ignore[method-assign]
            retry_ev = json.dumps(
                {
                    "id": "evt_retry_atomic",
                    "type": "invoice.payment_failed",
                    "data": {
                        "object": {
                            "id": "in_leg_3",
                            "customer": "cus_leg_1",
                            "subscription": "sub_leg_1",
                        }
                    },
                }
            ).encode("utf-8")
            sig = svc.sign_test_payload(retry_ev, SIMULATOR_WEBHOOK_SECRET, 1_750_001_200)
            with self.assertRaises(RuntimeError):
                svc.handle_webhook(retry_ev, sig, now=1_750_001_200)

            # Webhook claim MUST have rolled back cleanly so retry succeeds
            self.assertIsNone(db.webhook_events.get("evt_retry_atomic"))
            svc._apply_webhook_event = orig_apply  # type: ignore[method-assign]
            retry_res = svc.handle_webhook(retry_ev, sig, now=1_750_001_200)
            self.assertFalse(retry_res["duplicate"])
            self.assertEqual(retry_res["action"], "subscription_past_due")
            self.assertFalse(svc.has_active_entitlement("legacy@firm.io"))
        finally:
            db.close()

    def test_multi_subscription_unknown_sub_id_and_m1_config_api_base_env(self) -> None:
        from citeready.config import Config

        db = Database(":memory:")
        try:
            svc = StripeService(None, db)
            db.upsert_entitlement(
                customer_email="multi-active@firm.io",
                plan_id="agency_scale_monthly",
                grant_type="subscription",
                status="active",
                features=["full_audit", "multi_brand"],
                stripe_customer_id="cus_multi_1",
                stripe_subscription_id="sub_multi_active",
            )
            db.upsert_entitlement(
                customer_email="multi-past@firm.io",
                plan_id="solo_monthly",
                grant_type="subscription",
                status="past_due",
                features=["full_audit"],
                stripe_customer_id="cus_multi_1",
                stripe_subscription_id="sub_multi_past",
            )

            # invoice.payment_failed for an unknown sub_id MUST NOT touch sub_multi_active
            fail_unknown = json.dumps(
                {
                    "id": "evt_multi_fail_unknown",
                    "type": "invoice.payment_failed",
                    "data": {
                        "object": {
                            "id": "in_multi_1",
                            "customer": "cus_multi_1",
                            "parent": {
                                "type": "subscription_details",
                                "subscription_details": {
                                    "subscription": "sub_other_unknown"
                                },
                            },
                        }
                    },
                }
            ).encode("utf-8")
            fail_res = svc.handle_webhook(
                fail_unknown,
                svc.sign_test_payload(
                    fail_unknown, SIMULATOR_WEBHOOK_SECRET, 1_750_002_000
                ),
                now=1_750_002_000,
            )
            self.assertEqual(fail_res["action"], "ignored_no_matching_subscription")
            self.assertTrue(
                svc.has_active_entitlement("multi-active@firm.io", "multi_brand")
            )

            # invoice.payment_succeeded for an unknown sub_id MUST NOT reactivate sub_multi_past
            ok_unknown = json.dumps(
                {
                    "id": "evt_multi_ok_unknown",
                    "type": "invoice.payment_succeeded",
                    "data": {
                        "object": {
                            "id": "in_multi_2",
                            "customer": "cus_multi_1",
                            "subscription": "sub_other_unknown",
                        }
                    },
                }
            ).encode("utf-8")
            ok_res = svc.handle_webhook(
                ok_unknown,
                svc.sign_test_payload(
                    ok_unknown, SIMULATOR_WEBHOOK_SECRET, 1_750_002_100
                ),
                now=1_750_002_100,
            )
            self.assertEqual(ok_res["action"], "ignored_no_matching_subscription")
            self.assertFalse(
                svc.has_active_entitlement("multi-past@firm.io", "full_audit")
            )

            # M1 Config object falls back to os.environ["STRIPE_API_BASE"]
            with mock.patch.dict(
                os.environ,
                {
                    "STRIPE_API_BASE": "http://127.0.0.1:19999/",
                    "STRIPE_SECRET_KEY": "sk_test_env_ignored_when_config_empty",
                },
                clear=False,
            ):
                cfg_live = Config(stripe_secret_key="sk_test_cfg_123")
                svc_cfg = StripeService(cfg_live, db)
                self.assertEqual(svc_cfg.stripe_mode, "stripe_live")
                self.assertEqual(svc_cfg.stripe_api_base, "http://127.0.0.1:19999")

                # Config(stripe_secret_key="") keeps local_simulator mode
                cfg_sim = Config(stripe_secret_key="")
                svc_sim = StripeService(cfg_sim, db)
                self.assertEqual(svc_sim.stripe_mode, "local_simulator")
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
