from __future__ import annotations

import http.client
import json
import logging
import math
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

GEMINI_INTERACTIONS_URL = "https://generativelanguage.googleapis.com/v1/interactions"
DEFAULT_GEMINI_MODEL = "gemini-4-hydrogen"

SUPPORTED_FAST_MODELS: Tuple[str, ...] = (
    "gemini-4-hydrogen",
    "gemini-3.5-flash-lite",
    "gemini-4-argon",
    "gemini-4-neon",
    "gemini-4-carbon",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.1-flash-lite",
)

FORBIDDEN_MODEL_PREFIXES: Tuple[str, ...] = (
    "gemini-2.5",
    "gemini-2.0",
    "gemini-1.5",
    "gemini-1.0",
)

FORBIDDEN_REQUEST_KEYS: Tuple[str, ...] = (
    "temperature",
    "top_p",
    "top_k",
    "response_mime_type",
    "candidate_count",
)

DEFAULT_SYSTEM_INSTRUCTION = (
    "You are CiteReady's senior B2B AI-Search (GEO/AEO), Technical SEO, "
    "Conversion & Accessibility Readiness advisor. Synthesize concise, "
    "evidence-backed executive summaries strictly from the provided audit "
    "metrics, pillar scores, check evidence, and signals. Never fabricate "
    "scores or checks, and never claim legal ADA/EAA WCAG certification."
)

SUMMARY_RESPONSE_FORMAT: Dict[str, Any] = {
    "type": "text",
    "mime_type": "application/json",
    "schema": {
        "type": "object",
        "properties": {
            "executive_summary": {
                "type": "string",
                "description": (
                    "Concise 2-3 paragraph B2B executive narrative citing exact overall "
                    "score, grade, pillar scores, AI-search visibility impact, and "
                    "business/revenue risk."
                ),
            },
            "top_priorities": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "rank": {"type": "integer"},
                        "pillar": {
                            "type": "string",
                            "enum": ["geo", "seo", "conversion", "wcag"],
                        },
                        "title": {"type": "string"},
                        "impact": {"type": "string"},
                        "action": {"type": "string"},
                    },
                    "required": ["rank", "pillar", "title", "impact", "action"],
                    "additionalProperties": False,
                },
            },
            "quick_wins": {
                "type": "array",
                "items": {"type": "string"},
            },
            "pillar_takeaways": {
                "type": "object",
                "properties": {
                    "geo": {"type": "string"},
                    "seo": {"type": "string"},
                    "conversion": {"type": "string"},
                    "wcag": {"type": "string"},
                },
                "required": ["geo", "seo", "conversion", "wcag"],
                "additionalProperties": False,
            },
            "wcag_disclaimer": {
                "type": "string",
                "description": (
                    "Explicit note that automated WCAG checks cover ~30-40% "
                    "technical triage only and are not legal certification."
                ),
            },
        },
        "required": [
            "executive_summary",
            "top_priorities",
            "quick_wins",
            "pillar_takeaways",
            "wcag_disclaimer",
        ],
        "additionalProperties": False,
    },
}


class GeminiAPIError(RuntimeError):
    """Raised when the Gemini v1/interactions REST API call or response fails."""

    def __init__(
        self,
        message: str,
        *,
        status_code: Optional[int] = None,
        response_body: str = "",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.response_body = response_body


def sanitize_model_name(model: Optional[str]) -> str:
    """Validate model ID and auto-replace deprecated Gemini 2.5/2.0/1.5/1.0 models."""
    raw = str(model or "").strip()
    if not raw:
        return DEFAULT_GEMINI_MODEL
    normalized = raw[7:] if raw.lower().startswith("models/") else raw
    lowered = normalized.lower()
    if any(lowered.startswith(prefix) for prefix in FORBIDDEN_MODEL_PREFIXES):
        logger.warning(
            "Deprecated Gemini model %r requested; substituting %r",
            raw,
            DEFAULT_GEMINI_MODEL,
        )
        return DEFAULT_GEMINI_MODEL
    return normalized


def build_interaction_payload(
    user_prompt_text: str,
    *,
    model: str = DEFAULT_GEMINI_MODEL,
    system_instruction: str = DEFAULT_SYSTEM_INSTRUCTION,
    response_format: Optional[Dict[str, Any]] = None,
    store: bool = False,
    thinking_level: Optional[str] = "low",
) -> Dict[str, Any]:
    """Build a compliant POST /v1/interactions JSON payload."""
    clean_model = sanitize_model_name(model)
    payload: Dict[str, Any] = {
        "model": clean_model,
        "input": str(user_prompt_text),
        "system_instruction": str(system_instruction),
        "response_format": (
            dict(response_format)
            if response_format is not None
            else SUMMARY_RESPONSE_FORMAT
        ),
        "store": bool(store),
    }
    if thinking_level:
        level = str(thinking_level).strip().lower()
        # "minimal" is invalid on gemini-4-* models; promote to "low".
        if level == "minimal" and clean_model.startswith("gemini-4"):
            level = "low"
        payload["generation_config"] = {"thinking_level": level}
    return payload


def extract_interaction_text(response_dict: Dict[str, Any]) -> str:
    """Extract output_text using the official steps reverse-walk algorithm."""
    if not isinstance(response_dict, dict):
        raise GeminiAPIError("Interaction response must be a JSON object.")

    status = str(response_dict.get("status") or "").strip().lower()
    if status in ("failed", "cancelled"):
        err_detail = response_dict.get("error") or response_dict.get("errors") or ""
        raise GeminiAPIError(
            f"Gemini interaction ended with status={status!r}: {err_detail}",
            response_body=json.dumps(response_dict),
        )

    steps = response_dict.get("steps")
    if isinstance(steps, list):
        text_parts: List[str] = []
        collecting = False
        interrupted = False

        for step in reversed(steps):
            if not isinstance(step, dict):
                continue
            step_type = step.get("type")
            if step_type == "user_input":
                break
            if step_type == "thought":
                continue
            if step_type != "model_output":
                if collecting:
                    break
                continue

            content = step.get("content")
            if not isinstance(content, list):
                if collecting:
                    break
                continue

            for item in reversed(content):
                if not isinstance(item, dict):
                    continue
                if item.get("type") == "text" and isinstance(item.get("text"), str):
                    text_parts.append(item["text"])
                    collecting = True
                elif collecting:
                    interrupted = True
                    break
            if interrupted:
                break

        combined = "".join(reversed(text_parts)).strip()
        if combined:
            return combined

    # Defensive secondary fallback ONLY when `steps` is absent and legacy `outputs` exists.
    if "steps" not in response_dict or response_dict.get("steps") is None:
        outputs = response_dict.get("outputs")
        if isinstance(outputs, list):
            legacy_parts: List[str] = []
            for item in outputs:
                if isinstance(item, dict) and item.get("type") == "text":
                    txt = item.get("text")
                    if isinstance(txt, str):
                        legacy_parts.append(txt)
                elif isinstance(item, str):
                    legacy_parts.append(item)
            combined_legacy = "".join(legacy_parts).strip()
            if combined_legacy:
                return combined_legacy

    if status == "incomplete":
        raise GeminiAPIError(
            "Gemini interaction returned status='incomplete' with no output text.",
            response_body=json.dumps(response_dict),
        )

    raise GeminiAPIError(
        "Gemini interaction response contained no model_output text.",
        response_body=json.dumps(response_dict),
    )


class GeminiInteractionsClient:
    """Pure-stdlib REST client for Gemini POST /v1/interactions."""

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_GEMINI_MODEL,
        endpoint_url: str = GEMINI_INTERACTIONS_URL,
        timeout_s: float = 20.0,
        transport: Optional[Callable[..., Any]] = None,
    ) -> None:
        clean_key = str(api_key or "").strip()
        if not clean_key:
            raise ValueError("api_key is required for GeminiInteractionsClient.")
        self.api_key = clean_key
        self.model = sanitize_model_name(model)
        resolved_endpoint = str(endpoint_url or GEMINI_INTERACTIONS_URL).strip()
        parsed_ep = urllib.parse.urlparse(resolved_endpoint)
        if (
            parsed_ep.scheme.lower() not in ("http", "https")
            or not parsed_ep.netloc
            or any(
                ord(ch) < 0x20 or ord(ch) == 0x7F or ch.isspace()
                for ch in resolved_endpoint
            )
        ):
            raise ValueError(f"Invalid Gemini endpoint_url: {endpoint_url!r}")
        self.endpoint_url = resolved_endpoint
        parsed_timeout = float(timeout_s)
        if not math.isfinite(parsed_timeout):
            raise ValueError(f"timeout_s must be finite, got {timeout_s!r}")
        self.timeout_s = max(1.0, parsed_timeout)
        self._transport = transport if transport is not None else urllib.request.urlopen

    def create_interaction(
        self,
        user_prompt_text: str,
        *,
        system_instruction: str = DEFAULT_SYSTEM_INSTRUCTION,
        response_format: Optional[Dict[str, Any]] = None,
        store: bool = False,
        thinking_level: Optional[str] = "low",
    ) -> Dict[str, Any]:
        payload = build_interaction_payload(
            user_prompt_text,
            model=self.model,
            system_instruction=system_instruction,
            response_format=response_format,
            store=store,
            thinking_level=thinking_level,
        )
        body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url=self.endpoint_url,
            data=body_bytes,
            method="POST",
        )
        req.add_header("x-goog-api-key", self.api_key)
        req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "application/json")

        try:
            with self._transport(req, timeout=self.timeout_s) as resp:
                try:
                    raw_bytes = resp.read(2_097_152 + 1)
                except TypeError:
                    raw_bytes = resp.read()
                if len(raw_bytes) > 2_097_152:
                    raise GeminiAPIError("Gemini API response exceeded 2097152 bytes")
                raw_text = raw_bytes.decode("utf-8")
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                try:
                    err_raw = exc.read(65_536)
                except TypeError:
                    err_raw = exc.read()[:65_536]
                err_body = err_raw.decode("utf-8", errors="replace")
            except Exception:
                err_body = str(exc)
            raise GeminiAPIError(
                f"Gemini API HTTP {exc.code}: {err_body[:300]}",
                status_code=exc.code,
                response_body=err_body,
            ) from exc
        except (
            urllib.error.URLError,
            http.client.HTTPException,
            TimeoutError,
            OSError,
            UnicodeDecodeError,
        ) as exc:
            raise GeminiAPIError(f"Gemini API network error: {exc}") from exc

        try:
            response_dict = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise GeminiAPIError(
                f"Malformed JSON from Gemini API: {exc}",
                response_body=raw_text,
            ) from exc

        output_text = extract_interaction_text(response_dict)
        return {
            "interaction_id": response_dict.get("id", ""),
            "model": response_dict.get("model", self.model),
            "status": response_dict.get("status", "completed"),
            "output_text": output_text,
            "usage": response_dict.get("usage") or {},
            "raw": response_dict,
        }
