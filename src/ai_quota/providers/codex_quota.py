"""Codex CLI usage quota provider with sanitized error handling."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .. import __version__
from ..config import Config
from ..formatting import format_countdown, parse_iso_utc
from ..security import append_error_log, build_remote_tls_context
from .base import (
    ERROR_NONE,
    ERROR_PARSE,
    ERROR_UNAVAILABLE,
    FetchResult,
    classify_exception,
    make_error_result,
    window_seconds_from_label,
)


def _window_name_from_seconds(raw_seconds: Any, fallback: str) -> str:
    """Derive accurate window name from upstream limit_window_seconds instead of hardcoding slot labels."""
    if isinstance(raw_seconds, (int, float)) and raw_seconds > 0:
        sec = int(round(float(raw_seconds)))
        if 27 * 86400 <= sec <= 32 * 86400:
            return "monthly"
        if 6 * 86400 <= sec <= 8 * 86400:
            return "weekly"
        if sec == 86400:
            return "daily"
        if sec % 86400 == 0:
            return f"{sec // 86400}d"
        if sec % 3600 == 0:
            return f"{sec // 3600}h"
        if sec >= 86400:
            return f"{max(1, int(round(sec / 86400.0)))}d"
        if sec >= 3600:
            return f"{max(1, int(round(sec / 3600.0)))}h"
    return fallback


def _parse_rate_limit_windows(rl: Any, now: datetime) -> List[Dict[str, Any]]:
    if not isinstance(rl, dict):
        return []
    limit_reached = bool(rl.get("limit_reached")) or (rl.get("allowed") is False)
    parsed: List[tuple] = []
    for slot_idx, (key, fallback_label) in enumerate(
        (("primary_window", "5h"), ("secondary_window", "weekly"))
    ):
        w = rl.get(key)
        if not isinstance(w, dict):
            continue
        used = w.get("used_percent")
        if used is None:
            if not limit_reached:
                continue
            rem_pct = 0.0
        else:
            rem_pct = max(0.0, min(100.0, 100.0 - float(used)))
        lim_sec = w.get("limit_window_seconds")
        label = _window_name_from_seconds(lim_sec, fallback_label)
        reset_at = w.get("reset_at")
        reset_dt = None
        if isinstance(reset_at, (int, float)) and reset_at > 0:
            reset_dt = datetime.fromtimestamp(reset_at, tz=timezone.utc)
        elif isinstance(reset_at, str):
            reset_dt = parse_iso_utc(reset_at)
        elif isinstance(w.get("reset_after_seconds"), (int, float)):
            reset_dt = datetime.fromtimestamp(
                now.timestamp() + float(w["reset_after_seconds"]),
                tz=timezone.utc,
            )
        win_sec = int(round(float(lim_sec))) if isinstance(lim_sec, (int, float)) and lim_sec > 0 else window_seconds_from_label(label)
        sort_sec = int(lim_sec) if isinstance(lim_sec, (int, float)) and lim_sec > 0 else (slot_idx + 1) * 100000
        parsed.append((
            sort_sec,
            slot_idx,
            {
                "window": label,
                "window_sec": win_sec,
                "pct": rem_pct,
                "reset_dt": reset_dt,
                "reset_str": format_countdown(reset_dt, now),
            },
        ))
    parsed.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in parsed]


def fetch_codex_result(cfg: Config, now: datetime) -> FetchResult:
    if not cfg.enable_codex:
        return FetchResult("codex", None, ERROR_UNAVAILABLE, "")
    if not os.path.isfile(cfg.codex_auth_path):
        return FetchResult("codex", None, ERROR_UNAVAILABLE, "")
    try:
        with open(cfg.codex_auth_path, "r", encoding="utf-8") as fh:
            auth = json.load(fh)
        if not isinstance(auth, dict):
            return make_error_result("codex", ERROR_PARSE, "凭证文件格式异常", home=cfg.home)
        tokens = auth.get("tokens") if isinstance(auth.get("tokens"), dict) else {}
        access_token = tokens.get("access_token") or auth.get("access_token")
        account_id = tokens.get("account_id") or auth.get("account_id")
        if not access_token:
            return FetchResult("codex", {"status": "api_key_only"}, ERROR_NONE, "")

        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
            "User-Agent": f"SwiftBar-AI-Quota/{__version__}",
        }
        if account_id:
            headers["ChatGPT-Account-Id"] = str(account_id)

        req = urllib.request.Request(
            cfg.codex_usage_url,
            method="GET",
            headers=headers,
        )
        ctx = build_remote_tls_context(cfg.ca_bundle)
        with urllib.request.urlopen(req, timeout=cfg.timeout_sec, context=ctx) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if not isinstance(data, dict):
            return make_error_result("codex", ERROR_PARSE, "配额响应格式异常", home=cfg.home)

        windows = _parse_rate_limit_windows(data.get("rate_limit"), now)

        additional_pools: List[Dict[str, Any]] = []
        raw_additional = data.get("additional_rate_limits")
        if isinstance(raw_additional, list):
            for entry in raw_additional:
                if not isinstance(entry, dict):
                    continue
                pool_name = str(
                    entry.get("limit_name")
                    or entry.get("metered_feature")
                    or entry.get("name")
                    or "Extra"
                ).strip()
                pool_wins = _parse_rate_limit_windows(entry.get("rate_limit"), now)
                if pool_wins:
                    additional_pools.append({
                        "name": pool_name,
                        "windows": pool_wins,
                    })

        code_review_windows = _parse_rate_limit_windows(data.get("code_review_rate_limit"), now)

        return FetchResult(
            provider="codex",
            snapshot={
                "status": "ok",
                "plan": str(data.get("plan_type") or "Codex"),
                "windows": windows,
                "additional_pools": additional_pools,
                "code_review_windows": code_review_windows,
            },
            error_kind=ERROR_NONE,
            error_summary="",
        )
    except Exception as exc:
        kind, safe_err = classify_exception(exc, home=cfg.home)
        if cfg.debug_mode:
            append_error_log(cfg.log_path, f"codex_quota error ({kind}): {safe_err}", home=cfg.home)
        return make_error_result("codex", kind, safe_err, home=cfg.home)


def fetch_codex_quota(cfg: Config, now: datetime) -> Optional[Dict[str, Any]]:
    res = fetch_codex_result(cfg, now)
    if res.ok:
        return res.snapshot
    if res.error_kind == ERROR_UNAVAILABLE:
        return None
    return {"status": "error", "error": res.error_summary or "未知错误"}
