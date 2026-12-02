from __future__ import annotations

import contextlib
import os
import sqlite3
import threading
from collections.abc import Mapping, Sequence
from typing import Any, Dict, Iterator, List, Optional, Tuple, Union

from citeready.db.migrations import ensure_schema
from citeready.db.repositories import (
    AuditsRepository,
    BrandProfilesRepository,
    CheckoutSessionsRepository,
    EntitlementsRepository,
    LeadsRepository,
    WebhookEventsRepository,
)


class DatabaseError(Exception):
    """Base exception for database persistence errors."""


class Database:
    """Thread-safe WAL SQLite persistence manager and repository facade."""

    def __init__(
        self,
        db_path: Union[str, os.PathLike, None] = None,
        *,
        busy_timeout_ms: int = 5000,
    ) -> None:
        if db_path is None:
            resolved = os.environ.get("CITEREADY_DB_PATH", "./data/citeready.db")
        else:
            resolved = os.fspath(db_path)

        resolved = str(resolved).strip() or "./data/citeready.db"
        self._is_memory = (resolved == ":memory:") or resolved.startswith(
            "file::memory:"
        )
        if not self._is_memory and not resolved.startswith("file:"):
            resolved = os.path.expanduser(resolved)
            parent = os.path.dirname(os.path.abspath(resolved))
            if parent:
                os.makedirs(parent, exist_ok=True)
        elif resolved.startswith("file:") and not self._is_memory:
            # Handle file URI paths if non-memory
            path_part = resolved[5:].split("?", 1)[0]
            if path_part:
                parent = os.path.dirname(os.path.abspath(os.path.expanduser(path_part)))
                if parent:
                    os.makedirs(parent, exist_ok=True)

        self._db_path = resolved
        self._busy_timeout_ms = max(0, int(busy_timeout_ms))
        self._lock = threading.RLock()
        self._tx_depth = 0
        self._savepoint_seq = 0
        self._closed = False

        uri = resolved.startswith("file:")
        try:
            self._conn = sqlite3.connect(
                resolved,
                timeout=max(1.0, self._busy_timeout_ms / 1000.0),
                check_same_thread=False,
                isolation_level=None,
                uri=uri,
            )
            self._conn.row_factory = sqlite3.Row
            with self._lock:
                self._conn.execute("PRAGMA foreign_keys=ON")
                self._conn.execute(f"PRAGMA busy_timeout={self._busy_timeout_ms}")
                if not self._is_memory:
                    self._conn.execute("PRAGMA journal_mode=WAL")
                    self._conn.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.Error as exc:
            raise DatabaseError(f"Failed to initialize SQLite database: {exc}") from exc

        self.audits = AuditsRepository(self)
        self.leads = LeadsRepository(self)
        self.brand_profiles = BrandProfilesRepository(self)
        self.checkout_sessions = CheckoutSessionsRepository(self)
        self.webhook_events = WebhookEventsRepository(self)
        self.entitlements = EntitlementsRepository(self)

        ensure_schema(self)

    @classmethod
    def from_config(cls, config: Any = None) -> Database:
        """Instantiate Database from a duck-typed Config object, Mapping, or env."""
        db_path: Optional[str] = None
        if config is None:
            db_path = os.environ.get("CITEREADY_DB_PATH", "./data/citeready.db")
        elif isinstance(config, Mapping):
            db_path = (
                config.get("db_path")
                or config.get("citeready_db_path")
                or config.get("CITEREADY_DB_PATH")
            )
        else:
            for attr in ("db_path", "citeready_db_path", "CITEREADY_DB_PATH"):
                val = getattr(config, attr, None)
                if val:
                    db_path = str(val)
                    break
        return cls(db_path=db_path)

    @property
    def db_path(self) -> str:
        return self._db_path

    @property
    def is_memory(self) -> bool:
        return self._is_memory

    @contextlib.contextmanager
    def transaction(self, *, immediate: bool = True) -> Iterator[sqlite3.Connection]:
        self._lock.acquire()
        entered = False
        sp_name: Optional[str] = None
        try:
            if self._closed:
                raise DatabaseError("Database connection is closed.")
            if self._tx_depth == 0:
                self._conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            else:
                self._savepoint_seq += 1
                sp_name = f"sp_{self._savepoint_seq}"
                self._conn.execute(f"SAVEPOINT {sp_name}")
            self._tx_depth += 1
            entered = True
            try:
                yield self._conn
            except BaseException:
                if sp_name is not None:
                    self._conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
                    self._conn.execute(f"RELEASE SAVEPOINT {sp_name}")
                else:
                    self._conn.execute("ROLLBACK")
                raise
            else:
                if sp_name is not None:
                    self._conn.execute(f"RELEASE SAVEPOINT {sp_name}")
                else:
                    self._conn.execute("COMMIT")
        finally:
            if entered:
                self._tx_depth -= 1
            self._lock.release()

    def execute(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            if self._closed:
                raise DatabaseError("Database connection is closed.")
            return self._conn.execute(sql, params)

    def fetchone(
        self, sql: str, params: Sequence[Any] = ()
    ) -> Optional[sqlite3.Row]:
        with self._lock:
            if self._closed:
                raise DatabaseError("Database connection is closed.")
            return self._conn.execute(sql, params).fetchone()

    def fetchall(self, sql: str, params: Sequence[Any] = ()) -> List[sqlite3.Row]:
        with self._lock:
            if self._closed:
                raise DatabaseError("Database connection is closed.")
            return self._conn.execute(sql, params).fetchall()

    def get_schema_version(self) -> int:
        row = self.fetchone(
            "SELECT COALESCE(MAX(version), 0) AS version FROM schema_migrations"
        )
        return int(row["version"]) if row is not None else 0

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                self._conn.close()

    def __enter__(self) -> Database:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Convenience Facade Methods
    # ------------------------------------------------------------------
    def save_audit(
        self, audit: Any, *, customer_email: Optional[str] = None
    ) -> Dict[str, Any]:
        return self.audits.save(audit, customer_email=customer_email)

    def get_audit(self, audit_id: str) -> Optional[Dict[str, Any]]:
        return self.audits.get(audit_id)

    def list_audits(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        customer_email: Optional[str] = None,
        url: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        return self.audits.list(
            limit=limit, offset=offset, customer_email=customer_email, url=url
        )

    def create_lead(self, **kwargs: Any) -> Dict[str, Any]:
        return self.leads.create(**kwargs)

    def get_lead(self, lead_id: str) -> Optional[Dict[str, Any]]:
        return self.leads.get(lead_id)

    def list_leads(self, **kwargs: Any) -> List[Dict[str, Any]]:
        return self.leads.list(**kwargs)

    def get_brand_profile(
        self, agency_slug: str = "default", *, fallback_to_default: bool = False
    ) -> Optional[Dict[str, Any]]:
        return self.brand_profiles.get(
            agency_slug, fallback_to_default=fallback_to_default
        )

    def upsert_brand_profile(
        self, profile: Optional[Mapping[str, Any]] = None, **kwargs: Any
    ) -> Dict[str, Any]:
        return self.brand_profiles.upsert(profile, **kwargs)

    def create_checkout_session(self, **kwargs: Any) -> Dict[str, Any]:
        return self.checkout_sessions.create(**kwargs)

    def get_checkout_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        return self.checkout_sessions.get(session_id)

    def update_checkout_session(
        self, session_id: str, **kwargs: Any
    ) -> Optional[Dict[str, Any]]:
        return self.checkout_sessions.update(session_id, **kwargs)

    def claim_webhook_event(self, **kwargs: Any) -> Tuple[bool, Dict[str, Any]]:
        return self.webhook_events.claim_event(**kwargs)

    def mark_webhook_status(
        self, event_id: str, processing_status: str
    ) -> Optional[Dict[str, Any]]:
        return self.webhook_events.mark_status(event_id, processing_status)

    def upsert_entitlement(self, **kwargs: Any) -> Dict[str, Any]:
        return self.entitlements.upsert(**kwargs)

    def has_active_entitlement(
        self,
        email: str,
        required_feature: str = "full_audit",
        *,
        allow_past_due: bool = False,
    ) -> bool:
        return self.entitlements.has_active(
            email, required_feature, allow_past_due=allow_past_due
        )

    def get_entitlements(
        self,
        email: str,
        *,
        active_only: bool = False,
        allow_past_due: bool = False,
    ) -> List[Dict[str, Any]]:
        return self.entitlements.list_for_email(
            email, active_only=active_only, allow_past_due=allow_past_due
        )
