"""Tier 2 Opaque-Box E2E Tests: Boundary, Negative, SSRF, WAF, Tamper & Isolation Cases.

Strictly Python 3.9.6 stdlib only. Zero imports of citeready internals.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import sqlite3
import tempfile
import time
import unittest

from e2e_tests.fixtures import (
    CiteReadyServer,
    DEFAULT_WEBHOOK_SECRET,
    FixtureSite,
    NetworkTrapProxy,
    PROJECT_ROOT,
    _optimal_html,
    _optimal_llms,
    _optimal_robots,
    _optimal_sitemap,
    _security_headers,
    _text_spec,
    allocate_ephemeral_port,
    assert_wcag_triage_disclaimer,
    find_checks,
    http_json,
    http_request,
    make_custom_site,
    run_cli,
    sign_stripe_webhook,
)


# ===========================================================================
# Feature 1 Boundaries: Fetcher SSRF, Malformed URLs, WAF, SPA, Caps, Loops
# ===========================================================================

class TestTier2Feature01FetcherBoundaries(unittest.TestCase):
    def test_f1_t2_disallowed_url_schemes_rejected(self) -> None:
        with CiteReadyServer() as srv:
            for bad_url in ("ftp://example.com/", "file:///etc/passwd", "javascript:alert(1)"):
                for ep in ("/api/preview-scan", "/api/audits"):
                    st, _, data = http_json(srv.url(ep), method="POST", payload={"url": bad_url})
                    self.assertIn(st, (400, 403, 422), f"{ep} {bad_url} returned {st}: {data}")
                    self.assertIn("error", data)

    def test_f1_t2_malformed_urls_and_userinfo_rejected(self) -> None:
        with CiteReadyServer() as srv:
            for bad_url in ("", "   ", "http://user:pass@example.com/", "http://example.com:99999/", "http://bad\nhost/"):
                st, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": bad_url})
                self.assertIn(st, (400, 403, 422), f"{bad_url!r} returned {st}")
                self.assertIn("error", data)

    def test_f1_t2_ssrf_private_network_blocked_by_default_api(self) -> None:
        with FixtureSite("optimal_site") as site, CiteReadyServer(allow_private_networks=False) as srv:
            targets = (
                site.url("/"),
                f"http://localhost:{site.port}/",
                "http://10.0.0.1/",
                "http://169.254.169.254/latest/meta-data/",
                "http://[::1]/",
                "http://[::ffff:127.0.0.1]/",
            )
            for target in targets:
                for ep in ("/api/preview-scan", "/api/audits"):
                    st, _, data = http_json(srv.url(ep), method="POST", payload={"url": target})
                    self.assertIn(st, (400, 403, 422), f"SSRF not blocked for {target} on {ep}: {st}")
                    self.assertIn("error", data)
            self.assertEqual(site.request_log, [], "Blocked SSRF site should receive zero hits")

    def test_f1_t2_ssrf_private_network_blocked_by_default_cli(self) -> None:
        with FixtureSite("optimal_site") as site, tempfile.TemporaryDirectory() as tmp:
            proc = run_cli(
                ["scan", site.url("/")],
                db_path=str(Path(tmp) / "ssrf_cli.db"),
                env_overrides={"ALLOW_PRIVATE_NETWORKS": "0"},
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual(site.request_log, [])

    def test_f1_t2_redirect_hop_to_file_scheme_rejected(self) -> None:
        with FixtureSite("redirect_site") as site, CiteReadyServer() as srv:
            st, _, data = http_json(
                srv.url("/api/audits"),
                method="POST",
                payload={"url": site.url("/redir-file")},
            )
            self.assertNotEqual(st, 500)
            if st == 201:
                self.assertNotEqual(data.get("http_status"), 200)
            else:
                self.assertIn(st, (400, 403, 422, 502))

    def test_f1_t2_waf_403_429_503_handled_without_500(self) -> None:
        with (
            FixtureSite("waf_403_site") as s403,
            FixtureSite("waf_429_site") as s429,
            FixtureSite("waf_503_site") as s503,
            CiteReadyServer() as srv,
        ):
            for site, code in ((s403, 403), (s429, 429), (s503, 503)):
                st, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
                self.assertNotEqual(st, 500)
                if st == 201:
                    self.assertEqual(data["http_status"], code)
                    combined = json.dumps(data).lower()
                    self.assertTrue(any(w in combined for w in ("waf", "blocked", "rate", "challenge", str(code))))
                else:
                    self.assertIn(st, (422, 502))

    def test_f1_t2_empty_js_spa_shell_flagged(self) -> None:
        with FixtureSite("spa_empty_site") as site, CiteReadyServer() as srv:
            st, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(st, 201)
            self.assertLess(data["overall_score"], 70)
            geo_ssr = find_checks(data, pillar="geo", keywords=("ssr", "extract", "render", "spa", "content"))
            self.assertTrue(any(c["status"] in ("warn", "fail") for c in geo_ssr))

    def test_f1_t2_oversized_response_capped(self) -> None:
        huge_body = "<!DOCTYPE html><html lang='en'><head><title>Huge</title></head><body><h1>Big</h1>" + ("<p>word</p>" * 12000) + "</body></html>"
        big_site = make_custom_site({"/": _text_spec(200, huge_body)}, name="oversized")
        with big_site, CiteReadyServer(env_overrides={"CITEREADY_MAX_RESPONSE_BYTES": "4096"}) as srv:
            st, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": big_site.url("/")})
            self.assertNotEqual(st, 500)
            self.assertIn(st, (201, 413, 422))

    def test_f1_t2_slow_response_timeout_bounded(self) -> None:
        with FixtureSite("slow_site") as site, CiteReadyServer(env_overrides={"CITEREADY_SCAN_TIMEOUT_S": "0.5"}) as srv:
            t0 = time.monotonic()
            st, _, data = http_json(
                srv.url("/api/audits"),
                method="POST",
                payload={"url": site.url("/slow-2500ms")},
                timeout=10.0,
            )
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 2.4)
            self.assertNotEqual(st, 500)
            self.assertIsInstance(data, dict)

    def test_f1_t2_redirect_loop_and_max_hops_bounded(self) -> None:
        with FixtureSite("redirect_site") as site, CiteReadyServer() as srv:
            for path in ("/loop-a", "/hop/0"):
                st, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url(path)})
                self.assertNotEqual(st, 500)
                if st == 201:
                    self.assertNotEqual(data.get("http_status"), 200)
                else:
                    self.assertIn(st, (400, 422, 502))


# ===========================================================================
# Feature 2 Boundaries: GEO / AEO Analyzer
# ===========================================================================

class TestTier2Feature02GeoBoundaries(unittest.TestCase):
    def test_f2_t2_soft_404_llms_txt_does_not_pass(self) -> None:
        def resolve_soft404(path: str, base_url: str):
            clean = path.split("?", 1)[0] or "/"
            if clean == "/robots.txt":
                return _text_spec(200, _optimal_robots(base_url), "text/plain; charset=utf-8")
            if clean == "/llms.txt":
                return _text_spec(200, "<!DOCTYPE html><html><body>404 Not Found</body></html>", "text/html; charset=utf-8")
            if clean == "/":
                return _text_spec(200, _optimal_html(base_url), headers=_security_headers())
            return _text_spec(404, "Not Found", "text/plain; charset=utf-8")

        site = make_custom_site(resolver=resolve_soft404, name="soft_404_llms")
        with site, CiteReadyServer() as srv:
            st, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(st, 201)
            llms_checks = find_checks(data, pillar="geo", keywords=("llms",))
            self.assertTrue(llms_checks)
            self.assertTrue(all(c["status"] != "pass" for c in llms_checks))

    def test_f2_t2_malformed_json_ld_handled_gracefully(self) -> None:
        html = (
            "<!DOCTYPE html><html lang='en'><head><title>Bad JSONLD</title>"
            "<script type='application/ld+json'>{invalid json: true,}</script>"
            "</head><body><h1>Bad JSON-LD</h1></body></html>"
        )
        site = make_custom_site({"/": _text_spec(200, html)}, name="bad_jsonld")
        with site, CiteReadyServer() as srv:
            st, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(st, 201)
            ld_checks = find_checks(data, pillar="geo", keywords=("json-ld", "schema", "structured"))
            self.assertTrue(any(c["status"] in ("warn", "fail") for c in ld_checks))

    def test_f2_t2_spa_shell_fails_ssr_even_with_robots_and_llms(self) -> None:
        def resolve_spa_llms(path: str, base_url: str):
            clean = path.split("?", 1)[0] or "/"
            if clean == "/robots.txt":
                return _text_spec(200, _optimal_robots(base_url), "text/plain; charset=utf-8")
            if clean == "/llms.txt":
                return _text_spec(200, _optimal_llms(base_url), "text/markdown; charset=utf-8")
            if clean == "/":
                return _text_spec(200, "<!DOCTYPE html><html lang='en'><head><title>SPA</title></head><body><div id='root'></div><script src='/app.js'></script></body></html>")
            return _text_spec(404, "Not Found", "text/plain; charset=utf-8")

        site = make_custom_site(resolver=resolve_spa_llms, name="spa_with_llms")
        with site, CiteReadyServer() as srv:
            st, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(st, 201)
            ssr_checks = find_checks(data, pillar="geo", keywords=("ssr", "extract", "content", "spa"))
            self.assertTrue(any(c["status"] == "fail" for c in ssr_checks))

    def test_f2_t2_missing_and_500_robots_txt_handled_without_crash(self) -> None:
        s404 = make_custom_site(
            resolver=lambda path, base_url: (
                _text_spec(200, _optimal_html(base_url))
                if (path.split("?", 1)[0] or "/") == "/"
                else _text_spec(404, "Not Found", "text/plain; charset=utf-8")
            ),
            name="robots_404",
        )
        s500 = make_custom_site(
            resolver=lambda path, base_url: (
                _text_spec(500, "Server Error", "text/plain; charset=utf-8")
                if (path.split("?", 1)[0] or "/") == "/robots.txt"
                else (
                    _text_spec(200, _optimal_html(base_url))
                    if (path.split("?", 1)[0] or "/") == "/"
                    else _text_spec(404, "Not Found", "text/plain; charset=utf-8")
                )
            ),
            name="robots_500",
        )
        with s404, s500, CiteReadyServer() as srv:
            for site in (s404, s500):
                st, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
                self.assertEqual(st, 201)
                self.assertIn("geo", data["pillar_scores"])

    def test_f2_t2_geo_35_percent_pillar_weight_invariance(self) -> None:
        def resolve_bad_geo(path: str, base_url: str):
            clean = path.split("?", 1)[0] or "/"
            if clean == "/robots.txt":
                return _text_spec(200, "User-agent: *\nDisallow: /\n", "text/plain; charset=utf-8")
            if clean == "/sitemap.xml":
                return _text_spec(200, _optimal_sitemap(base_url), "application/xml; charset=utf-8")
            if clean in ("/", "/services", "/faq", "/pricing"):
                no_ld_html = re.sub(
                    r"<script[^>]*application/ld\+json[^>]*>.*?</script>",
                    "",
                    _optimal_html(base_url),
                    flags=re.DOTALL | re.IGNORECASE,
                )
                return _text_spec(200, no_ld_html, headers=_security_headers())
            return _text_spec(404, "Not Found", "text/plain; charset=utf-8")

        with FixtureSite("optimal_site") as good_geo:
            bad_geo = make_custom_site(resolver=resolve_bad_geo, name="bad_geo_only")
            with bad_geo, CiteReadyServer() as srv:
                _, _, r1 = http_json(srv.url("/api/audits"), method="POST", payload={"url": good_geo.url("/")})
                _, _, r2 = http_json(srv.url("/api/audits"), method="POST", payload={"url": bad_geo.url("/")})
                self.assertEqual(r1["pillar_scores"]["seo"], r2["pillar_scores"]["seo"])
                self.assertEqual(r1["pillar_scores"]["conversion"], r2["pillar_scores"]["conversion"])
                self.assertEqual(r1["pillar_scores"]["wcag"], r2["pillar_scores"]["wcag"])
                geo_diff = r1["pillar_scores"]["geo"] - r2["pillar_scores"]["geo"]
                overall_diff = r1["overall_score"] - r2["overall_score"]
                self.assertGreater(geo_diff, 30)
                self.assertAlmostEqual(overall_diff, round(0.35 * geo_diff), delta=2)


# ===========================================================================
# Feature 3 Boundaries: Technical SEO & Crawl
# ===========================================================================

class TestTier2Feature03SeoBoundaries(unittest.TestCase):
    def test_f3_t2_meta_robots_noindex_fails_and_listed_in_defects(self) -> None:
        with FixtureSite("noindex_site") as site, CiteReadyServer() as srv:
            st, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(st, 201)
            idx_checks = find_checks(data, pillar="seo", keywords=("noindex", "index"))
            self.assertTrue(any(c["status"] == "fail" for c in idx_checks))
            self.assertIn("noindex", " ".join(data["top_defects"]).lower())

    def test_f3_t2_x_robots_tag_noindex_header_fails(self) -> None:
        with FixtureSite("noindex_site") as site, CiteReadyServer() as srv:
            st, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/x-robots")})
            self.assertEqual(st, 201)
            idx_checks = find_checks(data, pillar="seo", keywords=("noindex", "index"))
            self.assertTrue(any(c["status"] == "fail" for c in idx_checks))

    def test_f3_t2_corrupt_or_html_sitemap_handled_gracefully(self) -> None:
        site = make_custom_site(
            resolver=lambda path, base_url: (
                _text_spec(200, "<urlset><url><loc>broken", "application/xml; charset=utf-8")
                if (path.split("?", 1)[0] or "/") == "/sitemap.xml"
                else (
                    _text_spec(200, _optimal_html(base_url))
                    if (path.split("?", 1)[0] or "/") == "/"
                    else _text_spec(404, "Not Found", "text/plain; charset=utf-8")
                )
            ),
            name="corrupt_sitemap",
        )
        with site, CiteReadyServer() as srv:
            st, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(st, 201)
            sm_checks = find_checks(data, pillar="seo", keywords=("sitemap",))
            self.assertTrue(any(c["status"] in ("warn", "fail") for c in sm_checks))

    def test_f3_t2_relative_canonical_resolves_as_matching(self) -> None:
        html = (
            "<!DOCTYPE html><html lang='en'><head>"
            "<title>About ApexCloud Analytics Platform</title>"
            "<meta name='description' content='Learn about ApexCloud Analytics and our mission.'>"
            "<link rel='canonical' href='/about'>"
            "</head><body><h1>About Us</h1></body></html>"
        )
        site = make_custom_site({"/about": _text_spec(200, html)}, name="rel_canon")
        with site, CiteReadyServer() as srv:
            st, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/about")})
            self.assertEqual(st, 201)
            canon = find_checks(data, pillar="seo", keywords=("canonical",))
            self.assertTrue(any(c["status"] == "pass" for c in canon))

    def test_f3_t2_non_navigable_links_only_warns_or_fails(self) -> None:
        html = (
            "<!DOCTYPE html><html lang='en'><head><title>Hash Links Only Site</title></head>"
            "<body><h1>Links</h1><a href='#'>Top</a><a href='javascript:void(0)'>Click</a></body></html>"
        )
        site = make_custom_site({"/": _text_spec(200, html)}, name="non_nav_links")
        with site, CiteReadyServer() as srv:
            st, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(st, 201)
            link_checks = find_checks(data, pillar="seo", keywords=("link", "internal"))
            self.assertTrue(any(c["status"] in ("warn", "fail") for c in link_checks))


# ===========================================================================
# Feature 4 Boundaries: Conversion, Trust & Ad-Spend Signals
# ===========================================================================

class TestTier2Feature04ConversionBoundaries(unittest.TestCase):
    def test_f4_t2_plain_http_does_not_pass_https_check(self) -> None:
        with FixtureSite("optimal_site") as site, CiteReadyServer() as srv:
            st, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(st, 201)
            https_checks = find_checks(data, pillar="conversion", keywords=("https", "tls", "ssl"))
            self.assertTrue(https_checks, "Expected conversion HTTPS/TLS check in audit checks")
            self.assertTrue(any(c["status"] != "pass" for c in https_checks))

    def test_f4_t2_empty_form_not_valid_lead_capture(self) -> None:
        html = "<!DOCTYPE html><html lang='en'><head><title>Empty Form</title></head><body><h1>Test</h1><form></form></body></html>"
        site = make_custom_site({"/": _text_spec(200, html)}, name="empty_form")
        with site, CiteReadyServer() as srv:
            st, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(st, 201)
            cta = find_checks(data, pillar="conversion", keywords=("cta", "form", "lead"))
            self.assertTrue(any(c["status"] in ("warn", "fail") for c in cta))

    def test_f4_t2_partial_security_headers_warns_rather_than_full_pass(self) -> None:
        site = make_custom_site(
            resolver=lambda path, base_url: (
                _text_spec(200, _optimal_html(base_url), headers={"X-Frame-Options": "SAMEORIGIN"})
                if (path.split("?", 1)[0] or "/") == "/"
                else _text_spec(404, "Not Found", "text/plain; charset=utf-8")
            ),
            name="partial_sec",
        )
        with site, CiteReadyServer() as srv:
            st, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(st, 201)
            sec = find_checks(data, pillar="conversion", keywords=("header", "security", "hsts", "csp"))
            self.assertTrue(any(c["status"] in ("warn", "fail") for c in sec))

    def test_f4_t2_legacy_ua_or_plain_text_not_falsely_detected_as_ga4(self) -> None:
        html = (
            "<!DOCTYPE html><html lang='en'><head><title>Legacy UA</title></head>"
            "<body><h1>Aerospace</h1><p>Experience 5 G-force acceleration. Legacy UA-12345-1 note.</p></body></html>"
        )
        site = make_custom_site({"/": _text_spec(200, html)}, name="legacy_ua")
        with site, CiteReadyServer() as srv:
            st, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(st, 201)
            pix = find_checks(data, pillar="conversion", keywords=("pixel", "analytics", "ga4", "tracking"))
            self.assertTrue(any(c["status"] in ("warn", "fail") for c in pix))

    def test_f4_t2_plain_text_phone_without_tel_link_flags_missing_tel(self) -> None:
        html = (
            "<!DOCTYPE html><html lang='en'><head><title>Plain Phone</title></head>"
            "<body><h1>Call Us</h1><p>Reach us at 555-019-9999 today.</p></body></html>"
        )
        site = make_custom_site({"/": _text_spec(200, html)}, name="plain_phone")
        with site, CiteReadyServer() as srv:
            st, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(st, 201)
            contact = find_checks(data, pillar="conversion", keywords=("tel", "contact", "phone", "mailto"))
            self.assertTrue(any(c["status"] in ("warn", "fail") for c in contact))


# ===========================================================================
# Feature 5 Boundaries: WCAG 2.1 Level A/AA Triage
# ===========================================================================

class TestTier2Feature05WcagBoundaries(unittest.TestCase):
    def test_f5_t2_zoom_lock_viewport_fails(self) -> None:
        with FixtureSite("wcag_broken_site") as site, CiteReadyServer() as srv:
            st, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(st, 201)
            zoom = find_checks(data, pillar="wcag", keywords=("zoom", "scalable", "viewport"))
            self.assertTrue(any(c["status"] == "fail" for c in zoom))

    def test_f5_t2_heading_level_skips_flagged(self) -> None:
        html = (
            "<!DOCTYPE html><html lang='en'><head><title>Skip Headings</title></head>"
            "<body><main><h1>One</h1><h3>Three</h3><h5>Five</h5></main></body></html>"
        )
        site = make_custom_site({"/": _text_spec(200, html)}, name="skip_h")
        with site, CiteReadyServer() as srv:
            st, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(st, 201)
            hc = find_checks(data, pillar="wcag", keywords=("heading", "hierarchy", "skip"))
            self.assertTrue(any(c["status"] in ("warn", "fail") for c in hc))

    def test_f5_t2_icon_only_empty_link_detected(self) -> None:
        html = (
            "<!DOCTYPE html><html lang='en'><head><title>Icon Link</title></head>"
            "<body><main><h1>Menu</h1><a href='/menu'><svg></svg></a></main></body></html>"
        )
        site = make_custom_site({"/": _text_spec(200, html)}, name="icon_link")
        with site, CiteReadyServer() as srv:
            st, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(st, 201)
            ec = find_checks(data, pillar="wcag", keywords=("empty", "link", "button", "interactive"))
            self.assertTrue(any(c["status"] in ("warn", "fail") for c in ec))

    def test_f5_t2_hidden_and_submit_inputs_do_not_false_fail_labels(self) -> None:
        html = (
            "<!DOCTYPE html><html lang='en'><head><title>Hidden & Submit</title></head>"
            "<body><main><h1>Contact</h1>"
            "<form><input type='hidden' name='csrf' value='1'><input type='submit' value='Go'></form>"
            "</main></body></html>"
        )
        site = make_custom_site({"/": _text_spec(200, html)}, name="hidden_submit")
        with site, CiteReadyServer() as srv:
            st, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(st, 201)
            lbl = find_checks(data, pillar="wcag", keywords=("label", "form"))
            self.assertTrue(all(c["status"] == "pass" for c in lbl), f"False positive label failure: {lbl}")

    def test_f5_t2_disclaimer_always_present_on_passing_site(self) -> None:
        with FixtureSite("optimal_site") as site, CiteReadyServer() as srv:
            _, _, audit = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            assert_wcag_triage_disclaimer(audit["disclaimer"])
            _, _, html_raw, _ = http_request(srv.url(f"/api/audits/{audit['audit_id']}/report.html"))
            _, _, md_raw, _ = http_request(srv.url(f"/api/audits/{audit['audit_id']}/report.md"))
            assert_wcag_triage_disclaimer(html_raw.decode("utf-8"))
            assert_wcag_triage_disclaimer(md_raw.decode("utf-8"))


# ===========================================================================
# Feature 6 Boundaries: Fix-Pack Safety & Entitlement Gating
# ===========================================================================

class TestTier2Feature06FixPackBoundaries(unittest.TestCase):
    def test_f6_t2_xss_script_breakout_escaped_in_json_ld_html(self) -> None:
        with FixtureSite("xss_title_site") as site, CiteReadyServer() as srv:
            st, _, audit = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(st, 201)
            snippet = audit["fix_pack"]["json_ld_html"]
            self.assertEqual(snippet.lower().count("</script>"), 1)
            inner = re.sub(r"^\s*<script[^>]*>|</script>\s*$", "", snippet, flags=re.IGNORECASE | re.DOTALL)
            parsed = json.loads(inner)
            self.assertIsInstance(parsed, dict)

    def test_f6_t2_unicode_preserved_across_fixpack_and_zip(self) -> None:
        with FixtureSite("unicode_title_site") as site, CiteReadyServer() as srv:
            st, _, audit = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(st, 201)
            self.assertIn("Café København", audit["fix_pack"]["llms_txt"])
            self.assertIn("Café København", json.dumps(audit["fix_pack"]["json_ld"], ensure_ascii=False))

    def test_f6_t2_cross_request_isolation_no_data_leak(self) -> None:
        s1 = make_custom_site({"/": _text_spec(200, "<!DOCTYPE html><html lang='en'><head><title>Alpha Roofing LLC</title></head><body><h1>Alpha Roofing LLC</h1></body></html>")}, name="alpha")
        s2 = make_custom_site({"/": _text_spec(200, "<!DOCTYPE html><html lang='en'><head><title>Beta Orthodontics</title></head><body><h1>Beta Orthodontics</h1></body></html>")}, name="beta")
        with s1, s2, CiteReadyServer() as srv:
            _, _, a1 = http_json(srv.url("/api/audits"), method="POST", payload={"url": s1.url("/")})
            _, _, a2 = http_json(srv.url("/api/audits"), method="POST", payload={"url": s2.url("/")})
            self.assertIn("Alpha Roofing", a1["fix_pack"]["llms_txt"])
            self.assertNotIn("Alpha Roofing", json.dumps(a2["fix_pack"]))
            self.assertIn("Beta Orthodontics", a2["fix_pack"]["llms_txt"])

    def test_f6_t2_entitlement_gating_on_fixpack_zip(self) -> None:
        with FixtureSite("optimal_site") as site, CiteReadyServer(require_entitlement=True) as srv:
            _, _, audit = http_json(
                srv.url("/api/audits"),
                method="POST",
                payload={"url": site.url("/"), "email": "gated@buyer.test"},
            )
            st_locked, _, _, _ = http_request(
                srv.url(f"/api/audits/{audit['audit_id']}/fixpack.zip?email=gated@buyer.test")
            )
            self.assertIn(st_locked, (402, 403))

            _, _, sess = http_json(
                srv.url("/api/checkout/sessions"),
                method="POST",
                payload={"plan_id": "audit_standard", "email": "gated@buyer.test"},
            )
            http_json(
                srv.url("/api/checkout/simulate-complete"),
                method="POST",
                payload={"session_id": sess["session_id"]},
            )
            st_unlocked, _, raw_zip, _ = http_request(
                srv.url(f"/api/audits/{audit['audit_id']}/fixpack.zip?email=gated@buyer.test")
            )
            self.assertEqual(st_unlocked, 200)
            self.assertGreater(len(raw_zip), 50)


# ===========================================================================
# Feature 7 Boundaries: SQLite Persistence & Input Validation
# ===========================================================================

class TestTier2Feature07SqliteBoundaries(unittest.TestCase):
    def test_f7_t2_missing_audit_returns_404(self) -> None:
        with CiteReadyServer() as srv:
            st, _, data = http_json(srv.url("/api/audits/does-not-exist-123"))
            self.assertEqual(st, 404)
            self.assertIn("error", data)

    def test_f7_t2_unentitled_email_returns_inactive(self) -> None:
        with CiteReadyServer() as srv:
            st, _, data = http_json(srv.url("/api/entitlements?email=nobody@example.test"))
            self.assertEqual(st, 200)
            self.assertFalse(bool(data.get("active", False)))
            self.assertEqual(data.get("entitlements", []), [])

    def test_f7_t2_idempotent_migrations_across_3_restarts(self) -> None:
        with FixtureSite("optimal_site") as site, tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "idempotent_mig.db")
            with CiteReadyServer(db_path=db_path) as s1:
                _, _, created = http_json(srv_url := s1.url("/api/audits"), method="POST", payload={"url": site.url("/")})
                audit_id = created["audit_id"]
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            mig_count_1 = conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]
            conn.close()

            for _ in range(2):
                with CiteReadyServer(db_path=db_path) as s_re:
                    st, _, fetched = http_json(s_re.url(f"/api/audits/{audit_id}"))
                    self.assertEqual(st, 200)
                    self.assertEqual(fetched["audit_id"], audit_id)

            conn2 = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            mig_count_2 = conn2.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]
            conn2.close()
            self.assertEqual(mig_count_1, mig_count_2)

    def test_f7_t2_malformed_json_on_write_endpoints_returns_400(self) -> None:
        with CiteReadyServer() as srv:
            for method, ep in (
                ("POST", "/api/audits"),
                ("POST", "/api/widget/lead"),
                ("PUT", "/api/brand-profile"),
            ):
                st, _, data = http_json(srv.url(ep), method=method, raw_body=b"{bad json")
                self.assertEqual(st, 400, f"{method} {ep} expected 400, got {st}: {data}")


# ===========================================================================
# Feature 8 Boundaries: Stripe Checkout & Portal Validation + Safety Gate
# ===========================================================================

class TestTier2Feature08StripeBoundaries(unittest.TestCase):
    def test_f8_t2_simulate_complete_blocked_403_when_live_key_set(self) -> None:
        with NetworkTrapProxy() as trap:
            with CiteReadyServer(
                env_overrides={**trap.env_overlay(), "STRIPE_SECRET_KEY": "sk_test_dummy_safety"}
            ) as srv:
                st, _, data = http_json(
                    srv.url("/api/checkout/simulate-complete"),
                    method="POST",
                    payload={"session_id": "cs_test_123"},
                )
                self.assertEqual(st, 403)
                self.assertIn("error", data)
            trap.assert_no_external_calls()

    def test_f8_t2_invalid_plan_id_returns_400(self) -> None:
        with CiteReadyServer() as srv:
            st, _, data = http_json(
                srv.url("/api/checkout/sessions"),
                method="POST",
                payload={"plan_id": "free_forever", "email": "buyer@test.dev"},
            )
            self.assertEqual(st, 400)
            self.assertIn("error", data)

    def test_f8_t2_invalid_or_missing_email_returns_400(self) -> None:
        with CiteReadyServer() as srv:
            for payload in (
                {"plan_id": "audit_standard", "email": "not-an-email"},
                {"plan_id": "audit_standard"},
            ):
                st, _, _ = http_json(srv.url("/api/checkout/sessions"), method="POST", payload=payload)
                self.assertEqual(st, 400)

    def test_f8_t2_unknown_session_id_on_simulate_complete(self) -> None:
        with CiteReadyServer() as srv:
            st, _, data = http_json(
                srv.url("/api/checkout/simulate-complete"),
                method="POST",
                payload={"session_id": "cs_nonexistent"},
            )
            self.assertIn(st, (400, 404))
            self.assertIn("error", data)

    def test_f8_t2_missing_customer_id_on_billing_portal(self) -> None:
        with CiteReadyServer() as srv:
            st, _, data = http_json(srv.url("/api/billing/portal"), method="POST", payload={})
            self.assertEqual(st, 400)
            self.assertIn("error", data)


# ===========================================================================
# Feature 9 Boundaries: Webhook Replay, Tamper, Malformed Header & Idempotency
# ===========================================================================

class TestTier2Feature09WebhookBoundaries(unittest.TestCase):
    def _sample_event(self, event_id: str = "evt_bnd_1", email: str = "bnd@test.dev") -> bytes:
        return json.dumps(
            {
                "id": event_id,
                "type": "checkout.session.completed",
                "data": {
                    "object": {
                        "id": f"cs_{event_id}",
                        "mode": "payment",
                        "payment_status": "paid",
                        "customer_email": email,
                        "metadata": {"plan_id": "audit_standard"},
                    }
                },
            }
        ).encode("utf-8")

    def test_f9_t2_expired_timestamp_rejected_and_no_entitlement(self) -> None:
        raw = self._sample_event("evt_expired", "expired@test.dev")
        sig = sign_stripe_webhook(raw, DEFAULT_WEBHOOK_SECRET, timestamp=int(time.time()) - 301)
        with CiteReadyServer() as srv:
            st, _, _ = http_json(
                srv.url("/api/webhooks/stripe"),
                method="POST",
                raw_body=raw,
                headers={"Stripe-Signature": sig},
            )
            self.assertEqual(st, 400)
            _, _, ent = http_json(srv.url("/api/entitlements?email=expired@test.dev"))
            self.assertEqual(ent.get("entitlements", []), [])

    def test_f9_t2_future_timestamp_rejected(self) -> None:
        raw = self._sample_event("evt_future", "future@test.dev")
        sig = sign_stripe_webhook(raw, DEFAULT_WEBHOOK_SECRET, timestamp=int(time.time()) + 301)
        with CiteReadyServer() as srv:
            st, _, _ = http_json(
                srv.url("/api/webhooks/stripe"),
                method="POST",
                raw_body=raw,
                headers={"Stripe-Signature": sig},
            )
            self.assertEqual(st, 400)

    def test_f9_t2_tampered_signature_and_mutated_body_rejected(self) -> None:
        raw = self._sample_event("evt_tamper", "tamper@test.dev")
        sig = sign_stripe_webhook(raw, DEFAULT_WEBHOOK_SECRET)
        bad_sig = sig[:-1] + ("a" if sig[-1] != "a" else "b")
        with CiteReadyServer() as srv:
            st1, _, _ = http_json(
                srv.url("/api/webhooks/stripe"),
                method="POST",
                raw_body=raw,
                headers={"Stripe-Signature": bad_sig},
            )
            st2, _, _ = http_json(
                srv.url("/api/webhooks/stripe"),
                method="POST",
                raw_body=raw + b" ",
                headers={"Stripe-Signature": sig},
            )
            self.assertEqual(st1, 400)
            self.assertEqual(st2, 400)

    def test_f9_t2_missing_or_malformed_signature_header_rejected(self) -> None:
        raw = self._sample_event("evt_hdr", "hdr@test.dev")
        with CiteReadyServer() as srv:
            for hdrs in ({}, {"Stripe-Signature": "t=notanint,v1=abcd"}, {"Stripe-Signature": "t=12345"}):
                st, _, _ = http_json(srv.url("/api/webhooks/stripe"), method="POST", raw_body=raw, headers=hdrs)
                self.assertEqual(st, 400)

    def test_f9_t2_malformed_json_with_valid_hmac_returns_400(self) -> None:
        raw = b"{not valid json"
        sig = sign_stripe_webhook(raw, DEFAULT_WEBHOOK_SECRET)
        with CiteReadyServer() as srv:
            st, _, _ = http_json(
                srv.url("/api/webhooks/stripe"),
                method="POST",
                raw_body=raw,
                headers={"Stripe-Signature": sig},
            )
            self.assertEqual(st, 400)

    def test_f9_t2_duplicate_event_id_idempotent_single_db_row(self) -> None:
        raw = self._sample_event("evt_dup_001", "dup@test.dev")
        sig = sign_stripe_webhook(raw, DEFAULT_WEBHOOK_SECRET)
        with CiteReadyServer() as srv:
            st1, _, _ = http_json(srv.url("/api/webhooks/stripe"), method="POST", raw_body=raw, headers={"Stripe-Signature": sig})
            st2, _, d2 = http_json(srv.url("/api/webhooks/stripe"), method="POST", raw_body=raw, headers={"Stripe-Signature": sig})
            self.assertEqual(st1, 200)
            self.assertEqual(st2, 200)
            self.assertTrue(d2.get("received"))
            conn = sqlite3.connect(f"file:{srv.db_path}?mode=ro", uri=True)
            try:
                ev_cnt = conn.execute("SELECT COUNT(*) FROM webhook_events WHERE event_id='evt_dup_001'").fetchone()[0]
                ent_cnt = conn.execute("SELECT COUNT(*) FROM entitlements WHERE customer_email='dup@test.dev'").fetchone()[0]
                self.assertEqual(ev_cnt, 1)
                self.assertEqual(ent_cnt, 1)
            finally:
                conn.close()


# ===========================================================================
# Feature 10 Boundaries: Gemini Fallback & Edge Narratives
# ===========================================================================

class TestTier2Feature10SynthesizerBoundaries(unittest.TestCase):
    def test_f10_t2_graceful_fallback_on_unreachable_gemini_key(self) -> None:
        with NetworkTrapProxy() as trap, FixtureSite("optimal_site") as site:
            env = {**trap.env_overlay(), "GEMINI_API_KEY": "AIzaInvalidKeyForFallbackTest"}
            with CiteReadyServer(env_overrides=env) as srv:
                st, _, audit = http_json(
                    srv.url("/api/audits"),
                    method="POST",
                    payload={"url": site.url("/")},
                )
                self.assertEqual(st, 201)
                self.assertEqual(audit["summary_mode"], "deterministic")
                self.assertTrue(audit["executive_summary"].strip())

    def test_f10_t2_zero_defect_and_max_defect_summaries_non_empty(self) -> None:
        bare = make_custom_site({"/": _text_spec(200, "<html><body></body></html>")}, name="bare_max_def")
        with FixtureSite("optimal_site") as opt, bare, CiteReadyServer() as srv:
            st1, _, a1 = http_json(srv.url("/api/audits"), method="POST", payload={"url": opt.url("/")})
            st2, _, a2 = http_json(srv.url("/api/audits"), method="POST", payload={"url": bare.url("/")})
            self.assertEqual(st1, 201)
            self.assertEqual(st2, 201)
            self.assertGreater(len(a1["executive_summary"].strip()), 20)
            self.assertGreater(len(a2["executive_summary"].strip()), 20)

    def test_f10_t2_special_chars_and_unicode_in_title_do_not_break_reports(self) -> None:
        html = (
            "<!DOCTYPE html><html lang='en'><head>"
            '<title>Acme &amp; Sons — "Best" &lt;Café&gt;</title>'
            "</head><body><h1>Acme &amp; Sons</h1></body></html>"
        )
        site = make_custom_site({"/": _text_spec(200, html)}, name="special_title")
        with site, CiteReadyServer() as srv:
            st, _, audit = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(st, 201)
            st_h, _, raw_h, _ = http_request(srv.url(f"/api/audits/{audit['audit_id']}/report.html"))
            self.assertEqual(st_h, 200)
            self.assertIn("Acme", raw_h.decode("utf-8"))


# ===========================================================================
# Features 11-14 Boundaries: Reports, Landing/Preview, Dashboard, Widget
# ===========================================================================

class TestTier2Features11To14WebBoundaries(unittest.TestCase):
    def test_f11_t2_missing_audit_reports_return_404(self) -> None:
        with CiteReadyServer() as srv:
            for suffix in ("report.html", "report.md", "fixpack.zip"):
                st, _, _, _ = http_request(srv.url(f"/api/audits/does-not-exist/{suffix}"))
                self.assertEqual(st, 404)

    def test_f11_t2_brand_profile_xss_escaped_in_html_report(self) -> None:
        with FixtureSite("optimal_site") as site, CiteReadyServer() as srv:
            http_json(
                srv.url("/api/brand-profile"),
                method="PUT",
                payload={
                    "agency_name": "<script>alert('xss')</script>",
                    "cta_text": "<img src=x onerror=alert(1)>",
                    "cta_url": "javascript:alert(1)",
                },
            )
            _, _, audit = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            st, _, raw_html, _ = http_request(srv.url(f"/api/audits/{audit['audit_id']}/report.html"))
            self.assertEqual(st, 200)
            html = raw_html.decode("utf-8")
            self.assertNotIn("<script>alert('xss')</script>", html)
            self.assertNotIn("<img src=x onerror=alert(1)>", html)
            self.assertNotIn('href="javascript:alert(1)"', html.lower())

    def test_f11_t2_fixpack_zip_require_entitlement_query_gate(self) -> None:
        with FixtureSite("optimal_site") as site, CiteReadyServer() as srv:
            _, _, audit = http_json(
                srv.url("/api/audits"),
                method="POST",
                payload={"url": site.url("/"), "email": "querygate@test.dev"},
            )
            st_locked, _, _, _ = http_request(
                srv.url(f"/api/audits/{audit['audit_id']}/fixpack.zip?require_entitlement=true&email=querygate@test.dev")
            )
            self.assertIn(st_locked, (402, 403))

    def test_f12_t2_preview_scan_invalid_urls_and_malformed_json(self) -> None:
        with CiteReadyServer() as srv:
            for payload in ({"url": ""}, {"url": "not-a-url"}, {"url": "ftp://example.com"}, {}):
                st, _, _ = http_json(srv.url("/api/preview-scan"), method="POST", payload=payload)
                self.assertIn(st, (400, 422))
            st_bad, _, _ = http_json(srv.url("/api/preview-scan"), method="POST", raw_body=b"{bad")
            self.assertEqual(st_bad, 400)

    def test_f12_t2_preview_scan_ssrf_blocked_by_default(self) -> None:
        with FixtureSite("optimal_site") as site, CiteReadyServer(allow_private_networks=False) as srv:
            st, _, data = http_json(srv.url("/api/preview-scan"), method="POST", payload={"url": site.url("/")})
            self.assertIn(st, (400, 403, 422))
            self.assertIn("error", data)

    def test_f13_t2_dashboard_api_invalid_requests(self) -> None:
        with CiteReadyServer() as srv:
            st_404, _, _ = http_json(srv.url("/api/audits/nonexistent_id"))
            self.assertEqual(st_404, 404)
            st_url, _, _ = http_json(srv.url("/api/audits"), method="POST", payload={"url": "invalid"})
            self.assertIn(st_url, (400, 422))
            st_plan, _, _ = http_json(
                srv.url("/api/checkout/sessions"),
                method="POST",
                payload={"plan_id": "nonexistent_plan", "email": "a@b.test"},
            )
            self.assertEqual(st_plan, 400)
            st_bp, _, _ = http_json(srv.url("/api/brand-profile"), method="PUT", raw_body=b"{bad")
            self.assertEqual(st_bp, 400)

    def test_f14_t2_widget_lead_invalid_email_and_url(self) -> None:
        with FixtureSite("optimal_site") as site, CiteReadyServer() as srv:
            for bad_email in ("bad-email", "", "@domain.com"):
                st, _, _ = http_json(
                    srv.url("/api/widget/lead"),
                    method="POST",
                    payload={"url": site.url("/"), "email": bad_email},
                )
                self.assertEqual(st, 400)
            for bad_url in ("not-a-url", ""):
                st, _, _ = http_json(
                    srv.url("/api/widget/lead"),
                    method="POST",
                    payload={"url": bad_url, "email": "ok@test.dev"},
                )
                self.assertIn(st, (400, 422))

    def test_f14_t2_widget_lead_waf_target_handled_gracefully(self) -> None:
        with FixtureSite("waf_403_site") as site, CiteReadyServer() as srv:
            st, _, data = http_json(
                srv.url("/api/widget/lead"),
                method="POST",
                payload={"url": site.url("/"), "email": "waf@test.dev"},
            )
            self.assertNotEqual(st, 500)
            self.assertIsInstance(data, dict)


# ===========================================================================
# Features 15-18 Boundaries: CLI, Batch CSV, Offline Trap, Safety Scan
# ===========================================================================

class TestTier2Features15To18CliAndSafetyBoundaries(unittest.TestCase):
    def test_f15_t2_invalid_subcommand_format_and_missing_export_audit(self) -> None:
        with FixtureSite("optimal_site") as site, tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "cli_err.db")
            self.assertNotEqual(run_cli(["bogus-cmd"], db_path=db_path).returncode, 0)
            self.assertNotEqual(
                run_cli(["scan", site.url("/"), "--allow-private", "--format", "pdf"], db_path=db_path).returncode,
                0,
            )
            self.assertNotEqual(
                run_cli(
                    ["export-report", "--audit-id", "nonexistent", "--format", "html", "--out", str(Path(tmp) / "r.html")],
                    db_path=db_path,
                ).returncode,
                0,
            )

    def test_f15_t2_verify_webhook_cli_failures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "evt.json"
            raw = b'{"id":"evt_cli_bnd","type":"checkout.session.completed","data":{"object":{}}}'
            p.write_bytes(raw)
            valid_sig = sign_stripe_webhook(raw, DEFAULT_WEBHOOK_SECRET)
            expired_sig = sign_stripe_webhook(raw, DEFAULT_WEBHOOK_SECRET, timestamp=int(time.time()) - 301)

            # Wrong secret
            self.assertNotEqual(
                run_cli(["verify-webhook", "--payload", str(p), "--signature", valid_sig, "--secret", "wrong"]).returncode,
                0,
            )
            # Expired timestamp
            self.assertNotEqual(
                run_cli(["verify-webhook", "--payload", str(p), "--signature", expired_sig, "--secret", DEFAULT_WEBHOOK_SECRET]).returncode,
                0,
            )
            # Mutated payload whitespace after signing
            p.write_bytes(raw + b" ")
            self.assertNotEqual(
                run_cli(["verify-webhook", "--payload", str(p), "--signature", valid_sig, "--secret", DEFAULT_WEBHOOK_SECRET]).returncode,
                0,
            )
            # Missing file
            self.assertNotEqual(
                run_cli(["verify-webhook", "--payload", str(Path(tmp) / "missing.json"), "--signature", valid_sig, "--secret", DEFAULT_WEBHOOK_SECRET]).returncode,
                0,
            )

    def test_f16_t2_malformed_and_empty_csv_handled_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_csv = Path(tmp) / "bad_headers.csv"
            bad_csv.write_text("foo,bar\n1,2\n", encoding="utf-8")
            p1 = run_cli(
                ["batch-outreach", "--csv", str(bad_csv), "--out-dir", str(Path(tmp) / "o1"), "--allow-private"],
                db_path=str(Path(tmp) / "b1.db"),
            )
            self.assertNotEqual(p1.returncode, 0)
            self.assertNotIn("Traceback (most recent call last)", p1.stderr)

            empty_csv = Path(tmp) / "empty.csv"
            empty_csv.write_bytes(b"")
            p2 = run_cli(
                ["batch-outreach", "--csv", str(empty_csv), "--out-dir", str(Path(tmp) / "o2"), "--allow-private"],
                db_path=str(Path(tmp) / "b2.db"),
            )
            self.assertNotEqual(p2.returncode, 0)
            self.assertNotIn("Traceback (most recent call last)", p2.stderr)

    def test_f16_t2_unreachable_target_mixed_with_valid_targets(self) -> None:
        closed_port = allocate_ephemeral_port()
        with FixtureSite("law_firm_smb_site") as law, FixtureSite("optimal_site") as opt, tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "mixed.csv"
            csv_path.write_text(
                "url,email,business_name\n"
                f"{law.url('/')},partner@law.test,Harborview Law\n"
                f"http://127.0.0.1:{closed_port}/,dead@closed.test,Dead Port Co\n"
                f"{opt.url('/')},growth@apex.test,ApexCloud\n",
                encoding="utf-8",
            )
            out_dir = Path(tmp) / "out_mixed"
            proc = run_cli(
                ["batch-outreach", "--csv", str(csv_path), "--out-dir", str(out_dir), "--allow-private"],
                db_path=str(Path(tmp) / "mixed.db"),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertGreaterEqual(len(list(out_dir.rglob("*.eml"))), 2)

    def test_f16_t2_batch_outreach_ssrf_blocked_without_allow_private(self) -> None:
        with FixtureSite("optimal_site") as site, tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "ssrf.csv"
            csv_path.write_text(f"url,email,business_name\n{site.url('/')},a@b.test,Local\n", encoding="utf-8")
            out_dir = Path(tmp) / "out_ssrf"
            proc = run_cli(
                ["batch-outreach", "--csv", str(csv_path), "--out-dir", str(out_dir)],
                db_path=str(Path(tmp) / "ssrf_b.db"),
                env_overrides={"ALLOW_PRIVATE_NETWORKS": "0"},
            )
            combined_out = proc.stdout + "\n" + proc.stderr
            for err_tok in ("Traceback (most recent call last)", "ImportError", "ModuleNotFoundError", "SyntaxError"):
                self.assertNotIn(err_tok, combined_out)
            self.assertEqual(site.request_log, [])
            out_artifacts = (
                "\n".join(
                    f.read_text(encoding="utf-8", errors="ignore")
                    for f in out_dir.rglob("*")
                    if f.is_file()
                )
                if out_dir.exists()
                else ""
            )
            all_evidence = (combined_out + "\n" + out_artifacts).lower()
            self.assertTrue(
                proc.returncode != 0
                or any(k in all_evidence for k in ("ssrf", "private", "blocked", "loopback", "rejected", "error", "disallowed")),
                f"Expected SSRF/private-network block indication, got rc={proc.returncode}, out={combined_out!r}",
            )

    def test_f17_t2_offline_network_trap_zero_external_requests(self) -> None:
        with NetworkTrapProxy() as trap, FixtureSite("law_firm_smb_site") as law, tempfile.TemporaryDirectory() as tmp:
            trap_env = trap.env_overlay()
            with CiteReadyServer(env_overrides=trap_env) as srv:
                st, _, _ = http_json(srv.url("/api/audits"), method="POST", payload={"url": law.url("/")})
                self.assertEqual(st, 201)
            out_dir = Path(tmp) / "cli_trap"
            out_dir.mkdir()
            p_scan = run_cli(
                ["scan", law.url("/"), "--allow-private", "--out-dir", str(out_dir), "--format", "json"],
                db_path=str(Path(tmp) / "trap_cli.db"),
                env_overrides=trap_env,
            )
            self.assertEqual(p_scan.returncode, 0, p_scan.stderr)
            trap.assert_no_external_calls()

    def test_f18_t2_zero_live_secrets_or_send_invocations_in_repo(self) -> None:
        secret_re = re.compile(r"(sk_live_[A-Za-z0-9]{10,}|rk_live_[A-Za-z0-9]{10,}|AIzaSy[A-Za-z0-9_-]{10,})")
        send_re = re.compile(r"(gmail\s+mutate\s+send\b|smtplib\.SMTP\s*\()")
        scan_targets = [
            *(PROJECT_ROOT / "src").rglob("*.py"),
            *(PROJECT_ROOT / "launch").rglob("*"),
            PROJECT_ROOT / ".env.example",
            PROJECT_ROOT / "MONETIZATION.md",
            PROJECT_ROOT / "LAUNCH_GUIDE.md",
        ]
        violations = []
        for path in scan_targets:
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            if secret_re.search(text):
                violations.append(f"Live secret pattern in {path}")
            if send_re.search(text):
                violations.append(f"Active email send invocation in {path}")
        self.assertEqual(violations, [], f"Safety violations found: {violations}")


if __name__ == "__main__":
    unittest.main()
