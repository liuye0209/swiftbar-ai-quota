"""Persistent 0600 token stats (with legacy migration) and sanitized quota snapshot cache."""

from __future__ import annotations

import contextlib
import copy
import fcntl
import json
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Optional, Tuple

from .collectors import (
    collect_antigravity_daily_tokens,
    collect_codex_daily_tokens,
    collect_gemini_cli_daily_tokens,
)
from .config import Config
from .formatting import TOKEN_FIELDS, format_countdown, parse_iso_utc
from .providers.base import (
    ERROR_AUTH_EXPIRED,
    ERROR_NONE,
    ERROR_PARSE,
    ERROR_TRANSIENT,
    ERROR_UNAVAILABLE,
    FetchResult,
    window_seconds_from_label,
)
from .security import atomic_write_json, ensure_private_dir, redact_sensitive_text


SNAPSHOT_MAX_AGE_SEC = 24 * 3600
STATS_VERSION = 2
STATE_VERSION = 3
SAMPLES_MAX_PER_POOL = 60
PROVIDER_NAMES = ("antigravity", "gemini_cli", "codex")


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
    month_day_sources: Dict[str, Dict[str, Dict[str, int]]] = {}
    year_months: Dict[str, Dict[str, int]] = {}
    year_month_sources: Dict[str, Dict[str, Dict[str, int]]] = {}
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
            month_day_sources[day_key] = {sn: dict(sb) for sn, sb in srcs.items()}
            for sn, sb in srcs.items():
                add_bucket(month_sources.setdefault(sn, empty_bucket()), sb)

        if day_key.startswith(year_prefix + "-"):
            add_bucket(year_agg, b)
            year_active_days += 1
            ym = day_key[:7]
            add_bucket(year_months.setdefault(ym, empty_bucket()), b)
            ym_srcs = year_month_sources.setdefault(ym, {})
            for sn, sb in srcs.items():
                add_bucket(year_sources.setdefault(sn, empty_bucket()), sb)
                add_bucket(ym_srcs.setdefault(sn, empty_bucket()), sb)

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
        "month_day_sources": month_day_sources,
        "year_months": sorted(year_months.items(), reverse=True),
        "year_month_sources": year_month_sources,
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
                        "window_sec": b.get("window_sec"),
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
                "window_sec": b.get("window_sec") or window_seconds_from_label(b.get("window")),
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
                "window_sec": b.get("window_sec"),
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
            "window_sec": b.get("window_sec") or (86400 if rdt is not None else None),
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
            "window_sec": w.get("window_sec"),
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
            "window_sec": w.get("window_sec") or window_seconds_from_label(w.get("window")),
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


def _default_provider_state() -> Dict[str, Any]:
    return {
        "last_good_snapshot": None,
        "consecutive_failures": 0,
        "last_error_kind": ERROR_NONE,
        "last_error_summary": "",
        "auth_circuit_open_until": None,
        "auth_circuit_creds_fp": None,
        "samples": {},
        "notify_state": {},
    }


def _empty_state_v3() -> Dict[str, Any]:
    return {
        "version": STATE_VERSION,
        "updated_at": None,
        "muted_until": None,
        "providers": {p: _default_provider_state() for p in PROVIDER_NAMES},
    }


@contextlib.contextmanager
def _state_file_lock(cfg: Config) -> Iterator[None]:
    """Serialize state_v3.json read-modify-write operations across processes."""
    ensure_private_dir(cfg.data_dir, mode=0o700)
    lock_path = os.path.join(cfg.data_dir, ".state_v3.lock")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            os.chmod(lock_path, 0o600)
        except OSError:
            pass
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _normalize_provider_state(raw: Any) -> Dict[str, Any]:
    base = _default_provider_state()
    if not isinstance(raw, dict):
        return base
    snap = raw.get("last_good_snapshot")
    if isinstance(snap, dict) and isinstance(snap.get("data"), dict) and snap.get("saved_at"):
        base["last_good_snapshot"] = {
            "saved_at": str(snap["saved_at"]),
            "data": snap["data"],
        }
    try:
        base["consecutive_failures"] = max(0, int(raw.get("consecutive_failures") or 0))
    except (TypeError, ValueError):
        base["consecutive_failures"] = 0
    base["last_error_kind"] = str(raw.get("last_error_kind") or ERROR_NONE)
    base["last_error_summary"] = str(raw.get("last_error_summary") or "")
    base["auth_circuit_open_until"] = raw.get("auth_circuit_open_until") or None
    base["auth_circuit_creds_fp"] = raw.get("auth_circuit_creds_fp") or None
    raw_samples = raw.get("samples")
    if isinstance(raw_samples, dict):
        clean_samples: Dict[str, List[Dict[str, Any]]] = {}
        for pool_id, items in raw_samples.items():
            if not isinstance(items, list):
                continue
            valid = [x for x in items if isinstance(x, dict) and "ts" in x and "used_pct" in x]
            if valid:
                clean_samples[str(pool_id)] = valid[-SAMPLES_MAX_PER_POOL:]
        base["samples"] = clean_samples
    raw_notify = raw.get("notify_state")
    if isinstance(raw_notify, dict):
        base["notify_state"] = copy.deepcopy(raw_notify)
    return base


def _migrate_legacy_to_v3(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Migrate v1/v2 quota_snapshot.json or state_v2.json into state_v3 schema."""
    state = _empty_state_v3()
    state["muted_until"] = raw.get("muted_until") or None
    raw_providers = raw.get("providers") if isinstance(raw.get("providers"), dict) else None
    for pname in PROVIDER_NAMES:
        if raw_providers and isinstance(raw_providers.get(pname), dict):
            entry = raw_providers[pname]
            if "last_good_snapshot" in entry or "samples" in entry or "notify_state" in entry:
                state["providers"][pname] = _normalize_provider_state(entry)
            elif isinstance(entry.get("data"), dict) and entry.get("saved_at"):
                pstate = _default_provider_state()
                pstate["last_good_snapshot"] = {
                    "saved_at": str(entry["saved_at"]),
                    "data": entry["data"],
                }
                state["providers"][pname] = pstate
        elif isinstance(raw.get(pname), dict):
            entry = raw[pname]
            if isinstance(entry.get("data"), dict) and entry.get("saved_at"):
                pstate = _default_provider_state()
                pstate["last_good_snapshot"] = {
                    "saved_at": str(entry["saved_at"]),
                    "data": entry["data"],
                }
                state["providers"][pname] = pstate
    return state


def _load_state_v3_unlocked(cfg: Config) -> Dict[str, Any]:
    if os.path.isfile(cfg.state_path):
        try:
            with open(cfg.state_path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                if loaded.get("version") == STATE_VERSION and isinstance(loaded.get("providers"), dict):
                    state = _empty_state_v3()
                    state["updated_at"] = loaded.get("updated_at")
                    state["muted_until"] = loaded.get("muted_until") or None
                    for pname in PROVIDER_NAMES:
                        state["providers"][pname] = _normalize_provider_state(
                            loaded["providers"].get(pname)
                        )
                    return state
                return _migrate_legacy_to_v3(loaded)
        except Exception:
            try:
                os.replace(cfg.state_path, f"{cfg.state_path}.bak")
            except OSError:
                pass

    # Smooth migration from optional state_v2.json or legacy quota_snapshot.json
    legacy_candidates = (
        os.path.join(cfg.data_dir, "state_v2.json"),
        cfg.quota_snapshot_path,
    )
    for legacy_path in legacy_candidates:
        if os.path.isfile(legacy_path):
            try:
                with open(legacy_path, "r", encoding="utf-8") as fh:
                    legacy_data = json.load(fh)
                if isinstance(legacy_data, dict):
                    return _migrate_legacy_to_v3(legacy_data)
            except Exception:
                continue

    return _empty_state_v3()


def load_state_v3(cfg: Config) -> Dict[str, Any]:
    """Load state_v3.json with process locking and seamless v1/v2 migration."""
    with _state_file_lock(cfg):
        return _load_state_v3_unlocked(cfg)


def save_state_v3(
    cfg: Config,
    state: Dict[str, Any],
    now_utc: Optional[datetime] = None,
    preserve_disk_mute: bool = True,
) -> Dict[str, Any]:
    """Atomically persist state_v3.json under flock, preserving latest disk muted_until by default."""
    with _state_file_lock(cfg):
        to_write = copy.deepcopy(state)
        to_write["version"] = STATE_VERSION
        if now_utc is not None:
            to_write["updated_at"] = now_utc.astimezone(timezone.utc).isoformat(timespec="seconds")
        if preserve_disk_mute and os.path.isfile(cfg.state_path):
            try:
                with open(cfg.state_path, "r", encoding="utf-8") as fh:
                    disk = json.load(fh)
                if isinstance(disk, dict) and "muted_until" in disk:
                    to_write["muted_until"] = disk.get("muted_until")
            except Exception:
                pass
        atomic_write_json(cfg.state_path, to_write, mode=0o600)
        return to_write


def update_muted_until(cfg: Config, muted_until_iso: Optional[str], now_utc: datetime) -> Dict[str, Any]:
    """Atomically set or clear muted_until in state_v3.json without touching provider snapshots."""
    with _state_file_lock(cfg):
        state = _load_state_v3_unlocked(cfg)
        state["muted_until"] = muted_until_iso
        state["updated_at"] = now_utc.astimezone(timezone.utc).isoformat(timespec="seconds")
        atomic_write_json(cfg.state_path, state, mode=0o600)
        return state


def _format_stale_badge(age_sec: float) -> str:
    sec = max(0, int(age_sec))
    if sec < 60:
        return "~<1m前"
    mins = sec // 60
    if mins < 60:
        return f"~{mins}m前"
    hours = mins // 60
    return f"~{hours}h前"


def _serialize_provider_snapshot(provider: str, snap: Dict[str, Any]) -> Dict[str, Any]:
    if provider == "antigravity":
        return _serialize_ag(snap)
    if provider == "gemini_cli":
        return _serialize_gemini(snap)
    if provider == "codex":
        return _serialize_codex(snap)
    return copy.deepcopy(snap)


def _deserialize_provider_snapshot(
    provider: str, raw: Dict[str, Any], saved_dt: datetime, now_utc: datetime
) -> Dict[str, Any]:
    if provider == "antigravity":
        return _deserialize_ag(raw, saved_dt, now_utc)
    if provider == "gemini_cli":
        return _deserialize_gemini(raw, saved_dt, now_utc)
    if provider == "codex":
        return _deserialize_codex(raw, saved_dt, now_utc)
    return copy.deepcopy(raw)


def _is_reset_valid(reset_dt: Optional[datetime], now_utc: datetime) -> bool:
    """Return True if window has not passed reset_at (or reset_at is None)."""
    if reset_dt is None:
        return True
    return now_utc < reset_dt


def _filter_expired_pools_for_stale(
    provider: str, hydrated: Dict[str, Any], now_utc: datetime
) -> Tuple[Dict[str, Any], bool]:
    """Drop stale pools/windows whose reset_at has already passed; return (filtered, has_usable_pool)."""
    if provider == "antigravity":
        kept_groups = []
        for g in hydrated.get("groups") or []:
            kept_buckets = [
                b for b in (g.get("buckets") or []) if _is_reset_valid(b.get("reset_dt"), now_utc)
            ]
            if kept_buckets:
                ng = dict(g)
                ng["buckets"] = kept_buckets
                kept_groups.append(ng)
        kept_models = [
            m for m in (hydrated.get("models") or []) if _is_reset_valid(m.get("reset_dt"), now_utc)
        ]
        hydrated["groups"] = kept_groups
        hydrated["models"] = kept_models
        return hydrated, bool(kept_groups or kept_models)

    if provider == "gemini_cli":
        kept_buckets = [
            b for b in (hydrated.get("buckets") or []) if _is_reset_valid(b.get("reset_dt"), now_utc)
        ]
        hydrated["buckets"] = kept_buckets
        return hydrated, bool(kept_buckets)

    if provider == "codex":
        kept_windows = [
            w for w in (hydrated.get("windows") or []) if _is_reset_valid(w.get("reset_dt"), now_utc)
        ]
        kept_additional = []
        for pool in hydrated.get("additional_pools") or []:
            pwins = [
                w for w in (pool.get("windows") or []) if _is_reset_valid(w.get("reset_dt"), now_utc)
            ]
            if pwins:
                np = dict(pool)
                np["windows"] = pwins
                kept_additional.append(np)
        kept_review = [
            w
            for w in (hydrated.get("code_review_windows") or [])
            if _is_reset_valid(w.get("reset_dt"), now_utc)
        ]
        hydrated["windows"] = kept_windows
        hydrated["additional_pools"] = kept_additional
        hydrated["code_review_windows"] = kept_review
        return hydrated, bool(kept_windows or kept_additional or kept_review)

    return hydrated, True


def extract_pool_observations(provider: str, snapshot: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Extract normalized per-pool observations with used_pct = 100.0 - remaining_pct."""
    obs: List[Dict[str, Any]] = []
    if provider == "antigravity":
        groups = snapshot.get("groups") or []
        if groups:
            for g in groups:
                g_name = str(g.get("name") or "Unknown")
                for b in g.get("buckets") or []:
                    pct = b.get("pct")
                    if pct is None:
                        continue
                    win = str(b.get("window") or "unknown")
                    obs.append({
                        "pool_id": f"{g_name}::{win}",
                        "display_name": f"Antigravity {g_name} ({win})",
                        "used_pct": round(max(0.0, min(100.0, 100.0 - float(pct))), 3),
                        "reset_dt": b.get("reset_dt"),
                        "window_sec": b.get("window_sec") or window_seconds_from_label(win),
                        "target": b,
                    })
        else:
            for m in snapshot.get("models") or []:
                pct = m.get("pct")
                if pct is None:
                    continue
                lbl = str(m.get("label") or "Unknown")
                obs.append({
                    "pool_id": f"model::{lbl}",
                    "display_name": f"Antigravity {lbl}",
                    "used_pct": round(max(0.0, min(100.0, 100.0 - float(pct))), 3),
                    "reset_dt": m.get("reset_dt"),
                    "window_sec": 18000 if m.get("reset_dt") is not None else None,
                    "target": m,
                })
    elif provider == "gemini_cli":
        for b in snapshot.get("buckets") or []:
            pct = b.get("pct")
            if pct is None:
                continue
            lbl = str(b.get("label") or "gemini")
            obs.append({
                "pool_id": lbl,
                "display_name": f"Gemini CLI {lbl}",
                "used_pct": round(max(0.0, min(100.0, 100.0 - float(pct))), 3),
                "reset_dt": b.get("reset_dt"),
                "window_sec": b.get("window_sec") or (86400 if b.get("reset_dt") is not None else None),
                "target": b,
            })
    elif provider == "codex" and snapshot.get("status") == "ok":
        for w in snapshot.get("windows") or []:
            pct = w.get("pct")
            if pct is None:
                continue
            win = str(w.get("window") or "5h")
            obs.append({
                "pool_id": f"primary::{win}",
                "display_name": f"Codex ({win})",
                "used_pct": round(max(0.0, min(100.0, 100.0 - float(pct))), 3),
                "reset_dt": w.get("reset_dt"),
                "window_sec": w.get("window_sec") or window_seconds_from_label(win),
                "target": w,
            })
        for pool in snapshot.get("additional_pools") or []:
            p_name = str(pool.get("name") or "Extra")
            for w in pool.get("windows") or []:
                pct = w.get("pct")
                if pct is None:
                    continue
                win = str(w.get("window") or "5h")
                obs.append({
                    "pool_id": f"{p_name}::{win}",
                    "display_name": f"Codex {p_name} ({win})",
                    "used_pct": round(max(0.0, min(100.0, 100.0 - float(pct))), 3),
                    "reset_dt": w.get("reset_dt"),
                    "window_sec": w.get("window_sec") or window_seconds_from_label(win),
                    "target": w,
                })
        for w in snapshot.get("code_review_windows") or []:
            pct = w.get("pct")
            if pct is None:
                continue
            win = str(w.get("window") or "weekly")
            obs.append({
                "pool_id": f"code_review::{win}",
                "display_name": f"Codex Review ({win})",
                "used_pct": round(max(0.0, min(100.0, 100.0 - float(pct))), 3),
                "reset_dt": w.get("reset_dt"),
                "window_sec": w.get("window_sec") or window_seconds_from_label(win),
                "target": w,
            })
    return obs


def _append_samples(
    pstate: Dict[str, Any], provider: str, snapshot: Dict[str, Any], now_utc: datetime
) -> None:
    now_ts = int(now_utc.timestamp())
    samples_map = pstate.setdefault("samples", {})
    for ob in extract_pool_observations(provider, snapshot):
        pool_id = ob["pool_id"]
        rdt = ob["reset_dt"]
        entry = {
            "ts": now_ts,
            "used_pct": ob["used_pct"],
            "reset_at": int(rdt.timestamp()) if isinstance(rdt, datetime) else None,
            "window_sec": ob["window_sec"],
        }
        ring = samples_map.setdefault(pool_id, [])
        ring.append(entry)
        if len(ring) > SAMPLES_MAX_PER_POOL:
            del ring[:-SAMPLES_MAX_PER_POOL]


def reconcile_provider_results(
    cfg: Config,
    results: Dict[str, FetchResult],
    now_utc: datetime,
    state: Optional[Dict[str, Any]] = None,
    persist: bool = True,
) -> Tuple[Dict[str, Optional[Dict[str, Any]]], Dict[str, Any]]:
    """
    Reconcile live FetchResult objects against state_v3 with per-pool stale fallback,
    circuit-breaker state preservation, and ok-only ring-buffer sampling.
    """
    active_state = copy.deepcopy(state) if state is not None else load_state_v3(cfg)
    providers_state = active_state.setdefault("providers", {})
    now_iso = now_utc.astimezone(timezone.utc).isoformat(timespec="seconds")
    views: Dict[str, Optional[Dict[str, Any]]] = {}

    for pname in PROVIDER_NAMES:
        pstate = _normalize_provider_state(providers_state.get(pname))
        providers_state[pname] = pstate
        res = results.get(pname)
        if res is None:
            views[pname] = None
            continue

        if res.ok and res.snapshot is not None:
            snap = copy.deepcopy(res.snapshot)
            if pname == "codex" and snap.get("status") == "api_key_only":
                snap["state"] = "ok"
                views[pname] = snap
                continue
            pstate["consecutive_failures"] = 0
            pstate["last_error_kind"] = ERROR_NONE
            pstate["last_error_summary"] = ""
            pstate["last_good_snapshot"] = {
                "saved_at": now_iso,
                "data": _serialize_provider_snapshot(pname, snap),
            }
            _append_samples(pstate, pname, snap, now_utc)
            snap["state"] = "ok"
            snap["stale"] = False
            snap["cached"] = False
            views[pname] = snap
            continue

        safe_err = redact_sensitive_text(res.error_summary, home=cfg.home, max_len=120) if res.error_summary else ""

        if res.error_kind == ERROR_UNAVAILABLE:
            views[pname] = None
            continue

        pstate["consecutive_failures"] = int(pstate.get("consecutive_failures") or 0) + 1
        pstate["last_error_kind"] = res.error_kind
        pstate["last_error_summary"] = safe_err

        if res.error_kind == ERROR_AUTH_EXPIRED:
            views[pname] = {
                "status": "reauth_required",
                "state": "reauth_required",
                "error": safe_err or "凭证已过期",
                "error_kind": ERROR_AUTH_EXPIRED,
            }
            continue

        # transient / parse_error: try stale fallback within stale_ttl_sec and per-pool reset_at
        if res.error_kind in (ERROR_TRANSIENT, ERROR_PARSE):
            lgs = pstate.get("last_good_snapshot")
            if isinstance(lgs, dict) and isinstance(lgs.get("data"), dict):
                saved_dt = parse_iso_utc(lgs.get("saved_at"))
                if saved_dt is not None:
                    age_sec = (now_utc - saved_dt).total_seconds()
                    if 0 <= age_sec <= cfg.stale_ttl_sec:
                        hydrated = _deserialize_provider_snapshot(pname, lgs["data"], saved_dt, now_utc)
                        hydrated, has_usable = _filter_expired_pools_for_stale(pname, hydrated, now_utc)
                        if has_usable:
                            hydrated["state"] = "stale"
                            hydrated["stale"] = True
                            hydrated["cached"] = True
                            hydrated["stale_age_sec"] = int(age_sec)
                            hydrated["stale_badge"] = _format_stale_badge(age_sec)
                            hydrated["fallback_error"] = safe_err
                            hydrated["error_kind"] = res.error_kind
                            views[pname] = hydrated
                            continue

            views[pname] = {
                "status": "error",
                "state": "error",
                "error": safe_err or "采集失败",
                "error_kind": res.error_kind,
            }
            continue

        views[pname] = None

    if persist:
        try:
            active_state = save_state_v3(cfg, active_state, now_utc=now_utc, preserve_disk_mute=True)
        except Exception:
            pass

    return views, active_state
