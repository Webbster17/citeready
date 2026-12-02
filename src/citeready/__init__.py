from __future__ import annotations

from typing import Any

from citeready.config import Config
from citeready.models import (
    WCAG_TRIAGE_DISCLAIMER,
    AuditResult,
    CheckItem,
    FixPack,
    score_to_grade,
    status_from_score,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "Config",
    "CheckItem",
    "FixPack",
    "AuditResult",
    "WCAG_TRIAGE_DISCLAIMER",
    "score_to_grade",
    "status_from_score",
    "run_audit",
    "generate_fix_pack",
    "SSRFError",
]


def __getattr__(name: str) -> Any:
    if name == "run_audit":
        from citeready.engine import run_audit

        return run_audit
    if name == "generate_fix_pack":
        from citeready.fixpack import generate_fix_pack

        return generate_fix_pack
    if name == "SSRFError":
        from citeready.scanner import SSRFError

        return SSRFError
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
