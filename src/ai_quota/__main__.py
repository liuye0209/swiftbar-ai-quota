"""Main entrypoint with concurrent fetching, hard time budget, and global fallback."""

from __future__ import annotations

import concurrent.futures
import os
import sys
import traceback
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence

from .analytics.cost import DEFAULT_USD_TO_CNY, FX_TIMEOUT_SEC, FxRate, get_usd_cny_rate
from .analytics.pace import attach_pace_reports
from .config import Config, load_config
from .notifier import evaluate_and_dispatch_notifications
from .providers import (
    ERROR_NONE,
    ERROR_TRANSIENT,
    ERROR_UNAVAILABLE,
    FetchResult,
    fetch_antigravity_quota,
    fetch_antigravity_result,
    fetch_codex_quota,
    fetch_codex_result,
    fetch_gemini_oauth_quota,
    fetch_gemini_oauth_result,
)
from .providers.base import classify_exception, make_error_result
from .renderer import render_dashboard, render_fatal_fallback
from .security import append_error_log, sanitize_error_for_ui
from .storage import (
    empty_bucket,
    load_state_v3,
    reconcile_provider_results,
    save_state_v3,
    sync_and_aggregate_token_stats,
    update_muted_until,
)

_ORIG_FETCH_ANTIGRAVITY = fetch_antigravity_quota
_ORIG_FETCH_GEMINI = fetch_gemini_oauth_quota
_ORIG_FETCH_CODEX = fetch_codex_quota


def _invoke_provider(
    name: str,
    cfg: Config,
    now_utc: datetime,
    legacy_fn: Callable[[Config, datetime], Optional[Dict[str, Any]]],
    orig_legacy_fn: Callable[[Config, datetime], Optional[Dict[str, Any]]],
    result_fn: Callable[[Config, datetime], FetchResult],
) -> FetchResult:
    """Call structured FetchResult fetcher, while honoring mocks patched onto legacy symbols."""
    if legacy_fn is not orig_legacy_fn:
        raw = legacy_fn(cfg, now_utc)
        if raw is None:
            return FetchResult(name, None, ERROR_UNAVAILABLE, "")
        if isinstance(raw, FetchResult):
            return raw
        if isinstance(raw, dict) and raw.get("status") == "error":
            return make_error_result(name, ERROR_TRANSIENT, str(raw.get("error") or "采集失败"), home=cfg.home)
        return FetchResult(name, raw, ERROR_NONE, "")
    return result_fn(cfg, now_utc)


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
        "month_day_sources": {},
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
        fx_rate = FxRate(rate=DEFAULT_USD_TO_CNY, source="default", updated_at=None)
        fx_cache_path = os.path.join(active_cfg.data_dir, "fx_rate_cache.json")
        state = load_state_v3(active_cfg)
        provider_results: Dict[str, FetchResult] = {
            "antigravity": FetchResult("antigravity", None, ERROR_UNAVAILABLE, ""),
            "gemini_cli": FetchResult("gemini_cli", None, ERROR_UNAVAILABLE, ""),
            "codex": FetchResult("codex", None, ERROR_UNAVAILABLE, ""),
        }

        executor = concurrent.futures.ThreadPoolExecutor(max_workers=5, thread_name_prefix="aiq")
        try:
            fut_map = {
                "tokens": executor.submit(sync_and_aggregate_token_stats, active_cfg, now_local),
                "fx": executor.submit(
                    get_usd_cny_rate,
                    fx_cache_path,
                    timeout_sec=min(FX_TIMEOUT_SEC, active_cfg.timeout_sec),
                ),
                "antigravity": executor.submit(
                    _invoke_provider,
                    "antigravity",
                    active_cfg,
                    now_utc,
                    fetch_antigravity_quota,
                    _ORIG_FETCH_ANTIGRAVITY,
                    fetch_antigravity_result,
                ),
                "gemini_cli": executor.submit(
                    _invoke_provider,
                    "gemini_cli",
                    active_cfg,
                    now_utc,
                    fetch_gemini_oauth_quota,
                    _ORIG_FETCH_GEMINI,
                    lambda c, n: fetch_gemini_oauth_result(
                        c, n, state_entry=state["providers"]["gemini_cli"]
                    ),
                ),
                "codex": executor.submit(
                    _invoke_provider,
                    "codex",
                    active_cfg,
                    now_utc,
                    fetch_codex_quota,
                    _ORIG_FETCH_CODEX,
                    fetch_codex_result,
                ),
            }
            done, not_done = concurrent.futures.wait(
                list(fut_map.values()),
                timeout=active_cfg.total_budget_sec,
            )

            for name, fut in fut_map.items():
                if fut not in done:
                    if name == "fx":
                        continue
                    warnings.append(f"{name} 拉取超时 (>{active_cfg.total_budget_sec:.0f}s)")
                    if name in provider_results:
                        provider_results[name] = make_error_result(
                            name, ERROR_TRANSIENT, "请求超时", home=active_cfg.home
                        )
                    continue
                try:
                    res = fut.result()
                except Exception as exc:
                    if name == "fx":
                        continue
                    kind, err_txt = classify_exception(exc, home=active_cfg.home)
                    append_error_log(active_cfg.log_path, f"{name} worker failed: {err_txt}", home=active_cfg.home)
                    if name == "tokens":
                        warnings.append(f"Token 统计读取异常: {err_txt}")
                    elif name in provider_results:
                        provider_results[name] = make_error_result(name, kind, err_txt, home=active_cfg.home)
                    continue

                if name == "tokens" and isinstance(res, dict):
                    token_stats = res
                elif name == "fx" and isinstance(res, FxRate):
                    fx_rate = res
                elif name in provider_results and isinstance(res, FetchResult):
                    provider_results[name] = res

            if not_done:
                append_error_log(
                    active_cfg.log_path,
                    f"total_budget_sec={active_cfg.total_budget_sec} exceeded with {len(not_done)} pending workers",
                    home=active_cfg.home,
                )
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

        views, state = reconcile_provider_results(
            active_cfg, provider_results, now_utc, state=state, persist=False
        )
        pace_reports = attach_pace_reports(
            views,
            state,
            now_utc,
            lookback_sec=active_cfg.pace.lookback_sec,
            min_window_sec=active_cfg.pace.min_window_sec,
            min_delta_pct=active_cfg.pace.min_delta_pct,
        )
        evaluate_and_dispatch_notifications(
            cfg=active_cfg,
            views=views,
            pace_reports=pace_reports,
            state=state,
            now_utc=now_utc,
            now_local=now_local,
        )
        try:
            state = save_state_v3(active_cfg, state, now_utc=now_utc, preserve_disk_mute=True)
        except Exception:
            pass
        ag = views.get("antigravity")
        gemini_cli = views.get("gemini_cli")
        codex = views.get("codex")

        render_dashboard(
            cfg=active_cfg,
            now_local=now_local,
            token_stats=token_stats,
            ag=ag,
            gemini_cli=gemini_cli,
            codex=codex,
            warnings=warnings,
            muted_until=state.get("muted_until"),
            fx_rate=fx_rate,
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


def run_cli(
    argv: Optional[Sequence[str]] = None,
    cfg: Optional[Config] = None,
    now_utc: Optional[datetime] = None,
    emit: Callable[[str], None] = print,
) -> int:
    """Handle lightweight CLI actions (--mute, --unmute) or execute normal SwiftBar plugin run."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args:
        cmd = args[0].strip()
        if cmd == "--mute":
            active_cfg = cfg if cfg is not None else load_config()
            seconds = 3600
            if len(args) >= 2:
                try:
                    seconds = max(60, min(86400 * 7, int(args[1])))
                except ValueError:
                    seconds = 3600
            now_dt = now_utc if now_utc is not None else datetime.now(timezone.utc)
            until_iso = (now_dt + timedelta(seconds=seconds)).astimezone(timezone.utc).isoformat(timespec="seconds")
            update_muted_until(active_cfg, until_iso, now_dt)
            return 0
        if cmd == "--unmute":
            active_cfg = cfg if cfg is not None else load_config()
            now_dt = now_utc if now_utc is not None else datetime.now(timezone.utc)
            update_muted_until(active_cfg, None, now_dt)
            return 0
    return run_plugin(cfg=cfg, emit=emit)


def main() -> None:
    raise SystemExit(run_cli())


if __name__ == "__main__":
    main()
