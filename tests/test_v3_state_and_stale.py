"""Offline tests for Phase 1: FetchResult, state_v3 migration, per-pool stale fallback, and renderer states."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from ai_quota.config import load_config
from ai_quota.providers.base import (
    ERROR_AUTH_EXPIRED,
    ERROR_NONE,
    ERROR_PARSE,
    ERROR_TRANSIENT,
    ERROR_UNAVAILABLE,
    FetchResult,
    make_error_result,
)
from ai_quota.renderer import compute_headline_summary, render_dashboard
from ai_quota.storage import (
    STATE_VERSION,
    empty_bucket,
    load_state_v3,
    reconcile_provider_results,
)


def _sample_token_stats() -> dict:
    return {
        "today_key": "2026-12-15",
        "month_prefix": "2026-12",
        "year_prefix": "2026",
        "today": empty_bucket(),
        "month": empty_bucket(),
        "year": empty_bucket(),
        "today_sources": {},
        "month_sources": {},
        "year_sources": {},
        "month_days": [],
        "year_months": [],
        "year_active_days": 0,
    }


class V3StateAndStaleTests(unittest.TestCase):
    def test_fetch_result_redacts_secrets_in_error_summary(self) -> None:
        res = make_error_result(
            provider="gemini_cli",
            error_kind=ERROR_TRANSIENT,
            raw_summary="GET https://alice:topsecret@api.local failed Bearer super_jwt_999 at /Users/alice/.gemini/oauth_creds.json",
            home="/Users/alice",
        )
        self.assertEqual(res.provider, "gemini_cli")
        self.assertIsNone(res.snapshot)
        self.assertEqual(res.error_kind, ERROR_TRANSIENT)
        self.assertNotIn("topsecret", res.error_summary)
        self.assertNotIn("super_jwt_999", res.error_summary)
        self.assertNotIn("/Users/alice", res.error_summary)
        self.assertIn("[REDACTED]", res.error_summary)

    def test_migrate_legacy_v2_and_v1_quota_snapshot_to_state_v3(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config({"HOME": tmp})
            os.makedirs(cfg.data_dir, exist_ok=True)
            saved_at = datetime(2026, 12, 15, 9, 0, 0, tzinfo=timezone.utc)
            future_reset = (saved_at + timedelta(hours=3)).isoformat(timespec="seconds")

            legacy_v2 = {
                "version": 2,
                "antigravity": {
                    "saved_at": saved_at.isoformat(timespec="seconds"),
                    "data": {
                        "plan_name": "Pro",
                        "credits": None,
                        "groups": [
                            {
                                "name": "Gemini Models",
                                "description": "",
                                "models": ["Gemini Pro"],
                                "buckets": [
                                    {
                                        "bucket_id": "gem-5h",
                                        "window": "5h",
                                        "display_name": "5h",
                                        "pct": 62.5,
                                        "reset_iso": future_reset,
                                    }
                                ],
                            }
                        ],
                        "models": [],
                    },
                },
                "codex": {
                    "saved_at": saved_at.isoformat(timespec="seconds"),
                    "data": {
                        "plan": "Plus",
                        "windows": [{"window": "5h", "pct": 70.0, "reset_iso": future_reset}],
                        "additional_pools": [],
                        "code_review_windows": [],
                    },
                },
            }
            with open(cfg.quota_snapshot_path, "w", encoding="utf-8") as fh:
                json.dump(legacy_v2, fh)

            state = load_state_v3(cfg)
            self.assertEqual(state["version"], STATE_VERSION)
            self.assertIn("antigravity", state["providers"])
            self.assertIn("codex", state["providers"])
            self.assertEqual(
                state["providers"]["antigravity"]["last_good_snapshot"]["data"]["plan_name"],
                "Pro",
            )
            self.assertEqual(
                state["providers"]["codex"]["last_good_snapshot"]["data"]["windows"][0]["pct"],
                70.0,
            )

            # Subsequent transient failure should serve migrated snapshot as stale
            now_utc = saved_at + timedelta(minutes=12)
            views, new_state = reconcile_provider_results(
                cfg,
                {
                    "antigravity": FetchResult("antigravity", None, ERROR_TRANSIENT, "连接超时"),
                    "gemini_cli": FetchResult("gemini_cli", None, ERROR_UNAVAILABLE, ""),
                    "codex": FetchResult("codex", None, ERROR_PARSE, "JSON 格式异常"),
                },
                now_utc,
            )
            self.assertEqual(views["antigravity"]["state"], "stale")
            self.assertEqual(views["antigravity"]["stale_badge"], "~12m前")
            self.assertEqual(views["antigravity"]["groups"][0]["buckets"][0]["pct"], 62.5)
            self.assertEqual(views["codex"]["state"], "stale")
            self.assertEqual(views["codex"]["windows"][0]["pct"], 70.0)
            self.assertIsNone(views["gemini_cli"])
            self.assertTrue(os.path.isfile(cfg.state_path))
            self.assertEqual(stat.S_IMODE(os.stat(cfg.state_path).st_mode), 0o600)
            # Stale failures must never append samples
            self.assertEqual(new_state["providers"]["antigravity"]["samples"], {})
            self.assertEqual(new_state["providers"]["codex"]["samples"], {})

    def test_per_pool_stale_filtering_drops_expired_reset_keeps_valid_pool(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config({"HOME": tmp})
            t0 = datetime(2026, 12, 15, 10, 0, 0, tzinfo=timezone.utc)
            snap_codex = {
                "status": "ok",
                "plan": "Plus",
                "windows": [
                    {
                        "window": "5h",
                        "pct": 40.0,
                        "reset_dt": t0 + timedelta(minutes=15),
                        "reset_str": "15m",
                        "window_sec": 18000,
                    },
                    {
                        "window": "weekly",
                        "pct": 85.0,
                        "reset_dt": t0 + timedelta(days=3),
                        "reset_str": "3d 0h",
                        "window_sec": 604800,
                    },
                ],
                "additional_pools": [],
                "code_review_windows": [],
            }
            views_ok, state1 = reconcile_provider_results(
                cfg,
                {
                    "antigravity": FetchResult("antigravity", None, ERROR_UNAVAILABLE, ""),
                    "gemini_cli": FetchResult("gemini_cli", None, ERROR_UNAVAILABLE, ""),
                    "codex": FetchResult("codex", snap_codex, ERROR_NONE, ""),
                },
                t0,
            )
            self.assertEqual(views_ok["codex"]["state"], "ok")
            # Sample recorded with used_pct = 100 - pct
            s5 = state1["providers"]["codex"]["samples"]["primary::5h"]
            self.assertEqual(len(s5), 1)
            self.assertAlmostEqual(s5[0]["used_pct"], 60.0)

            # 20 minutes later: 5h window has passed reset_at, weekly is still valid!
            t1 = t0 + timedelta(minutes=20)
            views_stale, state2 = reconcile_provider_results(
                cfg,
                {
                    "antigravity": FetchResult("antigravity", None, ERROR_UNAVAILABLE, ""),
                    "gemini_cli": FetchResult("gemini_cli", None, ERROR_UNAVAILABLE, ""),
                    "codex": FetchResult("codex", None, ERROR_TRANSIENT, "HTTP 503"),
                },
                t1,
            )
            self.assertEqual(views_stale["codex"]["state"], "stale")
            self.assertEqual(len(views_stale["codex"]["windows"]), 1)
            self.assertEqual(views_stale["codex"]["windows"][0]["window"], "weekly")
            self.assertAlmostEqual(views_stale["codex"]["windows"][0]["pct"], 85.0)
            # No new sample appended on stale
            self.assertEqual(len(state2["providers"]["codex"]["samples"]["primary::5h"]), 1)

            # 4 days later: all windows expired -> must drop old pct and mark error
            t2 = t0 + timedelta(days=4)
            views_err, _ = reconcile_provider_results(
                cfg,
                {
                    "antigravity": FetchResult("antigravity", None, ERROR_UNAVAILABLE, ""),
                    "gemini_cli": FetchResult("gemini_cli", None, ERROR_UNAVAILABLE, ""),
                    "codex": FetchResult("codex", None, ERROR_TRANSIENT, "HTTP 503"),
                },
                t2,
            )
            self.assertEqual(views_err["codex"]["state"], "error")
            self.assertNotIn("windows", views_err["codex"])

    def test_stale_ttl_exceeded_marks_error_even_when_reset_at_is_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config({"HOME": tmp, "AI_QUOTA_STALE_TTL_SEC": "600"})
            t0 = datetime(2026, 12, 15, 10, 0, 0, tzinfo=timezone.utc)
            snap_gem = {
                "buckets": [
                    {
                        "label": "gemini-2.5-pro",
                        "pool": "Gemini Pro",
                        "pct": 100.0,
                        "reset_dt": None,
                        "reset_str": "满额 · 无需重置",
                    }
                ]
            }
            reconcile_provider_results(
                cfg,
                {
                    "antigravity": FetchResult("antigravity", None, ERROR_UNAVAILABLE, ""),
                    "gemini_cli": FetchResult("gemini_cli", snap_gem, ERROR_NONE, ""),
                    "codex": FetchResult("codex", None, ERROR_UNAVAILABLE, ""),
                },
                t0,
            )

            # Within TTL (300s <= 600s) -> stale allowed when reset_at is None
            v_within, _ = reconcile_provider_results(
                cfg,
                {
                    "antigravity": FetchResult("antigravity", None, ERROR_UNAVAILABLE, ""),
                    "gemini_cli": FetchResult("gemini_cli", None, ERROR_TRANSIENT, "请求超时"),
                    "codex": FetchResult("codex", None, ERROR_UNAVAILABLE, ""),
                },
                t0 + timedelta(seconds=300),
            )
            self.assertEqual(v_within["gemini_cli"]["state"], "stale")
            self.assertEqual(v_within["gemini_cli"]["stale_badge"], "~5m前")

            # Past TTL (601s > 600s) -> must mark error
            v_expired, _ = reconcile_provider_results(
                cfg,
                {
                    "antigravity": FetchResult("antigravity", None, ERROR_UNAVAILABLE, ""),
                    "gemini_cli": FetchResult("gemini_cli", None, ERROR_TRANSIENT, "请求超时"),
                    "codex": FetchResult("codex", None, ERROR_UNAVAILABLE, ""),
                },
                t0 + timedelta(seconds=601),
            )
            self.assertEqual(v_expired["gemini_cli"]["state"], "error")

    def test_auth_expired_and_samples_ring_buffer_cap_60(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config({"HOME": tmp})
            t0 = datetime(2026, 12, 15, 8, 0, 0, tzinfo=timezone.utc)
            # Push 65 ok samples and verify ring buffer caps at 60
            state = None
            for i in range(65):
                t_i = t0 + timedelta(minutes=i)
                snap = {
                    "buckets": [
                        {
                            "label": "gemini-2.5-pro",
                            "pool": "Gemini Pro",
                            "pct": max(0.0, 100.0 - i),
                            "reset_dt": t0 + timedelta(hours=24),
                            "reset_str": "23h",
                        }
                    ]
                }
                _, state = reconcile_provider_results(
                    cfg,
                    {
                        "antigravity": FetchResult("antigravity", None, ERROR_UNAVAILABLE, ""),
                        "gemini_cli": FetchResult("gemini_cli", snap, ERROR_NONE, ""),
                        "codex": FetchResult("codex", None, ERROR_UNAVAILABLE, ""),
                    },
                    t_i,
                    state=state,
                )
            samples = state["providers"]["gemini_cli"]["samples"]["gemini-2.5-pro"]
            self.assertEqual(len(samples), 60)
            self.assertAlmostEqual(samples[0]["used_pct"], 5.0)
            self.assertAlmostEqual(samples[-1]["used_pct"], 64.0)

            # auth_expired -> reauth_required, does not append samples
            views, state_auth = reconcile_provider_results(
                cfg,
                {
                    "antigravity": FetchResult("antigravity", None, ERROR_UNAVAILABLE, ""),
                    "gemini_cli": FetchResult("gemini_cli", None, ERROR_AUTH_EXPIRED, "HTTP 401"),
                    "codex": FetchResult("codex", None, ERROR_UNAVAILABLE, ""),
                },
                t0 + timedelta(minutes=70),
                state=state,
            )
            self.assertEqual(views["gemini_cli"]["state"], "reauth_required")
            self.assertEqual(len(state_auth["providers"]["gemini_cli"]["samples"]["gemini-2.5-pro"]), 60)

    def test_renderer_displays_stale_badge_collapsed_error_and_isolates_error_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config({"HOME": tmp})
            now_local = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)
            ag_stale = {
                "source": None,
                "plan_name": "Pro",
                "credits": None,
                "groups": [
                    {
                        "name": "Gemini Models",
                        "buckets": [
                            {"window": "5h", "pct": 72.0, "reset_dt": None, "reset_str": "3h 0m"}
                        ],
                    }
                ],
                "models": [],
                "state": "stale",
                "stale": True,
                "cached": True,
                "stale_badge": "~14m前",
                "fallback_error": "连接超时",
            }
            gem_reauth = {
                "status": "reauth_required",
                "state": "reauth_required",
                "error": "HTTP 401",
                "error_kind": ERROR_AUTH_EXPIRED,
            }
            codex_err = {
                "status": "error",
                "state": "error",
                "error": "HTTP 503",
                "error_kind": ERROR_TRANSIENT,
            }
            parts, min_h = compute_headline_summary(ag_stale, gem_reauth, codex_err)
            self.assertEqual(parts, ["♊72%"])
            self.assertAlmostEqual(min_h, 72.0)

            lines = []
            render_dashboard(cfg, now_local, _sample_token_stats(), ag_stale, gem_reauth, codex_err, emit=lines.append)
            joined = "\n".join(lines)
            self.assertIn("~14m前", joined)
            self.assertIn("--⚠️ 实时拉取失败 (连接超时)", joined)
            self.assertIn("需重新授权", joined)
            self.assertIn("Codex CLI 读取失败: HTTP 503", joined)


if __name__ == "__main__":
    unittest.main()
