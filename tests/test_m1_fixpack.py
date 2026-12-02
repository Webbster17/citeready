from __future__ import annotations

import json
import os
import sys
import unittest

_SRC_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from citeready.engine import run_audit
from citeready.fixpack import AI_BOTS, generate_fix_pack
from citeready.models import FixPack
from tests.test_m1_fixtures import LocalTestServer


class TestFixPackGenerator(unittest.TestCase):
    def test_llms_txt_tailored_from_real_metadata_no_placeholders(self) -> None:
        page_meta = {
            "final_url": "https://brightsmile.example/",
            "brand_name": "BrightSmile Dental",
            "description": "Family and cosmetic dentistry in downtown Austin with same-day emergency appointments.",
            "phones": ["+1-512-555-0148"],
            "emails": ["care@brightsmile.example"],
            "addresses": ["410 Congress Ave, Austin, TX 78701"],
            "headings": [(1, "Austin Family Dentistry"), (2, "Same-Day Crowns"), (2, "Invisalign Aligners")],
            "internal_links": [
                {"url": "https://brightsmile.example/services", "title": "Dental Services", "description": "Preventive and cosmetic treatments"},
                {"url": "https://brightsmile.example/pricing", "title": "New Patient Pricing"},
            ],
            "faqs": [
                {"question": "Do you take PPO insurance?", "answer": "Yes, we file claims directly with major PPO carriers."}
            ],
            "sitemap_url": "https://brightsmile.example/sitemap.xml",
        }
        fp = generate_fix_pack("https://brightsmile.example/", page_meta, [])
        self.assertIsInstance(fp, FixPack)
        self.assertIn("# BrightSmile Dental", fp.llms_txt)
        self.assertIn("+1-512-555-0148", fp.llms_txt)
        self.assertIn("care@brightsmile.example", fp.llms_txt)
        self.assertIn("[Dental Services](https://brightsmile.example/services)", fp.llms_txt)
        self.assertIn("Do you take PPO insurance?", fp.llms_txt)
        self.assertLessEqual(len(fp.llms_txt.encode("utf-8")), 50_000)

        for banned in ("Acme", "Lorem ipsum", "TODO", "[Insert"):
            self.assertNotIn(banned, fp.llms_txt)
            self.assertNotIn(banned, fp.robots_txt_patch)
            self.assertNotIn(banned, fp.json_ld_html)

    def test_llms_txt_sparse_fallback_uses_domain(self) -> None:
        fp = generate_fix_pack("https://www.northstar-plumbing.com/contact", {}, [])
        self.assertIn("# Northstar Plumbing", fp.llms_txt)
        self.assertIn("https://www.northstar-plumbing.com", fp.llms_txt)
        for banned in ("Acme", "Lorem ipsum", "TODO", "[Insert"):
            self.assertNotIn(banned, fp.llms_txt)

    def test_robots_txt_patch_empty_and_merge_disallowed(self) -> None:
        fp_empty = generate_fix_pack("https://site.test/", {}, [])
        for bot in AI_BOTS:
            self.assertIn(f"User-agent: {bot}\nAllow: /", fp_empty.robots_txt_patch)
        self.assertIn("Sitemap: https://site.test/sitemap.xml", fp_empty.robots_txt_patch)

        existing = "\n".join(
            [
                "User-agent: *",
                "Disallow: /wp-admin/",
                "",
                "User-agent: GPTBot",
                "Disallow: /",
                "",
                "User-agent: PerplexityBot",
                "Disallow: /",
                "",
                "Sitemap: https://site.test/custom-sitemap.xml",
            ]
        )
        fp_merged = generate_fix_pack(
            "https://site.test/",
            {"robots_txt": existing, "sitemap_url": "https://site.test/custom-sitemap.xml"},
            [],
        )
        self.assertIn("Disallow: /wp-admin/", fp_merged.robots_txt_patch)
        for bot in AI_BOTS:
            self.assertIn(f"User-agent: {bot}\nAllow: /", fp_merged.robots_txt_patch)
        self.assertNotIn("User-agent: GPTBot\nDisallow: /", fp_merged.robots_txt_patch)
        self.assertNotIn("User-agent: PerplexityBot\nDisallow: /", fp_merged.robots_txt_patch)
        self.assertEqual(fp_merged.robots_txt_patch.count("Sitemap: https://site.test/custom-sitemap.xml"), 1)

    def test_json_ld_organization_vs_localbusiness_and_faqpage(self) -> None:
        fp_org = generate_fix_pack("https://saas.example/", {"brand_name": "MetricFlow"}, [])
        types_org = [n.get("@type") for n in fp_org.json_ld["@graph"]]
        self.assertIn("Organization", types_org)
        self.assertIn("WebSite", types_org)
        self.assertNotIn("FAQPage", types_org)

        fp_local = generate_fix_pack(
            "https://clinic.example/",
            {
                "brand_name": "Peak Rehab",
                "phones": ["+1-303-555-0192"],
                "address": "200 Market St, Denver, CO",
                "opening_hours": ["Mo-Fr 08:00-18:00"],
                "faqs": [{"question": "Do I need a referral?", "answer": "No referral is needed for initial evaluation."}],
            },
            [],
        )
        types_local = [n.get("@type") for n in fp_local.json_ld["@graph"]]
        self.assertIn("LocalBusiness", types_local)
        self.assertIn("WebSite", types_local)
        self.assertIn("FAQPage", types_local)
        local_node = [n for n in fp_local.json_ld["@graph"] if n.get("@type") == "LocalBusiness"][0]
        self.assertEqual(local_node["telephone"], "+1-303-555-0192")
        self.assertEqual(local_node["address"]["@type"], "PostalAddress")

    def test_json_ld_html_escapes_script_breakout_xss(self) -> None:
        malicious_meta = {
            "brand_name": "Evil </script><script>alert(1)</script> Co",
            "description": "Test <!-- comment --> & more </script>",
            "faqs": [
                {
                    "question": "Can </script><img onerror=alert(1)> break out?",
                    "answer": "No & </script> stays escaped.",
                }
            ],
        }
        fp = generate_fix_pack("https://safe.example/", malicious_meta, [])
        html_out = fp.json_ld_html
        self.assertTrue(html_out.startswith('<script type="application/ld+json">'))
        self.assertTrue(html_out.rstrip().endswith("</script>"))
        self.assertEqual(html_out.lower().count("</script"), 1)
        self.assertNotIn("<!--", html_out)

        inner = html_out[len('<script type="application/ld+json">') : -len("</script>")].strip()
        parsed = json.loads(inner)
        self.assertEqual(parsed, fp.json_ld)

    def test_end_to_end_run_audit_produces_tailored_fixpack(self) -> None:
        html = """<!doctype html>
<html lang="en">
<head>
  <title>Summit Roofing | Denver Storm &amp; Roof Repair</title>
  <meta name="description" content="Licensed Denver roofing contractor specializing in hail inspection and metal roof replacement.">
  <meta name="viewport" content="width=device-width, initial-scale=1">
</head>
<body>
  <main>
    <h1>Denver Residential &amp; Commercial Roofing</h1>
    <p>Summit Roofing provides same-day roof inspections, insurance documentation, and Class 4 impact-resistant shingle installations across Denver.</p>
    <a href="/inspections">Free Roof Inspection</a>
    <a href="tel:+13035550111">Call (303) 555-0111</a>
    <a href="mailto:hello@summitroof.example">hello@summitroof.example</a>
    <h2>How long does a typical roof replacement take?</h2>
    <p>Most residential roof replacements in the Denver metro area are completed cleanly in one to two days including full magnetic nail cleanup.</p>
  </main>
</body>
</html>"""
        routes = {
            "/": (200, {"Content-Type": "text/html; charset=utf-8"}, html),
            "/robots.txt": (200, {"Content-Type": "text/plain"}, "User-agent: GPTBot\nDisallow: /\n"),
            "/llms.txt": (404, {"Content-Type": "text/plain"}, "Not Found"),
            "/inspections": (200, {"Content-Type": "text/html"}, "<html><body><h1>Inspections</h1></body></html>"),
        }
        with LocalTestServer(routes) as srv:
            res = run_audit(srv.base_url, allow_private_networks=True)
            self.assertIn("Summit Roofing", res.fix_pack.llms_txt)
            self.assertIn("+13035550111", res.fix_pack.llms_txt)
            self.assertIn("hello@summitroof.example", res.fix_pack.llms_txt)
            self.assertIn("/inspections", res.fix_pack.llms_txt)
            self.assertIn("User-agent: GPTBot\nAllow: /", res.fix_pack.robots_txt_patch)
            self.assertNotIn("User-agent: GPTBot\nDisallow: /", res.fix_pack.robots_txt_patch)

            inner = res.fix_pack.json_ld_html[
                len('<script type="application/ld+json">') : -len("</script>")
            ].strip()
            self.assertEqual(json.loads(inner), res.fix_pack.json_ld)

    def test_generate_fix_pack_handles_malformed_ipv6_urls(self) -> None:
        fp = generate_fix_pack(
            "https://example.com/",
            {
                "crawled_pages": ["http://[bad/1", "https://example.com/services"],
                "final_url": "http://[bad/2",
                "sitemap_url": "http://[bad/sitemap.xml",
            },
            [],
        )
        self.assertIn("https://example.com", fp.llms_txt)
        self.assertIn("https://example.com/services", fp.llms_txt)
        self.assertIn("Sitemap: https://example.com/sitemap.xml", fp.robots_txt_patch)

        fp_bad_root = generate_fix_pack("http://[bad/root", {}, [])
        self.assertIn("https://example.com", fp_bad_root.llms_txt)

    def test_generate_fix_pack_strips_userinfo_and_rejects_bad_ports(self) -> None:
        fp_bad_port = generate_fix_pack("http://user:pass@example.com:badport/", {}, [])
        for output in (fp_bad_port.llms_txt, fp_bad_port.robots_txt_patch, fp_bad_port.json_ld_html):
            self.assertNotIn("user:pass", output)
            self.assertNotIn("badport", output)
        self.assertIn("https://example.com", fp_bad_port.llms_txt)
        self.assertIn("Sitemap: https://example.com/sitemap.xml", fp_bad_port.robots_txt_patch)

        fp_oob_port = generate_fix_pack("https://example.com:99999/path", {}, [])
        self.assertNotIn("99999", fp_oob_port.llms_txt)
        self.assertIn("https://example.com", fp_oob_port.llms_txt)

        fp_userinfo = generate_fix_pack(
            "http://secret:token@brand.example:8080/about",
            {
                "internal_links": ["http://secret:token@brand.example:8080/team"],
                "sitemap_url": "http://secret:token@brand.example:8080/sm.xml",
            },
            [],
        )
        for output in (fp_userinfo.llms_txt, fp_userinfo.robots_txt_patch, fp_userinfo.json_ld_html):
            self.assertNotIn("secret", output)
            self.assertNotIn("token", output)
        self.assertIn("http://brand.example:8080/about", fp_userinfo.llms_txt)
        self.assertIn("Sitemap: http://brand.example:8080/sitemap.xml", fp_userinfo.robots_txt_patch)


if __name__ == "__main__":
    unittest.main()
