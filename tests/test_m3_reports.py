from __future__ import annotations

import io
import os
import sys
import unittest
import zipfile

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
)

from citeready.models import (  # noqa: E402
    WCAG_TRIAGE_DISCLAIMER,
    AuditResult,
    CheckItem,
    FixPack,
)
from citeready.reports import (  # noqa: E402
    build_fixpack_zip,
    normalize_brand_profile,
    render_html_report,
    render_markdown_report,
    sanitize_hex_color,
    sanitize_safe_url,
)


def _sample_audit(*, summary: str = "") -> AuditResult:
    exec_summary = summary or (
        "CiteReady audit of https://cafe-kobenhavn.example/ — Café København scored 78/100 "
        "(Grade C) across GEO, SEO, Conversion, and WCAG triage."
    )
    return AuditResult(
        audit_id="aud_test_m3_001",
        url="https://cafe-kobenhavn.example/",
        final_url="https://cafe-kobenhavn.example/",
        http_status=200,
        ttfb_ms=142,
        overall_score=78,
        grade="C",
        pillar_scores={"geo": 70, "seo": 85, "conversion": 80, "wcag": 75},
        checks=[
            CheckItem(
                id="geo_ai_robots",
                pillar="geo",
                title="AI Crawler Access in /robots.txt",
                status="warn",
                score=60,
                weight=0.22,
                evidence="GPTBot allowed; PerplexityBot not explicitly declared.",
                recommendation="Allow verified AI search crawlers in /robots.txt.",
            ),
            CheckItem(
                id="seo_title_meta",
                pillar="seo",
                title="<title> & <meta description> Quality",
                status="pass",
                score=95,
                weight=0.15,
                evidence="Title length 48 chars; description 140 chars.",
                recommendation="Maintain descriptive title and meta description.",
            ),
            CheckItem(
                id="conv_cta_contact",
                pillar="conversion",
                title="Above-Fold CTA, Lead Form & Contact Paths",
                status="pass",
                score=90,
                weight=0.25,
                evidence="Primary booking CTA and tel: link detected.",
                recommendation="Keep primary CTA prominent above the fold.",
            ),
            CheckItem(
                id="wcag_img_alt",
                pillar="wcag",
                title="Image alt Text Coverage (SC 1.1.1)",
                status="fail",
                score=30,
                weight=0.20,
                evidence="3 of 5 images missing alt attribute (<img src=hero.jpg>).",
                recommendation="Add descriptive alt attributes to all informative images.",
            ),
        ],
        top_defects=[
            "Image alt Text Coverage (SC 1.1.1): 3 of 5 images missing alt text",
            "Missing /llms.txt machine-readable summary",
        ],
        signals={"fetch_state": "ok"},
        fix_pack=FixPack(
            llms_txt="# Café København\n> Artisan coffee & ÆØÅ pastries.\n",
            robots_txt_patch="User-agent: GPTBot\nAllow: /\n",
            json_ld={"@context": "https://schema.org", "@type": "LocalBusiness", "name": "Café København"},
            json_ld_html='<script type="application/ld+json">\n{"@type":"LocalBusiness"}\n</script>',
        ),
        executive_summary=exec_summary,
        summary_mode="deterministic",
        disclaimer=WCAG_TRIAGE_DISCLAIMER,
        created_at="2026-11-27T07:30:00Z",
    )


class TestM3ReportsSecurity(unittest.TestCase):
    def test_sanitize_hex_color_accepts_valid_and_rejects_css_injection(self) -> None:
        self.assertEqual(sanitize_hex_color("#0f172a"), "#0f172a")
        self.assertEqual(sanitize_hex_color(" #abc "), "#abc")
        self.assertEqual(sanitize_hex_color("red; } body{display:none}", "#0F172A"), "#0F172A")
        self.assertEqual(sanitize_hex_color("#123456; background:url(x)", "#0F172A"), "#0F172A")
        self.assertEqual(sanitize_hex_color("rgb(0,0,0)", "#0F172A"), "#0F172A")

    def test_sanitize_safe_url_allows_http_https_relative_and_rejects_dangerous_schemes(self) -> None:
        self.assertEqual(sanitize_safe_url("https://agency.example/book"), "https://agency.example/book")
        self.assertEqual(sanitize_safe_url("http://agency.example/logo.png"), "http://agency.example/logo.png")
        self.assertEqual(sanitize_safe_url("/assets/logo.png"), "/assets/logo.png")
        for bad in (
            "javascript:alert(1)",
            "  JaVaScRiPt:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "vbscript:msgbox(1)",
            "file:///etc/passwd",
            "blob:https://example.com/123",
            "//evil.example/phish",
            "https://example.com/\\bad",
            "https://example.com/\nbad",
        ):
            self.assertEqual(sanitize_safe_url(bad), "", f"Expected rejection for {bad!r}")

    def test_normalize_brand_profile_supports_brand_color_alias(self) -> None:
        brand = normalize_brand_profile(
            {"agency_name": "Nordic Studio", "brand_color": "#112233"}
        )
        self.assertEqual(brand["agency_name"], "Nordic Studio")
        self.assertEqual(brand["primary_color"], "#112233")


class TestM3HtmlMarkdownAndZipReports(unittest.TestCase):
    def test_html_report_accepts_audit_result_and_dict_and_preserves_utf8(self) -> None:
        audit = _sample_audit()
        brand = {
            "agency_name": "Nordic Digital — København",
            "brand_color": "#123456",
            "accent_color": "#0ea5e9",
            "logo_url": "https://nordic.example/logo.png",
            "cta_text": "Book Your Fix Session",
            "cta_url": "https://nordic.example/book",
            "contact_email": "hello@nordic.example",
        }
        html_from_obj = render_html_report(audit, brand)
        html_from_dict = render_html_report(audit.to_dict(), brand)

        self.assertEqual(html_from_obj, html_from_dict)
        self.assertIn("<!DOCTYPE html>", html_from_obj)
        self.assertIn("@media print", html_from_obj)
        self.assertIn("print-color-adjust: exact", html_from_obj)
        self.assertIn("break-inside: avoid", html_from_obj)
        self.assertIn("--brand-primary: #123456;", html_from_obj)
        self.assertIn("Nordic Digital — København", html_from_obj)
        self.assertIn("https://nordic.example/logo.png", html_from_obj)
        self.assertIn('href="https://nordic.example/book"', html_from_obj)
        # Raw UTF-8 prefix preserved without HTML-entity mangling
        self.assertIn(audit.executive_summary[:40], html_from_obj)
        self.assertIn("Café København", html_from_obj)
        self.assertIn("30-40%", html_from_obj)
        self.assertIn("triage", html_from_obj.lower())
        for bad_tok in ("{{", "Lorem ipsum", "TODO", "TBD", "NaN"):
            self.assertNotIn(bad_tok, html_from_obj)

    def test_html_report_escapes_xss_and_strips_dangerous_urls(self) -> None:
        audit = _sample_audit()
        malicious_brand = {
            "agency_name": "<script>alert('xss')</script>",
            "primary_color": "red; } * { display:none }",
            "logo_url": "data:image/svg+xml,<svg onload=alert(1)>",
            "cta_text": "<img src=x onerror=alert(1)>",
            "cta_url": "javascript:alert(1)",
        }
        rendered = render_html_report(audit, malicious_brand)
        self.assertNotIn("<script>alert('xss')</script>", rendered)
        self.assertNotIn("<img src=x onerror=alert(1)>", rendered)
        self.assertNotIn("javascript:alert(1)", rendered)
        self.assertNotIn("data:image/svg+xml", rendered)
        self.assertNotIn("body{display:none}", rendered)
        self.assertIn("&lt;script&gt;alert(&#x27;xss&#x27;)&lt;/script&gt;", rendered)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", rendered)
        # Safe fallback primary color applied
        self.assertIn("--brand-primary: #0F172A;", rendered)

    def test_markdown_report_structure_disclaimer_and_url_sanitization(self) -> None:
        audit = _sample_audit()
        md = render_markdown_report(
            audit.to_dict(),
            {
                "agency_name": "CiteReady Pro",
                "cta_text": "Schedule [Audit] Review",
                "cta_url": "javascript:alert(1)",
            },
        )
        self.assertTrue(md.startswith("# CiteReady Pro — Website Readiness Audit Report"))
        self.assertIn("> **Accessibility Scope Disclaimer:**", md)
        self.assertIn("30-40%", md)
        self.assertIn(audit.executive_summary[:40], md)
        self.assertIn("| Pillar | Weight | Score |", md)
        self.assertIn("llms.txt", md)
        self.assertIn("robots.txt", md)
        self.assertIn("schema.jsonld.html", md)
        self.assertNotIn("javascript:alert(1)", md)

    def test_markdown_report_escapes_brand_html_and_link_delimiters_preserving_utf8(self) -> None:
        audit = _sample_audit()
        md = render_markdown_report(
            audit,
            {
                "agency_name": "<script>alert('xss')</script> Nordic — Café",
                "cta_text": "<img src=x onerror=alert(1)> Book [Now]",
                "cta_url": "https://nordic.example/book (slot 1)",
                "footer_note": "<script>bad()</script> Triage note",
            },
        )
        self.assertNotIn("<script>alert('xss')</script>", md)
        self.assertNotIn("<img src=x onerror=alert(1)>", md)
        self.assertNotIn("<script>bad()</script>", md)
        self.assertIn("&lt;script&gt;alert('xss')&lt;/script&gt; Nordic — Café", md)
        self.assertIn(
            "- [&lt;img src=x onerror=alert1&gt; Book Now](https://nordic.example/book%20%28slot%201%29)",
            md,
        )
        self.assertIn(audit.executive_summary[:40], md)
        self.assertIn("Café København", md)

        md_no_url = render_markdown_report(
            audit,
            {
                "agency_name": "Nordic",
                "cta_text": "<img src=x onerror=alert(1)>",
                "cta_url": "javascript:alert(1)",
            },
        )
        self.assertNotIn("<img src=x onerror=alert(1)>", md_no_url)
        self.assertIn("- &lt;img src=x onerror=alert(1)&gt;", md_no_url)

    def test_build_fixpack_zip_is_deterministic_valid_and_utf8(self) -> None:
        audit = _sample_audit()
        zip_a = build_fixpack_zip(audit)
        zip_b = build_fixpack_zip(audit.to_dict())
        self.assertEqual(zip_a, zip_b)

        with zipfile.ZipFile(io.BytesIO(zip_a), "r") as zf:
            self.assertIsNone(zf.testzip())
            self.assertEqual(
                sorted(zf.namelist()),
                ["llms.txt", "robots.txt", "schema.jsonld.html"],
            )
            self.assertIn("Café København", zf.read("llms.txt").decode("utf-8"))
            self.assertIn("User-agent: GPTBot", zf.read("robots.txt").decode("utf-8"))
            self.assertIn("application/ld+json", zf.read("schema.jsonld.html").decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
