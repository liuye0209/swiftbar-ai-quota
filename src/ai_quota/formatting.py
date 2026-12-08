"""Time, number, color, and SwiftBar display formatting helpers (Python 3.9+)."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple


# Typography (verified via macOS AppKit NSFont resolution)
FONT_MONO = "font=Menlo size=12"
FONT_MONO_SM = "font=Menlo size=11"
FONT_HEADER = "font=PingFangSC-Medium size=13"
FONT_SUBHEADER = "font=PingFangSC-Medium size=12"
FONT_UI = "font=PingFangSC-Regular size=12"

# Dual-mode macOS Light/Dark colors (SwiftBar syntax: #LightHex,#DarkHex)
COLOR_PRIMARY = "#1D1D1F,#F5F5F7"
COLOR_MUTED = "#6E6E73,#98989D"
COLOR_ACCENT_BLUE = "#007AFF,#64D2FF"
COLOR_ACCENT_PURPLE = "#5856D6,#BF5AF2"
COLOR_ACCENT_GREEN = "#1E8E3E,#30D158"
COLOR_WARN_YELLOW = "#9A5B00,#FFD60A"
COLOR_WARN_ORANGE = "#D95300,#FF9F0A"
COLOR_CRITICAL_RED = "#D70015,#FF453A"

TOKEN_FIELDS = ("total", "input", "output", "cache_read", "cache_write", "reasoning", "requests")


def parse_iso_utc(raw: Optional[str]) -> Optional[datetime]:
    """Parse RFC3339 / ISO-8601 UTC timestamps safely on Python 3.9+."""
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    s = re.sub(r"(\.\d{6})\d+", r"\1", s)
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def format_countdown(reset_dt: Optional[datetime], now: datetime) -> str:
    if reset_dt is None or reset_dt.timestamp() <= 0:
        return "满额 · 无需重置"
    diff_sec = int((reset_dt - now).total_seconds())
    if diff_sec <= 0:
        return "已刷新"

    mins_total = (diff_sec + 59) // 60
    days, rem_mins = divmod(mins_total, 1440)
    hours, mins = divmod(rem_mins, 60)

    if days > 0:
        dur = f"{days}d {hours}h"
    elif hours > 0:
        dur = f"{hours}h {mins}m"
    else:
        dur = f"{mins}m"

    local_dt = reset_dt.astimezone()
    now_local = now.astimezone()
    if local_dt.date() == now_local.date():
        ts_str = local_dt.strftime("%H:%M")
    else:
        ts_str = local_dt.strftime("%m/%d %H:%M")
    return f"{dur} ({ts_str})"


def format_tokens_short(n: int) -> str:
    """Format large token integers into friendly strings (e.g. 12.5K, 1.25M)."""
    n = max(0, int(n))
    if n < 1_000:
        return str(n)
    if n < 999_950:
        val = n / 1_000.0
        txt = f"{val:.2f}" if val < 10.0 else f"{val:.1f}"
        return txt.rstrip("0").rstrip(".") + "K"
    if n < 999_950_000:
        val = n / 1_000_000.0
        txt = f"{val:.2f}" if val < 100.0 else f"{val:.1f}"
        return txt.rstrip("0").rstrip(".") + "M"
    val = n / 1_000_000_000.0
    txt = f"{val:.2f}" if val < 100.0 else f"{val:.1f}"
    return txt.rstrip("0").rstrip(".") + "B"


def progress_bar(pct: Optional[float], width: int = 10) -> str:
    """Render sleek parallelogram progress bar (▰▰▰▰▱▱▱▱)."""
    if pct is None:
        return "▱" * width
    clamped = max(0.0, min(100.0, float(pct)))
    if clamped <= 0.0:
        filled = 0
    elif clamped >= 100.0:
        filled = width
    else:
        filled = int(round((clamped / 100.0) * width))
        filled = max(1, min(width - 1, filled))
    return "▰" * filled + "▱" * (width - filled)


def status_dot(pct: Optional[float]) -> str:
    if pct is None:
        return "⚪"
    if pct <= 0:
        return "🔴"
    if pct < 20:
        return "🟠"
    if pct < 50:
        return "🟡"
    return "🟢"


def status_badge(pct: Optional[float]) -> str:
    if pct is None:
        return "⚪ 状态未知"
    if pct <= 0:
        return "🔴 额度耗尽"
    if pct < 20:
        return "🟠 额度紧张"
    if pct < 50:
        return "🟡 额度偏低"
    return "🟢 额度正常"


def quota_text_color(pct: Optional[float]) -> str:
    if pct is None:
        return COLOR_MUTED
    if pct <= 0:
        return COLOR_CRITICAL_RED
    if pct < 20:
        return COLOR_WARN_ORANGE
    if pct < 50:
        return COLOR_WARN_YELLOW
    return COLOR_PRIMARY


def title_text_color(pct: Optional[float]) -> str:
    if pct is None:
        return COLOR_MUTED
    if pct <= 0:
        return COLOR_CRITICAL_RED
    if pct < 20:
        return COLOR_WARN_ORANGE
    return COLOR_PRIMARY


def resolve_remaining_fraction(obj: Optional[Dict[str, Any]], reset_raw: Optional[str]) -> Optional[float]:
    if not isinstance(obj, dict):
        return None
    raw = obj.get("remainingFraction")
    if raw is None:
        raw = obj.get("remaining_fraction")
    if raw is not None:
        try:
            val = float(raw)
            return max(0.0, min(1.0, val))
        except (TypeError, ValueError):
            return None
    rem_amt = obj.get("remainingAmount")
    if rem_amt is None:
        rem_amt = obj.get("remaining_amount")
    if rem_amt is not None:
        try:
            if float(rem_amt) <= 0:
                return 0.0
        except (TypeError, ValueError):
            pass
    dt = parse_iso_utc(reset_raw)
    if dt is None or dt.timestamp() <= 0:
        return 1.0
    return 0.0


def safe_str(text: Any) -> str:
    """Escape pipe characters and newlines so SwiftBar never misparses attributes."""
    return str(text).replace("|", "│").replace("\r", " ").replace("\n", " ")


def safe_tooltip(text: str) -> str:
    """Sanitize tooltip text for SwiftBar quoted attribute."""
    return (
        str(text)
        .replace("|", "│")
        .replace('"', "'")
        .replace("\r", " ")
        .replace("\n", " ")
        .strip()
    )


def pick_group_headline_pct(group: Dict[str, Any]) -> Optional[float]:
    """Return the binding bottleneck remaining percentage across all windows in a quota pool."""
    pcts = [
        float(b["pct"])
        for b in group.get("buckets") or []
        if b.get("pct") is not None
    ]
    if not pcts:
        return None
    return min(pcts)


def group_icon_and_short(name: str) -> Tuple[str, str]:
    clean = str(name or "Unknown").strip() or "Unknown"
    stripped = re.sub(r"\s+models$", "", clean, flags=re.IGNORECASE).strip() or clean
    low = stripped.lower()
    has_claude = "claude" in low
    has_gpt = "gpt" in low
    has_gemini = "gemini" in low

    if has_claude and has_gpt:
        return "🤖", "Claude / GPT"
    if has_claude:
        return "🤖", stripped
    if has_gpt:
        return "🤖", stripped
    if has_gemini:
        return "♊", stripped
    return "✨", stripped


def window_label(window: str) -> str:
    """Use uniform compact labels so Menlo columns align cleanly."""
    w = str(window or "unknown").strip().lower()
    if w == "5h":
        return "5h 滚动"
    if w in ("weekly", "7d"):
        return "7d 周额"
    if w in ("daily", "24h", "1d"):
        return "1d 日额"
    if w in ("monthly", "30d"):
        return "30d 月额"
    if re.match(r"^\d+[hd]$", w):
        return f"{w} 窗口"
    return f"{str(window)[:5]:<5}"
