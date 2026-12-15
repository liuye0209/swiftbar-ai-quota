"""Offline tests for Phase 3: Pace burn-rate analytics, window reset slicing, jitter filter, and renderer output."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from ai_quota.analytics.pace import PaceReport, QuotaSample, evaluate_pace
from ai_quota.config import load_config
from ai_quota.renderer import render_dashboard
from ai_quota.storage import empty_bucket


class PaceAnalyticsTests(unittest.TestCase):
    def test_cold_start_single_sample_computes_uniform_baseline(self) -> None:
        # 5h window (18000s), 2h elapsed (7200s -> expected 40%), actual used 55% (+15% ahead)
        t0 = 1_700_000_000.0
        reset_at = t0 + 10_800.0  # 3h left
        samples = [QuotaSample(ts=t0, used_pct=55.0, reset_at=reset_at, window_sec=18000)]

        report = evaluate_pace(samples, now_ts=t0)
        self.assertEqual(report.status, "idle")
        self.assertIsNone(report.burn_rate_per_hour)
        self.assertIsNone(report.eta_to_limit_sec)
        self.assertAlmostEqual(report.time_to_reset_sec, 10_800.0)
        self.assertAlmostEqual(report.expected_pct, 40.0)
        self.assertAlmostEqual(report.pace_delta_pct, 15.0)

    def test_anti_jitter_filters_short_interval_and_sub_1pct_delta(self) -> None:
        t0 = 1_700_000_000.0
        reset_at = t0 + 14_400.0
        # 1) Too short: 240s (< 300s) even with 5% jump -> idle
        short_samples = [
            QuotaSample(ts=t0 - 240, used_pct=20.0, reset_at=reset_at, window_sec=18000),
            QuotaSample(ts=t0, used_pct=25.0, reset_at=reset_at, window_sec=18000),
        ]
        rep_short = evaluate_pace(short_samples, now_ts=t0)
        self.assertEqual(rep_short.status, "idle")
        self.assertIsNone(rep_short.burn_rate_per_hour)

        # 2) Sub-1% quantization jitter over 600s -> idle
        jitter_samples = [
            QuotaSample(ts=t0 - 600, used_pct=20.0, reset_at=reset_at, window_sec=18000),
            QuotaSample(ts=t0, used_pct=20.8, reset_at=reset_at, window_sec=18000),
        ]
        rep_jitter = evaluate_pace(jitter_samples, now_ts=t0)
        self.assertEqual(rep_jitter.status, "idle")
        self.assertIsNone(rep_jitter.burn_rate_per_hour)

    def test_earliest_valid_sample_within_30m_catches_8min_burst(self) -> None:
        """Constraint #4: 8-minute intense burst (>= 300s, <= 1800s) must be detected as at_risk."""
        t0 = 1_700_000_000.0
        reset_at = t0 + 10_800.0  # 3h until reset
        # 8 minutes (480s) elapsed, burned 16% -> 120%/h -> remaining 74% takes 37m (2220s <= 10800s) -> at_risk!
        samples = [
            QuotaSample(ts=t0 - 480, used_pct=10.0, reset_at=reset_at, window_sec=18000),
            QuotaSample(ts=t0 - 240, used_pct=18.0, reset_at=reset_at, window_sec=18000),
            QuotaSample(ts=t0, used_pct=26.0, reset_at=reset_at, window_sec=18000),
        ]
        report = evaluate_pace(samples, now_ts=t0)
        self.assertEqual(report.status, "at_risk")
        self.assertAlmostEqual(report.burn_rate_per_hour, 120.0, places=1)
        self.assertAlmostEqual(report.eta_to_limit_sec, 2220.0, places=0)
        self.assertLessEqual(report.eta_to_limit_sec, report.time_to_reset_sec)

    def test_window_reset_truncates_old_window_samples(self) -> None:
        t0 = 1_700_000_000.0
        old_reset = t0 - 600.0
        new_reset = t0 + 17_400.0
        # Old window had 90% used; new window started 10m ago with 2% -> 12%
        samples = [
            {"ts": t0 - 1500, "used_pct": 85.0, "reset_at": old_reset, "window_sec": 18000},
            {"ts": t0 - 900, "used_pct": 92.0, "reset_at": old_reset, "window_sec": 18000},
            {"ts": t0 - 600, "used_pct": 2.0, "reset_at": new_reset, "window_sec": 18000},
            {"ts": t0, "used_pct": 12.0, "reset_at": new_reset, "window_sec": 18000},
        ]
        report = evaluate_pace(samples, now_ts=t0)
        # Rate must be computed ONLY from new window: (12 - 2) / 600s = 60%/h -> remaining 88% takes 5280s <= 17400s
        self.assertEqual(report.status, "at_risk")
        self.assertAlmostEqual(report.burn_rate_per_hour, 60.0, places=1)
        self.assertAlmostEqual(report.eta_to_limit_sec, 5280.0, places=0)

    def test_monotonic_drop_in_used_pct_truncates_even_with_similar_reset_at(self) -> None:
        t0 = 1_700_000_000.0
        reset_at = t0 + 10_000.0
        # Drop from 50% -> 5% (e.g., quota refunded/reset); only 120s since drop -> must be idle
        samples = [
            QuotaSample(ts=t0 - 1200, used_pct=50.0, reset_at=reset_at, window_sec=18000),
            QuotaSample(ts=t0 - 120, used_pct=5.0, reset_at=reset_at, window_sec=18000),
            QuotaSample(ts=t0, used_pct=8.0, reset_at=reset_at, window_sec=18000),
        ]
        report = evaluate_pace(samples, now_ts=t0)
        self.assertEqual(report.status, "idle")

    def test_sustainable_and_exhausted_statuses(self) -> None:
        t0 = 1_700_000_000.0
        reset_at = t0 + 3600.0  # 1h until reset
        # Burned 5% in 1800s -> 10%/h; remaining 70% takes 7h > 1h -> sustainable
        samples = [
            QuotaSample(ts=t0 - 1800, used_pct=25.0, reset_at=reset_at, window_sec=18000),
            QuotaSample(ts=t0, used_pct=30.0, reset_at=reset_at, window_sec=18000),
        ]
        rep_sus = evaluate_pace(samples, now_ts=t0)
        self.assertEqual(rep_sus.status, "sustainable")
        self.assertAlmostEqual(rep_sus.burn_rate_per_hour, 10.0, places=1)
        self.assertGreater(rep_sus.eta_to_limit_sec, rep_sus.time_to_reset_sec)

        # Exhausted at 100%
        samples_exh = [
            QuotaSample(ts=t0 - 600, used_pct=90.0, reset_at=reset_at, window_sec=18000),
            QuotaSample(ts=t0, used_pct=100.0, reset_at=reset_at, window_sec=18000),
        ]
        rep_exh = evaluate_pace(samples_exh, now_ts=t0)
        self.assertEqual(rep_exh.status, "exhausted")
        self.assertEqual(rep_exh.eta_to_limit_sec, 0.0)

    def test_renderer_displays_at_risk_eta_and_reset_countdown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config({"HOME": tmp})
            now_local = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)
            token_stats = {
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
            risk_pace = PaceReport(
                burn_rate_per_hour=45.0,
                eta_to_limit_sec=2400.0,  # 40m
                time_to_reset_sec=10800.0,  # 3h
                expected_pct=40.0,
                pace_delta_pct=30.0,
                status="at_risk",
            )
            codex = {
                "status": "ok",
                "state": "ok",
                "plan": "Plus",
                "windows": [
                    {
                        "window": "5h",
                        "pct": 30.0,
                        "reset_dt": now_local + timedelta(hours=3),
                        "reset_str": "3h 0m (15:00)",
                        "pace": risk_pace,
                    }
                ],
                "additional_pools": [],
                "code_review_windows": [],
            }
            lines = []
            render_dashboard(cfg, now_local, token_stats, None, None, codex, emit=lines.append)
            joined = "\n".join(lines)
            self.assertIn("40m", joined)
            self.assertIn("触顶", joined)
            self.assertIn("3h 0m", joined)


if __name__ == "__main__":
    unittest.main()
