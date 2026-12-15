"""Double-checked flock OAuth token renewal with 6h circuit breaker and lossless 0600 write-back."""

from __future__ import annotations

import contextlib
import copy
import fcntl
import hashlib
import json
import os
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterator, Literal, Optional, Tuple

from ..config import Config
from ..formatting import parse_iso_utc
from ..security import (
    atomic_write_json,
    build_remote_tls_context,
    ensure_private_dir,
    redact_sensitive_text,
    sanitize_error_for_ui,
)

ERROR_NONE: Literal["none"] = "none"
ERROR_TRANSIENT: Literal["transient"] = "transient"
ERROR_AUTH_EXPIRED: Literal["auth_expired"] = "auth_expired"
ERROR_PARSE: Literal["parse_error"] = "parse_error"
ERROR_UNAVAILABLE: Literal["unavailable"] = "unavailable"
ErrorKind = Literal["none", "transient", "auth_expired", "parse_error", "unavailable"]


def _classify_oauth_exception(exc: BaseException, home: Optional[str] = None) -> Tuple[ErrorKind, str]:
    summary = sanitize_error_for_ui(exc, home=home)
    if isinstance(exc, urllib.error.HTTPError):
        return (ERROR_AUTH_EXPIRED if int(exc.code) in (400, 401, 403) else ERROR_TRANSIENT), summary
    if isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError, ValueError, KeyError, TypeError)):
        return ERROR_PARSE, summary
    if isinstance(exc, (TimeoutError, socket.timeout, urllib.error.URLError, OSError)):
        return ERROR_TRANSIENT, summary
    return ERROR_TRANSIENT, summary

DEFAULT_GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
PROACTIVE_REFRESH_MARGIN_SEC = 300
AUTH_CIRCUIT_BREAKER_SEC = 6 * 3600

_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: Dict[str, threading.Lock] = {}


@dataclass(frozen=True)
class TokenAcquireResult:
    access_token: Optional[str]
    error_kind: ErrorKind = ERROR_NONE
    error_summary: str = ""
    refreshed: bool = False
    circuit_open_until: Optional[str] = None
    circuit_creds_fp: Optional[str] = None
    circuit_cleared: bool = False


def compute_creds_fingerprint(path: str) -> Optional[str]:
    """Compute a privacy-safe fingerprint (mtime_ns + SHA-256) of a credentials file."""
    try:
        st = os.stat(path)
        with open(path, "rb") as fh:
            digest = hashlib.sha256(fh.read()).hexdigest()
        return f"{st.st_mtime_ns}:{digest}"
    except OSError:
        return None


def _get_thread_lock(lock_path: str) -> threading.Lock:
    with _THREAD_LOCKS_GUARD:
        lk = _THREAD_LOCKS.get(lock_path)
        if lk is None:
            lk = threading.Lock()
            _THREAD_LOCKS[lock_path] = lk
        return lk


@contextlib.contextmanager
def _oauth_provider_lock(cfg: Config, provider: str) -> Iterator[None]:
    """Acquire both in-process threading lock and cross-process fcntl.flock(LOCK_EX)."""
    ensure_private_dir(cfg.data_dir, mode=0o700)
    lock_path = os.path.join(cfg.data_dir, f".oauth_{provider}.lock")
    tlock = _get_thread_lock(lock_path)
    with tlock:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                os.chmod(lock_path, 0o600)
            except OSError:
                pass
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _read_creds_file(path: str) -> Optional[Dict[str, Any]]:
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError("Credentials payload is not a JSON object")
    return data


def _extract_access_token(creds: Dict[str, Any]) -> Optional[str]:
    tok = creds.get("access_token") or creds.get("accessToken")
    return str(tok).strip() if isinstance(tok, str) and tok.strip() else None


def _extract_refresh_token(creds: Dict[str, Any]) -> Optional[str]:
    tok = creds.get("refresh_token") or creds.get("refreshToken")
    return str(tok).strip() if isinstance(tok, str) and tok.strip() else None


def _parse_expiry_epoch(creds: Dict[str, Any]) -> Optional[float]:
    """Parse expiry_date (ms or s epoch) or expires_at / expiry ISO timestamp to UTC epoch seconds."""
    for key in ("expiry_date", "expires_at", "expiry", "expiresAt"):
        raw = creds.get(key)
        if raw is None or raw == "":
            continue
        if isinstance(raw, (int, float)):
            val = float(raw)
            if val <= 0:
                continue
            return val / 1000.0 if val > 1e12 else val
        if isinstance(raw, str):
            stripped = raw.strip()
            try:
                val = float(stripped)
                if val > 0:
                    return val / 1000.0 if val > 1e12 else val
            except ValueError:
                dt = parse_iso_utc(stripped)
                if dt is not None:
                    return dt.timestamp()
    return None


def _resolve_oauth_client(cfg: Config, creds: Dict[str, Any]) -> tuple:
    client_id = (
        creds.get("client_id")
        or creds.get("clientId")
        or cfg.gemini_oauth_client_id
        or ""
    )
    client_secret = (
        creds.get("client_secret")
        or creds.get("clientSecret")
        or cfg.gemini_oauth_client_secret
        or ""
    )
    token_url = (
        creds.get("token_uri")
        or creds.get("token_url")
        or cfg.gemini_token_url
        or DEFAULT_GOOGLE_TOKEN_URL
    )
    return str(client_id).strip(), str(client_secret).strip(), str(token_url).strip()


def _apply_circuit_state(state_entry: Optional[Dict[str, Any]], res: TokenAcquireResult) -> None:
    if not isinstance(state_entry, dict):
        return
    if res.circuit_cleared:
        state_entry["auth_circuit_open_until"] = None
        state_entry["auth_circuit_creds_fp"] = None
    if res.circuit_open_until is not None:
        state_entry["auth_circuit_open_until"] = res.circuit_open_until
        state_entry["auth_circuit_creds_fp"] = res.circuit_creds_fp


def _write_back_creds_lossless(
    path: str,
    new_access_token: str,
    new_expiry_epoch: float,
    new_refresh_token: Optional[str] = None,
) -> None:
    """Read current creds file and update only token/expiry fields, preserving all unknown fields."""
    current: Dict[str, Any] = {}
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                current = copy.deepcopy(loaded)
        except Exception:
            current = {}

    current["access_token"] = new_access_token
    if "accessToken" in current:
        current["accessToken"] = new_access_token
    if new_refresh_token:
        current["refresh_token"] = new_refresh_token
        if "refreshToken" in current:
            current["refreshToken"] = new_refresh_token

    orig_exp = current.get("expiry_date")
    if isinstance(orig_exp, (int, float)) and 0 < float(orig_exp) < 1e12:
        current["expiry_date"] = int(round(new_expiry_epoch))
    else:
        current["expiry_date"] = int(round(new_expiry_epoch * 1000))

    if "expires_at" in current:
        if isinstance(current["expires_at"], str):
            current["expires_at"] = datetime.fromtimestamp(
                new_expiry_epoch, tz=timezone.utc
            ).isoformat(timespec="seconds")
        else:
            current["expires_at"] = int(round(new_expiry_epoch))

    atomic_write_json(path, current, mode=0o600)


def _perform_token_refresh(
    cfg: Config,
    refresh_token: str,
    client_id: str,
    client_secret: str,
    token_url: str,
    now_utc: datetime,
) -> TokenAcquireResult:
    form_fields = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": client_id,
    }
    if client_secret:
        form_fields["client_secret"] = client_secret

    body_bytes = urllib.parse.urlencode(form_fields).encode("utf-8")
    req = urllib.request.Request(
        token_url,
        data=body_bytes,
        method="POST",
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
    )
    ctx = build_remote_tls_context(cfg.ca_bundle)
    try:
        with urllib.request.urlopen(req, timeout=cfg.timeout_sec, context=ctx) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        if not isinstance(payload, dict):
            return TokenAcquireResult(None, ERROR_PARSE, "OAuth 刷新响应格式异常")
        new_tok = payload.get("access_token")
        if not isinstance(new_tok, str) or not new_tok.strip():
            return TokenAcquireResult(None, ERROR_PARSE, "OAuth 刷新响应缺少 access_token")
        new_tok = new_tok.strip()
        try:
            expires_in = float(payload.get("expires_in") or 3600)
        except (TypeError, ValueError):
            expires_in = 3600.0
        if expires_in <= 0:
            expires_in = 3600.0
        new_exp_epoch = now_utc.timestamp() + expires_in
        new_ref = payload.get("refresh_token")
        new_ref_str = str(new_ref).strip() if isinstance(new_ref, str) and new_ref.strip() else None
        _write_back_creds_lossless(
            cfg.gemini_creds_path,
            new_access_token=new_tok,
            new_expiry_epoch=new_exp_epoch,
            new_refresh_token=new_ref_str,
        )
        return TokenAcquireResult(
            access_token=new_tok,
            error_kind=ERROR_NONE,
            error_summary="",
            refreshed=True,
            circuit_cleared=True,
        )
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            raw_b = exc.read(4096)
            err_body = raw_b.decode("utf-8", errors="ignore") if isinstance(raw_b, bytes) else str(raw_b)
        except Exception:
            err_body = ""
        low_body = err_body.lower()
        if int(exc.code) in (400, 401) or "invalid_grant" in low_body:
            open_until = (now_utc + timedelta(seconds=AUTH_CIRCUIT_BREAKER_SEC)).astimezone(
                timezone.utc
            ).isoformat(timespec="seconds")
            fp = compute_creds_fingerprint(cfg.gemini_creds_path)
            msg = "OAuth 凭证已失效 (invalid_grant)" if "invalid_grant" in low_body else f"OAuth 刷新失败 (HTTP {exc.code})"
            return TokenAcquireResult(
                access_token=None,
                error_kind=ERROR_AUTH_EXPIRED,
                error_summary=msg,
                circuit_open_until=open_until,
                circuit_creds_fp=fp,
            )
        return TokenAcquireResult(
            access_token=None,
            error_kind=ERROR_TRANSIENT,
            error_summary=f"OAuth 刷新暂不可用 (HTTP {exc.code})",
        )
    except Exception as exc:
        kind, summary = _classify_oauth_exception(exc, home=cfg.home)
        return TokenAcquireResult(
            access_token=None,
            error_kind=kind,
            error_summary=redact_sensitive_text(summary, home=cfg.home, max_len=120),
        )


def get_valid_gemini_token(
    cfg: Config,
    now_utc: datetime,
    state_entry: Optional[Dict[str, Any]] = None,
    force_refresh: bool = False,
    rejected_token: Optional[str] = None,
) -> TokenAcquireResult:
    """
    Obtain a valid Gemini OAuth access_token with lock-free fast path,
    double-checked flock refresh, 6h circuit breaker with auto-reset on creds update,
    and graceful fallback when client config is absent for a non-expired token.
    """
    creds_path = cfg.gemini_creds_path
    if not os.path.isfile(creds_path):
        return TokenAcquireResult(None, ERROR_UNAVAILABLE, "")

    try:
        creds = _read_creds_file(creds_path)
    except Exception as exc:
        kind, summary = _classify_oauth_exception(exc, home=cfg.home)
        return TokenAcquireResult(None, kind, summary)

    assert creds is not None
    now_ts = now_utc.timestamp()
    current_fp = compute_creds_fingerprint(creds_path)
    access_token = _extract_access_token(creds)
    expires_at = _parse_expiry_epoch(creds)

    # 1. Check circuit breaker & auto-reset if local creds were updated or hold a valid new token
    circuit_cleared = False
    if isinstance(state_entry, dict):
        open_until_raw = state_entry.get("auth_circuit_open_until")
        open_until_dt = parse_iso_utc(open_until_raw) if open_until_raw else None
        recorded_fp = state_entry.get("auth_circuit_creds_fp")
        if open_until_dt is not None:
            creds_changed = bool(current_fp and recorded_fp and current_fp != recorded_fp)
            has_unexpired_token = (
                not force_refresh
                and access_token is not None
                and (expires_at is None or expires_at > now_ts)
                and (not rejected_token or access_token != rejected_token)
            )
            if creds_changed or has_unexpired_token or now_utc >= open_until_dt:
                circuit_cleared = True
                state_entry["auth_circuit_open_until"] = None
                state_entry["auth_circuit_creds_fp"] = None
            else:
                return TokenAcquireResult(
                    access_token=None,
                    error_kind=ERROR_AUTH_EXPIRED,
                    error_summary="授权熔断中，请重新登录 Gemini CLI",
                    circuit_open_until=open_until_raw,
                    circuit_creds_fp=recorded_fp,
                )

    # 2. Lock-free fast path: > 300s until expiry
    if (
        not force_refresh
        and access_token is not None
        and (expires_at is None or (expires_at - now_ts) > PROACTIVE_REFRESH_MARGIN_SEC)
    ):
        return TokenAcquireResult(
            access_token=access_token,
            error_kind=ERROR_NONE,
            error_summary="",
            refreshed=False,
            circuit_cleared=circuit_cleared,
        )

    # 3. Check refresh prerequisites before acquiring lock
    refresh_token = _extract_refresh_token(creds)
    client_id, client_secret, token_url = _resolve_oauth_client(cfg, creds)
    can_refresh = bool(refresh_token and client_id)
    if not can_refresh:
        # Constraint #1: if token is NOT yet actually expired (just inside 300s proactive margin),
        # keep using current token instead of falsely failing or opening circuit breaker!
        if (
            not force_refresh
            and access_token is not None
            and expires_at is not None
            and expires_at > now_ts
        ):
            return TokenAcquireResult(
                access_token=access_token,
                error_kind=ERROR_NONE,
                error_summary="",
                refreshed=False,
                circuit_cleared=circuit_cleared,
            )
        return TokenAcquireResult(
            access_token=None,
            error_kind=ERROR_AUTH_EXPIRED,
            error_summary="OAuth 凭证已过期且缺少自动续期配置，请重新登录",
            circuit_cleared=circuit_cleared,
        )

    # 4. Double-checked exclusive lock refresh
    with _oauth_provider_lock(cfg, "gemini"):
        try:
            fresh_creds = _read_creds_file(creds_path)
        except Exception as exc:
            kind, summary = _classify_oauth_exception(exc, home=cfg.home)
            return TokenAcquireResult(None, kind, summary)

        assert fresh_creds is not None
        fresh_tok = _extract_access_token(fresh_creds)
        fresh_exp = _parse_expiry_epoch(fresh_creds)

        # Another concurrent process/thread already refreshed the token!
        if not force_refresh:
            if fresh_tok is not None and (
                fresh_exp is None or (fresh_exp - now_ts) > PROACTIVE_REFRESH_MARGIN_SEC
            ):
                return TokenAcquireResult(
                    access_token=fresh_tok,
                    error_kind=ERROR_NONE,
                    error_summary="",
                    refreshed=False,
                    circuit_cleared=True,
                )
        else:
            if (
                fresh_tok is not None
                and rejected_token is not None
                and fresh_tok != rejected_token
                and (fresh_exp is None or fresh_exp > now_ts)
            ):
                return TokenAcquireResult(
                    access_token=fresh_tok,
                    error_kind=ERROR_NONE,
                    error_summary="",
                    refreshed=False,
                    circuit_cleared=True,
                )

        fresh_refresh = _extract_refresh_token(fresh_creds) or refresh_token
        f_cid, f_csec, f_url = _resolve_oauth_client(cfg, fresh_creds)
        res = _perform_token_refresh(
            cfg=cfg,
            refresh_token=fresh_refresh,
            client_id=f_cid or client_id,
            client_secret=f_csec or client_secret,
            token_url=f_url or token_url,
            now_utc=now_utc,
        )
        _apply_circuit_state(state_entry, res)
        return res
