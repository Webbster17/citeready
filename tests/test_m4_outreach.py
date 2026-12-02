from __future__ import annotations

import csv
import email
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List, Tuple

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from citeready.engine.runner import run_audit
from citeready.models import AuditResult, CheckItem, FixPack, WCAG_TRIAGE_DISCLAIMER
from citeready.outreach import (
    OutreachInputError,
    ProspectRow,
    compute_opportunity_score,
    extract_verified_defects,
    load_prospects_csv,
    render_outreach_drafts,
    run_batch_outreach,
)

_POOR_HTML = """<!DOCTYPE html>
<html>
<head><title>Harborview Law</title></head>
<body>
  <img src="/attorney.jpg">
  <form action="/intake" method="post">
    <input type="text" name="phone">
    <button type="submit"></button>
  </form>
  <h1>Harborview Law Group</h1>
  <h2>Personal Injury Attorneys Serving Austin and Central Texas</h2>
  <p>Harborview Law Group represents injured Texans in complex motor vehicle collisions, commercial trucking cases, workplace accidents, and wrongful death claims across Austin, Round Rock, Cedar Park, and San Marcos.</p>
  <h3>Why Clients Choose Our Trial Team</h3>
  <p>Our attorneys prepare every serious injury claim for courtroom presentation, gathering medical records, crash reconstruction reports, insurance coverage documentation, and witness testimony so families receive fair compensation without unnecessary delays.</p>
  <ul>
    <li>Auto and commercial truck collisions</li>
    <li>Workplace and construction site injuries</li>
    <li>Wrongful death and catastrophic harm</li>
  </ul>
</body>
</html>
"""

_OPTIMAL_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>ApexCloud Analytics — Enterprise Data Observability Platform</title>
  <meta name="description" content="ApexCloud Analytics monitors real-time pipelines, data quality SLAs, and incident root causes across cloud warehouses.">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <link rel="canonical" href="REPLACE_BASE/">
  <script type="application/ld+json">
  {"@context":"https://schema.org","@type":"Organization","name":"ApexCloud Analytics","url":"REPLACE_BASE/"}
  </script>
</head>
<body>
  <a href="#main-content">Skip to main content</a>
  <main id="main-content">
    <h1>Real-Time Data Observability for Engineering Teams</h1>
    <p>ApexCloud Analytics detects schema drift, pipeline latency spikes, and metric anomalies before dashboards break.</p>
    <h2>What does ApexCloud Analytics monitor?</h2>
    <p>We track warehouse freshness, row volume, null ratios, and downstream BI lineage with automated alerts.</p>
    <form action="/demo" method="post">
      <label for="work_email">Work Email</label>
      <input id="work_email" type="email" name="email">
      <button type="submit">Request Demo</button>
    </form>
    <a href="tel:+16175550100">Call Sales</a>
    <a href="mailto:sales@apexcloud.test">Email Sales</a>
    <img src="/logo.png" alt="ApexCloud Analytics Logo">
  </main>
  <script>/* gtag('config', 'G-1234567890'); */</script>
</body>
</html>
"""

_OPTIMAL_ROBOTS = """User-agent: *
Allow: /

User-agent: OAI-SearchBot
Allow: /
User-agent: GPTBot
Allow: /
User-agent: ChatGPT-User
Allow: /
User-agent: PerplexityBot
Allow: /
User-agent: Claude-SearchBot
Allow: /
User-agent: ClaudeBot
Allow: /
User-agent: Google-Extended
Allow: /
User-agent: CCBot
Allow: /
Sitemap: REPLACE_BASE/sitemap.xml
"""

_OPTIMAL_LLMS = """# ApexCloud Analytics
> Enterprise data observability and lineage monitoring platform.

## Core Capabilities
- Automated schema drift detection across Snowflake and BigQuery
- Real-time pipeline SLA alerting and root-cause triage
- SOC2-ready audit logs and incident workflows
"""

_OPTIMAL_SITEMAP = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>REPLACE_BASE/</loc></url>
  <url><loc>REPLACE_BASE/pricing</loc></url>
</urlset>
"""


def _start_mock_site(mode: str) -> Tuple[ThreadingHTTPServer, str, List[str]]:
    requests_seen: List[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            requests_seen.append(self.path)
            host = self.headers.get("Host", "127.0.0.1")
            base = f"http://{host}"

            if mode == "waf":
                body = b"<html><body><h1>Access Denied - Cloudflare WAF</h1></body></html>"
                self.send_response(403)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Server", "cloudflare")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if mode == "poor":
                if self.path == "/robots.txt":
                    body = (
                        b"User-agent: GPTBot\nDisallow: /\n"
                        b"User-agent: ClaudeBot\nDisallow: /\n"
                        b"User-agent: OAI-SearchBot\nDisallow: /\n"
                        b"User-agent: PerplexityBot\nDisallow: /\n"
                        b"User-agent: Claude-SearchBot\nDisallow: /\n"
                        b"User-agent: ChatGPT-User\nDisallow: /\n"
                        b"User-agent: Google-Extended\nDisallow: /\n"
                        b"User-agent: CCBot\nDisallow: /\n"
                    )
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                elif self.path == "/":
                    body = _POOR_HTML.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                else:
                    body = b"Not Found"
                    self.send_response(404)
                    self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if mode == "optimal":
                if self.path == "/":
                    body = _OPTIMAL_HTML.replace("REPLACE_BASE", base).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Strict-Transport-Security", "max-age=31536000")
                    self.send_header("Content-Security-Policy", "default-src 'self'")
                    self.send_header("X-Frame-Options", "DENY")
                elif self.path == "/robots.txt":
                    body = _OPTIMAL_ROBOTS.replace("REPLACE_BASE", base).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                elif self.path == "/llms.txt":
                    body = _OPTIMAL_LLMS.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                elif self.path == "/sitemap.xml":
                    body = _OPTIMAL_SITEMAP.replace("REPLACE_BASE", base).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/xml; charset=utf-8")
                else:
                    body = b"Not Found"
                    self.send_response(404)
                    self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    return server, url, requests_seen


def _closed_local_url() -> str:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    port = srv.server_address[1]
    srv.server_close()
    return f"http://127.0.0.1:{port}/"


class TestM4Outreach(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp_dir.name)
        self.servers: List[ThreadingHTTPServer] = []

    def tearDown(self) -> None:
        for srv in self.servers:
            srv.shutdown()
            srv.server_close()
        self.tmp_dir.cleanup()

    def _mock(self, mode: str) -> Tuple[str, List[str]]:
        srv, url, reqs = _start_mock_site(mode)
        self.servers.append(srv)
        return url, reqs

    def test_csv_loader_bom_aliases_and_blank_rows(self) -> None:
        csv_path = self.root / "prospects.csv"
        csv_path.write_bytes(
            b"\xef\xbb\xbfWebsite URL,Contact Email,Business Name,Owner,Industry,City\r\n"
            b"https://harborviewlaw.test,INTAKE@harborviewlaw.test,Harborview Law,Jordan Vance,Legal,Austin\r\n"
            b",,,,,\r\n"
            b"https://luminamedspa.test,hello@luminamedspa.test,,Elena,MedSpa,Austin\r\n"
        )
        rows = load_prospects_csv(csv_path)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].company, "Harborview Law")
        self.assertEqual(rows[0].contact_name, "Jordan Vance")
        self.assertEqual(rows[0].vertical, "Legal")
        self.assertEqual(rows[1].company, "luminamedspa.test")

    def test_csv_loader_rejects_empty_and_missing_headers(self) -> None:
        empty_csv = self.root / "empty.csv"
        empty_csv.write_text("", encoding="utf-8")
        with self.assertRaises(OutreachInputError):
            load_prospects_csv(empty_csv)

        bad_csv = self.root / "bad.csv"
        bad_csv.write_text("foo,bar\n1,2\n", encoding="utf-8")
        with self.assertRaises(OutreachInputError):
            load_prospects_csv(bad_csv)

        header_only_csv = self.root / "header_only.csv"
        header_only_csv.write_text("url,email,business_name\n", encoding="utf-8")
        with self.assertRaises(OutreachInputError):
            load_prospects_csv(header_only_csv)

    def test_mixed_batch_ranks_poor_above_optimal_flags_waf_and_isolates_failures(self) -> None:
        poor_url, _ = self._mock("poor")
        opt_url, _ = self._mock("optimal")
        waf_url, _ = self._mock("waf")
        dead_url = _closed_local_url()

        csv_path = self.root / "mixed.csv"
        with csv_path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["url", "email", "business_name", "contact_name"])
            writer.writerow([opt_url + "/", "growth@apexcloud.test", "ApexCloud Analytics", "Devon"])
            writer.writerow([waf_url + "/", "sec@wafshield.test", "WAFShield Corp", "Alex"])
            writer.writerow([poor_url + "/", "intake@harborviewlaw.test", "Harborview Law Group", "Jordan"])
            writer.writerow([dead_url, "ops@deadhost.test", "DeadHost LLC", "Sam"])
            writer.writerow(["https://valid.test/", "not-an-email", "BadEmail Inc", "Pat"])
            writer.writerow(["not-a-url", "team@badurl.test", "BadUrl Inc", "Kim"])

        out_dir = self.root / "out"
        summary = run_batch_outreach(csv_path, out_dir, allow_private_networks=True, timeout_s=3.0)

        self.assertEqual(summary["total_rows"], 6)
        self.assertEqual(summary["drafts_generated"], 2)
        self.assertEqual(summary["flagged_count"], 1)
        self.assertEqual(summary["failed_count"], 3)

        ranked = summary["ranked_prospects"]
        self.assertEqual(ranked[0]["company"], "Harborview Law Group")
        self.assertEqual(ranked[1]["company"], "ApexCloud Analytics")
        self.assertGreater(ranked[0]["opportunity_score"], ranked[1]["opportunity_score"])

        self.assertEqual(summary["flagged"][0]["http_status"], 403)
        self.assertTrue(summary["flagged"][0]["waf_detected"])

        failed_statuses = {item["status"] for item in summary["failed"]}
        self.assertEqual(failed_statuses, {"network_error", "invalid_email", "invalid_url"})

        # Verify draft artifacts
        harbor_eml = Path(ranked[0]["eml_path"])
        harbor_html = Path(ranked[0]["html_path"])
        harbor_md = Path(ranked[0]["md_path"])
        self.assertTrue(harbor_eml.is_file())
        self.assertTrue(harbor_html.is_file())
        self.assertTrue(harbor_md.is_file())

        msg = email.message_from_bytes(harbor_eml.read_bytes())
        self.assertEqual(msg["To"], "intake@harborviewlaw.test")
        self.assertIn("Harborview Law Group", msg["Subject"])
        self.assertEqual(msg["X-CiteReady-Draft-Only"], "true")

        html_text = harbor_html.read_text(encoding="utf-8")
        self.assertIn('style="', html_text)
        self.assertNotIn("| --- |", html_text)
        self.assertIn("$149", html_text)
        self.assertIn("$299", html_text)
        self.assertIn("30-40%", html_text)

        md_text = harbor_md.read_text(encoding="utf-8")
        self.assertNotIn("| --- |", md_text)
        self.assertIn("GPTBot", md_text)
        self.assertIn("/llms.txt", md_text)

        # Verify summary.json and ranked_prospects.csv ordering
        ranked_csv_text = (out_dir / "ranked_prospects.csv").read_text(encoding="utf-8")
        self.assertLess(
            ranked_csv_text.index("Harborview Law Group"),
            ranked_csv_text.index("ApexCloud Analytics"),
        )
        self.assertIn("403", ranked_csv_text)
        self.assertIn("waf_blocked", ranked_csv_text)

    def test_ssrf_blocks_loopback_without_allow_private_and_makes_zero_requests(self) -> None:
        poor_url, reqs = self._mock("poor")
        csv_path = self.root / "ssrf.csv"
        csv_path.write_text(
            f"url,email,business_name\n{poor_url}/,owner@local.test,Local Target\n",
            encoding="utf-8",
        )
        out_dir = self.root / "ssrf_out"
        summary = run_batch_outreach(csv_path, out_dir, allow_private_networks=False)

        self.assertEqual(reqs, [])
        self.assertEqual(summary["drafts_generated"], 0)
        self.assertEqual(summary["failed_count"], 1)
        self.assertEqual(summary["failed"][0]["status"], "ssrf_blocked")

    def test_extract_verified_defects_anti_fabrication_on_100_score_site(self) -> None:
        perfect_checks = [
            CheckItem(
                id=f"chk_{i}",
                pillar="geo",
                title=f"Check {i}",
                status="pass",
                score=100,
                weight=0.25,
                evidence="Verified 200 OK",
                recommendation="Maintain configuration",
            )
            for i in range(4)
        ]
        perfect_audit = AuditResult(
            audit_id="aud_perfect",
            url="https://perfect.test/",
            final_url="https://perfect.test/",
            http_status=200,
            ttfb_ms=42,
            overall_score=100,
            grade="A",
            pillar_scores={"geo": 100, "seo": 100, "conversion": 100, "wcag": 100},
            checks=perfect_checks,
            top_defects=[],
            signals={"pages_audited": 1},
            fix_pack=FixPack(llms_txt="# Perfect", robots_txt_patch="", json_ld={}, json_ld_html=""),
            executive_summary="100/100",
            summary_mode="deterministic",
            disclaimer=WCAG_TRIAGE_DISCLAIMER,
            created_at="2026-11-27T00:00:00Z",
        )
        opp = compute_opportunity_score(perfect_audit)
        self.assertEqual(opp, 0)
        defects = extract_verified_defects(perfect_audit, limit=3)
        self.assertEqual(len(defects), 2)
        self.assertTrue(all(d.is_optimization for d in defects))
        self.assertIn("100/100", defects[0].evidence)

    def test_header_injection_and_html_xss_are_neutralized(self) -> None:
        poor_url, _ = self._mock("poor")
        audit = run_audit(poor_url + "/", allow_private_networks=True)
        defects = extract_verified_defects(audit, limit=3)
        prospect = ProspectRow(
            row_index=1,
            raw_url=poor_url,
            raw_email="lead@victim.test",
            company='<script>alert(1)</script>\r\nBcc: evil@attacker.test',
            contact_name='<img src=x onerror=alert(2)>',
        )
        drafts = render_outreach_drafts(prospect, "lead@victim.test", audit, defects, 82)
        self.assertNotIn("\r", drafts["subject"])
        self.assertNotIn("\n", drafts["subject"])
        self.assertNotIn("<script>alert(1)</script>", drafts["html"])
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", drafts["html"])
        self.assertNotIn("<img src=x onerror=alert(2)>", drafts["html"])

    def test_create_gmail_drafts_script_syntax_safety_and_dry_run(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        script_path = repo_root / "launch" / "create_gmail_drafts.sh"
        self.assertTrue(script_path.is_file())
        content = script_path.read_text(encoding="utf-8")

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

        syntax = subprocess.run(
            ["bash", "-n", str(script_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(syntax.returncode, 0, msg=syntax.stderr)

        # Dry-run against generated summary.json
        poor_url, _ = self._mock("poor")
        csv_path = self.root / "sample.csv"
        csv_path.write_text(
            f"url,email,business_name\n{poor_url}/,intake@harborviewlaw.test,Harborview Law Group\n",
            encoding="utf-8",
        )
        out_dir = self.root / "batch_out"
        run_batch_outreach(csv_path, out_dir, allow_private_networks=True)

        dry = subprocess.run(
            ["bash", str(script_path), "--out-dir", str(out_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(dry.returncode, 0, msg=dry.stderr)
        self.assertIn("gmail mutate create-draft", dry.stdout)
        self.assertIn("intake@harborviewlaw.test", dry.stdout)


if __name__ == "__main__":
    unittest.main()
