"""Unified provider FetchResult contract and sanitized error classification."""

from __future__ import annotations

import json
import re
import socket
import urllib.error
from dataclasses import dataclass
from typing import Any, Dict, Literal, Optional, Tuple

from ..security import redact_sensitive_text, sanitize_error_for_ui

ERROR_NONE: Literal["none"] = "none"
ERROR_TRANSIENT: Literal["transient"] = "transient"
ERROR_AUTH_EXPIRED: Literal["auth_expired"] = "auth_expired"
ERROR_PARSE: Literal["parse_error"] = "parse_error"
ERROR_UNAVAILABLE: Literal["unavailable"] = "unavailable"

ErrorKind = Literal["none", "transient", "auth_expired", "parse_error", "unavailable"]

VALID_ERROR_KINDS = frozenset({
    ERROR_NONE,
    ERROR_TRANSIENT,
    ERROR_AUTH_EXPIRED,
    ERROR_PARSE,
    ERROR_UNAVAILABLE,
})


@dataclass(frozen=True)
class FetchResult:
    provider: str
    snapshot: Optional[Dict[str, Any]] = None
    error_kind: ErrorKind = ERROR_NONE
    error_summary: str = ""

    @property
    def ok(self) -> bool:
        return self.error_kind == ERROR_NONE and self.snapshot is not None


def make_error_result(
    provider: str,
    error_kind: ErrorKind,
    raw_summary: str,
    home: Optional[str] = None,
) -> FetchResult:
    """Create a FetchResult whose error_summary is always redacted."""
    safe = redact_sensitive_text(raw_summary, home=home, max_len=120) if raw_summary else ""
    return FetchResult(
        provider=provider,
        snapshot=None,
        error_kind=error_kind,
        error_summary=safe,
    )


def classify_http_status(code: int) -> ErrorKind:
    if code in (401, 403):
        return ERROR_AUTH_EXPIRED
    return ERROR_TRANSIENT


def classify_exception(
    exc: BaseException,
    home: Optional[str] = None,
) -> Tuple[ErrorKind, str]:
    """Classify an exception into ErrorKind and a sanitized UI-safe summary."""
    summary = sanitize_error_for_ui(exc, home=home)
    if isinstance(exc, urllib.error.HTTPError):
        return classify_http_status(int(exc.code)), summary
    if isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError, ValueError, KeyError, TypeError)):
        return ERROR_PARSE, summary
    if isinstance(exc, (TimeoutError, socket.timeout, urllib.error.URLError, OSError)):
        return ERROR_TRANSIENT, summary
    return ERROR_TRANSIENT, summary


def window_seconds_from_label(window: Any) -> Optional[int]:
    """Infer standard window length in seconds from normalized window labels."""
    w = str(window or "").strip().lower()
    if w == "5h":
        return 5 * 3600
    if w in ("daily", "1d", "24h"):
        return 86400
    if w in ("weekly", "7d"):
        return 7 * 86400
    if w in ("monthly", "30d"):
        return 30 * 86400
    m = re.match(r"^(\d+)([hd])$", w)
    if m:
        num = int(m.group(1))
        unit = m.group(2)
        if num > 0:
            return num * (3600 if unit == "h" else 86400)
    return None
