"""Main entrypoint with concurrent fetching, hard time budget, and global fallback."""

from __future__ import annotations

import concurrent.futures
import os
import sys
import traceback
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from .config import Config, load_config
from .providers import (
    fetch_antigravity_quota,
    fetch_codex_quota,
    fetch_gemini_oauth_quota,
)
from .renderer import render_dashboard, render_fatal_fallback
from .security import append_error_log, sanitize_error_for_ui
from .storage import empty_bucket, merge_and_save_quota_snapshot, sync_and_aggregate_token_stats


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _empty_token_stats(now_local: datetime) -> Dict[str, Any]:
    return {
        "today_key": now_local.strftime("%Y-%m-%d"),
        "month_prefix": now_local.strftime("%Y-%m"),
        "year_prefix": now_local.strftime("%Y"),
        "today": empty_bucket(),
        "month": empty_bucket(),
        "year": empty_bucket(),
        "today_sources": {},
        "month_sources": {},
        "year_sources": {},
        "month_days": [],
        "year_months": [],
        "year_active_days": 0,
    }


def run_plugin(cfg: Optional[Config] = None, emit: Callable[[str], None] = print) -> int:
    """Execute full data collection and render SwiftBar output with guaranteed fallback."""
    _configure_stdio()
    active_cfg: Optional[Config] = None
    try:
        active_cfg = cfg if cfg is not None else load_config()
        now_utc = datetime.now(timezone.utc)
        now_local = now_utc.astimezone()

        warnings: List[str] = []
        token_stats = _empty_token_stats(now_local)
        ag: Optional[Dict[str, Any]] = None
        gemini_cli: Optional[Dict[str, Any]] = None
        codex: Optional[Dict[str, Any]] = None

        executor = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="aiq")
        try:
            fut_map = {
                "tokens": executor.submit(sync_and_aggregate_token_stats, active_cfg, now_local),
                "antigravity": executor.submit(fetch_antigravity_quota, active_cfg, now_utc),
                "gemini_cli": executor.submit(fetch_gemini_oauth_quota, active_cfg, now_utc),
                "codex": executor.submit(fetch_codex_quota, active_cfg, now_utc),
            }
            done, not_done = concurrent.futures.wait(
                list(fut_map.values()),
                timeout=active_cfg.total_budget_sec,
            )

            for name, fut in fut_map.items():
                if fut not in done:
                    warnings.append(f"{name} 拉取超时 (>{active_cfg.total_budget_sec:.0f}s)")
                    continue
                try:
                    res = fut.result()
                except Exception as exc:
                    err_txt = sanitize_error_for_ui(exc, active_cfg.home)
                    append_error_log(active_cfg.log_path, f"{name} worker failed: {err_txt}", home=active_cfg.home)
                    if name == "codex":
                        codex = {"status": "error", "error": err_txt}
                    elif name == "tokens":
                        warnings.append(f"Token 统计读取异常: {err_txt}")
                    continue

                if name == "tokens" and isinstance(res, dict):
                    token_stats = res
                elif name == "antigravity":
                    ag = res
                elif name == "gemini_cli":
                    gemini_cli = res
                elif name == "codex":
                    codex = res

            if not_done:
                append_error_log(
                    active_cfg.log_path,
                    f"total_budget_sec={active_cfg.total_budget_sec} exceeded with {len(not_done)} pending workers",
                    home=active_cfg.home,
                )
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

        ag, gemini_cli, codex = merge_and_save_quota_snapshot(
            active_cfg, ag, gemini_cli, codex, now_utc
        )

        render_dashboard(
            cfg=active_cfg,
            now_local=now_local,
            token_stats=token_stats,
            ag=ag,
            gemini_cli=gemini_cli,
            codex=codex,
            warnings=warnings,
            emit=emit,
        )
        return 0
    except BrokenPipeError:
        return 0
    except Exception as exc:
        home = active_cfg.home if active_cfg is not None else os.path.expanduser("~")
        log_path = (
            active_cfg.log_path
            if active_cfg is not None
            else os.path.join(home, ".config", "swiftbar-ai-quota", "plugin.log")
        )
        summary = sanitize_error_for_ui(exc, home=home)
        tb = traceback.format_exc()
        append_error_log(log_path, f"fatal: {summary} | {tb}", home=home)
        render_fatal_fallback(summary, log_path=log_path, home=home, emit=emit)
        return 0


def main() -> None:
    raise SystemExit(run_plugin())


if __name__ == "__main__":
    main()
