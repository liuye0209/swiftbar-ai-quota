"""Real-time AI quota providers."""

from .antigravity_quota import fetch_antigravity_quota, fetch_antigravity_result
from .base import (
    ERROR_AUTH_EXPIRED,
    ERROR_NONE,
    ERROR_PARSE,
    ERROR_TRANSIENT,
    ERROR_UNAVAILABLE,
    ErrorKind,
    FetchResult,
)
from .codex_quota import fetch_codex_quota, fetch_codex_result
from .gemini_quota import fetch_gemini_oauth_quota, fetch_gemini_oauth_result

__all__ = [
    "ERROR_AUTH_EXPIRED",
    "ERROR_NONE",
    "ERROR_PARSE",
    "ERROR_TRANSIENT",
    "ERROR_UNAVAILABLE",
    "ErrorKind",
    "FetchResult",
    "fetch_antigravity_quota",
    "fetch_antigravity_result",
    "fetch_gemini_oauth_quota",
    "fetch_gemini_oauth_result",
    "fetch_codex_quota",
    "fetch_codex_result",
]
