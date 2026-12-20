"""Pure token cost estimation and 24h-cached USD->CNY FX conversion."""

from __future__ import annotations

import json
import math
import os
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

from ..formatting import (
    COLOR_ACCENT_GREEN,
    COLOR_CRITICAL_RED,
    COLOR_WARN_ORANGE,
)
from ..security import atomic_write_json

# ---------------------------------------------------------------------------
# User-adjustable thresholds & pricing table (USD per 1,000,000 tokens)
# ---------------------------------------------------------------------------

# Daily CNY spending thresholds for dropdown headline color:
#   < COST_WARN_CNY  -> green
#   <= COST_HIGH_CNY -> orange
#   > COST_HIGH_CNY  -> red
COST_WARN_CNY: float = 30.0
COST_HIGH_CNY: float = 100.0

DEFAULT_USD_TO_CNY: float = 7.25
FX_CACHE_TTL_SEC: int = 24 * 3600
FX_TIMEOUT_SEC: float = 1.8
FX_API_URLS: Tuple[str, ...] = (
    "https://open.er-api.com/v6/latest/USD",
    "https://api.frankfurter.app/latest?from=USD&to=CNY",
)

# Unit: USD per 1M tokens.
# Note: `input` in storage.py is strictly uncached input (cache_read/cache_write excluded),
# and `output` already includes reasoning/thought tokens.
MODEL_PRICING: Dict[str, Dict[str, float]] = {
    "gemini-2.5-pro": {"input": 1.25, "output": 10.00, "cache_read": 0.31, "cache_write": 1.25},
    "gemini-2.5-flash": {"input": 0.30, "output": 2.50, "cache_read": 0.075, "cache_write": 0.30},
    "claude-sonnet-4": {"input": 3.00, "output": 15.00, "cache_read": 0.30, "cache_write": 3.75},
    "claude-opus-4": {"input": 15.00, "output": 75.00, "cache_read": 1.50, "cache_write": 18.75},
    "gpt-5": {"input": 1.25, "output": 10.00, "cache_read": 0.125, "cache_write": 1.25},
    "gpt-5.2-codex": {"input": 1.75, "output": 14.00, "cache_read": 0.175, "cache_write": 1.75},
    "codex-mini": {"input": 1.50, "output": 6.00, "cache_read": 0.375, "cache_write": 1.50},
    "o3": {"input": 2.00, "output": 8.00, "cache_read": 0.50, "cache_write": 2.00},
    "default": {"input": 2.00, "output": 10.00, "cache_read": 0.25, "cache_write": 2.50},
}

# Source-level proxy model used when historical logs are aggregated by source rather than model.
SOURCE_DEFAULT_MODEL: Dict[str, str] = {
    "antigravity": "claude-sonnet-4",
    "codex": "gpt-5.2-codex",
    "gemini_cli": "gemini-2.5-pro",
    "legacy": "default",
}

_ONE_MILLION = 1_000_000.0


@dataclass(frozen=True)
class FxRate:
    rate: float
    source: str  # "live" | "cache" | "cache_stale" | "default"
    updated_at: Optional[str] = None

    def label(self) -> str:
        mapping = {
            "live": "实时",
            "cache": "缓存",
            "cache_stale": "缓存·离线",
            "default": "内置默认",
        }
        return mapping.get(self.source, "内置默认")


@dataclass(frozen=True)
class CostBreakdown:
    input_usd: float
    output_usd: float
    cache_read_usd: float
    cache_write_usd: float
    unclassified_usd: float
    total_usd: float
    is_estimated: bool
    model_key: str


def _safe_nonneg_int(val: Any) -> int:
    if isinstance(val, bool) or val is None:
        return 0
    if isinstance(val, float):
        if not math.isfinite(val):
            return 0
        return max(0, int(val))
    try:
        return max(0, int(val))
    except (TypeError, ValueError):
        return 0


def _safe_nonneg_float(val: Any) -> float:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(num) or num < 0.0:
        return 0.0
    return num


def _is_valid_fx_rate(val: Any) -> Optional[float]:
    try:
        rate = float(val)
    except (TypeError, ValueError):
        return None
    if math.isfinite(rate) and 0.1 < rate < 100.0:
        return rate
    return None


def resolve_model_pricing(
    model: Optional[str] = None,
    source: Optional[str] = None,
) -> Tuple[str, Dict[str, float], bool]:
    """Return (resolved_model_key, pricing_dict, is_estimated)."""
    if model and isinstance(model, str):
        norm = model.strip().lower()
        if norm in MODEL_PRICING and norm != "default":
            return norm, MODEL_PRICING[norm], False
        candidates = [k for k in MODEL_PRICING if k != "default" and (norm.startswith(k) or k in norm)]
        if candidates:
            best = max(candidates, key=len)
            return best, MODEL_PRICING[best], False
        return "default", MODEL_PRICING["default"], True

    if source and isinstance(source, str):
        mapped = SOURCE_DEFAULT_MODEL.get(source.strip().lower())
        if mapped and mapped in MODEL_PRICING:
            return mapped, MODEL_PRICING[mapped], True

    return "default", MODEL_PRICING["default"], True


def calculate_bucket_cost(
    bucket: Optional[Mapping[str, Any]],
    model: Optional[str] = None,
    source: Optional[str] = None,
) -> CostBreakdown:
    """Compute USD cost breakdown for a single non-overlapping token bucket."""
    model_key, pricing, is_estimated = resolve_model_pricing(model=model, source=source)
    if not isinstance(bucket, Mapping):
        return CostBreakdown(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, False, model_key)

    inp = _safe_nonneg_int(bucket.get("input"))
    out = _safe_nonneg_int(bucket.get("output"))
    cache_read = _safe_nonneg_int(bucket.get("cache_read"))
    cache_write = _safe_nonneg_int(bucket.get("cache_write"))
    total_tok = _safe_nonneg_int(bucket.get("total"))

    comp_sum = inp + out + cache_read + cache_write
    unclassified = max(0, total_tok - comp_sum)

    if comp_sum == 0 and unclassified == 0:
        return CostBreakdown(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, False, model_key)

    in_usd = (inp / _ONE_MILLION) * pricing["input"]
    out_usd = (out / _ONE_MILLION) * pricing["output"]
    cr_usd = (cache_read / _ONE_MILLION) * pricing["cache_read"]
    cw_usd = (cache_write / _ONE_MILLION) * pricing["cache_write"]
    unc_usd = (unclassified / _ONE_MILLION) * pricing["input"]

    estimated = is_estimated or (unclassified > 0)
    total_usd = in_usd + out_usd + cr_usd + cw_usd + unc_usd

    return CostBreakdown(
        input_usd=in_usd,
        output_usd=out_usd,
        cache_read_usd=cr_usd,
        cache_write_usd=cw_usd,
        unclassified_usd=unc_usd,
        total_usd=total_usd,
        is_estimated=estimated,
        model_key=model_key,
    )


def calculate_sources_cost(
    bucket: Optional[Mapping[str, Any]],
    sources: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> Tuple[CostBreakdown, Dict[str, CostBreakdown]]:
    """Compute aggregate and per-source USD cost breakdowns."""
    if not isinstance(sources, Mapping) or not sources:
        return calculate_bucket_cost(bucket), {}

    per_source: Dict[str, CostBreakdown] = {}
    in_usd = out_usd = cr_usd = cw_usd = unc_usd = 0.0
    any_estimated = False
    has_tokens = False

    for src_name, src_bucket in sources.items():
        if not isinstance(src_bucket, Mapping):
            continue
        cb = calculate_bucket_cost(src_bucket, source=str(src_name))
        per_source[str(src_name)] = cb
        in_usd += cb.input_usd
        out_usd += cb.output_usd
        cr_usd += cb.cache_read_usd
        cw_usd += cb.cache_write_usd
        unc_usd += cb.unclassified_usd
        if cb.total_usd > 0.0:
            has_tokens = True
            any_estimated = any_estimated or cb.is_estimated

    if not has_tokens:
        return calculate_bucket_cost(bucket), per_source

    total_usd = in_usd + out_usd + cr_usd + cw_usd + unc_usd
    agg = CostBreakdown(
        input_usd=in_usd,
        output_usd=out_usd,
        cache_read_usd=cr_usd,
        cache_write_usd=cw_usd,
        unclassified_usd=unc_usd,
        total_usd=total_usd,
        is_estimated=any_estimated,
        model_key="multi" if len(per_source) > 1 else next(iter(per_source.values())).model_key,
    )
    return agg, per_source


def usd_to_cny(usd: float, rate: float) -> float:
    safe_usd = _safe_nonneg_float(usd)
    safe_rate = _is_valid_fx_rate(rate)
    if safe_rate is None:
        safe_rate = DEFAULT_USD_TO_CNY
    return safe_usd * safe_rate


def format_usd(amount: float) -> str:
    return f"${_safe_nonneg_float(amount):.2f}"


def format_cny(amount: float) -> str:
    val = _safe_nonneg_float(amount)
    if val == 0.0:
        return "¥0.00"
    if val < 0.995:
        return f"≈¥{val:.2f}"
    return f"≈¥{int(math.floor(val + 0.5)):,}"


def cost_tier_color(cny_amount: float) -> str:
    val = _safe_nonneg_float(cny_amount)
    if val < COST_WARN_CNY:
        return COLOR_ACCENT_GREEN
    if val <= COST_HIGH_CNY:
        return COLOR_WARN_ORANGE
    return COLOR_CRITICAL_RED


def _fetch_live_usd_cny_rate(timeout_sec: float) -> Optional[float]:
    deadline = time.monotonic() + max(0.3, min(2.0, float(timeout_sec)))
    for url in FX_API_URLS:
        remaining = deadline - time.monotonic()
        if remaining <= 0.05:
            break
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "swiftbar-ai-quota/1.2", "Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=remaining) as resp:
                raw = resp.read(32768)
            data = json.loads(raw.decode("utf-8", errors="replace"))
            rates = data.get("rates") if isinstance(data, dict) else None
            if isinstance(rates, dict):
                parsed = _is_valid_fx_rate(rates.get("CNY"))
                if parsed is not None:
                    return parsed
        except Exception:
            continue
    return None


def _load_fx_cache(cache_path: str) -> Optional[Tuple[float, float, Optional[str]]]:
    if not cache_path or not os.path.isfile(cache_path):
        return None
    try:
        with open(cache_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            return None
        rate = _is_valid_fx_rate(data.get("rate"))
        fetched_at = float(data.get("fetched_at", -1.0))
        if rate is None or not math.isfinite(fetched_at) or fetched_at <= 0.0:
            return None
        updated_at = data.get("updated_at")
        return rate, fetched_at, str(updated_at) if isinstance(updated_at, str) else None
    except Exception:
        return None


def get_usd_cny_rate(
    cache_path: str,
    now_ts: Optional[float] = None,
    timeout_sec: float = FX_TIMEOUT_SEC,
    ttl_sec: int = FX_CACHE_TTL_SEC,
    fetcher: Optional[Callable[[float], Optional[float]]] = None,
) -> FxRate:
    """
    Resolve USD->CNY exchange rate with 24h local file cache and guaranteed offline fallback.
    Never raises or blocks past `timeout_sec`.
    """
    now = time.time() if now_ts is None else float(now_ts)
    cached = _load_fx_cache(cache_path)
    if cached is not None:
        cached_rate, fetched_at, updated_at = cached
        age = now - fetched_at
        if 0.0 <= age < float(ttl_sec):
            return FxRate(rate=cached_rate, source="cache", updated_at=updated_at)

    fetch_fn = _fetch_live_usd_cny_rate if fetcher is None else fetcher
    live_rate: Optional[float] = None
    try:
        live_rate = _is_valid_fx_rate(fetch_fn(timeout_sec))
    except Exception:
        live_rate = None

    if live_rate is not None:
        updated_str = datetime.fromtimestamp(now).astimezone().strftime("%Y-%m-%d %H:%M")
        try:
            atomic_write_json(
                cache_path,
                {
                    "base": "USD",
                    "target": "CNY",
                    "rate": round(live_rate, 6),
                    "fetched_at": now,
                    "updated_at": updated_str,
                },
                mode=0o600,
            )
        except Exception:
            pass
        return FxRate(rate=live_rate, source="live", updated_at=updated_str)

    if cached is not None:
        cached_rate, _, updated_at = cached
        return FxRate(rate=cached_rate, source="cache_stale", updated_at=updated_at)

    return FxRate(rate=DEFAULT_USD_TO_CNY, source="default", updated_at=None)
