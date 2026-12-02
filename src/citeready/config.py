from __future__ import annotations

import math
import os
from dataclasses import dataclass
from typing import Mapping, Optional

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_PLACEHOLDER_STRIPE_KEYS = frozenset(
    {
        "",
        "sk_test_placeholder",
        "sk_test_your_key_here",
        "sk_live_your_key_here",
        "whsec_placeholder",
        "whsec_your_secret_here",
    }
)
_PLACEHOLDER_GEMINI_KEYS = frozenset(
    {
        "",
        "your-api-key",
        "your_api_key",
        "gemini_api_key_placeholder",
        "AIza_placeholder",
    }
)


def _parse_bool(value: Optional[str], default: bool = False) -> bool:
    if value is None or not value.strip():
        return default
    return value.strip().lower() in _TRUTHY


def _parse_int(
    value: Optional[str],
    default: int,
    *,
    min_val: int,
    max_val: int,
    name: str,
) -> int:
    if value is None or not value.strip():
        return default
    try:
        parsed = int(value.strip())
    except ValueError as exc:
        raise ValueError(f"Invalid integer for {name}: {value!r}") from exc
    if not (min_val <= parsed <= max_val):
        raise ValueError(f"{name} must be between {min_val} and {max_val}, got {parsed}")
    return parsed


def _parse_float(
    value: Optional[str],
    default: float,
    *,
    min_val: float,
    name: str,
) -> float:
    if value is None or not value.strip():
        return default
    try:
        parsed = float(value.strip())
    except ValueError as exc:
        raise ValueError(f"Invalid float for {name}: {value!r}") from exc
    if not math.isfinite(parsed):
        raise ValueError(f"{name} must be a finite float, got {value!r}")
    if parsed < min_val:
        raise ValueError(f"{name} must be >= {min_val}, got {parsed}")
    return parsed


@dataclass
class Config:
    port: int = 8765
    host: str = "127.0.0.1"
    db_path: str = "./data/citeready.db"
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    app_base_url: str = "http://127.0.0.1:8765"
    gemini_api_key: str = ""
    allow_private_networks: bool = False
    scan_timeout_s: float = 10.0
    max_response_bytes: int = 2_097_152
    gemini_model: str = "gemini-4-hydrogen"
    require_entitlement: bool = False

    @property
    def citeready_db_path(self) -> str:
        return self.db_path

    @property
    def stripe_mode(self) -> str:
        key = (self.stripe_secret_key or "").strip()
        return "local_simulator" if key in _PLACEHOLDER_STRIPE_KEYS else "stripe_live"

    @property
    def ai_mode(self) -> str:
        key = (self.gemini_api_key or "").strip()
        return "deterministic" if key in _PLACEHOLDER_GEMINI_KEYS else "gemini"

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> Config:
        source = os.environ if env is None else env
        port = _parse_int(source.get("PORT"), 8765, min_val=0, max_val=65535, name="PORT")
        host = (source.get("HOST") or "127.0.0.1").strip() or "127.0.0.1"
        db_path = (source.get("CITEREADY_DB_PATH") or "./data/citeready.db").strip() or "./data/citeready.db"
        stripe_secret_key = (source.get("STRIPE_SECRET_KEY") or "").strip()
        stripe_webhook_secret = (source.get("STRIPE_WEBHOOK_SECRET") or "").strip()
        app_base_url = (source.get("APP_BASE_URL") or "http://127.0.0.1:8765").strip().rstrip("/")
        if not app_base_url:
            app_base_url = "http://127.0.0.1:8765"
        gemini_api_key = (source.get("GEMINI_API_KEY") or "").strip()
        allow_private_networks = _parse_bool(source.get("ALLOW_PRIVATE_NETWORKS"), default=False)
        scan_timeout_s = _parse_float(
            source.get("CITEREADY_SCAN_TIMEOUT_S"),
            10.0,
            min_val=0.5,
            name="CITEREADY_SCAN_TIMEOUT_S",
        )
        max_response_bytes = _parse_int(
            source.get("CITEREADY_MAX_RESPONSE_BYTES"),
            2_097_152,
            min_val=1024,
            max_val=20_971_520,
            name="CITEREADY_MAX_RESPONSE_BYTES",
        )
        gemini_model = (source.get("GEMINI_MODEL") or "gemini-4-hydrogen").strip() or "gemini-4-hydrogen"
        require_entitlement = _parse_bool(source.get("CITEREADY_REQUIRE_ENTITLEMENT"), default=False)
        return cls(
            port=port,
            host=host,
            db_path=db_path,
            stripe_secret_key=stripe_secret_key,
            stripe_webhook_secret=stripe_webhook_secret,
            app_base_url=app_base_url,
            gemini_api_key=gemini_api_key,
            allow_private_networks=allow_private_networks,
            scan_timeout_s=scan_timeout_s,
            max_response_bytes=max_response_bytes,
            gemini_model=gemini_model,
            require_entitlement=require_entitlement,
        )
