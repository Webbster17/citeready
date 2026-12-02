from __future__ import annotations

import json
import os
import sys
import unittest

_SRC_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from citeready.engine import (
    CHECK_SPECS,
    PILLAR_WEIGHTS,
    compute_overall_score,
    compute_pillar_scores,
    run_audit,
)
from citeready.models import CheckItem
from citeready.scanner.robots import AI_BOTS
from tests.test_m1_fixtures import (
    LocalTestServer,
    make_malformed_html_routes,
    make_multipage_site_routes,
    make_optimized_site_routes,
    make_poor_site_routes,
    make_spa_shell_routes,
    make_waf_site_routes,
)


class TestEngineScoring(unittest.TestCase):
    def test_exact_weighted_scoring_math_35_25_25_15(self) -> None:
        self.assertAlmostEqual(sum(PILLAR_WEIGHTS.values()), 1.0, places=6)
        self.assertEqual(
            PILLAR_WEIGHTS,
            {"geo": 0.35, "seo": 0.25, "conversion": 0.25, "wcag": 0.15},
        )
        self.assertEqual(len(CHECK_SPECS), 24)

        # Verify intra-pillar weights sum to 1.00 for each pillar
        for pillar in PILLAR_WEIGHTS:
            w_sum = sum(w for _cid, p, _title, w in CHECK_SPECS if p == pillar)
            self.assertAlmostEqual(w_sum, 1.0, places=6, msg=f"Pillar {pillar} weights must sum to 1.0")

        self.assertEqual(compute_overall_score({"geo": 100, "seo": 0, "conversion": 0, "wcag": 0}), 35)
        self.assertEqual(compute_overall_score({"geo": 0, "seo": 100, "conversion": 0, "wcag": 0}), 25)
        self.assertEqual(compute_overall_score({"geo": 0, "seo": 0, "conversion": 100, "wcag": 0}), 25)
        self.assertEqual(compute_overall_score({"geo": 0, "seo": 0, "conversion": 0, "wcag": 100}), 15)

        sample_checks = [
            CheckItem(cid, p, title, "pass", 80, w, "ok", "none")
            for cid, p, title, w in CHECK_SPECS
        ]
        p_scores = compute_pillar_scores(sample_checks)
        self.assertEqual(p_scores, {"geo": 80, "seo": 80, "conversion": 80, "wcag": 80})
        self.assertEqual(compute_overall_score(p_scores), 80)

    def test_optimized_site_high_score_and_all_4_pillars(self) -> None:
        with LocalTestServer() as srv:
            srv.set_routes(make_optimized_site_routes(srv.base_url))
            res = run_audit(srv.base_url, allow_private_networks=True)

            self.assertEqual(res.http_status, 200)
            self.assertEqual(len(res.checks), 24)
            self.assertGreaterEqual(res.overall_score, 85)
            self.assertGreaterEqual(res.pillar_scores["geo"], 90)
            self.assertGreaterEqual(res.pillar_scores["seo"], 90)
            self.assertGreaterEqual(res.pillar_scores["wcag"], 90)

            checks_by_id = {c.id: c for c in res.checks}
            self.assertEqual(checks_by_id["geo_ai_robots"].status, "pass")
            self.assertEqual(checks_by_id["geo_llms_txt"].status, "pass")
            self.assertEqual(checks_by_id["seo_sitemap"].status, "pass")
            self.assertEqual(checks_by_id["geo_json_ld"].score, 100)
            # Local http://127.0.0.1 must be honestly marked fail for HTTPS
            self.assertEqual(checks_by_id["conv_https_security"].status, "fail")

            for bot in AI_BOTS:
                self.assertEqual(res.signals["ai_bots"].get(bot), "allowed_explicit")

            expected_overall = compute_overall_score(res.pillar_scores)
            self.assertEqual(res.overall_score, expected_overall)

    def test_poor_site_low_score_and_top_defects(self) -> None:
        with LocalTestServer() as srv:
            srv.set_routes(make_poor_site_routes(srv.base_url))
            res = run_audit(srv.base_url, allow_private_networks=True)

            self.assertLessEqual(res.overall_score, 35)
            self.assertIn(res.grade, ("D", "F"))
            self.assertGreater(len(res.top_defects), 0)

            checks_by_id = {c.id: c for c in res.checks}
            self.assertEqual(checks_by_id["geo_ai_robots"].status, "fail")
            self.assertEqual(checks_by_id["geo_llms_txt"].status, "fail")
            self.assertEqual(checks_by_id["seo_indexability"].status, "fail")
            self.assertEqual(checks_by_id["wcag_html_lang"].status, "fail")
            self.assertEqual(checks_by_id["wcag_img_alt"].status, "fail")
            self.assertEqual(checks_by_id["wcag_form_labels"].status, "fail")
            self.assertEqual(checks_by_id["wcag_zoom_lock"].status, "fail")

    def test_waf_403_and_429_honest_handling(self) -> None:
        for status in (403, 429):
            with self.subTest(status=status):
                with LocalTestServer(make_waf_site_routes(status=status)) as srv:
                    res = run_audit(srv.base_url, allow_private_networks=True)
                    self.assertEqual(res.http_status, status)
                    self.assertEqual(res.signals["fetch_state"], "waf_blocked")
                    self.assertTrue(res.signals["waf_detected"])
                    self.assertLessEqual(res.overall_score, 25)
                    self.assertEqual(res.grade, "F")
                    checks_by_id = {c.id: c for c in res.checks}
                    for wcag_id in (
                        "wcag_img_alt",
                        "wcag_form_labels",
                        "wcag_empty_interactives",
                        "wcag_landmarks_skip",
                        "geo_ssr_extractability",
                    ):
                        self.assertEqual(checks_by_id[wcag_id].status, "fail")
                        self.assertEqual(checks_by_id[wcag_id].score, 0)

    def test_http_500_honest_degradation(self) -> None:
        with LocalTestServer({"/": (500, {"Content-Type": "text/html"}, "<h1>Server Error</h1>")}) as srv:
            res = run_audit(srv.base_url, allow_private_networks=True)
            self.assertEqual(res.http_status, 500)
            self.assertEqual(res.signals["fetch_state"], "http_error")
            self.assertLessEqual(res.overall_score, 25)
            self.assertEqual(res.grade, "F")

    def test_empty_js_spa_shell_detection(self) -> None:
        with LocalTestServer(make_spa_shell_routes()) as srv:
            res = run_audit(srv.base_url, allow_private_networks=True)
            self.assertEqual(res.signals["fetch_state"], "spa_shell")
            self.assertTrue(res.signals["spa_shell_detected"])
            self.assertLessEqual(res.overall_score, 49)
            self.assertLessEqual(res.pillar_scores["geo"], 35)
            self.assertEqual(res.grade, "F")

            checks_by_id = {c.id: c for c in res.checks}
            self.assertEqual(checks_by_id["geo_ssr_extractability"].status, "fail")
            self.assertEqual(checks_by_id["wcag_img_alt"].score, 0)
            self.assertEqual(checks_by_id["wcag_form_labels"].score, 0)
            self.assertEqual(checks_by_id["geo_llms_txt"].score, 0)

    def test_malformed_html_resilience(self) -> None:
        with LocalTestServer(make_malformed_html_routes()) as srv:
            res = run_audit(srv.base_url, allow_private_networks=True)
            self.assertEqual(res.http_status, 200)
            self.assertGreater(res.signals["visible_word_count"], 10)
            self.assertGreater(len(res.signals["json_ld_errors"]), 0)
            checks_by_id = {c.id: c for c in res.checks}
            self.assertEqual(checks_by_id["geo_json_ld"].status, "fail")

    def test_multipage_max_pages_crawl(self) -> None:
        with LocalTestServer() as srv:
            srv.set_routes(make_multipage_site_routes(srv.base_url))
            res = run_audit(srv.base_url, allow_private_networks=True, max_pages=3)
            self.assertLessEqual(res.signals["pages_audited"], 3)
            self.assertEqual(res.signals["pages_audited"], 3)
            visited_paths = [path for _m, path, _h in srv.requests_log]
            self.assertIn("/", visited_paths)
            self.assertIn("/services", visited_paths)
            self.assertIn("/pricing", visited_paths)
            self.assertIn("/missing-page", visited_paths)

            checks_by_id = {c.id: c for c in res.checks}
            self.assertLess(checks_by_id["seo_internal_links"].score, 100)
            self.assertIn("Northstar Plumbing", res.fix_pack.llms_txt)
            self.assertIn("/services", res.fix_pack.llms_txt)

    def test_wcag_triage_disclaimer_present(self) -> None:
        with LocalTestServer({"/": (200, {}, "<!doctype html><html lang='en'><body><h1>Hi</h1></body></html>")}) as srv:
            res = run_audit(srv.base_url, allow_private_networks=True)
            self.assertIn("30", res.disclaimer)
            self.assertIn("40%", res.disclaimer)
            self.assertIn("triage", res.disclaimer.lower())
            self.assertIn("not a legal", res.disclaimer.lower())

    def test_non_html_pdf_payload_honest_degradation(self) -> None:
        with LocalTestServer(
            {"/": (200, {"Content-Type": "application/pdf"}, b"%PDF-1.4\n%fake-binary-pdf")}
        ) as srv:
            res = run_audit(srv.base_url, allow_private_networks=True)
            self.assertEqual(res.http_status, 200)
            self.assertEqual(res.signals["fetch_state"], "non_html")
            self.assertLessEqual(res.overall_score, 20)
            self.assertEqual(res.grade, "F")

    def test_deferred_label_after_input_recognized(self) -> None:
        html = """<!doctype html><html lang="en"><head><title>Deferred Label Test Site</title></head>
        <body><main><h1>Form</h1><form><input id="phone" type="tel"><label for="phone">Phone</label></form></main></body></html>"""
        with LocalTestServer({"/": (200, {"Content-Type": "text/html"}, html)}) as srv:
            res = run_audit(srv.base_url, allow_private_networks=True)
            checks_by_id = {c.id: c for c in res.checks}
            self.assertEqual(checks_by_id["wcag_form_labels"].score, 100)
            self.assertEqual(checks_by_id["wcag_form_labels"].status, "pass")

    def test_single_script_custom_mount_spa_shell_detected(self) -> None:
        html = (
            "<!doctype html><html><head><title>Vite App</title></head>"
            '<body><div id="mount"></div><script type="module" src="/main.js"></script></body></html>'
        )
        with LocalTestServer({"/": (200, {"Content-Type": "text/html"}, html)}) as srv:
            res = run_audit(srv.base_url, allow_private_networks=True)
            self.assertTrue(res.signals["spa_shell_detected"])
            self.assertEqual(res.signals["fetch_state"], "spa_shell")
            self.assertLessEqual(res.overall_score, 49)
            self.assertLessEqual(res.pillar_scores["geo"], 35)
            checks_by_id = {c.id: c for c in res.checks}
            for cid in (
                "wcag_img_alt",
                "wcag_form_labels",
                "wcag_empty_interactives",
                "wcag_heading_order",
                "wcag_landmarks_skip",
            ):
                self.assertEqual(checks_by_id[cid].score, 0)

    def test_cta_above_fold_uses_earliest_lead_form(self) -> None:
        filler = "\n".join(f"<p>Informational section line {i} describing services in detail.</p>" for i in range(40))
        html = (
            "<!doctype html><html lang='en'><head><title>Lead Form Order</title></head><body>\n"
            "<form action='/lead-top' method='post'><input type='email' name='email' aria-label='Email'></form>\n"
            f"{filler}\n"
            "<form action='/lead-footer' method='post'><input type='email' name='footer_email' aria-label='Footer Email'></form>\n"
            "</body></html>"
        )
        with LocalTestServer({"/": (200, {"Content-Type": "text/html"}, html)}) as srv:
            res = run_audit(srv.base_url, allow_private_networks=True)
            checks_by_id = {c.id: c for c in res.checks}
            self.assertIn("above_fold=True", checks_by_id["conv_cta_contact"].evidence)

    def test_json_ld_unhashable_and_malformed_fields_resilience(self) -> None:
        def wrap_page(payload: object) -> str:
            return (
                "<!doctype html><html lang='en'><head><title>JSON-LD Edge Test</title>"
                f"<script type='application/ld+json'>{json.dumps(payload)}</script>"
                "</head><body><main><h1>JSON-LD Edge</h1>"
                "<p>Real server-rendered content paragraph for audit stability verification across unusual JSON-LD structures.</p>"
                "</main></body></html>"
            )

        routes = {
            "/unhashable-dict": (200, {"Content-Type": "text/html"}, wrap_page({"@type": [{"nested": "unhashable"}], "name": "Test"})),
            "/nested-list": (200, {"Content-Type": "text/html"}, wrap_page({"@type": [["Organization"]], "name": "Test"})),
            "/mixed-types": (
                200,
                {"Content-Type": "text/html"},
                wrap_page(
                    {
                        "@context": ["https://schema.org", {"@vocab": "https://schema.org/"}],
                        "@type": [None, 123, {"@id": "Org"}, "Organization"],
                        "name": "Mixed Org",
                        "url": "https://example.com",
                    }
                ),
            ),
            "/graph-malformed": (
                200,
                {"Content-Type": "text/html"},
                wrap_page(
                    {
                        "@context": "https://schema.org",
                        "@graph": [
                            "not-a-dict",
                            42,
                            None,
                            {
                                "@type": [{"@id": "Org"}],
                                "name": {"@value": "DictName"},
                                "url": ["https://a.test"],
                                "sameAs": [123, None],
                            },
                            {
                                "@type": ["FAQPage", {"bad": 1}],
                                "mainEntity": 123,
                                "name": False,
                                "sameAs": {"x": 1},
                            },
                        ],
                    }
                ),
            ),
            "/nonstring-fields": (
                200,
                {"Content-Type": "text/html"},
                wrap_page(
                    {
                        "@type": "Organization",
                        "name": {"nested": "dict"},
                        "url": 999,
                        "sameAs": True,
                        "description": ["list"],
                        "address": {"streetAddress": {"nested": 1}, "addressCountry": {"name": "US"}},
                        "openingHours": [123, None],
                        "logo": ["https://a.test/l.png"],
                    }
                ),
            ),
        }

        with LocalTestServer(routes) as srv:
            for path in ("/unhashable-dict", "/nested-list", "/graph-malformed", "/nonstring-fields"):
                with self.subTest(path=path):
                    res = run_audit(f"{srv.base_url}{path}", allow_private_networks=True)
                    self.assertEqual(res.http_status, 200)
                    self.assertEqual(len(res.checks), 24)
                    self.assertGreaterEqual(res.overall_score, 0)
                    self.assertLessEqual(res.overall_score, 100)

            res_mixed = run_audit(f"{srv.base_url}/mixed-types", allow_private_networks=True)
            checks_mixed = {c.id: c for c in res_mixed.checks}
            self.assertGreaterEqual(checks_mixed["geo_json_ld"].score, 85)
            self.assertEqual(res_mixed.signals["json_ld_types"], ["Organization"])

            res_nonstring = run_audit(f"{srv.base_url}/nonstring-fields", allow_private_networks=True)
            checks_nonstring = {c.id: c for c in res_nonstring.checks}
            self.assertLess(checks_nonstring["geo_json_ld"].score, 85)

    def test_spa_shell_with_long_title_still_detected(self) -> None:
        long_title = " ".join(f"Word{i}" for i in range(1, 26))
        html = (
            f"<!doctype html><html><head><title>{long_title}</title></head>"
            '<body><div id="mount"></div><script type="module" src="/main.js"></script></body></html>'
        )
        with LocalTestServer({"/": (200, {"Content-Type": "text/html"}, html)}) as srv:
            res = run_audit(srv.base_url, allow_private_networks=True)
            self.assertEqual(res.signals["visible_word_count"], 0)
            self.assertTrue(res.signals["spa_shell_detected"])
            self.assertEqual(res.signals["fetch_state"], "spa_shell")
            self.assertLessEqual(res.overall_score, 49)
            self.assertEqual(res.grade, "F")

    def test_empty_form_not_counted_as_lead_form(self) -> None:
        html = (
            "<!doctype html><html lang='en'><head><title>Empty Form</title></head>"
            "<body><h1>Test</h1><form></form>"
            "<form><input type='hidden' name='csrf' value='1'></form></body></html>"
        )
        with LocalTestServer({"/": (200, {"Content-Type": "text/html"}, html)}) as srv:
            res = run_audit(srv.base_url, allow_private_networks=True)
            self.assertEqual(res.signals["contacts"]["lead_forms_count"], 0)
            checks_by_id = {c.id: c for c in res.checks}
            self.assertEqual(checks_by_id["conv_cta_contact"].score, 0)
            self.assertEqual(checks_by_id["conv_cta_contact"].status, "fail")

    def test_run_audit_max_bytes_caps_response(self) -> None:
        huge = "<!doctype html><html lang='en'><head><title>Huge</title></head><body><h1>Big</h1>" + ("<p>word</p>" * 1000) + "</body></html>"
        with LocalTestServer({"/": (200, {"Content-Type": "text/html"}, huge)}) as srv:
            res = run_audit(srv.base_url, allow_private_networks=True, max_bytes=2048)
            self.assertEqual(res.http_status, 200)
            self.assertEqual(res.signals["html_bytes"], 2048)


if __name__ == "__main__":
    unittest.main()
