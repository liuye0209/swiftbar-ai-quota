"""Pure-function burn-rate calculation, uniform baseline, and ETA-to-limit prediction."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

PaceStatus = Literal["idle", "sustainable", "at_risk", "exhausted"]


@dataclass(frozen=True)
class QuotaSample:
    ts: float
    used_pct: float
    reset_at: Optional[float] = None
    window_sec: Optional[int] = None


@dataclass(frozen=True)
class PaceReport:
    burn_rate_per_hour: Optional[float]
    eta_to_limit_sec: Optional[float]
    time_to_reset_sec: Optional[float]
    expected_pct: Optional[float]
    pace_delta_pct: Optional[float]
    status: PaceStatus


def format_duration_compact(seconds: Optional[float]) -> str:
    """Format duration in seconds into a compact human-readable label (e.g. 40m, 1h 20m)."""
    if seconds is None:
        return "--"
    sec = max(0, int(round(seconds)))
    if sec < 60:
        return "<1m"
    mins_total = (sec + 30) // 60
    days, rem_mins = divmod(mins_total, 1440)
    hours, mins = divmod(rem_mins, 60)
    if days > 0:
        return f"{days}d {hours}h"
    if hours > 0:
        return f"{hours}h {mins}m" if mins > 0 else f"{hours}h"
    return f"{mins}m"


def _coerce_sample(raw: Any) -> Optional[QuotaSample]:
    if isinstance(raw, QuotaSample):
        return raw
    if not isinstance(raw, dict):
        return None
    try:
        ts = float(raw["ts"])
        used_pct = max(0.0, min(100.0, float(raw["used_pct"])))
    except (KeyError, TypeError, ValueError):
        return None
    reset_raw = raw.get("reset_at")
    reset_at: Optional[float] = None
    if reset_raw is not None:
        try:
            reset_at = float(reset_raw)
        except (TypeError, ValueError):
            reset_at = None
    win_raw = raw.get("window_sec")
    window_sec: Optional[int] = None
    if win_raw is not None:
        try:
            w_int = int(round(float(win_raw)))
            if w_int > 0:
                window_sec = w_int
        except (TypeError, ValueError):
            window_sec = None
    return QuotaSample(ts=ts, used_pct=used_pct, reset_at=reset_at, window_sec=window_sec)


def _slice_continuous_window(
    samples: List[QuotaSample],
    reset_tolerance_sec: int = 60,
) -> List[QuotaSample]:
    """Walk backward from the latest sample, keeping same-window monotonically non-decreasing points."""
    if not samples:
        return []
    current = samples[-1]
    kept: List[QuotaSample] = [current]
    for prev in reversed(samples[:-1]):
        newer = kept[-1]
        if prev.ts > newer.ts:
            break
        if current.reset_at is not None:
            if prev.reset_at is None or abs(prev.reset_at - current.reset_at) > reset_tolerance_sec:
                break
        elif prev.reset_at is not None:
            break
        # Monotonically non-decreasing forward => earlier sample used_pct <= later sample used_pct
        if prev.used_pct > newer.used_pct + 1e-6:
            break
        kept.append(prev)
    kept.reverse()
    return kept


def evaluate_pace(
    samples: Sequence[Any],
    now_ts: Optional[float] = None,
    lookback_sec: int = 1800,
    min_window_sec: int = 300,
    min_delta_pct: float = 1.0,
    reset_tolerance_sec: int = 60,
) -> PaceReport:
    """
    Evaluate quota burn rate, uniform baseline, and ETA-to-limit from historical samples.

    Pure function: no I/O, no side effects.
    """
    coerced: List[QuotaSample] = []
    for item in samples:
        s = _coerce_sample(item)
        if s is not None:
            coerced.append(s)

    if not coerced:
        return PaceReport(
            burn_rate_per_hour=None,
            eta_to_limit_sec=None,
            time_to_reset_sec=None,
            expected_pct=None,
            pace_delta_pct=None,
            status="idle",
        )

    current = coerced[-1]
    ref_now = float(now_ts) if now_ts is not None else current.ts

    time_to_reset_sec: Optional[float] = None
    if current.reset_at is not None:
        time_to_reset_sec = max(0.0, current.reset_at - ref_now)

    expected_pct: Optional[float] = None
    pace_delta_pct: Optional[float] = None
    if current.window_sec is not None and current.window_sec > 0 and current.reset_at is not None:
        elapsed_sec = float(current.window_sec) - (current.reset_at - ref_now)
        ratio = max(0.0, min(1.0, elapsed_sec / float(current.window_sec)))
        expected_pct = round(ratio * 100.0, 2)
        pace_delta_pct = round(current.used_pct - expected_pct, 2)

    window_samples = _slice_continuous_window(coerced, reset_tolerance_sec=reset_tolerance_sec)

    # Pick the earliest valid sample within the recent lookback_sec that meets dt >= min_window_sec
    valid_candidates = [
        s
        for s in window_samples[:-1]
        if min_window_sec <= (current.ts - s.ts) <= lookback_sec
    ]

    burn_rate_per_hour: Optional[float] = None
    eta_to_limit_sec: Optional[float] = None

    if valid_candidates:
        base = valid_candidates[0]
        dt = current.ts - base.ts
        delta_used = current.used_pct - base.used_pct
        if dt >= min_window_sec and delta_used >= min_delta_pct:
            burn_rate_per_hour = round((delta_used / dt) * 3600.0, 2)
            remaining_pct = max(0.0, 100.0 - current.used_pct)
            if remaining_pct <= 0.0:
                eta_to_limit_sec = 0.0
            elif burn_rate_per_hour > 0.0:
                eta_to_limit_sec = round((remaining_pct / burn_rate_per_hour) * 3600.0, 1)

    if current.used_pct >= 100.0:
        return PaceReport(
            burn_rate_per_hour=burn_rate_per_hour,
            eta_to_limit_sec=0.0,
            time_to_reset_sec=time_to_reset_sec,
            expected_pct=expected_pct,
            pace_delta_pct=pace_delta_pct,
            status="exhausted",
        )

    if burn_rate_per_hour is None or eta_to_limit_sec is None:
        return PaceReport(
            burn_rate_per_hour=None,
            eta_to_limit_sec=None,
            time_to_reset_sec=time_to_reset_sec,
            expected_pct=expected_pct,
            pace_delta_pct=pace_delta_pct,
            status="idle",
        )

    if time_to_reset_sec is not None and eta_to_limit_sec <= time_to_reset_sec:
        status: PaceStatus = "at_risk"
    else:
        status = "sustainable"

    return PaceReport(
        burn_rate_per_hour=burn_rate_per_hour,
        eta_to_limit_sec=eta_to_limit_sec,
        time_to_reset_sec=time_to_reset_sec,
        expected_pct=expected_pct,
        pace_delta_pct=pace_delta_pct,
        status=status,
    )


def attach_pace_reports(
    views: Dict[str, Optional[Dict[str, Any]]],
    state: Dict[str, Any],
    now_utc: datetime,
    lookback_sec: int = 1800,
    min_window_sec: int = 300,
    min_delta_pct: float = 1.0,
) -> Dict[Tuple[str, str], PaceReport]:
    """
    Evaluate PaceReport for every fresh ('ok') provider pool, attach to bucket/window dicts
    for rendering, and return a map keyed by (provider, pool_id).
    """
    from ..storage import extract_pool_observations

    reports: Dict[Tuple[str, str], PaceReport] = {}
    now_ts = now_utc.timestamp()
    providers_state = state.get("providers") or {}

    for pname, view in views.items():
        if not isinstance(view, dict) or view.get("state") != "ok":
            continue
        pstate = providers_state.get(pname) or {}
        samples_map = pstate.get("samples") or {}
        for ob in extract_pool_observations(pname, view):
            pool_id = ob["pool_id"]
            raw_samples = samples_map.get(pool_id) or []
            rep = evaluate_pace(
                raw_samples,
                now_ts=now_ts,
                lookback_sec=lookback_sec,
                min_window_sec=min_window_sec,
                min_delta_pct=min_delta_pct,
            )
            reports[(pname, pool_id)] = rep
            target = ob.get("target")
            if isinstance(target, dict):
                target["pace"] = rep
    return reports
