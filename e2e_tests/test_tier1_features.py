"""Tier 1 Opaque-Box E2E Tests: Isolated Feature Coverage across Features 1-18.

Strictly Python 3.9.6 stdlib only. Zero imports of citeready internals.
"""
from __future__ import annotations

import concurrent.futures
import csv
import email
import io
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

from e2e_tests.fixtures import (
    AI_BOTS,
    CiteReadyServer,
    DEFAULT_WEBHOOK_SECRET,
    FixtureSite,
    PROJECT_ROOT,
    _optimal_html,
    _optimal_llms,
    _optimal_robots,
    _optimal_sitemap,
    _security_headers,
    _text_spec,
    assert_wcag_triage_disclaimer,
    find_checks,
    http_json,
    http_request,
    make_custom_site,
    run_cli,
    sign_stripe_webhook,
)


def _is_entitled(payload: dict, plan_id: str = "") -> bool:
    """Resilient check across possible /api/entitlements JSON shapes."""
    if not isinstance(payload, dict):
        return False
    ents = payload.get("entitlements")
    if isinstance(ents, list):
        for ent in ents:
            if not isinstance(ent, dict):
                continue
            status = str(ent.get("status", "")).lower()
            if status in ("active", "trialing"):
                if not plan_id or str(ent.get("plan_id", "")) == plan_id:
                    return True
        return False
    for key in ("active", "entitled", "has_full_audit", "has_active_entitlement"):
        if key in payload:
            val = bool(payload[key])
            if not val:
                return False
            if plan_id and "plan_id" in payload:
                return str(payload["plan_id"]) == plan_id
            return True
    return False


def _extract_json_ld_from_html_snippet(snippet: str) -> dict:
    match = re.search(
        r"<script[^>]*type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
        snippet,
        re.IGNORECASE | re.DOTALL,
    )
    text = match.group(1).strip() if match else snippet.strip()
    return json.loads(text)


# ===========================================================================
# Feature 1: Safe HTTP/HTML Site Fetcher (6 tests)
# ===========================================================================

class TestTier1Feature01Fetcher(unittest.TestCase):
    def test_f1_basic_http_fetch_ttfb_and_metrics(self) -> None:
        with FixtureSite("optimal_site") as site, CiteReadyServer() as srv:
            status, _, data = http_json(
                srv.url("/api/audits"),
                method="POST",
                payload={"url": site.url("/"), "email": "qa@apexcloud.test", "deep": False},
            )
            self.assertEqual(status, 201)
            self.assertEqual(data["http_status"], 200)
            self.assertIsInstance(data["ttfb_ms"], int)
            self.assertGreaterEqual(data["ttfb_ms"], 0)
            self.assertTrue(data["final_url"].startswith(site.base_url))
            self.assertGreaterEqual(data["overall_score"], 0)
            self.assertLessEqual(data["overall_score"], 100)
            self.assertTrue(data["checks"])

    def test_f1_multi_hop_redirect_traversal(self) -> None:
        with FixtureSite("redirect_site") as site, CiteReadyServer() as srv:
            status, _, data = http_json(
                srv.url("/api/audits"),
                method="POST",
                payload={"url": site.url("/start"), "email": "redir@apexcloud.test", "deep": False},
            )
            self.assertEqual(status, 201)
            self.assertEqual(data["http_status"], 200)
            self.assertTrue(data["final_url"].endswith("/final"))
            combined = json.dumps(data)
            self.assertIn("Final Destination", combined)

    def test_f1_gzip_and_deflate_decompression(self) -> None:
        with FixtureSite("compressed_site") as site, CiteReadyServer() as srv:
            for path, expected_marker in (("/", "Compressed Site"), ("/deflate", "Compressed Hero")):
                status, _, data = http_json(
                    srv.url("/api/audits"),
                    method="POST",
                    payload={"url": site.url(path), "email": "comp@apexcloud.test", "deep": False},
                )
                self.assertEqual(status, 201)
                self.assertEqual(data["http_status"], 200)
                title_checks = find_checks(data, pillar="seo", keywords=("title", "h1"))
                self.assertTrue(title_checks)
                self.assertTrue(
                    any(c.get("status") == "pass" for c in title_checks),
                    f"Expected decoded SEO check pass for {path}, got {title_checks}",
                )
                self.assertIn(expected_marker, json.dumps(data))

    def test_f1_non_utf8_latin1_charset_decoding(self) -> None:
        with FixtureSite("latin1_site") as site, CiteReadyServer() as srv:
            status, _, data = http_json(
                srv.url("/api/audits"),
                method="POST",
                payload={"url": site.url("/"), "email": "l1@boulangerie.test", "deep": False},
            )
            self.assertEqual(status, 201)
            self.assertEqual(data["http_status"], 200)
            serialized = json.dumps(data, ensure_ascii=False)
            self.assertIn("Café", serialized)

    def test_f1_ttfb_measurement_accuracy(self) -> None:
        with FixtureSite("slow_site") as site, CiteReadyServer() as srv:
            status, _, data = http_json(
                srv.url("/api/audits"),
                method="POST",
                payload={"url": site.url("/"), "email": "ttfb@slow.test", "deep": False},
            )
            self.assertEqual(status, 201)
            self.assertGreaterEqual(data["ttfb_ms"], 120)
            self.assertLess(data["ttfb_ms"], 5000)

    def test_f1_cli_scan_with_allow_private(self) -> None:
        with FixtureSite("optimal_site") as site, tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "cli_f1.db")
            out_dir = Path(tmp) / "out"
            out_dir.mkdir()
            proc = run_cli(
                ["scan", site.url("/"), "--allow-private", "--format", "json", "--out-dir", str(out_dir)],
                db_path=db_path,
            )
            self.assertEqual(proc.returncode, 0, f"STDERR:\n{proc.stderr}\nSTDOUT:\n{proc.stdout}")
            json_files = list(out_dir.rglob("*.json"))
            raw_text = json_files[0].read_text(encoding="utf-8") if json_files else proc.stdout
            parsed = json.loads(raw_text)
            self.assertEqual(parsed["http_status"], 200)
            self.assertIn("overall_score", parsed)
            self.assertIn("pillar_scores", parsed)


# ===========================================================================
# Feature 2: Pillar 1 - AI-Search (GEO/AEO) Analyzer (6 tests)
# ===========================================================================

class TestTier1Feature02GeoAnalyzer(unittest.TestCase):
    def test_f2_gold_standard_geo_fixture(self) -> None:
        with FixtureSite("optimal_site") as site, CiteReadyServer() as srv:
            status, _, data = http_json(
                srv.url("/api/audits"),
                method="POST",
                payload={"url": site.url("/"), "email": "geo@apexcloud.test", "deep": False},
            )
            self.assertEqual(status, 201)
            self.assertGreaterEqual(data["pillar_scores"]["geo"], 85)
            geo_checks = find_checks(data, pillar="geo")
            self.assertTrue(geo_checks)
            self.assertTrue(all(c["status"] == "pass" or c["score"] >= 80 for c in geo_checks))

    def test_f2_selective_ai_bot_blocking(self) -> None:
        selective_robots = (
            "User-agent: GPTBot\nDisallow: /\n\n"
            "User-agent: ClaudeBot\nDisallow: /\n\n"
            "User-agent: CCBot\nDisallow: /\n\n"
            "User-agent: PerplexityBot\nDisallow: /\n\n"
            "User-agent: OAI-SearchBot\nAllow: /\n\n"
            "User-agent: ChatGPT-User\nAllow: /\n\n"
            "User-agent: Claude-SearchBot\nAllow: /\n\n"
            "User-agent: Google-Extended\nAllow: /\n"
        )

        def resolve_selective(path: str, base_url: str):
            clean = path.split("?", 1)[0] or "/"
            if clean == "/robots.txt":
                return _text_spec(200, selective_robots, "text/plain; charset=utf-8")
            if clean == "/llms.txt":
                return _text_spec(200, _optimal_llms(base_url), "text/markdown; charset=utf-8")
            if clean == "/sitemap.xml":
                return _text_spec(200, _optimal_sitemap(base_url), "application/xml; charset=utf-8")
            if clean in ("/", "/services", "/faq", "/pricing"):
                return _text_spec(200, _optimal_html(base_url), headers=_security_headers())
            return _text_spec(404, "Not Found", "text/plain; charset=utf-8")

        with FixtureSite("optimal_site") as opt_site:
            sel_site = make_custom_site(resolver=resolve_selective, name="selective_robots")
            with sel_site, CiteReadyServer() as srv:
                _, _, opt = http_json(srv.url("/api/audits"), method="POST", payload={"url": opt_site.url("/")})
                _, _, sel = http_json(srv.url("/api/audits"), method="POST", payload={"url": sel_site.url("/")})
                bot_checks = find_checks(
                    sel,
                    pillar="geo",
                    keywords=("robots", "bot", "gptbot", "perplexitybot"),
                    search_recommendation=False,
                )
                self.assertTrue(bot_checks)
                self.assertTrue(any(c["status"] in ("warn", "fail") for c in bot_checks))
                evidence = " ".join(c["evidence"] for c in bot_checks)
                self.assertTrue(any(b in evidence for b in ("PerplexityBot", "GPTBot", "ClaudeBot", "CCBot")))
                self.assertLess(sel["pillar_scores"]["geo"], opt["pillar_scores"]["geo"])

    def test_f2_wildcard_disallow_with_specific_bot_allow(self) -> None:
        wildcard_robots = "User-agent: *\nDisallow: /\n\nUser-agent: OAI-SearchBot\nAllow: /\n"

        def resolve_wildcard(path: str, base_url: str):
            clean = path.split("?", 1)[0] or "/"
            if clean == "/robots.txt":
                return _text_spec(200, wildcard_robots, "text/plain; charset=utf-8")
            if clean == "/llms.txt":
                return _text_spec(200, _optimal_llms(base_url), "text/markdown; charset=utf-8")
            if clean == "/":
                return _text_spec(200, _optimal_html(base_url), headers=_security_headers())
            return _text_spec(404, "Not Found", "text/plain; charset=utf-8")

        site = make_custom_site(resolver=resolve_wildcard, name="wildcard_robots")
        with site, CiteReadyServer() as srv:
            status, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(status, 201)
            bot_checks = find_checks(data, pillar="geo", keywords=("robots", "bot", "crawler"), search_recommendation=False)
            self.assertTrue(bot_checks)
            self.assertTrue(any(c["status"] in ("warn", "fail") for c in bot_checks))
            self.assertLess(data["pillar_scores"]["geo"], 95)

    def test_f2_llms_txt_presence_and_quality(self) -> None:
        with FixtureSite("optimal_site") as site_a:
            site_b = make_custom_site(
                {
                    "/": _text_spec(200, _optimal_html(site_a.base_url), headers=_security_headers()),
                    "/robots.txt": _text_spec(200, _optimal_robots(site_a.base_url), "text/plain; charset=utf-8"),
                    "/sitemap.xml": _text_spec(200, _optimal_sitemap(site_a.base_url), "application/xml; charset=utf-8"),
                },
                name="no_llms",
            )
            with site_b, CiteReadyServer() as srv:
                _, _, res_a = http_json(srv.url("/api/audits"), method="POST", payload={"url": site_a.url("/")})
                _, _, res_b = http_json(srv.url("/api/audits"), method="POST", payload={"url": site_b.url("/")})
                llms_a = find_checks(res_a, pillar="geo", keywords=("llms",))
                llms_b = find_checks(res_b, pillar="geo", keywords=("llms",))
                self.assertTrue(any(c["status"] == "pass" for c in llms_a))
                self.assertTrue(any(c["status"] in ("warn", "fail") for c in llms_b))
                self.assertGreater(res_a["pillar_scores"]["geo"], res_b["pillar_scores"]["geo"])

    def test_f2_json_ld_entity_validation(self) -> None:
        with FixtureSite("optimal_site") as site_a:
            no_ld_html = re.sub(
                r"<script[^>]*application/ld\+json[^>]*>.*?</script>",
                "",
                _optimal_html(site_a.base_url),
                flags=re.DOTALL | re.IGNORECASE,
            )
            site_b = make_custom_site(
                {
                    "/": _text_spec(200, no_ld_html, headers=_security_headers()),
                    "/robots.txt": _text_spec(200, _optimal_robots(site_a.base_url), "text/plain; charset=utf-8"),
                    "/llms.txt": _text_spec(200, _optimal_llms(site_a.base_url), "text/markdown; charset=utf-8"),
                },
                name="no_jsonld",
            )
            with site_b, CiteReadyServer() as srv:
                _, _, res_a = http_json(srv.url("/api/audits"), method="POST", payload={"url": site_a.url("/")})
                _, _, res_b = http_json(srv.url("/api/audits"), method="POST", payload={"url": site_b.url("/")})
                ld_a = find_checks(res_a, pillar="geo", keywords=("json-ld", "schema", "structured"))
                ld_b = find_checks(res_b, pillar="geo", keywords=("json-ld", "schema", "structured"))
                self.assertTrue(any(c["status"] == "pass" for c in ld_a))
                self.assertTrue(any(c["status"] in ("warn", "fail") for c in ld_b))

    def test_f2_ssr_extractability_and_answer_capsules(self) -> None:
        bare_html = "<!DOCTYPE html><html lang='en'><head><title>Bare</title></head><body><h1>Bare</h1><p>Hello world.</p></body></html>"
        with FixtureSite("optimal_site") as rich_site:
            def resolve_thin(path: str, base_url: str):
                clean = path.split("?", 1)[0] or "/"
                if clean == "/robots.txt":
                    return _text_spec(200, _optimal_robots(base_url), "text/plain; charset=utf-8")
                if clean == "/llms.txt":
                    return _text_spec(200, _optimal_llms(base_url), "text/markdown; charset=utf-8")
                if clean == "/":
                    return _text_spec(200, bare_html)
                return _text_spec(404, "Not Found", "text/plain; charset=utf-8")

            thin_site = make_custom_site(resolver=resolve_thin, name="thin_ssr")
            with thin_site, CiteReadyServer() as srv:
                _, _, res_rich = http_json(srv.url("/api/audits"), method="POST", payload={"url": rich_site.url("/")})
                _, _, res_thin = http_json(srv.url("/api/audits"), method="POST", payload={"url": thin_site.url("/")})
                self.assertGreater(res_rich["pillar_scores"]["geo"], res_thin["pillar_scores"]["geo"])


# ===========================================================================
# Feature 3: Pillar 2 - Technical SEO & Crawl Analyzer (5 tests)
# ===========================================================================

class TestTier1Feature03SeoAnalyzer(unittest.TestCase):
    def test_f3_clean_seo_baseline(self) -> None:
        with FixtureSite("optimal_site") as site, CiteReadyServer() as srv:
            status, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(status, 201)
            self.assertGreaterEqual(data["pillar_scores"]["seo"], 85)
            seo_checks = find_checks(data, pillar="seo")
            self.assertTrue(seo_checks)
            self.assertTrue(all(c["status"] == "pass" or c["score"] >= 80 for c in seo_checks))

    def test_f3_title_and_meta_description_checks(self) -> None:
        no_meta_html = (
            "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'></head>"
            "<body><h1>Only Heading</h1><p>Body content here.</p></body></html>"
        )
        bad_site = make_custom_site({"/": _text_spec(200, no_meta_html)}, name="no_meta")
        with FixtureSite("optimal_site") as good_site, bad_site, CiteReadyServer() as srv:
            _, _, good = http_json(srv.url("/api/audits"), method="POST", payload={"url": good_site.url("/")})
            _, _, bad = http_json(srv.url("/api/audits"), method="POST", payload={"url": bad_site.url("/")})
            title_bad = find_checks(bad, pillar="seo", keywords=("title", "description", "meta"))
            self.assertTrue(any(c["status"] in ("warn", "fail") for c in title_bad))
            self.assertLess(bad["pillar_scores"]["seo"], good["pillar_scores"]["seo"])

    def test_f3_h1_uniqueness(self) -> None:
        zero_h1 = make_custom_site(
            {"/": _text_spec(200, "<!DOCTYPE html><html lang='en'><head><title>No H1 Page Title Here</title></head><body><h2>Sub</h2></body></html>")},
            name="zero_h1",
        )
        multi_h1 = make_custom_site(
            {"/": _text_spec(200, "<!DOCTYPE html><html lang='en'><head><title>Multi H1 Page Title Here</title></head><body><h1>A</h1><h1>B</h1><h1>C</h1></body></html>")},
            name="multi_h1",
        )
        with FixtureSite("optimal_site") as good, zero_h1, multi_h1, CiteReadyServer() as srv:
            _, _, r_good = http_json(srv.url("/api/audits"), method="POST", payload={"url": good.url("/")})
            _, _, r_zero = http_json(srv.url("/api/audits"), method="POST", payload={"url": zero_h1.url("/")})
            _, _, r_multi = http_json(srv.url("/api/audits"), method="POST", payload={"url": multi_h1.url("/")})
            self.assertTrue(any(c["status"] == "pass" for c in find_checks(r_good, pillar="seo", keywords=("h1", "heading"))))
            self.assertTrue(any(c["status"] in ("warn", "fail") for c in find_checks(r_zero, pillar="seo", keywords=("h1", "heading"))))
            self.assertTrue(any(c["status"] in ("warn", "fail") for c in find_checks(r_multi, pillar="seo", keywords=("h1", "heading"))))

    def test_f3_sitemap_validation_urlset_and_sitemapindex(self) -> None:
        def resolve_idx(path: str, base_url: str):
            clean = path.split("?", 1)[0] or "/"
            if clean == "/sitemap.xml":
                sitemap_index_xml = (
                    '<?xml version="1.0" encoding="UTF-8"?>\n'
                    '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                    f"  <sitemap><loc>{base_url}/sitemap-pages.xml</loc></sitemap>\n"
                    "</sitemapindex>\n"
                )
                return _text_spec(200, sitemap_index_xml, "application/xml; charset=utf-8")
            if clean == "/":
                return _text_spec(200, _optimal_html(base_url))
            return _text_spec(404, "Not Found", "text/plain; charset=utf-8")

        idx_site = make_custom_site(resolver=resolve_idx, name="sitemap_idx")
        missing_sm = make_custom_site(
            resolver=lambda path, base_url: (
                _text_spec(200, _optimal_html(base_url))
                if (path.split("?", 1)[0] or "/") == "/"
                else _text_spec(404, "Not Found", "text/plain; charset=utf-8")
            ),
            name="no_sitemap",
        )
        with FixtureSite("optimal_site") as urlset_site, idx_site, missing_sm, CiteReadyServer() as srv:
            _, _, r1 = http_json(srv.url("/api/audits"), method="POST", payload={"url": urlset_site.url("/")})
            _, _, r2 = http_json(srv.url("/api/audits"), method="POST", payload={"url": idx_site.url("/")})
            _, _, r3 = http_json(srv.url("/api/audits"), method="POST", payload={"url": missing_sm.url("/")})
            self.assertTrue(any(c["status"] == "pass" for c in find_checks(r1, pillar="seo", keywords=("sitemap",))))
            self.assertTrue(any(c["status"] == "pass" for c in find_checks(r2, pillar="seo", keywords=("sitemap",))))
            self.assertTrue(any(c["status"] in ("warn", "fail") for c in find_checks(r3, pillar="seo", keywords=("sitemap",))))

    def test_f3_canonical_mismatch_and_internal_links(self) -> None:
        mismatch_html = (
            "<!DOCTYPE html><html lang='en'><head>"
            "<title>Canonical Mismatch Example Site</title>"
            "<meta name='description' content='Testing cross-domain canonical mismatch and zero internal links.'>"
            "<link rel='canonical' href='https://other-domain.example/foo'>"
            "</head><body><h1>Mismatch</h1><p>No internal links here.</p></body></html>"
        )
        bad = make_custom_site({"/": _text_spec(200, mismatch_html)}, name="canon_mismatch")
        with FixtureSite("optimal_site") as good, bad, CiteReadyServer() as srv:
            _, _, r_good = http_json(srv.url("/api/audits"), method="POST", payload={"url": good.url("/")})
            _, _, r_bad = http_json(srv.url("/api/audits"), method="POST", payload={"url": bad.url("/")})
            self.assertTrue(any(c["status"] in ("warn", "fail") for c in find_checks(r_bad, pillar="seo", keywords=("canonical",))))
            self.assertLess(r_bad["pillar_scores"]["seo"], r_good["pillar_scores"]["seo"])


# ===========================================================================
# Feature 4: Pillar 3 - Conversion, Trust & Ad-Spend Signals (5 tests)
# ===========================================================================

class TestTier1Feature04ConversionSignals(unittest.TestCase):
    def test_f4_security_headers_delta(self) -> None:
        with_hdrs = make_custom_site(
            resolver=lambda path, base_url: (
                _text_spec(200, _optimal_html(base_url), headers=_security_headers())
                if (path.split("?", 1)[0] or "/") == "/"
                else _text_spec(404, "Not Found", "text/plain; charset=utf-8")
            ),
            name="sec_yes",
        )
        without_hdrs = make_custom_site(
            resolver=lambda path, base_url: (
                _text_spec(200, _optimal_html(base_url))
                if (path.split("?", 1)[0] or "/") == "/"
                else _text_spec(404, "Not Found", "text/plain; charset=utf-8")
            ),
            name="sec_no",
        )
        with with_hdrs, without_hdrs, CiteReadyServer() as srv:
            _, _, r_yes = http_json(srv.url("/api/audits"), method="POST", payload={"url": with_hdrs.url("/")})
            _, _, r_no = http_json(srv.url("/api/audits"), method="POST", payload={"url": without_hdrs.url("/")})
            self.assertGreater(r_yes["pillar_scores"]["conversion"], r_no["pillar_scores"]["conversion"])

    def test_f4_mobile_viewport_check(self) -> None:
        html_with = "<!DOCTYPE html><html lang='en'><head><meta name='viewport' content='width=device-width, initial-scale=1'><title>VP</title></head><body><h1>Hi</h1></body></html>"
        html_without = "<!DOCTYPE html><html lang='en'><head><title>No VP</title></head><body><h1>Hi</h1></body></html>"
        s1 = make_custom_site({"/": _text_spec(200, html_with)}, name="vp_yes")
        s2 = make_custom_site({"/": _text_spec(200, html_without)}, name="vp_no")
        with s1, s2, CiteReadyServer() as srv:
            _, _, r1 = http_json(srv.url("/api/audits"), method="POST", payload={"url": s1.url("/")})
            _, _, r2 = http_json(srv.url("/api/audits"), method="POST", payload={"url": s2.url("/")})
            self.assertTrue(any(c["status"] == "pass" for c in find_checks(r1, pillar="conversion", keywords=("viewport", "mobile"))))
            self.assertTrue(any(c["status"] in ("warn", "fail") for c in find_checks(r2, pillar="conversion", keywords=("viewport", "mobile"))))

    def test_f4_above_fold_cta_form_tel_mailto(self) -> None:
        with FixtureSite("optimal_site") as site, CiteReadyServer() as srv:
            status, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(status, 201)
            cta_checks = find_checks(data, pillar="conversion", keywords=("cta", "form", "lead", "contact", "tel", "mailto"))
            self.assertTrue(cta_checks)
            self.assertTrue(any(c["status"] == "pass" for c in cta_checks))

    def test_f4_analytics_and_ad_pixels(self) -> None:
        bare = make_custom_site(
            {"/": _text_spec(200, "<!DOCTYPE html><html lang='en'><head><title>No Pixels</title></head><body><h1>Plain</h1></body></html>")},
            name="no_pixels",
        )
        with FixtureSite("optimal_site") as pix, bare, CiteReadyServer() as srv:
            _, _, r_pix = http_json(srv.url("/api/audits"), method="POST", payload={"url": pix.url("/")})
            _, _, r_bare = http_json(srv.url("/api/audits"), method="POST", payload={"url": bare.url("/")})
            pix_checks = find_checks(r_pix, pillar="conversion", keywords=("pixel", "analytics", "ga4", "gtm", "meta", "tracking"))
            bare_checks = find_checks(r_bare, pillar="conversion", keywords=("pixel", "analytics", "ga4", "gtm", "meta", "tracking"))
            self.assertTrue(any(c["status"] == "pass" for c in pix_checks))
            self.assertTrue(any(c["status"] in ("warn", "fail") for c in bare_checks))
            self.assertGreater(r_pix["pillar_scores"]["conversion"], r_bare["pillar_scores"]["conversion"])

    def test_f4_high_converting_vs_bare_delta(self) -> None:
        bare = make_custom_site(
            {"/": _text_spec(200, "<!DOCTYPE html><html><head><title>Bare</title></head><body><p>Nothing</p></body></html>")},
            name="bare_conv",
        )
        with FixtureSite("optimal_site") as full, bare, CiteReadyServer() as srv:
            _, _, r_full = http_json(srv.url("/api/audits"), method="POST", payload={"url": full.url("/")})
            _, _, r_bare = http_json(srv.url("/api/audits"), method="POST", payload={"url": bare.url("/")})
            self.assertGreaterEqual(r_full["pillar_scores"]["conversion"] - r_bare["pillar_scores"]["conversion"], 40)


# ===========================================================================
# Feature 5: Pillar 4 - Automated WCAG 2.1 Level A/AA Triage (5 tests)
# ===========================================================================

class TestTier1Feature05WcagTriage(unittest.TestCase):
    def test_f5_explicit_30_40_percent_disclaimer_across_outputs(self) -> None:
        with FixtureSite("optimal_site") as site, CiteReadyServer() as srv:
            st, _, audit = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(st, 201)
            assert_wcag_triage_disclaimer(audit["disclaimer"])

            st_h, _, html_body, _ = http_request(srv.url(f"/api/audits/{audit['audit_id']}/report.html"))
            self.assertEqual(st_h, 200)
            assert_wcag_triage_disclaimer(html_body.decode("utf-8"))

            st_m, _, md_body, _ = http_request(srv.url(f"/api/audits/{audit['audit_id']}/report.md"))
            self.assertEqual(st_m, 200)
            assert_wcag_triage_disclaimer(md_body.decode("utf-8"))

    def test_f5_html_lang_validation(self) -> None:
        with FixtureSite("optimal_site") as good, FixtureSite("wcag_broken_site") as bad, CiteReadyServer() as srv:
            _, _, r_good = http_json(srv.url("/api/audits"), method="POST", payload={"url": good.url("/")})
            _, _, r_bad = http_json(srv.url("/api/audits"), method="POST", payload={"url": bad.url("/")})
            self.assertTrue(any(c["status"] == "pass" for c in find_checks(r_good, pillar="wcag", keywords=("lang",))))
            self.assertTrue(any(c["status"] in ("warn", "fail") for c in find_checks(r_bad, pillar="wcag", keywords=("lang",))))

    def test_f5_img_alt_coverage(self) -> None:
        with FixtureSite("optimal_site") as good, FixtureSite("wcag_broken_site") as bad, CiteReadyServer() as srv:
            _, _, r_good = http_json(srv.url("/api/audits"), method="POST", payload={"url": good.url("/")})
            _, _, r_bad = http_json(srv.url("/api/audits"), method="POST", payload={"url": bad.url("/")})
            self.assertTrue(any(c["status"] == "pass" for c in find_checks(r_good, pillar="wcag", keywords=("alt", "image", "img"))))
            self.assertTrue(any(c["status"] in ("warn", "fail") for c in find_checks(r_bad, pillar="wcag", keywords=("alt", "image", "img"))))
            self.assertGreater(r_good["pillar_scores"]["wcag"], r_bad["pillar_scores"]["wcag"])

    def test_f5_form_labels_and_empty_controls(self) -> None:
        with FixtureSite("optimal_site") as good, FixtureSite("wcag_broken_site") as bad, CiteReadyServer() as srv:
            _, _, r_good = http_json(srv.url("/api/audits"), method="POST", payload={"url": good.url("/")})
            _, _, r_bad = http_json(srv.url("/api/audits"), method="POST", payload={"url": bad.url("/")})
            self.assertTrue(any(c["status"] in ("warn", "fail") for c in find_checks(r_bad, pillar="wcag", keywords=("label", "form"))))
            self.assertTrue(any(c["status"] in ("warn", "fail") for c in find_checks(r_bad, pillar="wcag", keywords=("empty", "button", "link", "interactive"))))
            self.assertGreater(r_good["pillar_scores"]["wcag"], r_bad["pillar_scores"]["wcag"])

    def test_f5_landmarks_skip_link_and_heading_hierarchy(self) -> None:
        with FixtureSite("optimal_site") as good, FixtureSite("wcag_broken_site") as bad, CiteReadyServer() as srv:
            _, _, r_good = http_json(srv.url("/api/audits"), method="POST", payload={"url": good.url("/")})
            _, _, r_bad = http_json(srv.url("/api/audits"), method="POST", payload={"url": bad.url("/")})
            self.assertGreaterEqual(r_good["pillar_scores"]["wcag"], 85)
            self.assertLess(r_bad["pillar_scores"]["wcag"], r_good["pillar_scores"]["wcag"] - 25)


# ===========================================================================
# Feature 6: Deterministic Fix-Pack Generator (5 tests)
# ===========================================================================

class TestTier1Feature06FixPack(unittest.TestCase):
    def _dental_site(self) -> FixtureSite:
        html = (
            "<!DOCTYPE html><html lang='en'><head>"
            "<title>Harbor Dental Studio</title>"
            "<meta name='description' content='Family and cosmetic dentistry in Austin, TX.'>"
            "</head><body><h1>Harbor Dental Studio</h1>"
            "<h2>What dental services do you offer?</h2>"
            "<p>Preventive exams, dental implants, and clear aligners in Austin.</p>"
            "<a href='/services'>Services</a><a href='/book'>Book Visit</a>"
            "<a href='tel:+15125550100'>Call</a><a href='mailto:care@harbordental.test'>Email</a>"
            "</body></html>"
        )
        return make_custom_site(
            {
                "/": _text_spec(200, html),
                "/robots.txt": _text_spec(200, "User-agent: GPTBot\nDisallow: /\n", "text/plain; charset=utf-8"),
            },
            name="harbor_dental",
        )

    def test_f6_customized_llms_txt(self) -> None:
        with self._dental_site() as site, CiteReadyServer() as srv:
            st, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(st, 201)
            llms_txt = data["fix_pack"]["llms_txt"]
            self.assertIn("Harbor Dental Studio", llms_txt)
            self.assertIn("127.0.0.1", llms_txt)
            self.assertIn("Austin", llms_txt)

    def test_f6_ai_bot_robots_txt_patch(self) -> None:
        with self._dental_site() as site, CiteReadyServer() as srv:
            _, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            patch = data["fix_pack"]["robots_txt_patch"]
            self.assertIn("User-agent:", patch)
            self.assertIn("Allow: /", patch)
            for bot in ("OAI-SearchBot", "GPTBot", "PerplexityBot", "ClaudeBot"):
                self.assertIn(bot, patch)

    def test_f6_valid_schema_org_json_ld(self) -> None:
        with self._dental_site() as site, CiteReadyServer() as srv:
            _, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            jld = data["fix_pack"]["json_ld"]
            self.assertIsInstance(jld, dict)
            serialized = json.dumps(jld)
            self.assertIn("schema.org", serialized)
            self.assertIn("Harbor Dental Studio", serialized)
            self.assertTrue("@type" in jld or "@graph" in jld)

    def test_f6_embeddable_json_ld_html_script_tag(self) -> None:
        with self._dental_site() as site, CiteReadyServer() as srv:
            _, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            snippet = data["fix_pack"]["json_ld_html"]
            self.assertIn('<script type="application/ld+json">', snippet)
            self.assertIn("</script>", snippet)
            parsed = _extract_json_ld_from_html_snippet(snippet)
            self.assertIsInstance(parsed, dict)

    def test_f6_downloadable_fixpack_zip(self) -> None:
        with self._dental_site() as site, CiteReadyServer() as srv:
            _, _, data = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            audit_id = data["audit_id"]
            st, headers, raw_zip, _ = http_request(srv.url(f"/api/audits/{audit_id}/fixpack.zip"))
            self.assertEqual(st, 200)
            self.assertIn("zip", headers.get("content-type", "").lower())
            with zipfile.ZipFile(io.BytesIO(raw_zip)) as zf:
                self.assertIsNone(zf.testzip())
                names = zf.namelist()
                self.assertTrue(any("llms.txt" in n for n in names))
                self.assertTrue(any("robots" in n for n in names))
                self.assertTrue(any("jsonld" in n or "schema" in n for n in names))


# ===========================================================================
# Feature 7: SQLite Persistence & Entitlements Store (5 tests)
# ===========================================================================

class TestTier1Feature07SqlitePersistence(unittest.TestCase):
    def test_f7_wal_mode_and_full_schema(self) -> None:
        with CiteReadyServer() as srv:
            st, _, _ = http_json(srv.url("/api/health"))
            self.assertEqual(st, 200)
            conn = sqlite3.connect(f"file:{srv.db_path}?mode=ro", uri=True)
            try:
                mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
                self.assertEqual(str(mode).lower(), "wal")
                tables = {
                    r[0]
                    for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                }
                for expected in (
                    "audits",
                    "leads",
                    "brand_profiles",
                    "checkout_sessions",
                    "webhook_events",
                    "entitlements",
                    "schema_migrations",
                ):
                    self.assertIn(expected, tables)
            finally:
                conn.close()

    def test_f7_audit_persists_across_server_restart(self) -> None:
        with FixtureSite("optimal_site") as site, tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "persist_audit.db")
            with CiteReadyServer(db_path=db_path) as srv1:
                st, _, created = http_json(
                    srv1.url("/api/audits"),
                    method="POST",
                    payload={"url": site.url("/"), "email": "persist@test.dev"},
                )
                self.assertEqual(st, 201)
                audit_id = created["audit_id"]

            with CiteReadyServer(db_path=db_path) as srv2:
                st2, _, fetched = http_json(srv2.url(f"/api/audits/{audit_id}"))
                self.assertEqual(st2, 200)
                self.assertEqual(fetched["audit_id"], audit_id)
                self.assertEqual(fetched["overall_score"], created["overall_score"])
                self.assertEqual(fetched["pillar_scores"], created["pillar_scores"])
                self.assertEqual(fetched["fix_pack"], created["fix_pack"])

    def test_f7_leads_and_brand_profile_persist_across_restart(self) -> None:
        with FixtureSite("law_firm_smb_site") as site, tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "persist_leads.db")
            with CiteReadyServer(db_path=db_path) as srv1:
                st_l, _, _ = http_json(
                    srv1.url("/api/widget/lead"),
                    method="POST",
                    payload={"url": site.url("/"), "email": "lead1@firm.test", "agency_slug": "northstar"},
                )
                self.assertEqual(st_l, 201)
                st_b, _, _ = http_json(
                    srv1.url("/api/brand-profile"),
                    method="PUT",
                    payload={"agency_name": "Northstar Digital", "primary_color": "#0F766E"},
                )
                self.assertEqual(st_b, 200)

            with CiteReadyServer(db_path=db_path) as srv2:
                _, _, leads = http_json(srv2.url("/api/leads"))
                self.assertIn("lead1@firm.test", json.dumps(leads))
                _, _, bp = http_json(srv2.url("/api/brand-profile"))
                self.assertEqual(bp["agency_name"], "Northstar Digital")

    def test_f7_checkout_and_entitlement_persist_across_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "persist_ent.db")
            with CiteReadyServer(db_path=db_path) as srv1:
                st, _, sess = http_json(
                    srv1.url("/api/checkout/sessions"),
                    method="POST",
                    payload={"plan_id": "agency_pro_monthly", "email": "pro@agency.test"},
                )
                self.assertEqual(st, 201)
                st_sim, _, _ = http_json(
                    srv1.url("/api/checkout/simulate-complete"),
                    method="POST",
                    payload={"session_id": sess["session_id"]},
                )
                self.assertEqual(st_sim, 200)

            with CiteReadyServer(db_path=db_path) as srv2:
                st_e, _, ent = http_json(srv2.url("/api/entitlements?email=pro@agency.test"))
                self.assertEqual(st_e, 200)
                self.assertTrue(_is_entitled(ent, "agency_pro_monthly"))

    def test_f7_concurrent_sqlite_writes_safe(self) -> None:
        with FixtureSite("optimal_site") as site, CiteReadyServer() as srv:
            def _post_lead(idx: int) -> int:
                st, _, _ = http_json(
                    srv.url("/api/widget/lead"),
                    method="POST",
                    payload={"url": site.url("/"), "email": f"conc{idx}@test.dev"},
                )
                return st

            def _post_audit(idx: int) -> int:
                st, _, _ = http_json(
                    srv.url("/api/audits"),
                    method="POST",
                    payload={"url": site.url("/"), "email": f"audit{idx}@test.dev"},
                )
                return st

            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                futs = [pool.submit(_post_lead, i) for i in range(3)] + [
                    pool.submit(_post_audit, i) for i in range(3)
                ]
                statuses = [f.result(timeout=20) for f in futs]
            self.assertEqual(statuses, [201] * 6)
            _, _, leads = http_json(srv.url("/api/leads"))
            leads_str = json.dumps(leads)
            for i in range(3):
                self.assertIn(f"conc{i}@test.dev", leads_str)


# ===========================================================================
# Feature 8: Stripe Checkout & Billing Portal Scaffolding (5 tests)
# ===========================================================================

class TestTier1Feature08StripeCheckout(unittest.TestCase):
    def test_f8_health_reports_stripe_mode(self) -> None:
        with CiteReadyServer(env_overrides={"STRIPE_SECRET_KEY": ""}) as srv_sim:
            st1, _, d1 = http_json(srv_sim.url("/api/health"))
            self.assertEqual(st1, 200)
            self.assertEqual(d1["stripe_mode"], "local_simulator")

        with CiteReadyServer(env_overrides={"STRIPE_SECRET_KEY": "sk_test_dummy_check"}) as srv_live:
            st2, _, d2 = http_json(srv_live.url("/api/health"))
            self.assertEqual(st2, 200)
            self.assertEqual(d2["stripe_mode"], "stripe_live")

    def test_f8_one_time_checkout_sessions_149_and_299(self) -> None:
        with CiteReadyServer() as srv:
            for plan_id, expected_cents in (("audit_standard", 14900), ("audit_deep", 29900)):
                st, _, data = http_json(
                    srv.url("/api/checkout/sessions"),
                    method="POST",
                    payload={"plan_id": plan_id, "email": f"{plan_id}@buyer.test"},
                )
                self.assertEqual(st, 201)
                self.assertEqual(data["mode"], "local_simulator")
                self.assertTrue(data["session_id"])
                self.assertTrue(data["checkout_url"])
                payload_str = json.dumps(data)
                self.assertIn("payment", payload_str)
                self.assertIn(str(expected_cents), payload_str)

    def test_f8_subscription_checkout_sessions_49_99_199(self) -> None:
        with CiteReadyServer() as srv:
            for plan_id, expected_cents in (
                ("solo_monthly", 4900),
                ("agency_pro_monthly", 9900),
                ("agency_scale_monthly", 19900),
            ):
                st, _, data = http_json(
                    srv.url("/api/checkout/sessions"),
                    method="POST",
                    payload={"plan_id": plan_id, "email": f"{plan_id}@agency.test"},
                )
                self.assertEqual(st, 201)
                self.assertEqual(data["mode"], "local_simulator")
                payload_str = json.dumps(data)
                self.assertIn("subscription", payload_str)
                self.assertIn("month", payload_str)
                self.assertIn(str(expected_cents), payload_str)

    def test_f8_simulator_end_to_end_completion(self) -> None:
        with CiteReadyServer() as srv:
            st, _, sess = http_json(
                srv.url("/api/checkout/sessions"),
                method="POST",
                payload={"plan_id": "agency_pro_monthly", "email": "founder@studio.test"},
            )
            self.assertEqual(st, 201)
            st_c, _, _ = http_json(
                srv.url("/api/checkout/simulate-complete"),
                method="POST",
                payload={"session_id": sess["session_id"]},
            )
            self.assertEqual(st_c, 200)
            st_e, _, ent = http_json(srv.url("/api/entitlements?email=founder@studio.test"))
            self.assertEqual(st_e, 200)
            self.assertTrue(_is_entitled(ent, "agency_pro_monthly"))

    def test_f8_billing_portal_session(self) -> None:
        with CiteReadyServer() as srv:
            st, _, portal = http_json(
                srv.url("/api/billing/portal"),
                method="POST",
                payload={"customer_id": "cus_test_123", "return_url": srv.url("/app")},
            )
            self.assertEqual(st, 200)
            self.assertTrue(portal.get("url") or portal.get("portal_url"))
            self.assertEqual(portal.get("mode"), "local_simulator")


# ===========================================================================
# Feature 9: Raw-Body Stripe Webhook HMAC Verifier (6 tests)
# ===========================================================================

class TestTier1Feature09WebhookVerifier(unittest.TestCase):
    def test_f9_exact_raw_body_hmac_sha256_verification(self) -> None:
        raw_bytes = (
            b'{\n  "id": "evt_raw_001",\n  "type": "checkout.session.completed",\n'
            b'  "data": { "object": { "id": "cs_raw_1", "mode": "payment", '
            b'"payment_status": "paid", "customer_email": "raw@cafe.test", '
            b'"metadata": { "plan_id": "audit_standard", "name": "Caf\\u00e9" } } }\n}'
        )
        sig = sign_stripe_webhook(raw_bytes, DEFAULT_WEBHOOK_SECRET)
        with CiteReadyServer() as srv:
            st, _, data = http_json(
                srv.url("/api/webhooks/stripe"),
                method="POST",
                raw_body=raw_bytes,
                headers={"Stripe-Signature": sig},
            )
            self.assertEqual(st, 200)
            self.assertTrue(data.get("received"))

    def test_f9_one_time_purchase_webhook_grant(self) -> None:
        event = {
            "id": "evt_onetime_001",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_onetime_001",
                    "mode": "payment",
                    "payment_status": "paid",
                    "customer": "cus_one_001",
                    "customer_email": "one@test.dev",
                    "metadata": {"plan_id": "audit_standard"},
                }
            },
        }
        raw = json.dumps(event).encode("utf-8")
        sig = sign_stripe_webhook(raw, DEFAULT_WEBHOOK_SECRET)
        with CiteReadyServer() as srv:
            st, _, _ = http_json(
                srv.url("/api/webhooks/stripe"),
                method="POST",
                raw_body=raw,
                headers={"Stripe-Signature": sig},
            )
            self.assertEqual(st, 200)
            _, _, ent = http_json(srv.url("/api/entitlements?email=one@test.dev"))
            self.assertTrue(_is_entitled(ent, "audit_standard"))

    def test_f9_subscription_lifecycle_create_and_update(self) -> None:
        ev1 = {
            "id": "evt_sub_1",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_sub_1",
                    "mode": "subscription",
                    "payment_status": "paid",
                    "customer": "cus_e2e_1",
                    "subscription": "sub_e2e_1",
                    "customer_email": "sub@agency.test",
                    "metadata": {"plan_id": "agency_pro_monthly"},
                }
            },
        }
        ev2 = {
            "id": "evt_sub_2",
            "type": "customer.subscription.updated",
            "data": {
                "object": {
                    "id": "sub_e2e_1",
                    "customer": "cus_e2e_1",
                    "status": "active",
                    "metadata": {"plan_id": "agency_pro_monthly", "customer_email": "sub@agency.test"},
                }
            },
        }
        with CiteReadyServer() as srv:
            for ev in (ev1, ev2):
                raw = json.dumps(ev).encode("utf-8")
                st, _, _ = http_json(
                    srv.url("/api/webhooks/stripe"),
                    method="POST",
                    raw_body=raw,
                    headers={"Stripe-Signature": sign_stripe_webhook(raw, DEFAULT_WEBHOOK_SECRET)},
                )
                self.assertEqual(st, 200)
            _, _, ent = http_json(srv.url("/api/entitlements?email=sub@agency.test"))
            self.assertTrue(_is_entitled(ent, "agency_pro_monthly"))

    def test_f9_payment_failure_transitions_to_non_active(self) -> None:
        ev1 = {
            "id": "evt_pf_1",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_pf_1",
                    "mode": "subscription",
                    "payment_status": "paid",
                    "customer": "cus_pf_1",
                    "subscription": "sub_pf_1",
                    "customer_email": "pf@agency.test",
                    "metadata": {"plan_id": "solo_monthly"},
                }
            },
        }
        ev2 = {
            "id": "evt_pf_2",
            "type": "invoice.payment_failed",
            "data": {"object": {"id": "in_pf_1", "customer": "cus_pf_1", "subscription": "sub_pf_1"}},
        }
        with CiteReadyServer() as srv:
            for ev in (ev1, ev2):
                raw = json.dumps(ev).encode("utf-8")
                st, _, _ = http_json(
                    srv.url("/api/webhooks/stripe"),
                    method="POST",
                    raw_body=raw,
                    headers={"Stripe-Signature": sign_stripe_webhook(raw, DEFAULT_WEBHOOK_SECRET)},
                )
                self.assertEqual(st, 200)
            _, _, ent = http_json(srv.url("/api/entitlements?email=pf@agency.test"))
            self.assertFalse(_is_entitled(ent))

    def test_f9_subscription_cancellation_revokes_gated_zip(self) -> None:
        ev1 = {
            "id": "evt_can_1",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_can_1",
                    "mode": "subscription",
                    "payment_status": "paid",
                    "customer": "cus_can_1",
                    "subscription": "sub_can_1",
                    "customer_email": "can@agency.test",
                    "metadata": {"plan_id": "agency_pro_monthly"},
                }
            },
        }
        ev2 = {
            "id": "evt_can_2",
            "type": "customer.subscription.deleted",
            "data": {"object": {"id": "sub_can_1", "customer": "cus_can_1", "status": "canceled"}},
        }
        with FixtureSite("optimal_site") as site, CiteReadyServer(require_entitlement=True) as srv:
            _, _, audit = http_json(
                srv.url("/api/audits"),
                method="POST",
                payload={"url": site.url("/"), "email": "can@agency.test"},
            )
            r1 = json.dumps(ev1).encode("utf-8")
            http_json(
                srv.url("/api/webhooks/stripe"),
                method="POST",
                raw_body=r1,
                headers={"Stripe-Signature": sign_stripe_webhook(r1, DEFAULT_WEBHOOK_SECRET)},
            )
            st_ok, _, _, _ = http_request(
                srv.url(f"/api/audits/{audit['audit_id']}/fixpack.zip?email=can@agency.test")
            )
            self.assertEqual(st_ok, 200)

            r2 = json.dumps(ev2).encode("utf-8")
            st_del, _, _ = http_json(
                srv.url("/api/webhooks/stripe"),
                method="POST",
                raw_body=r2,
                headers={"Stripe-Signature": sign_stripe_webhook(r2, DEFAULT_WEBHOOK_SECRET)},
            )
            self.assertEqual(st_del, 200)
            _, _, ent = http_json(srv.url("/api/entitlements?email=can@agency.test"))
            self.assertFalse(_is_entitled(ent))
            st_gated, _, _, _ = http_request(
                srv.url(f"/api/audits/{audit['audit_id']}/fixpack.zip?email=can@agency.test")
            )
            self.assertIn(st_gated, (402, 403))

    def test_f9_cli_verify_webhook(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pfile = Path(tmp) / "event.json"
            raw = b'{"id":"evt_cli_1","type":"checkout.session.completed","data":{"object":{}}}'
            pfile.write_bytes(raw)
            valid_sig = sign_stripe_webhook(raw, DEFAULT_WEBHOOK_SECRET)
            ok_proc = run_cli(
                [
                    "verify-webhook",
                    "--payload",
                    str(pfile),
                    "--signature",
                    valid_sig,
                    "--secret",
                    DEFAULT_WEBHOOK_SECRET,
                ]
            )
            self.assertEqual(ok_proc.returncode, 0, ok_proc.stderr)
            bad_sig = valid_sig[:-1] + ("0" if valid_sig[-1] != "0" else "1")
            bad_proc = run_cli(
                [
                    "verify-webhook",
                    "--payload",
                    str(pfile),
                    "--signature",
                    bad_sig,
                    "--secret",
                    DEFAULT_WEBHOOK_SECRET,
                ]
            )
            self.assertNotEqual(bad_proc.returncode, 0)


# ===========================================================================
# Feature 10: Gemini v1/interactions Adapter + Deterministic Synthesizer (5 tests)
# ===========================================================================

class TestTier1Feature10Synthesizer(unittest.TestCase):
    def test_f10_unkeyed_deterministic_mode(self) -> None:
        with FixtureSite("optimal_site") as site, CiteReadyServer(env_overrides={"GEMINI_API_KEY": ""}) as srv:
            st_h, _, health = http_json(srv.url("/api/health"))
            self.assertEqual(st_h, 200)
            self.assertEqual(health["ai_mode"], "deterministic")
            st_a, _, audit = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            self.assertEqual(st_a, 201)
            self.assertEqual(audit["summary_mode"], "deterministic")
            self.assertGreater(len(audit["executive_summary"].strip()), 50)

    def test_f10_score_and_defect_aware_deterministic_narrative(self) -> None:
        with FixtureSite("optimal_site") as good, FixtureSite("wcag_broken_site") as broken, CiteReadyServer() as srv:
            _, _, r_good = http_json(srv.url("/api/audits"), method="POST", payload={"url": good.url("/")})
            _, _, r_bad = http_json(srv.url("/api/audits"), method="POST", payload={"url": broken.url("/")})
            self.assertNotEqual(r_good["executive_summary"], r_bad["executive_summary"])
            self.assertGreater(r_good["overall_score"], r_bad["overall_score"])

    def test_f10_cli_deterministic_summary(self) -> None:
        with FixtureSite("optimal_site") as site, tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "out"
            out_dir.mkdir()
            proc = run_cli(
                ["scan", site.url("/"), "--allow-private", "--format", "json", "--out-dir", str(out_dir)],
                db_path=str(Path(tmp) / "f10.db"),
                env_overrides={"GEMINI_API_KEY": ""},
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            files = list(out_dir.rglob("*.json"))
            data = json.loads(files[0].read_text(encoding="utf-8") if files else proc.stdout)
            self.assertEqual(data["summary_mode"], "deterministic")
            self.assertTrue(data["executive_summary"].strip())

    def test_f10_keyed_mode_health_indicator(self) -> None:
        with CiteReadyServer(env_overrides={"GEMINI_API_KEY": "AIzaDummyCheckHealthOnly"}) as srv:
            st, _, health = http_json(srv.url("/api/health"))
            self.assertEqual(st, 200)
            self.assertEqual(health["ai_mode"], "gemini")

    def test_f10_executive_summary_propagates_to_html_and_md_reports(self) -> None:
        with FixtureSite("law_firm_smb_site") as site, CiteReadyServer() as srv:
            _, _, audit = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            snippet = audit["executive_summary"][:40]
            _, _, html_raw, _ = http_request(srv.url(f"/api/audits/{audit['audit_id']}/report.html"))
            _, _, md_raw, _ = http_request(srv.url(f"/api/audits/{audit['audit_id']}/report.md"))
            self.assertIn(snippet, html_raw.decode("utf-8"))
            self.assertIn(snippet, md_raw.decode("utf-8"))


# ===========================================================================
# Feature 11: White-Label HTML/Print-PDF, Markdown & ZIP Report Exporter (5 tests)
# ===========================================================================

class TestTier1Feature11Reports(unittest.TestCase):
    def test_f11_html_report_structure_and_print_css(self) -> None:
        with FixtureSite("optimal_site") as site, CiteReadyServer() as srv:
            _, _, audit = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            st, hdrs, raw, _ = http_request(srv.url(f"/api/audits/{audit['audit_id']}/report.html"))
            self.assertEqual(st, 200)
            self.assertIn("text/html", hdrs.get("content-type", "").lower())
            html = raw.decode("utf-8")
            self.assertIn("@media print", html)
            self.assertIn(str(audit["overall_score"]), html)
            self.assertIn(site.base_url, html)
            for placeholder in ("TODO", "TBD", "Lorem ipsum", "[INSERT"):
                self.assertNotIn(placeholder, html)

    def test_f11_html_report_wcag_disclaimer(self) -> None:
        with FixtureSite("optimal_site") as site, CiteReadyServer() as srv:
            _, _, audit = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            _, _, raw, _ = http_request(srv.url(f"/api/audits/{audit['audit_id']}/report.html"))
            assert_wcag_triage_disclaimer(raw.decode("utf-8"))

    def test_f11_markdown_report_structure(self) -> None:
        with FixtureSite("optimal_site") as site, CiteReadyServer() as srv:
            _, _, audit = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            st, _, raw, _ = http_request(srv.url(f"/api/audits/{audit['audit_id']}/report.md"))
            self.assertEqual(st, 200)
            md = raw.decode("utf-8")
            self.assertTrue(md.lstrip().startswith("#"))
            self.assertIn(site.base_url, md)
            self.assertIn(str(audit["overall_score"]), md)
            assert_wcag_triage_disclaimer(md)

    def test_f11_fixpack_zip_contents(self) -> None:
        with FixtureSite("law_firm_smb_site") as site, CiteReadyServer() as srv:
            _, _, audit = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            st, hdrs, raw_zip, _ = http_request(srv.url(f"/api/audits/{audit['audit_id']}/fixpack.zip"))
            self.assertEqual(st, 200)
            self.assertIn("zip", hdrs.get("content-type", "").lower())
            with zipfile.ZipFile(io.BytesIO(raw_zip)) as zf:
                self.assertIsNone(zf.testzip())
                names = zf.namelist()
                llms_name = next(n for n in names if "llms.txt" in n)
                robots_name = next(n for n in names if "robots" in n)
                jsonld_name = next(n for n in names if "jsonld" in n or "schema" in n)
                self.assertIn("Harborview Law Group", zf.read(llms_name).decode("utf-8"))
                self.assertIn("Allow: /", zf.read(robots_name).decode("utf-8"))
                parsed_ld = _extract_json_ld_from_html_snippet(zf.read(jsonld_name).decode("utf-8"))
                self.assertIn("schema.org", json.dumps(parsed_ld))

    def test_f11_whitelabel_brand_customization(self) -> None:
        with FixtureSite("law_firm_smb_site") as site, CiteReadyServer() as srv:
            st_p, _, _ = http_json(
                srv.url("/api/brand-profile"),
                method="PUT",
                payload={
                    "agency_name": "Meridian Search Partners",
                    "primary_color": "#1E3A8A",
                    "logo_url": "https://meridian.test/brand-logo.png",
                    "cta_text": "Schedule Remediation Sprint",
                    "cta_url": "https://meridian.test/book",
                },
            )
            self.assertEqual(st_p, 200)
            _, _, audit = http_json(srv.url("/api/audits"), method="POST", payload={"url": site.url("/")})
            _, _, html_raw, _ = http_request(srv.url(f"/api/audits/{audit['audit_id']}/report.html"))
            _, _, md_raw, _ = http_request(srv.url(f"/api/audits/{audit['audit_id']}/report.md"))
            html = html_raw.decode("utf-8")
            md = md_raw.decode("utf-8")
            for text in (html, md):
                self.assertIn("Meridian Search Partners", text)
                self.assertIn("Schedule Remediation Sprint", text)
            self.assertIn("#1E3A8A", html)
            self.assertIn("https://meridian.test/brand-logo.png", html)


# ===========================================================================
# Feature 12: Conversion Landing Page & Free 3-Check Preview (5 tests)
# ===========================================================================

class TestTier1Feature12LandingAndPreview(unittest.TestCase):
    def test_f12_landing_page_serves_clean_html(self) -> None:
        with CiteReadyServer() as srv:
            st, hdrs, raw, _ = http_request(srv.url("/"))
            self.assertEqual(st, 200)
            self.assertIn("text/html", hdrs.get("content-type", "").lower())
            html = raw.decode("utf-8")
            self.assertIn("<html lang=", html)
            self.assertIn("CiteReady", html)
            for placeholder in ("TODO", "TBD", "Lorem ipsum", "[Your Name]", "[INSERT"):
                self.assertNotIn(placeholder, html)

    def test_f12_landing_page_pricing_tiers(self) -> None:
        with CiteReadyServer() as srv:
            _, _, raw, _ = http_request(srv.url("/"))
            html = raw.decode("utf-8")
            for price in ("$149", "$299", "$49", "$99", "$199"):
                self.assertIn(price, html)

    def test_f12_landing_page_wcag_disclaimer_and_forms(self) -> None:
        with CiteReadyServer() as srv:
            _, _, raw, _ = http_request(srv.url("/"))
            html = raw.decode("utf-8")
            self.assertTrue("wcag" in html.lower() or "accessibility" in html.lower())
            self.assertIn("/api/preview-scan", html)
            self.assertIn("/api/checkout/sessions", html)
            self.assertIn("<input", html.lower())

    def test_f12_preview_scan_optimal_site(self) -> None:
        with FixtureSite("optimal_site") as site, CiteReadyServer() as srv:
            st, _, data = http_json(
                srv.url("/api/preview-scan"),
                method="POST",
                payload={"url": site.url("/")},
            )
            self.assertEqual(st, 200)
            self.assertIsInstance(data, dict)
            checks = data.get("checks") or data.get("preview_checks") or []
            self.assertEqual(len(checks), 3)
            self.assertTrue(any(c.get("status") == "pass" for c in checks))

    def test_f12_preview_scan_law_firm_flags_real_defects(self) -> None:
        with FixtureSite("optimal_site") as opt, FixtureSite("law_firm_smb_site") as law, CiteReadyServer() as srv:
            _, _, r_opt = http_json(srv.url("/api/preview-scan"), method="POST", payload={"url": opt.url("/")})
            st, _, r_law = http_json(srv.url("/api/preview-scan"), method="POST", payload={"url": law.url("/")})
            self.assertEqual(st, 200)
            checks = r_law.get("checks") or r_law.get("preview_checks") or []
            self.assertEqual(len(checks), 3)
            self.assertTrue(any(c.get("status") in ("warn", "fail") for c in checks))
            if "overall_score" in r_opt and "overall_score" in r_law:
                self.assertGreater(r_opt["overall_score"], r_law["overall_score"])


# ===========================================================================
# Feature 13: Agency Web Dashboard & Entitlement-Gated Full Audit (5 tests)
# ===========================================================================

class TestTier1Feature13Dashboard(unittest.TestCase):
    def test_f13_dashboard_serves_html(self) -> None:
        with CiteReadyServer() as srv:
            st, hdrs, raw, _ = http_request(srv.url("/app"))
            self.assertEqual(st, 200)
            self.assertIn("text/html", hdrs.get("content-type", "").lower())
            html = raw.decode("utf-8")
            self.assertIn("CiteReady", html)
            self.assertIn("/api/audits", html)
            self.assertIn("/api/brand-profile", html)
            self.assertIn("/api/leads", html)
            for placeholder in ("TODO", "TBD", "Lorem ipsum", "[INSERT"):
                self.assertNotIn(placeholder, html)

    def test_f13_full_audit_create_and_retrieve(self) -> None:
        with FixtureSite("optimal_site") as site, CiteReadyServer() as srv:
            st, _, created = http_json(
                srv.url("/api/audits"),
                method="POST",
                payload={"url": site.url("/"), "email": "agency@example.test", "deep": False},
            )
            self.assertEqual(st, 201)
            for key in ("audit_id", "overall_score", "grade", "pillar_scores", "checks", "executive_summary", "disclaimer"):
                self.assertIn(key, created)
            self.assertEqual(created["summary_mode"], "deterministic")
            st2, _, fetched = http_json(srv.url(f"/api/audits/{created['audit_id']}"))
            self.assertEqual(st2, 200)
            self.assertEqual(fetched["audit_id"], created["audit_id"])

    def test_f13_brand_profile_roundtrip(self) -> None:
        with CiteReadyServer() as srv:
            st, _, updated = http_json(
                srv.url("/api/brand-profile"),
                method="PUT",
                payload={"agency_name": "Harbor Growth Co", "primary_color": "#2563EB"},
            )
            self.assertEqual(st, 200)
            self.assertEqual(updated["agency_name"], "Harbor Growth Co")
            st_g, _, fetched = http_json(srv.url("/api/brand-profile"))
            self.assertEqual(st_g, 200)
            self.assertEqual(fetched["agency_name"], "Harbor Growth Co")

    def test_f13_entitlements_and_simulator_flow(self) -> None:
        with CiteReadyServer() as srv:
            _, _, before = http_json(srv.url("/api/entitlements?email=new@agency.test"))
            self.assertFalse(_is_entitled(before))
            st_c, _, sess = http_json(
                srv.url("/api/checkout/sessions"),
                method="POST",
                payload={"plan_id": "agency_pro_monthly", "email": "new@agency.test"},
            )
            self.assertEqual(st_c, 201)
            self.assertEqual(sess["mode"], "local_simulator")
            st_s, _, _ = http_json(
                srv.url("/api/checkout/simulate-complete"),
                method="POST",
                payload={"session_id": sess["session_id"]},
            )
            self.assertEqual(st_s, 200)
            _, _, after = http_json(srv.url("/api/entitlements?email=new@agency.test"))
            self.assertTrue(_is_entitled(after, "agency_pro_monthly"))

    def test_f13_billing_portal_session(self) -> None:
        with CiteReadyServer() as srv:
            st, _, data = http_json(
                srv.url("/api/billing/portal"),
                method="POST",
                payload={"customer_id": "cus_sim_123"},
            )
            self.assertEqual(st, 200)
            self.assertTrue(data.get("url") or data.get("portal_url"))


# ===========================================================================
# Feature 14: Embeddable Lead-Capture Audit Widget (5 tests)
# ===========================================================================

class TestTier1Feature14EmbedWidget(unittest.TestCase):
    def test_f14_widget_html_serves_cleanly(self) -> None:
        with CiteReadyServer() as srv:
            st, hdrs, raw, _ = http_request(srv.url("/widget"))
            self.assertEqual(st, 200)
            self.assertIn("text/html", hdrs.get("content-type", "").lower())
            html = raw.decode("utf-8")
            self.assertIn("/api/widget/lead", html)
            self.assertIn("<input", html.lower())

    def test_f14_widget_js_serves_valid_script(self) -> None:
        with CiteReadyServer() as srv:
            st, hdrs, raw, _ = http_request(srv.url("/widget.js"))
            self.assertEqual(st, 200)
            self.assertIn("javascript", hdrs.get("content-type", "").lower())
            js = raw.decode("utf-8")
            self.assertTrue(len(js.strip()) > 30)
            self.assertTrue("/widget" in js or "/api/widget/lead" in js)

    def test_f14_widget_lead_capture_returns_real_scorecard(self) -> None:
        with FixtureSite("law_firm_smb_site") as site, CiteReadyServer() as srv:
            st, _, data = http_json(
                srv.url("/api/widget/lead"),
                method="POST",
                payload={
                    "url": site.url("/"),
                    "email": "partner@harborviewlaw.test",
                    "agency_slug": "northstar",
                },
            )
            self.assertEqual(st, 201)
            self.assertTrue(data.get("lead_id"))
            self.assertIn("overall_score", data)

    def test_f14_leads_endpoint_lists_captured_leads(self) -> None:
        with FixtureSite("law_firm_smb_site") as site, CiteReadyServer() as srv:
            http_json(
                srv.url("/api/widget/lead"),
                method="POST",
                payload={"url": site.url("/"), "email": "partner@harborviewlaw.test", "agency_slug": "northstar"},
            )
            st, _, leads = http_json(srv.url("/api/leads"))
            self.assertEqual(st, 200)
            serialized = json.dumps(leads)
            self.assertIn("partner@harborviewlaw.test", serialized)
            self.assertIn(site.base_url, serialized)

    def test_f14_widget_score_differentiates_sites(self) -> None:
        with FixtureSite("optimal_site") as opt, FixtureSite("law_firm_smb_site") as law, CiteReadyServer() as srv:
            _, _, r_opt = http_json(
                srv.url("/api/widget/lead"),
                method="POST",
                payload={"url": opt.url("/"), "email": "a@opt.test"},
            )
            _, _, r_law = http_json(
                srv.url("/api/widget/lead"),
                method="POST",
                payload={"url": law.url("/"), "email": "b@law.test"},
            )
            self.assertGreater(r_opt["overall_score"], r_law["overall_score"])


# ===========================================================================
# Feature 15: Unified CLI (`python3 -m citeready`) (7 tests)
# ===========================================================================

class TestTier1Feature15UnifiedCli(unittest.TestCase):
    def test_f15_help_lists_all_5_subcommands(self) -> None:
        proc = run_cli(["--help"])
        self.assertEqual(proc.returncode, 0)
        combined = proc.stdout + proc.stderr
        for subcmd in ("serve", "scan", "batch-outreach", "verify-webhook", "export-report"):
            self.assertIn(subcmd, combined)

    def test_f15_serve_starts_and_terminates_cleanly(self) -> None:
        with CiteReadyServer() as srv:
            st, _, health = http_json(srv.url("/api/health"))
            self.assertEqual(st, 200)
            self.assertEqual(health["status"], "ok")
            self.assertEqual(health["stripe_mode"], "local_simulator")
            self.assertEqual(health["ai_mode"], "deterministic")

    def test_f15_scan_json_output(self) -> None:
        with FixtureSite("optimal_site") as site, tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "out"
            out_dir.mkdir()
            proc = run_cli(
                ["scan", site.url("/"), "--allow-private", "--out-dir", str(out_dir), "--format", "json"],
                db_path=str(Path(tmp) / "scan.db"),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            files = list(out_dir.rglob("*.json"))
            data = json.loads(files[0].read_text(encoding="utf-8") if files else proc.stdout)
            self.assertIn("audit_id", data)
            self.assertEqual(set(data["pillar_scores"].keys()), {"geo", "seo", "conversion", "wcag"})
            assert_wcag_triage_disclaimer(data["disclaimer"])

    def test_f15_scan_md_and_html_formats(self) -> None:
        with FixtureSite("optimal_site") as site, tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "scan_formats.db")
            for fmt in ("md", "html"):
                out_dir = Path(tmp) / f"out_{fmt}"
                out_dir.mkdir()
                proc = run_cli(
                    ["scan", site.url("/"), "--allow-private", "--out-dir", str(out_dir), "--format", fmt],
                    db_path=db_path,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                matched = list(out_dir.rglob(f"*.{fmt}"))
                self.assertTrue(matched, f"Expected .{fmt} file in {out_dir}")
                text = matched[0].read_text(encoding="utf-8")
                self.assertIn(site.base_url, text)
                assert_wcag_triage_disclaimer(text)

    def test_f15_batch_outreach_cli_runs_cleanly(self) -> None:
        with FixtureSite("law_firm_smb_site") as law, FixtureSite("optimal_site") as opt, tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "prospects.csv"
            csv_path.write_text(
                "url,email,business_name\n"
                f"{law.url('/')},partner@harborviewlaw.test,Harborview Law\n"
                f"{opt.url('/')},growth@apexcloud.test,ApexCloud Analytics\n",
                encoding="utf-8",
            )
            out_dir = Path(tmp) / "outreach"
            proc = run_cli(
                ["batch-outreach", "--csv", str(csv_path), "--out-dir", str(out_dir), "--allow-private"],
                db_path=str(Path(tmp) / "batch.db"),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(list(out_dir.rglob("*.eml")))
            self.assertTrue(list(out_dir.rglob("*.html")))
            self.assertTrue(list(out_dir.rglob("*.md")))

    def test_f15_verify_webhook_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "evt.json"
            raw = b'{"id":"evt_1","type":"invoice.payment_succeeded","data":{"object":{}}}'
            p.write_bytes(raw)
            sig = sign_stripe_webhook(raw, DEFAULT_WEBHOOK_SECRET)
            ok = run_cli(["verify-webhook", "--payload", str(p), "--signature", sig, "--secret", DEFAULT_WEBHOOK_SECRET])
            self.assertEqual(ok.returncode, 0)
            bad = run_cli(["verify-webhook", "--payload", str(p), "--signature", sig, "--secret", "whsec_wrong"])
            self.assertNotEqual(bad.returncode, 0)

    def test_f15_export_report_html_md_zip(self) -> None:
        with FixtureSite("law_firm_smb_site") as site, tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "export.db")
            scan_dir = Path(tmp) / "scan"
            scan_dir.mkdir()
            proc = run_cli(
                ["scan", site.url("/"), "--allow-private", "--out-dir", str(scan_dir), "--format", "json"],
                db_path=db_path,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            files = list(scan_dir.rglob("*.json"))
            audit_id = json.loads(files[0].read_text(encoding="utf-8") if files else proc.stdout)["audit_id"]

            for fmt, ext in (("html", "html"), ("md", "md"), ("zip", "zip")):
                out_path = Path(tmp) / f"report.{ext}"
                exp = run_cli(
                    ["export-report", "--audit-id", audit_id, "--format", fmt, "--out", str(out_path)],
                    db_path=db_path,
                )
                self.assertEqual(exp.returncode, 0, exp.stderr)
                self.assertTrue(out_path.exists())
                self.assertGreater(out_path.stat().st_size, 0)
                if fmt == "zip":
                    with zipfile.ZipFile(out_path) as zf:
                        self.assertIsNone(zf.testzip())
                        names = zf.namelist()
                        self.assertTrue(any("llms.txt" in n for n in names))
                        self.assertTrue(any("robots" in n for n in names))


# ===========================================================================
# Feature 16: Batch Prospect Scanner & Gmail Outreach Draft Generator (6 tests)
# ===========================================================================

class TestTier1Feature16BatchOutreach(unittest.TestCase):
    def _run_batch(self, tmp: str) -> tuple:
        law = FixtureSite("law_firm_smb_site")
        opt = FixtureSite("optimal_site")
        waf = FixtureSite("waf_403_site")
        with law, opt, waf:
            csv_path = Path(tmp) / "prospects.csv"
            csv_path.write_text(
                "url,email,business_name\n"
                f"{opt.url('/')},growth@apexcloud.test,ApexCloud Analytics\n"
                f"{law.url('/')},partner@harborviewlaw.test,Harborview Law Group\n"
                f"{waf.url('/')},security@blockedwaf.test,Blocked WAF Corp\n",
                encoding="utf-8",
            )
            out_dir = Path(tmp) / "out"
            proc = run_cli(
                ["batch-outreach", "--csv", str(csv_path), "--out-dir", str(out_dir), "--allow-private"],
                db_path=str(Path(tmp) / "batch16.db"),
            )
            return proc, out_dir

    def test_f16_csv_ingestion_and_batch_execution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proc, out_dir = self._run_batch(tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(out_dir.exists())

    def test_f16_opportunity_score_ranking_and_waf_flagging(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proc, out_dir = self._run_batch(tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            ranked_candidates = []
            for pat in ("*rank*", "*summary*", "*opportunity*", "*prospect*", "*index*"):
                for ext in (".json", ".csv", ".md"):
                    ranked_candidates.extend(
                        f for f in out_dir.rglob(f"{pat}{ext}") if f.is_file()
                    )
            if not ranked_candidates:
                for ext in (".json", ".csv"):
                    ranked_candidates.extend(f for f in out_dir.rglob(f"*{ext}") if f.is_file())
            seen_paths = []
            for cand in ranked_candidates:
                if cand not in seen_paths:
                    seen_paths.append(cand)
            ranking_text = "\n".join(f.read_text(encoding="utf-8", errors="ignore") for f in seen_paths)
            if "Harborview" not in ranking_text or "ApexCloud" not in ranking_text:
                ranking_text = (ranking_text + "\n" + proc.stdout).strip()
            self.assertTrue(ranking_text, "Expected ranking/summary output in batch-outreach out_dir or stdout")
            self.assertIn("Harborview", ranking_text)
            self.assertIn("ApexCloud", ranking_text)
            self.assertTrue("403" in ranking_text or "waf" in ranking_text.lower())
            law_pos = ranking_text.find("Harborview")
            opt_pos = ranking_text.find("ApexCloud")
            self.assertNotEqual(law_pos, -1)
            self.assertNotEqual(opt_pos, -1)
            self.assertLess(law_pos, opt_pos, "Higher-opportunity broken SMB should rank before optimal_site")

    def test_f16_eml_rfc2822_validity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proc, out_dir = self._run_batch(tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            eml_files = list(out_dir.rglob("*.eml"))
            self.assertGreaterEqual(len(eml_files), 2)
            for eml in eml_files:
                msg = email.message_from_bytes(eml.read_bytes())
                self.assertTrue(msg.get("To"))
                self.assertTrue(msg.get("Subject"))

    def test_f16_html_inline_css_and_no_markdown_tables(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proc, out_dir = self._run_batch(tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            html_files = list(out_dir.rglob("*.html"))
            self.assertGreaterEqual(len(html_files), 2)
            for hf in html_files:
                text = hf.read_text(encoding="utf-8")
                self.assertIn("style=", text)
                self.assertNotIn("| --- |", text)

    def test_f16_md_drafts_cite_verified_site_defects(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proc, out_dir = self._run_batch(tmp)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            md_files = [f for f in out_dir.rglob("*.md") if "rank" not in f.name.lower() and "summary" not in f.name.lower()]
            self.assertTrue(md_files)
            law_drafts = [f.read_text(encoding="utf-8") for f in md_files if "Harborview" in f.read_text(encoding="utf-8")]
            self.assertTrue(law_drafts)
            body = law_drafts[0].lower()
            defect_hits = sum(
                1 for kw in ("gptbot", "claudebot", "robots.txt", "llms.txt", "json-ld", "alt", "hsts", "canonical") if kw in body
            )
            self.assertGreaterEqual(defect_hits, 2)

    def test_f16_create_gmail_drafts_sh_safety_and_syntax(self) -> None:
        script = PROJECT_ROOT / "launch" / "create_gmail_drafts.sh"
        self.assertTrue(script.exists(), "launch/create_gmail_drafts.sh must exist")
        bash_check = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
        self.assertEqual(bash_check.returncode, 0, bash_check.stderr)
        content = script.read_text(encoding="utf-8")
        self.assertIn("gmail mutate create-draft", content)
        for forbidden in (
            "mutate send",
            "send-draft",
            "send-with-attachment",
            "mutate reply",
            "mutate forward",
            "delete-draft",
            "smtplib",
            "sendmail",
            "AGY_UNATTENDED",
        ):
            self.assertNotIn(forbidden, content)


# ===========================================================================
# Feature 17: Complete Zero-Placeholder Launch & Commercial Pack (7 tests)
# ===========================================================================

class TestTier1Feature17LaunchPack(unittest.TestCase):
    def test_f17_required_launch_directories_and_files_exist(self) -> None:
        launch = PROJECT_ROOT / "launch"
        for rel in ("emails", "social", "docs", "creatives", "sample_prospects.csv", "create_gmail_drafts.sh"):
            target = launch / rel
            self.assertTrue(target.exists(), f"Missing {target}")
            if target.is_file():
                self.assertGreater(target.stat().st_size, 0)
            else:
                self.assertTrue(list(target.iterdir()), f"Empty directory {target}")

    def test_f17_emails_templates_smb_and_agency(self) -> None:
        emails_dir = PROJECT_ROOT / "launch" / "emails"
        files = list(emails_dir.rglob("*"))
        combined = "\n".join(f.read_text(encoding="utf-8", errors="ignore") for f in files if f.is_file())
        self.assertIn("$149", combined)
        self.assertIn("$99", combined)
        self.assertTrue(any(f.suffix == ".html" for f in files))
        self.assertTrue(any(f.suffix == ".md" for f in files))
        for hf in [f for f in files if f.suffix == ".html"]:
            self.assertIn("style=", hf.read_text(encoding="utf-8"))

    def test_f17_social_launch_posts_all_channels(self) -> None:
        social_dir = PROJECT_ROOT / "launch" / "social"
        combined = "\n".join(
            f.read_text(encoding="utf-8", errors="ignore") for f in social_dir.rglob("*") if f.is_file()
        ).lower()
        for channel in ("product hunt", "linkedin", "reddit"):
            self.assertIn(channel, combined)
        self.assertTrue("twitter" in combined or "x " in combined or "/x" in combined or "x/" in combined or "thread" in combined)

    def test_f17_docs_gdocs_clean_markdown(self) -> None:
        docs_dir = PROJECT_ROOT / "launch" / "docs"
        md_files = list(docs_dir.rglob("*.md"))
        self.assertGreaterEqual(len(md_files), 2)
        for mf in md_files:
            text = mf.read_text(encoding="utf-8")
            self.assertNotIn("<div", text.lower())
            self.assertNotIn("<table", text.lower())

    def test_f17_creatives_canva_specs_and_svg_xml(self) -> None:
        creatives_dir = PROJECT_ROOT / "launch" / "creatives"
        svgs = list(creatives_dir.rglob("*.svg"))
        self.assertTrue(svgs, "Expected SVG creative templates")
        for svg in svgs:
            ET.parse(str(svg))
        csvs = list(creatives_dir.rglob("*.csv"))
        self.assertTrue(csvs, "Expected Canva CSV copy matrix")
        for cf in csvs:
            with cf.open("r", encoding="utf-8", newline="") as fh:
                rows = list(csv.DictReader(fh))
                self.assertGreaterEqual(len(rows), 1)
        combined = "\n".join(
            f.read_text(encoding="utf-8", errors="ignore") for f in creatives_dir.rglob("*") if f.is_file()
        )
        for dim in ("1200x627", "1080x1350", "1080x1920", "1920x1080"):
            self.assertIn(dim, combined)

    def test_f17_sample_prospects_csv_schema(self) -> None:
        csv_path = PROJECT_ROOT / "launch" / "sample_prospects.csv"
        with csv_path.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            rows = list(reader)
            self.assertGreaterEqual(len(rows), 3)
            self.assertIn("url", [h.lower() for h in (reader.fieldnames or [])])
            self.assertIn("email", [h.lower() for h in (reader.fieldnames or [])])

    def test_f17_zero_placeholder_global_sweep(self) -> None:
        launch_dir = PROJECT_ROOT / "launch"
        forbidden_re = re.compile(
            r"(\bTODO\b|\bTBD\b|\bFIXME\b|\[INSERT|\[YOUR[ _]|<YOUR_|LOREM IPSUM|YOUR_COMPANY_HERE|\[COMPANY|\[NAME\]|\[URL\]|\[EMAIL\]|coming soon|\{\{)",
            re.IGNORECASE,
        )
        example_re = re.compile(r"example\.com", re.IGNORECASE)
        hits = []
        for f in launch_dir.rglob("*"):
            if f.is_file() and f.suffix.lower() in (".md", ".html", ".txt", ".csv", ".svg", ".sh"):
                rel = f.relative_to(launch_dir).as_posix()
                text = f.read_text(encoding="utf-8", errors="ignore")
                m = forbidden_re.search(text)
                if m:
                    hits.append(f"{f.relative_to(PROJECT_ROOT)}: {m.group(0)!r}")
                if rel.startswith(("emails/", "creatives/")) or rel == "sample_prospects.csv":
                    m_ex = example_re.search(text)
                    if m_ex:
                        hits.append(f"{f.relative_to(PROJECT_ROOT)}: {m_ex.group(0)!r}")
        self.assertEqual(hits, [], f"Placeholder tokens found in launch/: {hits}")


# ===========================================================================
# Feature 18: Monetization Model & Manual Launch Guide (5 tests)
# ===========================================================================

class TestTier1Feature18MonetizationAndGuide(unittest.TestCase):
    def test_f18_monetization_md_pricing_and_wcag_disclaimer(self) -> None:
        path = PROJECT_ROOT / "MONETIZATION.md"
        text = path.read_text(encoding="utf-8")
        for price in ("$149", "$299", "$49", "$99", "$199"):
            self.assertIn(price, text)
        assert_wcag_triage_disclaimer(text)

    def test_f18_monetization_md_verifiable_market_evidence_urls(self) -> None:
        text = (PROJECT_ROOT / "MONETIZATION.md").read_text(encoding="utf-8")
        canonical_domains = (
            "firstpagesage.com",
            "instantpress.co",
            "peec.ai",
            "otterly.ai",
            "seoptimer.com",
            "mywebaudit.com",
            "vendasta.com",
            "conversionscore.ai",
            "beleaded.com",
            "levelaccess.com",
            "equalweb.com",
        )
        matched = [d for d in canonical_domains if d in text]
        self.assertGreaterEqual(len(matched), 6, f"Only matched {matched} in MONETIZATION.md")

    def test_f18_launch_guide_manual_steps_and_safety(self) -> None:
        text = (PROJECT_ROOT / "LAUNCH_GUIDE.md").read_text(encoding="utf-8")
        lower = text.lower()
        for topic in ("stripe", "gmail", "docs", "canva", "gemini", "rasoliver17@gmail.com"):
            self.assertIn(topic, lower)

    def test_f18_env_example_completeness_and_zero_secrets(self) -> None:
        text = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
        for key in (
            "PORT",
            "HOST",
            "CITEREADY_DB_PATH",
            "STRIPE_SECRET_KEY",
            "STRIPE_WEBHOOK_SECRET",
            "APP_BASE_URL",
            "GEMINI_API_KEY",
            "ALLOW_PRIVATE_NETWORKS",
        ):
            self.assertIn(key, text)
        for real_prefix in ("sk_live_", "rk_live_", "AIzaSy"):
            self.assertNotIn(real_prefix, text)

    def test_f18_readme_and_requirements_txt(self) -> None:
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("CiteReady", readme)
        self.assertIn("python3 -m unittest discover -s tests", readme)
        self.assertIn("python3 -m unittest discover -s e2e_tests", readme)
        reqs = (PROJECT_ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn("stdlib", reqs.lower())


if __name__ == "__main__":
    unittest.main()
