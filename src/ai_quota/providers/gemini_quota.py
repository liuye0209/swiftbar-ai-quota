"""Gemini CLI OAuth quota provider."""

from __future__ import annotations

import json
import os
import urllib.request
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..config import Config
from ..formatting import format_countdown, parse_iso_utc, resolve_remaining_fraction
from ..security import append_error_log, build_remote_tls_context, sanitize_error_for_ui


def fetch_gemini_oauth_quota(cfg: Config, now: datetime) -> Optional[Dict[str, Any]]:
    if not cfg.enable_gemini_oauth:
        return None
    if not os.path.isfile(cfg.gemini_creds_path):
        return None
    try:
        with open(cfg.gemini_creds_path, "r", encoding="utf-8") as fh:
            creds = json.load(fh)
        access_token = creds.get("access_token") or creds.get("accessToken")
        if not access_token:
            return None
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
        raw_buckets = data.get("buckets") or []
        buckets: List[Dict[str, Any]] = []
        for b in raw_buckets:
            if not isinstance(b, dict):
                continue
            model_id = str(b.get("modelId") or b.get("model_id") or "gemini")
            reset_raw = b.get("resetTime") or b.get("reset_time")
            frac = resolve_remaining_fraction(b, reset_raw)
            pct = frac * 100.0 if frac is not None else None
            reset_dt = parse_iso_utc(reset_raw)
            buckets.append({
                "label": model_id,
                "pct": pct,
                "reset_dt": reset_dt,
                "reset_str": format_countdown(reset_dt, now),
            })
        if not buckets:
            return None
        return {"buckets": buckets}
    except Exception as exc:
        if cfg.debug_mode:
            append_error_log(
                cfg.log_path,
                f"gemini_quota failed: {sanitize_error_for_ui(exc, cfg.home)}",
                home=cfg.home,
            )
        return None
