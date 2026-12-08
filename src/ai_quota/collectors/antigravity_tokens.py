"""Antigravity SQLite token collector with SHA-256 hashed cache keys & Union-Find dedup."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from ..config import Config
from ..formatting import TOKEN_FIELDS
from ..protobuf_wire import decode_pb_fields, pb_bytes, pb_nested, pb_num, pb_text, pb_timestamp_ms
from ..security import atomic_write_json, hash_cache_key
from .sqlite_utils import open_sqlite_readonly


CACHE_VERSION = 2


def _empty_bucket() -> Dict[str, int]:
    return {k: 0 for k in TOKEN_FIELDS}


def file_fingerprint(file_path: str) -> Optional[Tuple[str, int]]:
    try:
        st = os.stat(file_path)
        if not os.path.isfile(file_path):
            return None
        wal_path = f"{file_path}-wal"
        wal_part = "-"
        if os.path.exists(wal_path):
            try:
                wst = os.stat(wal_path)
                wal_part = f"{wst.st_size}:{wst.st_mtime_ns}:{wst.st_ctime_ns}"
            except OSError:
                wal_part = "?"
        fp = f"{st.st_size}:{st.st_mtime_ns}:{st.st_ctime_ns}/{wal_part}"
        return fp, int(st.st_mtime * 1000)
    except OSError:
        return None


def extract_antigravity_entry(
    blob: bytes, is_step: bool
) -> Optional[Tuple[Optional[int], List[Dict[int, List[Any]]]]]:
    root = decode_pb_fields(blob)
    if not is_step and pb_bytes(root, 1) is None:
        return None
    data = root if is_step else pb_nested(root, 1)
    primary_bytes = pb_bytes(data, 9 if is_step else 4)
    usages: List[Dict[int, List[Any]]] = []
    if primary_bytes:
        try:
            usages.append(decode_pb_fields(primary_bytes))
        except Exception:
            pass
    for retry_raw in data.get(28 if is_step else 17, []):
        if not isinstance(retry_raw, (bytes, bytearray, memoryview)):
            continue
        try:
            retry_usage_bytes = pb_bytes(decode_pb_fields(bytes(retry_raw)), 2)
            if retry_usage_bytes:
                usages.append(decode_pb_fields(retry_usage_bytes))
        except Exception:
            continue
    if is_step:
        ts_ms = pb_timestamp_ms(pb_nested(data, 8))
        if ts_ms is None:
            ts_ms = pb_timestamp_ms(pb_nested(data, 1))
    else:
        ts_ms = pb_timestamp_ms(pb_nested(pb_nested(data, 9), 4))
    return ts_ms, usages


def read_antigravity_db_candidates(db_path: str, fallback_ts_ms: int) -> List[List[Any]]:
    """
    Read token usage candidates from an Antigravity conversation SQLite DB.
    Returns compact records:
    [ts_ms, ts_quality, uncached_in, cached_in, cache_create, output, reasoning, keys]
    """
    session_hash = hash_cache_key(os.path.basename(db_path))[7:23]
    with open_sqlite_readonly(db_path, timeout=1.5) as conn:
        cur = conn.cursor()
        tables = {
            row[0]
            for row in cur.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        if "gen_metadata" not in tables and "steps" not in tables:
            return []

        generations: List[Tuple[int, Optional[int], List[Dict[int, List[Any]]]]] = []
        if "gen_metadata" in tables:
            for row_idx, (blob,) in enumerate(cur.execute("SELECT data FROM gen_metadata ORDER BY rowid")):
                if not isinstance(blob, (bytes, bytearray, memoryview)):
                    continue
                try:
                    entry = extract_antigravity_entry(bytes(blob), is_step=False)
                    if entry:
                        generations.append((row_idx, entry[0], entry[1]))
                except Exception:
                    continue

        trajectory_ts_ms: Optional[int] = None
        if "trajectory_metadata_blob" in tables:
            for (blob,) in cur.execute("SELECT data FROM trajectory_metadata_blob"):
                if not isinstance(blob, (bytes, bytearray, memoryview)):
                    continue
                try:
                    root = decode_pb_fields(bytes(blob))
                    trajectory_ts_ms = pb_timestamp_ms(pb_nested(root, 2))
                    if trajectory_ts_ms is not None:
                        break
                except Exception:
                    continue

        steps: List[Tuple[int, Optional[int], List[Dict[int, List[Any]]]]] = []
        if "steps" in tables:
            for row_idx, (blob,) in enumerate(
                cur.execute("SELECT metadata FROM steps WHERE metadata IS NOT NULL ORDER BY idx")
            ):
                if not isinstance(blob, (bytes, bytearray, memoryview)):
                    continue
                try:
                    entry = extract_antigravity_entry(bytes(blob), is_step=True)
                    if entry:
                        steps.append((row_idx, entry[0], entry[1]))
                except Exception:
                    continue

        candidates: List[List[Any]] = []
        for src_tag, entries in (("s", steps), ("g", generations)):
            for row_idx, entry_ts_ms, usages in entries:
                for u_idx, usage in enumerate(usages):
                    output_tok = max(pb_num(usage, 3), pb_num(usage, 9) + pb_num(usage, 10))
                    uncached_in = pb_num(usage, 2)
                    cached_in = pb_num(usage, 5)
                    cache_create = pb_num(usage, 4)
                    reasoning = min(output_tok, pb_num(usage, 9))
                    if uncached_in + cached_in + cache_create + output_tok == 0:
                        continue

                    keys: List[str] = []
                    for k in (11, 12, 7):
                        ident = pb_text(usage, k)
                        if ident:
                            keys.append(f"{k}:{ident}")
                    if not keys:
                        # Hashed positional fallback prevents primary/backup double-count without leaking UUIDs
                        keys.append(f"pos:{session_hash}:{src_tag}:{row_idx}:{u_idx}")

                    if entry_ts_ms is not None:
                        ts_ms = entry_ts_ms
                        ts_quality = 2
                    elif trajectory_ts_ms is not None:
                        ts_ms = trajectory_ts_ms
                        ts_quality = 1
                    else:
                        ts_ms = fallback_ts_ms
                        ts_quality = 0

                    candidates.append([
                        ts_ms,
                        ts_quality,
                        uncached_in,
                        cached_in,
                        cache_create,
                        output_tok,
                        reasoning,
                        keys,
                    ])
        return candidates


def load_scan_cache(cache_path: str) -> Dict[str, Any]:
    if not os.path.isfile(cache_path):
        return {"version": CACHE_VERSION, "key_scheme": "sha256", "dbs": {}}
    try:
        with open(cache_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if (
            isinstance(data, dict)
            and data.get("version") == CACHE_VERSION
            and isinstance(data.get("dbs"), dict)
        ):
            return data
    except Exception:
        pass
    return {"version": CACHE_VERSION, "key_scheme": "sha256", "dbs": {}}


def collect_antigravity_daily_tokens(cfg: Config) -> Dict[str, Dict[str, int]]:
    """
    Scan Antigravity conversation DBs across app/cli/ide/backup roots with
    SHA-256 hashed cache keys (no plaintext paths persisted) and Union-Find dedup.
    """
    if not cfg.enable_antigravity:
        return {}

    cache = load_scan_cache(cfg.scan_cache_path)
    db_cache: Dict[str, Any] = cache.get("dbs", {})
    cache_dirty = False
    visited_canonical: set = set()
    visited_keys: set = set()
    all_candidates: List[List[Any]] = []

    for root in cfg.antigravity_roots:
        conv_dir = os.path.join(root, "conversations")
        if not os.path.isdir(conv_dir):
            continue
        try:
            db_files = sorted(f for f in os.listdir(conv_dir) if f.endswith(".db"))
        except OSError:
            continue

        for fname in db_files:
            full_path = os.path.join(conv_dir, fname)
            try:
                canonical = os.path.realpath(full_path)
            except OSError:
                canonical = full_path
            if canonical in visited_canonical:
                continue
            visited_canonical.add(canonical)

            fp_info = file_fingerprint(canonical)
            if fp_info is None:
                continue
            fp, fallback_ts_ms = fp_info

            cache_key = hash_cache_key(canonical)
            visited_keys.add(cache_key)

            cached = db_cache.get(cache_key)
            if isinstance(cached, dict) and cached.get("fp") == fp and isinstance(cached.get("c"), list):
                cands = cached["c"]
            else:
                try:
                    cands = read_antigravity_db_candidates(canonical, fallback_ts_ms)
                    db_cache[cache_key] = {"fp": fp, "c": cands}
                    cache_dirty = True
                except Exception:
                    if isinstance(cached, dict) and isinstance(cached.get("c"), list):
                        cands = cached["c"]
                    else:
                        continue

            if cands:
                all_candidates.extend(cands)

    # Prune deleted DBs from scan cache (historical totals remain safely persisted in stats_path)
    stale_keys = [k for k in list(db_cache.keys()) if k not in visited_keys]
    if stale_keys:
        for k in stale_keys:
            db_cache.pop(k, None)
        cache_dirty = True

    if cache_dirty:
        try:
            atomic_write_json(
                cfg.scan_cache_path,
                {"version": CACHE_VERSION, "key_scheme": "sha256", "dbs": db_cache},
                mode=0o600,
            )
        except Exception:
            pass

    if not all_candidates:
        return {}

    # Union-Find deduplication across steps, gen_metadata, and backup roots
    n = len(all_candidates)
    parent = list(range(n))
    size = [1] * n
    groups = [c[:7] for c in all_candidates]
    identities: Dict[str, int] = {}

    def uf_find(idx: int) -> int:
        root_idx = idx
        while parent[root_idx] != root_idx:
            root_idx = parent[root_idx]
        while idx != root_idx:
            nxt = parent[idx]
            parent[idx] = root_idx
            idx = nxt
        return root_idx

    def uf_merge(left: int, right: int) -> int:
        a = uf_find(left)
        b = uf_find(right)
        if a == b:
            return a
        if size[a] < size[b]:
            a, b = b, a
        ga = groups[a]
        gb = groups[b]
        if gb[1] > ga[1] or (gb[1] == ga[1] and gb[0] < ga[0]):
            ga[0] = gb[0]
            ga[1] = gb[1]
        for j in range(2, 7):
            if gb[j] > ga[j]:
                ga[j] = gb[j]
        if ga[6] > ga[5]:
            ga[6] = ga[5]
        size[a] += size[b]
        parent[b] = a
        return a

    for i, cand in enumerate(all_candidates):
        for key in cand[7]:
            existing = identities.get(key)
            if existing is not None:
                uf_merge(i, existing)
            else:
                identities[key] = i

    daily: Dict[str, Dict[str, int]] = {}
    for i in range(n):
        if parent[i] != i:
            continue
        ts_ms, _, uncached_in, cached_in, cache_create, output_tok, reasoning = groups[i]
        try:
            day_key = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).astimezone().strftime("%Y-%m-%d")
        except (OSError, OverflowError, ValueError):
            continue
        bucket = daily.setdefault(day_key, _empty_bucket())
        bucket["input"] += uncached_in
        bucket["cache_read"] += cached_in
        bucket["cache_write"] += cache_create
        bucket["output"] += output_tok
        bucket["reasoning"] += reasoning
        bucket["total"] += uncached_in + cached_in + cache_create + output_tok
        bucket["requests"] += 1

    return daily
