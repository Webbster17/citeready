from __future__ import annotations

import json
import logging
import math
import os
import urllib.parse
from collections.abc import Mapping, Sequence
from typing import Any, Callable, Dict, List, Optional, Tuple

from citeready.ai.gemini_client import (
    DEFAULT_GEMINI_MODEL,
    GEMINI_INTERACTIONS_URL,
    GeminiAPIError,
    GeminiInteractionsClient,
    sanitize_model_name,
)

logger = logging.getLogger(__name__)

WCAG_DISCLAIMER = (
    "Automated WCAG 2.1 Level A/AA checks represent technical readiness triage "
    "(approximately 30-40% automated coverage of WCAG criteria) and do not "
    "constitute legal ADA, Section 508, or European Accessibility Act (EAA) "
    "compliance certification or replace manual keyboard and screen-reader testing."
)

_PILLAR_WEIGHTS: Dict[str, float] = {
    "geo": 0.35,
    "seo": 0.25,
    "conversion": 0.25,
    "wcag": 0.15,
}

_PILLAR_LABELS: Dict[str, str] = {
    "geo": "AI-Search (GEO/AEO)",
    "seo": "Technical SEO & Crawl",
    "conversion": "Conversion, Trust & Ad-Spend",
    "wcag": "WCAG 2.1 Triage",
}

_PILLAR_IMPACTS: Dict[str, str] = {
    "geo": (
        "Reduces citation visibility in ChatGPT Search, Perplexity, Gemini, "
        "and AI Overviews where #1 organic CTR drops ~58%."
    ),
    "seo": (
        "Limits search-engine crawlability, canonical indexing, and organic "
        "discovery for high-intent buyers."
    ),
    "conversion": (
        "Leaks inbound visitor trust and paid acquisition spend before "
        "prospects book a call or submit a lead form."
    ),
    "wcag": (
        "Creates usability friction for assistive-technology users and "
        "increases automated accessibility litigation exposure."
    ),
}

_PLACEHOLDER_API_KEYS = frozenset(
    {
        "",
        "your-api-key",
        "your_api_key",
        "gemini_api_key_placeholder",
        "AIza_placeholder",
    }
)


def _cfg_get(config: Any, *keys: str, default: Any = "") -> Any:
    if config is None:
        for key in keys:
            val = os.environ.get(key)
            if val is not None and str(val).strip() != "":
                return val
        return default
    if isinstance(config, Mapping):
        for key in keys:
            if key in config and config[key] is not None and str(config[key]).strip() != "":
                return config[key]
        return default
    for key in keys:
        if hasattr(config, key):
            val = getattr(config, key)
            if val is not None and str(val).strip() != "":
                return val
    return default


def _get_field(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _score_to_grade(score: int) -> str:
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


def _readiness_tier(score: int) -> str:
    if score >= 85:
        return "Strong"
    if score >= 70:
        return "Moderate"
    if score >= 50:
        return "At-Risk"
    return "Critical"


def _extract_domain(url: str) -> str:
    parsed = urllib.parse.urlparse(str(url or "").strip())
    return parsed.netloc or str(url or "target site").strip() or "target site"


def _ensure_wcag_disclaimer(raw_disclaimer: str) -> str:
    text = str(raw_disclaimer or "").strip()
    if not text:
        return WCAG_DISCLAIMER
    lowered = text.lower()
    if "30" in lowered and "40" in lowered and ("wcag" in lowered or "triage" in lowered):
        return text
    return f"{text} {WCAG_DISCLAIMER}"


def _normalize_checks(raw_checks: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw_checks, Sequence) or isinstance(raw_checks, (str, bytes)):
        return []
    normalized: List[Dict[str, Any]] = []
    for item in raw_checks:
        pillar = str(_get_field(item, "pillar", "geo") or "geo").strip().lower()
        if pillar not in _PILLAR_WEIGHTS:
            pillar = "geo"
        status = str(_get_field(item, "status", "warn") or "warn").strip().lower()
        if status not in ("pass", "warn", "fail"):
            status = "warn"
        try:
            score = max(0, min(100, int(_get_field(item, "score", 0) or 0)))
        except (TypeError, ValueError):
            score = 0
        try:
            weight = float(_get_field(item, "weight", 1.0) or 1.0)
        except (TypeError, ValueError):
            weight = 1.0
        normalized.append(
            {
                "id": str(_get_field(item, "id", "") or ""),
                "pillar": pillar,
                "title": str(_get_field(item, "title", "Unnamed check") or "Unnamed check"),
                "status": status,
                "score": score,
                "weight": weight,
                "evidence": str(_get_field(item, "evidence", "") or ""),
                "recommendation": str(_get_field(item, "recommendation", "") or ""),
            }
        )
    return normalized


def _normalize_audit(audit_result: Any) -> Dict[str, Any]:
    url = str(_get_field(audit_result, "url", "") or "").strip() or "https://example.com"
    final_url = str(_get_field(audit_result, "final_url", url) or url).strip()
    try:
        http_status = int(_get_field(audit_result, "http_status", 200) or 0)
    except (TypeError, ValueError):
        http_status = 0
    try:
        ttfb_ms = max(0, int(_get_field(audit_result, "ttfb_ms", 0) or 0))
    except (TypeError, ValueError):
        ttfb_ms = 0

    raw_pillars = _get_field(audit_result, "pillar_scores", {}) or {}
    pillar_scores: Dict[str, int] = {}
    for p in ("geo", "seo", "conversion", "wcag"):
        raw_val = (
            raw_pillars.get(p)
            if isinstance(raw_pillars, Mapping)
            else getattr(raw_pillars, p, None)
        )
        if raw_val is not None:
            try:
                pillar_scores[p] = max(0, min(100, int(raw_val)))
            except (TypeError, ValueError):
                pillar_scores[p] = 0
        else:
            pillar_scores[p] = 0

    raw_overall = _get_field(audit_result, "overall_score", None)
    if raw_overall is not None:
        try:
            overall_score = max(0, min(100, int(raw_overall)))
        except (TypeError, ValueError):
            overall_score = 0
    elif any(pillar_scores.values()):
        overall_score = int(
            round(
                sum(pillar_scores[p] * _PILLAR_WEIGHTS[p] for p in _PILLAR_WEIGHTS)
            )
        )
    else:
        overall_score = 0

    raw_grade = str(_get_field(audit_result, "grade", "") or "").strip()
    grade = raw_grade if raw_grade else _score_to_grade(overall_score)

    checks = _normalize_checks(_get_field(audit_result, "checks", []))
    raw_defects = _get_field(audit_result, "top_defects", []) or []
    if isinstance(raw_defects, (str, bytes)):
        raw_defects = [raw_defects]
    elif not isinstance(raw_defects, Sequence):
        raw_defects = []
    top_defects = [str(d) for d in raw_defects if d is not None and str(d).strip()]

    raw_signals = _get_field(audit_result, "signals", {}) or {}
    signals = dict(raw_signals) if isinstance(raw_signals, Mapping) else {}

    raw_fix_pack = _get_field(audit_result, "fix_pack", {}) or {}
    if isinstance(raw_fix_pack, Mapping):
        fix_pack = dict(raw_fix_pack)
    elif hasattr(raw_fix_pack, "to_dict") and callable(raw_fix_pack.to_dict):
        fix_pack = dict(raw_fix_pack.to_dict())
    else:
        fix_pack = {
            "llms_txt": str(getattr(raw_fix_pack, "llms_txt", "") or ""),
            "robots_txt_patch": str(getattr(raw_fix_pack, "robots_txt_patch", "") or ""),
            "json_ld": getattr(raw_fix_pack, "json_ld", {}) or {},
        }

    disclaimer = _ensure_wcag_disclaimer(
        str(_get_field(audit_result, "disclaimer", "") or "")
    )

    return {
        "audit_id": str(_get_field(audit_result, "audit_id", "") or ""),
        "url": url,
        "final_url": final_url,
        "domain": _extract_domain(final_url or url),
        "http_status": http_status,
        "ttfb_ms": ttfb_ms,
        "overall_score": overall_score,
        "grade": grade,
        "readiness_tier": _readiness_tier(overall_score),
        "pillar_scores": pillar_scores,
        "checks": checks,
        "top_defects": top_defects,
        "signals": signals,
        "fix_pack": fix_pack,
        "disclaimer": disclaimer,
    }


def _is_truthy_pixel(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val > 0
    if isinstance(val, str):
        return val.strip().lower() not in ("", "0", "false", "no", "off")
    return bool(val)


def _detect_ad_pixels(signals: Dict[str, Any]) -> List[str]:
    found: List[str] = []
    signal_blob = json.dumps(signals, default=str).lower()
    pixels_raw = signals.get("pixels")
    pixels_map = (
        {str(k).strip().lower(): v for k, v in pixels_raw.items()}
        if isinstance(pixels_raw, Mapping)
        else {}
    )
    checks = (
        ("GA4", ("ga4", "gtag", "google_analytics")),
        ("Google Tag Manager", ("gtm", "tag_manager")),
        ("Meta Pixel", ("meta_pixel", "fbq", "facebook_pixel")),
        ("Google Ads", ("google_ads", "adwords", "aw-")),
        ("LinkedIn Insight", ("linkedin_insight", "lintrk")),
    )
    for label, tokens in checks:
        matched = False
        for tok in tokens:
            val = signals.get(tok)
            if val is True or (isinstance(val, str) and val.strip()):
                matched = True
                break
            if pixels_map and _is_truthy_pixel(pixels_map.get(tok)):
                matched = True
                break
        if matched:
            found.append(label)
        elif any(tok in signal_blob for tok in tokens) and signals.get("ad_pixels"):
            found.append(label)
    if not found and isinstance(pixels_raw, Sequence) and not isinstance(
        pixels_raw, (str, bytes)
    ):
        found = [str(p) for p in pixels_raw if str(p).strip()]
    return found


def _normalize_priorities(
    raw_priorities: Any, fallback: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    if not isinstance(raw_priorities, Sequence) or isinstance(
        raw_priorities, (str, bytes)
    ):
        return fallback
    normalized: List[Dict[str, Any]] = []
    for item in raw_priorities:
        if isinstance(item, Mapping):
            title = str(item.get("title") or "").strip()
            impact = str(item.get("impact") or "").strip()
            action = str(item.get("action") or "").strip()
            if not (title or impact or action):
                continue
            raw_rank = item.get("rank")
            rank = (
                raw_rank
                if raw_rank is not None and str(raw_rank).strip() != ""
                else len(normalized) + 1
            )
            pillar = str(item.get("pillar") or "geo").strip().lower() or "geo"
            normalized.append(
                {
                    "rank": rank,
                    "pillar": pillar,
                    "title": title or action or "Remediation item",
                    "impact": impact,
                    "action": action,
                }
            )
        elif item is not None:
            text = str(item).strip()
            if text:
                normalized.append(
                    {
                        "rank": len(normalized) + 1,
                        "pillar": "geo",
                        "title": text,
                        "impact": "",
                        "action": "",
                    }
                )
    return normalized if normalized else fallback


def _rank_priorities(snap: Dict[str, Any]) -> List[Dict[str, Any]]:
    actionable = [c for c in snap["checks"] if c["status"] in ("fail", "warn")]
    if actionable:
        scored: List[Tuple[float, Dict[str, Any]]] = []
        for chk in actionable:
            sev = 2.0 if chk["status"] == "fail" else 1.0
            p_weight = _PILLAR_WEIGHTS.get(chk["pillar"], 0.25)
            deficit = max(1, 100 - int(chk["score"]))
            c_weight = max(0.0, float(chk["weight"]))
            priority_score = sev * p_weight * deficit * (1.0 + c_weight)
            scored.append((priority_score, chk))
        scored.sort(key=lambda pair: (-pair[0], pair[1]["score"], pair[1]["title"]))

        priorities: List[Dict[str, Any]] = []
        for idx, (_, chk) in enumerate(scored[:5], start=1):
            evidence = chk["evidence"] or f"Check '{chk['title']}' scored {chk['score']}/100 ({chk['status']})."
            action = chk["recommendation"] or f"Remediate '{chk['title']}' to raise {_PILLAR_LABELS.get(chk['pillar'], chk['pillar'])} score."
            priorities.append(
                {
                    "rank": idx,
                    "pillar": chk["pillar"],
                    "title": f"[{chk['status'].upper()}] {chk['title']}",
                    "impact": f"{_PILLAR_IMPACTS.get(chk['pillar'], '')} Evidence: {evidence}",
                    "action": action,
                }
            )
        return priorities

    if snap["top_defects"]:
        return [
            {
                "rank": idx,
                "pillar": "geo",
                "title": defect,
                "impact": _PILLAR_IMPACTS["geo"],
                "action": f"Address reported defect: {defect}",
            }
            for idx, defect in enumerate(snap["top_defects"][:5], start=1)
        ]

    # Zero failures: return proactive maintenance priorities
    return [
        {
            "rank": 1,
            "pillar": "geo",
            "title": "Maintain AI-search freshness and structured entity parity",
            "impact": "Protects citation share as ChatGPT Search, Perplexity, and Gemini refresh indexes.",
            "action": "Keep /llms.txt, AI bot robots.txt rules, and JSON-LD schema synced with new service pages.",
        },
        {
            "rank": 2,
            "pillar": "wcag",
            "title": "Schedule periodic manual WCAG keyboard & screen-reader verification",
            "impact": "Automated checks cover ~30-40% of WCAG criteria; manual testing closes residual compliance risk.",
            "action": "Run quarterly keyboard-only navigation and NVDA/VoiceOver spot-checks on primary conversion funnels.",
        },
    ]


def _derive_quick_wins(
    snap: Dict[str, Any], priorities: List[Dict[str, Any]]
) -> List[str]:
    wins: List[str] = []
    seen = set()

    def _add(item: str) -> None:
        clean = item.strip()
        if clean and clean not in seen:
            seen.add(clean)
            wins.append(clean)

    fp = snap["fix_pack"]
    check_blob = " ".join(
        f"{c['id']} {c['title']} {c['recommendation']}".lower()
        for c in snap["checks"]
        if c["status"] in ("fail", "warn")
    )

    if fp.get("llms_txt") or "llms" in check_blob:
        _add("Deploy the generated /llms.txt file at the site root to give AI engines structured brand and service facts.")
    if fp.get("robots_txt_patch") or "robots" in check_blob or "bot" in check_blob:
        _add("Apply the CiteReady robots.txt AI-crawler allow patch for OAI-SearchBot, GPTBot, PerplexityBot, and ClaudeBot.")
    if fp.get("json_ld") or "json-ld" in check_blob or "schema" in check_blob:
        _add("Embed the generated Organization/LocalBusiness JSON-LD block into the primary page <head>.")
    if "alt" in check_blob or "label" in check_blob or "wcag" in check_blob:
        _add("Add descriptive alt attributes to images and explicit <label> associations on lead-capture form inputs.")
    if "cta" in check_blob or "viewport" in check_blob or "hsts" in check_blob:
        _add("Ensure a high-contrast above-the-fold CTA, mobile viewport meta tag, and HTTPS security headers (HSTS/CSP).")

    for prio in priorities:
        if len(wins) >= 5:
            break
        _add(prio["action"])

    if not wins:
        _add("Publish and verify /llms.txt, AI-crawler robots.txt rules, and JSON-LD schema from the CiteReady Fix Pack.")
    return wins[:5]


def _build_pillar_takeaways(snap: Dict[str, Any]) -> Dict[str, str]:
    ps = snap["pillar_scores"]
    checks_by_pillar: Dict[str, List[Dict[str, Any]]] = {
        p: [] for p in ("geo", "seo", "conversion", "wcag")
    }
    for chk in snap["checks"]:
        checks_by_pillar.setdefault(chk["pillar"], []).append(chk)

    takeaways: Dict[str, str] = {}
    for pillar in ("geo", "seo", "conversion", "wcag"):
        score = ps.get(pillar, 0)
        p_checks = checks_by_pillar.get(pillar, [])
        failing = [c["title"] for c in p_checks if c["status"] == "fail"]
        warning = [c["title"] for c in p_checks if c["status"] == "warn"]
        if failing:
            detail = f"Failing: {', '.join(failing[:2])}."
        elif warning:
            detail = f"Warnings: {', '.join(warning[:2])}."
        elif p_checks:
            detail = "All evaluated checks passed."
        else:
            detail = "No granular checks supplied; score reflects baseline snapshot."
        takeaways[pillar] = f"{_PILLAR_LABELS[pillar]} scored {score}/100. {detail}"
    return takeaways


class Synthesizer:
    """Optional Gemini v1/interactions executive synthesizer with deterministic fallback."""

    def __init__(
        self,
        config: Any = None,
        *,
        transport: Optional[Callable[..., Any]] = None,
        endpoint_url: Optional[str] = None,
        timeout_s: float = 20.0,
    ) -> None:
        self.config = config
        self._transport = transport
        self._endpoint_url = endpoint_url or GEMINI_INTERACTIONS_URL
        parsed_timeout = float(timeout_s)
        if not math.isfinite(parsed_timeout):
            raise ValueError(f"timeout_s must be finite, got {timeout_s!r}")
        self._timeout_s = max(1.0, parsed_timeout)

        raw_key = str(
            _cfg_get(config, "GEMINI_API_KEY", "gemini_api_key", default="")
        ).strip()
        self.api_key: str = "" if raw_key in _PLACEHOLDER_API_KEYS else raw_key

        raw_model = str(
            _cfg_get(
                config,
                "GEMINI_MODEL",
                "gemini_model",
                default=DEFAULT_GEMINI_MODEL,
            )
        ).strip()
        self.model: str = sanitize_model_name(raw_model)

    @property
    def mode(self) -> str:
        return "gemini" if self.api_key else "deterministic"

    def generate_deterministic_structured(
        self, audit_result: Any
    ) -> Dict[str, Any]:
        snap = _normalize_audit(audit_result)
        ps = snap["pillar_scores"]
        priorities = _rank_priorities(snap)
        quick_wins = _derive_quick_wins(snap, priorities)
        pillar_takeaways = _build_pillar_takeaways(snap)

        domain = snap["domain"]
        score = snap["overall_score"]
        grade = snap["grade"]
        tier = snap["readiness_tier"]
        http_status = snap["http_status"]
        ttfb_ms = snap["ttfb_ms"]

        signals = snap["signals"]
        word_count = signals.get("visible_word_count")
        if word_count is None:
            word_count = signals.get("word_count")
        has_numeric_wc = isinstance(word_count, (int, float)) and not isinstance(
            word_count, bool
        )

        # Paragraph 1: Executive Overview
        is_waf = (
            http_status in (403, 429)
            or bool(signals.get("waf_blocked"))
            or bool(signals.get("waf_detected"))
            or signals.get("fetch_state") == "waf_blocked"
        )
        is_spa = (
            bool(signals.get("empty_spa_shell"))
            or bool(signals.get("spa_shell_detected"))
            or signals.get("fetch_state") == "spa_shell"
            or (has_numeric_wc and word_count < 60 and http_status == 200)
        )
        if is_waf:
            special_diag = (
                f"CRITICAL BLOCKER: {domain} returned HTTP {http_status or 403} / WAF bot-protection "
                "challenge signals, which actively blocks AI answer-engine crawlers and prevents "
                "autonomous citation extraction."
            )
        elif is_spa:
            extracted_words = word_count if has_numeric_wc else 0
            special_diag = (
                f"RENDERING BLOCKER: {domain} serves an empty or client-side JavaScript SPA shell "
                f"(extracted words={extracted_words}), leaving non-JS AI "
                "crawlers unable to read core value propositions or service facts."
            )
        else:
            special_diag = (
                f"HTTP {http_status or 200} responded in {ttfb_ms} ms; pillar breakdown is "
                f"GEO {ps['geo']}/100 (35% weight), SEO {ps['seo']}/100 (25%), "
                f"Conversion {ps['conversion']}/100 (25%), and WCAG Triage {ps['wcag']}/100 (15%)."
            )

        p1 = (
            f"{domain} achieved an overall CiteReady Readiness Score of {score}/100 "
            f"(Grade {grade} — {tier} Readiness). {special_diag}"
        )

        # Paragraph 2: Business & Revenue Impact
        weakest_pillar = min(ps, key=lambda p: ps[p])
        ad_pixels = _detect_ad_pixels(snap["signals"])
        if score >= 85 and not [c for c in snap["checks"] if c["status"] == "fail"]:
            p2 = (
                f"{domain} demonstrates strong baseline readiness across AI-search extractability "
                "and conversion trust. Ongoing focus should center on preserving structured-data "
                "parity as new pages launch and validating interactive user flows with manual "
                "accessibility checks."
            )
        else:
            pixel_note = ""
            if ad_pixels and ps["conversion"] < 75:
                pixel_note = (
                    f" Paid tracking pixels detected ({', '.join(ad_pixels)}) alongside a "
                    f"Conversion score of {ps['conversion']}/100 indicate active ad spend is "
                    "currently landing on a leaking conversion funnel."
                )
            p2 = (
                f"The primary drag on revenue and AI visibility is {_PILLAR_LABELS[weakest_pillar]} "
                f"({ps[weakest_pillar]}/100). {_PILLAR_IMPACTS[weakest_pillar]}{pixel_note}"
            )

        # Paragraph 3: Remediation Focus
        if priorities:
            top_titles = "; ".join(p["title"] for p in priorities[:3])
            p3 = f"Top remediation targets: {top_titles}."
        else:
            p3 = "No critical defects detected in the current scan."

        return {
            "executive_summary": f"{p1}\n\n{p2}\n\n{p3}",
            "top_priorities": priorities,
            "quick_wins": quick_wins,
            "pillar_takeaways": pillar_takeaways,
            "wcag_disclaimer": snap["disclaimer"],
            "mode": "deterministic",
            "model": None,
            "interaction_id": None,
            "_snapshot": snap,
        }

    @staticmethod
    def _build_gemini_prompt(snap: Dict[str, Any]) -> str:
        compact_checks = [
            {
                "id": c["id"],
                "pillar": c["pillar"],
                "title": c["title"],
                "status": c["status"],
                "score": c["score"],
                "weight": c["weight"],
                "evidence": c["evidence"][:240],
                "recommendation": c["recommendation"][:240],
            }
            for c in snap["checks"]
            if c["status"] in ("fail", "warn")
        ][:15]
        prompt_payload = {
            "url": snap["url"],
            "final_url": snap["final_url"],
            "http_status": snap["http_status"],
            "ttfb_ms": snap["ttfb_ms"],
            "overall_score": snap["overall_score"],
            "grade": snap["grade"],
            "readiness_tier": snap["readiness_tier"],
            "pillar_scores": snap["pillar_scores"],
            "top_defects": snap["top_defects"][:8],
            "signals": snap["signals"],
            "actionable_checks": compact_checks,
            "required_wcag_disclaimer_note": (
                "Automated WCAG triage covers ~30-40% of criteria and is not legal certification."
            ),
        }
        return (
            "Analyze the following CiteReady website readiness audit JSON and produce a "
            "concise, evidence-backed executive synthesis adhering strictly to the response schema.\n\n"
            + json.dumps(prompt_payload, ensure_ascii=False)
        )

    def synthesize_structured(self, audit_result: Any) -> Dict[str, Any]:
        det = self.generate_deterministic_structured(audit_result)
        snap = det.pop("_snapshot")

        if self.mode != "gemini":
            return det

        try:
            client = GeminiInteractionsClient(
                api_key=self.api_key,
                model=self.model,
                endpoint_url=self._endpoint_url,
                timeout_s=self._timeout_s,
                transport=self._transport,
            )
            prompt = self._build_gemini_prompt(snap)
            resp = client.create_interaction(prompt)
            output_text = resp["output_text"]

            parsed: Optional[Dict[str, Any]] = None
            try:
                maybe = json.loads(output_text)
                if isinstance(maybe, dict):
                    parsed = maybe
            except json.JSONDecodeError:
                parsed = None

            if parsed is not None:
                raw_exec = parsed.get("executive_summary")
                exec_summary = (
                    str(raw_exec).strip() if raw_exec is not None else ""
                ) or det["executive_summary"]
                top_priorities = _normalize_priorities(
                    parsed.get("top_priorities"), det["top_priorities"]
                )
                raw_wins = parsed.get("quick_wins")
                if isinstance(raw_wins, Sequence) and not isinstance(
                    raw_wins, (str, bytes)
                ):
                    cleaned_wins = [
                        str(w).strip()
                        for w in raw_wins
                        if w is not None and str(w).strip()
                    ]
                    quick_wins = cleaned_wins if cleaned_wins else det["quick_wins"]
                else:
                    quick_wins = det["quick_wins"]
                raw_takeaways = parsed.get("pillar_takeaways")
                if isinstance(raw_takeaways, Mapping):
                    cleaned_takeaways = {
                        str(k): str(v).strip()
                        for k, v in raw_takeaways.items()
                        if v is not None and str(v).strip()
                    }
                    pillar_takeaways = (
                        {**det["pillar_takeaways"], **cleaned_takeaways}
                        if cleaned_takeaways
                        else det["pillar_takeaways"]
                    )
                else:
                    pillar_takeaways = det["pillar_takeaways"]
                raw_disc = parsed.get("wcag_disclaimer")
                disclaimer = _ensure_wcag_disclaimer(
                    str(raw_disc if raw_disc is not None else snap["disclaimer"])
                )
            else:
                exec_summary = output_text.strip() or det["executive_summary"]
                top_priorities = det["top_priorities"]
                quick_wins = det["quick_wins"]
                pillar_takeaways = det["pillar_takeaways"]
                disclaimer = snap["disclaimer"]

            return {
                "executive_summary": exec_summary,
                "top_priorities": top_priorities,
                "quick_wins": quick_wins,
                "pillar_takeaways": pillar_takeaways,
                "wcag_disclaimer": disclaimer,
                "mode": "gemini",
                "model": resp.get("model") or self.model,
                "interaction_id": resp.get("interaction_id") or "",
            }
        except (GeminiAPIError, Exception) as exc:
            logger.warning(
                "Gemini synthesis failed (%s); falling back to deterministic synthesis.",
                exc,
            )
            return det

    @staticmethod
    def _format_narrative(structured: Dict[str, Any], snap: Dict[str, Any]) -> str:
        lines: List[str] = [
            f"CiteReady Executive Readiness Summary — {snap['domain']}",
            (
                f"Overall Score: {snap['overall_score']}/100 (Grade {snap['grade']} | "
                f"{snap['readiness_tier']} Readiness) | HTTP {snap['http_status'] or 200} | "
                f"TTFB {snap['ttfb_ms']} ms"
            ),
            "",
            str(structured.get("executive_summary") or "").strip(),
        ]

        priorities = structured.get("top_priorities") or []
        if isinstance(priorities, Sequence) and not isinstance(
            priorities, (str, bytes)
        ):
            prio_lines: List[str] = []
            for idx, prio in enumerate(priorities[:5], start=1):
                if isinstance(prio, Mapping):
                    raw_rank = prio.get("rank", idx)
                    rank = (
                        raw_rank
                        if raw_rank is not None and str(raw_rank).strip() != ""
                        else idx
                    )
                    pillar = str(prio.get("pillar") or "geo").upper()
                    title = str(prio.get("title") or "").strip()
                    impact = str(prio.get("impact") or "").strip()
                    action = str(prio.get("action") or "").strip()
                    if not (title or impact or action):
                        continue
                elif prio is not None:
                    title = str(prio).strip()
                    if not title:
                        continue
                    rank = idx
                    pillar = "GEO"
                    impact = ""
                    action = ""
                else:
                    continue
                prio_lines.append(f"{rank}. [{pillar}] {title}")
                if impact:
                    prio_lines.append(f"   Impact: {impact}")
                if action:
                    prio_lines.append(f"   Action: {action}")
            if prio_lines:
                lines.extend(["", "Top Remediation Priorities:", *prio_lines])

        quick_wins = structured.get("quick_wins") or []
        if isinstance(quick_wins, Sequence) and not isinstance(
            quick_wins, (str, bytes)
        ):
            win_lines = [
                f"- {str(win).strip()}"
                for win in quick_wins[:5]
                if win is not None and str(win).strip()
            ]
            if win_lines:
                lines.extend(
                    ["", "Immediate Quick Wins (48-Hour Fix Pack):", *win_lines]
                )

        disclaimer = _ensure_wcag_disclaimer(
            str(structured.get("wcag_disclaimer") or snap["disclaimer"])
        )
        lines.extend(["", f"Scope Note: {disclaimer}"])
        return "\n".join(lines)

    def generate_executive_summary(self, audit_result: Any) -> Tuple[str, str]:
        """Required PROJECT.md interface: returns (summary_text, 'gemini'|'deterministic')."""
        snap = _normalize_audit(audit_result)
        structured = self.synthesize_structured(audit_result)
        narrative = self._format_narrative(structured, snap)
        mode = "gemini" if structured.get("mode") == "gemini" else "deterministic"
        return narrative, mode
