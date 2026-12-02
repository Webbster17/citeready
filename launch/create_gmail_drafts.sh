#!/usr/bin/env bash
set -euo pipefail

# CiteReady Draft-Only Gmail Helper
# Creates Gmail drafts for rasoliver17@gmail.com using `gmail mutate create-draft`.
# Dry-run by default; pass --execute to invoke the `gmail` CLI.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT_DIR=""
SUMMARY_PATH=""
EXECUTE="0"

usage() {
  cat <<'EOF'
Usage: create_gmail_drafts.sh [--out-dir <dir>] [--summary <path>] [--execute] [out_dir]

Options:
  --out-dir <dir>    Batch outreach output directory containing summary.json
  --summary <path>   Explicit path to batch outreach summary.json
  --execute          Run `gmail mutate create-draft` (default is dry-run preview)
  -h, --help         Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --out-dir)
      if [[ $# -lt 2 || -z "${2:-}" || "${2:-}" == -* ]]; then
        echo "Error: --out-dir requires a directory argument." >&2
        usage >&2
        exit 2
      fi
      OUT_DIR="$2"
      shift 2
      ;;
    --summary)
      if [[ $# -lt 2 || -z "${2:-}" || "${2:-}" == -* ]]; then
        echo "Error: --summary requires a file path argument." >&2
        usage >&2
        exit 2
      fi
      SUMMARY_PATH="$2"
      shift 2
      ;;
    --execute)
      EXECUTE="1"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    -*)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
    *)
      if [[ -z "$OUT_DIR" ]]; then
        OUT_DIR="$1"
      else
        echo "Unexpected positional argument: $1" >&2
        exit 2
      fi
      shift
      ;;
  esac
done

if [[ -z "$SUMMARY_PATH" && -n "$OUT_DIR" ]]; then
  SUMMARY_PATH="${OUT_DIR%/}/summary.json"
elif [[ -z "$SUMMARY_PATH" && -f "./outreach_output/summary.json" ]]; then
  SUMMARY_PATH="./outreach_output/summary.json"
fi

if [[ "$EXECUTE" == "1" ]]; then
  if ! command -v gmail >/dev/null 2>&1; then
    echo "Error: 'gmail' CLI is not installed or not on PATH." >&2
    exit 1
  fi
fi

run_draft_cmd() {
  local to_email="$1"
  local subject="$2"
  local body_file="$3"
  local format_flag="$4"

  if [[ "$EXECUTE" == "1" ]]; then
    gmail mutate create-draft --to "$to_email" --subject "$subject" "$format_flag" --body-file "$body_file"
  else
    printf '[DRY-RUN] gmail mutate create-draft --to %q --subject %q %s --body-file %q\n' \
      "$to_email" "$subject" "$format_flag" "$body_file"
  fi
}

if [[ -n "$SUMMARY_PATH" ]]; then
  if [[ ! -f "$SUMMARY_PATH" ]]; then
    echo "Error: summary.json not found at $SUMMARY_PATH" >&2
    exit 1
  fi

  DRAFT_COUNT=0
  while IFS= read -r -d '' to_email && IFS= read -r -d '' subject && IFS= read -r -d '' html_path; do
    if [[ ! -f "$html_path" ]]; then
      echo "Skipping missing draft file: $html_path" >&2
      continue
    fi
    run_draft_cmd "$to_email" "$subject" "$html_path" "--html"
    DRAFT_COUNT=$((DRAFT_COUNT + 1))
  done < <(python3 - "$SUMMARY_PATH" <<'PY'
import json
import sys

with open(sys.argv[1], "r", encoding="utf-8") as fh:
    data = json.load(fh)

for item in data.get("ranked_prospects", []):
    email = str(item.get("email") or "").replace("\x00", "").strip()
    subject = str(item.get("subject") or "").replace("\x00", "").strip()
    html_path = str(item.get("html_path") or (item.get("draft_paths") or {}).get("html") or "").replace("\x00", "").strip()
    if email and subject and html_path:
        sys.stdout.buffer.write(email.encode("utf-8") + b"\x00")
        sys.stdout.buffer.write(subject.encode("utf-8") + b"\x00")
        sys.stdout.buffer.write(html_path.encode("utf-8") + b"\x00")
PY
  )
  echo "Prepared ${DRAFT_COUNT} Gmail draft command(s) from ${SUMMARY_PATH} (execute=${EXECUTE})."
else
  SMB_HTML="${SCRIPT_DIR}/emails/smb_audit_email.html"
  AGENCY_HTML="${SCRIPT_DIR}/emails/agency_whitelabel_email.html"
  if [[ -f "$SMB_HTML" ]]; then
    run_draft_cmd "intake@harborviewlaw.test" "Harborview Law Group: AI-Search & WCAG Triage Audit + Fix Pack" "$SMB_HTML" "--html"
  fi
  if [[ -f "$AGENCY_HTML" ]]; then
    run_draft_cmd "growth@northstaragency.test" "Northstar Digital Agency: White-Label GEO/AEO Audits & Lead Widget" "$AGENCY_HTML" "--html"
  fi
  echo "Previewed template Gmail draft commands from ${SCRIPT_DIR}/emails/ (pass --out-dir for batch outreach drafts)."
fi
