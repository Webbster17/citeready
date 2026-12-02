from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Tuple

from citeready.db.utils import utc_now_iso

if TYPE_CHECKING:
    from citeready.db.database import Database


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    statements: Tuple[str, ...]


_SCHEMA_MIGRATIONS_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    applied_at TEXT NOT NULL
)
""".strip()

_V1_STATEMENTS: Tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS audits (
        audit_id           TEXT PRIMARY KEY,
        url                TEXT NOT NULL,
        final_url          TEXT NOT NULL DEFAULT '',
        http_status        INTEGER NOT NULL DEFAULT 0,
        ttfb_ms            INTEGER NOT NULL DEFAULT 0,
        overall_score      INTEGER NOT NULL DEFAULT 0,
        grade              TEXT NOT NULL DEFAULT 'F',
        pillar_scores_json TEXT NOT NULL DEFAULT '{}',
        checks_json        TEXT NOT NULL DEFAULT '[]',
        top_defects_json   TEXT NOT NULL DEFAULT '[]',
        signals_json       TEXT NOT NULL DEFAULT '{}',
        fix_pack_json      TEXT NOT NULL DEFAULT '{}',
        executive_summary  TEXT NOT NULL DEFAULT '',
        summary_mode       TEXT NOT NULL DEFAULT 'deterministic',
        disclaimer         TEXT NOT NULL DEFAULT '',
        customer_email     TEXT,
        created_at         TEXT NOT NULL
    )
    """.strip(),
    "CREATE INDEX IF NOT EXISTS idx_audits_created_at ON audits(created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_audits_customer_email ON audits(customer_email)",
    "CREATE INDEX IF NOT EXISTS idx_audits_url ON audits(url)",
    """
    CREATE TABLE IF NOT EXISTS leads (
        lead_id          TEXT PRIMARY KEY,
        url              TEXT NOT NULL,
        email            TEXT NOT NULL,
        agency_slug      TEXT NOT NULL DEFAULT 'default',
        audit_id         TEXT,
        overall_score    INTEGER,
        grade            TEXT,
        top_defects_json TEXT NOT NULL DEFAULT '[]',
        source           TEXT NOT NULL DEFAULT 'widget' CHECK (source IN ('widget', 'preview', 'outreach')),
        created_at       TEXT NOT NULL
    )
    """.strip(),
    "CREATE INDEX IF NOT EXISTS idx_leads_agency_created ON leads(agency_slug, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_leads_email ON leads(email)",
    "CREATE INDEX IF NOT EXISTS idx_leads_source ON leads(source)",
    """
    CREATE TABLE IF NOT EXISTS brand_profiles (
        profile_id    TEXT PRIMARY KEY,
        agency_slug   TEXT NOT NULL UNIQUE,
        agency_name   TEXT NOT NULL DEFAULT 'CiteReady',
        primary_color TEXT NOT NULL DEFAULT '#0F172A',
        accent_color  TEXT NOT NULL DEFAULT '#2563EB',
        logo_url      TEXT NOT NULL DEFAULT '',
        cta_text      TEXT NOT NULL DEFAULT 'Book Your AI-Search & Conversion Fix Call',
        cta_url       TEXT NOT NULL DEFAULT '',
        contact_email TEXT NOT NULL DEFAULT '',
        footer_note   TEXT NOT NULL DEFAULT 'Automated WCAG triage covers ~30-40% of criteria and is not legal certification.',
        updated_at    TEXT NOT NULL
    )
    """.strip(),
    """
    INSERT OR IGNORE INTO brand_profiles (
        profile_id, agency_slug, agency_name, primary_color, accent_color,
        logo_url, cta_text, cta_url, contact_email, footer_note, updated_at
    ) VALUES (
        'bp_default', 'default', 'CiteReady', '#0F172A', '#2563EB',
        '', 'Book Your AI-Search & Conversion Fix Call', '', '',
        'Automated WCAG triage covers ~30-40% of criteria and is not legal certification.',
        strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
    )
    """.strip(),
    """
    CREATE TABLE IF NOT EXISTS checkout_sessions (
        session_id             TEXT PRIMARY KEY,
        plan_id                TEXT NOT NULL,
        mode                   TEXT NOT NULL CHECK (mode IN ('payment', 'subscription')),
        provider_mode          TEXT NOT NULL CHECK (provider_mode IN ('stripe_live', 'local_simulator')),
        customer_email         TEXT NOT NULL,
        client_reference_id    TEXT NOT NULL DEFAULT '',
        stripe_customer_id     TEXT NOT NULL DEFAULT '',
        stripe_subscription_id TEXT NOT NULL DEFAULT '',
        checkout_url           TEXT NOT NULL DEFAULT '',
        status                 TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'completed', 'pending_payment', 'expired', 'canceled')),
        amount_cents           INTEGER NOT NULL CHECK (amount_cents >= 0),
        currency               TEXT NOT NULL DEFAULT 'usd',
        metadata_json          TEXT NOT NULL DEFAULT '{}',
        created_at             TEXT NOT NULL,
        updated_at             TEXT NOT NULL
    )
    """.strip(),
    "CREATE INDEX IF NOT EXISTS idx_checkout_email ON checkout_sessions(customer_email)",
    "CREATE INDEX IF NOT EXISTS idx_checkout_status ON checkout_sessions(status, created_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS webhook_events (
        event_id           TEXT PRIMARY KEY,
        event_type         TEXT NOT NULL,
        livemode           INTEGER NOT NULL DEFAULT 0 CHECK (livemode IN (0, 1)),
        payload_sha256     TEXT NOT NULL DEFAULT '',
        payload_json       TEXT NOT NULL,
        signature_verified INTEGER NOT NULL DEFAULT 0 CHECK (signature_verified IN (0, 1)),
        processing_status  TEXT NOT NULL DEFAULT 'processed' CHECK (processing_status IN ('processing', 'processed', 'ignored', 'failed')),
        processed_at       TEXT NOT NULL
    )
    """.strip(),
    "CREATE INDEX IF NOT EXISTS idx_webhook_type_time ON webhook_events(event_type, processed_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS entitlements (
        entitlement_id         TEXT PRIMARY KEY,
        customer_email         TEXT NOT NULL,
        stripe_customer_id     TEXT NOT NULL DEFAULT '',
        stripe_subscription_id TEXT NOT NULL DEFAULT '',
        plan_id                TEXT NOT NULL,
        grant_type             TEXT NOT NULL CHECK (grant_type IN ('one_time', 'subscription')),
        status                 TEXT NOT NULL CHECK (status IN ('active', 'trialing', 'past_due', 'canceled', 'revoked', 'unpaid', 'incomplete', 'incomplete_expired', 'paused')),
        features_json          TEXT NOT NULL DEFAULT '[]',
        credits_remaining      INTEGER,
        current_period_end     TEXT,
        cancel_at_period_end   INTEGER NOT NULL DEFAULT 0 CHECK (cancel_at_period_end IN (0, 1)),
        source_session_id      TEXT NOT NULL DEFAULT '',
        created_at             TEXT NOT NULL,
        updated_at             TEXT NOT NULL
    )
    """.strip(),
    "CREATE INDEX IF NOT EXISTS idx_entitlements_email_status ON entitlements(customer_email, status)",
    "CREATE INDEX IF NOT EXISTS idx_entitlements_cust_id ON entitlements(stripe_customer_id)",
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_entitlements_sub_id
        ON entitlements(stripe_subscription_id)
        WHERE stripe_subscription_id IS NOT NULL AND stripe_subscription_id != ''
    """.strip(),
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_entitlements_one_time_session
        ON entitlements(source_session_id)
        WHERE grant_type = 'one_time' AND source_session_id IS NOT NULL AND source_session_id != ''
    """.strip(),
)

MIGRATIONS: Tuple[Migration, ...] = (
    Migration(
        version=1,
        name="initial_schema",
        statements=_V1_STATEMENTS,
    ),
)


def ensure_schema(db: Database) -> int:
    """Apply all pending migrations atomically inside a write transaction."""
    with db.transaction(immediate=True) as conn:
        conn.execute(_SCHEMA_MIGRATIONS_SQL)
        rows = conn.execute(
            "SELECT version FROM schema_migrations ORDER BY version ASC"
        ).fetchall()
        applied = {int(r["version"]) for r in rows}

        latest = max(applied) if applied else 0
        for migration in MIGRATIONS:
            if migration.version in applied:
                continue
            for stmt in migration.statements:
                conn.execute(stmt)
            conn.execute(
                "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                (migration.version, migration.name, utc_now_iso()),
            )
            latest = max(latest, migration.version)
        return latest
