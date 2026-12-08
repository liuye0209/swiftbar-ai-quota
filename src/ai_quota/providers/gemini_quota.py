"""Gemini CLI OAuth quota provider."""

from __future__ import annotations

import json
import os
import re
import urllib.request
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..config import Config
from ..formatting import format_countdown, parse_iso_utc, resolve_remaining_fraction
from ..security import append_error_log, build_remote_tls_context, sanitize_error_for_ui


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
