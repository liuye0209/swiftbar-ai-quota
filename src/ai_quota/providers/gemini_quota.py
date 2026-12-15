"""Gemini CLI OAuth quota provider."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..auth.oauth import get_valid_gemini_token
from ..config import Config
from ..formatting import format_countdown, parse_iso_utc, resolve_remaining_fraction
from ..security import append_error_log, build_remote_tls_context
from .base import (
    ERROR_AUTH_EXPIRED,
    ERROR_NONE,
    ERROR_PARSE,
    ERROR_UNAVAILABLE,
    FetchResult,
    classify_exception,
    make_error_result,
)


def _normalize_gemini_model_id(raw_id: Any) -> str:
    clean = str(raw_id or "gemini").strip() or "gemini"
    return re.sub(r"_vertex$", "", clean, flags=re.IGNORECASE)


def _infer_gemini_pool(model_id: str) -> str:
    low = model_id.lower()
    if "flash-lite" in low:
        return "Gemini Flash Lite"
    if "flash" in low:
        return "Gemini Flash"
    if "pro" in low:
        return "Gemini Pro"
    return "Gemini"


def _request_gemini_quota_payload(cfg: Config, access_token: str) -> Dict[str, Any]:
    req = urllib.request.Request(
        cfg.gemini_quota_url,
        data=b"{}",
        method="POST",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        },
    )
    ctx = build_remote_tls_context(cfg.ca_bundle)
    with urllib.request.urlopen(req, timeout=cfg.timeout_sec, context=ctx) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("配额响应格式异常")
    return data


def fetch_gemini_oauth_result(
    cfg: Config,
    now: datetime,
    state_entry: Optional[Dict[str, Any]] = None,
) -> FetchResult:
    if not cfg.enable_gemini_oauth:
        return FetchResult("gemini_cli", None, ERROR_UNAVAILABLE, "")
    if not os.path.isfile(cfg.gemini_creds_path):
        return FetchResult("gemini_cli", None, ERROR_UNAVAILABLE, "")

    tok_res = get_valid_gemini_token(cfg, now, state_entry=state_entry, force_refresh=False)
    if tok_res.error_kind != ERROR_NONE or not tok_res.access_token:
        if cfg.debug_mode and tok_res.error_summary:
            append_error_log(
                cfg.log_path,
                f"gemini_quota auth failed ({tok_res.error_kind}): {tok_res.error_summary}",
                home=cfg.home,
            )
        return make_error_result("gemini_cli", tok_res.error_kind, tok_res.error_summary, home=cfg.home)

    access_token = tok_res.access_token
    try:
        try:
            data = _request_gemini_quota_payload(cfg, access_token)
        except urllib.error.HTTPError as exc:
            if int(exc.code) != 401:
                raise
            # Single forced refresh and retry on HTTP 401
            retry_tok = get_valid_gemini_token(
                cfg,
                now,
                state_entry=state_entry,
                force_refresh=True,
                rejected_token=access_token,
            )
            if retry_tok.error_kind != ERROR_NONE or not retry_tok.access_token:
                return make_error_result(
                    "gemini_cli",
                    retry_tok.error_kind,
                    retry_tok.error_summary or "HTTP 401",
                    home=cfg.home,
                )
            data = _request_gemini_quota_payload(cfg, retry_tok.access_token)

        raw_buckets = data.get("buckets") or []
        merged: Dict[str, Dict[str, Any]] = {}
        order: List[str] = []
        for b in raw_buckets:
            if not isinstance(b, dict):
                continue
            model_id = _normalize_gemini_model_id(b.get("modelId") or b.get("model_id"))
            reset_raw = b.get("resetTime") or b.get("reset_time")
            frac = resolve_remaining_fraction(b, reset_raw)
            pct = frac * 100.0 if frac is not None else None
            reset_dt = None if (frac is not None and frac >= 1.0 and not reset_raw) else parse_iso_utc(reset_raw)
            candidate = {
                "label": model_id,
                "pool": _infer_gemini_pool(model_id),
                "pct": pct,
                "reset_dt": reset_dt,
                "reset_str": format_countdown(reset_dt, now),
                "window_sec": 86400 if reset_dt is not None else None,
            }
            existing = merged.get(model_id)
            if existing is None:
                merged[model_id] = candidate
                order.append(model_id)
            else:
                # Merge duplicate _vertex / multi-tokenType entries by keeping the binding bottleneck
                ex_pct = existing.get("pct")
                take_new = False
                if pct is not None and (ex_pct is None or pct < ex_pct):
                    take_new = True
                elif pct is not None and ex_pct is not None and pct == ex_pct:
                    ex_dt = existing.get("reset_dt")
                    if reset_dt is not None and (ex_dt is None or reset_dt < ex_dt):
                        take_new = True
                if take_new:
                    merged[model_id] = candidate

        buckets = [merged[mid] for mid in order]
        if not buckets:
            return make_error_result("gemini_cli", ERROR_PARSE, "返回配额列表为空", home=cfg.home)
        return FetchResult("gemini_cli", {"buckets": buckets}, ERROR_NONE, "")
    except Exception as exc:
        kind, summary = classify_exception(exc, home=cfg.home)
        if cfg.debug_mode:
            append_error_log(
                cfg.log_path,
                f"gemini_quota failed ({kind}): {summary}",
                home=cfg.home,
            )
        return make_error_result("gemini_cli", kind, summary, home=cfg.home)


def fetch_gemini_oauth_quota(cfg: Config, now: datetime) -> Optional[Dict[str, Any]]:
    res = fetch_gemini_oauth_result(cfg, now)
    return res.snapshot if res.ok else None
