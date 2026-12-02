from __future__ import annotations

import csv
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from citeready.ai.synthesizer import Synthesizer
from citeready.config import Config
from citeready.engine.runner import run_audit
from citeready.models import AuditResult
from citeready.outreach.csv_loader import ProspectRow, load_prospects_csv
from citeready.outreach.draft_renderer import render_outreach_drafts
from citeready.outreach.ranker import (
    VerifiedDefect,
    compute_opportunity_score,
    extract_verified_defects,
    rank_sort_key,
)
from citeready.scanner.types import SSRFError
from citeready.web.validation import RequestValidationError, validate_email, validate_target_url


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(value or "").lower()).strip("-")
    return (slug[:48].strip("-")) or "prospect"


_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n", "\x0b", "\f")


def _csv_safe_cell(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    s = str(value)
    stripped = s.lstrip()
    if (s and s[0] in _FORMULA_PREFIXES) or (
        stripped and stripped[0] in _FORMULA_PREFIXES
    ):
        return "'" + s
    return s


def run_batch_outreach(
    csv_path: Union[str, Path],
    out_dir: Union[str, Path],
    *,
    allow_private_networks: bool = False,
    timeout_s: float = 10.0,
    config: Optional[Config] = None,
) -> Dict[str, Any]:
    """Scan a CSV of prospects, rank by opportunity score, and generate draft-only outreach."""
    rows = load_prospects_csv(csv_path)

    out_root = Path(out_dir)
    drafts_dir = out_root / "drafts"
    drafts_dir.mkdir(parents=True, exist_ok=True)

    effective_cfg = config if config is not None else Config.from_env()
    effective_allow_private = bool(allow_private_networks or effective_cfg.allow_private_networks)
    effective_timeout = float(timeout_s if timeout_s else effective_cfg.scan_timeout_s)
    synthesizer = Synthesizer(effective_cfg) if effective_cfg.gemini_api_key else None

    scannable: List[
        Tuple[
            Tuple[int, int, int, str, int],
            ProspectRow,
            str,
            AuditResult,
            int,
            List[VerifiedDefect],
        ]
    ] = []
    flagged: List[Dict[str, Any]] = []
    failed: List[Dict[str, Any]] = []

    for row in rows:
        try:
            normalized_email = validate_email(row.raw_email, required=True)
        except RequestValidationError as exc:
            failed.append(
                {
                    "row_index": row.row_index,
                    "company": row.company,
                    "email": row.raw_email,
                    "url": row.raw_url,
                    "status": "invalid_email",
                    "http_status": 0,
                    "error": exc.message,
                }
            )
            continue

        try:
            target_url = validate_target_url(row.raw_url)
        except RequestValidationError as exc:
            status = "ssrf_blocked" if exc.code == "ssrf_blocked" else "invalid_url"
            failed.append(
                {
                    "row_index": row.row_index,
                    "company": row.company,
                    "email": normalized_email,
                    "url": row.raw_url,
                    "status": status,
                    "http_status": 0,
                    "error": exc.message,
                }
            )
            continue

        try:
            audit = run_audit(
                target_url,
                allow_private_networks=effective_allow_private,
                timeout_s=effective_timeout,
                max_pages=1,
                max_bytes=effective_cfg.max_response_bytes,
            )
        except SSRFError as exc:
            failed.append(
                {
                    "row_index": row.row_index,
                    "company": row.company,
                    "email": normalized_email,
                    "url": target_url,
                    "status": "ssrf_blocked",
                    "http_status": 0,
                    "error": str(exc),
                }
            )
            continue
        except ValueError as exc:
            failed.append(
                {
                    "row_index": row.row_index,
                    "company": row.company,
                    "email": normalized_email,
                    "url": target_url,
                    "status": "invalid_url",
                    "http_status": 0,
                    "error": str(exc),
                }
            )
            continue

        fetch_state = str(audit.signals.get("fetch_state") or "ok")
        if fetch_state in ("network_error", "invalid_url") or (
            audit.http_status == 0 and audit.signals.get("error_type")
        ):
            failed.append(
                {
                    "row_index": row.row_index,
                    "company": row.company,
                    "email": normalized_email,
                    "url": target_url,
                    "status": fetch_state if fetch_state != "ok" else "network_error",
                    "http_status": int(audit.http_status),
                    "error": str(
                        audit.signals.get("error")
                        or audit.signals.get("error_type")
                        or "Network fetch failed"
                    ),
                }
            )
            continue

        if fetch_state in ("waf_blocked", "http_error", "non_html"):
            waf_detected = bool(audit.signals.get("waf_detected"))
            waf_provider = str(audit.signals.get("waf_provider") or "")
            flagged.append(
                {
                    "row_index": row.row_index,
                    "company": row.company,
                    "email": normalized_email,
                    "url": target_url,
                    "final_url": audit.final_url,
                    "audit_id": audit.audit_id,
                    "status": fetch_state,
                    "http_status": int(audit.http_status),
                    "overall_score": int(audit.overall_score),
                    "waf_detected": waf_detected,
                    "waf_provider": waf_provider,
                    "reason": (
                        f"Site returned HTTP {audit.http_status} ({fetch_state}"
                        + (f", WAF: {waf_provider}" if waf_provider else "")
                        + "); automated DOM outreach draft suppressed."
                    ),
                }
            )
            continue

        if synthesizer is not None:
            summary_text, summary_mode = synthesizer.generate_executive_summary(audit)
            audit.executive_summary = summary_text
            audit.summary_mode = "gemini" if summary_mode == "gemini" else "deterministic"

        opp_score = compute_opportunity_score(audit)
        defects = extract_verified_defects(audit, limit=3)
        sort_key = rank_sort_key(opp_score, audit, defects, row.row_index)
        scannable.append((sort_key, row, normalized_email, audit, opp_score, defects))

    scannable.sort(key=lambda item: item[0])

    ranked_prospects: List[Dict[str, Any]] = []
    used_stems: Dict[str, int] = {}

    for rank, (_sort_key, row, normalized_email, audit, opp_score, defects) in enumerate(
        scannable, start=1
    ):
        drafts = render_outreach_drafts(row, normalized_email, audit, defects, opp_score)
        base_stem = f"{rank:02d}_{_slugify(row.company)}"
        count = used_stems.get(base_stem, 0)
        used_stems[base_stem] = count + 1
        stem = base_stem if count == 0 else f"{base_stem}_{count + 1}"

        eml_path = drafts_dir / f"{stem}.eml"
        html_path = drafts_dir / f"{stem}.html"
        md_path = drafts_dir / f"{stem}.md"

        eml_path.write_bytes(drafts["eml_bytes"])
        html_path.write_text(drafts["html"], encoding="utf-8")
        md_path.write_text(drafts["markdown"], encoding="utf-8")

        ranked_prospects.append(
            {
                "rank": rank,
                "row_index": row.row_index,
                "company": row.company,
                "contact_name": row.contact_name,
                "email": normalized_email,
                "vertical": row.vertical,
                "city": row.city,
                "url": row.raw_url,
                "final_url": audit.final_url or row.raw_url,
                "audit_id": audit.audit_id,
                "http_status": int(audit.http_status),
                "overall_score": int(audit.overall_score),
                "grade": audit.grade,
                "opportunity_score": int(opp_score),
                "pillar_scores": dict(audit.pillar_scores),
                "subject": drafts["subject"],
                "verified_defects": [d.to_dict() for d in defects],
                "eml_path": str(eml_path),
                "html_path": str(html_path),
                "md_path": str(md_path),
                "draft_paths": {
                    "eml": str(eml_path),
                    "html": str(html_path),
                    "md": str(md_path),
                },
            }
        )

    summary_path = out_root / "summary.json"
    ranked_csv_path = out_root / "ranked_prospects.csv"

    summary_payload: Dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "csv_path": str(csv_path),
        "out_dir": str(out_root),
        "total_rows": len(rows),
        "processed_count": len(rows),
        "succeeded": len(ranked_prospects),
        "drafts_generated": len(ranked_prospects),
        "flagged_count": len(flagged),
        "failed_count": len(failed),
        "ranked_prospects": ranked_prospects,
        "flagged": flagged,
        "failed": failed,
        "errors": list(failed),
        "summary_path": str(summary_path),
        "ranked_csv_path": str(ranked_csv_path),
    }

    summary_path.write_text(
        json.dumps(summary_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    csv_columns = [
        "rank",
        "status",
        "company",
        "email",
        "url",
        "opportunity_score",
        "overall_score",
        "grade",
        "http_status",
        "waf_detected",
        "waf_provider",
        "top_defects",
        "subject",
        "eml_path",
        "html_path",
        "md_path",
        "error",
    ]
    with ranked_csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=csv_columns)
        writer.writeheader()
        for item in ranked_prospects:
            defect_summary = "; ".join(
                f"{d['title']} ({d['score']}/100)" for d in item["verified_defects"]
            )
            writer.writerow(
                {
                    k: _csv_safe_cell(v)
                    for k, v in {
                        "rank": item["rank"],
                        "status": "drafted",
                        "company": item["company"],
                        "email": item["email"],
                        "url": item["final_url"],
                        "opportunity_score": item["opportunity_score"],
                        "overall_score": item["overall_score"],
                        "grade": item["grade"],
                        "http_status": item["http_status"],
                        "waf_detected": "false",
                        "waf_provider": "",
                        "top_defects": defect_summary,
                        "subject": item["subject"],
                        "eml_path": item["eml_path"],
                        "html_path": item["html_path"],
                        "md_path": item["md_path"],
                        "error": "",
                    }.items()
                }
            )
        for item in flagged:
            writer.writerow(
                {
                    k: _csv_safe_cell(v)
                    for k, v in {
                        "rank": "",
                        "status": item["status"],
                        "company": item["company"],
                        "email": item["email"],
                        "url": item["url"],
                        "opportunity_score": "",
                        "overall_score": item["overall_score"],
                        "grade": "",
                        "http_status": item["http_status"],
                        "waf_detected": "true" if item["waf_detected"] else "false",
                        "waf_provider": item["waf_provider"],
                        "top_defects": "",
                        "subject": "",
                        "eml_path": "",
                        "html_path": "",
                        "md_path": "",
                        "error": item["reason"],
                    }.items()
                }
            )
        for item in failed:
            writer.writerow(
                {
                    k: _csv_safe_cell(v)
                    for k, v in {
                        "rank": "",
                        "status": item["status"],
                        "company": item["company"],
                        "email": item["email"],
                        "url": item["url"],
                        "opportunity_score": "",
                        "overall_score": "",
                        "grade": "",
                        "http_status": item["http_status"],
                        "waf_detected": "false",
                        "waf_provider": "",
                        "top_defects": "",
                        "subject": "",
                        "eml_path": "",
                        "html_path": "",
                        "md_path": "",
                        "error": item["error"],
                    }.items()
                }
            )

    return summary_payload
