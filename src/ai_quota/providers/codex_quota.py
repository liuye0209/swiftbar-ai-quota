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
from ..security import append_error_log, build_remote_tls_context, sanitize_error_for_ui


def fetch_codex_quota(cfg: Config, now: datetime) -> Optional[Dict[str, Any]]:
    if not cfg.enable_codex:
        return None
    if not os.path.isfile(cfg.codex_auth_path):
        return None
    try:
        with open(cfg.codex_auth_path, "r", encoding="utf-8") as fh:
            auth = json.load(fh)
        tokens = auth.get("tokens") if isinstance(auth.get("tokens"), dict) else {}
        access_token = tokens.get("access_token") or auth.get("access_token")
        account_id = tokens.get("account_id") or auth.get("account_id")
        if not access_token:
            return {"status": "api_key_only"}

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

        rl = data.get("rate_limit") or {}
        windows: List[Dict[str, Any]] = []
        for key, label in (("primary_window", "5h"), ("secondary_window", "weekly")):
            w = rl.get(key)
            if not isinstance(w, dict):
                continue
            used = w.get("used_percent")
            if used is None:
                continue
            rem_pct = max(0.0, min(100.0, 100.0 - float(used)))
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
            windows.append({
                "window": label,
                "pct": rem_pct,
                "reset_dt": reset_dt,
                "reset_str": format_countdown(reset_dt, now),
            })

        return {
            "status": "ok",
            "plan": str(data.get("plan_type") or "Codex"),
            "windows": windows,
        }
    except urllib.error.HTTPError as exc:
        if cfg.debug_mode:
            append_error_log(cfg.log_path, f"codex_quota HTTP {exc.code}", home=cfg.home)
        return {"status": "error", "error": f"HTTP {exc.code}"}
    except Exception as exc:
        safe_err = sanitize_error_for_ui(exc, cfg.home)
        if cfg.debug_mode:
            append_error_log(cfg.log_path, f"codex_quota error: {safe_err}", home=cfg.home)
        return {"status": "error", "error": safe_err}
