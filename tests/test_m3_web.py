from __future__ import annotations

import concurrent.futures
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional, Tuple

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
)

from citeready.billing.stripe_service import SIMULATOR_WEBHOOK_SECRET, StripeService  # noqa: E402
from citeready.config import Config  # noqa: E402
from citeready.web import create_app  # noqa: E402

CHROME_BIN = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

_SAMPLE_TARGET_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Apex Legal Group — Austin Business Litigation Attorneys</title>
  <meta name="description" content="Trusted commercial litigation and contract attorneys serving Austin businesses with fast consultations.">
  <link rel="canonical" href="/">
  <script type="application/ld+json">
  {"@context":"https://schema.org","@type":"LegalService","name":"Apex Legal Group","url":"https://apexlegal.example"}
  </script>
</head>
<body>
  <a href="#main-content">Skip to main content</a>
  <main id="main-content">
    <h1>Austin Business Litigation &amp; Contract Counsel</h1>
    <p>Apex Legal Group advises mid-market founders on commercial disputes, IP protection, and regulatory compliance.</p>
    <img src="/team.jpg" alt="Apex Legal partners">
    <a href="tel:+15125550199">Call (512) 555-0199</a>
    <form action="/contact" method="post">
      <label for="lead-email">Email</label>
      <input id="lead-email" name="email" type="email">
      <button type="submit">Book Consultation</button>
    </form>
  </main>
</body>
</html>
"""


class _MockTargetServer:
    def __init__(self, *, status_code: int = 200) -> None:
        self.hits = 0
        self.status_code = status_code
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                parent.hits += 1
                if parent.status_code == 403:
                    body = b"<html><body>Access Denied by Cloudflare WAF</body></html>"
                    self.send_response(403)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Server", "cloudflare")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if self.path == "/robots.txt":
                    body = b"User-agent: *\nAllow: /\nUser-agent: GPTBot\nAllow: /\n"
                    ctype = "text/plain; charset=utf-8"
                elif self.path == "/llms.txt":
                    body = b"# Apex Legal Group\n> Commercial litigation counsel.\n"
                    ctype = "text/plain; charset=utf-8"
                elif self.path == "/sitemap.xml":
                    body = (
                        b'<?xml version="1.0" encoding="UTF-8"?>'
                        b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                        b"<url><loc>http://127.0.0.1/</loc></url></urlset>"
                    )
                    ctype = "application/xml; charset=utf-8"
                else:
                    body = _SAMPLE_TARGET_HTML.encode("utf-8")
                    ctype = "text/html; charset=utf-8"

                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(
            target=self._server.serve_forever, daemon=True
        )

    def __enter__(self) -> _MockTargetServer:
        self._thread.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=3.0)


def _http_request(
    url: str,
    *,
    method: str = "GET",
    data: Optional[bytes] = None,
    headers: Optional[Dict[str, str]] = None,
) -> Tuple[int, Dict[str, str], bytes]:
    req = urllib.request.Request(url, data=data, method=method)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, hdrs, resp.read()
    except urllib.error.HTTPError as exc:
        hdrs = {k.lower(): v for k, v in exc.headers.items()}
        return exc.code, hdrs, exc.read()


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
) -> Tuple[int, Dict[str, str], Dict[str, Any]]:
    req_headers = dict(headers or {})
    raw_data: Optional[bytes] = None
    if payload is not None:
        raw_data = json.dumps(payload).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    status, resp_hdrs, body = _http_request(
        url, method=method, data=raw_data, headers=req_headers
    )
    decoded = json.loads(body.decode("utf-8")) if body else {}
    return status, resp_hdrs, decoded


class TestM3WebServerAndApi(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.mkdtemp(prefix="citeready_m3_test_")
        self.db_path = os.path.join(self._tmpdir, "citeready.db")

    def tearDown(self) -> None:
        shutil.rmtree(self._tmpdir, ignore_errors=True)

    def _make_config(
        self,
        *,
        allow_private: bool = True,
        require_entitlement: bool = False,
        stripe_secret_key: str = "",
        stripe_webhook_secret: str = "",
        db_name: str = "citeready.db",
    ) -> Config:
        return Config(
            port=0,
            host="127.0.0.1",
            db_path=os.path.join(self._tmpdir, db_name),
            allow_private_networks=allow_private,
            require_entitlement=require_entitlement,
            stripe_secret_key=stripe_secret_key,
            stripe_webhook_secret=stripe_webhook_secret,
            scan_timeout_s=5.0,
        )

    def test_concurrent_ephemeral_servers_and_health(self) -> None:
        with create_app(self._make_config(db_name="a.db")) as app_a, create_app(
            self._make_config(db_name="b.db")
        ) as app_b:
            self.assertNotEqual(app_a.port, app_b.port)
            self.assertNotIn(app_a.port, (4999 + 1, 6999 + 1))
            self.assertNotIn(app_b.port, (4999 + 1, 6999 + 1))

            st, _, body = _http_json(f"{app_a.base_url}/api/health")
            self.assertEqual(st, 200)
            self.assertEqual(body["status"], "ok")
            self.assertEqual(body["stripe_mode"], "local_simulator")
            self.assertEqual(body["ai_mode"], "deterministic")

    def test_ui_pages_options_cors_and_static_assets(self) -> None:
        with create_app(self._make_config()) as app:
            for path in ("/", "/app", "/widget"):
                st, hdrs, raw = _http_request(f"{app.base_url}{path}")
                self.assertEqual(st, 200, path)
                self.assertIn("text/html", hdrs.get("content-type", ""))
                text = raw.decode("utf-8")
                self.assertIn("<!DOCTYPE html>", text)
                self.assertIn("30-40%", text)
                for bad in ("{{", "Lorem ipsum", "TODO", "TBD", "NaN"):
                    self.assertNotIn(bad, text)
                if path == "/widget":
                    self.assertNotIn("x-frame-options", hdrs)

            st_js, hdrs_js, raw_js = _http_request(f"{app.base_url}/widget.js")
            self.assertEqual(st_js, 200)
            self.assertIn("javascript", hdrs_js.get("content-type", ""))
            self.assertEqual(hdrs_js.get("access-control-allow-origin"), "*")
            self.assertIn("/widget", raw_js.decode("utf-8"))

            st_opt, hdrs_opt, _ = _http_request(
                f"{app.base_url}/api/widget/lead", method="OPTIONS"
            )
            self.assertEqual(st_opt, 204)
            self.assertEqual(hdrs_opt.get("access-control-allow-origin"), "*")

    def test_preview_scan_ssrf_and_input_boundaries(self) -> None:
        with _MockTargetServer() as target:
            # SSRF disabled -> private IP target blocked with 403 and 0 target hits
            with create_app(self._make_config(allow_private=False)) as app:
                st, _, err = _http_json(
                    f"{app.base_url}/api/preview-scan",
                    method="POST",
                    payload={"url": target.base_url},
                )
                self.assertEqual(st, 403)
                self.assertIn("error", err)
                self.assertEqual(target.hits, 0)

                for bad_url in ("", "   ", "not-a-url", "//not-a-url", "invalid", "http://bad\nhost/", "ftp://example.com", "file:///etc/passwd", "javascript:alert(1)"):
                    st_bad, _, err_bad = _http_json(
                        f"{app.base_url}/api/preview-scan",
                        method="POST",
                        payload={"url": bad_url},
                    )
                    self.assertEqual(st_bad, 400, bad_url)
                    self.assertIn("error", err_bad)

                for bad_scheme in ("ftp://example.com", "file:///etc/passwd", "javascript:alert(1)", "//127.0.0.1/"):
                    st_sch, _, _ = _http_json(
                        f"{app.base_url}/api/audits",
                        method="POST",
                        payload={"url": bad_scheme},
                    )
                    self.assertEqual(st_sch, 403, bad_scheme)

                # Malformed JSON -> 400
                st_json, _, _ = _http_request(
                    f"{app.base_url}/api/audits",
                    method="POST",
                    data=b"{bad-json",
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(st_json, 400)

                # Oversized body -> 413
                big_payload = b'{"url":"' + (b"a" * 1_100_000) + b'"}'
                st_big, _, _ = _http_request(
                    f"{app.base_url}/api/audits",
                    method="POST",
                    data=big_payload,
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(st_big, 413)

            # Allowed private network -> 3 checks returned
            with create_app(self._make_config(allow_private=True)) as app:
                st_ok, _, prev = _http_json(
                    f"{app.base_url}/api/preview-scan",
                    method="POST",
                    payload={"url": target.base_url},
                )
                self.assertEqual(st_ok, 200)
                self.assertEqual(len(prev["checks"]), 3)
                self.assertGreater(prev["overall_score"], 0)
                self.assertIn("30-40%", prev["disclaimer"])

            # Config.max_response_bytes is wired into run_audit
            capped_cfg = self._make_config(allow_private=True)
            capped_cfg.max_response_bytes = 512
            with create_app(capped_cfg) as app:
                st_cap, _, aud_cap = _http_json(
                    f"{app.base_url}/api/audits",
                    method="POST",
                    payload={"url": target.base_url},
                )
                self.assertEqual(st_cap, 201)
                self.assertEqual(aud_cap["signals"]["html_bytes"], 512)

    def test_end_to_end_audit_entitlement_gating_and_reports_flow(self) -> None:
        with _MockTargetServer() as target, create_app(
            self._make_config(allow_private=True, require_entitlement=True)
        ) as app:
            buyer_email = "buyer@apexlegal.example"

            # 1. Pre-payment audit creation MUST return 201 even when require_entitlement=True
            st_aud, _, aud = _http_json(
                f"{app.base_url}/api/audits",
                method="POST",
                payload={"url": target.base_url, "email": buyer_email, "deep": True},
            )
            self.assertEqual(st_aud, 201)
            audit_id = aud["audit_id"]
            self.assertEqual(aud["summary_mode"], "deterministic")

            # List & get audit
            st_list, _, listed = _http_json(f"{app.base_url}/api/audits")
            self.assertEqual(st_list, 200)
            self.assertEqual(listed["count"], 1)

            st_get, _, got = _http_json(f"{app.base_url}/api/audits/{audit_id}")
            self.assertEqual(st_get, 200)
            self.assertEqual(got["audit_id"], audit_id)

            st_missing, _, _ = _http_json(f"{app.base_url}/api/audits/aud_does_not_exist")
            self.assertEqual(st_missing, 404)

            # 2. Brand profile XSS roundtrip + report HTML/MD checks
            st_put, _, prof = _http_json(
                f"{app.base_url}/api/brand-profile",
                method="PUT",
                payload={
                    "agency_name": "<script>alert('xss')</script>Agency",
                    "brand_color": "#1e3a8a",
                    "cta_text": "<img src=x onerror=alert(1)>",
                    "cta_url": "javascript:alert(1)",
                },
            )
            self.assertEqual(st_put, 200)
            self.assertEqual(prof["primary_color"], "#1e3a8a")

            st_html, _, raw_html = _http_request(
                f"{app.base_url}/api/audits/{audit_id}/report.html"
            )
            self.assertEqual(st_html, 200)
            html_str = raw_html.decode("utf-8")
            self.assertNotIn("<script>alert('xss')</script>", html_str)
            self.assertNotIn("<img src=x onerror=alert(1)>", html_str)
            self.assertNotIn("javascript:alert(1)", html_str)
            self.assertIn(aud["executive_summary"][:40], html_str)

            st_md, _, raw_md = _http_request(
                f"{app.base_url}/api/audits/{audit_id}/report.md"
            )
            self.assertEqual(st_md, 200)
            self.assertTrue(raw_md.decode("utf-8").startswith("# "))

            # 3. FixPack ZIP gated with 402 pre-payment
            st_zip_locked, _, err_zip = _http_json(
                f"{app.base_url}/api/audits/{audit_id}/fixpack.zip?email={buyer_email}"
            )
            self.assertEqual(st_zip_locked, 402)
            self.assertEqual(err_zip["code"], "entitlement_required")

            # 4. Checkout + Local Simulator unlocks entitlement -> 200 ZIP
            st_cs, _, sess = _http_json(
                f"{app.base_url}/api/checkout/sessions",
                method="POST",
                payload={
                    "plan_id": "audit_standard",
                    "email": buyer_email,
                    "client_reference_id": audit_id,
                },
            )
            self.assertEqual(st_cs, 201)
            st_sim, _, sim_res = _http_json(
                f"{app.base_url}/api/checkout/simulate-complete",
                method="POST",
                payload={"session_id": sess["session_id"]},
            )
            self.assertEqual(st_sim, 200)
            self.assertTrue(sim_res["entitled"])

            st_ent, _, ent = _http_json(
                f"{app.base_url}/api/entitlements?email={buyer_email}"
            )
            self.assertEqual(st_ent, 200)
            self.assertTrue(ent["active"])
            self.assertTrue(ent["entitled"])

            st_zip_ok, hdrs_zip, raw_zip = _http_request(
                f"{app.base_url}/api/audits/{audit_id}/fixpack.zip?email={buyer_email}"
            )
            self.assertEqual(st_zip_ok, 200)
            self.assertEqual(hdrs_zip.get("content-type"), "application/zip")
            with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
                self.assertIsNone(zf.testzip())
                self.assertEqual(
                    sorted(zf.namelist()),
                    ["llms.txt", "robots.txt", "schema.jsonld.html"],
                )

            # Billing portal session
            st_portal, _, portal = _http_json(
                f"{app.base_url}/api/billing/portal",
                method="POST",
                payload={"customer_id": "cus_sim_123"},
            )
            self.assertEqual(st_portal, 200)
            self.assertIn("url", portal)

    def test_simulator_blocked_when_live_stripe_key_configured(self) -> None:
        cfg = self._make_config(
            stripe_secret_key="sk_test_fake_key_never_used_live",
            stripe_webhook_secret="whsec_test_secret_123",
        )
        with create_app(cfg) as app:
            st, _, err = _http_json(
                f"{app.base_url}/api/checkout/simulate-complete",
                method="POST",
                payload={"session_id": "cs_sim_123"},
            )
            self.assertEqual(st, 403)
            self.assertEqual(err["code"], "simulator_disabled")

    def test_stripe_webhook_raw_body_hmac_verification(self) -> None:
        with create_app(self._make_config()) as app:
            raw_json = (
                '{"id":"evt_raw_001","type":"checkout.session.completed",'
                '"data":{"object":{"id":"cs_raw_001","mode":"payment",'
                '"payment_status":"paid","customer":"cus_raw_1",'
                '"customer_email":"café@example.com",'
                '"metadata":{"plan_id":"audit_standard","note":"Caf\\u00e9"}}}}'
            ).encode("utf-8")
            sig = StripeService.sign_test_payload(raw_json, SIMULATOR_WEBHOOK_SECRET)

            st_ok, _, res_ok = _http_json(
                f"{app.base_url}/api/webhooks/stripe",
                method="POST",
                headers={"Stripe-Signature": sig, "Content-Type": "application/json"},
            )
            # Without body above _http_json sends None -> expect 400
            self.assertEqual(st_ok, 400)

            st_valid, _, body_valid = _http_request(
                f"{app.base_url}/api/webhooks/stripe",
                method="POST",
                data=raw_json,
                headers={"Stripe-Signature": sig, "Content-Type": "application/json"},
            )
            self.assertEqual(st_valid, 200)
            self.assertTrue(json.loads(body_valid.decode("utf-8"))["received"])

            # Tampered whitespace/bytes with same signature must fail 400
            tampered = raw_json.replace(b"\\u00e9", b"\xc3\xa9")
            st_tamper, _, _ = _http_request(
                f"{app.base_url}/api/webhooks/stripe",
                method="POST",
                data=tampered,
                headers={"Stripe-Signature": sig, "Content-Type": "application/json"},
            )
            self.assertEqual(st_tamper, 400)

            # Invalid signature -> 400
            st_bad, _, _ = _http_request(
                f"{app.base_url}/api/webhooks/stripe",
                method="POST",
                data=raw_json,
                headers={"Stripe-Signature": "t=1,v1=deadbeef"},
            )
            self.assertEqual(st_bad, 400)

    def test_widget_lead_handles_waf_and_validates_inputs(self) -> None:
        with _MockTargetServer(status_code=403) as waf_target, create_app(
            self._make_config(allow_private=True)
        ) as app:
            st_bad_email, _, _ = _http_json(
                f"{app.base_url}/api/widget/lead",
                method="POST",
                payload={"url": waf_target.base_url, "email": "not-an-email"},
            )
            self.assertEqual(st_bad_email, 400)

            st_waf, _, lead = _http_json(
                f"{app.base_url}/api/widget/lead",
                method="POST",
                payload={"url": waf_target.base_url, "email": "lead@waf-site.example"},
            )
            self.assertEqual(st_waf, 201)
            self.assertLessEqual(lead["overall_score"], 25)

            st_leads, _, leads_res = _http_json(f"{app.base_url}/api/leads")
            self.assertEqual(st_leads, 200)
            self.assertEqual(leads_res["count"], 1)
            self.assertEqual(leads_res["leads"][0]["email"], "lead@waf-site.example")

    def test_concurrent_requests_stress(self) -> None:
        with _MockTargetServer() as target, create_app(
            self._make_config(allow_private=True)
        ) as app:
            def worker(idx: int) -> int:
                st, _, _ = _http_json(
                    f"{app.base_url}/api/widget/lead",
                    method="POST",
                    payload={
                        "url": target.base_url,
                        "email": f"concurrent{idx}@example.com",
                    },
                )
                return st

            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                statuses = list(pool.map(worker, range(8)))
            self.assertEqual(statuses, [201] * 8)
            st, _, leads = _http_json(f"{app.base_url}/api/leads")
            self.assertEqual(st, 200)
            self.assertEqual(leads["count"], 8)

    @unittest.skipUnless(os.path.exists(CHROME_BIN), "Google Chrome not installed")
    def test_chrome_headless_dump_dom_landing_dashboard_and_widget(self) -> None:
        def dump_dom(url: str) -> str:
            profile_dir = tempfile.mkdtemp(prefix="chrome_m3_test_")
            try:
                proc = subprocess.run(
                    [
                        CHROME_BIN,
                        "--headless",
                        "--disable-gpu",
                        f"--user-data-dir={profile_dir}",
                        "--no-first-run",
                        "--no-default-browser-check",
                        "--disable-background-networking",
                        "--no-pings",
                        "--disable-extensions",
                        "--virtual-time-budget=1500",
                        "--dump-dom",
                        url,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=20.0,
                    check=True,
                )
                return proc.stdout
            finally:
                shutil.rmtree(profile_dir, ignore_errors=True)

        with _MockTargetServer() as target, create_app(
            self._make_config(allow_private=True)
        ) as app:
            st_put, _, _ = _http_json(
                f"{app.base_url}/api/brand-profile",
                method="PUT",
                payload={"agency_name": "Chrome Verify Agency"},
            )
            self.assertEqual(st_put, 200)

            st_lead, _, _ = _http_json(
                f"{app.base_url}/api/widget/lead",
                method="POST",
                payload={"url": target.base_url, "email": "chromelead@test.dev"},
            )
            self.assertEqual(st_lead, 201)

            landing_dom = dump_dom(f"{app.base_url}/")
            for token in ("CiteReady", "$149", "$299", "$49", "$99", "$199", "<input"):
                self.assertIn(token, landing_dom)
            for bad in ("{{", "Lorem ipsum", "TODO", "TBD", "NaN"):
                self.assertNotIn(bad, landing_dom)

            app_dom = dump_dom(f"{app.base_url}/app")
            for token in (
                "CiteReady",
                "Chrome Verify Agency",
                "chromelead@test.dev",
                "<form",
                'value="Chrome Verify Agency"',
            ):
                self.assertIn(token, app_dom)
            for bad in ("{{", "Lorem ipsum", "TODO", "TBD", "NaN"):
                self.assertNotIn(bad, app_dom)

            widget_dom = dump_dom(f"{app.base_url}/widget")
            self.assertIn("<input", widget_dom)
            self.assertIn("email", widget_dom)
            for bad in ("{{", "Lorem ipsum", "TODO", "TBD", "NaN"):
                self.assertNotIn(bad, widget_dom)

    def test_head_requests_return_200_with_empty_body_and_content_length(self) -> None:
        with create_app(self._make_config()) as app:
            for path in ("/", "/app", "/widget", "/api/health"):
                st, hdrs, raw = _http_request(f"{app.base_url}{path}", method="HEAD")
                self.assertEqual(st, 200, path)
                self.assertEqual(raw, b"", path)
                self.assertGreater(int(hdrs.get("content-length", "0")), 0, path)

    def test_dashboard_includes_live_checkout_link_and_error_handlers(self) -> None:
        with create_app(self._make_config()) as app:
            st, _, raw = _http_request(f"{app.base_url}/app")
            self.assertEqual(st, 200)
            html = raw.decode("utf-8")
            self.assertIn("Proceed to Stripe Checkout", html)
            self.assertIn("Network error creating checkout session.", html)
            self.assertIn("Network error checking entitlements.", html)

    def test_widget_reflected_xss_escaped_and_not_executed_in_chrome(self) -> None:
        payload = "</script><script>document.title='XSS_CONFIRMED'</script>"
        encoded = urllib.parse.quote(payload, safe="")
        with create_app(self._make_config()) as app:
            url = f"{app.base_url}/widget?agency_slug={encoded}"
            st, _, raw = _http_request(url)
            self.assertEqual(st, 200)
            html = raw.decode("utf-8")
            self.assertNotIn("</script><script>", html)
            self.assertIn("\\u003c/script\\u003e\\u003cscript\\u003e", html)

            if os.path.exists(CHROME_BIN):
                profile_dir = tempfile.mkdtemp(prefix="chrome_xss_test_")
                try:
                    proc = subprocess.run(
                        [
                            CHROME_BIN,
                            "--headless",
                            "--disable-gpu",
                            f"--user-data-dir={profile_dir}",
                            "--no-first-run",
                            "--no-default-browser-check",
                            "--disable-background-networking",
                            "--no-pings",
                            "--disable-extensions",
                            "--virtual-time-budget=1500",
                            "--dump-dom",
                            url,
                        ],
                        capture_output=True,
                        text=True,
                        timeout=20.0,
                        check=True,
                    )
                    self.assertNotIn("<title>XSS_CONFIRMED</title>", proc.stdout)
                finally:
                    shutil.rmtree(profile_dir, ignore_errors=True)

    def test_concurrent_burst_24_threads_36_mixed_requests_zero_resets(self) -> None:
        with _MockTargetServer() as target, create_app(
            self._make_config(allow_private=True)
        ) as app:
            barrier = threading.Barrier(24)

            def task(idx: int) -> Tuple[int, str]:
                if idx < 24:
                    barrier.wait(timeout=5.0)
                mode = idx % 5
                if mode == 0:
                    st, _, _ = _http_json(
                        f"{app.base_url}/api/preview-scan",
                        method="POST",
                        payload={"url": target.base_url},
                    )
                    return st, "preview"
                if mode == 1:
                    st, _, _ = _http_json(
                        f"{app.base_url}/api/audits",
                        method="POST",
                        payload={
                            "url": target.base_url,
                            "email": f"burst{idx}@example.com",
                        },
                    )
                    return st, "audit"
                if mode == 2:
                    st, _, _ = _http_json(
                        f"{app.base_url}/api/widget/lead",
                        method="POST",
                        payload={
                            "url": target.base_url,
                            "email": f"lead{idx}@example.com",
                        },
                    )
                    return st, "lead"
                if mode == 3:
                    st, _, _ = _http_json(f"{app.base_url}/api/leads")
                    return st, "leads"
                st, _, _ = _http_json(f"{app.base_url}/api/brand-profile")
                return st, "brand"

            with concurrent.futures.ThreadPoolExecutor(max_workers=24) as pool:
                results = list(pool.map(task, range(36)))

            self.assertEqual(len(results), 36)
            for st, kind in results:
                self.assertIn(st, (200, 201), f"Unexpected status {st} for {kind}")


if __name__ == "__main__":
    unittest.main()
