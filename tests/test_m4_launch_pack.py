from __future__ import annotations

import ast
import csv
import importlib.util
import os
import re
import subprocess
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from citeready.billing.plans import list_plans

_REPO_ROOT = Path(__file__).resolve().parent.parent

_PLACEHOLDER_PATTERNS = (
    re.compile(r"\bTODO\b"),
    re.compile(r"\bTBD\b"),
    re.compile(r"\bFIXME\b"),
    re.compile(r"\[INSERT"),
    re.compile(r"\[YOUR "),
    re.compile(r"\[YOUR_"),
    re.compile(r"<YOUR_"),
    re.compile(r"LOREM IPSUM", re.IGNORECASE),
    re.compile(r"YOUR_COMPANY_HERE"),
    re.compile(r"\[COMPANY"),
    re.compile(r"\[NAME\]"),
    re.compile(r"\[URL\]"),
    re.compile(r"\[EMAIL\]"),
    re.compile(r"coming soon", re.IGNORECASE),
    re.compile(r"\{\{"),
)

_CANONICAL_MARKET_DOMAINS = (
    "firstpagesage.com",
    "instantpress.co",
    "peec.ai",
    "otterly.ai",
    "tryprofound.com",
    "seoptimer.com",
    "mywebaudit.com",
    "vendasta.com",
    "conversionscore.ai",
    "beleaded.com",
    "levelaccess.com",
    "equalweb.com",
)


class TestM4LaunchPackAndDocs(unittest.TestCase):
    def test_root_deliverable_files_exist_and_align_with_plans_and_config(self) -> None:
        for fname in ("MONETIZATION.md", "LAUNCH_GUIDE.md", "README.md", ".env.example", "requirements.txt"):
            path = _REPO_ROOT / fname
            self.assertTrue(path.is_file(), msg=f"Missing root file: {fname}")
            self.assertGreater(len(path.read_text(encoding="utf-8").strip()), 50)

        monetization = (_REPO_ROOT / "MONETIZATION.md").read_text(encoding="utf-8")
        for plan in list_plans():
            dollars = f"${plan['unit_amount'] // 100}"
            self.assertIn(dollars, monetization)
            self.assertIn(plan["id"], monetization)

        matched_domains = [d for d in _CANONICAL_MARKET_DOMAINS if d in monetization]
        self.assertEqual(len(matched_domains), 12)
        self.assertIn("30-40%", monetization)
        self.assertIn("not", monetization.lower())
        self.assertIn("certification", monetization.lower())

        env_text = (_REPO_ROOT / ".env.example").read_text(encoding="utf-8")
        for key in (
            "HOST=",
            "PORT=8765",
            "CITEREADY_DB_PATH=",
            "APP_BASE_URL=",
            "STRIPE_SECRET_KEY=",
            "STRIPE_WEBHOOK_SECRET=",
            "GEMINI_API_KEY=",
            "GEMINI_MODEL=",
            "ALLOW_PRIVATE_NETWORKS=",
            "CITEREADY_REQUIRE_ENTITLEMENT=",
        ):
            self.assertIn(key, env_text)

        readme = (_REPO_ROOT / "README.md").read_text(encoding="utf-8")
        for cmd in ("serve", "scan", "batch-outreach", "verify-webhook", "export-report"):
            self.assertIn(cmd, readme)
        self.assertIn("PYTHONPATH=src python3 -m unittest discover -s tests -v", readme)
        self.assertIn("python3 -m unittest discover -s e2e_tests -v", readme)

    def test_launch_guide_and_repo_safety_boundaries(self) -> None:
        guide = (_REPO_ROOT / "LAUNCH_GUIDE.md").read_text(encoding="utf-8")
        for required in ("rasoliver17@gmail.com", "stripe", "gmail", "docs", "canva", "gemini"):
            self.assertIn(required, guide.lower())

        scan_targets = [
            _REPO_ROOT / ".env.example",
            _REPO_ROOT / "MONETIZATION.md",
            _REPO_ROOT / "LAUNCH_GUIDE.md",
            _REPO_ROOT / "README.md",
        ]
        scan_targets.extend((_REPO_ROOT / "launch").rglob("*"))
        scan_targets.extend((_REPO_ROOT / "src").rglob("*.py"))

        bad_send_re = re.compile(r"(gmail\s+mutate\s+send\b|smtplib\.SMTP\s*\()")
        bad_key_re = re.compile(r"(sk_live_[A-Za-z0-9]{10,}|rk_live_[A-Za-z0-9]{10,}|AIzaSy[A-Za-z0-9_-]{10,})")
        for path in scan_targets:
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            self.assertIsNone(bad_send_re.search(text), msg=f"Forbidden send pattern in {path}")
            self.assertIsNone(bad_key_re.search(text), msg=f"Forbidden key pattern in {path}")

    def test_launch_emails_social_docs_creatives_and_sample_csv(self) -> None:
        launch_dir = _REPO_ROOT / "launch"
        emails = list((launch_dir / "emails").glob("*"))
        self.assertGreaterEqual(len([p for p in emails if p.suffix == ".md"]), 2)
        html_emails = [p for p in emails if p.suffix == ".html"]
        self.assertGreaterEqual(len(html_emails), 2)
        for p in html_emails:
            text = p.read_text(encoding="utf-8")
            self.assertIn('style="', text)
            self.assertNotIn("| --- |", text)
            self.assertNotIn("example.com", text.lower())

        social_files = {p.name for p in (launch_dir / "social").glob("*.md")}
        self.assertTrue(
            {"product_hunt.md", "linkedin_launch.md", "x_twitter_thread.md", "reddit_indiehackers.md"}.issubset(
                social_files
            )
        )

        docs_files = list((launch_dir / "docs").glob("*.md"))
        self.assertGreaterEqual(len(docs_files), 3)
        for doc in docs_files:
            text = doc.read_text(encoding="utf-8")
            self.assertNotIn("<div", text.lower())
            self.assertNotIn("<table", text.lower())
            self.assertNotIn("file:///", text.lower())
            self.assertNotIn("```mermaid", text.lower())
            self.assertIsNone(
                re.search(r"\$\$|\$[^\d\s$][^$\n]*\$", text),
                msg=f"Unexpected LaTeX math span in {doc}",
            )

        creatives_dir = launch_dir / "creatives"
        svgs = list(creatives_dir.glob("*.svg"))
        self.assertEqual(len(svgs), 4)
        for svg in svgs:
            ET.parse(svg)
            self.assertNotIn("example.com", svg.read_text(encoding="utf-8").lower())

        canva_csv = creatives_dir / "canva_bulk_matrix.csv"
        with canva_csv.open("r", encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
        self.assertGreaterEqual(len(rows), 4)
        dims = {r["dimensions"] for r in rows}
        self.assertEqual(dims, {"1200x627", "1080x1350", "1080x1920", "1920x1080"})

        sample_csv = launch_dir / "sample_prospects.csv"
        sample_text = sample_csv.read_text(encoding="utf-8")
        self.assertNotIn("example.com", sample_text.lower())
        with sample_csv.open("r", encoding="utf-8", newline="") as fh:
            sample_rows = list(csv.DictReader(fh))
        self.assertEqual(len(sample_rows), 5)

        # Zero placeholders across all launch/ text assets
        for path in launch_dir.rglob("*"):
            if path.is_file() and path.suffix in {".md", ".html", ".txt", ".csv", ".svg", ".sh"}:
                content = path.read_text(encoding="utf-8")
                for pat in _PLACEHOLDER_PATTERNS:
                    self.assertIsNone(
                        pat.search(content),
                        msg=f"Placeholder {pat.pattern!r} found in {path}",
                    )

        # Script executable & bash -n
        script_path = launch_dir / "create_gmail_drafts.sh"
        self.assertTrue(os.access(script_path, os.X_OK))
        res = subprocess.run(["bash", "-n", str(script_path)], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, msg=res.stderr)

    def test_m4_python_modules_are_stdlib_only(self) -> None:
        m4_py_files = [
            _REPO_ROOT / "src" / "citeready" / "cli.py",
            _REPO_ROOT / "src" / "citeready" / "__main__.py",
            *(_REPO_ROOT / "src" / "citeready" / "outreach").glob("*.py"),
        ]
        for path in m4_py_files:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            imported_roots = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        imported_roots.add(alias.name.split(".")[0])
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported_roots.add(node.module.split(".")[0])
            for top in imported_roots:
                if top in ("__future__", "citeready"):
                    continue
                if hasattr(sys, "stdlib_module_names"):
                    self.assertIn(top, sys.stdlib_module_names, msg=f"Non-stdlib import {top} in {path}")
                else:
                    spec = importlib.util.find_spec(top)
                    self.assertIsNotNone(spec, msg=f"Unresolvable import {top} in {path}")
                    origin = getattr(spec, "origin", "") or ""
                    self.assertNotIn("site-packages", origin, msg=f"Third-party import {top} in {path}")
                    self.assertNotIn("dist-packages", origin, msg=f"Third-party import {top} in {path}")


if __name__ == "__main__":
    unittest.main()
