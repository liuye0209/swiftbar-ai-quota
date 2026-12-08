"""Offline sanitized tests for quota pool mapping, bottleneck calculation, window labels, and rendering."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from ai_quota.config import load_config
from ai_quota.formatting import group_icon_and_short, pick_group_headline_pct, window_label
from ai_quota.providers.antigravity_quota import fetch_antigravity_quota
from ai_quota.providers.codex_quota import fetch_codex_quota
from ai_quota.providers.gemini_quota import fetch_gemini_oauth_quota
from ai_quota.renderer import compute_headline_summary, render_dashboard
from ai_quota.storage import empty_bucket, merge_and_save_quota_snapshot


class _FakeHTTPResponse:
    def __init__(self, payload: dict) -> None:
        self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, *_args) -> bool:
        return False


class QuotaPoolFormattingTests(unittest.TestCase):
    def test_pick_group_headline_pct_uses_bottleneck_window(self) -> None:
        """Multi-window pools must use min(5h, weekly), not ignore low weekly remaining."""
        group = {
            "name": "Claude and GPT models",
            "buckets": [
                {"window": "5h", "pct": 100.0},
                {"window": "weekly", "pct": 25.0},
            ],
        }
        self.assertAlmostEqual(pick_group_headline_pct(group), 25.0)

        group_5h_lower = {
            "name": "Gemini Models",
            "buckets": [
                {"window": "5h", "pct": 12.5},
                {"window": "weekly", "pct": 70.0},
            ],
        }
        self.assertAlmostEqual(pick_group_headline_pct(group_5h_lower), 12.5)

    def test_group_icon_and_short_preserves_split_pools(self) -> None:
        """Separate Gemini Pro / Flash or Claude / GPT pools must keep distinct names."""
        self.assertEqual(group_icon_and_short("Gemini Models"), ("♊", "Gemini"))
        self.assertEqual(group_icon_and_short("Gemini Pro Models")[1], "Gemini Pro")
        self.assertEqual(group_icon_and_short("Gemini Flash Models")[1], "Gemini Flash")
        self.assertEqual(group_icon_and_short("Claude and GPT models"), ("🤖", "Claude / GPT"))
        self.assertEqual(group_icon_and_short("Claude Models")[1], "Claude")
        self.assertEqual(group_icon_and_short("GPT Models")[1], "GPT")

    def test_window_label_supports_dynamic_windows(self) -> None:
        self.assertEqual(window_label("5h"), "5h 滚动")
        self.assertEqual(window_label("weekly"), "7d 周额")
        self.assertIn("日", window_label("daily"))
        self.assertIn("月", window_label("monthly"))


class AntigravityQuotaPoolTests(unittest.TestCase):
    def test_grouped_models_collapse_thinking_levels_and_normalize_full_reset(self) -> None:
        """Thinking-level variants collapse via groupedModels, and 100% rolling models show full/no-reset."""
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config({"HOME": tmp})
            now = datetime(2026, 1, 10, 12, 0, 0, tzinfo=timezone.utc)
            fake_status = {
                "userStatus": {
                    "planStatus": {
                        "planInfo": {"planName": "Pro", "monthlyPromptCredits": 500},
                        "availablePromptCredits": 450,
                    },
                    "cascadeModelConfigData": {
                        "groupedModels": {
                            "gemini-4-neon": {
                                "displayName": "Gemini 4 Neon",
                                "supportedThinkingLevels": [
                                    {"thinkingSuffix": "low", "thinkingDisplayName": "Low"},
                                    {"thinkingSuffix": "high", "thinkingDisplayName": "High"},
                                ],
                            },
                            "claude-opus-5-5": {
                                "displayName": "Claude Opus 5.5",
                                "supportedThinkingLevels": [
                                    {"thinkingSuffix": "low", "thinkingDisplayName": "Low"},
                                    {"thinkingSuffix": "high", "thinkingDisplayName": "High"},
                                ],
                            },
                        },
                        "clientModelConfigs": [
                            {
                                "label": "Gemini 4 Neon (Low)",
                                "modelId": "gemini-4-neon-low",
                                "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M1"},
                                "quotaInfo": {"remainingFraction": 0.75, "resetTime": "2026-01-10T15:00:00Z"},
                            },
                            {
                                "label": "Gemini 4 Neon (High)",
                                "modelId": "gemini-4-neon-high",
                                "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M2"},
                                "quotaInfo": {"remainingFraction": 0.75, "resetTime": "2026-01-10T15:00:00Z"},
                            },
                            {
                                "label": "Orchestrator (Neon)",
                                "modelId": "gemini-pro-orchestrator-neon",
                                "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M3"},
                                "quotaInfo": {"remainingFraction": 0.75, "resetTime": "2026-01-10T15:00:00Z"},
                            },
                            {
                                "label": "Claude Opus 5.5 (Low)",
                                "modelId": "claude-opus-5-5-low",
                                "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M4"},
                                "quotaInfo": {"remainingFraction": 1.0, "resetTime": "2026-01-10T17:00:00Z"},
                            },
                            {
                                "label": "Claude Opus 5.5 (High)",
                                "modelId": "claude-opus-5-5-high",
                                "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M5"},
                                "quotaInfo": {"remainingFraction": 1.0, "resetTime": "2026-01-10T17:00:00Z"},
                            },
                        ],
                    },
                }
            }
            fake_summary = {
                "response": {
                    "groups": [
                        {
                            "displayName": "Gemini Models",
                            "description": "Models within this group: Gemini 4 Neon, Orchestrator (Neon)",
                            "buckets": [
                                {
                                    "bucketId": "gemini-weekly",
                                    "displayName": "Weekly Limit Remaining",
                                    "window": "weekly",
                                    "remainingFraction": 0.68,
                                    "resetTime": "2026-01-15T12:00:00Z",
                                },
                                {
                                    "bucketId": "gemini-5h",
                                    "displayName": "Five Hour Limit Remaining",
                                    "window": "5h",
                                    "remainingFraction": 0.75,
                                    "resetTime": "2026-01-10T15:00:00Z",
                                },
                            ],
                        },
                        {
                            "displayName": "Claude and GPT models",
                            "description": "Models within this group: Claude Opus 5.5",
                            "buckets": [
                                {
                                    "bucketId": "3p-weekly",
                                    "displayName": "Weekly Limit Remaining",
                                    "window": "weekly",
                                    "remainingFraction": 0.25,
                                    "resetTime": "2026-01-14T12:00:00Z",
                                },
                                {
                                    "bucketId": "3p-5h",
                                    "displayName": "Five Hour Limit Remaining",
                                    "window": "5h",
                                    "remainingFraction": 1.0,
                                },
                            ],
                        },
                    ]
                }
            }

            with mock.patch(
                "ai_quota.providers.antigravity_quota.discover_antigravity_candidates",
                return_value=[(12345, "tok", False, "hub_1.json")],
            ), mock.patch(
                "ai_quota.providers.antigravity_quota.http_post_json",
                side_effect=[fake_status, fake_summary],
            ):
                res = fetch_antigravity_quota(cfg, now)

            self.assertIsNotNone(res)
            # 5 raw configs should collapse into 3 logical models: Gemini 4 Neon, Orchestrator (Neon), Claude Opus 5.5
            labels = [m["label"] for m in res["models"]]
            self.assertEqual(labels, ["Gemini 4 Neon", "Orchestrator (Neon)", "Claude Opus 5.5"])
            # 100% Claude model rolling resetTime must normalize to full/no-reset
            claude_m = res["models"][2]
            self.assertEqual(claude_m["pct"], 100.0)
            self.assertIsNone(claude_m["reset_dt"])
            self.assertEqual(claude_m["reset_str"], "满额 · 无需重置")
            # Pool attribution derived from upstream summary groups
            self.assertEqual(res["models"][0]["pool"], "Gemini Models")
            self.assertEqual(res["models"][1]["pool"], "Gemini Models")
            self.assertEqual(res["models"][2]["pool"], "Claude and GPT models")
            # Upstream group member list preserved
            self.assertEqual(res["groups"][0]["models"], ["Gemini 4 Neon", "Orchestrator (Neon)"])

            # Headline summary uses bottleneck percentages (68% and 25%, NOT 75% and 100%)
            parts, min_h = compute_headline_summary(res, None, None)
            self.assertEqual(parts, ["♊68%", "🤖25%"])
            self.assertAlmostEqual(min_h, 25.0, places=1)

    def test_fallback_pool_synthesis_handles_orchestrator_gpt_split_gemini_and_unknown(self) -> None:
        """When RetrieveUserQuotaSummary is unavailable, models synthesize accurate pools without dropping Orchestrator/GPT/Other."""
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config({"HOME": tmp})
            now = datetime(2026, 1, 10, 12, 0, 0, tzinfo=timezone.utc)
            fake_status = {
                "userStatus": {
                    "planStatus": {"planInfo": {"planName": "Pro"}},
                    "cascadeModelConfigData": {
                        "clientModelConfigs": [
                            {
                                "label": "Gemini 3 Pro",
                                "modelId": "gemini-3-pro",
                                "quotaInfo": {"remainingFraction": 0.40, "resetTime": "2026-01-10T14:00:00Z"},
                            },
                            {
                                "label": "Orchestrator (Neon)",
                                "modelId": "gemini-pro-orchestrator-neon",
                                "quotaInfo": {"remainingFraction": 0.40, "resetTime": "2026-01-10T14:00:00Z"},
                            },
                            {
                                "label": "Gemini 3 Flash",
                                "modelId": "gemini-3-flash",
                                "quotaInfo": {"remainingFraction": 0.90, "resetTime": "2026-01-10T15:00:00Z"},
                            },
                            {
                                "label": "GPT-OSS 120B",
                                "modelId": "gpt-oss-120b-medium",
                                "quotaInfo": {"remainingFraction": 0.60, "resetTime": "2026-01-10T16:00:00Z"},
                            },
                            {
                                "label": "Nova Experimental",
                                "modelId": "nova-exp-1",
                                "quotaInfo": {"remainingFraction": 0.50, "resetTime": "2026-01-10T16:00:00Z"},
                            },
                        ]
                    },
                }
            }
            with mock.patch(
                "ai_quota.providers.antigravity_quota.discover_antigravity_candidates",
                return_value=[(12345, "tok", False, "hub_1.json")],
            ), mock.patch(
                "ai_quota.providers.antigravity_quota.http_post_json",
                side_effect=[fake_status, RuntimeError("summary unavailable")],
            ):
                res = fetch_antigravity_quota(cfg, now)

            self.assertIsNotNone(res)
            group_names = [g["name"] for g in res["groups"]]
            # Gemini Pro (with Orchestrator) and Gemini Flash have distinct quotas -> kept separate!
            self.assertIn("Gemini Pro", group_names)
            self.assertIn("Gemini Flash", group_names)
            # GPT-OSS and unknown Nova model are NOT dropped!
            self.assertIn("GPT", group_names)
            self.assertIn("Nova Experimental", group_names)

            # Menu bar headline disambiguates colliding Gemini Pro / Gemini Flash pools
            parts, min_h = compute_headline_summary(res, None, None)
            joined = " ".join(parts)
            self.assertIn("40%", joined)
            self.assertIn("90%", joined)
            self.assertIn("60%", joined)
            self.assertIn("50%", joined)
            self.assertNotEqual(parts[0].split("%")[0], parts[1].split("%")[0])
            self.assertAlmostEqual(min_h, 40.0)


class CodexQuotaPoolTests(unittest.TestCase):
    def test_free_plan_monthly_window_not_mislabeled_as_5h(self) -> None:
        """Codex primary_window with limit_window_seconds=2592000 must map to monthly, not 5h."""
        with tempfile.TemporaryDirectory() as tmp:
            auth_path = os.path.join(tmp, ".codex", "auth.json")
            os.makedirs(os.path.dirname(auth_path))
            with open(auth_path, "w", encoding="utf-8") as fh:
                json.dump({"tokens": {"access_token": "fake_tok", "account_id": "acct_1"}}, fh)

            now = datetime(2026, 1, 10, 12, 0, 0, tzinfo=timezone.utc)
            reset_after = 2500000
            reset_at = int(now.timestamp()) + reset_after
            payload = {
                "plan_type": "free",
                "rate_limit": {
                    "allowed": True,
                    "limit_reached": False,
                    "primary_window": {
                        "used_percent": 5,
                        "limit_window_seconds": 2592000,
                        "reset_after_seconds": reset_after,
                        "reset_at": reset_at,
                    },
                    "secondary_window": None,
                },
                "code_review_rate_limit": None,
                "additional_rate_limits": None,
            }
            cfg = load_config({"HOME": tmp})
            with mock.patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(payload)):
                res = fetch_codex_quota(cfg, now)

            self.assertIsNotNone(res)
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["windows"][0]["window"], "monthly")
            self.assertEqual(res["windows"][0]["pct"], 95.0)
            self.assertEqual(res["windows"][0]["reset_dt"], now + timedelta(seconds=reset_after))

    def test_additional_rate_limits_bottleneck_and_snapshot_roundtrip(self) -> None:
        """Codex parses additional_rate_limits, uses bottleneck min(5h, weekly) in headline, and round-trips snapshot."""
        with tempfile.TemporaryDirectory() as tmp:
            auth_path = os.path.join(tmp, ".codex", "auth.json")
            os.makedirs(os.path.dirname(auth_path))
            with open(auth_path, "w", encoding="utf-8") as fh:
                json.dump({"tokens": {"access_token": "fake_tok"}}, fh)

            now = datetime(2026, 1, 10, 12, 0, 0, tzinfo=timezone.utc)
            payload = {
                "plan_type": "plus",
                "rate_limit": {
                    "allowed": True,
                    "limit_reached": False,
                    "primary_window": {
                        "used_percent": 0,
                        "limit_window_seconds": 18000,
                        "reset_after_seconds": 18000,
                    },
                    "secondary_window": {
                        "used_percent": 88,
                        "limit_window_seconds": 604800,
                        "reset_after_seconds": 300000,
                    },
                },
                "additional_rate_limits": [
                    {
                        "limit_name": "GPT-5.3-Codex-Spark",
                        "metered_feature": "codex_spark",
                        "rate_limit": {
                            "primary_window": {
                                "used_percent": 35,
                                "limit_window_seconds": 18000,
                                "reset_after_seconds": 7200,
                            }
                        },
                    }
                ],
                "code_review_rate_limit": {
                    "primary_window": {
                        "used_percent": 20,
                        "limit_window_seconds": 604800,
                        "reset_after_seconds": 400000,
                    }
                },
            }
            cfg = load_config({"HOME": tmp})
            with mock.patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(payload)):
                res = fetch_codex_quota(cfg, now)

            self.assertEqual(res["windows"][0]["window"], "5h")
            self.assertEqual(res["windows"][1]["window"], "weekly")
            self.assertEqual(len(res["additional_pools"]), 1)
            self.assertEqual(res["additional_pools"][0]["name"], "GPT-5.3-Codex-Spark")
            self.assertEqual(res["additional_pools"][0]["windows"][0]["pct"], 65.0)
            self.assertEqual(len(res["code_review_windows"]), 1)

            # Bottleneck headline must pick weekly 12% (not 5h 100%!)
            parts, min_h = compute_headline_summary(None, None, res)
            self.assertEqual(parts, ["⚡12%"])
            self.assertAlmostEqual(min_h, 12.0)

            # Snapshot round-trip preserves additional_pools & code_review_windows
            merge_and_save_quota_snapshot(cfg, None, None, res, now)
            _, _, cached_codex = merge_and_save_quota_snapshot(
                cfg, None, None, {"status": "error", "error": "timeout"}, now + timedelta(minutes=5)
            )
            self.assertTrue(cached_codex["cached"])
            self.assertEqual(cached_codex["additional_pools"][0]["name"], "GPT-5.3-Codex-Spark")
            self.assertEqual(len(cached_codex["code_review_windows"]), 1)


class GeminiOAuthQuotaPoolTests(unittest.TestCase):
    def test_deduplicates_vertex_and_token_type_using_bottleneck(self) -> None:
        """Gemini CLI quota strips _vertex duplicates and takes bottleneck min across tokenType buckets."""
        with tempfile.TemporaryDirectory() as tmp:
            creds_path = os.path.join(tmp, ".gemini", "oauth_creds.json")
            os.makedirs(os.path.dirname(creds_path))
            with open(creds_path, "w", encoding="utf-8") as fh:
                json.dump({"access_token": "fake_gem_tok"}, fh)

            payload = {
                "buckets": [
                    {
                        "modelId": "gemini-2.5-pro",
                        "tokenType": "REQUESTS",
                        "remainingFraction": 0.80,
                        "resetTime": "2026-01-11T00:00:00Z",
                    },
                    {
                        "modelId": "gemini-2.5-pro_vertex",
                        "tokenType": "REQUESTS",
                        "remainingFraction": 0.80,
                        "resetTime": "2026-01-11T00:00:00Z",
                    },
                    {
                        "modelId": "gemini-2.5-pro",
                        "tokenType": "TOKENS",
                        "remainingFraction": 0.45,
                        "resetTime": "2026-01-10T18:00:00Z",
                    },
                    {
                        "modelId": "gemini-2.5-flash",
                        "tokenType": "REQUESTS",
                        "remainingFraction": 0.95,
                        "resetTime": "2026-01-11T00:00:00Z",
                    },
                    {
                        "modelId": "gemini-2.5-flash_vertex",
                        "tokenType": "REQUESTS",
                        "remainingFraction": 0.95,
                        "resetTime": "2026-01-11T00:00:00Z",
                    },
                ]
            }
            cfg = load_config({"HOME": tmp})
            now = datetime(2026, 1, 10, 12, 0, 0, tzinfo=timezone.utc)
            with mock.patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(payload)):
                res = fetch_gemini_oauth_quota(cfg, now)

            self.assertIsNotNone(res)
            labels = [b["label"] for b in res["buckets"]]
            # No _vertex duplicates and no duplicate gemini-2.5-pro entries!
            self.assertEqual(labels, ["gemini-2.5-pro", "gemini-2.5-flash"])
            # Bottleneck of REQUESTS (80%) and TOKENS (45%) must be 45%
            self.assertAlmostEqual(res["buckets"][0]["pct"], 45.0)
            self.assertAlmostEqual(res["buckets"][1]["pct"], 95.0)


class ProviderBadgeIsolationTests(unittest.TestCase):
    def test_antigravity_badge_does_not_leak_codex_low_status(self) -> None:
        """Antigravity section badge reflects Antigravity's own quota, not Codex's low quota."""
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config({"HOME": tmp})
            now_local = datetime(2026, 1, 10, 12, 0, 0, tzinfo=timezone.utc)
            token_stats = {
                "today_key": "2026-01-10",
                "month_prefix": "2026-01",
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
            ag = {
                "source": None,
                "plan_name": "Pro",
                "credits": None,
                "groups": [
                    {
                        "name": "Gemini Models",
                        "buckets": [
                            {"window": "5h", "pct": 95.0, "reset_dt": None, "reset_str": "4h 0m"}
                        ],
                    }
                ],
                "models": [],
            }
            codex = {
                "status": "ok",
                "plan": "Plus",
                "windows": [
                    {"window": "weekly", "pct": 5.0, "reset_dt": None, "reset_str": "2d 0h"}
                ],
            }
            lines = []
            render_dashboard(cfg, now_local, token_stats, ag, None, codex, emit=lines.append)
            # Top menu bar reflects global min (5% -> orange dot)
            self.assertTrue(lines[0].startswith("🟠"))
            # Antigravity card header must reflect Antigravity's 95% (green badge), not Codex's 5%!
            ag_header = next(l for l in lines if "Antigravity 实时配额" in l)
            self.assertIn("🟢 额度正常", ag_header)


if __name__ == "__main__":
    unittest.main()
