from __future__ import annotations

import dataclasses
import json
import os
import sys
import unittest

_SRC_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from citeready.config import Config
from citeready.models import (
    WCAG_TRIAGE_DISCLAIMER,
    AuditResult,
    CheckItem,
    FixPack,
)


class TestConfigAndModels(unittest.TestCase):
    def test_config_defaults(self) -> None:
        cfg = Config.from_env({})
        self.assertEqual(cfg.port, 8765)
        self.assertEqual(cfg.host, "127.0.0.1")
        self.assertEqual(cfg.db_path, "./data/citeready.db")
        self.assertEqual(cfg.citeready_db_path, "./data/citeready.db")
        self.assertEqual(cfg.app_base_url, "http://127.0.0.1:8765")
        self.assertFalse(cfg.allow_private_networks)
        self.assertEqual(cfg.stripe_secret_key, "")
        self.assertEqual(cfg.stripe_webhook_secret, "")
        self.assertEqual(cfg.gemini_api_key, "")
        self.assertEqual(cfg.stripe_mode, "local_simulator")
        self.assertEqual(cfg.ai_mode, "deterministic")

    def test_config_env_overrides(self) -> None:
        for truthy in ("1", "true", "yes", "ON"):
            cfg = Config.from_env(
                {
                    "PORT": "0",
                    "HOST": "0.0.0.0",
                    "CITEREADY_DB_PATH": "/tmp/test.db",
                    "STRIPE_SECRET_KEY": "sk_test_123",
                    "STRIPE_WEBHOOK_SECRET": "whsec_456",
                    "APP_BASE_URL": "https://citeready.example/",
                    "GEMINI_API_KEY": "gm_key_789",
                    "ALLOW_PRIVATE_NETWORKS": truthy,
                }
            )
            self.assertEqual(cfg.port, 0)
            self.assertEqual(cfg.host, "0.0.0.0")
            self.assertEqual(cfg.db_path, "/tmp/test.db")
            self.assertEqual(cfg.citeready_db_path, "/tmp/test.db")
            self.assertEqual(cfg.app_base_url, "https://citeready.example")
            self.assertTrue(cfg.allow_private_networks)
            self.assertEqual(cfg.stripe_mode, "stripe_live")
            self.assertEqual(cfg.ai_mode, "gemini")

        cfg_port = Config.from_env({"PORT": "9123"})
        self.assertEqual(cfg_port.port, 9123)

    def test_config_invalid_port_raises(self) -> None:
        for bad_port in ("not_a_number", "-1", "65536", "70000"):
            with self.subTest(port=bad_port):
                with self.assertRaises(ValueError):
                    Config.from_env({"PORT": bad_port})

    def test_models_dataclasses_and_serialization(self) -> None:
        chk = CheckItem(
            id="geo_llms_txt",
            pillar="geo",
            title="/llms.txt Check",
            status="pass",
            score=105,  # clamped to 100
            weight=0.18,
            evidence="Found valid llms.txt",
            recommendation="Keep updated",
        )
        self.assertEqual(chk.score, 100)

        fp = FixPack(
            llms_txt="# Brand\n",
            robots_txt_patch="User-agent: GPTBot\nAllow: /\n",
            json_ld={"@context": "https://schema.org"},
            json_ld_html='<script type="application/ld+json">{}</script>',
        )
        audit = AuditResult(
            audit_id="aud_123",
            url="https://example.com",
            final_url="https://example.com/",
            http_status=200,
            ttfb_ms=42,
            overall_score=88,
            grade="B",
            pillar_scores={"geo": 90, "seo": 85, "conversion": 88, "wcag": 90},
            checks=[chk],
            top_defects=[],
            signals={"fetch_state": "ok"},
            fix_pack=fp,
            executive_summary="Solid readiness.",
            summary_mode="deterministic",
            disclaimer=WCAG_TRIAGE_DISCLAIMER,
            created_at="2026-11-25T13:30:00Z",
        )

        raw_dict = dataclasses.asdict(audit)
        json_str = audit.to_json()
        parsed = json.loads(json_str)
        self.assertEqual(parsed["audit_id"], "aud_123")
        self.assertEqual(raw_dict["fix_pack"]["llms_txt"], "# Brand\n")

        rehydrated = AuditResult.from_dict(parsed)
        self.assertEqual(rehydrated.overall_score, 88)
        self.assertIsInstance(rehydrated.checks[0], CheckItem)
        self.assertIsInstance(rehydrated.fix_pack, FixPack)
        self.assertEqual(rehydrated.checks[0].id, "geo_llms_txt")


if __name__ == "__main__":
    unittest.main()
