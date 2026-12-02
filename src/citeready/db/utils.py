from __future__ import annotations

import dataclasses
import hashlib
import json
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, Optional, Union


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 Z format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_email(email: Optional[str]) -> str:
    """Normalize an email address to trimmed lowercase."""
    if email is None:
        return ""
    return str(email).strip().lower()


def new_id(prefix: str) -> str:
    """Generate a prefixed random hex identifier."""
    clean_prefix = prefix.strip().rstrip("_") or "id"
    return f"{clean_prefix}_{uuid.uuid4().hex[:16]}"


def sha256_hex(data: Union[bytes, str]) -> str:
    """Compute lowercase SHA-256 hex digest for bytes or UTF-8 string."""
    raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
    return hashlib.sha256(raw).hexdigest()


def to_plain_data(obj: Any) -> Any:
    """Recursively convert dataclasses, custom objects, and mappings to plain JSON-safe primitives."""
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return to_plain_data(dataclasses.asdict(obj))
    if isinstance(obj, Mapping):
        return {str(k): to_plain_data(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [to_plain_data(v) for v in obj]
    if hasattr(obj, "to_dict") and callable(obj.to_dict):
        return to_plain_data(obj.to_dict())
    if hasattr(obj, "__dict__"):
        return {
            str(k): to_plain_data(v)
            for k, v in vars(obj).items()
            if not str(k).startswith("_")
        }
    return str(obj)


def json_dumps(data: Any) -> str:
    """Serialize arbitrary duck-typed data to compact JSON."""
    return json.dumps(to_plain_data(data), ensure_ascii=False, separators=(",", ":"))


def json_loads(raw: Optional[str], default: Any = None) -> Any:
    """Decode JSON string safely, returning a fresh default if empty or None."""
    if raw is None or raw == "":
        if isinstance(default, dict):
            return dict(default)
        if isinstance(default, list):
            return list(default)
        return default
    return json.loads(raw)
