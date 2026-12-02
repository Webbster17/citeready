from __future__ import annotations

from citeready.outreach.batch import run_batch_outreach
from citeready.outreach.csv_loader import OutreachInputError, ProspectRow, load_prospects_csv
from citeready.outreach.draft_renderer import (
    build_subject,
    render_eml_draft,
    render_html_draft,
    render_markdown_draft,
    render_outreach_drafts,
)
from citeready.outreach.ranker import (
    VerifiedDefect,
    compute_opportunity_score,
    extract_verified_defects,
    rank_sort_key,
)

__all__ = [
    "OutreachInputError",
    "ProspectRow",
    "VerifiedDefect",
    "build_subject",
    "compute_opportunity_score",
    "extract_verified_defects",
    "load_prospects_csv",
    "rank_sort_key",
    "render_eml_draft",
    "render_html_draft",
    "render_markdown_draft",
    "render_outreach_drafts",
    "run_batch_outreach",
]
