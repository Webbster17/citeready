from __future__ import annotations

from typing import Any, Dict, List

from citeready.billing.exceptions import UnknownPlanError

_PLAN_ORDER = (
    "audit_standard",
    "audit_deep",
    "solo_monthly",
    "agency_pro_monthly",
    "agency_scale_monthly",
)

PLANS: Dict[str, Dict[str, Any]] = {
    "audit_standard": {
        "id": "audit_standard",
        "name": "CiteReady Standard Readiness Audit",
        "description": "Single-page AI-Search (GEO/AEO), Technical SEO, Conversion & WCAG readiness audit + Fix Pack.",
        "unit_amount": 14900,
        "currency": "usd",
        "mode": "payment",
        "interval": None,
        "max_pages": 1,
        "features": ["full_audit", "fix_pack", "report_export"],
    },
    "audit_deep": {
        "id": "audit_deep",
        "name": "CiteReady Deep Multi-Page Audit & Custom Pack",
        "description": "Multi-page deep readiness audit with custom schema, llms.txt Fix Pack & executive outreach brief.",
        "unit_amount": 29900,
        "currency": "usd",
        "mode": "payment",
        "interval": None,
        "max_pages": 5,
        "features": [
            "full_audit",
            "deep_audit",
            "fix_pack",
            "report_export",
            "outreach_brief",
        ],
    },
    "solo_monthly": {
        "id": "solo_monthly",
        "name": "CiteReady Solo Monthly",
        "description": "Recurring monthly access for solo founders: full audits, Fix Packs, and HTML/Markdown exports.",
        "unit_amount": 4900,
        "currency": "usd",
        "mode": "subscription",
        "interval": "month",
        "max_pages": 1,
        "features": ["full_audit", "fix_pack", "report_export"],
    },
    "agency_pro_monthly": {
        "id": "agency_pro_monthly",
        "name": "CiteReady Agency Pro Monthly",
        "description": "Agency Pro plan with white-label reports, embeddable lead widget, deep audits, and batch prospecting.",
        "unit_amount": 9900,
        "currency": "usd",
        "mode": "subscription",
        "interval": "month",
        "max_pages": 5,
        "features": [
            "full_audit",
            "deep_audit",
            "fix_pack",
            "report_export",
            "white_label",
            "lead_widget",
            "batch_prospecting",
        ],
    },
    "agency_scale_monthly": {
        "id": "agency_scale_monthly",
        "name": "CiteReady Agency Scale Monthly",
        "description": "Unlimited agency scale plan with multi-brand profiles, API/webhooks, lead widget, and batch outreach.",
        "unit_amount": 19900,
        "currency": "usd",
        "mode": "subscription",
        "interval": "month",
        "max_pages": 5,
        "features": [
            "full_audit",
            "deep_audit",
            "fix_pack",
            "report_export",
            "white_label",
            "lead_widget",
            "batch_prospecting",
            "unlimited_audits",
            "multi_brand",
            "api_webhooks",
        ],
    },
}


def get_plan(plan_id: str) -> Dict[str, Any]:
    """Return a defensive copy of a plan definition or raise UnknownPlanError."""
    key = str(plan_id or "").strip()
    if key not in PLANS:
        raise UnknownPlanError(f"Unknown plan_id: {plan_id!r}")
    plan = dict(PLANS[key])
    plan["features"] = list(plan["features"])
    return plan


def list_plans() -> List[Dict[str, Any]]:
    """Return all CiteReady plans in canonical display order."""
    return [get_plan(plan_id) for plan_id in _PLAN_ORDER]
