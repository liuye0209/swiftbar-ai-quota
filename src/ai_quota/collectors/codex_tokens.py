"""Codex CLI local SQLite token usage collector."""

from __future__ import annotations

import glob
import os
import sqlite3
import urllib.parse
from datetime import datetime, timezone
from typing import Dict

from ..config import Config
from ..formatting import TOKEN_FIELDS


def _empty_bucket() -> Dict[str, int]:
    return {k: 0 for k in TOKEN_FIELDS}


def collect_codex_daily_tokens(cfg: Config) -> Dict[str, Dict[str, int]]:
    """Read token usage from local Codex CLI state SQLite (if any threads exist)."""
    if not cfg.enable_codex:
        return {}
    if not os.path.isdir(cfg.codex_dir):
        return {}
    state_dbs = sorted(glob.glob(os.path.join(cfg.codex_dir, "state_*.sqlite")), reverse=True)
    if not state_dbs:
        return {}
    daily: Dict[str, Dict[str, int]] = {}
    db_path = state_dbs[0]
    try:
        encoded = urllib.parse.quote(db_path, safe="/")
        conn = sqlite3.connect(f"file:{encoded}?mode=ro", uri=True, timeout=1.0)
        try:
            cur = conn.cursor()
            rows = cur.execute(
                "SELECT updated_at, created_at, tokens_used FROM threads WHERE tokens_used > 0"
            ).fetchall()
            for updated_at, created_at, tokens_used in rows:
                ts = updated_at or created_at
                if not ts:
                    continue
                ts_sec = float(ts) / 1000.0 if float(ts) > 1e12 else float(ts)
                day_key = datetime.fromtimestamp(ts_sec, tz=timezone.utc).astimezone().strftime("%Y-%m-%d")
                b = daily.setdefault(day_key, _empty_bucket())
                tok = int(tokens_used)
                b["total"] += tok
                b["requests"] += 1
        finally:
            conn.close()
    except Exception:
        return {}
    return daily
