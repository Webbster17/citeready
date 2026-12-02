"""Immediate pre-M3/M4 self-tests for local fixture servers, NetworkTrapProxy,
Stripe webhook signer, Chrome headless DOM + fetch(), and opaque-box AST rules.
"""
from __future__ import annotations

import gzip
import hashlib
import hmac
import json
from pathlib import Path
import re
import socket
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
import zlib

from e2e_tests.fixtures import (
    AI_BOTS,
    ALL_DEFAULT_PROFILES,
    E2E_DIR,
    FORBIDDEN_PORTS,
    FixtureCluster,
    FixtureSite,
    NetworkTrapProxy,
    _bytes_spec,
    _optimal_html,
    _text_spec,
    allocate_ephemeral_port,
    assert_wcag_triage_disclaimer,
    find_checks,
    http_request,
    make_custom_site,
    run_headless_chrome_dom,
    sign_stripe_webhook,
    verify_opaque_box_ast,
)


class FixtureClusterSelfTest(unittest.TestCase):
    """Verify all fixture target site profiles serve deterministic HTTP responses."""

    def test_all_default_profiles_start_and_stop_cleanly(self) -> None:
        bound_ports = []
        with FixtureCluster() as cluster:
            self.assertEqual(set(cluster.sites.keys()), set(ALL_DEFAULT_PROFILES))
            for name, site in cluster.sites.items():
                self.assertGreater(site.port, 0, f"{name} did not bind an ephemeral port")
                self.assertNotIn(site.port, FORBIDDEN_PORTS, f"{name} bound forbidden port")
                bound_ports.append(site.port)
                status, _, _, _ = http_request(site.url("/favicon.ico"))
                self.assertEqual(status, 204, f"{name} /favicon.ico expected 204")

        # Confirm clean shutdown of all listening sockets
        for port in bound_ports:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.settimeout(0.5)
                with self.assertRaises((ConnectionRefusedError, OSError)):
                    sock.connect(("127.0.0.1", port))

    def test_optimal_site_routes_and_structured_data(self) -> None:
        with FixtureSite("optimal_site") as site:
            status, headers, body, _ = http_request(site.url("/"))
            self.assertEqual(status, 200)
            self.assertIn("strict-transport-security", headers)
            self.assertIn("content-security-policy", headers)
            self.assertEqual(headers.get("x-frame-options"), "DENY")
            html = body.decode("utf-8")
            self.assertIn('<html lang="en">', html)
            self.assertIn("application/ld+json", html)

            r_status, _, r_body, _ = http_request(site.url("/robots.txt"))
            self.assertEqual(r_status, 200)
            robots_txt = r_body.decode("utf-8")
            for bot in AI_BOTS:
                self.assertIn(bot, robots_txt)

            l_status, _, l_body, _ = http_request(site.url("/llms.txt"))
            self.assertEqual(l_status, 200)
            self.assertIn("# ApexCloud Analytics", l_body.decode("utf-8"))

            s_status, _, s_body, _ = http_request(site.url("/sitemap.xml"))
            self.assertEqual(s_status, 200)
            root = ET.fromstring(s_body.decode("utf-8"))
            self.assertTrue(root.tag.endswith("urlset"))

            # XSS and Unicode routes on optimal_site
            x_status, _, x_body, _ = http_request(site.url("/xss-title"))
            self.assertEqual(x_status, 200)
            self.assertIn("Evil </script><script>alert(1)</script> Co", x_body.decode("utf-8"))

            u_status, _, u_body, _ = http_request(site.url("/unicode-title"))
            self.assertEqual(u_status, 200)
            self.assertIn("Café København — ÆØÅ", u_body.decode("utf-8"))

            self.assertGreaterEqual(len(site.request_log), 6)

    def test_smb_profiles_law_medspa_plumbing(self) -> None:
        with FixtureCluster(["law_firm_smb_site", "medspa_smb_site", "plumbing_smb_site"]) as c:
            st, _, body, _ = http_request(c["law_firm_smb_site"].url("/robots.txt"))
            self.assertEqual(st, 200)
            self.assertIn("GPTBot", body.decode("utf-8"))
            st_llms, _, _, _ = http_request(c["law_firm_smb_site"].url("/llms.txt"))
            self.assertEqual(st_llms, 404)

            st_m, _, body_m, _ = http_request(c["medspa_smb_site"].url("/"))
            self.assertEqual(st_m, 200)
            self.assertIn("Lumina MedSpa", body_m.decode("utf-8"))
            st_mr, _, body_mr, _ = http_request(c["medspa_smb_site"].url("/robots.txt"))
            self.assertEqual(st_mr, 200)
            self.assertIn("OAI-SearchBot", body_mr.decode("utf-8"))

            st_p, _, body_p, _ = http_request(c["plumbing_smb_site"].url("/"))
            self.assertEqual(st_p, 200)
            self.assertIn("tel:+15550137788", body_p.decode("utf-8"))

    def test_waf_and_spa_and_wcag_profiles(self) -> None:
        with FixtureCluster(["waf_403_site", "waf_429_site", "waf_503_site", "spa_empty_site", "wcag_broken_site"]) as c:
            s403, h403, b403, _ = http_request(c["waf_403_site"].url("/"))
            self.assertEqual(s403, 403)
            self.assertEqual(h403.get("cf-mitigated"), "challenge")
            self.assertIn("Cloudflare", b403.decode("utf-8"))

            s429, h429, _, _ = http_request(c["waf_429_site"].url("/"))
            self.assertEqual(s429, 429)
            self.assertEqual(h429.get("retry-after"), "60")

            s503, _, b503, _ = http_request(c["waf_503_site"].url("/"))
            self.assertEqual(s503, 503)
            self.assertIn("Checking your browser", b503.decode("utf-8"))

            s_spa, _, b_spa, _ = http_request(c["spa_empty_site"].url("/"))
            self.assertEqual(s_spa, 200)
            self.assertIn('<div id="root"></div>', b_spa.decode("utf-8"))

            s_wcag, _, b_wcag, _ = http_request(c["wcag_broken_site"].url("/"))
            self.assertEqual(s_wcag, 200)
            wcag_html = b_wcag.decode("utf-8")
            self.assertIn("user-scalable=no", wcag_html)
            self.assertIn("<h4>", wcag_html)
            self.assertIn("<button></button>", wcag_html)

    def test_redirect_compressed_latin1_slow_noindex_xss_unicode(self) -> None:
        with FixtureCluster(
            [
                "redirect_site",
                "compressed_site",
                "latin1_site",
                "slow_site",
                "noindex_site",
                "xss_title_site",
                "unicode_title_site",
            ]
        ) as c:
            # Redirect hops & loop & hop/0
            s_no_redir, h_no_redir, _, _ = http_request(
                c["redirect_site"].url("/"), follow_redirects=False
            )
            self.assertEqual(s_no_redir, 301)
            self.assertEqual(h_no_redir.get("location"), "/v2/landing")

            s_final, _, b_final, final_url = http_request(c["redirect_site"].url("/"))
            self.assertEqual(s_final, 200)
            self.assertTrue(final_url.endswith("/final"))
            self.assertIn("Final Destination", b_final.decode("utf-8"))

            s_loop, h_loop, _, _ = http_request(
                c["redirect_site"].url("/loop"), follow_redirects=False
            )
            self.assertEqual(s_loop, 302)
            self.assertEqual(h_loop.get("location"), "/loop")

            s_hop, h_hop, _, _ = http_request(
                c["redirect_site"].url("/hop/0"), follow_redirects=False
            )
            self.assertEqual(s_hop, 302)
            self.assertEqual(h_hop.get("location"), "/hop/1")

            # Compressed gzip & deflate
            s_gz, h_gz, b_gz, _ = http_request(c["compressed_site"].url("/"))
            self.assertEqual(s_gz, 200)
            self.assertEqual(h_gz.get("content-encoding"), "gzip")
            self.assertIn("Compressed Site", gzip.decompress(b_gz).decode("utf-8"))

            s_df, h_df, b_df, _ = http_request(c["compressed_site"].url("/deflate"))
            self.assertEqual(s_df, 200)
            self.assertEqual(h_df.get("content-encoding"), "deflate")
            self.assertIn("Compressed Hero", zlib.decompress(b_df).decode("utf-8"))

            # Latin-1 bytes
            s_l1, h_l1, b_l1, _ = http_request(c["latin1_site"].url("/"))
            self.assertEqual(s_l1, 200)
            self.assertIn("iso-8859-1", h_l1.get("content-type", "").lower())
            self.assertIn("Café København", b_l1.decode("iso-8859-1"))

            # Slow delay
            t0 = time.monotonic()
            s_slow, _, _, _ = http_request(c["slow_site"].url("/"))
            elapsed = time.monotonic() - t0
            self.assertEqual(s_slow, 200)
            self.assertGreaterEqual(elapsed, 0.15)

            # Noindex meta & X-Robots-Tag
            s_ni, _, b_ni, _ = http_request(c["noindex_site"].url("/"))
            self.assertEqual(s_ni, 200)
            self.assertIn("noindex, nofollow", b_ni.decode("utf-8"))

            s_xr, h_xr, _, _ = http_request(c["noindex_site"].url("/x-robots"))
            self.assertEqual(s_xr, 200)
            self.assertEqual(h_xr.get("x-robots-tag"), "noindex")

            # Dedicated XSS & Unicode sites
            _, _, bx, _ = http_request(c["xss_title_site"].url("/"))
            self.assertIn("<script>alert(1)</script>", bx.decode("utf-8"))
            _, _, bu, _ = http_request(c["unicode_title_site"].url("/"))
            self.assertIn("Café København — ÆØÅ", bu.decode("utf-8"))

    def test_allocate_ephemeral_port_never_uses_5000_or_7000(self) -> None:
        for _ in range(10):
            port = allocate_ephemeral_port()
            self.assertGreater(port, 0)
            self.assertNotIn(port, FORBIDDEN_PORTS)


class NetworkTrapAndWebhookSelfTest(unittest.TestCase):
    """Verify NetworkTrapProxy and independent Stripe webhook HMAC signer."""

    def test_network_trap_proxy_records_and_blocks_outbound_http(self) -> None:
        with NetworkTrapProxy() as trap:
            self.assertGreater(trap.port, 0)
            self.assertNotIn(trap.port, FORBIDDEN_PORTS)
            trap.assert_no_external_calls()

            # Simulate an outbound call sent through the HTTP_PROXY endpoint
            status, _, body, _ = http_request(
                trap.proxy_url + "/v1/checkout/sessions",
                method="POST",
                body=b"mode=payment",
            )
            self.assertEqual(status, 502)
            self.assertIn("NetworkTrapProxy", body.decode("utf-8"))
            self.assertEqual(len(trap.recorded_requests), 1)
            self.assertEqual(trap.recorded_requests[0][0], "POST")
            with self.assertRaises(AssertionError):
                trap.assert_no_external_calls()

            trap.clear()
            trap.assert_no_external_calls()

            # Verify HEAD, PATCH, and OPTIONS return 502 and are recorded
            for verb in ("HEAD", "PATCH", "OPTIONS"):
                st_v, _, _, _ = http_request(
                    trap.proxy_url + f"/probe/{verb.lower()}",
                    method=verb,
                    body=b"{}" if verb == "PATCH" else None,
                )
                self.assertEqual(st_v, 502, f"Expected 502 for {verb} on NetworkTrapProxy")
            recorded_verbs = [m for m, _ in trap.recorded_requests]
            self.assertEqual(recorded_verbs, ["HEAD", "PATCH", "OPTIONS"])
            trap.clear()
            trap.assert_no_external_calls()

    def test_sign_stripe_webhook_matches_hmac_sha256_spec(self) -> None:
        raw_payload = b'{"id": "evt_selftest", "type": "checkout.session.completed"}'
        secret = "whsec_selftest_secret"
        ts = 1700000123
        header = sign_stripe_webhook(raw_payload, secret, timestamp=ts)
        parts = dict(item.split("=", 1) for item in header.split(","))
        self.assertEqual(parts["t"], str(ts))
        expected = hmac.new(
            secret.encode("utf-8"),
            f"{ts}.".encode("utf-8") + raw_payload,
            hashlib.sha256,
        ).hexdigest()
        self.assertTrue(hmac.compare_digest(parts["v1"], expected))


class ChromeHeadlessSelfTest(unittest.TestCase):
    """Verify Google Chrome headless --dump-dom and live JS fetch() on local fixture."""

    def test_chrome_headless_executes_js_fetch_against_local_fixture(self) -> None:
        html = (
            "<!DOCTYPE html><html lang='en'><head><title>Chrome Smoke</title></head>"
            "<body><div id='status'>loading</div>"
            "<script>"
            "fetch('/api/ping').then(r => r.json()).then(d => {"
            "  document.getElementById('status').textContent = 'ok:' + d.engine;"
            "}).catch(err => {"
            "  document.getElementById('status').textContent = 'err:' + err;"
            "});"
            "</script></body></html>"
        )
        site = make_custom_site(
            {
                "/": _text_spec(200, html),
                "/api/ping": _bytes_spec(
                    200,
                    json.dumps({"engine": "citeready-smoke"}).encode("utf-8"),
                    content_type="application/json",
                ),
            },
            name="chrome_smoke",
        )
        with site:
            dom = run_headless_chrome_dom(site.url("/"), timeout_s=20.0)
            self.assertIn("ok:citeready-smoke", dom)
            paths = [p for _, p in site.request_log]
            self.assertIn("/", paths)
            self.assertIn("/api/ping", paths)


class OpaqueBoxAstSelfTest(unittest.TestCase):
    """Enforce zero citeready/src imports, stdlib-only imports, and no ports 5000/7000."""

    def test_e2e_suite_ast_is_strictly_opaque_box_and_stdlib_only(self) -> None:
        violations = verify_opaque_box_ast(E2E_DIR)
        self.assertEqual(
            violations,
            [],
            "Opaque-box / Python 3.9.6 stdlib AST violations found:\n" + "\n".join(violations),
        )

    def test_optimal_html_has_sufficient_visible_words_and_og_description(self) -> None:
        html = _optimal_html("http://127.0.0.1:8765")
        self.assertIn('property="og:description"', html)
        no_scripts = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.DOTALL | re.IGNORECASE)
        visible_text = re.sub(r"<[^>]+>", " ", no_scripts)
        words = [w for w in visible_text.split() if w.strip()]
        self.assertGreaterEqual(len(words), 260, f"Expected >= 260 visible words, got {len(words)}")

    def test_verify_opaque_box_ast_catches_evasion_patterns(self) -> None:
        bad_pkg = "cite" + "ready"
        bad_port = 5 * 1000
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            sub_dir = tmp_dir / "sub"
            sub_dir.mkdir()
            (sub_dir / "bad.py").write_text(
                "\n".join(
                    [
                        f"from .. import {bad_pkg}",
                        "import importlib",
                        "from pathlib import Path",
                        "import sys",
                        'sys.path.insert(0, str(Path(".") / "src"))',
                        f'mod = importlib.import_module("{bad_pkg}.engine")',
                        f'url = f"http://127.0.0.1:{{{bad_port}}}"',
                        f"port = {bad_port}",
                        'addr = ("127.0.0.1", port)',
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            hits = verify_opaque_box_ast(tmp_dir)
            joined = "\n".join(hits)
            self.assertIn("sub/bad.py", joined)
            self.assertTrue(any("forbidden relative import" in h for h in hits), hits)
            self.assertTrue(any("sys.path.insert" in h for h in hits), hits)
            self.assertTrue(any("dynamic import" in h for h in hits), hits)
            self.assertTrue(any("f-string" in h for h in hits), hits)
            self.assertTrue(any("forbidden port" in h for h in hits), hits)

    def test_wcag_disclaimer_and_find_checks_helpers(self) -> None:
        with self.assertRaises(AssertionError):
            assert_wcag_triage_disclaimer(
                "Save 30 dollars and get 40% off automated marketing, not valid with other offers."
            )
        assert_wcag_triage_disclaimer(
            "Automated WCAG triage covers ~30-40% of criteria and is not legal certification."
        )
        sample_audit = {
            "checks": [
                {
                    "id": "geo_ai_robots",
                    "pillar": "geo",
                    "title": "AI Bot Access Policy",
                    "evidence": "PerplexityBot disallowed in robots.txt",
                    "recommendation": "Allow AI bots.",
                },
                {
                    "id": "geo_ssr_extractability",
                    "pillar": "geo",
                    "title": "SSR Content Extractability",
                    "evidence": "300 visible words in raw HTML",
                    "recommendation": "Keep content accessible to AI bots without JS.",
                },
            ]
        }
        default_matches = find_checks(sample_audit, pillar="geo", keywords=("bot",))
        self.assertEqual([c["id"] for c in default_matches], ["geo_ai_robots"])
        rec_matches = find_checks(sample_audit, pillar="geo", keywords=("bot",), search_recommendation=True)
        self.assertEqual([c["id"] for c in rec_matches], ["geo_ai_robots", "geo_ssr_extractability"])


if __name__ == "__main__":
    unittest.main()
