from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, List, Literal, Mapping, Optional

Pillar = Literal["geo", "seo", "conversion", "wcag"]
CheckStatus = Literal["pass", "warn", "fail"]
SummaryMode = Literal["deterministic", "gemini"]

WCAG_TRIAGE_DISCLAIMER: str = (
    "Automated WCAG 2.1 Level A/AA checks represent technical readiness triage only "
    "(~30-40% automated coverage of WCAG success criteria). This audit is not a legal "
    "ADA, Section 508, or European Accessibility Act (EAA) compliance certification and "
    "does not replace manual keyboard, screen-reader, or VPAT testing."
)


def score_to_grade(score: int) -> str:
    clamped = max(0, min(100, int(score)))
    if clamped >= 90:
        return "A"
    if clamped >= 80:
        return "B"
    if clamped >= 70:
        return "C"
    if clamped >= 60:
        return "D"
    return "F"


def status_from_score(score: int) -> CheckStatus:
    clamped = max(0, min(100, int(score)))
    if clamped >= 80:
        return "pass"
    if clamped >= 40:
        return "warn"
    return "fail"


@dataclass
class CheckItem:
    id: str
    pillar: Pillar
    title: str
    status: CheckStatus
    score: int
    weight: float
    evidence: str
    recommendation: str

    def __post_init__(self) -> None:
        self.score = max(0, min(100, int(self.score)))
        self.weight = float(self.weight)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "pillar": self.pillar,
            "title": self.title,
            "status": self.status,
            "score": self.score,
            "weight": self.weight,
            "evidence": self.evidence,
            "recommendation": self.recommendation,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CheckItem:
        return cls(
            id=str(data["id"]),
            pillar=data["pillar"],
            title=str(data["title"]),
            status=data["status"],
            score=int(data["score"]),
            weight=float(data["weight"]),
            evidence=str(data.get("evidence", "")),
            recommendation=str(data.get("recommendation", "")),
        )


@dataclass
class FixPack:
    llms_txt: str
    robots_txt_patch: str
    json_ld: Dict[str, Any]
    json_ld_html: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "llms_txt": self.llms_txt,
            "robots_txt_patch": self.robots_txt_patch,
            "json_ld": dict(self.json_ld),
            "json_ld_html": self.json_ld_html,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FixPack:
        raw_json_ld = data.get("json_ld")
        json_ld = dict(raw_json_ld) if isinstance(raw_json_ld, Mapping) else {}
        return cls(
            llms_txt=str(data.get("llms_txt", "")),
            robots_txt_patch=str(data.get("robots_txt_patch", "")),
            json_ld=json_ld,
            json_ld_html=str(data.get("json_ld_html", "")),
        )


@dataclass
class AuditResult:
    audit_id: str
    url: str
    final_url: str
    http_status: int
    ttfb_ms: int
    overall_score: int
    grade: str
    pillar_scores: Dict[str, int]
    checks: List[CheckItem]
    top_defects: List[str]
    signals: Dict[str, Any]
    fix_pack: FixPack
    executive_summary: str
    summary_mode: SummaryMode
    disclaimer: str
    created_at: str

    def __post_init__(self) -> None:
        self.http_status = int(self.http_status)
        self.ttfb_ms = max(0, int(self.ttfb_ms))
        self.overall_score = max(0, min(100, int(self.overall_score)))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "audit_id": self.audit_id,
            "url": self.url,
            "final_url": self.final_url,
            "http_status": self.http_status,
            "ttfb_ms": self.ttfb_ms,
            "overall_score": self.overall_score,
            "grade": self.grade,
            "pillar_scores": {str(k): int(v) for k, v in self.pillar_scores.items()},
            "checks": [
                c.to_dict() if isinstance(c, CheckItem) else dict(c) for c in self.checks
            ],
            "top_defects": list(self.top_defects),
            "signals": dict(self.signals),
            "fix_pack": (
                self.fix_pack.to_dict()
                if isinstance(self.fix_pack, FixPack)
                else dict(self.fix_pack)
            ),
            "executive_summary": self.executive_summary,
            "summary_mode": self.summary_mode,
            "disclaimer": self.disclaimer,
            "created_at": self.created_at,
        }

    def to_json(self, indent: Optional[int] = None) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> AuditResult:
        raw_checks = data.get("checks")
        checks: List[CheckItem] = []
        if isinstance(raw_checks, (list, tuple)):
            for c in raw_checks:
                if isinstance(c, CheckItem):
                    checks.append(c)
                elif isinstance(c, Mapping):
                    try:
                        checks.append(CheckItem.from_dict(c))
                    except (KeyError, TypeError, ValueError):
                        continue

        raw_fix_pack = data.get("fix_pack")
        if isinstance(raw_fix_pack, FixPack):
            fix_pack = raw_fix_pack
        elif isinstance(raw_fix_pack, Mapping):
            fix_pack = FixPack.from_dict(raw_fix_pack)
        else:
            fix_pack = FixPack(llms_txt="", robots_txt_patch="", json_ld={}, json_ld_html="")

        raw_pillars = data.get("pillar_scores")
        pillar_scores: Dict[str, int] = {}
        if isinstance(raw_pillars, Mapping):
            for k, v in raw_pillars.items():
                try:
                    pillar_scores[str(k)] = int(v)
                except (TypeError, ValueError):
                    pillar_scores[str(k)] = 0

        raw_defects = data.get("top_defects")
        top_defects = (
            [str(d) for d in raw_defects if d is not None]
            if isinstance(raw_defects, (list, tuple))
            else []
        )

        raw_signals = data.get("signals")
        signals = dict(raw_signals) if isinstance(raw_signals, Mapping) else {}

        def _safe_int(val: Any, default: int = 0) -> int:
            try:
                return int(val)
            except (TypeError, ValueError):
                return default

        return cls(
            audit_id=str(data.get("audit_id", "")),
            url=str(data.get("url", "")),
            final_url=str(data.get("final_url", data.get("url", ""))),
            http_status=_safe_int(data.get("http_status", 0), 0),
            ttfb_ms=_safe_int(data.get("ttfb_ms", 0), 0),
            overall_score=_safe_int(data.get("overall_score", 0), 0),
            grade=str(data.get("grade", "F")),
            pillar_scores=pillar_scores,
            checks=checks,
            top_defects=top_defects,
            signals=signals,
            fix_pack=fix_pack,
            executive_summary=str(data.get("executive_summary", "")),
            summary_mode=data.get("summary_mode", "deterministic"),
            disclaimer=str(data.get("disclaimer", WCAG_TRIAGE_DISCLAIMER)),
            created_at=str(data.get("created_at", "")),
        )
