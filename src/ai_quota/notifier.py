"""macOS tiered quota notifications with hysteresis state machine, quiet hours, cooldown, and safe dispatch."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from datetime import datetime
from typing import Any, Callable, Dict, Optional, Tuple

from .analytics.pace import PaceReport, format_duration_compact
from .config import Config
from .formatting import parse_iso_utc
from .security import append_error_log, redact_sensitive_text
from .storage import extract_pool_observations

LEVEL_RANK: Dict[str, int] = {
    "normal": 0,
    "warning": 1,
    "critical": 2,
    "exhausted": 3,
}

_APPLESCRIPT_NOTIFY = "\n".join(
    (
        "on run argv",
        "  set msg to item 1 of argv",
        "  set ttl to item 2 of argv",
        "  set subttl to item 3 of argv",
        "  display notification msg with title ttl subtitle subttl",
        "end run",
    )
)

_TERMINAL_NOTIFIER_CANDIDATES = (
    "/opt/homebrew/bin/terminal-notifier",
    "/usr/local/bin/terminal-notifier",
)

_HHMM_RE = re.compile(r"^(\d{1,2}):(\d{2})$")


def _parse_hhmm_minutes(raw: str) -> Optional[int]:
    m = _HHMM_RE.match(str(raw or "").strip())
    if not m:
        return None
    hour, minute = int(m.group(1)), int(m.group(2))
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return hour * 60 + minute
    return None


def is_in_quiet_hours(now_local: datetime, quiet_hours: Optional[Tuple[str, str]]) -> bool:
    """Return True if now_local falls inside quiet_hours (supports both same-day and cross-midnight ranges)."""
    if not quiet_hours or len(quiet_hours) != 2:
        return False
    start_min = _parse_hhmm_minutes(quiet_hours[0])
    end_min = _parse_hhmm_minutes(quiet_hours[1])
    if start_min is None or end_min is None or start_min == end_min:
        return False
    cur_min = now_local.hour * 60 + now_local.minute
    if start_min < end_min:
        return start_min <= cur_min < end_min
    return cur_min >= start_min or cur_min < end_min


def is_muted(muted_until_iso: Optional[str], now_utc: datetime) -> bool:
    if not muted_until_iso:
        return False
    dt = parse_iso_utc(muted_until_iso)
    if dt is None:
        return False
    return now_utc < dt


def find_terminal_notifier() -> Optional[str]:
    """Locate terminal-notifier on PATH or standard Homebrew/local macOS paths."""
    found = shutil.which("terminal-notifier")
    if found:
        return found
    for cand in _TERMINAL_NOTIFIER_CANDIDATES:
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def dispatch_macos_notification(
    title: str,
    subtitle: str,
    message: str,
    group: str,
    timeout_sec: int = 3,
    log_path: Optional[str] = None,
    home: Optional[str] = None,
    debug_mode: bool = False,
) -> None:
    """Send a macOS notification safely (never interpolating AppleScript strings, silent on failure)."""
    clean_title = redact_sensitive_text(title, home=home, max_len=120)
    clean_sub = redact_sensitive_text(subtitle, home=home, max_len=120)
    clean_msg = redact_sensitive_text(message, home=home, max_len=240)
    clean_group = re.sub(r"[^A-Za-z0-9._\-]", "_", str(group or "ai-quota"))[:80]

    tn_bin = find_terminal_notifier()
    if tn_bin:
        cmd = [
            tn_bin,
            "-title",
            clean_title,
            "-subtitle",
            clean_sub,
            "-message",
            clean_msg,
            "-group",
            clean_group,
        ]
    else:
        cmd = [
            "/usr/bin/osascript",
            "-e",
            _APPLESCRIPT_NOTIFY,
            "--",
            clean_msg,
            clean_title,
            clean_sub,
        ]

    try:
        subprocess.run(
            cmd,
            timeout=timeout_sec,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception as exc:
        if debug_mode and log_path:
            append_error_log(
                log_path,
                f"notification dispatch failed: {type(exc).__name__}",
                home=home,
            )


def _compute_next_level(
    prev_level: str,
    used_pct: float,
    new_window: bool,
    eta_critical: bool,
    warn_pct: float,
    critical_pct: float,
    hysteresis_pct: float,
) -> str:
    warn_exit = max(0.0, warn_pct - hysteresis_pct)
    crit_exit = max(0.0, critical_pct - hysteresis_pct)

    if used_pct >= 100.0:
        return "exhausted"
    if used_pct >= critical_pct or eta_critical:
        return "critical"

    if new_window:
        return "warning" if used_pct >= warn_pct else "normal"

    if prev_level == "exhausted":
        if used_pct <= warn_exit:
            return "normal"
        if used_pct <= crit_exit:
            return "warning"
        return "critical"

    if prev_level == "critical":
        if used_pct > crit_exit:
            return "critical"
        if used_pct > warn_exit:
            return "warning"
        return "normal"

    if prev_level == "warning":
        if used_pct > warn_exit:
            return "warning"
        return "normal"

    return "warning" if used_pct >= warn_pct else "normal"


def evaluate_and_dispatch_notifications(
    cfg: Config,
    views: Dict[str, Optional[Dict[str, Any]]],
    pace_reports: Dict[Tuple[str, str], PaceReport],
    state: Dict[str, Any],
    now_utc: datetime,
    now_local: datetime,
    dispatch_fn: Optional[Callable[[str, str, str, str], None]] = None,
) -> bool:
    """
    Advance per-pool hysteresis notification state machines for fresh ('ok') providers only,
    and dispatch upward transitions or recovery events subject to mute, quiet hours, and cooldown.

    Returns True if state was mutated.
    """
    ncfg = cfg.notifications
    now_ts = int(now_utc.timestamp())
    providers_state = state.setdefault("providers", {})
    suppressed_globally = (
        (not ncfg.enabled)
        or is_muted(state.get("muted_until"), now_utc)
        or is_in_quiet_hours(now_local, ncfg.quiet_hours)
    )

    def _emit(title: str, subtitle: str, message: str, group: str) -> None:
        if dispatch_fn is not None:
            dispatch_fn(title, subtitle, message, group)
        else:
            dispatch_macos_notification(
                title=title,
                subtitle=subtitle,
                message=message,
                group=group,
                timeout_sec=3,
                log_path=cfg.log_path,
                home=cfg.home,
                debug_mode=cfg.debug_mode,
            )

    mutated = False
    for pname, view in views.items():
        # Constraint #3: ONLY 'ok' fresh results may drive the notification state machine
        if not isinstance(view, dict) or view.get("state") != "ok":
            continue
        if pname == "codex" and view.get("status") != "ok":
            continue

        pstate = providers_state.setdefault(pname, {})
        notify_map = pstate.setdefault("notify_state", {})

        for ob in extract_pool_observations(pname, view):
            pool_id = ob["pool_id"]
            display_name = ob["display_name"]
            used_pct = float(ob["used_pct"])
            rdt = ob.get("reset_dt")
            current_reset_at = int(rdt.timestamp()) if isinstance(rdt, datetime) else None
            pace = pace_reports.get((pname, pool_id))

            entry = notify_map.get(pool_id)
            if not isinstance(entry, dict):
                entry = {
                    "level": "normal",
                    "was_exhausted": False,
                    "last_reset_at": current_reset_at,
                    "last_notified_at": None,
                }
                notify_map[pool_id] = entry
                mutated = True

            prev_level = str(entry.get("level") or "normal")
            if prev_level not in LEVEL_RANK:
                prev_level = "normal"
            was_exhausted = bool(entry.get("was_exhausted"))
            prev_reset_at = entry.get("last_reset_at")
            last_notified_at = entry.get("last_notified_at")

            new_window = False
            if prev_reset_at is not None and current_reset_at is not None:
                if abs(int(current_reset_at) - int(prev_reset_at)) > 60:
                    new_window = True
            elif prev_reset_at is not None and current_reset_at is None and used_pct <= 10.0:
                new_window = True

            eta_critical = bool(
                pace is not None
                and pace.status == "at_risk"
                and pace.eta_to_limit_sec is not None
                and pace.eta_to_limit_sec <= ncfg.critical_eta_sec
            )

            # Check recovery before/with level transition
            recovered_event = False
            if was_exhausted and (new_window or used_pct <= 10.0):
                recovered_event = True
                was_exhausted = False
                prev_level_for_rank = "normal"
            else:
                prev_level_for_rank = prev_level

            new_level = _compute_next_level(
                prev_level=prev_level_for_rank,
                used_pct=used_pct,
                new_window=new_window,
                eta_critical=eta_critical,
                warn_pct=ncfg.warn_pct,
                critical_pct=ncfg.critical_pct,
                hysteresis_pct=ncfg.hysteresis_pct,
            )

            # Always record was_exhausted even during quiet hours / mute (Constraint #4)
            if new_level == "exhausted":
                was_exhausted = True

            upward = LEVEL_RANK[new_level] > LEVEL_RANK[prev_level_for_rank]

            # Persist updated state fields regardless of dispatch suppression
            if (
                entry.get("level") != new_level
                or bool(entry.get("was_exhausted")) != was_exhausted
                or entry.get("last_reset_at") != current_reset_at
            ):
                entry["level"] = new_level
                entry["was_exhausted"] = was_exhausted
                entry["last_reset_at"] = current_reset_at
                mutated = True

            if not (recovered_event or upward):
                continue

            if suppressed_globally:
                continue

            if last_notified_at is not None and (now_ts - int(last_notified_at)) < ncfg.cooldown_sec:
                continue

            group_id = f"swiftbar-ai-quota-{pname}-{pool_id}"
            rem_pct = max(0.0, 100.0 - used_pct)

            if recovered_event and new_level == "normal":
                title = "AI Quota · 额度已恢复"
                subtitle = display_name
                message = f"新周期已启动，额度已恢复（当前剩余 {rem_pct:.0f}%）"
            elif new_level == "exhausted":
                title = "AI Quota · 额度已耗尽"
                subtitle = display_name
                message = f"已使用 {used_pct:.0f}%（剩余 0%），请等待窗口重置"
            elif new_level == "critical":
                title = "AI Quota · 额度危急"
                subtitle = display_name
                if eta_critical and pace is not None and pace.eta_to_limit_sec is not None:
                    message = (
                        f"已使用 {used_pct:.0f}%（剩余 {rem_pct:.0f}%），"
                        f"按当前速率预计 {format_duration_compact(pace.eta_to_limit_sec)} 触顶"
                    )
                else:
                    message = f"已使用 {used_pct:.0f}%（剩余 {rem_pct:.0f}%），即将触顶"
            else:
                title = "AI Quota · 额度预警"
                subtitle = display_name
                message = f"已使用 {used_pct:.0f}%（剩余 {rem_pct:.0f}%）"

            _emit(title, subtitle, message, group_id)
            entry["last_notified_at"] = now_ts
            mutated = True

    return mutated
