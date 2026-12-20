"""Unit tests for token cost calculation and 24h-cached USD->CNY FX conversion."""

from __future__ import annotations

import json
import math
import os
import tempfile
import unittest
from unittest import mock

from ai_quota.analytics.cost import (
    COST_HIGH_CNY,
    COST_WARN_CNY,
    DEFAULT_USD_TO_CNY,
    FX_CACHE_TTL_SEC,
    MODEL_PRICING,
    SOURCE_DEFAULT_MODEL,
    FxRate,
    calculate_bucket_cost,
    calculate_sources_cost,
    cost_tier_color,
    format_cny,
    format_usd,
    get_usd_cny_rate,
    usd_to_cny,
)
from ai_quota.formatting import COLOR_ACCENT_GREEN, COLOR_CRITICAL_RED, COLOR_WARN_ORANGE


class CostCalculationTests(unittest.TestCase):
    def test_exact_model_breakdown_pricing(self) -> None:
        bucket = {
            "input": 1_000_000,
            "output": 500_000,
            "cache_read": 2_000_000,
            "cache_write": 1_000_000,
            "reasoning": 100_000,  # subset of output; must NOT be double-counted
            "total": 4_500_000,
            "requests": 10,
        }
        res = calculate_bucket_cost(bucket, model="claude-sonnet-4")
        p = MODEL_PRICING["claude-sonnet-4"]
        expected_in = 1.0 * p["input"]
        expected_out = 0.5 * p["output"]
        expected_cr = 2.0 * p["cache_read"]
        expected_cw = 1.0 * p["cache_write"]
        expected_total = expected_in + expected_out + expected_cr + expected_cw

        self.assertFalse(res.is_estimated)
        self.assertEqual(res.model_key, "claude-sonnet-4")
        self.assertAlmostEqual(res.input_usd, expected_in, places=6)
        self.assertAlmostEqual(res.output_usd, expected_out, places=6)
        self.assertAlmostEqual(res.cache_read_usd, expected_cr, places=6)
        self.assertAlmostEqual(res.cache_write_usd, expected_cw, places=6)
        self.assertAlmostEqual(res.unclassified_usd, 0.0, places=6)
        self.assertAlmostEqual(res.total_usd, expected_total, places=6)

    def test_unknown_model_and_total_only_bucket_use_fallback_and_mark_estimated(self) -> None:
        bucket = {
            "input": 0,
            "output": 0,
            "cache_read": 0,
            "cache_write": 0,
            "reasoning": 0,
            "total": 1_000_000,
            "requests": 5,
        }
        res = calculate_bucket_cost(bucket, model="mystery-llm-9000")
        self.assertTrue(res.is_estimated)
        self.assertEqual(res.model_key, "default")
        self.assertAlmostEqual(res.unclassified_usd, MODEL_PRICING["default"]["input"], places=6)
        self.assertAlmostEqual(res.total_usd, MODEL_PRICING["default"]["input"], places=6)

    def test_zero_and_malformed_bucket_never_produces_nan(self) -> None:
        empty = {
            "input": 0,
            "output": 0,
            "cache_read": 0,
            "cache_write": 0,
            "reasoning": 0,
            "total": 0,
            "requests": 0,
        }
        res_empty = calculate_bucket_cost(empty, source="codex")
        self.assertEqual(res_empty.total_usd, 0.0)
        self.assertFalse(math.isnan(res_empty.total_usd))
        self.assertFalse(res_empty.is_estimated)

        malformed = {
            "input": -100,
            "output": None,
            "cache_read": "bad",
            "cache_write": float("nan"),
            "total": "invalid",
        }
        res_bad = calculate_bucket_cost(malformed, model="gemini-2.5-pro")
        self.assertEqual(res_bad.total_usd, 0.0)
        self.assertFalse(math.isnan(res_bad.total_usd))
        self.assertEqual(format_usd(float("nan")), "$0.00")
        self.assertEqual(format_cny(float("inf")), "¥0.00")
        self.assertEqual(usd_to_cny(float("nan"), 7.25), 0.0)

    def test_format_cny_approximate_tiers(self) -> None:
        self.assertEqual(format_cny(0), "¥0.00")
        self.assertEqual(format_cny(0.0), "¥0.00")
        self.assertEqual(format_cny(-3.5), "¥0.00")
        self.assertEqual(format_cny(0.48), "≈¥0.48")
        self.assertEqual(format_cny(0.01), "≈¥0.01")
        self.assertEqual(format_cny(0.99), "≈¥0.99")
        self.assertEqual(format_cny(1.0), "≈¥1")
        self.assertEqual(format_cny(1.5), "≈¥2")
        self.assertEqual(format_cny(199.39), "≈¥199")
        self.assertEqual(format_cny(999.6), "≈¥1,000")
        self.assertEqual(format_cny(2317.22), "≈¥2,317")

    def test_sources_cost_aggregation_uses_source_default_models(self) -> None:
        sources = {
            "codex": {
                "input": 1_000_000,
                "output": 0,
                "cache_read": 0,
                "cache_write": 0,
                "reasoning": 0,
                "total": 1_000_000,
                "requests": 1,
            },
            "gemini_cli": {
                "input": 1_000_000,
                "output": 0,
                "cache_read": 0,
                "cache_write": 0,
                "reasoning": 0,
                "total": 1_000_000,
                "requests": 1,
            },
        }
        total_bucket = {
            "input": 2_000_000,
            "output": 0,
            "cache_read": 0,
            "cache_write": 0,
            "reasoning": 0,
            "total": 2_000_000,
            "requests": 2,
        }
        agg, per_source = calculate_sources_cost(total_bucket, sources)
        self.assertTrue(agg.is_estimated)
        codex_p = MODEL_PRICING[SOURCE_DEFAULT_MODEL["codex"]]["input"]
        gemini_p = MODEL_PRICING[SOURCE_DEFAULT_MODEL["gemini_cli"]]["input"]
        self.assertAlmostEqual(per_source["codex"].total_usd, codex_p, places=6)
        self.assertAlmostEqual(per_source["gemini_cli"].total_usd, gemini_p, places=6)
        self.assertAlmostEqual(agg.total_usd, codex_p + gemini_p, places=6)

    def test_cost_tier_color_thresholds(self) -> None:
        self.assertEqual(COST_WARN_CNY, 30.0)
        self.assertEqual(COST_HIGH_CNY, 100.0)
        self.assertEqual(cost_tier_color(0.0), COLOR_ACCENT_GREEN)
        self.assertEqual(cost_tier_color(29.99), COLOR_ACCENT_GREEN)
        self.assertEqual(cost_tier_color(30.0), COLOR_WARN_ORANGE)
        self.assertEqual(cost_tier_color(100.0), COLOR_WARN_ORANGE)
        self.assertEqual(cost_tier_color(100.01), COLOR_CRITICAL_RED)


class FxRateCacheTests(unittest.TestCase):
    def test_fresh_cache_skips_network_fetch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = os.path.join(tmp, "fx_rate_cache.json")
            now_ts = 1_700_000_000.0
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump({"rate": 7.31, "fetched_at": now_ts - 3600, "updated_at": "2026-12-20 19:00"}, fh)

            fetcher = mock.Mock(return_value=7.99)
            fx = get_usd_cny_rate(cache_path, now_ts=now_ts, fetcher=fetcher)

            fetcher.assert_not_called()
            self.assertIsInstance(fx, FxRate)
            self.assertAlmostEqual(fx.rate, 7.31, places=4)
            self.assertEqual(fx.source, "cache")
            self.assertEqual(fx.label(), "缓存")

    def test_expired_cache_fetches_live_and_persists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = os.path.join(tmp, "fx_rate_cache.json")
            now_ts = 1_700_000_000.0
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump({"rate": 7.10, "fetched_at": now_ts - FX_CACHE_TTL_SEC - 10}, fh)

            fetcher = mock.Mock(return_value=7.28)
            fx = get_usd_cny_rate(cache_path, now_ts=now_ts, fetcher=fetcher)

            fetcher.assert_called_once()
            self.assertAlmostEqual(fx.rate, 7.28, places=4)
            self.assertEqual(fx.source, "live")
            self.assertEqual(fx.label(), "实时")
            with open(cache_path, "r", encoding="utf-8") as fh:
                saved = json.load(fh)
            self.assertAlmostEqual(saved["rate"], 7.28, places=4)

    def test_network_failure_falls_back_to_stale_cache_then_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = os.path.join(tmp, "fx_rate_cache.json")
            now_ts = 1_700_000_000.0

            # Case 1: no cache + failing fetcher -> default fallback
            fx_default = get_usd_cny_rate(cache_path, now_ts=now_ts, fetcher=lambda _t: None)
            self.assertAlmostEqual(fx_default.rate, DEFAULT_USD_TO_CNY, places=4)
            self.assertEqual(fx_default.source, "default")
            self.assertEqual(fx_default.label(), "内置默认")

            # Case 2: stale cache + raising fetcher -> stale cache fallback
            with open(cache_path, "w", encoding="utf-8") as fh:
                json.dump({"rate": 7.19, "fetched_at": now_ts - FX_CACHE_TTL_SEC - 500}, fh)

            def boom(_t: float) -> float:
                raise TimeoutError("network down")

            fx_stale = get_usd_cny_rate(cache_path, now_ts=now_ts, fetcher=boom)
            self.assertAlmostEqual(fx_stale.rate, 7.19, places=4)
            self.assertEqual(fx_stale.source, "cache_stale")
            self.assertEqual(fx_stale.label(), "缓存·离线")


class StorageAndMainWiringTests(unittest.TestCase):
    def test_storage_exposes_month_day_sources_without_altering_month_days(self) -> None:
        from datetime import datetime, timezone
        from ai_quota.config import load_config
        from ai_quota.storage import sync_and_aggregate_token_stats

        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config({"HOME": tmp})
            now_local = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)
            codex_daily = {
                "2026-12-20": {
                    "total": 1000,
                    "input": 200,
                    "output": 100,
                    "cache_read": 700,
                    "cache_write": 0,
                    "reasoning": 0,
                    "requests": 2,
                }
            }
            with mock.patch("ai_quota.storage.collect_antigravity_daily_tokens", return_value={}), mock.patch(
                "ai_quota.storage.collect_codex_daily_tokens", return_value=codex_daily
            ), mock.patch("ai_quota.storage.collect_gemini_cli_daily_tokens", return_value={}):
                stats = sync_and_aggregate_token_stats(cfg, now_local)

            self.assertEqual(len(stats["month_days"]), 1)
            self.assertEqual(stats["month_days"][0][0], "2026-12-20")
            self.assertIn("month_day_sources", stats)
            self.assertIn("codex", stats["month_day_sources"]["2026-12-20"])
            self.assertEqual(stats["month_day_sources"]["2026-12-20"]["codex"]["total"], 1000)

    def test_run_plugin_passes_fx_rate_and_survives_fx_failure(self) -> None:
        from ai_quota.__main__ import run_plugin
        from ai_quota.config import load_config
        from ai_quota.storage import empty_bucket

        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config({"HOME": tmp})
            empty_stats = {
                "today_key": "2026-12-20",
                "month_prefix": "2026-12",
                "year_prefix": "2026",
                "today": empty_bucket(),
                "month": empty_bucket(),
                "year": empty_bucket(),
                "today_sources": {},
                "month_sources": {},
                "year_sources": {},
                "month_days": [],
                "month_day_sources": {},
                "year_months": [],
                "year_active_days": 0,
            }
            captured = {}

            def fake_render(*args, **kwargs):
                captured["fx_rate"] = kwargs.get("fx_rate")
                captured["warnings"] = kwargs.get("warnings")

            with mock.patch("ai_quota.__main__.sync_and_aggregate_token_stats", return_value=empty_stats), mock.patch(
                "ai_quota.__main__.fetch_antigravity_quota", return_value=None
            ), mock.patch("ai_quota.__main__.fetch_gemini_oauth_quota", return_value=None), mock.patch(
                "ai_quota.__main__.fetch_codex_quota", return_value=None
            ), mock.patch(
                "ai_quota.__main__.get_usd_cny_rate", side_effect=RuntimeError("fx boom")
            ), mock.patch(
                "ai_quota.__main__.render_dashboard", side_effect=fake_render
            ):
                rc = run_plugin(cfg=cfg, emit=lambda _s: None)

            self.assertEqual(rc, 0)
            self.assertIsInstance(captured["fx_rate"], FxRate)
            self.assertAlmostEqual(captured["fx_rate"].rate, DEFAULT_USD_TO_CNY, places=4)
            self.assertEqual(captured["fx_rate"].source, "default")
            self.assertEqual(captured["warnings"], [])


class CostRendererTests(unittest.TestCase):
    def _sample_stats(self, inp: int, out: int, cache_read: int, cache_write: int = 0) -> dict:
        total = inp + out + cache_read + cache_write
        codex_b = {
            "total": total,
            "input": inp,
            "output": out,
            "cache_read": cache_read,
            "cache_write": cache_write,
            "reasoning": 0,
            "requests": 5 if total > 0 else 0,
        }
        sources = {"codex": codex_b} if total > 0 else {}
        month_days = [("2026-12-20", codex_b)] if total > 0 else []
        month_day_sources = {"2026-12-20": sources} if total > 0 else {}
        return {
            "today_key": "2026-12-20",
            "month_prefix": "2026-12",
            "year_prefix": "2026",
            "today": dict(codex_b),
            "month": dict(codex_b),
            "year": dict(codex_b),
            "today_sources": sources,
            "month_sources": sources,
            "year_sources": sources,
            "month_days": month_days,
            "month_day_sources": month_day_sources,
            "year_months": [("2026-12", codex_b)] if total > 0 else [],
            "year_active_days": 1 if total > 0 else 0,
        }

    def test_menubar_appends_cny_only_and_preserves_quota_title_color(self) -> None:
        from datetime import datetime, timezone
        from ai_quota.config import load_config
        from ai_quota.formatting import COLOR_PRIMARY
        from ai_quota.renderer import render_dashboard

        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config({"HOME": tmp})
            now_local = datetime(2026, 12, 20, 20, 0, 0, tzinfo=timezone.utc)
            # High spend (>100 CNY): 10M input codex @ $1.75/M = $17.50 = ¥126.88
            stats = self._sample_stats(inp=10_000_000, out=0, cache_read=0)
            ag = {
                "source": "test",
                "plan_name": "Pro",
                "credits": None,
                "groups": [],
                "models": [{"id": "g", "label": "Gemini", "pct": 95.0, "pool": "Gemini", "reset_str": "1h"}],
            }
            fx = FxRate(rate=7.25, source="cache", updated_at="2026-12-20 19:00")

            lines = []
            render_dashboard(cfg, now_local, stats, ag, None, None, fx_rate=fx, emit=lines.append)

            title_line = lines[0]
            self.assertIn("· ≈¥127", title_line)
            # Menu bar should not include USD text before the pipe
            self.assertNotIn("$", title_line.split("|")[0])
            # Menu bar color must remain quota status color (COLOR_PRIMARY), NOT overridden by red spend color
            self.assertIn(f"color={COLOR_PRIMARY}", title_line)

            joined = "\n".join(lines)
            # Dropdown main line uses tier red color and approximate USD/CNY style
            self.assertIn("今日总花费  ≈$17.50 (≈¥127)", joined)
            headline_line = next(l for l in lines if "今日总花费" in l)
            self.assertIn(f"color={COLOR_CRITICAL_RED}", headline_line)
            # Monospace Menlo 12 breakdown lines
            in_line = next(l for l in lines if "新增输入" in l and "$17.50" in l)
            self.assertIn("font=Menlo size=12", in_line)
            self.assertIn("≈¥127", in_line)
            # Historical daily row contains USD / CNY
            day_line = next(l for l in lines if "2026-12-20" in l and "▰" in l)
            self.assertIn("≈$17.50 / ≈¥127", day_line)
            # FX hint line uses ≈
            self.assertIn("汇率: 1 USD ≈ 7.25 CNY (缓存)", joined)

    def test_zero_token_dashboard_has_no_nan_and_green_tier(self) -> None:
        from datetime import datetime, timezone
        from ai_quota.config import load_config
        from ai_quota.renderer import render_dashboard

        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config({"HOME": tmp})
            now_local = datetime(2026, 12, 20, 20, 0, 0, tzinfo=timezone.utc)
            stats = self._sample_stats(0, 0, 0)
            fx = FxRate(rate=7.25, source="default", updated_at=None)

            lines = []
            render_dashboard(cfg, now_local, stats, None, None, None, fx_rate=fx, emit=lines.append)
            joined = "\n".join(lines)

            self.assertNotIn("nan", joined.lower())
            self.assertIn("· ¥0.00", lines[0])
            self.assertNotIn("≈¥0.00", lines[0])
            headline_line = next(l for l in lines if "今日总花费" in l)
            self.assertIn("$0.00 (¥0.00)", headline_line)
            self.assertIn(f"color={COLOR_ACCENT_GREEN}", headline_line)
            self.assertIn("汇率: 1 USD ≈ 7.25 CNY (内置默认)", joined)

    def test_month_and_year_source_costs_match_daily_sum_and_render_consistently(self) -> None:
        from datetime import datetime, timezone
        from ai_quota.config import load_config
        from ai_quota.renderer import render_dashboard
        from ai_quota.storage import sync_and_aggregate_token_stats

        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config({"HOME": tmp})
            now_local = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)
            ag_daily = {
                "2026-11-15": {
                    "total": 1_500_000,
                    "input": 500_000,
                    "output": 0,
                    "cache_read": 1_000_000,
                    "cache_write": 0,
                    "reasoning": 0,
                    "requests": 3,
                },
                "2026-12-19": {
                    "total": 2_000_000,
                    "input": 1_000_000,
                    "output": 0,
                    "cache_read": 1_000_000,
                    "cache_write": 0,
                    "reasoning": 0,
                    "requests": 4,
                },
            }
            codex_daily = {
                "2026-12-19": {
                    "total": 1_000_000,
                    "input": 1_000_000,
                    "output": 0,
                    "cache_read": 0,
                    "cache_write": 0,
                    "reasoning": 0,
                    "requests": 2,
                },
                "2026-12-20": {
                    "total": 2_000_000,
                    "input": 1_000_000,
                    "output": 0,
                    "cache_read": 1_000_000,
                    "cache_write": 0,
                    "reasoning": 0,
                    "requests": 5,
                },
            }
            gemini_daily = {
                "2026-12-20": {
                    "total": 1_000_000,
                    "input": 1_000_000,
                    "output": 0,
                    "cache_read": 0,
                    "cache_write": 0,
                    "reasoning": 0,
                    "requests": 1,
                }
            }
            with mock.patch("ai_quota.storage.collect_antigravity_daily_tokens", return_value=ag_daily), mock.patch(
                "ai_quota.storage.collect_codex_daily_tokens", return_value=codex_daily
            ), mock.patch("ai_quota.storage.collect_gemini_cli_daily_tokens", return_value=gemini_daily):
                stats = sync_and_aggregate_token_stats(cfg, now_local)

            # 1) Consistency: sum of daily costs in Dec == month aggregate cost
            month_cost, _ = calculate_sources_cost(stats["month"], stats["month_sources"])
            daily_sum_usd = sum(
                calculate_sources_cost(db, stats["month_day_sources"].get(day_str))[0].total_usd
                for day_str, db in stats["month_days"]
            )
            self.assertAlmostEqual(month_cost.total_usd, daily_sum_usd, places=6)

            # 2) Consistency: sum of monthly costs in 2026 == year aggregate cost
            self.assertIn("year_month_sources", stats)
            year_cost, _ = calculate_sources_cost(stats["year"], stats["year_sources"])
            monthly_sum_usd = sum(
                calculate_sources_cost(mb, stats["year_month_sources"].get(ym_str))[0].total_usd
                for ym_str, mb in stats["year_months"]
            )
            self.assertAlmostEqual(year_cost.total_usd, monthly_sum_usd, places=6)

            # Confirm it did NOT use flat default pricing
            default_month_usd = calculate_bucket_cost(stats["month"]).total_usd
            self.assertNotAlmostEqual(month_cost.total_usd, default_month_usd, places=2)

            # 3) Rendering: menu bar text unchanged (no Month/Year cost in bar), tooltip & dropdown updated
            fx = FxRate(rate=7.0, source="cache", updated_at="2026-12-20 12:00")
            lines = []
            render_dashboard(cfg, now_local, stats, None, None, None, fx_rate=fx, emit=lines.append)

            month_usd_s = format_usd(month_cost.total_usd)
            month_cny_s = format_cny(usd_to_cny(month_cost.total_usd, fx.rate))
            year_usd_s = format_usd(year_cost.total_usd)
            year_cny_s = format_cny(usd_to_cny(year_cost.total_usd, fx.rate))

            title_line = lines[0]
            # Title text before '|' only contains today's CNY, not month/year
            title_head = title_line.split("|")[0]
            self.assertNotIn(month_cny_s, title_head)
            self.assertNotIn(year_cny_s, title_head)
            # Tooltip includes Month and Year cost pairs
            self.assertIn(f"本月: 6,000,000 (≈{month_usd_s} / {month_cny_s})", title_line)
            self.assertIn(f"本年: 7,500,000 (≈{year_usd_s} / {year_cny_s})", title_line)

            # Dropdown main rows for Month & Year append cost pair
            month_row = next(l for l in lines if "📅 本月  Month" in l)
            year_row = next(l for l in lines if "📅 本年  Year" in l)
            self.assertIn(f"≈{month_usd_s} / {month_cny_s}", month_row)
            self.assertIn(f"≈{year_usd_s} / {year_cny_s}", year_row)

            # Month & Year submenus include aligned type & source cost columns
            joined = "\n".join(lines)
            self.assertIn(f"--🔢 精确总计  {6_000_000:>14,} tokens  ≈{month_usd_s} / {month_cny_s}", joined)
            self.assertIn(f"--🔢 精确总计  {7_500_000:>14,} tokens  ≈{year_usd_s} / {year_cny_s}", joined)
            # Source breakdown in Month submenu includes per-source USD/CNY
            month_idx = lines.index(month_row)
            year_idx = lines.index(year_row)
            month_sub = "\n".join(lines[month_idx:year_idx])
            self.assertIn("Antigravity", month_sub)
            self.assertIn(format_usd(MODEL_PRICING["claude-sonnet-4"]["input"] + MODEL_PRICING["claude-sonnet-4"]["cache_read"]), month_sub)

            # Year submenu monthly rows include monthly USD/CNY
            year_sub_lines = lines[year_idx:]
            nov_row = next(l for l in year_sub_lines if "2026-11" in l and "▰" in l)
            dec_row = next(l for l in year_sub_lines if "2026-12" in l and "▰" in l)
            self.assertIn(f"≈{month_usd_s} / {month_cny_s}", dec_row)
            self.assertIn("$", nov_row)
            self.assertIn("¥", nov_row)

    def test_zero_month_and_year_render_zero_cost_without_nan(self) -> None:
        from datetime import datetime, timezone
        from ai_quota.config import load_config
        from ai_quota.renderer import render_dashboard

        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config({"HOME": tmp})
            now_local = datetime(2026, 12, 20, 20, 0, 0, tzinfo=timezone.utc)
            stats = self._sample_stats(0, 0, 0)
            fx = FxRate(rate=7.25, source="default", updated_at=None)

            lines = []
            render_dashboard(cfg, now_local, stats, None, None, None, fx_rate=fx, emit=lines.append)

            self.assertIn("本月: 0 ($0.00 / ¥0.00)", lines[0])
            self.assertIn("本年: 0 ($0.00 / ¥0.00)", lines[0])
            month_row = next(l for l in lines if "📅 本月  Month" in l)
            year_row = next(l for l in lines if "📅 本年  Year" in l)
            self.assertIn("$0.00 / ¥0.00", month_row)
            self.assertIn("$0.00 / ¥0.00", year_row)
            self.assertNotIn("nan", "\n".join(lines).lower())


if __name__ == "__main__":
    unittest.main()
