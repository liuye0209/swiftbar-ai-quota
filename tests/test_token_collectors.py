"""Offline sanitized tests for token collection accuracy across Antigravity, Codex, and Gemini CLI."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import stat
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from ai_quota.collectors.antigravity_tokens import collect_antigravity_daily_tokens
from ai_quota.collectors.codex_tokens import collect_codex_daily_tokens
from ai_quota.collectors.gemini_tokens import collect_gemini_cli_daily_tokens
from ai_quota.collectors.sqlite_utils import open_sqlite_readonly
from ai_quota.config import load_config
from ai_quota.storage import sync_and_aggregate_token_stats


def _encode_varint(value: int) -> bytes:
    out = bytearray()
    while True:
        chunk = value & 0x7F
        value >>= 7
        if value:
            out.append(chunk | 0x80)
        else:
            out.append(chunk)
            break
    return bytes(out)


def _pb_varint_field(field_num: int, value: int) -> bytes:
    return _encode_varint((field_num << 3) | 0) + _encode_varint(value)


def _pb_bytes_field(field_num: int, payload: bytes) -> bytes:
    return _encode_varint((field_num << 3) | 2) + _encode_varint(len(payload)) + payload


def _make_step_blob(
    ts_sec: int,
    uncached_in: int,
    output_tok: int,
    cached_in: int = 0,
    cache_create: int = 0,
    reasoning: int = 0,
    req_id: str = "",
) -> bytes:
    ts_blob = _pb_varint_field(1, ts_sec)
    usage_parts = [
        _pb_varint_field(2, uncached_in),
        _pb_varint_field(3, output_tok),
    ]
    if cache_create:
        usage_parts.append(_pb_varint_field(4, cache_create))
    if cached_in:
        usage_parts.append(_pb_varint_field(5, cached_in))
    if reasoning:
        usage_parts.append(_pb_varint_field(9, reasoning))
        usage_parts.append(_pb_varint_field(10, max(0, output_tok - reasoning)))
    if req_id:
        usage_parts.append(_pb_bytes_field(11, req_id.encode("utf-8")))
    usage_blob = b"".join(usage_parts)
    return _pb_bytes_field(8, ts_blob) + _pb_bytes_field(9, usage_blob)


class AntigravityTokenAccuracyTests(unittest.TestCase):
    def test_cleanly_closed_wal_db_without_sidecars_is_read(self) -> None:
        """WAL-mode SQLite DBs whose -wal/-shm were removed after clean close must not be skipped."""
        with tempfile.TemporaryDirectory() as tmp:
            conv_dir = os.path.join(tmp, ".gemini", "antigravity", "conversations")
            os.makedirs(conv_dir)
            db_path = os.path.join(conv_dir, "session-wal-closed.db")

            conn = sqlite3.connect(db_path)
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("CREATE TABLE steps (idx INTEGER, metadata BLOB)")
                blob = _make_step_blob(
                    ts_sec=1796700000,
                    uncached_in=1500,
                    output_tok=500,
                    cached_in=8000,
                    reasoning=200,
                    req_id="req-wal-closed-1",
                )
                conn.execute("INSERT INTO steps (idx, metadata) VALUES (0, ?)", (blob,))
                conn.commit()
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                conn.close()

            # Simulate clean Antigravity shutdown leaving WAL header in DB with no -wal/-shm
            for suf in ("-wal", "-shm"):
                sidecar = db_path + suf
                if os.path.exists(sidecar):
                    os.remove(sidecar)

            cfg = load_config({"HOME": tmp})
            daily = collect_antigravity_daily_tokens(cfg)
            self.assertEqual(len(daily), 1)
            bucket = next(iter(daily.values()))
            self.assertEqual(bucket["input"], 1500)
            self.assertEqual(bucket["cache_read"], 8000)
            self.assertEqual(bucket["output"], 500)
            self.assertEqual(bucket["reasoning"], 200)
            self.assertEqual(bucket["total"], 10000)
            self.assertEqual(bucket["requests"], 1)

    def test_active_wal_without_shm_includes_wal_frames(self) -> None:
        """WAL DB with uncommitted frames in -wal and missing -shm must include the -wal rows."""
        with tempfile.TemporaryDirectory() as tmp:
            src_dir = os.path.join(tmp, "src")
            conv_dir = os.path.join(tmp, ".gemini", "antigravity", "conversations")
            os.makedirs(src_dir)
            os.makedirs(conv_dir)

            src_db = os.path.join(src_dir, "live.db")
            conn = sqlite3.connect(src_db)
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA wal_autocheckpoint=0")
                conn.execute("CREATE TABLE steps (idx INTEGER, metadata BLOB)")
                b1 = _make_step_blob(1796700000, 1000, 200, cached_in=3000, req_id="r-1")
                conn.execute("INSERT INTO steps (idx, metadata) VALUES (0, ?)", (b1,))
                conn.commit()
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

                # Insert second row that stays inside -wal only
                b2 = _make_step_blob(1796700060, 2000, 400, cached_in=5000, req_id="r-2")
                conn.execute("INSERT INTO steps (idx, metadata) VALUES (1, ?)", (b2,))
                conn.commit()

                # Copy DB + -wal (without -shm) into target conversation dir before closing writer
                dst_db = os.path.join(conv_dir, "session-wal-only.db")
                shutil.copy2(src_db, dst_db)
                shutil.copy2(src_db + "-wal", dst_db + "-wal")
            finally:
                conn.close()

            cfg = load_config({"HOME": tmp})
            daily = collect_antigravity_daily_tokens(cfg)
            self.assertEqual(len(daily), 1)
            bucket = next(iter(daily.values()))
            self.assertEqual(bucket["requests"], 2)
            self.assertEqual(bucket["total"], (1000 + 200 + 3000) + (2000 + 400 + 5000))

    def test_idless_records_deduplicated_across_backup_root(self) -> None:
        """Usage entries lacking request IDs must not double-count across primary & backup roots."""
        with tempfile.TemporaryDirectory() as tmp:
            conv_main = os.path.join(tmp, ".gemini", "antigravity", "conversations")
            conv_bak = os.path.join(tmp, ".gemini", "antigravity-backup", "conversations")
            os.makedirs(conv_main)
            os.makedirs(conv_bak)

            blob = _make_step_blob(1796700000, 600, 150, cached_in=1250, req_id="")
            for d in (conv_main, conv_bak):
                p = os.path.join(d, "conv-no-id.db")
                c = sqlite3.connect(p)
                try:
                    c.execute("CREATE TABLE steps (idx INTEGER, metadata BLOB)")
                    c.execute("INSERT INTO steps (idx, metadata) VALUES (0, ?)", (blob,))
                    c.commit()
                finally:
                    c.close()

            cfg = load_config({"HOME": tmp})
            daily = collect_antigravity_daily_tokens(cfg)
            bucket = next(iter(daily.values()))
            self.assertEqual(bucket["requests"], 1)
            self.assertEqual(bucket["total"], 2000)
            # Positional dedup key in scan_cache must hash filename and never persist raw DB basename
            with open(cfg.scan_cache_path, "r", encoding="utf-8") as fh:
                self.assertNotIn("conv-no-id", fh.read())

    def test_sqlite_temp_wal_copy_is_0600_and_cleaned_up_on_exception(self) -> None:
        """Temp WAL fallback dir uses 0700/0600 perms and cleans up completely even when caller raises."""
        with tempfile.TemporaryDirectory() as tmp:
            src_db = os.path.join(tmp, "active_wal.db")
            conn = sqlite3.connect(src_db)
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA wal_autocheckpoint=0")
                conn.execute("CREATE TABLE t (x INTEGER)")
                conn.execute("INSERT INTO t VALUES (1)")
                conn.commit()
                # Force non-empty -wal without closing writer before copying
                target_dir = os.path.join(tmp, "ro_case")
                os.makedirs(target_dir)
                target_db = os.path.join(target_dir, "copy.db")
                shutil.copy2(src_db, target_db)
                shutil.copy2(src_db + "-wal", target_db + "-wal")
            finally:
                conn.close()

            real_connect = sqlite3.connect
            real_tempdir_cls = tempfile.TemporaryDirectory
            created_dirs = []

            class _TrackingTempDir(real_tempdir_cls):
                def __init__(self, *args, **kwargs):
                    super().__init__(*args, **kwargs)
                    created_dirs.append(self.name)

            call_count = [0]

            def _flaky_first_connect(*args, **kwargs):
                call_count[0] += 1
                if call_count[0] == 1:
                    raise sqlite3.OperationalError("unable to open database file")
                return real_connect(*args, **kwargs)

            with mock.patch(
                "ai_quota.collectors.sqlite_utils.sqlite3.connect",
                side_effect=_flaky_first_connect,
            ), mock.patch(
                "ai_quota.collectors.sqlite_utils.tempfile.TemporaryDirectory",
                _TrackingTempDir,
            ):
                with self.assertRaisesRegex(RuntimeError, "simulated caller failure"):
                    with open_sqlite_readonly(target_db) as ro_conn:
                        self.assertEqual(len(created_dirs), 1)
                        td_path = created_dirs[0]
                        self.assertEqual(stat.S_IMODE(os.stat(td_path).st_mode), 0o700)
                        snap_file = os.path.join(td_path, "snapshot.sqlite")
                        self.assertEqual(stat.S_IMODE(os.stat(snap_file).st_mode), 0o600)
                        rows = ro_conn.execute("SELECT x FROM t").fetchall()
                        self.assertEqual(rows, [(1,)])
                        raise RuntimeError("simulated caller failure")

            # After exception exits context manager, temporary directory must be completely removed
            self.assertEqual(len(created_dirs), 1)
            self.assertFalse(os.path.exists(created_dirs[0]))

    def test_transient_db_read_error_preserves_cached_candidates(self) -> None:
        """A transient read error on a modified DB should fall back to cached candidates."""
        with tempfile.TemporaryDirectory() as tmp:
            conv_dir = os.path.join(tmp, ".gemini", "antigravity", "conversations")
            os.makedirs(conv_dir)
            db_path = os.path.join(conv_dir, "conv-cached.db")
            blob = _make_step_blob(1796700000, 1000, 300, cached_in=2000, req_id="req-c1")
            c = sqlite3.connect(db_path)
            try:
                c.execute("CREATE TABLE steps (idx INTEGER, metadata BLOB)")
                c.execute("INSERT INTO steps (idx, metadata) VALUES (0, ?)", (blob,))
                c.commit()
            finally:
                c.close()

            cfg = load_config({"HOME": tmp})
            first = collect_antigravity_daily_tokens(cfg)
            self.assertEqual(next(iter(first.values()))["total"], 3300)

            # Bump mtime so fingerprint misses cache, then simulate transient SQLite lock error
            st = os.stat(db_path)
            os.utime(db_path, (st.st_atime + 10, st.st_mtime + 10))
            with mock.patch(
                "ai_quota.collectors.antigravity_tokens.read_antigravity_db_candidates",
                side_effect=sqlite3.OperationalError("database is locked"),
            ):
                second = collect_antigravity_daily_tokens(cfg)
            self.assertEqual(len(second), 1)
            self.assertEqual(next(iter(second.values()))["total"], 3300)


class CodexTokenAccuracyTests(unittest.TestCase):
    def test_wal_state_db_and_numeric_version_selection(self) -> None:
        """Codex collector reads cleanly-closed WAL state DBs and prefers state_10 over state_9."""
        with tempfile.TemporaryDirectory() as tmp:
            codex_dir = os.path.join(tmp, ".codex")
            os.makedirs(codex_dir)

            for ver, tokens in ((9, 1111), (10, 4500)):
                p = os.path.join(codex_dir, f"state_{ver}.sqlite")
                c = sqlite3.connect(p)
                try:
                    c.execute("PRAGMA journal_mode=WAL")
                    c.execute(
                        "CREATE TABLE threads (id TEXT, created_at INTEGER, updated_at INTEGER, tokens_used INTEGER, rollout_path TEXT)"
                    )
                    c.execute(
                        "INSERT INTO threads VALUES (?, ?, ?, ?, ?)",
                        (f"th-{ver}", 1796700000, 1796700100, tokens, ""),
                    )
                    c.commit()
                    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                finally:
                    c.close()
                for suf in ("-wal", "-shm"):
                    if os.path.exists(p + suf):
                        os.remove(p + suf)

            cfg = load_config({"HOME": tmp})
            daily = collect_codex_daily_tokens(cfg)
            self.assertEqual(len(daily), 1)
            bucket = next(iter(daily.values()))
            self.assertEqual(bucket["total"], 4500)
            self.assertEqual(bucket["requests"], 1)

    def test_rollout_jsonl_breakdown_dedup_and_sqlite_fallback(self) -> None:
        """Codex rollout JSONL subtracts cached from input, deduplicates rate-limit repeats, and avoids double-counting state DB threads."""
        with tempfile.TemporaryDirectory() as tmp:
            codex_dir = os.path.join(tmp, ".codex")
            sess_dir = os.path.join(codex_dir, "sessions", "2026", "12", "08")
            os.makedirs(sess_dir)

            rollout_path = os.path.join(sess_dir, "rollout-2026-12-08T10-00-00-thread-aaa.jsonl")
            events = [
                {
                    "timestamp": "2026-12-08T02:00:00Z",
                    "type": "session_meta",
                    "payload": {"id": "thread-aaa"},
                },
                # Turn 1: input_tokens=5000 (incl. 3000 cached), output=600 (incl. 200 reasoning), total=5600
                {
                    "timestamp": "2026-12-08T02:01:00Z",
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {
                            "total_token_usage": {
                                "input_tokens": 5000,
                                "cached_input_tokens": 3000,
                                "output_tokens": 600,
                                "reasoning_output_tokens": 200,
                                "total_tokens": 5600,
                            },
                            "last_token_usage": {
                                "input_tokens": 5000,
                                "cached_input_tokens": 3000,
                                "output_tokens": 600,
                                "reasoning_output_tokens": 200,
                                "total_tokens": 5600,
                            },
                        },
                    },
                },
                # Rate-limit refresh duplicate: identical total_token_usage -> MUST NOT be double-counted!
                {
                    "timestamp": "2026-12-08T02:01:05Z",
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {
                            "total_token_usage": {
                                "input_tokens": 5000,
                                "cached_input_tokens": 3000,
                                "output_tokens": 600,
                                "reasoning_output_tokens": 200,
                                "total_tokens": 5600,
                            },
                            "last_token_usage": {
                                "input_tokens": 5000,
                                "cached_input_tokens": 3000,
                                "output_tokens": 600,
                                "reasoning_output_tokens": 200,
                                "total_tokens": 5600,
                            },
                        },
                    },
                },
                # Turn 2: +4000 input (incl. 3500 cached -> 500 uncached), +400 output (100 reasoning), +4400 total
                {
                    "timestamp": "2026-12-08T02:05:00Z",
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {
                            "total_token_usage": {
                                "input_tokens": 9000,
                                "cached_input_tokens": 6500,
                                "output_tokens": 1000,
                                "reasoning_output_tokens": 300,
                                "total_tokens": 10000,
                            },
                            "last_token_usage": {
                                "input_tokens": 4000,
                                "cached_input_tokens": 3500,
                                "output_tokens": 400,
                                "reasoning_output_tokens": 100,
                                "total_tokens": 4400,
                            },
                        },
                    },
                },
            ]
            with open(rollout_path, "w", encoding="utf-8") as fh:
                for ev in events:
                    fh.write(json.dumps(ev) + "\n")

            # Also create state_5.sqlite containing BOTH thread-aaa (already in rollout!) and thread-bbb (no rollout)
            state_db = os.path.join(codex_dir, "state_5.sqlite")
            c = sqlite3.connect(state_db)
            try:
                c.execute(
                    "CREATE TABLE threads (id TEXT, created_at INTEGER, updated_at INTEGER, tokens_used INTEGER, rollout_path TEXT)"
                )
                ts_same_day = int(datetime(2026, 12, 8, 2, 10, 0, tzinfo=timezone.utc).timestamp())
                c.execute(
                    "INSERT INTO threads VALUES (?, ?, ?, ?, ?)",
                    ("thread-aaa", ts_same_day, ts_same_day, 10000, rollout_path),
                )
                c.execute(
                    "INSERT INTO threads VALUES (?, ?, ?, ?, ?)",
                    ("thread-bbb", ts_same_day, ts_same_day, 2500, ""),
                )
                c.commit()
            finally:
                c.close()

            cfg = load_config({"HOME": tmp})
            daily = collect_codex_daily_tokens(cfg)
            self.assertEqual(len(daily), 1)
            bucket = next(iter(daily.values()))
            # Rollout thread-aaa: uncached_in=2500, cache_read=6500, output=1000, reasoning=300, total=10000, reqs=2
            # Plus fallback thread-bbb: total=2500, reqs=1
            self.assertEqual(bucket["input"], 2500)
            self.assertEqual(bucket["cache_read"], 6500)
            self.assertEqual(bucket["output"], 1000)
            self.assertEqual(bucket["reasoning"], 300)
            self.assertEqual(bucket["total"], 12500)
            self.assertEqual(bucket["requests"], 3)


class GeminiTokenAccuracyTests(unittest.TestCase):
    def test_json_session_does_not_double_count_cached_and_includes_thoughts_in_output(self) -> None:
        """Gemini CLI tokens.input includes cached; tokens.output excludes thoughts."""
        with tempfile.TemporaryDirectory() as tmp:
            chats_dir = os.path.join(tmp, ".gemini", "tmp", "proj-a", "chats")
            os.makedirs(chats_dir)
            chat_path = os.path.join(chats_dir, "session-1.json")
            payload = {
                "sessionId": "s-1",
                "messages": [
                    {
                        "id": "m-1",
                        "type": "gemini",
                        "timestamp": "2026-12-08T03:00:00Z",
                        "tokens": {
                            "input": 10000,    # promptTokenCount (includes 8000 cached)
                            "output": 500,     # candidatesTokenCount (excludes 300 thoughts)
                            "cached": 8000,    # cachedContentTokenCount
                            "thoughts": 300,   # thoughtsTokenCount
                            "tool": 200,       # toolUsePromptTokenCount
                            "total": 11000,    # 10000 + 500 + 300 + 200
                        },
                    }
                ],
            }
            with open(chat_path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)

            cfg = load_config({"HOME": tmp})
            daily = collect_gemini_cli_daily_tokens(cfg)
            self.assertEqual(len(daily), 1)
            bucket = next(iter(daily.values()))
            # Uncached input = (10000 - 8000) + 200 tool = 2200; cache_read = 8000; output = 500 + 300 = 800; total = 11000
            self.assertEqual(bucket["input"], 2200)
            self.assertEqual(bucket["cache_read"], 8000)
            self.assertEqual(bucket["output"], 800)
            self.assertEqual(bucket["reasoning"], 300)
            self.assertEqual(bucket["total"], 11000)
            self.assertEqual(bucket["requests"], 1)

    def test_jsonl_session_discovered_and_deduplicated_by_message_id(self) -> None:
        """Modern Gemini CLI .jsonl sessions with $set updates and repeated message IDs are parsed cleanly."""
        with tempfile.TemporaryDirectory() as tmp:
            chats_dir = os.path.join(tmp, ".gemini", "tmp", "project", "chats")
            os.makedirs(chats_dir)
            jsonl_path = os.path.join(chats_dir, "session-2026-12-08T04-00.jsonl")
            lines = [
                {"sessionId": "s-jsonl", "kind": "main", "startTime": "2026-12-08T04:00:00Z"},
                {"id": "u-1", "type": "user", "timestamp": "2026-12-08T04:00:01Z", "content": "hi"},
                {
                    "id": "g-1",
                    "type": "gemini",
                    "timestamp": "2026-12-08T04:00:05Z",
                    "tokens": {"input": 4000, "cached": 3000, "output": 100, "thoughts": 50, "total": 4150},
                },
                # Updated record for same message id g-1 (must replace, not add!)
                {
                    "id": "g-1",
                    "type": "gemini",
                    "timestamp": "2026-12-08T04:00:06Z",
                    "tokens": {"input": 4000, "cached": 3000, "output": 200, "thoughts": 100, "total": 4300},
                },
                {"$set": {"lastUpdated": "2026-12-08T04:00:07Z"}},
            ]
            with open(jsonl_path, "w", encoding="utf-8") as fh:
                for line in lines:
                    fh.write(json.dumps(line) + "\n")

            cfg = load_config({"HOME": tmp})
            daily = collect_gemini_cli_daily_tokens(cfg)
            self.assertEqual(len(daily), 1)
            bucket = next(iter(daily.values()))
            self.assertEqual(bucket["input"], 1000)
            self.assertEqual(bucket["cache_read"], 3000)
            self.assertEqual(bucket["output"], 300)
            self.assertEqual(bucket["reasoning"], 100)
            self.assertEqual(bucket["total"], 4300)
            self.assertEqual(bucket["requests"], 1)


class StorageMigrationReconcileTests(unittest.TestCase):
    def test_v1_overcounted_bucket_is_reconciled_while_deleted_history_is_preserved(self) -> None:
        """Upgrading from v1 token_stats fixes overcounted live buckets without erasing deleted historical days."""
        with tempfile.TemporaryDirectory() as tmp:
            chats_dir = os.path.join(tmp, ".gemini", "tmp", "proj", "chats")
            os.makedirs(chats_dir)
            with open(os.path.join(chats_dir, "session-today.json"), "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "messages": [
                            {
                                "id": "m1",
                                "timestamp": "2026-12-08T04:00:00Z",
                                "tokens": {
                                    "input": 10000,
                                    "cached": 8000,
                                    "output": 500,
                                    "thoughts": 300,
                                    "total": 10800,
                                },
                            }
                        ]
                    },
                    fh,
                )

            cfg = load_config({
                "HOME": tmp,
                "AI_QUOTA_ENABLE_ANTIGRAVITY": "false",
                "AI_QUOTA_ENABLE_CODEX": "false",
                "AI_QUOTA_ENABLE_GEMINI_OAUTH": "true",
            })
            os.makedirs(cfg.data_dir, exist_ok=True)
            today_key = datetime(2026, 12, 8, 4, 0, 0, tzinfo=timezone.utc).astimezone().strftime("%Y-%m-%d")
            # Seed a v1 token_stats.json with an inflated (cached double-counted) today + an older deleted day
            with open(cfg.stats_path, "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "version": 1,
                        "daily": {
                            "2026-12-01": {
                                "total": 9999,
                                "input": 5000,
                                "output": 1000,
                                "cache_read": 3999,
                                "cache_write": 0,
                                "reasoning": 0,
                                "requests": 2,
                                "sources": {
                                    "gemini_cli": {
                                        "total": 9999,
                                        "input": 5000,
                                        "output": 1000,
                                        "cache_read": 3999,
                                        "cache_write": 0,
                                        "reasoning": 0,
                                        "requests": 2,
                                    }
                                },
                            },
                            today_key: {
                                "total": 18500,  # old double-counted cached total
                                "input": 10000,
                                "output": 500,
                                "cache_read": 8000,
                                "cache_write": 0,
                                "reasoning": 300,
                                "requests": 1,
                                "sources": {
                                    "gemini_cli": {
                                        "total": 18500,
                                        "input": 10000,
                                        "output": 500,
                                        "cache_read": 8000,
                                        "cache_write": 0,
                                        "reasoning": 300,
                                        "requests": 1,
                                    }
                                },
                            },
                        },
                    },
                    fh,
                )

            now_local = datetime(2026, 12, 8, 4, 30, 0, tzinfo=timezone.utc).astimezone()
            stats = sync_and_aggregate_token_stats(cfg, now_local)
            # Today's inflated v1 total (18,500) must be corrected to 10,800
            self.assertEqual(stats["today"]["total"], 10800)
            self.assertEqual(stats["today"]["input"], 2000)
            # Deleted historical day (2026-12-01: 9,999) must still be preserved in month total
            self.assertEqual(stats["month"]["total"], 10800 + 9999)


if __name__ == "__main__":
    unittest.main()
