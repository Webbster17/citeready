from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
)

from citeready.config import Config  # noqa: E402
from citeready.models import (  # noqa: E402
    WCAG_TRIAGE_DISCLAIMER,
    AuditResult,
    CheckItem,
    FixPack,
)
from citeready.reports import render_html_report  # noqa: E402
from citeready.web.views import render_dashboard_html, render_landing_html  # noqa: E402

_REPO_ROOT = Path(__file__).resolve().parent.parent
_FORBIDDEN_TOKENS = ("TODO", "TBD", "Lorem ipsum", "{{", "NaN")


def _sample_audit() -> AuditResult:
    return AuditResult(
        audit_id="aud_ui_test_001",
        url="https://austindental.example/",
        final_url="https://austindental.example/",
        http_status=200,
        ttfb_ms=110,
        overall_score=74,
        grade="C",
        pillar_scores={"geo": 65, "seo": 80, "conversion": 78, "wcag": 72},
        checks=[
            CheckItem(
                id="geo_llms_txt",
                pillar="geo",
                title="/llms.txt Existence & Substance",
                status="fail",
                score=0,
                weight=0.2,
                evidence="/llms.txt missing (HTTP 404)",
                recommendation="Publish /llms.txt from the Fix Pack.",
            )
        ],
        top_defects=["/llms.txt missing (HTTP 404)"],
        signals={"fetch_state": "ok"},
        fix_pack=FixPack(
            llms_txt="# Austin Dental\n> Cosmetic dentistry in Austin, TX.\n",
            robots_txt_patch="User-agent: GPTBot\nAllow: /\n",
            json_ld={"@context": "https://schema.org", "@type": "Dentist", "name": "Austin Dental"},
            json_ld_html='<script type="application/ld+json">\n{"@type":"Dentist"}\n</script>',
        ),
        executive_summary="Austin Dental scored 74/100 (Grade C).",
        summary_mode="deterministic",
        disclaimer=WCAG_TRIAGE_DISCLAIMER,
        created_at="2026-12-02T11:00:00Z",
    )


class TestUiAndDeployEnhancements(unittest.TestCase):
    def test_landing_page_includes_roi_showcase_samples_and_no_placeholders(self) -> None:
        html = render_landing_html(Config())
        for expected in (
            'id="roi-calculator"',
            'id="roi-audits"',
            'id="roi-price"',
            'id="roi-revenue"',
            'id="roi-profit"',
            'id="roi-multiple"',
            'id="fixpack-showcase"',
            "sample-url-chip",
            "MOST POPULAR",
            'id="pricing-grid"',
        ):
            self.assertIn(expected, html)

        for plan_id in ("audit_standard", "audit_deep", "solo_monthly", "agency_pro_monthly", "agency_scale_monthly"):
            self.assertIn(f'data-plan-id="{plan_id}"', html)

        for bad in _FORBIDDEN_TOKENS:
            self.assertNotIn(bad, html, msg=f"Forbidden token {bad!r} in landing HTML")

    def test_dashboard_includes_kpis_filters_and_embed_card(self) -> None:
        html = render_dashboard_html(Config())
        for expected in (
            'id="dashboard-kpis"',
            'id="kpi-total-audits"',
            'id="kpi-avg-score"',
            'id="kpi-high-opp"',
            'id="kpi-total-leads"',
            'id="audit-filter-input"',
            'id="audit-grade-filter"',
            'id="embed-snippet-card"',
            'id="embed-snippet-code"',
            'id="copy-embed-btn"',
        ):
            self.assertIn(expected, html)

        for bad in _FORBIDDEN_TOKENS:
            self.assertNotIn(bad, html, msg=f"Forbidden token {bad!r} in dashboard HTML")

    def test_html_report_copy_buttons_respect_entitlement_lock(self) -> None:
        audit = _sample_audit()
        unlocked = render_html_report(audit)
        self.assertIn("copy-fixpack-btn", unlocked)
        self.assertIn('id="fp-llms"', unlocked)
        self.assertIn('id="fp-robots"', unlocked)
        self.assertIn('id="fp-jsonld"', unlocked)

        locked_dict = audit.to_dict()
        locked_dict["fix_pack"] = {"locked": True}
        locked = render_html_report(locked_dict)
        self.assertNotIn("copy-fixpack-btn", locked)
        self.assertNotIn('id="fp-llms"', locked)
        self.assertIn("/fixpack.zip", locked)

    def test_deployment_configs_and_gitignore_sanity(self) -> None:
        dockerfile = (_REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("EXPOSE 8765", dockerfile)
        self.assertIn("PYTHONPATH=/app/src", dockerfile)

        render_yaml = (_REPO_ROOT / "render.yaml").read_text(encoding="utf-8")
        self.assertIn("healthCheckPath: /api/health", render_yaml)
        self.assertIn("ALLOW_PRIVATE_NETWORKS", render_yaml)
        self.assertIn('"0"', render_yaml)

        gitignore = (_REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
        for entry in (".env", "data/", "outreach_drafts/"):
            self.assertIn(entry, gitignore)


if __name__ == "__main__":
    unittest.main()
