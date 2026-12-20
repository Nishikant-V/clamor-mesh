"""
Shared LLM client for all AI features.

Uses Google Gemini via the google-genai SDK.
Set GEMINI_API_KEY in backend/.env (optional GEMINI_MODEL).

Phase 1 offline safety:
- backend/.env is only used as a default; explicit environment variables win.
- Each request has a short, bounded HTTP timeout (GEMINI_TIMEOUT_SECONDS).
- After a failed/unreachable call, a short cooldown (GEMINI_OFFLINE_COOLDOWN_SECONDS)
  makes background AI refreshes return immediately instead of retrying Gemini
  over and over while the laptop has no internet.
"""
from __future__ import annotations

import logging
import math
import os
import time
from pathlib import Path

from dotenv import load_dotenv

logger = logging.getLogger(__name__)
_ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
# Load project defaults once without overriding explicit process env (tests,
# deployment secrets, or local overrides must win over backend/.env).
load_dotenv(_ENV_PATH, override=False)

_last_error: str | None = None


def last_llm_error() -> str | None:
    return _last_error


def _remember_error(exc: Exception | None) -> None:
    global _last_error
    if exc is None:
        _last_error = None
        return
    status = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if status == 401 or "UNAUTHENTICATED" in str(exc):
        _last_error = "Gemini rejected the API key. Agent paused."
        return
    _last_error = "Gemini did not respond. Agent paused."

DEFAULT_MODEL = "gemini-3.5-flash-lite"
# Gemini rejects deadlines below 10 s with INVALID_ARGUMENT, so 10 s is the
# shortest online-compatible timeout. The SDK retry is disabled below, and
# transport failures trip the cooldown so offline work fails fast.
DEFAULT_TIMEOUT_SECONDS = 12.0
MIN_TIMEOUT_SECONDS = 10.0
DEFAULT_COOLDOWN_SECONDS = 30.0
_MAX_ATTEMPTS = 2
_RETRY_DELAY_S = 1.0
_client_instance = None
_client_key: tuple[str, int] | None = None
_cooldown_until = 0.0


def _positive_float_env(
    name: str,
    default: float,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(value) or value <= 0:
        return default
    if minimum is not None and value < minimum:
        return minimum
    return min(value, maximum) if maximum is not None else value


def _timeout_seconds() -> float:
    return _positive_float_env(
        "GEMINI_TIMEOUT_SECONDS",
        DEFAULT_TIMEOUT_SECONDS,
        minimum=MIN_TIMEOUT_SECONDS,
        maximum=120.0,
    )


def _cooldown_seconds() -> float:
    return _positive_float_env("GEMINI_OFFLINE_COOLDOWN_SECONDS", DEFAULT_COOLDOWN_SECONDS, maximum=600.0)


def llm_in_cooldown() -> bool:
    """True right after a Gemini failure; background callers can skip network work."""
    return time.monotonic() < _cooldown_until


def _trip_cooldown() -> None:
    global _cooldown_until
    _cooldown_until = time.monotonic() + _cooldown_seconds()


def _clear_cooldown() -> None:
    global _cooldown_until
    _cooldown_until = 0.0


def gemini_configured() -> bool:
    return bool(os.getenv("GEMINI_API_KEY", "").strip())


def _client():
    global _client_instance, _client_key
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None
    timeout_ms = max(1, int(_timeout_seconds() * 1000))
    key = (api_key, timeout_ms)
    if _client_instance is None or _client_key != key:
        from google import genai
        from google.genai import types

        # Disable SDK-internal retries so our own bounded retry loop controls
        # both the number of attempts and the total wall-clock time offline.
        http_options = types.HttpOptions(
            timeout=timeout_ms,
            retry_options=types.HttpRetryOptions(attempts=1),
        )
        _client_instance = genai.Client(api_key=api_key, http_options=http_options)
        _client_key = key
    return _client_instance


def _response_text(response: object) -> str:
    text = getattr(response, "text", None) or ""
    if text.strip():
        return text.strip()
    candidates = getattr(response, "candidates", None) or []
    chunks: list[str] = []
    for candidate in candidates:
        content = getattr(candidate, "content", None)
        parts = getattr(content, "parts", None) or []
        for part in parts:
            if getattr(part, "thought", None):
                continue
            part_text = getattr(part, "text", None) or ""
            if part_text.strip():
                chunks.append(part_text.strip())
    return "\n".join(chunks).strip()


def _status_code(exc: Exception) -> int | None:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if isinstance(code, int):
        return code
    message = str(exc)
    for status in (401, 429, 500, 503):
        if str(status) in message:
            return status
    return None


def call_llm(
    prompt: str,
    *,
    system: str | None = None,
    max_output_tokens: int | None = None,
    json_mode: bool = False,
) -> str | None:
    """
    Send a prompt to Gemini and return raw text.

    Returns None if GEMINI_API_KEY is missing, Gemini is in the offline
    cooldown, or the call fails/times out. json_mode asks Gemini for an
    application/json body. Without it, gemini-3.5-flash-lite often returns an
    empty MALFORMED_RESPONSE.
    """
    global _last_error
    if llm_in_cooldown():
        # Keep the previous failure message for the UI, but do not make another
        # network call while offline.
        if _last_error is None:
            _last_error = "Gemini did not respond. Agent paused."
        return None

    try:
        client = _client()
    except Exception as e:
        # A missing/broken optional SDK or client initialization must behave
        # like any other Gemini outage, never crash SOS/report handling.
        _last_error = "Gemini did not respond. Agent paused."
        _trip_cooldown()
        logger.warning("Gemini client unavailable: %s", e)
        return None

    if client is None:
        _last_error = "GEMINI_API_KEY is not set. Agent paused."
        logger.warning("GEMINI_API_KEY not set; skipping LLM call")
        return None

    model = os.getenv("GEMINI_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL

    try:
        from google.genai import types
        from google.genai import errors as genai_errors
    except Exception as e:
        _last_error = "Gemini did not respond. Agent paused."
        _trip_cooldown()
        logger.warning("Gemini SDK unavailable: %s", e)
        return None

    config_kwargs: dict = {
        "automatic_function_calling": types.AutomaticFunctionCallingConfig(
            disable=True
        ),
    }
    if system:
        config_kwargs["system_instruction"] = system
    if max_output_tokens is not None:
        config_kwargs["max_output_tokens"] = max_output_tokens
    if json_mode:
        config_kwargs["response_mime_type"] = "application/json"
    config = types.GenerateContentConfig(**config_kwargs)

    last_err: Exception | None = None
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            response = client.models.generate_content(
                model=model,
                contents=prompt,
                config=config,
            )
            text = _response_text(response)
            if text:
                _last_error = None
                _clear_cooldown()
                return text
            finish = None
            candidates = getattr(response, "candidates", None) or []
            if candidates:
                finish = getattr(candidates[0], "finish_reason", None)
            logger.warning(
                "Gemini returned an empty body (model=%s attempt=%s finish=%s)",
                model,
                attempt,
                finish,
            )
            if attempt < _MAX_ATTEMPTS:
                time.sleep(_RETRY_DELAY_S * attempt)
                continue
            _last_error = "Gemini returned an empty response. Agent paused."
            _trip_cooldown()
            return None
        except genai_errors.ServerError as e:
            last_err = e
            if attempt < _MAX_ATTEMPTS:
                time.sleep(_RETRY_DELAY_S * attempt)
                continue
        except genai_errors.ClientError as e:
            last_err = e
            if _status_code(e) == 429 and attempt < _MAX_ATTEMPTS:
                time.sleep(_RETRY_DELAY_S * attempt * 2)
                continue
            break
        except Exception as e:
            # Connection/DNS/timeout errors: trip the breaker immediately so
            # other background AI work does not repeat the same wait.
            last_err = e
            _trip_cooldown()
            break

    if last_err is not None:
        _remember_error(last_err)
        _trip_cooldown()
        logger.warning("Gemini call_llm failed (model=%s): %s", model, last_err)
    return None


def parse_llm_json(raw: str) -> dict:
    """Strip optional markdown fences and parse JSON object/array."""
    import json

    text = raw.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith("json"):
            text = text[4:].strip()
    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise ValueError("LLM JSON root must be an object")
    return payload
