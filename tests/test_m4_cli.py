from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from citeready.billing.stripe_service import StripeService
from citeready.db.database import Database

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = _REPO_ROOT / "src"

_SAMPLE_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Harborview Law Group | Austin Injury Attorneys</title>
  <meta name="description" content="Trusted personal injury representation in Austin, Texas.">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
</head>
<body>
  <main>
    <h1>Harborview Law Group</h1>
    <p>Dedicated trial lawyers serving Central Texas families.</p>
    <img src="/team.jpg">
    <a href="tel:+15125550199">Call (512) 555-0199</a>
  </main>
</body>
</html>
"""


def _start_mock_target() -> Tuple[ThreadingHTTPServer, str, List[str]]:
    requests_seen: List[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            requests_seen.append(self.path)
            if self.path == "/":
                body = _SAMPLE_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
            elif self.path == "/robots.txt":
                body = b"User-agent: *\nAllow: /\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
            else:
                body = b"Not Found"
                self.send_response(404)
                self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}", requests_seen


class TestM4Cli(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp_dir.name)
        self.db_path = self.root / "cli_test.db"
        self.servers: List[ThreadingHTTPServer] = []

    def tearDown(self) -> None:
        for srv in self.servers:
            srv.shutdown()
            srv.server_close()
        self.tmp_dir.cleanup()

    def _run_cli(
        self,
        args: List[str],
        *,
        env_overrides: Optional[Dict[str, str]] = None,
        timeout: float = 20.0,
    ) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = (
            f"{_SRC_DIR}{os.pathsep}{existing_pp}" if existing_pp else str(_SRC_DIR)
        )
        env["CITEREADY_DB_PATH"] = str(self.db_path)
        env["ALLOW_PRIVATE_NETWORKS"] = "0"
        if env_overrides:
            env.update(env_overrides)
        return subprocess.run(
            [sys.executable, "-m", "citeready", *args],
            cwd=str(_REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def test_help_and_unknown_subcommand(self) -> None:
        res = self._run_cli(["--help"])
        self.assertEqual(res.returncode, 0, msg=res.stderr)
        for sub in ("serve", "scan", "batch-outreach", "verify-webhook", "export-report"):
            self.assertIn(sub, res.stdout)

        bad = self._run_cli(["unknown-command"])
        self.assertNotEqual(bad.returncode, 0)
        self.assertNotIn("Traceback", bad.stderr)

    def test_serve_ephemeral_port_and_sigterm_shutdown(self) -> None:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(_SRC_DIR)
        env["CITEREADY_DB_PATH"] = str(self.db_path)
        proc = subprocess.Popen(
            [sys.executable, "-m", "citeready", "serve", "--host", "127.0.0.1", "--port", "0"],
            cwd=str(_REPO_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert proc.stdout is not None
            first_line = proc.stdout.readline().strip()
            match = re.search(r"(http://127\.0\.0\.1:\d+)", first_line)
            self.assertIsNotNone(match, msg=f"Expected bound URL in stdout, got {first_line!r}")
            base_url = match.group(1)
            port = int(base_url.rsplit(":", 1)[1])
            self.assertNotIn(port, (5000, 7000))

            with urllib.request.urlopen(f"{base_url}/api/health", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                payload = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(payload["status"], "ok")

            proc.send_signal(signal.SIGTERM)
            rc = proc.wait(timeout=10)
            stderr = proc.stderr.read() if proc.stderr else ""
            self.assertEqual(rc, 0, msg=stderr)
            self.assertNotIn("Traceback", stderr)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            if proc.stdout is not None:
                proc.stdout.close()
            if proc.stderr is not None:
                proc.stderr.close()

    def test_serve_rejects_forbidden_ports_5000_and_7000(self) -> None:
        for forbidden in ("5000", "7000"):
            res = self._run_cli(["serve", "--port", forbidden])
            self.assertNotEqual(res.returncode, 0)
            self.assertIn(forbidden, res.stderr)
            self.assertNotIn("Traceback", res.stderr)

    def test_scan_json_md_html_and_export_report_roundtrip(self) -> None:
        srv, target_url, _reqs = _start_mock_target()
        self.servers.append(srv)

        scan_res = self._run_cli(["scan", target_url + "/", "--allow-private", "--format", "json"])
        self.assertEqual(scan_res.returncode, 0, msg=scan_res.stderr)
        data = json.loads(scan_res.stdout)
        audit_id = data["audit_id"]
        self.assertIn("pillar_scores", data)
        self.assertIn("30-40%", data["disclaimer"])

        # Verify persisted in SQLite DB
        with Database(self.db_path) as db:
            saved = db.get_audit(audit_id)
            self.assertIsNotNone(saved)

        # Test scan --out-dir in md and html formats
        out_dir = self.root / "scan_out"
        md_scan = self._run_cli(
            ["scan", target_url + "/", "--allow-private", "--format", "md", "--out-dir", str(out_dir)]
        )
        self.assertEqual(md_scan.returncode, 0, msg=md_scan.stderr)
        md_file = Path(md_scan.stdout.strip())
        self.assertTrue(md_file.is_file())
        self.assertIn("30-40%", md_file.read_text(encoding="utf-8"))

        # Test export-report html, md, and zip
        export_html = self.root / "exported.html"
        export_md = self.root / "exported.md"
        export_zip = self.root / "fixpack.zip"

        for fmt, out_path in (("html", export_html), ("md", export_md), ("zip", export_zip)):
            exp_res = self._run_cli(
                ["export-report", "--audit-id", audit_id, "--format", fmt, "--out", str(out_path)]
            )
            self.assertEqual(exp_res.returncode, 0, msg=exp_res.stderr)
            self.assertTrue(out_path.is_file())

        self.assertIn("Harborview Law Group", export_html.read_text(encoding="utf-8"))
        self.assertIn("30-40%", export_md.read_text(encoding="utf-8"))
        with zipfile.ZipFile(export_zip, "r") as zf:
            self.assertIsNone(zf.testzip())
            names = set(zf.namelist())
            self.assertTrue({"llms.txt", "robots.txt", "schema.jsonld.html"}.issubset(names))

        missing_exp = self._run_cli(
            ["export-report", "--audit-id", "aud_does_not_exist", "--format", "html", "--out", str(self.root / "x.html")]
        )
        self.assertEqual(missing_exp.returncode, 1)
        self.assertNotIn("Traceback", missing_exp.stderr)

    def test_scan_rejects_ssrf_invalid_url_and_network_error(self) -> None:
        srv, target_url, reqs = _start_mock_target()
        self.servers.append(srv)

        ssrf_res = self._run_cli(["scan", target_url + "/"])
        self.assertNotEqual(ssrf_res.returncode, 0)
        self.assertEqual(reqs, [])
        self.assertNotIn("Traceback", ssrf_res.stderr)

        bad_url_res = self._run_cli(["scan", "not-a-url"])
        self.assertNotEqual(bad_url_res.returncode, 0)
        self.assertNotIn("Traceback", bad_url_res.stderr)

        bad_fmt = self._run_cli(["scan", target_url + "/", "--allow-private", "--format", "pdf"])
        self.assertNotEqual(bad_fmt.returncode, 0)

        # Closed ephemeral port should exit non-zero cleanly
        closed_srv = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        closed_port = closed_srv.server_address[1]
        closed_srv.server_close()
        net_err = self._run_cli(["scan", f"http://127.0.0.1:{closed_port}/", "--allow-private"])
        self.assertNotEqual(net_err.returncode, 0)
        self.assertNotIn("Traceback", net_err.stderr)

    def test_verify_webhook_valid_tampered_wrong_secret_expired_missing_file(self) -> None:
        payload_path = self.root / "event.json"
        raw_bytes = b'{"id": "evt_123", "type": "checkout.session.completed", "note": "caf\xc3\xa9"}\n'
        payload_path.write_bytes(raw_bytes)
        secret = "whsec_test_signing_key"
        sig = StripeService.sign_test_payload(raw_bytes, secret)

        ok_res = self._run_cli(
            ["verify-webhook", "--payload", str(payload_path), "--signature", sig, "--secret", secret]
        )
        self.assertEqual(ok_res.returncode, 0, msg=ok_res.stderr)
        self.assertIn("Valid Stripe webhook signature", ok_res.stdout)

        # Tampered byte
        tampered_path = self.root / "tampered.json"
        tampered_path.write_bytes(raw_bytes + b" ")
        bad_bytes = self._run_cli(
            ["verify-webhook", "--payload", str(tampered_path), "--signature", sig, "--secret", secret]
        )
        self.assertEqual(bad_bytes.returncode, 1)

        # Wrong secret
        wrong_secret = self._run_cli(
            ["verify-webhook", "--payload", str(payload_path), "--signature", sig, "--secret", "whsec_wrong"]
        )
        self.assertEqual(wrong_secret.returncode, 1)

        # Expired timestamp (> 300s)
        expired_sig = StripeService.sign_test_payload(raw_bytes, secret, timestamp=int(time.time()) - 400)
        expired_res = self._run_cli(
            ["verify-webhook", "--payload", str(payload_path), "--signature", expired_sig, "--secret", secret]
        )
        self.assertEqual(expired_res.returncode, 1)

        # Missing file
        missing_res = self._run_cli(
            ["verify-webhook", "--payload", str(self.root / "missing.json"), "--signature", sig, "--secret", secret]
        )
        self.assertEqual(missing_res.returncode, 1)
        self.assertNotIn("Traceback", missing_res.stderr)

    def test_batch_outreach_cli_valid_and_error_paths(self) -> None:
        srv, target_url, _ = _start_mock_target()
        self.servers.append(srv)

        csv_path = self.root / "leads.csv"
        csv_path.write_text(
            f"url,email,business_name\n{target_url}/,intake@harborviewlaw.test,Harborview Law Group\n",
            encoding="utf-8",
        )
        out_dir = self.root / "cli_outreach"
        res = self._run_cli(
            ["batch-outreach", "--csv", str(csv_path), "--out-dir", str(out_dir), "--allow-private"]
        )
        self.assertEqual(res.returncode, 0, msg=res.stderr)
        summary = json.loads(res.stdout)
        self.assertEqual(summary["drafts_generated"], 1)
        self.assertTrue((out_dir / "summary.json").is_file())

        # Empty CSV exits non-zero cleanly without traceback
        empty_csv = self.root / "empty.csv"
        empty_csv.write_text("", encoding="utf-8")
        empty_res = self._run_cli(
            ["batch-outreach", "--csv", str(empty_csv), "--out-dir", str(self.root / "e_out")]
        )
        self.assertNotEqual(empty_res.returncode, 0)
        self.assertNotIn("Traceback", empty_res.stderr)

        # All-SSRF blocked exits non-zero cleanly
        ssrf_res = self._run_cli(
            ["batch-outreach", "--csv", str(csv_path), "--out-dir", str(self.root / "s_out")]
        )
        self.assertNotEqual(ssrf_res.returncode, 0)
        self.assertNotIn("Traceback", ssrf_res.stderr)


if __name__ == "__main__":
    unittest.main()
