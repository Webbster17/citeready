from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import logging
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from citeready.billing.exceptions import (
    SimulatorDisabledError,
    StripeAPIError,
    UnknownPlanError,
    WebhookSignatureError,
)
from citeready.billing.plans import PLANS, get_plan
from citeready.db import Database

logger = logging.getLogger(__name__)

SIMULATOR_WEBHOOK_SECRET = "whsec_citeready_local_simulator"
ACTIVE_ENTITLEMENT_STATUSES = frozenset({"active", "trialing"})

_PLACEHOLDER_KEYS = frozenset(
    {
        "",
        "sk_test_placeholder",
        "sk_test_your_key_here",
        "sk_live_your_key_here",
        "whsec_placeholder",
        "whsec_your_secret_here",
    }
)

_SUBSCRIPTION_KNOWN_STATUSES = frozenset(
    {
        "active",
        "trialing",
        "past_due",
        "canceled",
        "unpaid",
        "incomplete",
        "incomplete_expired",
        "paused",
    }
)


def _cfg_get(config: Any, *keys: str, default: Any = "") -> Any:
    if config is None:
        for key in keys:
            val = os.environ.get(key)
            if val is not None and str(val).strip() != "":
                return val
        return default

    if isinstance(config, Mapping):
        for key in keys:
            if key in config and config[key] is not None and str(config[key]).strip() != "":
                return config[key]
        return default

    has_any_attr = False
    for key in keys:
        if hasattr(config, key):
            has_any_attr = True
            val = getattr(config, key)
            if val is not None and str(val).strip() != "":
                return val
    if not has_any_attr:
        for key in keys:
            val = os.environ.get(key)
            if val is not None and str(val).strip() != "":
                return val
    return default


def _is_placeholder(value: str) -> bool:
    stripped = (value or "").strip()
    return stripped in _PLACEHOLDER_KEYS


def _normalize_email(email: str) -> str:
    return str(email or "").strip().lower()


def _validate_email(email: str) -> str:
    norm = _normalize_email(email)
    if (
        not norm
        or len(norm) > 320
        or any(
            ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F or ch.isspace()
            for ch in norm
        )
        or "@" not in norm
    ):
        raise ValueError(f"Invalid customer_email: {email!r}")
    local, _, domain = norm.partition("@")
    if (
        not local
        or not domain
        or "@" in domain
        or any(ch in local for ch in '<>()[]\\,;:"\'')
        or any(ch in domain for ch in '<>()[]\\,;:"\'')
        or "." not in domain
        or domain.startswith(".")
        or domain.endswith(".")
        or ".." in domain
        or ".." in local
        or local.startswith(".")
        or local.endswith(".")
        or any(not lbl or lbl.startswith("-") or lbl.endswith("-") for lbl in domain.split("."))
    ):
        raise ValueError(f"Invalid customer_email: {email!r}")
    return norm


def _validate_http_url(url: str, *, name: str) -> str:
    clean = str(url or "").strip()
    if not clean or any(ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace() for ch in clean):
        raise ValueError(f"{name} must be a valid http(s) URL, got {url!r}")
    parsed = urllib.parse.urlparse(clean)
    if (
        parsed.scheme.lower() not in ("http", "https")
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError(f"{name} must be an http(s) URL, got {url!r}")
    return clean


def _unix_to_iso(ts: Any) -> Optional[str]:
    if ts is None or ts == "":
        return None
    if isinstance(ts, str):
        stripped = ts.strip()
        if not stripped:
            return None
        try:
            num = int(stripped)
            return datetime.fromtimestamp(num, tz=timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
        except ValueError:
            return stripped
    if isinstance(ts, (int, float)):
        return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
    return str(ts)


class StripeService:
    """Pure-stdlib Stripe Checkout, Billing Portal, Webhook & Entitlements service."""

    def __init__(
        self,
        config: Any = None,
        db: Optional[Database] = None,
        *,
        transport: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.config = config
        self.db = db if db is not None else Database.from_config(config)
        self._transport = transport if transport is not None else urllib.request.urlopen

        raw_secret = str(
            _cfg_get(config, "STRIPE_SECRET_KEY", "stripe_secret_key", default="")
        ).strip()
        raw_whsec = str(
            _cfg_get(
                config, "STRIPE_WEBHOOK_SECRET", "stripe_webhook_secret", default=""
            )
        ).strip()
        raw_base_url = str(
            _cfg_get(
                config,
                "APP_BASE_URL",
                "app_base_url",
                default="http://127.0.0.1:8765",
            )
        ).strip()
        raw_api_base = str(
            _cfg_get(
                config,
                "STRIPE_API_BASE",
                "stripe_api_base",
                default="https://api.stripe.com",
            )
        ).strip()
        raw_timeout = _cfg_get(
            config, "REQUEST_TIMEOUT_S", "request_timeout_s", default=15.0
        )

        self.stripe_secret_key: str = "" if _is_placeholder(raw_secret) else raw_secret
        self.stripe_webhook_secret: str = (
            "" if _is_placeholder(raw_whsec) else raw_whsec
        )
        self.app_base_url: str = (
            raw_base_url.rstrip("/") or "http://127.0.0.1:8765"
        )
        self.stripe_api_base: str = _validate_http_url(
            raw_api_base, name="STRIPE_API_BASE"
        ).rstrip("/")
        if not self.stripe_api_base:
            raise ValueError(
                f"STRIPE_API_BASE must be an http(s) URL, got {raw_api_base!r}"
            )
        try:
            parsed_timeout = float(raw_timeout)
        except (TypeError, ValueError):
            parsed_timeout = 15.0
        if not math.isfinite(parsed_timeout):
            raise ValueError(
                f"REQUEST_TIMEOUT_S must be finite, got {raw_timeout!r}"
            )
        self.timeout_s: float = max(1.0, parsed_timeout)

    @property
    def stripe_mode(self) -> str:
        return "stripe_live" if self.stripe_secret_key else "local_simulator"

    @property
    def key_tier(self) -> str:
        if not self.stripe_secret_key:
            return "simulator"
        if self.stripe_secret_key.startswith(("sk_test_", "rk_test_")):
            return "test"
        if self.stripe_secret_key.startswith(("sk_live_", "rk_live_")):
            return "live"
        return "custom"

    @property
    def effective_webhook_secret(self) -> str:
        if self.stripe_webhook_secret:
            return self.stripe_webhook_secret
        if self.stripe_mode == "local_simulator":
            return SIMULATOR_WEBHOOK_SECRET
        return ""

    # ------------------------------------------------------------------
    # Stripe REST Transport
    # ------------------------------------------------------------------
    def _post_form(self, path: str, payload: Dict[str, str]) -> Dict[str, Any]:
        url = f"{self.stripe_api_base}{path}"
        encoded = urllib.parse.urlencode(list(payload.items())).encode("utf-8")
        req = urllib.request.Request(url=url, data=encoded, method="POST")
        req.add_header("Authorization", f"Bearer {self.stripe_secret_key}")
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
        req.add_header("Accept", "application/json")
        req.add_header("User-Agent", "CiteReady/1.0 (Python-stdlib)")

        try:
            with self._transport(req, timeout=self.timeout_s) as resp:
                try:
                    raw_bytes = resp.read(2_097_152 + 1)
                except TypeError:
                    raw_bytes = resp.read()
                if len(raw_bytes) > 2_097_152:
                    raise StripeAPIError(
                        "Stripe API response exceeded 2097152 bytes",
                        error_type="invalid_response",
                    )
                raw_text = raw_bytes.decode("utf-8")
        except urllib.error.HTTPError as exc:
            raw_err = ""
            try:
                try:
                    err_bytes = exc.read(65_536)
                except TypeError:
                    err_bytes = exc.read()[:65_536]
                raw_err = err_bytes.decode("utf-8", errors="replace")
            except Exception:
                raw_err = str(exc)
            err_type = ""
            err_code = ""
            err_param = None
            err_msg = f"Stripe HTTP {exc.code}"
            try:
                parsed_err = json.loads(raw_err)
                err_obj = parsed_err.get("error") or {}
                if isinstance(err_obj, dict):
                    err_type = str(err_obj.get("type") or "")
                    err_code = str(err_obj.get("code") or "")
                    err_param = err_obj.get("param")
                    err_msg = str(err_obj.get("message") or err_msg)
            except ValueError:
                if raw_err:
                    err_msg = f"Stripe HTTP {exc.code}: {raw_err[:200]}"
            raise StripeAPIError(
                err_msg,
                status_code=exc.code,
                error_type=err_type,
                error_code=err_code,
                param=err_param,
                raw_body=raw_err,
            ) from exc
        except (
            urllib.error.URLError,
            http.client.HTTPException,
            TimeoutError,
            OSError,
            UnicodeDecodeError,
        ) as exc:
            raise StripeAPIError(
                f"Stripe network error: {exc}",
                error_type="api_connection_error",
            ) from exc

        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise StripeAPIError(
                f"Invalid JSON response from Stripe API: {exc}",
                error_type="invalid_response",
                raw_body=raw_text,
            ) from exc

        if not isinstance(parsed, dict):
            raise StripeAPIError(
                "Unexpected non-object JSON response from Stripe API",
                error_type="invalid_response",
                raw_body=raw_text,
            )
        return parsed

    # ------------------------------------------------------------------
    # Checkout & Billing Portal
    # ------------------------------------------------------------------
    def create_checkout_session(
        self,
        plan_id: str,
        customer_email: str,
        client_reference_id: str = "",
        success_url: str = "",
        cancel_url: str = "",
    ) -> Dict[str, Any]:
        plan = get_plan(plan_id)
        norm_email = _validate_email(customer_email)
        clean_ref = str(client_reference_id or "").strip()
        if len(clean_ref) > 200:
            raise ValueError("client_reference_id must be <= 200 characters.")

        resolved_success = _validate_http_url(
            success_url
            or f"{self.app_base_url}/app?checkout=success&session_id={{CHECKOUT_SESSION_ID}}",
            name="success_url",
        )
        resolved_cancel = _validate_http_url(
            cancel_url or f"{self.app_base_url}/?checkout=canceled",
            name="cancel_url",
        )

        billing_mode = plan["mode"]
        payload: Dict[str, str] = {
            "mode": billing_mode,
            "success_url": resolved_success,
            "cancel_url": resolved_cancel,
            "customer_email": norm_email,
            "line_items[0][price_data][currency]": plan["currency"],
            "line_items[0][price_data][unit_amount]": str(plan["unit_amount"]),
            "line_items[0][price_data][product_data][name]": plan["name"],
            "line_items[0][price_data][product_data][description]": plan["description"],
            "line_items[0][quantity]": "1",
            "metadata[plan_id]": plan["id"],
            "metadata[customer_email]": norm_email,
        }
        if clean_ref:
            payload["client_reference_id"] = clean_ref
            payload["metadata[client_reference_id]"] = clean_ref

        if billing_mode == "subscription":
            payload["line_items[0][price_data][recurring][interval]"] = str(
                plan["interval"] or "month"
            )
            payload["subscription_data[metadata][plan_id]"] = plan["id"]
            payload["subscription_data[metadata][customer_email]"] = norm_email
            if clean_ref:
                payload["subscription_data[metadata][client_reference_id]"] = clean_ref
        else:
            payload["payment_intent_data[metadata][plan_id]"] = plan["id"]
            payload["payment_intent_data[metadata][customer_email]"] = norm_email
            if clean_ref:
                payload["payment_intent_data[metadata][client_reference_id]"] = clean_ref

        mode = self.stripe_mode
        stripe_customer_id = ""
        stripe_subscription_id = ""
        if mode == "stripe_live":
            resp = self._post_form("/v1/checkout/sessions", payload)
            session_id = str(resp.get("id") or "").strip()
            checkout_url = str(resp.get("url") or "").strip()
            if not session_id or not checkout_url:
                raise StripeAPIError(
                    "Stripe Checkout response missing 'id' or 'url'.",
                    raw_body=json.dumps(resp),
                )
            stripe_customer_id = str(resp.get("customer") or "")
            stripe_subscription_id = str(resp.get("subscription") or "")
        else:
            session_id = f"cs_sim_{uuid.uuid4().hex[:24]}"
            checkout_url = (
                f"{self.app_base_url}/app?simulator=1"
                f"&session_id={urllib.parse.quote(session_id)}"
                f"&plan_id={urllib.parse.quote(plan['id'])}"
            )

        self.db.checkout_sessions.create(
            session_id=session_id,
            plan_id=plan["id"],
            mode=billing_mode,
            provider_mode=mode,
            customer_email=norm_email,
            amount_cents=plan["unit_amount"],
            currency=plan["currency"],
            checkout_url=checkout_url,
            client_reference_id=clean_ref,
            stripe_customer_id=stripe_customer_id,
            stripe_subscription_id=stripe_subscription_id,
            status="pending",
            metadata={"plan_id": plan["id"], "payload": payload},
        )

        return {
            "session_id": session_id,
            "checkout_url": checkout_url,
            "mode": mode,
            "plan_id": plan["id"],
            "billing_mode": billing_mode,
            "amount_cents": plan["unit_amount"],
            "currency": plan["currency"],
            "status": "pending",
            "payload": payload,
        }

    def create_billing_portal_session(
        self, customer_id: str, return_url: str = ""
    ) -> Dict[str, Any]:
        clean_cust = str(customer_id or "").strip()
        if not clean_cust:
            raise ValueError("customer_id is required.")
        resolved_return = _validate_http_url(
            return_url or f"{self.app_base_url}/app", name="return_url"
        )
        payload = {"customer": clean_cust, "return_url": resolved_return}

        mode = self.stripe_mode
        if mode == "stripe_live":
            resp = self._post_form("/v1/billing_portal/sessions", payload)
            portal_id = str(resp.get("id") or "").strip()
            portal_url = str(resp.get("url") or "").strip()
            if not portal_id or not portal_url:
                raise StripeAPIError(
                    "Stripe Billing Portal response missing 'id' or 'url'.",
                    raw_body=json.dumps(resp),
                )
        else:
            portal_id = f"bps_sim_{uuid.uuid4().hex[:24]}"
            portal_url = (
                f"{self.app_base_url}/app?portal=simulator"
                f"&customer={urllib.parse.quote(clean_cust)}"
                f"&return_url={urllib.parse.quote(resolved_return, safe='')}"
            )

        return {
            "id": portal_id,
            "portal_session_id": portal_id,
            "url": portal_url,
            "customer_id": clean_cust,
            "mode": mode,
            "payload": payload,
        }

    def simulate_checkout_completion(
        self, session_id: str, now: Optional[int] = None
    ) -> Dict[str, Any]:
        if self.stripe_mode == "stripe_live":
            raise SimulatorDisabledError(
                "Local checkout simulator is disabled when STRIPE_SECRET_KEY is configured."
            )

        session = self.db.get_checkout_session(session_id)
        if session is None:
            raise ValueError(f"Checkout session not found: {session_id!r}")

        plan = get_plan(session["plan_id"])
        event_ts = int(time.time()) if now is None else int(now)
        event_id = f"evt_sim_{uuid.uuid4().hex[:24]}"
        cust_id = session["stripe_customer_id"] or f"cus_sim_{uuid.uuid4().hex[:14]}"
        sub_id = (
            (session["stripe_subscription_id"] or f"sub_sim_{uuid.uuid4().hex[:14]}")
            if plan["mode"] == "subscription"
            else None
        )
        pi_id = (
            f"pi_sim_{uuid.uuid4().hex[:14]}" if plan["mode"] == "payment" else None
        )

        event_payload: Dict[str, Any] = {
            "id": event_id,
            "object": "event",
            "api_version": "2025-03-31.basil",
            "created": event_ts,
            "livemode": False,
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": session["session_id"],
                    "object": "checkout.session",
                    "mode": session["mode"],
                    "status": "complete",
                    "payment_status": "paid",
                    "customer": cust_id,
                    "customer_email": session["customer_email"],
                    "subscription": sub_id,
                    "payment_intent": pi_id,
                    "client_reference_id": session["client_reference_id"] or None,
                    "amount_total": session["amount_cents"],
                    "currency": session["currency"],
                    "metadata": {
                        "plan_id": session["plan_id"],
                        "customer_email": session["customer_email"],
                        "simulator": "true",
                    },
                }
            },
        }
        raw_body = json.dumps(event_payload, separators=(",", ":")).encode("utf-8")
        secret = self.effective_webhook_secret
        sig_header = self.sign_test_payload(raw_body, secret, timestamp=event_ts)
        webhook_result = self.handle_webhook(
            raw_body, sig_header, webhook_secret=secret, now=event_ts
        )
        return {
            "session_id": session_id,
            "event_id": event_id,
            "webhook_result": webhook_result,
            "entitled": self.has_active_entitlement(session["customer_email"]),
        }

    # ------------------------------------------------------------------
    # Webhooks & HMAC Verification
    # ------------------------------------------------------------------
    @staticmethod
    def sign_test_payload(
        payload_bytes: bytes, secret: str, timestamp: Optional[int] = None
    ) -> str:
        if not isinstance(payload_bytes, (bytes, bytearray)):
            raise TypeError("payload_bytes must be bytes")
        clean_secret = str(secret or "").strip()
        if not clean_secret:
            raise ValueError("secret is required to sign webhook payload.")
        ts = int(time.time()) if timestamp is None else int(timestamp)
        signed_payload = f"{ts}.".encode("utf-8") + bytes(payload_bytes)
        sig = hmac.new(
            clean_secret.encode("utf-8"), signed_payload, hashlib.sha256
        ).hexdigest()
        return f"t={ts},v1={sig}"

    @staticmethod
    def verify_webhook_signature(
        raw_body: bytes,
        signature_header: str,
        secret: str,
        tolerance_seconds: int = 300,
        now: Optional[int] = None,
    ) -> int:
        if not isinstance(raw_body, (bytes, bytearray)):
            raise WebhookSignatureError("Webhook body must be raw bytes.")
        clean_secret = str(secret or "").strip()
        if not clean_secret:
            raise WebhookSignatureError("Webhook signing secret is not configured.")
        if not signature_header or not str(signature_header).strip():
            raise WebhookSignatureError("Missing Stripe-Signature header.")

        timestamp: Optional[int] = None
        v1_signatures: List[str] = []

        for part in str(signature_header).split(","):
            item = part.strip()
            if not item or "=" not in item:
                continue
            key, _, val = item.partition("=")
            key = key.strip()
            val = val.strip()
            if not key or not val:
                continue
            if key == "t":
                if timestamp is not None:
                    raise WebhookSignatureError("Duplicate timestamp in Stripe-Signature.")
                try:
                    timestamp = int(val)
                except ValueError as exc:
                    raise WebhookSignatureError(
                        f"Invalid timestamp in Stripe-Signature: {val!r}"
                    ) from exc
                if timestamp < 0:
                    raise WebhookSignatureError("Negative timestamp in Stripe-Signature.")
            elif key == "v1":
                v1_signatures.append(val.lower())
            # Ignore v0 and unknown schemes per Stripe spec.

        if timestamp is None:
            raise WebhookSignatureError("Missing timestamp 't' in Stripe-Signature.")
        if not v1_signatures:
            raise WebhookSignatureError("Missing 'v1' signature in Stripe-Signature.")

        current_ts = int(time.time()) if now is None else int(now)
        if tolerance_seconds >= 0:
            future_tolerance = min(tolerance_seconds, 60)
            if (current_ts - timestamp) > tolerance_seconds or (
                timestamp - current_ts
            ) > future_tolerance:
                raise WebhookSignatureError(
                    f"Webhook timestamp {timestamp} outside {tolerance_seconds}s past / {future_tolerance}s future tolerance (now={current_ts})."
                )

        signed_payload = f"{timestamp}.".encode("utf-8") + bytes(raw_body)
        expected_sig = hmac.new(
            clean_secret.encode("utf-8"), signed_payload, hashlib.sha256
        ).hexdigest()

        if not any(hmac.compare_digest(expected_sig, cand) for cand in v1_signatures):
            raise WebhookSignatureError("Webhook HMAC-SHA256 signature mismatch.")

        return timestamp

    def handle_webhook(
        self,
        raw_body: bytes,
        signature_header: str,
        *,
        webhook_secret: Optional[str] = None,
        tolerance_seconds: int = 300,
        now: Optional[int] = None,
    ) -> Dict[str, Any]:
        if not isinstance(raw_body, (bytes, bytearray)):
            raise WebhookSignatureError("Webhook body must be raw bytes.")
        raw_bytes = bytes(raw_body)

        secret = (
            str(webhook_secret).strip()
            if webhook_secret is not None and str(webhook_secret).strip()
            else self.effective_webhook_secret
        )
        self.verify_webhook_signature(
            raw_bytes,
            signature_header,
            secret,
            tolerance_seconds=tolerance_seconds,
            now=now,
        )

        try:
            decoded_text = raw_bytes.decode("utf-8")
            event = json.loads(decoded_text)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise WebhookSignatureError(f"Malformed webhook JSON payload: {exc}") from exc

        if not isinstance(event, dict):
            raise WebhookSignatureError("Webhook payload must be a JSON object.")

        event_id = str(event.get("id") or "").strip()
        event_type = str(event.get("type") or "").strip()
        data = event.get("data")
        obj = data.get("object") if isinstance(data, dict) else None
        if not event_id or not event_type or not isinstance(obj, dict):
            raise WebhookSignatureError(
                "Webhook event missing required 'id', 'type', or 'data.object' fields."
            )

        payload_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        livemode = bool(event.get("livemode", False))

        with self.db.transaction(immediate=True):
            claimed, _ = self.db.webhook_events.claim_event(
                event_id=event_id,
                event_type=event_type,
                livemode=livemode,
                payload=decoded_text,
                payload_sha256=payload_sha256,
                signature_verified=True,
                processing_status="processing",
            )
            if not claimed:
                return {
                    "received": True,
                    "duplicate": True,
                    "event_id": event_id,
                    "event_type": event_type,
                    "action": "ignored_duplicate",
                }

            action, final_status = self._apply_webhook_event(event_type, obj)
            self.db.webhook_events.mark_status(event_id, final_status)

        return {
            "received": True,
            "duplicate": False,
            "event_id": event_id,
            "event_type": event_type,
            "action": action,
        }

    # ------------------------------------------------------------------
    # Lifecycle Event Transitions
    # ------------------------------------------------------------------
    def _apply_webhook_event(
        self, event_type: str, obj: Dict[str, Any]
    ) -> Tuple[str, str]:
        if event_type in (
            "checkout.session.completed",
            "checkout.session.async_payment_succeeded",
        ):
            return self._handle_checkout_completed(event_type, obj)

        if event_type in (
            "customer.subscription.created",
            "customer.subscription.updated",
            "customer.subscription.deleted",
        ):
            return self._handle_subscription_event(event_type, obj)

        if event_type == "invoice.payment_failed":
            return self._handle_invoice_payment_failed(obj)

        if event_type == "invoice.payment_succeeded":
            return self._handle_invoice_payment_succeeded(obj)

        return "ignored_event_type", "ignored"

    def _handle_checkout_completed(
        self, event_type: str, obj: Dict[str, Any]
    ) -> Tuple[str, str]:
        session_id = str(obj.get("id") or "").strip()
        existing_session = (
            self.db.get_checkout_session(session_id) if session_id else None
        )
        metadata = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}

        customer_id = str(obj.get("customer") or "").strip()
        subscription_id = str(obj.get("subscription") or "").strip()
        payment_status = str(obj.get("payment_status") or "").strip().lower()

        if (
            event_type == "checkout.session.completed"
            and payment_status == "unpaid"
        ):
            if existing_session is not None:
                self.db.checkout_sessions.update(
                    session_id,
                    status="pending_payment",
                    stripe_customer_id=customer_id or None,
                    stripe_subscription_id=subscription_id or None,
                )
            return "checkout_pending_payment", "processed"

        if payment_status not in ("paid", "no_payment_required"):
            logger.info(
                "Ignoring %s for session=%s with payment_status=%r",
                event_type,
                session_id,
                payment_status,
            )
            return "ignored_unpaid_checkout", "ignored"

        customer_details = (
            obj.get("customer_details")
            if isinstance(obj.get("customer_details"), dict)
            else {}
        )
        raw_email = (
            obj.get("customer_email")
            or customer_details.get("email")
            or metadata.get("customer_email")
            or (existing_session["customer_email"] if existing_session else "")
        )
        customer_email = _normalize_email(str(raw_email or ""))

        plan_id = str(
            metadata.get("plan_id")
            or (existing_session["plan_id"] if existing_session else "")
        ).strip()
        if not plan_id or plan_id not in PLANS:
            logger.warning(
                "Checkout event %s missing/unknown plan_id=%r", session_id, plan_id
            )
            if existing_session is not None:
                self.db.checkout_sessions.update(
                    session_id,
                    status="completed",
                    stripe_customer_id=customer_id or None,
                    stripe_subscription_id=subscription_id or None,
                )
            return "ignored_unknown_plan", "ignored"

        plan = get_plan(plan_id)
        if not customer_email:
            logger.warning("Checkout session %s missing customer email", session_id)
            return "ignored_missing_email", "ignored"

        if existing_session is not None:
            self.db.checkout_sessions.update(
                session_id,
                status="completed",
                stripe_customer_id=customer_id or None,
                stripe_subscription_id=subscription_id or None,
            )

        grant_type = (
            "subscription"
            if plan["mode"] == "subscription"
            else "one_time"
        )
        credits = 1 if grant_type == "one_time" else None

        self.db.entitlements.upsert(
            customer_email=customer_email,
            plan_id=plan["id"],
            grant_type=grant_type,
            status="active",
            features=plan["features"],
            stripe_customer_id=customer_id,
            stripe_subscription_id=subscription_id if grant_type == "subscription" else "",
            credits_remaining=credits,
            source_session_id=session_id,
        )
        return "entitlement_granted", "processed"

    def _handle_subscription_event(
        self, event_type: str, obj: Dict[str, Any]
    ) -> Tuple[str, str]:
        sub_id = str(obj.get("id") or "").strip()
        if not sub_id:
            return "ignored_missing_subscription_id", "ignored"

        customer_id = str(obj.get("customer") or "").strip()
        metadata = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
        plan_id = str(metadata.get("plan_id") or "").strip()
        customer_email = _normalize_email(str(metadata.get("customer_email") or ""))

        raw_status = str(obj.get("status") or "").strip().lower()
        if event_type == "customer.subscription.deleted":
            status = "canceled"
        elif raw_status in _SUBSCRIPTION_KNOWN_STATUSES:
            status = raw_status
        else:
            status = "active"

        period_end = _unix_to_iso(obj.get("current_period_end"))
        cancel_at_period_end = bool(obj.get("cancel_at_period_end", False))

        existing = self.db.entitlements.get_by_subscription_id(sub_id)
        if existing is not None:
            if existing["status"] in ("canceled", "revoked") and status != existing["status"]:
                return "ignored_already_canceled", "ignored"
            features = (
                get_plan(plan_id)["features"]
                if plan_id and plan_id in PLANS
                else None
            )
            self.db.entitlements.update_by_subscription_id(
                sub_id,
                status=status,
                plan_id=plan_id if (plan_id and plan_id in PLANS) else None,
                features=features,
                current_period_end=period_end,
                cancel_at_period_end=cancel_at_period_end,
                stripe_customer_id=customer_id or None,
                customer_email=customer_email or None,
            )
            return f"subscription_{status}", "processed"

        # No existing entitlement yet — create only if plan_id is known.
        if plan_id and plan_id in PLANS:
            plan = get_plan(plan_id)
            self.db.entitlements.upsert(
                customer_email=customer_email,
                plan_id=plan["id"],
                grant_type="subscription",
                status=status,
                features=plan["features"],
                stripe_customer_id=customer_id,
                stripe_subscription_id=sub_id,
                credits_remaining=None,
                current_period_end=period_end,
                cancel_at_period_end=cancel_at_period_end,
            )
            return f"subscription_{status}", "processed"

        logger.info(
            "Ignoring %s for unknown subscription=%s without plan_id metadata",
            event_type,
            sub_id,
        )
        return "ignored_unknown_subscription", "ignored"

    @staticmethod
    def _extract_invoice_subscription_id(obj: Dict[str, Any]) -> str:
        # Legacy Stripe API (< 2025-03-31.basil): top-level invoice.subscription
        legacy_sub = obj.get("subscription")
        if legacy_sub:
            return str(legacy_sub).strip()

        # Stripe API >= 2025-03-31.basil: invoice.parent.subscription_details.subscription
        parent = obj.get("parent")
        if isinstance(parent, dict):
            sub_details = parent.get("subscription_details")
            if isinstance(sub_details, dict) and sub_details.get("subscription"):
                return str(sub_details["subscription"]).strip()
        return ""

    def _handle_invoice_payment_failed(
        self, obj: Dict[str, Any]
    ) -> Tuple[str, str]:
        sub_id = self._extract_invoice_subscription_id(obj)
        customer_id = str(obj.get("customer") or "").strip()

        if sub_id:
            existing = self.db.entitlements.get_by_subscription_id(sub_id)
            if existing is not None and existing["status"] in ("canceled", "revoked"):
                return "ignored_already_canceled", "ignored"
            updated = self.db.entitlements.update_by_subscription_id(
                sub_id, status="past_due"
            )
            if updated is not None:
                return "subscription_past_due", "processed"
        elif customer_id:
            updated_list = self.db.entitlements.update_by_customer_id(
                customer_id,
                status="past_due",
                grant_type="subscription",
                from_statuses=("active", "trialing", "incomplete", "unpaid"),
            )
            if updated_list:
                return "subscription_past_due", "processed"

        return "ignored_no_matching_subscription", "ignored"

    def _handle_invoice_payment_succeeded(
        self, obj: Dict[str, Any]
    ) -> Tuple[str, str]:
        sub_id = self._extract_invoice_subscription_id(obj)
        customer_id = str(obj.get("customer") or "").strip()

        if sub_id:
            existing = self.db.entitlements.get_by_subscription_id(sub_id)
            if existing is not None:
                if existing["status"] in ("past_due", "incomplete", "unpaid"):
                    self.db.entitlements.update_by_subscription_id(
                        sub_id, status="active"
                    )
                    return "subscription_reactivated", "processed"
                return "invoice_recorded", "processed"
        elif customer_id:
            updated_list = self.db.entitlements.update_by_customer_id(
                customer_id,
                status="active",
                grant_type="subscription",
                from_statuses=("past_due", "incomplete", "unpaid"),
            )
            if updated_list:
                return "subscription_reactivated", "processed"

        return "ignored_no_matching_subscription", "ignored"

    # ------------------------------------------------------------------
    # Entitlement Queries
    # ------------------------------------------------------------------
    def has_active_entitlement(
        self,
        email: str,
        required_feature: str = "full_audit",
        *,
        allow_past_due: bool = False,
    ) -> bool:
        return self.db.entitlements.has_active(
            email, required_feature, allow_past_due=allow_past_due
        )

    def get_entitlements(
        self,
        email: str,
        *,
        active_only: bool = False,
        allow_past_due: bool = False,
    ) -> List[Dict[str, Any]]:
        return self.db.entitlements.list_for_email(
            email, active_only=active_only, allow_past_due=allow_past_due
        )
