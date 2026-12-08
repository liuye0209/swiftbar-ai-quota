"""Codex CLI local rollout JSONL & WAL-safe SQLite token usage collector."""

from __future__ import annotations

import glob
import json
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from ..config import Config
from ..formatting import TOKEN_FIELDS, parse_iso_utc
from .sqlite_utils import open_sqlite_readonly


_STATE_VER_RE = re.compile(r"state_(\d+)\.sqlite$")


def _empty_bucket() -> Dict[str, int]:
    return {k: 0 for k in TOKEN_FIELDS}


def _state_db_version(path: str) -> Tuple[int, str]:
    m = _STATE_VER_RE.search(os.path.basename(path))
    return (int(m.group(1)) if m else -1, os.path.basename(path))


def _usage_tuple(obj: Any) -> Optional[Tuple[int, int, int, int, int]]:
    if not isinstance(obj, dict):
        return None
    inp = max(0, int(obj.get("input_tokens") or 0))
    cached = max(0, int(obj.get("cached_input_tokens") or 0))
    out = max(0, int(obj.get("output_tokens") or 0))
    rsn = max(0, int(obj.get("reasoning_output_tokens") or 0))
    tot = max(0, int(obj.get("total_tokens") or 0))
    if inp + cached + out + rsn + tot <= 0:
        return None
    return (inp, cached, out, rsn, tot)


def _add_turn_to_daily(
    daily: Dict[str, Dict[str, int]],
    day_key: str,
    turn: Tuple[int, int, int, int, int],
) -> bool:
    raw_in, raw_cached, raw_out, raw_rsn, raw_tot = turn
    # In Codex / OpenAI Responses API, cached_input_tokens is a subset of input_tokens
    # and reasoning_output_tokens is a subset of output_tokens.
    cached = min(raw_cached, raw_in) if raw_in >= raw_cached else raw_cached
    uncached_in = max(0, raw_in - cached) if raw_in >= raw_cached else raw_in
    out_tok = max(raw_out, raw_rsn)
    rsn_tok = min(out_tok, raw_rsn)
    comp = uncached_in + cached + out_tok
    total = max(raw_tot, comp)
    if total <= 0:
        return False
    b = daily.setdefault(day_key, _empty_bucket())
    b["input"] += uncached_in
    b["cache_read"] += cached
    b["output"] += out_tok
    b["reasoning"] += rsn_tok
    b["total"] += total
    b["requests"] += 1
    return True


def _parse_rollout_jsonl(
    path: str, daily: Dict[str, Dict[str, int]]
) -> Tuple[Optional[str], bool]:
    """Parse a Codex rollout-*.jsonl file. Returns (thread_id, had_token_events)."""
    thread_id: Optional[str] = None
    had_tokens = False
    try:
        fallback_day = datetime.fromtimestamp(
            os.path.getmtime(path), tz=timezone.utc
        ).astimezone().strftime("%Y-%m-%d")
    except OSError:
        return None, False

    prev_total: Optional[Tuple[int, int, int, int, int]] = None
    prev_last: Optional[Tuple[int, int, int, int, int]] = None

    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(ev, dict):
                    continue

                ev_type = ev.get("type")
                payload = ev.get("payload")
                if not isinstance(payload, dict):
                    continue

                if ev_type == "session_meta" and not thread_id:
                    sid = payload.get("id")
                    if isinstance(sid, str) and sid.strip():
                        thread_id = sid.strip()
                    continue

                if ev_type != "event_msg" or payload.get("type") != "token_count":
                    continue
                info = payload.get("info")
                if not isinstance(info, dict):
                    continue

                tot_u = _usage_tuple(info.get("total_token_usage"))
                last_u = _usage_tuple(info.get("last_token_usage"))

                turn: Optional[Tuple[int, int, int, int, int]] = None
                if tot_u is not None:
                    # Skip repeated rate-limit-refresh events where total_token_usage did not advance
                    if prev_total == tot_u:
                        continue
                    if prev_total is not None:
                        deltas = tuple(tot_u[i] - prev_total[i] for i in range(5))
                        if all(d >= 0 for d in deltas) and any(d > 0 for d in deltas):
                            turn = deltas  # type: ignore[assignment]
                        elif last_u is not None:
                            turn = last_u
                    else:
                        turn = last_u if last_u is not None else tot_u
                    prev_total = tot_u
                    prev_last = last_u
                elif last_u is not None:
                    if prev_last == last_u:
                        continue
                    turn = last_u
                    prev_last = last_u

                if turn is None:
                    continue

                dt = parse_iso_utc(ev.get("timestamp"))
                day_key = dt.astimezone().strftime("%Y-%m-%d") if dt else fallback_day
                if _add_turn_to_daily(daily, day_key, turn):
                    had_tokens = True
    except OSError:
        return thread_id, had_tokens

    return thread_id, had_tokens


def _discover_rollout_files(codex_dir: str, extra_paths: List[str]) -> List[str]:
    found: List[str] = []
    seen: Set[str] = set()
    patterns = (
        os.path.join(codex_dir, "sessions", "**", "*.jsonl"),
        os.path.join(codex_dir, "archived_sessions", "**", "*.jsonl"),
    )
    candidates: List[str] = []
    for pat in patterns:
        candidates.extend(glob.glob(pat, recursive=True))
    candidates.extend(extra_paths)

    for p in sorted(candidates):
        if not p or not os.path.isfile(p):
            continue
        try:
            canon = os.path.realpath(p)
        except OSError:
            canon = p
        if canon not in seen:
            seen.add(canon)
            found.append(canon)
    return found


def collect_codex_daily_tokens(cfg: Config) -> Dict[str, Dict[str, int]]:
    """
    Read token usage from Codex CLI rollout JSONL sessions (per-turn breakdown)
    and fall back to local state_*.sqlite threads for sessions without rollout logs.
    """
    if not cfg.enable_codex:
        return {}
    if not os.path.isdir(cfg.codex_dir):
        return {}

    daily: Dict[str, Dict[str, int]] = {}
    sqlite_threads: List[Tuple[str, Optional[float], int, str]] = []
    extra_rollouts: List[str] = []

    state_dbs = sorted(
        glob.glob(os.path.join(cfg.codex_dir, "state_*.sqlite")),
        key=_state_db_version,
        reverse=True,
    )
    if state_dbs:
        db_path = state_dbs[0]
        try:
            with open_sqlite_readonly(db_path, timeout=1.0) as conn:
                cur = conn.cursor()
                cols = {
                    row[1]
                    for row in cur.execute("PRAGMA table_info(threads)").fetchall()
                }
                if "tokens_used" in cols:
                    id_col = "id" if "id" in cols else "''"
                    upd_col = "updated_at_ms" if "updated_at_ms" in cols else "updated_at"
                    cre_col = "created_at_ms" if "created_at_ms" in cols else "created_at"
                    rp_col = "rollout_path" if "rollout_path" in cols else "''"
                    upd_fallback = "updated_at" if "updated_at" in cols else "NULL"
                    cre_fallback = "created_at" if "created_at" in cols else "NULL"
                    query = (
                        f"SELECT {id_col}, COALESCE({upd_col}, {upd_fallback}, {cre_col}, {cre_fallback}), "
                        f"tokens_used, {rp_col} FROM threads WHERE tokens_used > 0"
                    )
                    for tid, ts, tokens_used, rollout_path in cur.execute(query).fetchall():
                        rp = str(rollout_path or "").strip()
                        if rp and os.path.isfile(rp):
                            extra_rollouts.append(rp)
                        sqlite_threads.append((str(tid or ""), ts, int(tokens_used or 0), rp))
        except Exception:
            pass

    covered_thread_ids: Set[str] = set()
    covered_rollouts: Set[str] = set()
    for rpath in _discover_rollout_files(cfg.codex_dir, extra_rollouts):
        tid, had_tok = _parse_rollout_jsonl(rpath, daily)
        if had_tok:
            covered_rollouts.add(rpath)
            if tid:
                covered_thread_ids.add(tid)

    for tid, ts, tok, rp in sqlite_threads:
        if tok <= 0 or not ts:
            continue
        if tid and tid in covered_thread_ids:
            continue
        if rp:
            try:
                if os.path.realpath(rp) in covered_rollouts:
                    continue
            except OSError:
                pass
        try:
            ts_val = float(ts)
            ts_sec = ts_val / 1000.0 if ts_val > 1e12 else ts_val
            day_key = datetime.fromtimestamp(ts_sec, tz=timezone.utc).astimezone().strftime("%Y-%m-%d")
        except (OSError, OverflowError, ValueError, TypeError):
            continue
        b = daily.setdefault(day_key, _empty_bucket())
        b["total"] += tok
        b["requests"] += 1

    return daily
