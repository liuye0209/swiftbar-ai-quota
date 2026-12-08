"""Gemini CLI local chat session JSON / JSONL token collector."""

from __future__ import annotations

import glob
import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from ..config import Config
from ..formatting import TOKEN_FIELDS, parse_iso_utc


def _empty_bucket() -> Dict[str, int]:
    return {k: 0 for k in TOKEN_FIELDS}


def _discover_chat_files(pattern: str) -> List[str]:
    patterns = [pattern]
    if pattern.endswith(".json"):
        patterns.append(pattern + "l")
    found: List[str] = []
    seen = set()
    for pat in patterns:
        for path in sorted(glob.glob(pat)):
            try:
                canon = os.path.realpath(path)
            except OSError:
                canon = path
            if canon not in seen and os.path.isfile(canon):
                seen.add(canon)
                found.append(canon)
    return found


def _normalize_gemini_tokens(toks: Dict[str, Any]) -> Optional[Tuple[int, int, int, int, int]]:
    """
    Convert Gemini CLI tokens dict to canonical non-overlapping fields:
    (uncached_input, cache_read, output_incl_thoughts, reasoning, total).

    In Gemini API usageMetadata (recorded by Gemini CLI):
      - `input` (promptTokenCount) includes `cached` (cachedContentTokenCount).
      - `output` (candidatesTokenCount) excludes `thoughts` (thoughtsTokenCount).
      - `tool` (toolUsePromptTokenCount) is extra prompt input from tool payloads.
      - `total` (totalTokenCount) = input + output + thoughts + tool.
    """
    inp = max(0, int(toks.get("input", 0) or 0))
    out = max(0, int(toks.get("output", 0) or 0))
    cached = max(0, int(toks.get("cached", 0) or 0))
    thoughts = max(0, int(toks.get("thoughts", 0) or 0))
    tool = max(0, int(toks.get("tool", 0) or 0))
    total = max(0, int(toks.get("total", 0) or 0))

    # Avoid double-counting cached tokens when input already includes cached
    if cached > 0 and inp >= cached and (total == 0 or total < inp + cached + out):
        uncached_in = inp - cached
    else:
        uncached_in = inp
    uncached_in += tool

    # Canonical output includes reasoning/thoughts (matching Antigravity & renderer schema)
    if thoughts > 0 and (
        total == 0 or out < thoughts or total >= uncached_in + cached + out + thoughts
    ):
        output_total = out + thoughts
        reasoning = thoughts
    else:
        output_total = out
        reasoning = min(out, thoughts)

    comp = uncached_in + cached + output_total
    final_total = max(total, comp)
    if final_total <= 0:
        return None
    return uncached_in, cached, output_total, reasoning, final_total


def _extract_messages_from_file(path: str) -> List[Dict[str, Any]]:
    if path.endswith(".jsonl"):
        by_id: Dict[str, Dict[str, Any]] = {}
        order: List[str] = []
        anon: List[Dict[str, Any]] = []
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                if "$set" in obj and isinstance(obj["$set"], dict):
                    patch = obj["$set"]
                    target_id = patch.get("id") or obj.get("id")
                    if isinstance(target_id, str) and target_id in by_id:
                        by_id[target_id].update(patch)
                    elif isinstance(patch.get("tokens"), dict):
                        anon.append(patch)
                    continue
                msg_id = obj.get("id")
                if isinstance(msg_id, str) and msg_id:
                    if msg_id not in by_id:
                        order.append(msg_id)
                        by_id[msg_id] = dict(obj)
                    else:
                        by_id[msg_id].update(obj)
                elif isinstance(obj.get("tokens"), dict):
                    anon.append(obj)
        return [by_id[mid] for mid in order] + anon

    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        data = json.load(fh)
    messages = data.get("messages") if isinstance(data, dict) else None
    if not isinstance(messages, list):
        return []
    return [m for m in messages if isinstance(m, dict)]


def collect_gemini_cli_daily_tokens(cfg: Config) -> Dict[str, Dict[str, int]]:
    """Read token usage from Gemini CLI chat session JSON / JSONL files (if present)."""
    if not cfg.enable_gemini_oauth:
        return {}
    files = _discover_chat_files(cfg.gemini_chats_glob)
    if not files:
        return {}
    daily: Dict[str, Dict[str, int]] = {}
    for path in files:
        try:
            messages = _extract_messages_from_file(path)
            if not messages:
                continue
            fallback_day = datetime.fromtimestamp(
                os.path.getmtime(path), tz=timezone.utc
            ).astimezone().strftime("%Y-%m-%d")
            for msg in messages:
                toks = msg.get("tokens")
                if not isinstance(toks, dict):
                    continue
                normalized = _normalize_gemini_tokens(toks)
                if normalized is None:
                    continue
                uncached_in, cached, output_total, reasoning, total = normalized
                dt = parse_iso_utc(msg.get("timestamp"))
                day_key = dt.astimezone().strftime("%Y-%m-%d") if dt else fallback_day
                b = daily.setdefault(day_key, _empty_bucket())
                b["input"] += uncached_in
                b["output"] += output_total
                b["cache_read"] += cached
                b["reasoning"] += reasoning
                b["total"] += total
                b["requests"] += 1
        except Exception:
            continue
    return daily
