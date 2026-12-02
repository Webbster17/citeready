from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from citeready.db.utils import (
    json_dumps,
    json_loads,
    new_id,
    normalize_email,
    sha256_hex,
    to_plain_data,
    utc_now_iso,
)

if TYPE_CHECKING:
    from citeready.db.database import Database

_VALID_LEAD_SOURCES = frozenset({"widget", "preview", "outreach"})
_VALID_CHECKOUT_MODES = frozenset({"payment", "subscription"})
_VALID_PROVIDER_MODES = frozenset({"stripe_live", "local_simulator"})
_VALID_CHECKOUT_STATUSES = frozenset(
    {"pending", "completed", "pending_payment", "expired", "canceled"}
)
_VALID_WEBHOOK_STATUSES = frozenset({"processing", "processed", "ignored", "failed"})
_VALID_GRANT_TYPES = frozenset({"one_time", "subscription"})
_VALID_ENTITLEMENT_STATUSES = frozenset(
    {
        "active",
        "trialing",
        "past_due",
        "canceled",
        "revoked",
        "unpaid",
        "incomplete",
        "incomplete_expired",
        "paused",
    }
)
_ACTIVE_ENTITLEMENT_STATUSES = frozenset({"active", "trialing"})


def _extract_attr(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _audit_to_mapping(audit: Any) -> Dict[str, Any]:
    if isinstance(audit, Mapping):
        return dict(audit)
    if hasattr(audit, "to_dict") and callable(audit.to_dict):
        plain = audit.to_dict()
        if isinstance(plain, Mapping):
            return dict(plain)
    plain = to_plain_data(audit)
    if isinstance(plain, Mapping):
        return dict(plain)
    raise TypeError(f"Unsupported audit object type: {type(audit).__name__}")


def _validate_email_required(email: str) -> str:
    norm = normalize_email(email)
    if (
        not norm
        or len(norm) > 320
        or any(
            ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F or ch.isspace()
            for ch in norm
        )
        or "@" not in norm
    ):
        raise ValueError(f"Invalid email address: {email!r}")
    local, _, domain = norm.partition("@")
    if (
        not local
        or not domain
        or "@" in domain
        or any(ch in local for ch in '<>()[]\\,;:"\'')
        or any(ch in domain for ch in '<>()[]\\,;:"\'')
        or "." not in domain
        or domain.startswith(".")
        or domain.endswith(".")
        or ".." in domain
        or ".." in local
        or local.startswith(".")
        or local.endswith(".")
        or any(not lbl or lbl.startswith("-") or lbl.endswith("-") for lbl in domain.split("."))
    ):
        raise ValueError(f"Invalid email address: {email!r}")
    return norm


class AuditsRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    @staticmethod
    def _decode(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "audit_id": row["audit_id"],
            "url": row["url"],
            "final_url": row["final_url"],
            "http_status": int(row["http_status"]),
            "ttfb_ms": int(row["ttfb_ms"]),
            "overall_score": int(row["overall_score"]),
            "grade": row["grade"],
            "pillar_scores": json_loads(row["pillar_scores_json"], {}),
            "checks": json_loads(row["checks_json"], []),
            "top_defects": json_loads(row["top_defects_json"], []),
            "signals": json_loads(row["signals_json"], {}),
            "fix_pack": json_loads(row["fix_pack_json"], {}),
            "executive_summary": row["executive_summary"],
            "summary_mode": row["summary_mode"],
            "disclaimer": row["disclaimer"],
            "customer_email": row["customer_email"],
            "created_at": row["created_at"],
        }

    def save(
        self, audit: Any, *, customer_email: Optional[str] = None
    ) -> Dict[str, Any]:
        data = _audit_to_mapping(audit)
        url = str(data.get("url") or "").strip()
        if not url:
            raise ValueError("Audit 'url' is required.")

        audit_id = str(data.get("audit_id") or "").strip() or new_id("aud")
        created_at = str(data.get("created_at") or "").strip() or utc_now_iso()

        if customer_email is not None:
            norm_email: Optional[str] = normalize_email(customer_email) or None
        else:
            raw_email = data.get("customer_email")
            norm_email = normalize_email(str(raw_email)) if raw_email else None
            if norm_email == "":
                norm_email = None

        final_url = str(data.get("final_url") or url)
        http_status = int(data.get("http_status") or 0)
        ttfb_ms = int(data.get("ttfb_ms") or 0)
        overall_score = int(data.get("overall_score") or 0)
        grade = str(data.get("grade") or "F")
        pillar_scores_json = json_dumps(data.get("pillar_scores") or {})
        checks_json = json_dumps(data.get("checks") or [])
        top_defects_json = json_dumps(data.get("top_defects") or [])
        signals_json = json_dumps(data.get("signals") or {})
        fix_pack_json = json_dumps(data.get("fix_pack") or {})
        executive_summary = str(data.get("executive_summary") or "")
        summary_mode = str(data.get("summary_mode") or "deterministic")
        disclaimer = str(data.get("disclaimer") or "")

        with self._db.transaction(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO audits (
                    audit_id, url, final_url, http_status, ttfb_ms,
                    overall_score, grade, pillar_scores_json, checks_json,
                    top_defects_json, signals_json, fix_pack_json,
                    executive_summary, summary_mode, disclaimer,
                    customer_email, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(audit_id) DO UPDATE SET
                    url = excluded.url,
                    final_url = excluded.final_url,
                    http_status = excluded.http_status,
                    ttfb_ms = excluded.ttfb_ms,
                    overall_score = excluded.overall_score,
                    grade = excluded.grade,
                    pillar_scores_json = excluded.pillar_scores_json,
                    checks_json = excluded.checks_json,
                    top_defects_json = excluded.top_defects_json,
                    signals_json = excluded.signals_json,
                    fix_pack_json = excluded.fix_pack_json,
                    executive_summary = excluded.executive_summary,
                    summary_mode = excluded.summary_mode,
                    disclaimer = excluded.disclaimer,
                    customer_email = COALESCE(excluded.customer_email, audits.customer_email)
                """,
                (
                    audit_id,
                    url,
                    final_url,
                    http_status,
                    ttfb_ms,
                    overall_score,
                    grade,
                    pillar_scores_json,
                    checks_json,
                    top_defects_json,
                    signals_json,
                    fix_pack_json,
                    executive_summary,
                    summary_mode,
                    disclaimer,
                    norm_email,
                    created_at,
                ),
            )
        saved = self.get(audit_id)
        assert saved is not None
        return saved

    def get(self, audit_id: str) -> Optional[Dict[str, Any]]:
        row = self._db.fetchone(
            "SELECT * FROM audits WHERE audit_id = ?", (str(audit_id),)
        )
        return self._decode(row) if row is not None else None

    def list(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        customer_email: Optional[str] = None,
        url: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if customer_email is not None:
            clauses.append("customer_email = ?")
            params.append(normalize_email(customer_email))
        if url is not None:
            clauses.append("url = ?")
            params.append(str(url))

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT * FROM audits {where} "
            "ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?"
        )
        params.extend([max(0, int(limit)), max(0, int(offset))])
        rows = self._db.fetchall(sql, params)
        return [self._decode(r) for r in rows]


class LeadsRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    @staticmethod
    def _decode(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "lead_id": row["lead_id"],
            "url": row["url"],
            "email": row["email"],
            "agency_slug": row["agency_slug"],
            "audit_id": row["audit_id"],
            "overall_score": row["overall_score"],
            "grade": row["grade"],
            "top_defects": json_loads(row["top_defects_json"], []),
            "source": row["source"],
            "created_at": row["created_at"],
        }

    def create(
        self,
        *,
        url: str,
        email: str,
        agency_slug: str = "default",
        audit_id: Optional[str] = None,
        overall_score: Optional[int] = None,
        grade: Optional[str] = None,
        top_defects: Optional[Sequence[str]] = None,
        source: str = "widget",
        lead_id: Optional[str] = None,
        created_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        clean_url = str(url or "").strip()
        if not clean_url:
            raise ValueError("Lead 'url' is required.")
        norm_email = _validate_email_required(email)
        clean_source = str(source or "widget").strip()
        if clean_source not in _VALID_LEAD_SOURCES:
            raise ValueError(
                f"Invalid lead source {source!r}; expected one of {sorted(_VALID_LEAD_SOURCES)}"
            )
        clean_slug = str(agency_slug or "default").strip() or "default"
        resolved_id = str(lead_id or "").strip() or new_id("lead")
        resolved_created = str(created_at or "").strip() or utc_now_iso()
        score_val = int(overall_score) if overall_score is not None else None
        grade_val = str(grade) if grade is not None else None
        defects_list = [str(d) for d in (top_defects or [])]

        with self._db.transaction(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO leads (
                    lead_id, url, email, agency_slug, audit_id,
                    overall_score, grade, top_defects_json, source, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    resolved_id,
                    clean_url,
                    norm_email,
                    clean_slug,
                    audit_id,
                    score_val,
                    grade_val,
                    json_dumps(defects_list),
                    clean_source,
                    resolved_created,
                ),
            )
        created = self.get(resolved_id)
        assert created is not None
        return created

    def get(self, lead_id: str) -> Optional[Dict[str, Any]]:
        row = self._db.fetchone(
            "SELECT * FROM leads WHERE lead_id = ?", (str(lead_id),)
        )
        return self._decode(row) if row is not None else None

    def list(
        self,
        *,
        agency_slug: Optional[str] = None,
        source: Optional[str] = None,
        email: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if agency_slug is not None:
            clauses.append("agency_slug = ?")
            params.append(str(agency_slug).strip())
        if source is not None:
            clauses.append("source = ?")
            params.append(str(source).strip())
        if email is not None:
            clauses.append("email = ?")
            params.append(normalize_email(email))

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT * FROM leads {where} "
            "ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?"
        )
        params.extend([max(0, int(limit)), max(0, int(offset))])
        rows = self._db.fetchall(sql, params)
        return [self._decode(r) for r in rows]


class BrandProfilesRepository:
    _DEFAULT_TEMPLATE: Dict[str, str] = {
        "agency_name": "CiteReady",
        "primary_color": "#0F172A",
        "accent_color": "#2563EB",
        "logo_url": "",
        "cta_text": "Book Your AI-Search & Conversion Fix Call",
        "cta_url": "",
        "contact_email": "",
        "footer_note": (
            "Automated WCAG triage covers ~30-40% of criteria and is not legal certification."
        ),
    }

    def __init__(self, db: Database) -> None:
        self._db = db

    @staticmethod
    def _decode(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "profile_id": row["profile_id"],
            "agency_slug": row["agency_slug"],
            "agency_name": row["agency_name"],
            "primary_color": row["primary_color"],
            "accent_color": row["accent_color"],
            "logo_url": row["logo_url"],
            "cta_text": row["cta_text"],
            "cta_url": row["cta_url"],
            "contact_email": row["contact_email"],
            "footer_note": row["footer_note"],
            "updated_at": row["updated_at"],
        }

    def get(
        self, agency_slug: str = "default", *, fallback_to_default: bool = False
    ) -> Optional[Dict[str, Any]]:
        clean_slug = str(agency_slug or "default").strip() or "default"
        row = self._db.fetchone(
            "SELECT * FROM brand_profiles WHERE agency_slug = ?", (clean_slug,)
        )
        if row is not None:
            return self._decode(row)
        if fallback_to_default and clean_slug != "default":
            default_row = self._db.fetchone(
                "SELECT * FROM brand_profiles WHERE agency_slug = 'default'"
            )
            if default_row is not None:
                return self._decode(default_row)
        return None

    def upsert(
        self, profile: Optional[Mapping[str, Any]] = None, **kwargs: Any
    ) -> Dict[str, Any]:
        merged_in: Dict[str, Any] = {}
        if profile is not None:
            merged_in.update(dict(profile))
        merged_in.update(kwargs)

        agency_slug = str(merged_in.get("agency_slug") or "default").strip() or "default"

        with self._db.transaction(immediate=True) as conn:
            existing_row = conn.execute(
                "SELECT * FROM brand_profiles WHERE agency_slug = ?", (agency_slug,)
            ).fetchone()
            base: Dict[str, Any] = (
                self._decode(existing_row)
                if existing_row is not None
                else dict(self._DEFAULT_TEMPLATE)
            )
            if existing_row is not None:
                profile_id = str(base.get("profile_id") or f"bp_{agency_slug}")
            else:
                explicit_pid = str(merged_in.get("profile_id") or "").strip()
                if explicit_pid:
                    conflict = conn.execute(
                        "SELECT agency_slug FROM brand_profiles WHERE profile_id = ?",
                        (explicit_pid,),
                    ).fetchone()
                    if conflict is not None and conflict["agency_slug"] != agency_slug:
                        raise ValueError(
                            f"profile_id {explicit_pid!r} already exists for another agency_slug"
                        )
                    profile_id = explicit_pid
                else:
                    candidate_pid = f"bp_{agency_slug}"
                    conflict = conn.execute(
                        "SELECT agency_slug FROM brand_profiles WHERE profile_id = ?",
                        (candidate_pid,),
                    ).fetchone()
                    profile_id = (
                        new_id("bp")
                        if conflict is not None and conflict["agency_slug"] != agency_slug
                        else candidate_pid
                    )
            fields = (
                "agency_name",
                "primary_color",
                "accent_color",
                "logo_url",
                "cta_text",
                "cta_url",
                "contact_email",
                "footer_note",
            )
            values: Dict[str, str] = {}
            for field in fields:
                if field in merged_in and merged_in[field] is not None:
                    val = str(merged_in[field])
                    if field == "contact_email":
                        val = normalize_email(val)
                    values[field] = val
                else:
                    values[field] = str(base.get(field, self._DEFAULT_TEMPLATE[field]))

            now = utc_now_iso()
            conn.execute(
                """
                INSERT INTO brand_profiles (
                    profile_id, agency_slug, agency_name, primary_color, accent_color,
                    logo_url, cta_text, cta_url, contact_email, footer_note, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(agency_slug) DO UPDATE SET
                    agency_name = excluded.agency_name,
                    primary_color = excluded.primary_color,
                    accent_color = excluded.accent_color,
                    logo_url = excluded.logo_url,
                    cta_text = excluded.cta_text,
                    cta_url = excluded.cta_url,
                    contact_email = excluded.contact_email,
                    footer_note = excluded.footer_note,
                    updated_at = excluded.updated_at
                """,
                (
                    profile_id,
                    agency_slug,
                    values["agency_name"],
                    values["primary_color"],
                    values["accent_color"],
                    values["logo_url"],
                    values["cta_text"],
                    values["cta_url"],
                    values["contact_email"],
                    values["footer_note"],
                    now,
                ),
            )
        updated = self.get(agency_slug)
        assert updated is not None
        return updated


class CheckoutSessionsRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    @staticmethod
    def _decode(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "session_id": row["session_id"],
            "plan_id": row["plan_id"],
            "mode": row["mode"],
            "provider_mode": row["provider_mode"],
            "customer_email": row["customer_email"],
            "client_reference_id": row["client_reference_id"],
            "stripe_customer_id": row["stripe_customer_id"],
            "stripe_subscription_id": row["stripe_subscription_id"],
            "checkout_url": row["checkout_url"],
            "status": row["status"],
            "amount_cents": int(row["amount_cents"]),
            "currency": row["currency"],
            "metadata": json_loads(row["metadata_json"], {}),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def create(
        self,
        *,
        session_id: str,
        plan_id: str,
        mode: str,
        provider_mode: str,
        customer_email: str,
        amount_cents: int,
        currency: str = "usd",
        checkout_url: str = "",
        client_reference_id: str = "",
        stripe_customer_id: str = "",
        stripe_subscription_id: str = "",
        status: str = "pending",
        metadata: Optional[Mapping[str, Any]] = None,
        created_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        clean_sid = str(session_id or "").strip()
        if not clean_sid:
            raise ValueError("Checkout session 'session_id' is required.")
        if mode not in _VALID_CHECKOUT_MODES:
            raise ValueError(f"Invalid checkout mode: {mode!r}")
        if provider_mode not in _VALID_PROVIDER_MODES:
            raise ValueError(f"Invalid provider_mode: {provider_mode!r}")
        if status not in _VALID_CHECKOUT_STATUSES:
            raise ValueError(f"Invalid checkout status: {status!r}")
        amt = int(amount_cents)
        if amt < 0:
            raise ValueError("amount_cents must be >= 0")

        norm_email = normalize_email(customer_email)
        now = str(created_at or "").strip() or utc_now_iso()
        meta_json = json_dumps(dict(metadata) if metadata else {})

        with self._db.transaction(immediate=True) as conn:
            conn.execute(
                """
                INSERT INTO checkout_sessions (
                    session_id, plan_id, mode, provider_mode, customer_email,
                    client_reference_id, stripe_customer_id, stripe_subscription_id,
                    checkout_url, status, amount_cents, currency, metadata_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clean_sid,
                    str(plan_id),
                    mode,
                    provider_mode,
                    norm_email,
                    str(client_reference_id or ""),
                    str(stripe_customer_id or ""),
                    str(stripe_subscription_id or ""),
                    str(checkout_url or ""),
                    status,
                    amt,
                    str(currency or "usd").lower(),
                    meta_json,
                    now,
                    now,
                ),
            )
        created = self.get(clean_sid)
        assert created is not None
        return created

    def get(self, session_id: str) -> Optional[Dict[str, Any]]:
        row = self._db.fetchone(
            "SELECT * FROM checkout_sessions WHERE session_id = ?", (str(session_id),)
        )
        return self._decode(row) if row is not None else None

    def update(
        self,
        session_id: str,
        *,
        status: Optional[str] = None,
        stripe_customer_id: Optional[str] = None,
        stripe_subscription_id: Optional[str] = None,
        checkout_url: Optional[str] = None,
        metadata: Optional[Mapping[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        if status is not None and status not in _VALID_CHECKOUT_STATUSES:
            raise ValueError(f"Invalid checkout status: {status!r}")

        with self._db.transaction(immediate=True) as conn:
            existing = conn.execute(
                "SELECT * FROM checkout_sessions WHERE session_id = ?",
                (str(session_id),),
            ).fetchone()
            if existing is None:
                return None

            sets: List[str] = ["updated_at = ?"]
            params: List[Any] = [utc_now_iso()]
            if status is not None:
                sets.append("status = ?")
                params.append(status)
            if stripe_customer_id is not None:
                sets.append("stripe_customer_id = ?")
                params.append(str(stripe_customer_id))
            if stripe_subscription_id is not None:
                sets.append("stripe_subscription_id = ?")
                params.append(str(stripe_subscription_id))
            if checkout_url is not None:
                sets.append("checkout_url = ?")
                params.append(str(checkout_url))
            if metadata is not None:
                sets.append("metadata_json = ?")
                params.append(json_dumps(dict(metadata)))
            params.append(str(session_id))
            conn.execute(
                f"UPDATE checkout_sessions SET {', '.join(sets)} WHERE session_id = ?",
                params,
            )
        return self.get(session_id)

    def list(
        self,
        *,
        customer_email: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if customer_email is not None:
            clauses.append("customer_email = ?")
            params.append(normalize_email(customer_email))
        if status is not None:
            clauses.append("status = ?")
            params.append(status)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT * FROM checkout_sessions {where} "
            "ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?"
        )
        params.extend([max(0, int(limit)), max(0, int(offset))])
        rows = self._db.fetchall(sql, params)
        return [self._decode(r) for r in rows]


class WebhookEventsRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    @staticmethod
    def _decode(row: sqlite3.Row) -> Dict[str, Any]:
        raw_payload = row["payload_json"]
        try:
            decoded_payload = json_loads(raw_payload, {})
        except Exception:
            decoded_payload = raw_payload
        return {
            "event_id": row["event_id"],
            "event_type": row["event_type"],
            "livemode": bool(row["livemode"]),
            "payload_sha256": row["payload_sha256"],
            "payload_json": raw_payload,
            "payload": decoded_payload,
            "signature_verified": bool(row["signature_verified"]),
            "processing_status": row["processing_status"],
            "processed_at": row["processed_at"],
        }

    def claim_event(
        self,
        *,
        event_id: str,
        event_type: str,
        livemode: bool = False,
        payload: Any = "",
        payload_sha256: Optional[str] = None,
        signature_verified: bool = False,
        processing_status: str = "processing",
        processed_at: Optional[str] = None,
    ) -> Tuple[bool, Dict[str, Any]]:
        clean_id = str(event_id or "").strip()
        clean_type = str(event_type or "").strip()
        if not clean_id or not clean_type:
            raise ValueError("Webhook 'event_id' and 'event_type' are required.")
        if processing_status not in _VALID_WEBHOOK_STATUSES:
            raise ValueError(f"Invalid processing_status: {processing_status!r}")

        if isinstance(payload, (bytes, bytearray)):
            payload_str = bytes(payload).decode("utf-8")
        elif isinstance(payload, str):
            payload_str = payload
        else:
            payload_str = json_dumps(payload)

        digest = (
            str(payload_sha256).strip()
            if payload_sha256
            else sha256_hex(payload_str)
        )
        ts = str(processed_at or "").strip() or utc_now_iso()

        with self._db.transaction(immediate=True) as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO webhook_events (
                    event_id, event_type, livemode, payload_sha256,
                    payload_json, signature_verified, processing_status, processed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clean_id,
                    clean_type,
                    1 if livemode else 0,
                    digest,
                    payload_str,
                    1 if signature_verified else 0,
                    processing_status,
                    ts,
                ),
            )
            claimed = cur.rowcount == 1
            row = conn.execute(
                "SELECT * FROM webhook_events WHERE event_id = ?", (clean_id,)
            ).fetchone()
            assert row is not None
            return claimed, self._decode(row)

    def mark_status(
        self, event_id: str, processing_status: str
    ) -> Optional[Dict[str, Any]]:
        if processing_status not in _VALID_WEBHOOK_STATUSES:
            raise ValueError(f"Invalid processing_status: {processing_status!r}")
        with self._db.transaction(immediate=True) as conn:
            conn.execute(
                """
                UPDATE webhook_events
                SET processing_status = ?, processed_at = ?
                WHERE event_id = ?
                """,
                (processing_status, utc_now_iso(), str(event_id)),
            )
        return self.get(event_id)

    def record_event(
        self,
        *,
        event_id: str,
        event_type: str,
        livemode: bool = False,
        payload: Any = "",
        payload_sha256: Optional[str] = None,
        signature_verified: bool = False,
        processing_status: str = "processed",
        processed_at: Optional[str] = None,
    ) -> Tuple[bool, Dict[str, Any]]:
        return self.claim_event(
            event_id=event_id,
            event_type=event_type,
            livemode=livemode,
            payload=payload,
            payload_sha256=payload_sha256,
            signature_verified=signature_verified,
            processing_status=processing_status,
            processed_at=processed_at,
        )

    def get(self, event_id: str) -> Optional[Dict[str, Any]]:
        row = self._db.fetchone(
            "SELECT * FROM webhook_events WHERE event_id = ?", (str(event_id),)
        )
        return self._decode(row) if row is not None else None

    def list(
        self,
        *,
        event_type: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if event_type is not None:
            clauses.append("event_type = ?")
            params.append(str(event_type))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT * FROM webhook_events {where} "
            "ORDER BY processed_at DESC, rowid DESC LIMIT ? OFFSET ?"
        )
        params.extend([max(0, int(limit)), max(0, int(offset))])
        rows = self._db.fetchall(sql, params)
        return [self._decode(r) for r in rows]


class EntitlementsRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    @staticmethod
    def _decode(row: sqlite3.Row) -> Dict[str, Any]:
        credits = row["credits_remaining"]
        status = row["status"]
        is_active = status in _ACTIVE_ENTITLEMENT_STATUSES and (
            credits is None or int(credits) > 0
        )
        return {
            "entitlement_id": row["entitlement_id"],
            "customer_email": row["customer_email"],
            "stripe_customer_id": row["stripe_customer_id"],
            "stripe_subscription_id": row["stripe_subscription_id"],
            "plan_id": row["plan_id"],
            "grant_type": row["grant_type"],
            "status": status,
            "features": json_loads(row["features_json"], []),
            "credits_remaining": credits,
            "current_period_end": row["current_period_end"],
            "cancel_at_period_end": bool(row["cancel_at_period_end"]),
            "source_session_id": row["source_session_id"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "is_active": is_active,
        }

    def upsert(
        self,
        *,
        customer_email: str,
        plan_id: str,
        grant_type: str,
        status: str,
        features: Sequence[str] = (),
        stripe_customer_id: str = "",
        stripe_subscription_id: str = "",
        credits_remaining: Optional[int] = None,
        current_period_end: Optional[str] = None,
        cancel_at_period_end: bool = False,
        source_session_id: str = "",
        entitlement_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if grant_type not in _VALID_GRANT_TYPES:
            raise ValueError(f"Invalid grant_type: {grant_type!r}")
        if status not in _VALID_ENTITLEMENT_STATUSES:
            raise ValueError(f"Invalid entitlement status: {status!r}")

        norm_email = normalize_email(customer_email)
        clean_sub_id = str(stripe_subscription_id or "").strip()
        clean_cust_id = str(stripe_customer_id or "").strip()
        clean_session_id = str(source_session_id or "").strip()
        ent_id = str(entitlement_id or "").strip() or new_id("ent")
        features_json = json_dumps([str(f) for f in features])
        now = utc_now_iso()
        cancel_flag = 1 if cancel_at_period_end else 0

        if clean_sub_id:
            conflict_clause = (
                "ON CONFLICT(stripe_subscription_id) "
                "WHERE stripe_subscription_id IS NOT NULL AND stripe_subscription_id != '' "
                "DO UPDATE SET "
                "customer_email = CASE WHEN excluded.customer_email != '' THEN excluded.customer_email ELSE entitlements.customer_email END, "
                "stripe_customer_id = CASE WHEN excluded.stripe_customer_id != '' THEN excluded.stripe_customer_id ELSE entitlements.stripe_customer_id END, "
                "plan_id = CASE WHEN excluded.plan_id != '' THEN excluded.plan_id ELSE entitlements.plan_id END, "
                "grant_type = excluded.grant_type, "
                "status = CASE WHEN entitlements.status IN ('canceled', 'revoked') THEN entitlements.status ELSE excluded.status END, "
                "features_json = CASE WHEN excluded.features_json != '[]' THEN excluded.features_json ELSE entitlements.features_json END, "
                "credits_remaining = excluded.credits_remaining, "
                "current_period_end = COALESCE(excluded.current_period_end, entitlements.current_period_end), "
                "cancel_at_period_end = CASE WHEN entitlements.status IN ('canceled', 'revoked') THEN entitlements.cancel_at_period_end ELSE excluded.cancel_at_period_end END, "
                "source_session_id = CASE WHEN excluded.source_session_id != '' THEN excluded.source_session_id ELSE entitlements.source_session_id END, "
                "updated_at = excluded.updated_at"
            )
        elif grant_type == "one_time" and clean_session_id:
            conflict_clause = (
                "ON CONFLICT(source_session_id) "
                "WHERE grant_type = 'one_time' AND source_session_id IS NOT NULL AND source_session_id != '' "
                "DO UPDATE SET "
                "customer_email = CASE WHEN excluded.customer_email != '' THEN excluded.customer_email ELSE entitlements.customer_email END, "
                "stripe_customer_id = CASE WHEN excluded.stripe_customer_id != '' THEN excluded.stripe_customer_id ELSE entitlements.stripe_customer_id END, "
                "plan_id = excluded.plan_id, "
                "status = excluded.status, "
                "features_json = excluded.features_json, "
                "credits_remaining = COALESCE(entitlements.credits_remaining, excluded.credits_remaining), "
                "current_period_end = COALESCE(excluded.current_period_end, entitlements.current_period_end), "
                "cancel_at_period_end = excluded.cancel_at_period_end, "
                "updated_at = excluded.updated_at"
            )
        else:
            conflict_clause = (
                "ON CONFLICT(entitlement_id) DO UPDATE SET "
                "customer_email = CASE WHEN excluded.customer_email != '' THEN excluded.customer_email ELSE entitlements.customer_email END, "
                "stripe_customer_id = CASE WHEN excluded.stripe_customer_id != '' THEN excluded.stripe_customer_id ELSE entitlements.stripe_customer_id END, "
                "stripe_subscription_id = CASE WHEN excluded.stripe_subscription_id != '' THEN excluded.stripe_subscription_id ELSE entitlements.stripe_subscription_id END, "
                "plan_id = excluded.plan_id, "
                "grant_type = excluded.grant_type, "
                "status = excluded.status, "
                "features_json = excluded.features_json, "
                "credits_remaining = excluded.credits_remaining, "
                "current_period_end = COALESCE(excluded.current_period_end, entitlements.current_period_end), "
                "cancel_at_period_end = excluded.cancel_at_period_end, "
                "source_session_id = CASE WHEN excluded.source_session_id != '' THEN excluded.source_session_id ELSE entitlements.source_session_id END, "
                "updated_at = excluded.updated_at"
            )

        sql = f"""
            INSERT INTO entitlements (
                entitlement_id, customer_email, stripe_customer_id,
                stripe_subscription_id, plan_id, grant_type, status,
                features_json, credits_remaining, current_period_end,
                cancel_at_period_end, source_session_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            {conflict_clause}
        """

        with self._db.transaction(immediate=True) as conn:
            conn.execute(
                sql,
                (
                    ent_id,
                    norm_email,
                    clean_cust_id,
                    clean_sub_id,
                    str(plan_id),
                    grant_type,
                    status,
                    features_json,
                    credits_remaining,
                    current_period_end,
                    cancel_flag,
                    clean_session_id,
                    now,
                    now,
                ),
            )
            if clean_sub_id:
                row = conn.execute(
                    "SELECT * FROM entitlements WHERE stripe_subscription_id = ?",
                    (clean_sub_id,),
                ).fetchone()
            elif grant_type == "one_time" and clean_session_id:
                row = conn.execute(
                    "SELECT * FROM entitlements WHERE grant_type = 'one_time' AND source_session_id = ?",
                    (clean_session_id,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM entitlements WHERE entitlement_id = ?", (ent_id,)
                ).fetchone()
            assert row is not None
            return self._decode(row)

    def update_by_subscription_id(
        self,
        stripe_subscription_id: str,
        *,
        status: Optional[str] = None,
        plan_id: Optional[str] = None,
        features: Optional[Sequence[str]] = None,
        current_period_end: Optional[str] = None,
        cancel_at_period_end: Optional[bool] = None,
        stripe_customer_id: Optional[str] = None,
        customer_email: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        clean_sub_id = str(stripe_subscription_id or "").strip()
        if not clean_sub_id:
            return None
        if status is not None and status not in _VALID_ENTITLEMENT_STATUSES:
            raise ValueError(f"Invalid entitlement status: {status!r}")

        with self._db.transaction(immediate=True) as conn:
            existing = conn.execute(
                "SELECT * FROM entitlements WHERE stripe_subscription_id = ?",
                (clean_sub_id,),
            ).fetchone()
            if existing is None:
                return None

            is_terminal = existing["status"] in ("canceled", "revoked")
            sets: List[str] = ["updated_at = ?"]
            params: List[Any] = [utc_now_iso()]
            if status is not None and (not is_terminal or status == existing["status"]):
                sets.append("status = ?")
                params.append(status)
            if plan_id is not None:
                sets.append("plan_id = ?")
                params.append(str(plan_id))
            if features is not None:
                sets.append("features_json = ?")
                params.append(json_dumps([str(f) for f in features]))
            if current_period_end is not None:
                sets.append("current_period_end = ?")
                params.append(current_period_end)
            if cancel_at_period_end is not None and not is_terminal:
                sets.append("cancel_at_period_end = ?")
                params.append(1 if cancel_at_period_end else 0)
            if stripe_customer_id:
                sets.append("stripe_customer_id = ?")
                params.append(str(stripe_customer_id).strip())
            if customer_email:
                sets.append("customer_email = ?")
                params.append(normalize_email(customer_email))

            params.append(clean_sub_id)
            conn.execute(
                f"UPDATE entitlements SET {', '.join(sets)} WHERE stripe_subscription_id = ?",
                params,
            )
            row = conn.execute(
                "SELECT * FROM entitlements WHERE stripe_subscription_id = ?",
                (clean_sub_id,),
            ).fetchone()
            return self._decode(row) if row is not None else None

    def update_by_customer_id(
        self,
        stripe_customer_id: str,
        *,
        status: str,
        grant_type: str = "subscription",
        from_statuses: Optional[Sequence[str]] = None,
    ) -> List[Dict[str, Any]]:
        clean_cust_id = str(stripe_customer_id or "").strip()
        if not clean_cust_id:
            return []
        if status not in _VALID_ENTITLEMENT_STATUSES:
            raise ValueError(f"Invalid entitlement status: {status!r}")
        if grant_type not in _VALID_GRANT_TYPES:
            raise ValueError(f"Invalid grant_type: {grant_type!r}")

        clauses = ["stripe_customer_id = ?", "grant_type = ?"]
        select_params: List[Any] = [clean_cust_id, grant_type]
        if from_statuses:
            placeholders = ", ".join("?" for _ in from_statuses)
            clauses.append(f"status IN ({placeholders})")
            select_params.extend(list(from_statuses))

        where_sql = " AND ".join(clauses)
        with self._db.transaction(immediate=True) as conn:
            target_rows = conn.execute(
                f"SELECT entitlement_id FROM entitlements WHERE {where_sql}",
                select_params,
            ).fetchall()
            if not target_rows:
                return []
            target_ids = [r["entitlement_id"] for r in target_rows]
            id_placeholders = ", ".join("?" for _ in target_ids)
            conn.execute(
                f"UPDATE entitlements SET status = ?, updated_at = ? WHERE entitlement_id IN ({id_placeholders})",
                [status, utc_now_iso(), *target_ids],
            )
            updated_rows = conn.execute(
                f"SELECT * FROM entitlements WHERE entitlement_id IN ({id_placeholders}) ORDER BY updated_at DESC, rowid DESC",
                target_ids,
            ).fetchall()
            return [self._decode(r) for r in updated_rows]

    def get(self, entitlement_id: str) -> Optional[Dict[str, Any]]:
        row = self._db.fetchone(
            "SELECT * FROM entitlements WHERE entitlement_id = ?",
            (str(entitlement_id),),
        )
        return self._decode(row) if row is not None else None

    def get_by_subscription_id(
        self, stripe_subscription_id: str
    ) -> Optional[Dict[str, Any]]:
        row = self._db.fetchone(
            "SELECT * FROM entitlements WHERE stripe_subscription_id = ?",
            (str(stripe_subscription_id).strip(),),
        )
        return self._decode(row) if row is not None else None

    def get_by_session_id(self, source_session_id: str) -> Optional[Dict[str, Any]]:
        row = self._db.fetchone(
            "SELECT * FROM entitlements WHERE source_session_id = ?",
            (str(source_session_id).strip(),),
        )
        return self._decode(row) if row is not None else None

    def list_for_email(
        self,
        email: str,
        *,
        active_only: bool = False,
        allow_past_due: bool = False,
    ) -> List[Dict[str, Any]]:
        norm_email = normalize_email(email)
        if not norm_email:
            return []
        if active_only:
            allowed = (
                ("active", "trialing", "past_due")
                if allow_past_due
                else ("active", "trialing")
            )
            placeholders = ", ".join("?" for _ in allowed)
            rows = self._db.fetchall(
                f"""
                SELECT * FROM entitlements
                WHERE customer_email = ? AND status IN ({placeholders})
                  AND (credits_remaining IS NULL OR credits_remaining > 0)
                ORDER BY created_at DESC, rowid DESC
                """,
                [norm_email, *allowed],
            )
        else:
            rows = self._db.fetchall(
                """
                SELECT * FROM entitlements
                WHERE customer_email = ?
                ORDER BY created_at DESC, rowid DESC
                """,
                (norm_email,),
            )
        return [self._decode(r) for r in rows]

    @staticmethod
    def _matches_feature(features: Sequence[str], required_feature: str) -> bool:
        if not required_feature:
            return True
        if not features:
            return False
        if "*" in features:
            return True
        return required_feature in features

    def has_active(
        self,
        email: str,
        required_feature: str = "full_audit",
        *,
        allow_past_due: bool = False,
    ) -> bool:
        norm_email = normalize_email(email)
        if not norm_email:
            return False
        rows = self.list_for_email(
            norm_email, active_only=True, allow_past_due=allow_past_due
        )
        for item in rows:
            if self._matches_feature(item["features"], required_feature):
                return True
        return False

    def consume_credit(
        self, email: str, required_feature: str = "full_audit"
    ) -> bool:
        norm_email = normalize_email(email)
        if not norm_email:
            return False

        with self._db.transaction(immediate=True) as conn:
            rows = conn.execute(
                """
                SELECT * FROM entitlements
                WHERE customer_email = ? AND status IN ('active', 'trialing')
                  AND (credits_remaining IS NULL OR credits_remaining > 0)
                ORDER BY created_at ASC, rowid ASC
                """,
                (norm_email,),
            ).fetchall()
            decoded = [self._decode(r) for r in rows]

            # Unlimited subscription / grant takes precedence without consuming credits.
            for item in decoded:
                if item["credits_remaining"] is None and self._matches_feature(
                    item["features"], required_feature
                ):
                    return True

            # Otherwise decrement oldest matching finite-credit grant atomically.
            for item in decoded:
                if (
                    item["credits_remaining"] is not None
                    and int(item["credits_remaining"]) > 0
                    and self._matches_feature(item["features"], required_feature)
                ):
                    cur = conn.execute(
                        """
                        UPDATE entitlements
                        SET credits_remaining = credits_remaining - 1,
                            updated_at = ?
                        WHERE entitlement_id = ? AND credits_remaining > 0
                        """,
                        (utc_now_iso(), item["entitlement_id"]),
                    )
                    if cur.rowcount == 1:
                        return True
            return False
