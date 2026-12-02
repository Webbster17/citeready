from __future__ import annotations

from typing import Dict, List, Sequence, Tuple

from citeready.models import CheckItem, score_to_grade

PILLAR_WEIGHTS: Dict[str, float] = {
    "geo": 0.35,
    "seo": 0.25,
    "conversion": 0.25,
    "wcag": 0.15,
}


def compute_pillar_scores(checks: Sequence[CheckItem]) -> Dict[str, int]:
    by_pillar: Dict[str, List[CheckItem]] = {p: [] for p in PILLAR_WEIGHTS}
    for chk in checks:
        if chk.pillar in by_pillar:
            by_pillar[chk.pillar].append(chk)

    scores: Dict[str, int] = {}
    for pillar in PILLAR_WEIGHTS:
        items = by_pillar[pillar]
        if not items:
            scores[pillar] = 0
            continue
        total_weight = sum(c.weight for c in items)
        if total_weight <= 0:
            scores[pillar] = 0
            continue
        weighted_sum = sum(c.score * c.weight for c in items) / total_weight
        scores[pillar] = max(0, min(100, int(round(weighted_sum))))
    return scores


def compute_overall_score(pillar_scores: Dict[str, int]) -> int:
    raw = sum(pillar_scores.get(p, 0) * w for p, w in PILLAR_WEIGHTS.items())
    return max(0, min(100, int(round(raw))))


def rank_top_defects(checks: Sequence[CheckItem], limit: int = 5) -> List[str]:
    candidates: List[Tuple[float, int, str, CheckItem]] = []
    for chk in checks:
        if chk.status in ("fail", "warn"):
            loss = (100 - chk.score) * chk.weight * PILLAR_WEIGHTS.get(chk.pillar, 0.0)
            status_rank = 0 if chk.status == "fail" else 1
            candidates.append((-loss, status_rank, chk.id, chk))
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    return [
        f"[{c.pillar.upper()}] {c.title} — {c.evidence}"
        for _loss, _sr, _cid, c in candidates[:limit]
    ]


def score_summary(checks: Sequence[CheckItem]) -> Tuple[Dict[str, int], int, str]:
    pillar_scores = compute_pillar_scores(checks)
    overall = compute_overall_score(pillar_scores)
    return pillar_scores, overall, score_to_grade(overall)
