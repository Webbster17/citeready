from __future__ import annotations

import http.server
import io
import json
import os
import sys
import threading
import unittest
import urllib.error
from dataclasses import dataclass
from typing import Any, Dict, List

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from citeready.ai import (
    DEFAULT_GEMINI_MODEL,
    FORBIDDEN_REQUEST_KEYS,
    GEMINI_INTERACTIONS_URL,
    GeminiAPIError,
    Synthesizer,
    extract_interaction_text,
    sanitize_model_name,
)


class _FakeGeminiResponse:
    def __init__(self, body_dict: Dict[str, Any]) -> None:
        self._raw = json.dumps(body_dict).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> _FakeGeminiResponse:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


@dataclass
class _StubCheck:
    id: str
    pillar: str
    title: str
    status: str
    score: int
    weight: float
    evidence: str
    recommendation: str


@dataclass
class _StubAudit:
    audit_id: str
    url: str
    final_url: str
    http_status: int
    ttfb_ms: int
    overall_score: int
    grade: str
    pillar_scores: Dict[str, int]
    checks: List[_StubCheck]
    top_defects: List[str]
    signals: Dict[str, Any]
    fix_pack: Dict[str, Any]
    executive_summary: str
    summary_mode: str
    disclaimer: str
    created_at: str


class TestAIM2(unittest.TestCase):
    def _sample_audit(self) -> _StubAudit:
        return _StubAudit(
            audit_id="aud_sample_1",
            url="https://northstar-dental.example",
            final_url="https://northstar-dental.example/",
            http_status=200,
            ttfb_ms=215,
            overall_score=58,
            grade="F",
            pillar_scores={"geo": 35, "seo": 72, "conversion": 55, "wcag": 70},
            checks=[
                _StubCheck(
                    id="geo_robots_ai",
                    pillar="geo",
                    title="AI Search Crawlers Blocked in robots.txt",
                    status="fail",
                    score=0,
                    weight=2.0,
                    evidence="Disallow: / rules found for OAI-SearchBot and PerplexityBot",
                    recommendation="Allow OAI-SearchBot, GPTBot, and PerplexityBot in robots.txt",
                ),
                _StubCheck(
                    id="conv_cta",
                    pillar="conversion",
                    title="Weak Above-the-Fold CTA",
                    status="warn",
                    score=45,
                    weight=1.5,
                    evidence="No primary booking button or tel: link in first 800px",
                    recommendation="Add a high-contrast consultation CTA and clickable phone link above the fold",
                ),
            ],
            top_defects=[
                "AI Search Crawlers Blocked in robots.txt",
                "Weak Above-the-Fold CTA",
            ],
            signals={"ga4": True, "meta_pixel": True, "word_count": 380},
            fix_pack={"llms_txt": "# Northstar Dental", "robots_txt_patch": "Allow: /"},
            executive_summary="",
            summary_mode="deterministic",
            disclaimer="",
            created_at="2026-11-25T12:00:00Z",
        )

    def test_deterministic_synthesizer_when_unkeyed_and_edge_cases(self) -> None:
        def _fail_if_called(*args, **kwargs):
            raise AssertionError("Network transport MUST NOT be called when GEMINI_API_KEY is unset")

        synth = Synthesizer(config=None, transport=_fail_if_called)
        self.assertEqual(synth.mode, "deterministic")

        text, mode = synth.generate_executive_summary(self._sample_audit())
        self.assertEqual(mode, "deterministic")
        self.assertIn("northstar-dental.example", text)
        self.assertIn("58/100", text)
        self.assertIn("Grade F", text)
        self.assertIn("OAI-SearchBot", text)
        self.assertIn("GA4", text)
        self.assertIn("30-40%", text)

        # Partial dict audit works cleanly
        partial_text, partial_mode = synth.generate_executive_summary(
            {"url": "https://partial-site.example", "overall_score": 42}
        )
        self.assertEqual(partial_mode, "deterministic")
        self.assertIn("partial-site.example", partial_text)
        self.assertIn("42/100", partial_text)
        self.assertIn("Grade F", partial_text)
        self.assertIn("30-40%", partial_text)

        # WAF 403 block diagnostic
        waf_text, _ = synth.generate_executive_summary(
            {
                "url": "https://waf-blocked.example",
                "http_status": 403,
                "overall_score": 18,
                "signals": {"waf_blocked": True},
            }
        )
        self.assertIn("WAF", waf_text)

        # Empty JS SPA shell diagnostic
        spa_text, _ = synth.generate_executive_summary(
            {
                "url": "https://spa-shell.example",
                "http_status": 200,
                "overall_score": 34,
                "signals": {"empty_spa_shell": True, "word_count": 12},
            }
        )
        self.assertIn("SPA", spa_text)

        # All-pass audit (score 96)
        pass_text, _ = synth.generate_executive_summary(
            {
                "url": "https://stellar-site.example",
                "overall_score": 96,
                "grade": "A",
                "pillar_scores": {"geo": 98, "seo": 96, "conversion": 94, "wcag": 95},
                "checks": [
                    {
                        "id": "geo_llms",
                        "pillar": "geo",
                        "title": "llms.txt present",
                        "status": "pass",
                        "score": 100,
                        "weight": 1.0,
                        "evidence": "200 OK",
                        "recommendation": "",
                    }
                ],
            }
        )
        self.assertIn("Strong", pass_text)
        self.assertIn("30-40%", pass_text)

    def test_gemini_v1_interactions_wire_contract_and_model_guardrails(self) -> None:
        captured_requests = []

        def _fake_transport(req, timeout=20.0):
            captured_requests.append(req)
            structured_json = json.dumps(
                {
                    "executive_summary": (
                        "Northstar Dental scored 58/100 (Grade F) with critical AI-search "
                        "crawler blocks in robots.txt and leaking paid ad traffic."
                    ),
                    "top_priorities": [
                        {
                            "rank": 1,
                            "pillar": "geo",
                            "title": "Unblock AI Search Crawlers",
                            "impact": "ChatGPT Search & Perplexity cannot cite site content.",
                            "action": "Deploy CiteReady robots.txt patch allowing OAI-SearchBot and PerplexityBot.",
                        }
                    ],
                    "quick_wins": ["Publish /llms.txt and update robots.txt."],
                    "pillar_takeaways": {
                        "geo": "35/100 — AI bots blocked.",
                        "seo": "72/100 — baseline crawl OK.",
                        "conversion": "55/100 — missing above-fold CTA.",
                        "wcag": "70/100 — minor alt-text gaps.",
                    },
                    "wcag_disclaimer": "Automated WCAG triage covers ~30-40% of criteria only.",
                }
            )
            return _FakeGeminiResponse(
                {
                    "id": "int_test_001",
                    "object": "interaction",
                    "model": "gemini-4-hydrogen",
                    "status": "completed",
                    "steps": [
                        {"type": "thought", "signature": "sig_abc"},
                        {
                            "type": "model_output",
                            "content": [
                                {"type": "text", "text": structured_json[:60]},
                                {"type": "text", "text": structured_json[60:]},
                            ],
                        },
                    ],
                }
            )

        # Deprecated legacy model in config must be auto-replaced with gemini-4-hydrogen
        synth = Synthesizer(
            {
                "GEMINI_API_KEY": "AIza_fake_test_key",
                "GEMINI_MODEL": "gemini-2.5-flash",
            },
            transport=_fake_transport,
        )
        self.assertEqual(synth.mode, "gemini")
        self.assertEqual(synth.model, DEFAULT_GEMINI_MODEL)

        text, mode = synth.generate_executive_summary(self._sample_audit())
        self.assertEqual(mode, "gemini")
        self.assertIn("Northstar Dental scored 58/100", text)
        self.assertIn("30-40%", text)

        self.assertEqual(len(captured_requests), 1)
        req = captured_requests[0]
        self.assertEqual(req.full_url, GEMINI_INTERACTIONS_URL)
        self.assertEqual(req.get_method(), "POST")
        headers = {k.lower(): v for k, v in req.header_items()}
        self.assertEqual(headers["x-goog-api-key"], "AIza_fake_test_key")
        self.assertEqual(headers["content-type"], "application/json")

        payload = json.loads(req.data.decode("utf-8"))
        self.assertEqual(payload["model"], "gemini-4-hydrogen")
        self.assertFalse(payload["store"])
        self.assertEqual(payload["response_format"]["type"], "text")
        self.assertEqual(payload["response_format"]["mime_type"], "application/json")
        self.assertEqual(payload["generation_config"]["thinking_level"], "low")
        for forbidden in FORBIDDEN_REQUEST_KEYS:
            self.assertNotIn(forbidden, payload)
            self.assertNotIn(forbidden, payload.get("generation_config", {}))

        # Supported fast model gemini-3.5-flash-lite is preserved
        self.assertEqual(
            sanitize_model_name("gemini-3.5-flash-lite"), "gemini-3.5-flash-lite"
        )
        self.assertEqual(sanitize_model_name("gemini-1.5-pro"), "gemini-4-hydrogen")

    def test_steps_extraction_and_error_fallback(self) -> None:
        # Test _output_properties_from_steps reverse walk
        resp = {
            "status": "completed",
            "steps": [
                {"type": "user_input", "content": [{"type": "text", "text": "old"}]},
                {"type": "thought", "signature": "sig_1"},
                {
                    "type": "model_output",
                    "content": [
                        {"type": "text", "text": "ignored_before_image"},
                        {"type": "image", "data": "abc"},
                        {"type": "text", "text": "Hello "},
                        {"type": "text", "text": "World"},
                    ],
                },
            ],
        }
        self.assertEqual(extract_interaction_text(resp), "Hello World")

        # Legacy outputs fallback only when steps is absent
        legacy_resp = {
            "status": "completed",
            "outputs": [{"type": "text", "text": "Legacy text"}],
        }
        self.assertEqual(extract_interaction_text(legacy_resp), "Legacy text")

        # Status failed raises GeminiAPIError
        with self.assertRaises(GeminiAPIError):
            extract_interaction_text({"status": "failed", "steps": []})

        # Plain-text response in steps works cleanly
        def _plain_text_transport(req, timeout=20.0):
            return _FakeGeminiResponse(
                {
                    "id": "int_plain",
                    "status": "completed",
                    "steps": [
                        {
                            "type": "model_output",
                            "content": [{"type": "text", "text": "Custom AI narrative."}],
                        }
                    ],
                }
            )

        plain_synth = Synthesizer(
            {"GEMINI_API_KEY": "AIza_fake_key"}, transport=_plain_text_transport
        )
        plain_text, plain_mode = plain_synth.generate_executive_summary(
            self._sample_audit()
        )
        self.assertEqual(plain_mode, "gemini")
        self.assertIn("Custom AI narrative.", plain_text)
        self.assertIn("30-40%", plain_text)

        # HTTP 429 or URLError falls back cleanly to deterministic mode without raising
        def _http_429_transport(req, timeout=20.0):
            raise urllib.error.HTTPError(
                req.full_url, 429, "Too Many Requests", {}, io.BytesIO(b"rate limit")
            )

        err_synth = Synthesizer(
            {"GEMINI_API_KEY": "AIza_fake_key"}, transport=_http_429_transport
        )
        fb_text, fb_mode = err_synth.generate_executive_summary(self._sample_audit())
        self.assertEqual(fb_mode, "deterministic")
        self.assertIn("northstar-dental.example", fb_text)
        self.assertIn("30-40%", fb_text)

    def test_m1_signals_schema_and_real_m1_interop(self) -> None:
        from citeready.engine import run_audit

        synth = Synthesizer(config=None)

        # 1. M1 nested signals["pixels"] dict + low conversion score
        m1_pixels_text, _ = synth.generate_executive_summary(
            {
                "url": "https://m1-pixels.example",
                "http_status": 200,
                "overall_score": 45,
                "pillar_scores": {"geo": 50, "seo": 60, "conversion": 35, "wcag": 40},
                "signals": {
                    "pixels": {
                        "ga4": True,
                        "gtm": False,
                        "meta_pixel": True,
                        "google_ads": False,
                    },
                    "visible_word_count": 320,
                    "spa_shell_detected": False,
                    "waf_detected": False,
                    "fetch_state": "ok",
                },
            }
        )
        self.assertIn("GA4", m1_pixels_text)
        self.assertIn("Meta Pixel", m1_pixels_text)
        self.assertNotIn("Google Tag Manager", m1_pixels_text)
        self.assertNotIn("Google Ads", m1_pixels_text)
        self.assertIn("leaking conversion funnel", m1_pixels_text)

        # All-False pixels dict must not claim paid pixels detected
        no_pixels_text, _ = synth.generate_executive_summary(
            {
                "url": "https://m1-nopixels.example",
                "http_status": 200,
                "overall_score": 45,
                "pillar_scores": {"geo": 50, "seo": 60, "conversion": 35, "wcag": 40},
                "signals": {
                    "pixels": {
                        "ga4": False,
                        "gtm": False,
                        "meta_pixel": False,
                        "google_ads": False,
                    },
                    "visible_word_count": 320,
                },
            }
        )
        self.assertNotIn("Paid tracking pixels detected", no_pixels_text)

        # 2. M1 SPA shell signals (spa_shell_detected / fetch_state / visible_word_count)
        m1_spa_text, _ = synth.generate_executive_summary(
            {
                "url": "https://m1-spa.example",
                "http_status": 200,
                "overall_score": 25,
                "signals": {
                    "fetch_state": "spa_shell",
                    "spa_shell_detected": True,
                    "waf_detected": False,
                    "visible_word_count": 1,
                },
            }
        )
        self.assertIn("RENDERING BLOCKER", m1_spa_text)
        self.assertIn("extracted words=1", m1_spa_text)

        # 3. M1 WAF challenge returning HTTP 200 (waf_detected / fetch_state="waf_blocked")
        m1_waf_200_text, _ = synth.generate_executive_summary(
            {
                "url": "https://m1-waf200.example",
                "http_status": 200,
                "overall_score": 15,
                "signals": {
                    "fetch_state": "waf_blocked",
                    "waf_detected": True,
                    "spa_shell_detected": False,
                    "visible_word_count": 12,
                },
            }
        )
        self.assertIn("CRITICAL BLOCKER", m1_waf_200_text)
        self.assertIn("WAF", m1_waf_200_text)
        self.assertNotIn("RENDERING BLOCKER", m1_waf_200_text)

        # 4. End-to-end M1 run_audit -> M2 Synthesizer over local HTTP fixtures
        class _FixtureHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                if self.path in ("/robots.txt", "/llms.txt", "/sitemap.xml"):
                    self.send_response(404)
                    self.end_headers()
                    return
                if self.path == "/waf200":
                    body = b"<html><head><title>Just a moment...</title></head><body>Checking your browser</body></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("cf-mitigated", "challenge")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path == "/spa":
                    body = b'<!doctype html><html><head><title>App</title></head><body><div id="root"></div><script src="/app.bundle.js"></script></body></html>'
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                body = (
                    b"<!doctype html><html><head><title>Acme Plumbing</title>"
                    b"<script async src='https://www.googletagmanager.com/gtag/js?id=G-TEST12345'></script>"
                    b"<script>fbq('init', '99887766');</script></head>"
                    b"<body><h1>Acme Plumbing</h1><p>Local plumbing repairs across Austin.</p></body></html>"
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FixtureHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            smb_audit = run_audit(
                f"http://127.0.0.1:{port}/", allow_private_networks=True
            )
            smb_summary, smb_mode = synth.generate_executive_summary(smb_audit)
            self.assertEqual(smb_mode, "deterministic")
            self.assertIn("GA4", smb_summary)
            self.assertIn("Meta Pixel", smb_summary)
            self.assertIn("leaking conversion funnel", smb_summary)

            spa_audit = run_audit(
                f"http://127.0.0.1:{port}/spa", allow_private_networks=True
            )
            spa_summary, _ = synth.generate_executive_summary(spa_audit)
            self.assertIn("RENDERING BLOCKER", spa_summary)

            waf_audit = run_audit(
                f"http://127.0.0.1:{port}/waf200", allow_private_networks=True
            )
            waf_summary, _ = synth.generate_executive_summary(waf_audit)
            self.assertIn("CRITICAL BLOCKER", waf_summary)
            self.assertIn("WAF", waf_summary)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2.0)

    def test_gemini_malformed_top_priorities_and_nested_shapes(self) -> None:
        def _bad_priorities_transport(req, timeout=20.0):
            bad_json = json.dumps(
                {
                    "executive_summary": "Summary survived malformed priorities.",
                    "top_priorities": ["Fix robots.txt immediately", "", None],
                    "quick_wins": [None, "   ", "Publish /llms.txt"],
                    "pillar_takeaways": "not_a_dict",
                    "wcag_disclaimer": None,
                }
            )
            return _FakeGeminiResponse(
                {
                    "id": "int_bad_shape",
                    "status": "completed",
                    "steps": [
                        {
                            "type": "model_output",
                            "content": [{"type": "text", "text": bad_json}],
                        }
                    ],
                }
            )

        synth = Synthesizer(
            {"GEMINI_API_KEY": "AIza_fake_key"},
            transport=_bad_priorities_transport,
        )
        structured = synth.synthesize_structured(self._sample_audit())
        self.assertEqual(structured["mode"], "gemini")
        self.assertEqual(len(structured["top_priorities"]), 1)
        self.assertEqual(
            structured["top_priorities"][0]["title"], "Fix robots.txt immediately"
        )
        self.assertEqual(structured["quick_wins"], ["Publish /llms.txt"])
        self.assertIsInstance(structured["pillar_takeaways"], dict)

        text, mode = synth.generate_executive_summary(self._sample_audit())
        self.assertEqual(mode, "gemini")
        self.assertIn("Summary survived malformed priorities.", text)
        self.assertIn("Fix robots.txt immediately", text)
        self.assertIn("Publish /llms.txt", text)
        self.assertIn("30-40%", text)

        # Direct _format_narrative guard with raw non-mapping entries
        formatted = Synthesizer._format_narrative(
            {
                "executive_summary": None,
                "top_priorities": ["Raw string priority", None],
                "quick_wins": ["Quick win 1", None],
            },
            {
                "domain": "example.com",
                "overall_score": 50,
                "grade": "F",
                "readiness_tier": "At-Risk",
                "http_status": 200,
                "ttfb_ms": 100,
                "disclaimer": "",
            },
        )
        self.assertIn("1. [GEO] Raw string priority", formatted)
        self.assertIn("- Quick win 1", formatted)
        self.assertIn("30-40%", formatted)


if __name__ == "__main__":
    unittest.main()
