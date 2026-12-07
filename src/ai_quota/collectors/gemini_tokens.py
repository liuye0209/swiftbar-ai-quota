"""Gemini CLI local chat session JSON token collector."""

from __future__ import annotations

import glob
import json
import os
from datetime import datetime, timezone
from typing import Dict

from ..config import Config
from ..formatting import TOKEN_FIELDS, parse_iso_utc


def _empty_bucket() -> Dict[str, int]:
    return {k: 0 for k in TOKEN_FIELDS}


def collect_gemini_cli_daily_tokens(cfg: Config) -> Dict[str, Dict[str, int]]:
    """Read token usage from Gemini CLI chat session JSON files (if present)."""
    if not cfg.enable_gemini_oauth:
        return {}
    files = glob.glob(cfg.gemini_chats_glob)
    if not files:
        return {}
    daily: Dict[str, Dict[str, int]] = {}
    for path in files:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            messages = data.get("messages") if isinstance(data, dict) else None
            if not isinstance(messages, list):
                continue
            fallback_day = datetime.fromtimestamp(
                os.path.getmtime(path), tz=timezone.utc
            ).astimezone().strftime("%Y-%m-%d")
            for msg in messages:
                if not isinstance(msg, dict):
                    continue
                toks = msg.get("tokens")
                if not isinstance(toks, dict):
                    continue
                inp = int(toks.get("input", 0) or 0)
                out = int(toks.get("output", 0) or 0)
                cached = int(toks.get("cached", 0) or 0)
                thoughts = int(toks.get("thoughts", 0) or 0)
                total = int(toks.get("total", 0) or 0)
                comp = inp + out + cached
                if total < comp:
                    total = comp
                if total <= 0:
                    continue
                dt = parse_iso_utc(msg.get("timestamp"))
                day_key = dt.astimezone().strftime("%Y-%m-%d") if dt else fallback_day
                b = daily.setdefault(day_key, _empty_bucket())
                b["input"] += inp
                b["output"] += out
                b["cache_read"] += cached
                b["reasoning"] += thoughts
                b["total"] += total
                b["requests"] += 1
        except Exception:
            continue
    return daily
