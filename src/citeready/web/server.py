from __future__ import annotations

import json
import logging
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional, Tuple

from citeready.ai import Synthesizer
from citeready.billing import StripeService
from citeready.config import Config
from citeready.db import Database
from citeready.engine import run_audit
from citeready.reports import (
    build_fixpack_zip,
    render_html_report,
    render_markdown_report,
)
from citeready.web.validation import (
    RequestValidationError,
    is_truthy,
    map_exception_to_http,
    parse_query_params,
    pick_preview_checks,
    read_json_body,
    read_raw_body,
    validate_brand_profile_patch,
    validate_email,
    validate_same_origin_url,
    validate_target_url,
)
from citeready.web.views import (
    render_dashboard_html,
    render_landing_html,
    render_widget_html,
    render_widget_js,
)

logger = logging.getLogger(__name__)

_DISALLOWED_EPHEMERAL_PORTS = frozenset({4999 + 1, 6999 + 1})


class _CiteReadyHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    block_on_close = False
    request_queue_size = 128

    def __init__(
        self,
        server_address: Tuple[str, int],
        RequestHandlerClass: Any,
        app: CiteReadyApp,
    ) -> None:
        self.app = app
        super().__init__(server_address, RequestHandlerClass)


class CiteReadyRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30.0

    def log_message(self, format: str, *args: Any) -> None:
        logger.debug("HTTP %s - " + format, self.address_string(), *args)

    @property
    def app(self) -> CiteReadyApp:
        return self.server.app  # type: ignore[attr-defined]

    def _has_unlimited_fix_pack_caller(self, query: Dict[str, str]) -> bool:
        raw_email = query.get("email") or self.headers.get("X-Customer-Email") or ""
        if not str(raw_email).strip():
            return False
        try:
            email = validate_email(raw_email, required=False)
        except RequestValidationError:
            return False
        if not email:
            return False
        for item in self.app.stripe_service.get_entitlements(email, active_only=True):
            if item.get("credits_remaining") is None:
                features = item.get("features") or ()
                if "*" in features or "fix_pack" in features:
                    return True
        return False

    @staticmethod
    def _redact_audit_fix_pack(audit_dict: Dict[str, Any]) -> Dict[str, Any]:
        redacted = dict(audit_dict)
        redacted["fix_pack"] = {
            "locked": True,
            "llms_txt": "",
            "robots_txt_patch": "",
            "json_ld": {},
            "json_ld_html": "",
        }
        return redacted

    def _send_bytes(
        self,
        status: int,
        content_type: str,
        body: bytes,
        *,
        extra_headers: Optional[Dict[str, str]] = None,
        allow_framing: bool = False,
        cors_wildcard: bool = False,
        no_store: bool = False,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if not allow_framing:
            self.send_header("X-Frame-Options", "SAMEORIGIN")
        if cors_wildcard:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header(
                "Access-Control-Allow-Methods", "GET, POST, PUT, OPTIONS"
            )
            self.send_header(
                "Access-Control-Allow-Headers", "Content-Type, X-Customer-Email"
            )
        if no_store:
            self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_json(
        self,
        status: int,
        payload: Any,
        *,
        cors_wildcard: bool = False,
    ) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(
            status,
            "application/json; charset=utf-8",
            raw,
            cors_wildcard=cors_wildcard,
            no_store=True,
        )

    def _send_html(
        self,
        status: int,
        html_text: str,
        *,
        allow_framing: bool = False,
    ) -> None:
        self._send_bytes(
            status,
            "text/html; charset=utf-8",
            html_text.encode("utf-8"),
            allow_framing=allow_framing,
        )

    def do_OPTIONS(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path.rstrip("/") or "/"
        if path in ("/api/widget/lead", "/api/preview-scan", "/widget.js"):
            self._send_bytes(
                204,
                "text/plain; charset=utf-8",
                b"",
                cors_wildcard=True,
                allow_framing=True,
            )
            return
        self._send_json(404, {"error": "Not found"})

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        try:
            self._handle_get()
        except Exception as exc:
            status, payload = map_exception_to_http(exc)
            if status >= 500:
                logger.exception("Unhandled error in GET %s", self.path)
            self._send_json(status, payload)

    def do_POST(self) -> None:
        try:
            self._handle_post()
        except Exception as exc:
            status, payload = map_exception_to_http(exc)
            if status >= 500:
                logger.exception("Unhandled error in POST %s", self.path)
            self._send_json(status, payload)

    def do_PUT(self) -> None:
        try:
            self._handle_put()
        except Exception as exc:
            status, payload = map_exception_to_http(exc)
            if status >= 500:
                logger.exception("Unhandled error in PUT %s", self.path)
            self._send_json(status, payload)

    def _handle_get(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if path != "/" and path.endswith("/"):
            path = path.rstrip("/")
        query = parse_query_params(parsed.query)

        if path == "/":
            self._send_html(200, render_landing_html(self.app.config))
            return

        if path == "/app":
            self._send_html(200, render_dashboard_html(self.app.config))
            return

        if path == "/widget":
            slug = (query.get("agency_slug") or "default").strip() or "default"
            brand = self.app.db.get_brand_profile(slug, fallback_to_default=True)
            self._send_html(
                200, render_widget_html(brand, slug), allow_framing=True
            )
            return

        if path == "/widget.js":
            self._send_bytes(
                200,
                "application/javascript; charset=utf-8",
                render_widget_js().encode("utf-8"),
                allow_framing=True,
                cors_wildcard=True,
            )
            return

        if path == "/api/health":
            self._send_json(
                200,
                {
                    "status": "ok",
                    "stripe_mode": self.app.stripe_service.stripe_mode,
                    "ai_mode": self.app.synthesizer.mode,
                    "require_entitlement": bool(self.app.config.require_entitlement),
                },
            )
            return

        if path == "/api/brand-profile":
            slug = (query.get("agency_slug") or "default").strip() or "default"
            profile = self.app.db.get_brand_profile(slug, fallback_to_default=True)
            if profile is None:
                profile = self.app.db.upsert_brand_profile({"agency_slug": "default"})
            self._send_json(200, profile)
            return

        if path == "/api/leads":
            slug_raw = query.get("agency_slug")
            slug = slug_raw.strip() if slug_raw and slug_raw.strip() else None
            limit_raw = query.get("limit") or "100"
            try:
                limit = max(1, min(500, int(limit_raw)))
            except ValueError as exc:
                raise RequestValidationError(400, "Invalid 'limit' parameter") from exc
            leads = self.app.db.list_leads(agency_slug=slug, limit=limit)
            self._send_json(200, {"leads": leads, "count": len(leads)})
            return

        if path == "/api/entitlements":
            email = validate_email(query.get("email"), required=True)
            entitlements = self.app.stripe_service.get_entitlements(
                email, active_only=False
            )
            active = any(bool(e.get("is_active")) for e in entitlements)
            has_full = self.app.stripe_service.has_active_entitlement(
                email, "full_audit"
            )
            self._send_json(
                200,
                {
                    "email": email,
                    "active": active,
                    "entitled": active,
                    "has_full_audit": has_full,
                    "entitlements": entitlements,
                },
            )
            return

        if path == "/api/audits":
            limit_raw = query.get("limit") or "50"
            offset_raw = query.get("offset") or "0"
            try:
                limit = max(1, min(200, int(limit_raw)))
                offset = max(0, int(offset_raw))
            except ValueError as exc:
                raise RequestValidationError(400, "Invalid pagination parameters") from exc
            email_raw = query.get("email")
            email = (
                validate_email(email_raw, required=False)
                if email_raw is not None and email_raw.strip()
                else None
            )
            audits = self.app.db.list_audits(
                limit=limit, offset=offset, customer_email=email
            )
            if self.app.config.require_entitlement and not self._has_unlimited_fix_pack_caller(query):
                audits = [self._redact_audit_fix_pack(a) for a in audits]
            self._send_json(200, {"audits": audits, "count": len(audits)})
            return

        if path.startswith("/api/audits/"):
            rest = path[len("/api/audits/") :]
            parts = rest.split("/")
            if not parts or not parts[0] or len(parts) > 2:
                self._send_json(404, {"error": "Not found"})
                return
            audit_id = urllib.parse.unquote(parts[0]).strip()
            if not audit_id or len(audit_id) > 128:
                self._send_json(404, {"error": "Audit not found"})
                return
            audit = self.app.db.get_audit(audit_id)
            if audit is None:
                self._send_json(404, {"error": f"Audit not found: {audit_id}"})
                return

            if len(parts) == 1:
                payload = (
                    self._redact_audit_fix_pack(audit)
                    if self.app.config.require_entitlement
                    and not self._has_unlimited_fix_pack_caller(query)
                    else audit
                )
                self._send_json(200, payload)
                return

            sub = parts[1]
            if sub == "report.html":
                slug = (query.get("agency_slug") or "default").strip() or "default"
                brand = self.app.db.get_brand_profile(slug, fallback_to_default=True)
                report_audit = (
                    self._redact_audit_fix_pack(audit)
                    if self.app.config.require_entitlement
                    and not self._has_unlimited_fix_pack_caller(query)
                    else audit
                )
                self._send_html(200, render_html_report(report_audit, brand))
                return

            if sub == "report.md":
                slug = (query.get("agency_slug") or "default").strip() or "default"
                brand = self.app.db.get_brand_profile(slug, fallback_to_default=True)
                report_audit = (
                    self._redact_audit_fix_pack(audit)
                    if self.app.config.require_entitlement
                    and not self._has_unlimited_fix_pack_caller(query)
                    else audit
                )
                md = render_markdown_report(report_audit, brand)
                safe_name = "".join(
                    ch for ch in audit_id if ch.isalnum() or ch in ("_", "-")
                ) or "audit"
                self._send_bytes(
                    200,
                    "text/markdown; charset=utf-8",
                    md.encode("utf-8"),
                    extra_headers={
                        "Content-Disposition": f'inline; filename="citeready-report-{safe_name}.md"'
                    },
                )
                return

            if sub == "fixpack.zip":
                gate_enabled = bool(self.app.config.require_entitlement) or is_truthy(
                    query.get("require_entitlement")
                )
                email = ""
                if gate_enabled:
                    raw_email = (
                        query.get("email")
                        or self.headers.get("X-Customer-Email")
                        or ""
                    )
                    email = (
                        validate_email(raw_email, required=False)
                        if str(raw_email).strip()
                        else ""
                    )
                    entitled = bool(email) and (
                        self.app.stripe_service.has_active_entitlement(
                            email, "fix_pack"
                        )
                    )
                    if not entitled:
                        self._send_json(
                            402,
                            {
                                "error": "Active entitlement required to download Fix Pack ZIP.",
                                "code": "entitlement_required",
                            },
                        )
                        return

                zip_bytes = build_fixpack_zip(audit)
                if gate_enabled and self.command != "HEAD":
                    if not self.app.db.entitlements.consume_credit(email, "fix_pack"):
                        self._send_json(
                            402,
                            {
                                "error": "Active entitlement required to download Fix Pack ZIP.",
                                "code": "entitlement_required",
                            },
                        )
                        return
                safe_name = "".join(
                    ch for ch in audit_id if ch.isalnum() or ch in ("_", "-")
                ) or "audit"
                self._send_bytes(
                    200,
                    "application/zip",
                    zip_bytes,
                    extra_headers={
                        "Content-Disposition": f'attachment; filename="citeready-fixpack-{safe_name}.zip"'
                    },
                    no_store=True,
                )
                return

        self._send_json(404, {"error": "Not found"})

    def _handle_post(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_query_params(parsed.query)

        if path == "/api/webhooks/stripe":
            raw_body = read_raw_body(self)
            sig_header = self.headers.get("Stripe-Signature", "")
            result = self.app.stripe_service.handle_webhook(raw_body, sig_header)
            self._send_json(200, result)
            return

        if path == "/api/preview-scan":
            body = read_json_body(self)
            target_url = validate_target_url(
                body.get("url"), scheme_error_status=400
            )
            audit = run_audit(
                target_url,
                allow_private_networks=self.app.config.allow_private_networks,
                timeout_s=self.app.config.scan_timeout_s,
                max_pages=1,
                max_bytes=self.app.config.max_response_bytes,
            )
            audit_dict = audit.to_dict()
            preview_checks = pick_preview_checks(audit_dict.get("checks", []))
            self._send_json(
                200,
                {
                    "url": audit_dict["url"],
                    "final_url": audit_dict["final_url"],
                    "http_status": audit_dict["http_status"],
                    "ttfb_ms": audit_dict["ttfb_ms"],
                    "overall_score": audit_dict["overall_score"],
                    "grade": audit_dict["grade"],
                    "pillar_scores": audit_dict["pillar_scores"],
                    "checks": preview_checks,
                    "top_defects": audit_dict["top_defects"][:3],
                    "disclaimer": audit_dict["disclaimer"],
                },
                cors_wildcard=True,
            )
            return

        if path == "/api/audits":
            body = read_json_body(self)
            target_url = validate_target_url(body.get("url"))
            email = validate_email(body.get("email"), required=False)
            deep = is_truthy(body.get("deep", False))
            max_pages = 5 if deep else 1

            audit = run_audit(
                target_url,
                allow_private_networks=self.app.config.allow_private_networks,
                timeout_s=self.app.config.scan_timeout_s,
                max_pages=max_pages,
                max_bytes=self.app.config.max_response_bytes,
            )
            summary, summary_mode = self.app.synthesizer.generate_executive_summary(
                audit
            )
            audit.executive_summary = summary
            audit.summary_mode = (
                "gemini" if summary_mode == "gemini" else "deterministic"
            )
            self.app.db.save_audit(audit, customer_email=email or None)
            out_dict = audit.to_dict()
            if self.app.config.require_entitlement and not self._has_unlimited_fix_pack_caller(query):
                out_dict = self._redact_audit_fix_pack(out_dict)
            self._send_json(201, out_dict)
            return

        if path == "/api/widget/lead":
            body = read_json_body(self)
            target_url = validate_target_url(body.get("url"))
            email = validate_email(body.get("email"), required=True)
            agency_slug = str(body.get("agency_slug") or "default").strip() or "default"

            audit = run_audit(
                target_url,
                allow_private_networks=self.app.config.allow_private_networks,
                timeout_s=self.app.config.scan_timeout_s,
                max_pages=1,
                max_bytes=self.app.config.max_response_bytes,
            )
            summary, summary_mode = self.app.synthesizer.generate_executive_summary(
                audit
            )
            audit.executive_summary = summary
            audit.summary_mode = (
                "gemini" if summary_mode == "gemini" else "deterministic"
            )
            self.app.db.save_audit(audit, customer_email=email)
            lead = self.app.db.create_lead(
                url=audit.final_url or target_url,
                email=email,
                agency_slug=agency_slug,
                audit_id=audit.audit_id,
                overall_score=audit.overall_score,
                grade=audit.grade,
                top_defects=audit.top_defects,
                source="widget",
            )
            self._send_json(
                201,
                {
                    "lead_id": lead["lead_id"],
                    "audit_id": audit.audit_id,
                    "url": lead["url"],
                    "final_url": audit.final_url,
                    "email": lead["email"],
                    "agency_slug": lead["agency_slug"],
                    "overall_score": audit.overall_score,
                    "grade": audit.grade,
                    "pillar_scores": audit.pillar_scores,
                    "top_defects": audit.top_defects,
                    "checks": [c.to_dict() for c in audit.checks[:5]],
                    "disclaimer": audit.disclaimer,
                    "created_at": lead["created_at"],
                },
                cors_wildcard=True,
            )
            return

        if path == "/api/checkout/sessions":
            body = read_json_body(self)
            plan_id = str(body.get("plan_id") or "").strip()
            email = validate_email(body.get("email"), required=True)
            client_ref = str(body.get("client_reference_id") or "").strip()
            allowed_origins = (
                self.app.base_url,
                self.app.config.app_base_url,
                self.app.stripe_service.app_base_url,
            )
            success_url = validate_same_origin_url(
                body.get("success_url"),
                allowed_origins=allowed_origins,
                default_origin=self.app.stripe_service.app_base_url,
                field_name="success_url",
            )
            cancel_url = validate_same_origin_url(
                body.get("cancel_url"),
                allowed_origins=allowed_origins,
                default_origin=self.app.stripe_service.app_base_url,
                field_name="cancel_url",
            )
            session = self.app.stripe_service.create_checkout_session(
                plan_id=plan_id,
                customer_email=email,
                client_reference_id=client_ref,
                success_url=success_url,
                cancel_url=cancel_url,
            )
            self._send_json(201, session)
            return

        if path == "/api/checkout/simulate-complete":
            body = read_json_body(self)
            session_id = str(body.get("session_id") or "").strip()
            if not session_id:
                raise RequestValidationError(400, "Field 'session_id' is required")
            try:
                result = self.app.stripe_service.simulate_checkout_completion(
                    session_id
                )
            except ValueError as exc:
                if "not found" in str(exc).lower():
                    raise RequestValidationError(404, str(exc)) from exc
                raise
            self._send_json(200, result)
            return

        if path == "/api/billing/portal":
            body = read_json_body(self)
            customer_id = str(body.get("customer_id") or "").strip()
            allowed_origins = (
                self.app.base_url,
                self.app.config.app_base_url,
                self.app.stripe_service.app_base_url,
            )
            return_url = validate_same_origin_url(
                body.get("return_url"),
                allowed_origins=allowed_origins,
                default_origin=self.app.stripe_service.app_base_url,
                field_name="return_url",
            )
            portal = self.app.stripe_service.create_billing_portal_session(
                customer_id=customer_id,
                return_url=return_url,
            )
            self._send_json(200, portal)
            return

        self._send_json(404, {"error": "Not found"})

    def _handle_put(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path.rstrip("/") or "/"
        if path == "/api/brand-profile":
            body = read_json_body(self)
            patch = validate_brand_profile_patch(body)
            updated = self.app.db.upsert_brand_profile(patch)
            self._send_json(200, updated)
            return
        self._send_json(404, {"error": "Not found"})


class CiteReadyApp:
    """Self-contained HTTP application wrapper managing DB, billing, AI, and HTTP server lifecycle."""

    def __init__(self, config: Optional[Config] = None) -> None:
        self.config: Config = config if config is not None else Config.from_env()
        self.db: Database = Database.from_config(self.config)
        self.stripe_service: StripeService = StripeService(self.config, self.db)
        self.synthesizer: Synthesizer = Synthesizer(self.config)

        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._closed = False

        self._server = self._bind_server(self.config.host, self.config.port)
        self._port: int = int(self._server.server_address[1])

        if (
            self.config.app_base_url == "http://127.0.0.1:8765"
            and self._port != 8765
        ):
            self.stripe_service.app_base_url = (
                f"http://{self.config.host}:{self._port}"
            )

    def _bind_server(self, host: str, port: int) -> _CiteReadyHTTPServer:
        if port in _DISALLOWED_EPHEMERAL_PORTS:
            raise ValueError(
                f"Port {port} is disallowed (reserved by macOS ControlCenter/AirPlay)."
            )
        if port == 0:
            held_sockets = []
            try:
                for _ in range(8):
                    srv = _CiteReadyHTTPServer(
                        (host, 0), CiteReadyRequestHandler, app=self
                    )
                    bound_port = int(srv.server_address[1])
                    if bound_port not in _DISALLOWED_EPHEMERAL_PORTS:
                        return srv
                    held_sockets.append(srv)
            finally:
                for leftover in held_sockets:
                    try:
                        leftover.server_close()
                    except Exception:
                        pass
            raise RuntimeError(
                "Unable to bind an ephemeral port outside disallowed ports (5000, 7000)."
            )
        return _CiteReadyHTTPServer((host, port), CiteReadyRequestHandler, app=self)

    @property
    def server(self) -> _CiteReadyHTTPServer:
        return self._server

    @property
    def port(self) -> int:
        return self._port

    @property
    def server_port(self) -> int:
        return self._port

    @property
    def base_url(self) -> str:
        return f"http://{self.config.host}:{self._port}"

    def start(self) -> CiteReadyApp:
        with self._lock:
            if self._closed:
                raise RuntimeError("Cannot start a stopped CiteReadyApp")
            if self._thread is not None and self._thread.is_alive():
                return self
            self._thread = threading.Thread(
                target=self._server.serve_forever,
                kwargs={"poll_interval": 0.1},
                name=f"citeready-http-{self._port}",
                daemon=True,
            )
            self._thread.start()
        return self

    def serve_forever(self) -> None:
        self._server.serve_forever(poll_interval=0.2)

    def shutdown(self) -> None:
        with self._lock:
            if self._closed:
                return
            try:
                self._server.shutdown()
            except Exception:
                pass
            if self._thread is not None and self._thread.is_alive():
                self._thread.join(timeout=5.0)
            self._thread = None

    def server_close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._server.server_close()
            except Exception:
                pass
            try:
                self.db.close()
            except Exception:
                pass

    def stop(self) -> None:
        self.shutdown()
        self.server_close()

    def __enter__(self) -> CiteReadyApp:
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()


def create_app(config: Optional[Config] = None) -> CiteReadyApp:
    """Create and bind a CiteReadyApp instance."""
    return CiteReadyApp(config=config)


def run_server(config: Optional[Config] = None) -> None:
    """Blocking server runner for CLI entrypoint."""
    app = create_app(config=config)
    try:
        app.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.stop()
