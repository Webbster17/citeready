from __future__ import annotations

import csv
import gzip
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import io
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from citeready.ai.gemini_client import GeminiAPIError, GeminiInteractionsClient  # noqa: E402
from citeready.ai.synthesizer import Synthesizer  # noqa: E402
from citeready.billing.stripe_service import (  # noqa: E402
    SIMULATOR_WEBHOOK_SECRET,
    StripeAPIError,
    StripeService,
)
from citeready.config import Config  # noqa: E402
from citeready.db import Database  # noqa: E402
from citeready.engine import evaluate_all_checks, run_audit  # noqa: E402
from citeready.fixpack import generate_fix_pack  # noqa: E402
from citeready.fixpack.generator import build_robots_txt_patch  # noqa: E402
from citeready.models import AuditResult, CheckItem, FixPack  # noqa: E402
from citeready.outreach import load_prospects_csv, run_batch_outreach  # noqa: E402
from citeready.outreach.batch import _csv_safe_cell  # noqa: E402
from citeready.reports import render_markdown_report  # noqa: E402
from citeready.scanner.fetcher import _decompress_body, _PinnedHTTPConnection, fetch_url  # noqa: E402
from citeready.scanner.html_parser import parse_html  # noqa: E402
from citeready.scanner.robots import parse_robots_txt  # noqa: E402
from citeready.scanner.types import FetchResult, SSRFError, SiteScanBundle  # noqa: E402
from citeready.scanner.url_guard import is_ip_public, resolve_and_validate  # noqa: E402
from citeready.web import create_app  # noqa: E402
from citeready.web.validation import RequestValidationError, validate_email  # noqa: E402


class _LocalHTTPFixture:
    def __init__(self, routes: Dict[str, Tuple[int, Dict[str, str], bytes]]) -> None:
        self.routes = routes
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def port(self) -> int:
        assert self._server is not None
        return int(self._server.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def __enter__(self) -> _LocalHTTPFixture:
        routes = self.routes

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                self._serve()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                if length > 0:
                    self.rfile.read(length)
                self._serve()

            def _serve(self) -> None:
                path = urllib.parse.urlsplit(self.path).path or "/"
                status, hdrs, body = routes.get(
                    path,
                    (404, {"Content-Type": "text/plain; charset=utf-8"}, b"Not found"),
                )
                self.send_response(status)
                for k, v in hdrs.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever, daemon=True
        )
        self._thread.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=3.0)


def _http_request(
    url: str,
    *,
    method: str = "GET",
    payload: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
) -> Tuple[int, Dict[str, str], bytes]:
    data = (
        json.dumps(payload).encode("utf-8")
        if payload is not None
        else None
    )
    req_headers = dict(headers or {})
    if payload is not None:
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            hdrs = {k.lower(): v for k, v in resp.getheaders()}
            return int(resp.status), hdrs, resp.read()
    except urllib.error.HTTPError as err:
        hdrs = {k.lower(): v for k, v in err.headers.items()}
        return int(err.code), hdrs, err.read()


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
) -> Tuple[int, Dict[str, str], Dict[str, Any]]:
    status, hdrs, raw = _http_request(
        url, method=method, payload=payload, headers=headers
    )
    return status, hdrs, json.loads(raw.decode("utf-8"))


class _RawTCPResponseServer:
    """One-shot / multi-request raw TCP server emitting exact wire bytes."""

    def __init__(self, raw_response: bytes) -> None:
        self.raw_response = raw_response
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self.port = 0

    def __enter__(self) -> _RawTCPResponseServer:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(16)
        sock.settimeout(0.2)
        self._sock = sock
        self.port = int(sock.getsockname()[1])

        def _serve() -> None:
            while not self._stop.is_set():
                try:
                    conn, _ = sock.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                try:
                    conn.settimeout(1.0)
                    try:
                        conn.recv(4096)
                    except OSError:
                        pass
                    conn.sendall(self.raw_response)
                except OSError:
                    pass
                finally:
                    try:
                        conn.close()
                    except OSError:
                        pass

        self._thread = threading.Thread(target=_serve, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)


def _sample_html(title: str = "Acme Services — Book Consultation") -> bytes:
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title}</title>
  <meta name="description" content="Trusted B2B and local legal services with transparent pricing and instant booking.">
  <script type="application/ld+json">{{"@context":"https://schema.org","@type":"Organization","name":"Acme Services","url":"https://acme.test"}}</script>
</head>
<body>
  <main>
    <h1>Acme Services</h1>
    <h2>How can we help?</h2>
    <p>Acme Services provides comprehensive advisory, audit, and remediation services designed to improve search visibility and customer conversion rates across desktop and mobile experiences.</p>
    <a href="/contact" class="cta">Book Now</a>
    <a href="tel:+15125550100">Call Us</a>
  </main>
</body>
</html>
""".encode("utf-8")


class TestTier5AdversarialTrackA(unittest.TestCase):
    def test_markdown_report_escapes_all_dynamic_fields_and_empty_cta_links(self) -> None:
        audit = AuditResult(
            audit_id="aud_<script>alert(0)</script>`tick`",
            url="https://evil.test/<script>alert(1)</script>",
            final_url="https://evil.test/<img src=x onerror=alert(2)>",
            http_status=200,
            ttfb_ms=110,
            overall_score=55,
            grade="F<script>g</script>",
            pillar_scores={"geo": 50, "seo": 55, "conversion": 60, "wcag": 55},
            checks=[
                CheckItem(
                    id="seo_h1",
                    pillar="seo",
                    title="H1 <script>alert(3)</script>",
                    status="fail",
                    score=0,
                    weight=0.1,
                    evidence="first_h1='<img src=x onerror=alert(4)>'",
                    recommendation="Fix <script>alert(5)</script>",
                )
            ],
            top_defects=["[SEO] H1 — first_h1='<script>alert(6)</script>'"],
            signals={},
            fix_pack=FixPack(
                llms_txt="# Safe\n",
                robots_txt_patch="User-agent: *\nAllow: /\n",
                json_ld={},
                json_ld_html='<script type="application/ld+json">{}</script>',
            ),
            executive_summary="Line 1 <script>alert(7)</script>\n\nLine 2 <img src=x onerror=alert(8)>",
            summary_mode="deterministic",
            disclaimer="Triage ~30-40% <script>alert(9)</script>",
            created_at="2026-11-28T00:00:00Z<script>alert(10)</script>",
        )
        brand = {
            "agency_name": "Agency <script>alert(11)</script>",
            "cta_text": "Click [here](javascript:alert(1)) <img src=x onerror=alert(12)>",
            "cta_url": "",
            "contact_email": "<script>alert(13)</script>@evil.test",
            "footer_note": "Footer <img src=x onerror=alert(14)>",
        }
        md = render_markdown_report(audit, brand)

        self.assertNotIn("<script>alert(", md)
        self.assertNotIn("<img src=x onerror=alert(", md)
        self.assertNotIn("[here](javascript:alert(1))", md)
        self.assertIn(r"\[here\](javascript:alert(1))", md)
        self.assertIn("&lt;script&gt;alert(7)&lt;/script&gt;\n\nLine 2", md)
        self.assertIn("&lt;script&gt;alert(13)&lt;/script&gt;@evil.test", md)

        # Compatibility with tests/test_m3_reports.py:239
        md_compat = render_markdown_report(
            audit,
            {
                "agency_name": "Agency",
                "cta_text": "<img src=x onerror=alert(1)>",
                "cta_url": "javascript:alert(1)",
            },
        )
        self.assertIn("- &lt;img src=x onerror=alert(1)&gt;", md_compat)

    def test_batch_outreach_neutralizes_csv_formula_injection(self) -> None:
        html_body = _sample_html("Formula Target Co")
        routes = {
            "/": (200, {"Content-Type": "text/html; charset=utf-8"}, html_body),
            "/robots.txt": (200, {"Content-Type": "text/plain"}, b"User-agent: *\nAllow: /\n"),
        }
        with tempfile.TemporaryDirectory() as tmp, _LocalHTTPFixture(routes) as srv:
            csv_path = Path(tmp) / "prospects.csv"
            out_dir = Path(tmp) / "out"
            csv_path.write_text(
                "url,email,company,contact_name\n"
                f"{srv.base_url}/,owner1@example.com,\"=CMD|'/C calc'!A0\",+1+1\n"
                f"{srv.base_url}/,owner2@example.com,\"  @SUM(1,1)\",Bob\n"
                f"{srv.base_url}/,owner3@example.com,Normal Law Group,Alice\n",
                encoding="utf-8",
            )
            run_batch_outreach(csv_path, out_dir, allow_private_networks=True)

            ranked_csv = out_dir / "ranked_prospects.csv"
            with ranked_csv.open("r", encoding="utf-8", newline="") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(len(rows), 3)

            by_email = {r["email"]: r for r in rows}
            self.assertTrue(by_email["owner1@example.com"]["company"].startswith("'="))
            self.assertTrue(by_email["owner1@example.com"]["subject"].startswith("'="))
            self.assertTrue(by_email["owner2@example.com"]["company"].startswith("'@"))
            self.assertTrue(by_email["owner2@example.com"]["subject"].startswith("'@"))
            self.assertEqual(_csv_safe_cell("  @SUM(1,1)"), "'  @SUM(1,1)")
            self.assertEqual(_csv_safe_cell("\t=1+1"), "'\t=1+1")
            self.assertEqual(by_email["owner3@example.com"]["company"], "Normal Law Group")
            for row in rows:
                self.assertFalse(row["rank"].startswith("'"))
                self.assertFalse(row["opportunity_score"].startswith("'"))
                self.assertTrue(row["url"].startswith("http://"))

    def test_csv_loader_preserves_multiline_quoted_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p_lf = Path(tmp) / "multiline_lf.csv"
            p_lf.write_text(
                'url,email,business_name,contact_name\n'
                'https://harborview.test,intake@harborview.test,"Harborview\nLaw Group","Jordan\nVance"\n',
                encoding="utf-8",
            )
            rows_lf = load_prospects_csv(p_lf)
            self.assertEqual(len(rows_lf), 1)
            self.assertEqual(rows_lf[0].company, "Harborview\nLaw Group")
            self.assertEqual(rows_lf[0].contact_name, "Jordan\nVance")

            p_crlf = Path(tmp) / "multiline_crlf.csv"
            p_crlf.write_bytes(
                b'url,email,business_name,contact_name\r\n'
                b'https://northstar.test,hi@northstar.test,"Northstar\nDental","Dr.\nLee"\r\n'
            )
            rows_crlf = load_prospects_csv(p_crlf)
            self.assertEqual(len(rows_crlf), 1)
            self.assertEqual(rows_crlf[0].company, "Northstar\nDental")
            self.assertEqual(rows_crlf[0].contact_name, "Dr.\nLee")

    def test_fixpack_strips_disallow_star_bom_bad_sitemap_and_encodes_md_parens(self) -> None:
        fp = generate_fix_pack(
            "https://site.test/",
            {
                "brand_name": "Site Test",
                "robots_txt": "\ufeffUser-agent: GPTBot\nDisallow: *\n\nSitemap: javascript:alert(1)\n",
                "internal_links": [
                    {
                        "url": "https://site.test/book(now)?a=1)b",
                        "title": "Book [Now](evil)",
                    }
                ],
            },
            [],
        )
        self.assertNotIn("\ufeff", fp.robots_txt_patch)
        self.assertNotIn("Disallow: *", fp.robots_txt_patch)
        self.assertNotIn("javascript:", fp.robots_txt_patch)
        self.assertEqual(fp.robots_txt_patch.count("User-agent: GPTBot"), 1)
        self.assertIn("User-agent: GPTBot\nAllow: /", fp.robots_txt_patch)
        self.assertIn("https://site.test/book%28now%29?a=1%29b", fp.llms_txt)
        self.assertIn(r"[Book \[Now\](evil)]", fp.llms_txt)

    def test_json_ld_empty_null_and_untyped_dict_score_zero(self) -> None:
        samples = [
            '<script type="application/ld+json"></script>',
            '<script type="application/ld+json">null</script>',
            '<script type="application/ld+json">{}</script>',
            '<script type="application/ld+json">{"foo": "bar"}</script>',
        ]
        for idx, block in enumerate(samples):
            with self.subTest(sample=idx):
                html_str = (
                    f'<!DOCTYPE html><html lang="en"><head><title>Test</title>{block}</head>'
                    "<body><main><h1>Hello</h1><p>Content words here for test.</p></main></body></html>"
                )
                ext = parse_html(html_str, "https://example.com/")
                bundle = SiteScanBundle(
                    target_url="https://example.com/",
                    final_url="https://example.com/",
                    origin="https://example.com",
                    fetch=FetchResult(
                        url="https://example.com/",
                        final_url="https://example.com/",
                        origin="https://example.com",
                        http_status=200,
                        content_type="text/html; charset=utf-8",
                    ),
                    html=ext,
                )
                checks, _, _ = evaluate_all_checks(bundle)
                by_id = {c.id: c for c in checks}
                self.assertEqual(by_id["geo_json_ld"].score, 0)
                self.assertEqual(by_id["geo_json_ld"].status, "fail")

    def test_ssrf_blocks_nat64_6to4_teredo_decimal_hex_and_proto_rel_redirect(self) -> None:
        for ip in (
            "64:ff9b::127.0.0.1",
            "64:ff9b::10.0.0.1",
            "2002:7f00:0001::1",
            "2001:0:4136:e378:8000:63bf:3fff:fdd2",
            "100.127.255.254",
            "198.18.0.1",
            "240.0.0.1",
        ):
            with self.subTest(ip=ip):
                self.assertFalse(is_ip_public(ip))

        for bad_url in (
            "http://2130706433/",
            "http://0x7f000001/",
            "http://127.1/",
            "http://[::ffff:7f00:1]/",
        ):
            with self.subTest(url=bad_url):
                with self.assertRaises(SSRFError):
                    resolve_and_validate(bad_url, allow_private_networks=False)

        routes = {
            "/": (302, {"Location": "//127.0.0.1/secret"}, b""),
        }
        with _LocalHTTPFixture(routes) as srv:
            def _resolve(host: str, port: int = 80) -> List[str]:
                if host == "public-redirector.example":
                    return ["93.184.216.34"]
                return ["127.0.0.1"]

            def _conn_factory(
                scheme: str, ascii_host: str, port: int, pinned_ip: str, timeout: float
            ) -> _PinnedHTTPConnection:
                return _PinnedHTTPConnection("127.0.0.1", srv.port, "127.0.0.1", timeout=timeout)

            with self.assertRaises(SSRFError):
                fetch_url(
                    "http://public-redirector.example/",
                    allow_private_networks=False,
                    resolve_host=_resolve,
                    connection_factory=_conn_factory,
                )

    def test_decompress_body_zero_max_bytes_bounded(self) -> None:
        payload = b"A" * 1000
        gz = gzip.compress(payload)
        defl = zlib.compress(payload)
        self.assertEqual(_decompress_body(gz, "gzip", 0), (b"", False, True))
        self.assertEqual(_decompress_body(defl, "deflate", 0), (b"", False, True))

        routes = {
            "/": (200, {"Content-Encoding": "gzip", "Content-Type": "text/html"}, gz),
        }
        with _LocalHTTPFixture(routes) as srv:
            res = fetch_url(srv.base_url, allow_private_networks=True, max_bytes=0)
            self.assertLessEqual(res.wire_bytes, 1)
            self.assertLessEqual(res.decoded_bytes, 1)

    def test_html_parser_unclosed_p_and_label_do_not_bleed(self) -> None:
        html_p = (
            "<html><body>"
            "<h2>What is CiteReady?</h2>"
            "<p>CiteReady evaluates AI search visibility, technical SEO, conversion trust, "
            "and automated accessibility triage across your landing pages in seconds."
            "<h2>Next Section</h2>"
            "</body></html>"
        )
        ext_p = parse_html(html_p, "https://example.com/")
        self.assertEqual(ext_p.answer_capsules, 1)

        html_lbl = (
            "<html><body>"
            '<form><label>Name <input id="name"></form>'
            '<form><input id="secret_unlabeled"></form>'
            '<label>First <input id="a"><p>Separator</p><input id="b">'
            "</body></html>"
        )
        ext_lbl = parse_html(html_lbl, "https://example.com/")
        self.assertEqual(ext_lbl.form_controls_total, 4)
        self.assertEqual(ext_lbl.form_controls_labeled, 2)
        self.assertEqual(ext_lbl.form_controls_unlabeled, 2)

    def test_monetization_margin_math_and_gmail_script_missing_arg_guard(self) -> None:
        mon_text = (_REPO_ROOT / "MONETIZATION.md").read_text(encoding="utf-8")
        scale_line = next(
            ln for ln in mon_text.splitlines() if "agency_scale_monthly" in ln and "$199.00" in ln
        )
        expected_margin = f"{((199.00 - (199.00 * 0.029 + 0.30)) / 199.00) * 100:.1f}%"
        self.assertEqual(expected_margin, "96.9%")
        self.assertIn(f"**{expected_margin}**", scale_line)

        script = str(_REPO_ROOT / "launch" / "create_gmail_drafts.sh")
        for args in (["--out-dir"], ["--summary"], ["--out-dir", "--execute"]):
            with self.subTest(args=args):
                proc = subprocess.run(
                    ["bash", script, *args],
                    cwd=str(_REPO_ROOT),
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(proc.returncode, 2)
                self.assertTrue(proc.stderr.strip())

        dry = subprocess.run(
            ["bash", script],
            cwd=str(_REPO_ROOT),
            capture_output=True,
            text=True,
        )
        self.assertEqual(dry.returncode, 0)
        self.assertIn("[DRY-RUN] gmail mutate create-draft", dry.stdout)


class TestTier5AdversarialTrackB(unittest.TestCase):
    def test_t5_config_placeholder_consistency_and_non_finite_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config.from_env(
                {
                    "PORT": "0",
                    "CITEREADY_DB_PATH": os.path.join(tmp, "cfg.db"),
                    "STRIPE_SECRET_KEY": "sk_test_placeholder",
                    "GEMINI_API_KEY": "your-api-key",
                }
            )
            self.assertEqual(cfg.stripe_mode, "local_simulator")
            self.assertEqual(cfg.ai_mode, "deterministic")
            with create_app(cfg) as app:
                st_h, _, health = _http_json(f"{app.base_url}/api/health")
                self.assertEqual(st_h, 200)
                self.assertEqual(health["stripe_mode"], "local_simulator")
                self.assertEqual(health["ai_mode"], "deterministic")

                st_app, _, raw_app = _http_request(f"{app.base_url}/app")
                self.assertEqual(st_app, 200)
                app_html = raw_app.decode("utf-8")
                self.assertIn('id="dashboard-mode-badge">local_simulator<', app_html)

        for bad_val in ("nan", "inf", "-inf", "NaN"):
            with self.subTest(timeout=bad_val):
                with self.assertRaises(ValueError):
                    Config.from_env({"CITEREADY_SCAN_TIMEOUT_S": bad_val})

    def test_t5_models_from_dict_malformed_nested_types(self) -> None:
        fp = FixPack.from_dict({"json_ld": "not_a_dict", "llms_txt": 123})
        self.assertEqual(fp.json_ld, {})
        self.assertEqual(fp.llms_txt, "123")

        aud = AuditResult.from_dict(
            {
                "audit_id": "aud_bad",
                "url": "https://example.com",
                "checks": [
                    "not_a_dict",
                    {"bad": "missing_required"},
                    {
                        "id": "c1",
                        "pillar": "geo",
                        "title": "Valid",
                        "status": "pass",
                        "score": 90,
                        "weight": 0.1,
                    },
                ],
                "pillar_scores": "not_a_dict",
                "top_defects": "not_a_list",
                "signals": ["not_a_dict"],
                "fix_pack": "not_a_dict",
            }
        )
        self.assertEqual(len(aud.checks), 1)
        self.assertEqual(aud.checks[0].id, "c1")
        self.assertEqual(aud.pillar_scores, {})
        self.assertEqual(aud.top_defects, [])
        self.assertEqual(aud.signals, {})
        self.assertIsInstance(aud.fix_pack, FixPack)

    def test_t5_webhook_payment_status_whitelist_and_mode_authoritative(self) -> None:
        db = Database(":memory:")
        try:
            svc = StripeService(None, db)
            for idx, pstatus in enumerate((None, "failed", "requires_payment_method")):
                obj: Dict[str, Any] = {
                    "id": f"cs_bad_{idx}",
                    "customer": f"cus_bad_{idx}",
                    "customer_email": f"bad{idx}@example.com",
                    "mode": "payment",
                    "metadata": {"plan_id": "audit_standard", "customer_email": f"bad{idx}@example.com"},
                }
                if pstatus is not None:
                    obj["payment_status"] = pstatus
                raw = json.dumps(
                    {"id": f"evt_bad_{idx}", "type": "checkout.session.completed", "data": {"object": obj}}
                ).encode("utf-8")
                sig = svc.sign_test_payload(raw, SIMULATOR_WEBHOOK_SECRET, 1_750_000_000 + idx)
                res = svc.handle_webhook(raw, sig, now=1_750_000_000 + idx)
                self.assertEqual(res["action"], "ignored_unpaid_checkout")
                ev_row = db.webhook_events.get(f"evt_bad_{idx}")
                assert ev_row is not None
                self.assertEqual(ev_row["processing_status"], "ignored")
                self.assertFalse(svc.has_active_entitlement(f"bad{idx}@example.com"))

            # no_payment_required grants entitlement, and forged mode='subscription' cannot override audit_standard
            raw_npr = json.dumps(
                {
                    "id": "evt_npr_1",
                    "type": "checkout.session.completed",
                    "data": {
                        "object": {
                            "id": "cs_npr_1",
                            "customer": "cus_npr_1",
                            "customer_email": "npr@example.com",
                            "payment_status": "no_payment_required",
                            "mode": "subscription",
                            "subscription": "sub_forged_1",
                            "metadata": {"plan_id": "audit_standard", "customer_email": "npr@example.com"},
                        }
                    },
                }
            ).encode("utf-8")
            sig_npr = svc.sign_test_payload(raw_npr, SIMULATOR_WEBHOOK_SECRET, 1_750_000_100)
            res_npr = svc.handle_webhook(raw_npr, sig_npr, now=1_750_000_100)
            self.assertEqual(res_npr["action"], "entitlement_granted")
            ents = svc.get_entitlements("npr@example.com", active_only=True)
            self.assertEqual(len(ents), 1)
            self.assertEqual(ents[0]["grant_type"], "one_time")
            self.assertEqual(ents[0]["credits_remaining"], 1)
            self.assertEqual(ents[0]["stripe_subscription_id"], "")
        finally:
            db.close()

    def test_t5_out_of_order_cancel_and_invoice_revival_blocked(self) -> None:
        db = Database(":memory:")
        try:
            svc = StripeService(None, db)
            ts = 1_750_000_000

            # 1) Out-of-order customer.subscription.deleted arrives BEFORE checkout.session.completed & subscription.created
            ev_del = json.dumps(
                {
                    "id": "evt_ooo_del",
                    "type": "customer.subscription.deleted",
                    "data": {
                        "object": {
                            "id": "sub_ooo_1",
                            "customer": "cus_ooo_1",
                            "status": "canceled",
                            "metadata": {"plan_id": "agency_pro_monthly", "customer_email": "ooo@agency.test"},
                        }
                    },
                }
            ).encode("utf-8")
            svc.handle_webhook(ev_del, svc.sign_test_payload(ev_del, SIMULATOR_WEBHOOK_SECRET, ts), now=ts)
            self.assertFalse(svc.has_active_entitlement("ooo@agency.test"))

            ev_chk = json.dumps(
                {
                    "id": "evt_ooo_chk",
                    "type": "checkout.session.completed",
                    "data": {
                        "object": {
                            "id": "cs_ooo_1",
                            "customer": "cus_ooo_1",
                            "subscription": "sub_ooo_1",
                            "payment_status": "paid",
                            "mode": "subscription",
                            "customer_email": "ooo@agency.test",
                            "metadata": {"plan_id": "agency_pro_monthly", "customer_email": "ooo@agency.test"},
                        }
                    },
                }
            ).encode("utf-8")
            svc.handle_webhook(ev_chk, svc.sign_test_payload(ev_chk, SIMULATOR_WEBHOOK_SECRET, ts + 10), now=ts + 10)
            self.assertFalse(svc.has_active_entitlement("ooo@agency.test"))

            ev_sub_cre = json.dumps(
                {
                    "id": "evt_ooo_cre",
                    "type": "customer.subscription.created",
                    "data": {
                        "object": {
                            "id": "sub_ooo_1",
                            "customer": "cus_ooo_1",
                            "status": "active",
                            "metadata": {"plan_id": "agency_pro_monthly", "customer_email": "ooo@agency.test"},
                        }
                    },
                }
            ).encode("utf-8")
            res_cre = svc.handle_webhook(
                ev_sub_cre, svc.sign_test_payload(ev_sub_cre, SIMULATOR_WEBHOOK_SECRET, ts + 20), now=ts + 20
            )
            self.assertEqual(res_cre["action"], "ignored_already_canceled")
            self.assertFalse(svc.has_active_entitlement("ooo@agency.test"))

            # 2) Invoice failure/success (both sub_id and customer-only) cannot revive canceled subscription
            for idx, (ev_id, ev_type, inv_obj) in enumerate(
                [
                    ("evt_inv_fail_sub", "invoice.payment_failed", {"id": "in_1", "customer": "cus_ooo_1", "subscription": "sub_ooo_1"}),
                    ("evt_inv_ok_sub", "invoice.payment_succeeded", {"id": "in_2", "customer": "cus_ooo_1", "subscription": "sub_ooo_1"}),
                    ("evt_inv_fail_cust", "invoice.payment_failed", {"id": "in_3", "customer": "cus_ooo_1"}),
                    ("evt_inv_ok_cust", "invoice.payment_succeeded", {"id": "in_4", "customer": "cus_ooo_1"}),
                ],
                start=1,
            ):
                raw_inv = json.dumps({"id": ev_id, "type": ev_type, "data": {"object": inv_obj}}).encode("utf-8")
                svc.handle_webhook(
                    raw_inv,
                    svc.sign_test_payload(raw_inv, SIMULATOR_WEBHOOK_SECRET, ts + 30 + idx),
                    now=ts + 30 + idx,
                )
                ent = db.entitlements.get_by_subscription_id("sub_ooo_1")
                assert ent is not None
                self.assertEqual(ent["status"], "canceled")
                self.assertFalse(svc.has_active_entitlement("ooo@agency.test"))
        finally:
            db.close()

    def test_t5_gating_redacts_json_removes_anon_fallback_and_consumes_credit(self) -> None:
        routes = {
            "/": (200, {"Content-Type": "text/html; charset=utf-8"}, _sample_html("Gated Client")),
            "/robots.txt": (200, {"Content-Type": "text/plain"}, b"User-agent: *\nAllow: /\n"),
        }
        with tempfile.TemporaryDirectory() as tmp, _LocalHTTPFixture(routes) as target:
            cfg = Config(
                port=0,
                db_path=os.path.join(tmp, "gate.db"),
                allow_private_networks=True,
                require_entitlement=True,
            )
            with create_app(cfg) as app:
                buyer = "creditbuyer@example.com"
                st_post, _, created = _http_json(
                    f"{app.base_url}/api/audits",
                    method="POST",
                    payload={"url": target.base_url, "email": buyer},
                )
                self.assertEqual(st_post, 201)
                aid = created["audit_id"]
                expected_redacted = {
                    "locked": True,
                    "llms_txt": "",
                    "robots_txt_patch": "",
                    "json_ld": {},
                    "json_ld_html": "",
                }
                self.assertEqual(created["fix_pack"], expected_redacted)

                _, _, listed = _http_json(f"{app.base_url}/api/audits")
                self.assertEqual(listed["audits"][0]["fix_pack"], expected_redacted)

                _, _, fetched = _http_json(f"{app.base_url}/api/audits/{aid}")
                self.assertEqual(fetched["fix_pack"], expected_redacted)

                # Grant 1 credit via simulator
                _, _, cs = _http_json(
                    f"{app.base_url}/api/checkout/sessions",
                    method="POST",
                    payload={"plan_id": "audit_standard", "email": buyer},
                )
                _http_json(
                    f"{app.base_url}/api/checkout/simulate-complete",
                    method="POST",
                    payload={"session_id": cs["session_id"]},
                )

                # Anonymous /fixpack.zip without ?email= or header MUST fail 402 even when audit.customer_email is entitled
                st_anon, _, err_anon = _http_json(
                    f"{app.base_url}/api/audits/{aid}/fixpack.zip"
                )
                self.assertEqual(st_anon, 402)
                self.assertEqual(err_anon["code"], "entitlement_required")

                # Finite-credit user still receives redacted JSON fix_pack
                _, _, fetched_cred = _http_json(
                    f"{app.base_url}/api/audits/{aid}?email={buyer}"
                )
                self.assertEqual(fetched_cred["fix_pack"], expected_redacted)

                # HEAD does not burn credit
                st_head, _, _ = _http_request(
                    f"{app.base_url}/api/audits/{aid}/fixpack.zip?email={buyer}",
                    method="HEAD",
                )
                self.assertEqual(st_head, 200)
                _, _, ent_before = _http_json(f"{app.base_url}/api/entitlements?email={buyer}")
                self.assertEqual(ent_before["entitlements"][0]["credits_remaining"], 1)

                # 1st GET consumes credit 1 -> 0
                st_z1, _, raw_z1 = _http_request(
                    f"{app.base_url}/api/audits/{aid}/fixpack.zip?email={buyer}"
                )
                self.assertEqual(st_z1, 200)
                with zipfile.ZipFile(io.BytesIO(raw_z1), "r") as zf:
                    self.assertIn("llms.txt", zf.namelist())
                _, _, ent_after = _http_json(f"{app.base_url}/api/entitlements?email={buyer}")
                self.assertEqual(ent_after["entitlements"][0]["credits_remaining"], 0)

                # 2nd GET is rejected with 402
                st_z2, _, _ = _http_json(
                    f"{app.base_url}/api/audits/{aid}/fixpack.zip?email={buyer}"
                )
                self.assertEqual(st_z2, 402)

                # Unlimited subscriber gets unredacted JSON and unlimited ZIP downloads
                sub_email = "unlimited@agency.test"
                _, _, cs_sub = _http_json(
                    f"{app.base_url}/api/checkout/sessions",
                    method="POST",
                    payload={"plan_id": "agency_pro_monthly", "email": sub_email},
                )
                _http_json(
                    f"{app.base_url}/api/checkout/simulate-complete",
                    method="POST",
                    payload={"session_id": cs_sub["session_id"]},
                )
                _, _, got_sub = _http_json(
                    f"{app.base_url}/api/audits/{aid}?email={sub_email}"
                )
                self.assertNotIn("locked", got_sub["fix_pack"])
                self.assertTrue(len(got_sub["fix_pack"]["llms_txt"]) > 20)

                # /app HTML JS passes customer_email on ZIP links
                _, _, raw_app = _http_request(f"{app.base_url}/app")
                app_html = raw_app.decode("utf-8")
                self.assertIn("customer_email", app_html)
                self.assertIn("/fixpack.zip", app_html)

    def test_t5_widget_lead_invokes_synthesizer_and_gemini_fallback(self) -> None:
        routes = {
            "/": (200, {"Content-Type": "text/html; charset=utf-8"}, _sample_html("Widget Lead Site")),
        }
        # Point Gemini key at an unreachable/closed local port so Synthesizer falls back cleanly
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        closed_port = int(sock.getsockname()[1])
        sock.close()

        with tempfile.TemporaryDirectory() as tmp, _LocalHTTPFixture(routes) as target:
            cfg = Config(
                port=0,
                db_path=os.path.join(tmp, "widget.db"),
                allow_private_networks=True,
                gemini_api_key="AIza_fake_unreachable_key",
            )
            with create_app(cfg) as app:
                app.synthesizer._endpoint_url = f"http://127.0.0.1:{closed_port}/v1/interactions"
                st, _, lead_resp = _http_json(
                    f"{app.base_url}/api/widget/lead",
                    method="POST",
                    payload={"url": target.base_url, "email": "lead@prospect.test"},
                )
                self.assertEqual(st, 201)
                stored = app.db.get_audit(lead_resp["audit_id"])
                assert stored is not None
                self.assertEqual(stored["summary_mode"], "deterministic")
                self.assertIn("Readiness)", stored["executive_summary"])
                self.assertIn("Top remediation targets:", stored["executive_summary"])

    def test_t5_bind_server_rejects_explicit_5000_7000(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for bad_port in (5000, 7000):
                with self.subTest(port=bad_port):
                    cfg = Config(port=bad_port, db_path=os.path.join(tmp, f"p{bad_port}.db"))
                    with self.assertRaises(ValueError):
                        create_app(cfg)

    def test_t5_open_redirect_header_smuggling_and_email_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(port=0, db_path=os.path.join(tmp, "websec.db"))
            with create_app(cfg) as app:
                # Open redirect rejected on checkout & billing portal
                st_c1, _, _ = _http_json(
                    f"{app.base_url}/api/checkout/sessions",
                    method="POST",
                    payload={
                        "plan_id": "audit_standard",
                        "email": "ok@example.com",
                        "success_url": "https://evil.example/steal",
                    },
                )
                self.assertEqual(st_c1, 400)

                st_c2, _, _ = _http_json(
                    f"{app.base_url}/api/checkout/sessions",
                    method="POST",
                    payload={
                        "plan_id": "audit_standard",
                        "email": "ok@example.com",
                        "cancel_url": "//evil.example/steal",
                    },
                )
                self.assertEqual(st_c2, 400)

                st_p, _, _ = _http_json(
                    f"{app.base_url}/api/billing/portal",
                    method="POST",
                    payload={"customer_id": "cus_123", "return_url": "https://evil.example/r"},
                )
                self.assertEqual(st_p, 400)

                # Relative path same-origin succeeds
                st_rel, _, rel_sess = _http_json(
                    f"{app.base_url}/api/checkout/sessions",
                    method="POST",
                    payload={
                        "plan_id": "audit_standard",
                        "email": "ok@example.com",
                        "success_url": "/app?done=1",
                    },
                )
                self.assertEqual(st_rel, 201)
                self.assertEqual(rel_sess["payload"]["success_url"], f"{app.base_url}/app?done=1")

                # Raw socket duplicate Content-Length and Transfer-Encoding: chunked smuggling checks
                for req_bytes in (
                    (
                        b"POST /api/webhooks/stripe HTTP/1.1\r\n"
                        b"Host: 127.0.0.1\r\n"
                        b"Content-Length: 2\r\n"
                        b"Content-Length: 15\r\n"
                        b"Connection: close\r\n\r\n{}"
                    ),
                    (
                        b"POST /api/webhooks/stripe HTTP/1.1\r\n"
                        b"Host: 127.0.0.1\r\n"
                        b"Transfer-Encoding: chunked\r\n"
                        b"Connection: close\r\n\r\n0\r\n\r\n"
                    ),
                ):
                    with socket.create_connection(("127.0.0.1", app.port), timeout=5.0) as s:
                        s.sendall(req_bytes)
                        raw_resp = b""
                        while True:
                            chunk = s.recv(4096)
                            if not chunk:
                                break
                            raw_resp += chunk
                    status_line = raw_resp.split(b"\r\n", 1)[0]
                    self.assertIn(b"400", status_line)

            # Email validation & CRLF URL rejection & BrandProfile collision
            self.assertEqual(validate_email("café@example.com"), "café@example.com")
            for bad_email in (
                "del\x7f@example.com",
                "a<script>@example.com",
                "a@-bad.com",
                "a@bad-.com",
                "a\n@example.com",
                "a@bad..com",
                "a@b",
            ):
                with self.subTest(bad_email=bad_email):
                    with self.assertRaises(RequestValidationError):
                        validate_email(bad_email)
                    with self.assertRaises(ValueError):
                        StripeService(None, Database(":memory:")).create_checkout_session(
                            "audit_standard", bad_email
                        )

            db = Database(":memory:")
            try:
                svc = StripeService(None, db)
                with self.assertRaises(ValueError):
                    svc.create_checkout_session(
                        "audit_standard",
                        "ok@example.com",
                        success_url="https://example.com\r\nX-Injected: 1",
                    )
                with self.assertRaises(ValueError):
                    db.create_lead(url="https://example.com", email="a\n@example.com")
                db.upsert_brand_profile({"agency_slug": "agency_a", "profile_id": "bp_shared"})
                with self.assertRaises(ValueError):
                    db.upsert_brand_profile({"agency_slug": "agency_b", "profile_id": "bp_shared"})
            finally:
                db.close()

    def test_t5_client_transport_incomplete_read_utf8_and_file_scheme(self) -> None:
        with self.assertRaises(ValueError):
            GeminiInteractionsClient("AIza_test_key", endpoint_url="file:///etc/passwd")
        with self.assertRaises(ValueError):
            GeminiInteractionsClient("AIza_test_key", timeout_s=float("nan"))
        with self.assertRaises(ValueError):
            Synthesizer({"GEMINI_API_KEY": "AIza_test_key"}, timeout_s=float("inf"))

        # IncompleteRead over real TCP socket
        trunc_wire = (
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: application/json\r\n"
            b"Content-Length: 100\r\n"
            b"Connection: close\r\n\r\n"
            b'{"id":"partial"'
        )
        with _RawTCPResponseServer(trunc_wire) as tcp_srv:
            gclient = GeminiInteractionsClient(
                "AIza_test_key",
                endpoint_url=f"http://127.0.0.1:{tcp_srv.port}/v1/interactions",
            )
            with self.assertRaises(GeminiAPIError):
                gclient.create_interaction("hi")

            svc = StripeService(
                {"STRIPE_SECRET_KEY": "sk_test_fake_123", "STRIPE_API_BASE": f"http://127.0.0.1:{tcp_srv.port}"},
                Database(":memory:"),
            )
            with self.assertRaises(StripeAPIError):
                svc.create_checkout_session("audit_standard", "buyer@example.com")

        # Invalid UTF-8 bytes over real TCP socket
        bad_utf8_wire = (
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: application/json\r\n"
            b"Content-Length: 3\r\n"
            b"Connection: close\r\n\r\n"
            b"\xff\xfe\xfd"
        )
        with _RawTCPResponseServer(bad_utf8_wire) as tcp_srv:
            gclient = GeminiInteractionsClient(
                "AIza_test_key",
                endpoint_url=f"http://127.0.0.1:{tcp_srv.port}/v1/interactions",
            )
            with self.assertRaises(GeminiAPIError):
                gclient.create_interaction("hi")

            svc = StripeService(
                {"STRIPE_SECRET_KEY": "sk_test_fake_123", "STRIPE_API_BASE": f"http://127.0.0.1:{tcp_srv.port}"},
                Database(":memory:"),
            )
            with self.assertRaises(StripeAPIError):
                svc.create_checkout_session("audit_standard", "buyer@example.com")

        # Synthesizer string top_defects guard & partial pillar_takeaways merge
        partial_payload = json.dumps(
            {
                "id": "int_partial_1",
                "status": "completed",
                "steps": [
                    {
                        "type": "model_output",
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    {
                                        "executive_summary": "Executive summary body.",
                                        "top_priorities": [],
                                        "quick_wins": ["Fix robots.txt"],
                                        "pillar_takeaways": {"geo": "Custom GEO takeaway"},
                                        "wcag_disclaimer": "Automated WCAG triage covers ~30-40% only.",
                                    }
                                ),
                            }
                        ],
                    }
                ],
            }
        ).encode("utf-8")
        with _LocalHTTPFixture(
            {"/v1/interactions": (200, {"Content-Type": "application/json"}, partial_payload)}
        ) as gsrv:
            synth = Synthesizer(
                {"GEMINI_API_KEY": "AIza_test_key"},
                endpoint_url=f"{gsrv.base_url}/v1/interactions",
            )
            det = synth.generate_deterministic_structured(
                {
                    "url": "https://acme.test",
                    "pillar_scores": {"geo": 50, "seo": 70, "conversion": 80, "wcag": 65},
                    "top_defects": "broken",
                }
            )
            self.assertEqual(det["top_priorities"][0]["title"], "broken")

            structured = synth.synthesize_structured(
                {
                    "url": "https://acme.test",
                    "pillar_scores": {"geo": 50, "seo": 70, "conversion": 80, "wcag": 65},
                    "top_defects": "broken",
                }
            )
            self.assertEqual(structured["mode"], "gemini")
            self.assertEqual(structured["pillar_takeaways"]["geo"], "Custom GEO takeaway")
            self.assertIn("seo", structured["pillar_takeaways"])
            self.assertIn("conversion", structured["pillar_takeaways"])
            self.assertIn("wcag", structured["pillar_takeaways"])

    def test_t5_concurrent_consume_credit_and_wal_multi_connection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "conc.db")
            db = Database(db_path)
            try:
                db.upsert_entitlement(
                    customer_email="race@example.com",
                    plan_id="audit_standard",
                    grant_type="one_time",
                    status="active",
                    features=["full_audit", "fix_pack"],
                    credits_remaining=1,
                    source_session_id="cs_race_1",
                )
                n_threads = 20
                barrier = threading.Barrier(n_threads)
                results: List[bool] = []
                lock = threading.Lock()

                def _worker() -> None:
                    barrier.wait(timeout=5.0)
                    ok = db.entitlements.consume_credit("race@example.com", "fix_pack")
                    with lock:
                        results.append(ok)

                threads = [threading.Thread(target=_worker) for _ in range(n_threads)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=10.0)

                self.assertEqual(len(results), n_threads)
                self.assertEqual(sum(1 for r in results if r), 1)
                self.assertEqual(sum(1 for r in results if not r), n_threads - 1)
            finally:
                db.close()

            # 8 independent Database instances writing concurrently under WAL
            wal_path = os.path.join(tmp, "wal_stress.db")
            init_db = Database(wal_path)
            init_db.close()
            errors: List[Exception] = []
            w_barrier = threading.Barrier(8)

            def _wal_writer(idx: int) -> None:
                conn_db = Database(wal_path)
                try:
                    w_barrier.wait(timeout=5.0)
                    for j in range(5):
                        conn_db.create_lead(
                            url=f"https://site-{idx}-{j}.example",
                            email=f"lead{idx}_{j}@example.com",
                            overall_score=75,
                            grade="C",
                        )
                except Exception as exc:
                    errors.append(exc)
                finally:
                    conn_db.close()

            w_threads = [threading.Thread(target=_wal_writer, args=(i,)) for i in range(8)]
            for t in w_threads:
                t.start()
            for t in w_threads:
                t.join(timeout=15.0)

            self.assertEqual(errors, [])
            verify_db = Database(wal_path)
            try:
                leads = verify_db.list_leads(limit=100)
                self.assertEqual(len(leads), 40)
            finally:
                verify_db.close()

    def test_t5_fixpack_robots_drops_rfc9309_root_blocking_patterns(self) -> None:
        for bad_rule in (
            "Disallow: /**",
            "Disallow: /*$",
            "Disallow: /$",
            "Disallow: **$",
            "Disallow: */*",
        ):
            with self.subTest(bad_rule=bad_rule):
                raw_robots = (
                    "User-agent: GPTBot\n"
                    f"{bad_rule}\n"
                    "Disallow: /admin\n"
                    "Disallow: /private/\n"
                )
                patch = build_robots_txt_patch(
                    "https://example.com/",
                    {"robots_txt": raw_robots},
                )
                _, blocked, _, _, _, _ = parse_robots_txt(patch, target_path="/")
                self.assertEqual(blocked, [])
                self.assertIn("Disallow: /admin", patch)
                self.assertIn("Disallow: /private/", patch)

    def test_t5_csv_safe_cell_neutralizes_all_leading_whitespace_prefixes(self) -> None:
        for raw in (
            "\n=1+1",
            "\x0b=1+1",
            "\f=1+1",
            " \n\x0b\f+cmd",
            "\t-1",
            "\r@SUM(1,1)",
            "  \n\t=HYPERLINK()",
        ):
            with self.subTest(raw=raw):
                safe = _csv_safe_cell(raw)
                self.assertEqual(safe, "'" + raw)

        self.assertEqual(_csv_safe_cell("Acme Law Group"), "Acme Law Group")
        self.assertEqual(_csv_safe_cell(123), 123)
        self.assertEqual(_csv_safe_cell(None), "")

    def test_t5_report_html_and_md_redact_fix_pack_under_entitlement_gate(self) -> None:
        routes = {
            "/": (200, {"Content-Type": "text/html; charset=utf-8"}, _sample_html("Gated Report Co")),
            "/robots.txt": (200, {"Content-Type": "text/plain"}, b"User-agent: GPTBot\nDisallow: /\n"),
        }
        with tempfile.TemporaryDirectory() as tmp, _LocalHTTPFixture(routes) as target:
            cfg = Config(
                port=0,
                db_path=os.path.join(tmp, "report_gate.db"),
                allow_private_networks=True,
                require_entitlement=True,
            )
            with create_app(cfg) as app:
                buyer = "unpaid@attacker.test"
                st_a, _, created = _http_json(
                    f"{app.base_url}/api/audits",
                    method="POST",
                    payload={"url": target.base_url, "email": buyer},
                )
                self.assertEqual(st_a, 201)
                aid = created["audit_id"]

                # Grant finite 1-credit entitlement (still redacted in report.html/report.md)
                _, _, cs_one = _http_json(
                    f"{app.base_url}/api/checkout/sessions",
                    method="POST",
                    payload={"plan_id": "audit_standard", "email": buyer},
                )
                _http_json(
                    f"{app.base_url}/api/checkout/simulate-complete",
                    method="POST",
                    payload={"session_id": cs_one["session_id"]},
                )

                for caller_qs in ("", f"?email={buyer}"):
                    st_h, _, raw_h = _http_request(
                        f"{app.base_url}/api/audits/{aid}/report.html{caller_qs}"
                    )
                    st_m, _, raw_m = _http_request(
                        f"{app.base_url}/api/audits/{aid}/report.md{caller_qs}"
                    )
                    self.assertEqual(st_h, 200)
                    self.assertEqual(st_m, 200)
                    html_txt = raw_h.decode("utf-8")
                    md_txt = raw_m.decode("utf-8")
                    for doc in (html_txt, md_txt):
                        self.assertIn("Gated Report Co", doc)
                        self.assertIn("CiteReady Executive Readiness Summary", doc)
                        self.assertIn("30-40%", doc)
                        self.assertIn("Fix-Pack artifacts are locked", doc)
                        self.assertNotIn("# Gated Report Co", doc)
                        self.assertNotIn("User-agent: GPTBot", doc)
                        self.assertNotIn("application/ld+json", doc)
                        self.assertNotIn("## Sitemaps", doc)

                # Unlimited subscriber gets full Fix-Pack artifacts in reports
                sub_email = "pro@agency.test"
                _, _, cs_sub = _http_json(
                    f"{app.base_url}/api/checkout/sessions",
                    method="POST",
                    payload={"plan_id": "agency_pro_monthly", "email": sub_email},
                )
                _http_json(
                    f"{app.base_url}/api/checkout/simulate-complete",
                    method="POST",
                    payload={"session_id": cs_sub["session_id"]},
                )
                st_h_sub, _, raw_h_sub = _http_request(
                    f"{app.base_url}/api/audits/{aid}/report.html?email={sub_email}"
                )
                st_m_sub, _, raw_m_sub = _http_request(
                    f"{app.base_url}/api/audits/{aid}/report.md",
                    headers={"X-Customer-Email": sub_email},
                )
                self.assertEqual(st_h_sub, 200)
                self.assertEqual(st_m_sub, 200)
                for doc in (raw_h_sub.decode("utf-8"), raw_m_sub.decode("utf-8")):
                    self.assertNotIn("Fix-Pack artifacts are locked", doc)
                    self.assertIn("# Gated Report Co", doc)
                    self.assertIn("User-agent: GPTBot", doc)
                    self.assertIn("application/ld+json", doc)

    def test_t5_raw_http_rejects_non_rfc9110_content_length(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(port=0, db_path=os.path.join(tmp, "cl_strict.db"))
            with create_app(cfg) as app:
                bad_requests = [
                    (
                        b"POST /api/audits HTTP/1.1\r\n"
                        b"Host: 127.0.0.1\r\n"
                        b"Content-Length: +2\r\n"
                        b"Connection: close\r\n\r\n{}"
                    ),
                    (
                        b"POST /api/audits HTTP/1.1\r\n"
                        b"Host: 127.0.0.1\r\n"
                        b"Content-Length: 1_0\r\n"
                        b"Connection: close\r\n\r\n{\"url\":\"\"}"
                    ),
                    (
                        b"POST /api/audits HTTP/1.1\r\n"
                        b"Host: 127.0.0.1\r\n"
                        b"Content-Length: -2\r\n"
                        b"Connection: close\r\n\r\n{}"
                    ),
                    (
                        b"POST /api/audits HTTP/1.1\r\n"
                        b"Host: 127.0.0.1\r\n"
                        b"Content-Length: \xd9\xa2\r\n"
                        b"Connection: close\r\n\r\n{}"
                    ),
                    (
                        b"POST /api/audits HTTP/1.1\r\n"
                        b"Host: 127.0.0.1\r\n"
                        b"Content-Length: 2\r\n"
                        b"Content-Length: +2\r\n"
                        b"Connection: close\r\n\r\n{}"
                    ),
                ]
                for idx, req_bytes in enumerate(bad_requests):
                    with self.subTest(case=idx):
                        with socket.create_connection(("127.0.0.1", app.port), timeout=5.0) as s:
                            s.sendall(req_bytes)
                            raw_resp = b""
                            while True:
                                chunk = s.recv(4096)
                                if not chunk:
                                    break
                                raw_resp += chunk
                        head, _, body = raw_resp.partition(b"\r\n\r\n")
                        self.assertIn(b"400", head.split(b"\r\n", 1)[0])
                        self.assertIn(b"Invalid Content-Length header", body)

                # Valid ASCII digits pass framing and reach JSON field validation
                valid_req = (
                    b"POST /api/audits HTTP/1.1\r\n"
                    b"Host: 127.0.0.1\r\n"
                    b"Content-Length: 2\r\n"
                    b"Connection: close\r\n\r\n{}"
                )
                with socket.create_connection(("127.0.0.1", app.port), timeout=5.0) as s:
                    s.sendall(valid_req)
                    raw_ok = b""
                    while True:
                        chunk = s.recv(4096)
                        if not chunk:
                            break
                        raw_ok += chunk
                _, _, ok_body = raw_ok.partition(b"\r\n\r\n")
                self.assertIn(b"Field 'url' must be a string", ok_body)

    def test_t5_stripe_service_init_rejects_nonfinite_timeout_and_invalid_api_base(self) -> None:
        db = Database(":memory:")
        try:
            for bad_timeout in ("inf", "-inf", "nan", float("inf"), float("-inf"), float("nan")):
                with self.subTest(bad_timeout=bad_timeout):
                    with self.assertRaises(ValueError):
                        StripeService(
                            {"STRIPE_SECRET_KEY": "sk_test_fake", "REQUEST_TIMEOUT_S": bad_timeout},
                            db,
                        )

            for bad_base in (
                "file:///etc/passwd",
                "javascript:alert(1)",
                "ftp://api.stripe.com",
                "https://user:pass@api.stripe.com",
                "https://api.stripe.com\nX-Injected: 1",
                "/",
            ):
                with self.subTest(bad_base=bad_base):
                    with self.assertRaises(ValueError):
                        StripeService(
                            {"STRIPE_SECRET_KEY": "sk_test_fake", "STRIPE_API_BASE": bad_base},
                            db,
                        )

            ok_svc = StripeService(
                {
                    "STRIPE_SECRET_KEY": "sk_test_fake",
                    "STRIPE_API_BASE": "http://127.0.0.1:9999/",
                    "REQUEST_TIMEOUT_S": "5.0",
                },
                db,
            )
            self.assertEqual(ok_svc.stripe_api_base, "http://127.0.0.1:9999")
            self.assertEqual(ok_svc.timeout_s, 5.0)
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
