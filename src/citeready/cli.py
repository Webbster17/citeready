from __future__ import annotations

import argparse
import json
import signal
import sys
import threading
from pathlib import Path
from typing import Any, Optional, Sequence

from citeready.ai.synthesizer import Synthesizer
from citeready.billing.exceptions import WebhookSignatureError
from citeready.billing.stripe_service import StripeService
from citeready.config import Config
from citeready.db.database import Database, DatabaseError
from citeready.engine.runner import run_audit
from citeready.outreach import OutreachInputError, run_batch_outreach
from citeready.reports import (
    build_fixpack_zip,
    render_html_report,
    render_markdown_report,
)
from citeready.scanner.types import SSRFError
from citeready.web.server import create_app
from citeready.web.validation import RequestValidationError, validate_target_url

_FORBIDDEN_PORTS = frozenset({5000, 7000})


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="citeready",
        description="CiteReady AI-Search (GEO/AEO), Technical SEO, Conversion & WCAG Triage CLI",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve_p = subparsers.add_parser("serve", help="Start the CiteReady HTTP server")
    serve_p.add_argument(
        "--host",
        default=None,
        help="Bind host (default: HOST env or 127.0.0.1)",
    )
    serve_p.add_argument(
        "--port",
        type=int,
        default=None,
        help="Bind port, 0 for ephemeral (default: PORT env or 8765)",
    )

    scan_p = subparsers.add_parser("scan", help="Run a CiteReady readiness audit on a URL")
    scan_p.add_argument("url", help="Target website URL")
    scan_p.add_argument(
        "--allow-private",
        action="store_true",
        default=False,
        help="Allow scanning loopback/private network targets (testing only)",
    )
    scan_p.add_argument(
        "--out-dir",
        default=None,
        help="Directory to write <audit_id>.<format> (prints to stdout if omitted)",
    )
    scan_p.add_argument(
        "--format",
        choices=("json", "md", "html"),
        default="json",
        help="Output format (default: json)",
    )
    scan_p.add_argument(
        "--db",
        default=None,
        help="Optional SQLite DB path override",
    )

    batch_p = subparsers.add_parser(
        "batch-outreach",
        help="Scan a CSV of prospects, rank opportunities, and generate draft-only outreach",
    )
    batch_p.add_argument("--csv", required=True, help="Path to prospect CSV file")
    batch_p.add_argument("--out-dir", required=True, help="Directory for outreach artifacts")
    batch_p.add_argument(
        "--allow-private",
        action="store_true",
        default=False,
        help="Allow scanning loopback/private network targets (testing only)",
    )

    verify_p = subparsers.add_parser(
        "verify-webhook",
        help="Verify a Stripe raw-body HMAC-SHA256 webhook signature",
    )
    verify_p.add_argument("--payload", required=True, help="Path to raw payload bytes file")
    verify_p.add_argument("--signature", required=True, help="Stripe-Signature header value")
    verify_p.add_argument("--secret", required=True, help="Stripe webhook signing secret")

    export_p = subparsers.add_parser(
        "export-report",
        help="Export a persisted audit report or Fix-Pack ZIP by audit_id",
    )
    export_p.add_argument("--audit-id", required=True, help="Saved CiteReady audit ID")
    export_p.add_argument(
        "--format",
        required=True,
        choices=("html", "md", "zip"),
        help="Export format (html, md, or zip)",
    )
    export_p.add_argument("--out", required=True, help="Output file path")
    export_p.add_argument(
        "--db",
        default=None,
        help="Optional SQLite DB path override",
    )

    return parser


def _cmd_serve(args: argparse.Namespace) -> int:
    cfg = Config.from_env()
    if args.host is not None:
        cleaned_host = args.host.strip()
        if not cleaned_host:
            print("Error: --host cannot be empty", file=sys.stderr)
            return 2
        cfg.host = cleaned_host
    if args.port is not None:
        if not (0 <= args.port <= 65535):
            print(
                f"Error: --port must be between 0 and 65535, got {args.port}",
                file=sys.stderr,
            )
            return 2
        cfg.port = args.port

    if cfg.port in _FORBIDDEN_PORTS:
        print(
            f"Error: Port {cfg.port} is disallowed on macOS (ports 5000 and 7000 are reserved).",
            file=sys.stderr,
        )
        return 2

    app = create_app(cfg)
    print(f"CiteReady listening on {app.base_url}", flush=True)

    is_main = threading.current_thread() is threading.main_thread()
    prev_sigterm: Any = None

    def _handle_sigterm(_signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt

    if is_main:
        prev_sigterm = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, _handle_sigterm)

    try:
        app.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        if is_main and prev_sigterm is not None:
            signal.signal(signal.SIGTERM, prev_sigterm)
        app.stop()
    return 0


def _cmd_scan(args: argparse.Namespace) -> int:
    cfg = Config.from_env()
    if args.db:
        cfg.db_path = args.db
    allow_private = bool(args.allow_private or cfg.allow_private_networks)

    try:
        target_url = validate_target_url(args.url)
    except (RequestValidationError, SSRFError, ValueError) as exc:
        print(f"Error: Invalid or disallowed URL {args.url!r}: {exc}", file=sys.stderr)
        return 1

    try:
        audit = run_audit(
            target_url,
            allow_private_networks=allow_private,
            timeout_s=cfg.scan_timeout_s,
            max_pages=1,
            max_bytes=cfg.max_response_bytes,
        )
    except (SSRFError, ValueError) as exc:
        print(f"Error: Scan blocked or failed for {target_url}: {exc}", file=sys.stderr)
        return 1

    fetch_state = str(audit.signals.get("fetch_state") or "")
    if fetch_state == "network_error" or (
        audit.http_status == 0 and audit.signals.get("error_type")
    ):
        err_type = audit.signals.get("error_type") or "network_error"
        err_msg = audit.signals.get("error") or "Failed to fetch target URL"
        print(f"Error fetching {target_url}: {err_type}: {err_msg}", file=sys.stderr)
        return 1

    summary, summary_mode = Synthesizer(cfg).generate_executive_summary(audit)
    audit.executive_summary = summary
    audit.summary_mode = "gemini" if summary_mode == "gemini" else "deterministic"

    with Database.from_config(cfg) as db:
        db.save_audit(audit)
        brand = db.get_brand_profile("default")

    if args.format == "json":
        rendered = audit.to_json(indent=2)
    elif args.format == "md":
        rendered = render_markdown_report(audit, brand=brand)
    else:
        rendered = render_html_report(audit, brand=brand)

    if args.out_dir:
        out_dir = Path(args.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / f"{audit.audit_id}.{args.format}"
        out_file.write_text(rendered, encoding="utf-8")
        print(str(out_file), flush=True)
    else:
        print(rendered, flush=True)
    return 0


def _cmd_batch_outreach(args: argparse.Namespace) -> int:
    cfg = Config.from_env()
    allow_private = bool(args.allow_private or cfg.allow_private_networks)
    csv_path = Path(args.csv)
    if not csv_path.is_file():
        print(f"Error: Prospects CSV file not found: {args.csv}", file=sys.stderr)
        return 1

    try:
        summary = run_batch_outreach(
            str(csv_path),
            args.out_dir,
            allow_private_networks=allow_private,
            timeout_s=cfg.scan_timeout_s,
            config=cfg,
        )
    except (OutreachInputError, FileNotFoundError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    drafts_generated = int(summary.get("drafts_generated", 0))
    failed_count = int(summary.get("failed_count", 0))
    flagged_count = int(summary.get("flagged_count", 0))
    if drafts_generated == 0 and (failed_count > 0 or flagged_count == 0):
        reasons = "; ".join(
            f"{item.get('url')}: {item.get('status')} ({item.get('error')})"
            for item in summary.get("failed", [])[:5]
        )
        print(
            f"Error: No outreach drafts generated ({failed_count} failed). {reasons}".strip(),
            file=sys.stderr,
        )
        return 1

    output_summary = {
        "out_dir": summary["out_dir"],
        "summary_path": summary["summary_path"],
        "ranked_csv_path": summary["ranked_csv_path"],
        "total_rows": summary["total_rows"],
        "drafts_generated": drafts_generated,
        "flagged_count": flagged_count,
        "failed_count": failed_count,
    }
    print(json.dumps(output_summary, ensure_ascii=False), flush=True)
    return 0


def _cmd_verify_webhook(args: argparse.Namespace) -> int:
    payload_path = Path(args.payload)
    if not payload_path.is_file():
        print(f"Error: Payload file not found: {args.payload}", file=sys.stderr)
        return 1
    try:
        raw_bytes = payload_path.read_bytes()
    except OSError as exc:
        print(f"Error reading payload file {args.payload}: {exc}", file=sys.stderr)
        return 1

    try:
        ts = StripeService.verify_webhook_signature(raw_bytes, args.signature, args.secret)
    except WebhookSignatureError as exc:
        print(f"Invalid webhook signature: {exc}", file=sys.stderr)
        return 1

    print(f"Valid Stripe webhook signature (timestamp={ts})", flush=True)
    return 0


def _cmd_export_report(args: argparse.Namespace) -> int:
    cfg = Config.from_env()
    if args.db:
        cfg.db_path = args.db

    with Database.from_config(cfg) as db:
        audit = db.get_audit(args.audit_id)
        if audit is None:
            print(f"Error: Audit not found: {args.audit_id}", file=sys.stderr)
            return 1
        brand = db.get_brand_profile("default")

    if args.format == "html":
        data = render_html_report(audit, brand=brand).encode("utf-8")
    elif args.format == "md":
        data = render_markdown_report(audit, brand=brand).encode("utf-8")
    else:
        data = build_fixpack_zip(audit)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(data)
    print(str(out_path), flush=True)
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "serve":
            return _cmd_serve(args)
        if args.command == "scan":
            return _cmd_scan(args)
        if args.command == "batch-outreach":
            return _cmd_batch_outreach(args)
        if args.command == "verify-webhook":
            return _cmd_verify_webhook(args)
        if args.command == "export-report":
            return _cmd_export_report(args)
        parser.print_help(sys.stderr)
        return 2
    except (DatabaseError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
