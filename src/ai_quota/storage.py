"""Persistent 0600 token stats (with legacy migration) and sanitized quota snapshot cache."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from .collectors import (
    collect_antigravity_daily_tokens,
    collect_codex_daily_tokens,
    collect_gemini_cli_daily_tokens,
)
from .config import Config
from .formatting import TOKEN_FIELDS, format_countdown, parse_iso_utc
from .security import atomic_write_json


SNAPSHOT_MAX_AGE_SEC = 24 * 3600
STATS_VERSION = 2


def empty_bucket() -> Dict[str, int]:
    return {k: 0 for k in TOKEN_FIELDS}


def add_bucket(dst: Dict[str, int], src: Dict[str, int]) -> None:
    for k in TOKEN_FIELDS:
        dst[k] = int(dst.get(k, 0)) + int(src.get(k, 0))


def sanitize_bucket(raw: Any) -> Dict[str, int]:
    b = empty_bucket()
    if isinstance(raw, dict):
        for k in TOKEN_FIELDS:
            try:
                b[k] = max(0, int(raw.get(k, 0) or 0))
            except (TypeError, ValueError):
                b[k] = 0
    comp_sum = b["input"] + b["output"] + b["cache_read"] + b["cache_write"]
    if b["total"] < comp_sum:
        b["total"] = comp_sum
    return b


def load_persisted_stats(cfg: Config) -> Tuple[Dict[str, Any], bool]:
    """
    Load persisted token stats.
    Returns (data, migrated_from_legacy).
    If new stats_path does not exist yet but legacy ~/.config/swiftbar_token_stats.json does,
    seamlessly migrates historical daily totals without losing past records.
    """
    if os.path.isfile(cfg.stats_path):
        try:
            with open(cfg.stats_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and isinstance(data.get("daily"), dict):
                return data, False
        except Exception:
            try:
                os.replace(cfg.stats_path, f"{cfg.stats_path}.bak")
            except OSError:
                pass
        return {"version": 1, "daily": {}}, False

    if cfg.legacy_stats_path != cfg.stats_path and os.path.isfile(cfg.legacy_stats_path):
        try:
            with open(cfg.legacy_stats_path, "r", encoding="utf-8") as fh:
                legacy = json.load(fh)
            if isinstance(legacy, dict) and isinstance(legacy.get("daily"), dict):
                return legacy, True
        except Exception:
            pass

    return {"version": 1, "daily": {}}, False


def sync_and_aggregate_token_stats(cfg: Config, now_local: datetime) -> Dict[str, Any]:
    """
    Collect live token metrics, merge monotonically into 0600 token_stats.json
    (migrating legacy stats if present), and compute Today / Month / Year totals.
    """
    store, migrated = load_persisted_stats(cfg)
    try:
        stored_version = int(store.get("version") or 1)
    except (TypeError, ValueError):
        stored_version = 1
    stored_daily: Dict[str, Any] = store.get("daily", {})

    merged_daily: Dict[str, Dict[str, Any]] = {}
    for day_key, entry in stored_daily.items():
        if not isinstance(day_key, str) or not re.match(r"^\d{4}-\d{2}-\d{2}$", day_key):
            continue
        if not isinstance(entry, dict):
            continue
        sources: Dict[str, Dict[str, int]] = {}
        raw_sources = entry.get("sources")
        if isinstance(raw_sources, dict) and raw_sources:
            for s_name, s_val in raw_sources.items():
                sources[str(s_name)] = sanitize_bucket(s_val)
        else:
            flat = sanitize_bucket(entry)
            if flat["total"] > 0 or flat["requests"] > 0:
                sources["legacy"] = flat
        merged_daily[day_key] = {"sources": sources}

    live_sources = (
        ("antigravity", collect_antigravity_daily_tokens(cfg)),
        ("codex", collect_codex_daily_tokens(cfg)),
        ("gemini_cli", collect_gemini_cli_daily_tokens(cfg)),
    )

    for src_name, src_daily in live_sources:
        for day_key, live_bucket in src_daily.items():
            clean_live = sanitize_bucket(live_bucket)
            day_obj = merged_daily.setdefault(day_key, {"sources": {}})
            existing = day_obj["sources"].get(src_name)
            if (
                existing is None
                or clean_live["total"] >= existing["total"]
                or (stored_version < STATS_VERSION and clean_live["requests"] >= existing["requests"])
            ):
                day_obj["sources"][src_name] = clean_live

    final_daily: Dict[str, Dict[str, Any]] = {}
    for day_key in sorted(merged_daily.keys()):
        sources = merged_daily[day_key]["sources"]
        day_sum = empty_bucket()
        clean_sources: Dict[str, Dict[str, int]] = {}
        for s_name in sorted(sources.keys()):
            sb = sanitize_bucket(sources[s_name])
            if sb["total"] > 0 or sb["requests"] > 0:
                clean_sources[s_name] = sb
                add_bucket(day_sum, sb)
        if day_sum["total"] > 0 or day_sum["requests"] > 0:
            final_daily[day_key] = {
                **day_sum,
                "sources": clean_sources,
            }

    today_key = now_local.strftime("%Y-%m-%d")
    month_prefix = now_local.strftime("%Y-%m")
    year_prefix = now_local.strftime("%Y")

    today_agg = empty_bucket()
    month_agg = empty_bucket()
    year_agg = empty_bucket()

    today_sources: Dict[str, Dict[str, int]] = {}
    month_sources: Dict[str, Dict[str, int]] = {}
    year_sources: Dict[str, Dict[str, int]] = {}

    month_days: List[Tuple[str, Dict[str, int]]] = []
    year_months: Dict[str, Dict[str, int]] = {}
    year_active_days = 0

    for day_key, entry in final_daily.items():
        b = sanitize_bucket(entry)
        srcs = entry.get("sources") or {}

        if day_key == today_key:
            add_bucket(today_agg, b)
            for sn, sb in srcs.items():
                add_bucket(today_sources.setdefault(sn, empty_bucket()), sb)

        if day_key.startswith(month_prefix + "-"):
            add_bucket(month_agg, b)
            month_days.append((day_key, b))
            for sn, sb in srcs.items():
                add_bucket(month_sources.setdefault(sn, empty_bucket()), sb)

        if day_key.startswith(year_prefix + "-"):
            add_bucket(year_agg, b)
            year_active_days += 1
            ym = day_key[:7]
            add_bucket(year_months.setdefault(ym, empty_bucket()), b)
            for sn, sb in srcs.items():
                add_bucket(year_sources.setdefault(sn, empty_bucket()), sb)

    persisted_payload = {
        "version": STATS_VERSION,
        "updated_at": now_local.isoformat(timespec="seconds"),
        "summary": {
            "today": {"date": today_key, **today_agg},
            "month": {"period": month_prefix, "active_days": len(month_days), **month_agg},
            "year": {"period": year_prefix, "active_days": year_active_days, **year_agg},
        },
        "daily": final_daily,
    }

    old_summary = store.get("summary") if isinstance(store, dict) else None
    should_write = (
        migrated
        or stored_version != STATS_VERSION
        or not os.path.isfile(cfg.stats_path)
        or not isinstance(old_summary, dict)
        or (old_summary.get("today") or {}).get("date") != today_key
        or store.get("daily") != final_daily
    )
    if should_write:
        try:
            atomic_write_json(cfg.stats_path, persisted_payload, mode=0o600)
        except Exception:
            pass

    return {
        "today_key": today_key,
        "month_prefix": month_prefix,
        "year_prefix": year_prefix,
        "today": today_agg,
        "month": month_agg,
        "year": year_agg,
        "today_sources": today_sources,
        "month_sources": month_sources,
        "year_sources": year_sources,
        "month_days": list(reversed(month_days)),
        "year_months": sorted(year_months.items(), reverse=True),
        "year_active_days": year_active_days,
    }


def _dt_to_iso(dt: Optional[datetime]) -> Optional[str]:
    if isinstance(dt, datetime):
        return dt.astimezone(timezone.utc).isoformat(timespec="seconds")
    return None


def _serialize_ag(ag: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "plan_name": ag.get("plan_name", "Antigravity"),
        "credits": ag.get("credits"),
        "groups": [
            {
                "name": g.get("name", "Unknown"),
                "description": g.get("description", ""),
                "models": list(g.get("models") or []),
                "buckets": [
                    {
                        "bucket_id": b.get("bucket_id", ""),
                        "window": b.get("window", "unknown"),
                        "display_name": b.get("display_name", ""),
                        "pct": b.get("pct"),
                        "reset_iso": _dt_to_iso(b.get("reset_dt")),
                    }
                    for b in g.get("buckets") or []
                ],
            }
            for g in ag.get("groups") or []
        ],
        "models": [
            {
                "id": m.get("id", ""),
                "label": m.get("label", "Unknown"),
                "pool": m.get("pool", ""),
                "pct": m.get("pct"),
                "reset_iso": _dt_to_iso(m.get("reset_dt")),
            }
            for m in ag.get("models") or []
        ],
    }


def _deserialize_ag(raw: Dict[str, Any], saved_dt: datetime, now_utc: datetime) -> Dict[str, Any]:
    groups = []
    for g in raw.get("groups") or []:
        buckets = []
        for b in g.get("buckets") or []:
            rdt = parse_iso_utc(b.get("reset_iso"))
            buckets.append({
                "bucket_id": b.get("bucket_id", ""),
                "window": b.get("window", "unknown"),
                "display_name": b.get("display_name", ""),
                "pct": b.get("pct"),
                "reset_dt": rdt,
                "reset_str": format_countdown(rdt, now_utc),
            })
        groups.append({
            "name": g.get("name", "Unknown"),
            "description": g.get("description", ""),
            "models": list(g.get("models") or []),
            "buckets": buckets,
        })
    models = []
    for m in raw.get("models") or []:
        rdt = parse_iso_utc(m.get("reset_iso"))
        models.append({
            "id": m.get("id", ""),
            "label": m.get("label", "Unknown"),
            "pool": m.get("pool", ""),
            "pct": m.get("pct"),
            "reset_dt": rdt,
            "reset_str": format_countdown(rdt, now_utc),
        })
    return {
        "source": None,
        "plan_name": raw.get("plan_name", "Antigravity"),
        "credits": raw.get("credits"),
        "groups": groups,
        "models": models,
        "cached": True,
        "cached_at": saved_dt.astimezone().strftime("%H:%M"),
    }


def _serialize_gemini(gem: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "buckets": [
            {
                "label": b.get("label", "gemini"),
                "pool": b.get("pool", ""),
                "pct": b.get("pct"),
                "reset_iso": _dt_to_iso(b.get("reset_dt")),
            }
            for b in gem.get("buckets") or []
        ]
    }


def _deserialize_gemini(raw: Dict[str, Any], saved_dt: datetime, now_utc: datetime) -> Dict[str, Any]:
    buckets = []
    for b in raw.get("buckets") or []:
        rdt = parse_iso_utc(b.get("reset_iso"))
        buckets.append({
            "label": b.get("label", "gemini"),
            "pool": b.get("pool", ""),
            "pct": b.get("pct"),
            "reset_dt": rdt,
            "reset_str": format_countdown(rdt, now_utc),
        })
    return {
        "buckets": buckets,
        "cached": True,
        "cached_at": saved_dt.astimezone().strftime("%H:%M"),
    }


def _serialize_codex_windows(windows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [
        {
            "window": w.get("window", "5h"),
            "pct": w.get("pct"),
            "reset_iso": _dt_to_iso(w.get("reset_dt")),
        }
        for w in windows or []
    ]


def _deserialize_codex_windows(
    raw_windows: List[Dict[str, Any]], now_utc: datetime
) -> List[Dict[str, Any]]:
    out = []
    for w in raw_windows or []:
        rdt = parse_iso_utc(w.get("reset_iso"))
        out.append({
            "window": w.get("window", "5h"),
            "pct": w.get("pct"),
            "reset_dt": rdt,
            "reset_str": format_countdown(rdt, now_utc),
        })
    return out


def _serialize_codex(codex: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "plan": codex.get("plan", "Codex"),
        "windows": _serialize_codex_windows(codex.get("windows") or []),
        "additional_pools": [
            {
                "name": p.get("name", "Extra"),
                "windows": _serialize_codex_windows(p.get("windows") or []),
            }
            for p in codex.get("additional_pools") or []
        ],
        "code_review_windows": _serialize_codex_windows(codex.get("code_review_windows") or []),
    }


def _deserialize_codex(raw: Dict[str, Any], saved_dt: datetime, now_utc: datetime) -> Dict[str, Any]:
    additional_pools = []
    for p in raw.get("additional_pools") or []:
        if not isinstance(p, dict):
            continue
        wins = _deserialize_codex_windows(p.get("windows") or [], now_utc)
        if wins:
            additional_pools.append({
                "name": p.get("name", "Extra"),
                "windows": wins,
            })
    return {
        "status": "ok",
        "plan": raw.get("plan", "Codex"),
        "windows": _deserialize_codex_windows(raw.get("windows") or [], now_utc),
        "additional_pools": additional_pools,
        "code_review_windows": _deserialize_codex_windows(raw.get("code_review_windows") or [], now_utc),
        "cached": True,
        "cached_at": saved_dt.astimezone().strftime("%H:%M"),
    }


def _load_snapshot_entry(
    snapshot: Dict[str, Any], key: str, now_utc: datetime
) -> Optional[Tuple[Dict[str, Any], datetime]]:
    entry = snapshot.get(key)
    if not isinstance(entry, dict):
        return None
    saved_dt = parse_iso_utc(entry.get("saved_at"))
    payload = entry.get("data")
    if saved_dt is None or not isinstance(payload, dict):
        return None
    age_sec = (now_utc - saved_dt).total_seconds()
    if age_sec < 0 or age_sec > SNAPSHOT_MAX_AGE_SEC:
        return None
    return payload, saved_dt


def merge_and_save_quota_snapshot(
    cfg: Config,
    ag: Optional[Dict[str, Any]],
    gemini_cli: Optional[Dict[str, Any]],
    codex: Optional[Dict[str, Any]],
    now_utc: datetime,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """
    Persist sanitized last-known-good quota snapshots (0600, zero credentials) and
    gracefully degrade on transient network failures.
    """
    snapshot: Dict[str, Any] = {"version": 1}
    if os.path.isfile(cfg.quota_snapshot_path):
        try:
            with open(cfg.quota_snapshot_path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                snapshot = loaded
        except Exception:
            pass

    dirty = False
    now_iso = now_utc.isoformat(timespec="seconds")

    # Antigravity
    if ag is not None:
        snapshot["antigravity"] = {"saved_at": now_iso, "data": _serialize_ag(ag)}
        dirty = True
    elif cfg.enable_antigravity:
        cached = _load_snapshot_entry(snapshot, "antigravity", now_utc)
        if cached is not None:
            ag = _deserialize_ag(cached[0], cached[1], now_utc)

    # Gemini CLI OAuth
    if gemini_cli is not None and gemini_cli.get("buckets"):
        snapshot["gemini_cli"] = {"saved_at": now_iso, "data": _serialize_gemini(gemini_cli)}
        dirty = True
    elif cfg.enable_gemini_oauth and os.path.isfile(cfg.gemini_creds_path):
        cached = _load_snapshot_entry(snapshot, "gemini_cli", now_utc)
        if cached is not None:
            gemini_cli = _deserialize_gemini(cached[0], cached[1], now_utc)

    # Codex CLI
    if codex is not None and codex.get("status") == "ok":
        snapshot["codex"] = {"saved_at": now_iso, "data": _serialize_codex(codex)}
        dirty = True
    elif cfg.enable_codex and codex is not None and codex.get("status") == "error":
        cached = _load_snapshot_entry(snapshot, "codex", now_utc)
        if cached is not None:
            hydrated = _deserialize_codex(cached[0], cached[1], now_utc)
            hydrated["fallback_error"] = codex.get("error")
            codex = hydrated

    if dirty:
        try:
            atomic_write_json(cfg.quota_snapshot_path, snapshot, mode=0o600)
        except Exception:
            pass

    return ag, gemini_cli, codex
