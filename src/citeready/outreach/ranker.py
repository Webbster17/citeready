from __future__ import annotations

import urllib.parse
from dataclasses import dataclass
from typing import Any, Dict, List, Sequence, Tuple

from citeready.engine.scorer import PILLAR_WEIGHTS
from citeready.models import AuditResult, CheckItem


@dataclass(frozen=True)
class VerifiedDefect:
    check_id: str
    pillar: str
    title: str
    status: str
    score: int
    evidence: str
    recommendation: str
    is_optimization: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "check_id": self.check_id,
            "pillar": self.pillar,
            "title": self.title,
            "status": self.status,
            "score": self.score,
            "evidence": self.evidence,
            "recommendation": self.recommendation,
            "is_optimization": self.is_optimization,
        }


def compute_opportunity_score(audit: AuditResult) -> int:
    """Compute deterministic 0-100 commercial outreach opportunity score."""
    score = round((100 - int(audit.overall_score)) * 0.55)
    by_id: Dict[str, CheckItem] = {chk.id: chk for chk in audit.checks}

    llms_chk = by_id.get("geo_llms_txt")
    if llms_chk is not None and llms_chk.score < 50:
        score += 12

    robots_chk = by_id.get("geo_ai_robots")
    if robots_chk is not None and robots_chk.score < 80:
        score += 10

    jsonld_chk = by_id.get("geo_json_ld")
    if jsonld_chk is not None and jsonld_chk.score < 60:
        score += 8

    ssr_chk = by_id.get("geo_ssr_extractability")
    if bool(audit.signals.get("spa_shell_detected")) or (
        ssr_chk is not None and ssr_chk.score < 50
    ):
        score += 8

    if int(audit.pillar_scores.get("conversion", 100)) < 80:
        score += 4

    if int(audit.pillar_scores.get("wcag", 100)) < 80:
        score += 3

    return max(0, min(100, int(score)))


def extract_verified_defects(audit: AuditResult, limit: int = 3) -> List[VerifiedDefect]:
    """Extract 2-3 verified findings strictly grounded in CheckItem evidence."""
    max_items = max(1, int(limit))
    candidates: List[Tuple[float, int, str, CheckItem]] = []
    for chk in audit.checks:
        if chk.status in ("fail", "warn"):
            loss = (100 - chk.score) * chk.weight * PILLAR_WEIGHTS.get(chk.pillar, 0.0)
            status_rank = 0 if chk.status == "fail" else 1
            candidates.append((-loss, status_rank, chk.id, chk))
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))

    defects: List[VerifiedDefect] = [
        VerifiedDefect(
            check_id=chk.id,
            pillar=chk.pillar,
            title=chk.title,
            status=chk.status,
            score=chk.score,
            evidence=chk.evidence,
            recommendation=chk.recommendation,
            is_optimization=False,
        )
        for _loss, _sr, _cid, chk in candidates[:max_items]
    ]

    if len(defects) < min(2, max_items):
        opt_candidates: List[Tuple[float, str, CheckItem]] = []
        seen_ids = {d.check_id for d in defects}
        for chk in audit.checks:
            if chk.id in seen_ids:
                continue
            if chk.score < 100:
                loss = (100 - chk.score) * chk.weight * PILLAR_WEIGHTS.get(chk.pillar, 0.0)
                opt_candidates.append((-loss, chk.id, chk))
        opt_candidates.sort(key=lambda item: (item[0], item[1]))
        for _loss, _cid, chk in opt_candidates:
            if len(defects) >= max_items:
                break
            defects.append(
                VerifiedDefect(
                    check_id=chk.id,
                    pillar=chk.pillar,
                    title=chk.title,
                    status=chk.status,
                    score=chk.score,
                    evidence=chk.evidence,
                    recommendation=chk.recommendation,
                    is_optimization=True,
                )
            )

    if len(defects) < min(2, max_items):
        ps = audit.pillar_scores
        defects.append(
            VerifiedDefect(
                check_id="verified_baseline_metrics",
                pillar="geo",
                title="Verified Site Readiness Baseline & Multi-Page Expansion",
                status="pass",
                score=audit.overall_score,
                evidence=(
                    f"Measured overall score {audit.overall_score}/100 (Grade {audit.grade}): "
                    f"GEO {ps.get('geo', 0)}/100, SEO {ps.get('seo', 0)}/100, "
                    f"Conversion {ps.get('conversion', 0)}/100, WCAG triage {ps.get('wcag', 0)}/100 "
                    f"at {audit.ttfb_ms}ms TTFB."
                ),
                recommendation=(
                    "Protect this baseline by adding multi-page /llms-full.txt coverage and "
                    "automated regression monitoring across service and landing pages."
                ),
                is_optimization=True,
            )
        )

    if len(defects) < min(2, max_items):
        defects.append(
            VerifiedDefect(
                check_id="verified_triage_monitoring",
                pillar="wcag",
                title="Continuous AI-Bot & Automated WCAG Triage Regression Guard",
                status="pass",
                score=int(audit.pillar_scores.get("wcag", audit.overall_score)),
                evidence=(
                    f"Homepage passed automated triage at {audit.overall_score}/100 "
                    f"with HTTP {audit.http_status} across {audit.signals.get('pages_audited', 1)} audited URL(s)."
                ),
                recommendation=(
                    "Schedule recurring multi-page checks before theme/CMS releases and pair "
                    "automated WCAG triage (~30-40% coverage) with periodic manual keyboard/screen-reader QA."
                ),
                is_optimization=True,
            )
        )

    return defects[:max_items]


def rank_sort_key(
    opportunity_score: int,
    audit: AuditResult,
    defects: Sequence[VerifiedDefect],
    row_index: int,
) -> Tuple[int, int, int, str, int]:
    """Deterministic ranking: highest opportunity, lowest site score, most defects, domain, row."""
    target = audit.final_url or audit.url
    try:
        domain = (urllib.parse.urlsplit(target).hostname or "").lower()
    except ValueError:
        domain = target.lower()
    real_defect_count = sum(1 for d in defects if not d.is_optimization)
    return (
        -int(opportunity_score),
        int(audit.overall_score),
        -real_defect_count,
        domain,
        int(row_index),
    )
