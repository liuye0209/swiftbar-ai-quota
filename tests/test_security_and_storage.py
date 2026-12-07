"""Offline tests for security redaction, TLS guards, config precedence, and storage migration."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from ai_quota.config import load_config
from ai_quota.security import (
    atomic_write_json,
    build_local_tls_context,
    collapse_home_path,
    redact_sensitive_text,
    sanitize_error_for_ui,
)
from ai_quota.storage import merge_and_save_quota_snapshot, sync_and_aggregate_token_stats


class SecurityAndStorageTests(unittest.TestCase):
    def test_atomic_write_enforces_0600_and_0700(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = os.path.join(tmp, "private_data")
            target = os.path.join(data_dir, "stats.json")
            atomic_write_json(target, {"ok": True}, mode=0o600)

            dir_mode = stat.S_IMODE(os.stat(data_dir).st_mode)
            file_mode = stat.S_IMODE(os.stat(target).st_mode)
            self.assertEqual(dir_mode, 0o700)
            self.assertEqual(file_mode, 0o600)

    def test_redaction_strips_tokens_userinfo_and_home(self) -> None:
        raw = (
            "Error calling https://alice:s3cr3t@proxy.local/api "
            "Authorization: Bearer eyJhbGciOi.secret.token "
            "csrf_token=abcDEF123456 at /Users/alice/.codex/auth.json"
        )
        redacted = redact_sensitive_text(raw, home="/Users/alice")
        self.assertNotIn("s3cr3t", redacted)
        self.assertNotIn("eyJhbGciOi", redacted)
        self.assertNotIn("abcDEF123456", redacted)
        self.assertNotIn("/Users/alice", redacted)
        self.assertIn("[REDACTED]", redacted)
        self.assertIn("~", redacted)

    def test_collapse_home_path(self) -> None:
        self.assertEqual(
            collapse_home_path("/Users/alice/.config/swiftbar-ai-quota/token_stats.json", "/Users/alice"),
            "~/.config/swiftbar-ai-quota/token_stats.json",
        )

    def test_sanitize_error_for_ui_never_leaks_credentials(self) -> None:
        exc = RuntimeError("Failed with Bearer super_secret_token_999 in /Users/bob/.gemini/oauth_creds.json")
        safe = sanitize_error_for_ui(exc, home="/Users/bob")
        self.assertNotIn("super_secret_token_999", safe)
        self.assertNotIn("/Users/bob", safe)

    def test_local_tls_refuses_non_loopback_insecure(self) -> None:
        ctx = build_local_tls_context("127.0.0.1", allow_self_signed=True)
        self.assertIsNotNone(ctx)
        with self.assertRaises(ValueError):
            build_local_tls_context("api.example.com", allow_self_signed=True)

    def test_config_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = os.path.join(tmp, "data")
            os.makedirs(data_dir)
            with open(os.path.join(data_dir, ".env"), "w", encoding="utf-8") as fh:
                fh.write("AI_QUOTA_ENABLE_CODEX=false\nAI_QUOTA_TIMEOUT_SEC=9\n")

            # .env overrides defaults
            cfg1 = load_config({"HOME": tmp, "AI_QUOTA_DATA_DIR": data_dir})
            self.assertFalse(cfg1.enable_codex)
            self.assertEqual(cfg1.timeout_sec, 9.0)

            # VAR_* overrides .env
            cfg2 = load_config({
                "HOME": tmp,
                "AI_QUOTA_DATA_DIR": data_dir,
                "VAR_ENABLE_CODEX": "true",
                "VAR_TIMEOUT_SEC": "6",
            })
            self.assertTrue(cfg2.enable_codex)
            self.assertEqual(cfg2.timeout_sec, 6.0)

            # AI_QUOTA_* overrides VAR_*
            cfg3 = load_config({
                "HOME": tmp,
                "AI_QUOTA_DATA_DIR": data_dir,
                "VAR_ENABLE_CODEX": "true",
                "AI_QUOTA_ENABLE_CODEX": "false",
            })
            self.assertFalse(cfg3.enable_codex)

    def test_legacy_stats_smooth_migration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            legacy_dir = os.path.join(tmp, ".config")
            os.makedirs(legacy_dir)
            legacy_path = os.path.join(legacy_dir, "swiftbar_token_stats.json")
            legacy_payload = {
                "version": 1,
                "daily": {
                    "2026-12-04": {
                        "total": 10000,
                        "input": 2000,
                        "output": 1000,
                        "cache_read": 7000,
                        "cache_write": 0,
                        "reasoning": 100,
                        "requests": 5,
                        "sources": {
                            "antigravity": {
                                "total": 10000,
                                "input": 2000,
                                "output": 1000,
                                "cache_read": 7000,
                                "cache_write": 0,
                                "reasoning": 100,
                                "requests": 5,
                            }
                        },
                    }
                },
            }
            with open(legacy_path, "w", encoding="utf-8") as fh:
                json.dump(legacy_payload, fh)

            cfg = load_config({
                "HOME": tmp,
                "AI_QUOTA_ENABLE_ANTIGRAVITY": "false",
                "AI_QUOTA_ENABLE_GEMINI_OAUTH": "false",
                "AI_QUOTA_ENABLE_CODEX": "false",
            })
            now_local = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)
            stats = sync_and_aggregate_token_stats(cfg, now_local)

            self.assertEqual(stats["month"]["total"], 10000)
            self.assertEqual(stats["year"]["total"], 10000)
            self.assertTrue(os.path.isfile(cfg.stats_path))
            self.assertEqual(stat.S_IMODE(os.stat(cfg.stats_path).st_mode), 0o600)

    def test_quota_snapshot_degrades_gracefully_and_stores_no_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config({"HOME": tmp})
            now_utc = datetime(2026, 12, 7, 10, 0, 0, tzinfo=timezone.utc)
            live_ag = {
                "source": "hub_secret_123.json",
                "plan_name": "Pro",
                "credits": {"available": 500, "monthly": 1000, "pct": 50.0},
                "groups": [
                    {
                        "name": "Claude / GPT",
                        "buckets": [
                            {
                                "window": "5h",
                                "display_name": "5h",
                                "pct": 80.0,
                                "reset_dt": now_utc + timedelta(hours=2),
                                "reset_str": "2h 0m",
                            }
                        ],
                    }
                ],
                "models": [],
            }
            live_codex = {
                "status": "ok",
                "plan": "Plus",
                "windows": [
                    {
                        "window": "5h",
                        "pct": 75.0,
                        "reset_dt": now_utc + timedelta(hours=3),
                        "reset_str": "3h 0m",
                    }
                ],
            }

            merge_and_save_quota_snapshot(cfg, live_ag, None, live_codex, now_utc)
            with open(cfg.quota_snapshot_path, "r", encoding="utf-8") as fh:
                raw_snap = fh.read()
            self.assertNotIn("hub_secret_123", raw_snap)
            self.assertEqual(stat.S_IMODE(os.stat(cfg.quota_snapshot_path).st_mode), 0o600)

            # Simulate transient failure 10 minutes later
            later_utc = now_utc + timedelta(minutes=10)
            ag_fb, _, codex_fb = merge_and_save_quota_snapshot(
                cfg, None, None, {"status": "error", "error": "连接超时"}, later_utc
            )
            self.assertIsNotNone(ag_fb)
            self.assertTrue(ag_fb["cached"])
            self.assertEqual(ag_fb["groups"][0]["buckets"][0]["pct"], 80.0)
            self.assertIsNotNone(codex_fb)
            self.assertEqual(codex_fb["status"], "ok")
            self.assertTrue(codex_fb["cached"])


if __name__ == "__main__":
    unittest.main()
