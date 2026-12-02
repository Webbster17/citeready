from __future__ import annotations

import io
import zipfile
from typing import Any

from citeready.fixpack.generator import render_json_ld_html
from citeready.models import AuditResult
from citeready.reports.security import normalize_audit

_FIXED_ZIP_TIME = (2025, 1, 1, 0, 0, 0)


def _write_zip_entry(zf: zipfile.ZipFile, filename: str, content: str) -> None:
    info = zipfile.ZipInfo(filename=filename, date_time=_FIXED_ZIP_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    zf.writestr(info, content.encode("utf-8"))


def build_fixpack_zip(audit: Any) -> bytes:
    """Build a deterministic ZIP archive containing llms.txt, robots.txt, and schema.jsonld.html."""
    res: AuditResult = normalize_audit(audit)
    fp = res.fix_pack

    llms_txt = fp.llms_txt or ""
    robots_txt = fp.robots_txt_patch or ""
    schema_html = fp.json_ld_html or ""
    if not schema_html and fp.json_ld:
        schema_html = render_json_ld_html(fp.json_ld)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        _write_zip_entry(zf, "llms.txt", llms_txt)
        _write_zip_entry(zf, "robots.txt", robots_txt)
        _write_zip_entry(zf, "schema.jsonld.html", schema_html)
    return buf.getvalue()
