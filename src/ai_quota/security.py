"""Security, privacy redaction, 0600 atomic persistence, and TLS helpers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import ssl
import urllib.error
from datetime import datetime, timezone
from typing import Any, Dict, Optional


LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+/=]+", re.IGNORECASE)
_URL_USERINFO_RE = re.compile(r"(https?://)([^/\s@:]+(?::[^/\s@]*)?)@", re.IGNORECASE)
_SECRET_KV_RE = re.compile(
    r"((?:csrf[_-]?token|access[_-]?token|refresh[_-]?token|api[_-]?key|authorization)"
    r"[\"'=\s:]+)([A-Za-z0-9._\-+/=]{6,})",
    re.IGNORECASE,
)
_USER_HOME_RE = re.compile(r"/(?:Users|home)/[^/\s'\"|]+")


def ensure_private_dir(path: str, mode: int = 0o700) -> None:
    """Create a directory and restrict permissions to owner-only."""
    if not path:
        return
    os.makedirs(path, mode=mode, exist_ok=True)
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def atomic_write_json(path: str, payload: Dict[str, Any], mode: int = 0o600) -> None:
    """Write JSON atomically with owner-only file permissions (0600)."""
    parent = os.path.dirname(path)
    if parent:
        ensure_private_dir(parent, mode=0o700)
    tmp_path = f"{path}.tmp.{os.getpid()}"
    fd: Optional[int] = None
    try:
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fd = None
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
        try:
            os.chmod(tmp_path, mode)
        except OSError:
            pass
        os.replace(tmp_path, path)
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def hash_cache_key(canonical_path: str) -> str:
    """Derive a deterministic SHA-256 cache key to avoid persisting user paths/UUIDs."""
    digest = hashlib.sha256(canonical_path.encode("utf-8", errors="replace")).hexdigest()
    return f"sha256:{digest}"


def collapse_home_path(path: str, home: Optional[str] = None) -> str:
    """Collapse local home directory prefix into '~' for privacy-safe UI display."""
    if not path:
        return ""
    resolved_home = os.path.abspath(home or os.path.expanduser("~")).rstrip(os.sep)
    if path == resolved_home:
        return "~"
    prefix = resolved_home + os.sep
    if path.startswith(prefix):
        return "~" + os.sep + path[len(prefix):]
    return _USER_HOME_RE.sub("~", path)


def redact_sensitive_text(text: str, home: Optional[str] = None, max_len: int = 240) -> str:
    """Strip credentials, tokens, URL userinfo, and local user paths from text."""
    if not text:
        return ""
    cleaned = str(text)
    if home:
        cleaned = cleaned.replace(home.rstrip(os.sep), "~")
    cleaned = _BEARER_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _URL_USERINFO_RE.sub(r"\1[REDACTED]@", cleaned)
    cleaned = _SECRET_KV_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _USER_HOME_RE.sub("~", cleaned)
    cleaned = cleaned.replace("\r", " ").replace("\n", " ").replace("|", "│").strip()
    if max_len > 0 and len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 1] + "…"
    return cleaned


def sanitize_error_for_ui(exc: BaseException, home: Optional[str] = None) -> str:
    """Convert exceptions to short, credential-free summaries safe for SwiftBar UI."""
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code}"
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "请求超时"
    if isinstance(exc, urllib.error.URLError):
        reason = getattr(exc, "reason", None)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return "连接超时"
        if isinstance(reason, ssl.SSLError):
            return "TLS 校验失败"
        return "网络连接失败"
    if isinstance(exc, PermissionError):
        return "文件权限不足"
    if isinstance(exc, FileNotFoundError):
        return "目标文件不存在"
    if isinstance(exc, json.JSONDecodeError):
        return "JSON 格式异常"
    name = type(exc).__name__
    msg = redact_sensitive_text(str(exc), home=home, max_len=80)
    return f"{name}: {msg}" if msg else name


def build_local_tls_context(
    host: str,
    allow_self_signed: bool = True,
    ca_bundle: Optional[str] = None,
) -> ssl.SSLContext:
    """
    Create TLS context strictly scoped to loopback hosts for self-signed certs.
    Raises ValueError if self-signed bypass is attempted on any non-loopback host.
    """
    normalized_host = host.strip().lower()
    if ca_bundle and os.path.isfile(ca_bundle):
        return ssl.create_default_context(cafile=ca_bundle)
    if normalized_host not in LOOPBACK_HOSTS:
        if allow_self_signed:
            raise ValueError(f"Refusing insecure TLS context for non-loopback host: {normalized_host}")
        return ssl.create_default_context()
    if allow_self_signed:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    return ssl.create_default_context()


def build_remote_tls_context(ca_bundle: Optional[str] = None) -> ssl.SSLContext:
    """Always enforce standard TLS certificate verification for remote endpoints."""
    if ca_bundle and os.path.isfile(ca_bundle):
        return ssl.create_default_context(cafile=ca_bundle)
    return ssl.create_default_context()


def escape_swiftbar_param(value: str) -> str:
    """Escape value for double-quoted SwiftBar attribute parameters."""
    return (
        str(value)
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("|", "│")
        .replace("\r", " ")
        .replace("\n", " ")
    )


def append_error_log(
    log_path: str,
    message: str,
    home: Optional[str] = None,
    max_bytes: int = 131_072,
) -> None:
    """Append a redacted diagnostic line to a 0600 log file with simple size truncation."""
    try:
        parent = os.path.dirname(log_path)
        if parent:
            ensure_private_dir(parent, mode=0o700)
        if os.path.isfile(log_path) and os.path.getsize(log_path) > max_bytes:
            with open(log_path, "rb") as fh:
                fh.seek(-max_bytes // 2, os.SEEK_END)
                tail = fh.read()
            fd_trunc = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd_trunc, "wb") as fh:
                fh.write(tail)
        ts = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        safe_msg = redact_sensitive_text(message, home=home, max_len=1000)
        fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(f"[{ts}] {safe_msg}\n")
        try:
            os.chmod(log_path, 0o600)
        except OSError:
            pass
    except OSError:
        pass
