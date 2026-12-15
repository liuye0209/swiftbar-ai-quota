"""Offline tests for Phase 4: JSON config, hysteresis notifier, quiet hours, mute CLI, and safe osascript dispatch."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from ai_quota.__main__ import run_cli
from ai_quota.analytics.pace import PaceReport
from ai_quota.config import load_config
from ai_quota.notifier import (
    dispatch_macos_notification,
    evaluate_and_dispatch_notifications,
    find_terminal_notifier,
    is_in_quiet_hours,
)
from ai_quota.renderer import render_dashboard
from ai_quota.storage import (
    empty_bucket,
    load_state_v3,
    save_state_v3,
    update_muted_until,
)


def _ok_codex_view(pct_remaining: float, reset_dt: datetime) -> dict:
    return {
        "status": "ok",
        "state": "ok",
        "plan": "Plus",
        "windows": [
            {
                "window": "5h",
                "pct": pct_remaining,
                "reset_dt": reset_dt,
                "reset_str": "2h 0m",
                "window_sec": 18000,
            }
        ],
        "additional_pools": [],
        "code_review_windows": [],
    }


class ConfigJsonAndNotifierTests(unittest.TestCase):
    def test_json_config_overrides_defaults_and_env_overrides_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = os.path.join(tmp, "data")
            os.makedirs(data_dir)
            with open(os.path.join(data_dir, "config.json"), "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "stale_ttl_sec": 7200,
                        "pace": {"lookback_sec": 1200, "min_window_sec": 360, "min_delta_pct": 1.5},
                        "notifications": {
                            "enabled": False,
                            "warn_pct": 75,
                            "critical_pct": 90,
                            "hysteresis_pct": 6,
                            "critical_eta_sec": 600,
                            "cooldown_sec": 900,
                            "quiet_hours": ["22:30", "07:30"],
                        },
                    },
                    fh,
                )

            cfg = load_config({"HOME": tmp, "AI_QUOTA_DATA_DIR": data_dir})
            self.assertEqual(cfg.stale_ttl_sec, 7200)
            self.assertEqual(cfg.pace.lookback_sec, 1200)
            self.assertEqual(cfg.pace.min_window_sec, 360)
            self.assertAlmostEqual(cfg.pace.min_delta_pct, 1.5)
            self.assertFalse(cfg.notifications.enabled)
            self.assertEqual(cfg.notifications.warn_pct, 75.0)
            self.assertEqual(cfg.notifications.critical_pct, 90.0)
            self.assertEqual(cfg.notifications.hysteresis_pct, 6.0)
            self.assertEqual(cfg.notifications.critical_eta_sec, 600)
            self.assertEqual(cfg.notifications.cooldown_sec, 900)
            self.assertEqual(cfg.notifications.quiet_hours, ("22:30", "07:30"))

            # Process env still takes precedence over config.json
            cfg_env = load_config({
                "HOME": tmp,
                "AI_QUOTA_DATA_DIR": data_dir,
                "AI_QUOTA_STALE_TTL_SEC": "3600",
            })
            self.assertEqual(cfg_env.stale_ttl_sec, 3600)

    def test_quiet_hours_supports_cross_midnight_and_same_day(self) -> None:
        # Cross-midnight: 23:00 -> 08:00
        self.assertTrue(is_in_quiet_hours(datetime(2026, 12, 15, 23, 30), ("23:00", "08:00")))
        self.assertTrue(is_in_quiet_hours(datetime(2026, 12, 16, 2, 15), ("23:00", "08:00")))
        self.assertFalse(is_in_quiet_hours(datetime(2026, 12, 16, 8, 0), ("23:00", "08:00")))
        self.assertFalse(is_in_quiet_hours(datetime(2026, 12, 16, 15, 0), ("23:00", "08:00")))

        # Same-day: 12:00 -> 14:00
        self.assertTrue(is_in_quiet_hours(datetime(2026, 12, 15, 12, 0), ("12:00", "14:00")))
        self.assertTrue(is_in_quiet_hours(datetime(2026, 12, 15, 13, 59), ("12:00", "14:00")))
        self.assertFalse(is_in_quiet_hours(datetime(2026, 12, 15, 14, 0), ("12:00", "14:00")))
        self.assertFalse(is_in_quiet_hours(datetime(2026, 12, 15, 11, 59), ("12:00", "14:00")))

    def test_hysteresis_transitions_cooldown_and_recovery_notification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config({"HOME": tmp})
            state = load_state_v3(cfg)
            t0 = datetime(2026, 12, 15, 10, 0, 0, tzinfo=timezone.utc)
            reset_t = t0 + timedelta(hours=4)
            sent = []

            def fake_dispatch(title: str, subtitle: str, message: str, group: str) -> None:
                sent.append((title, subtitle, message, group))

            # 1) 80% used (20% remaining) -> normal -> warning (fires!)
            evaluate_and_dispatch_notifications(
                cfg, {"codex": _ok_codex_view(20.0, reset_t)}, {}, state, t0, t0, dispatch_fn=fake_dispatch
            )
            self.assertEqual(len(sent), 1)
            self.assertEqual(state["providers"]["codex"]["notify_state"]["primary::5h"]["level"], "warning")

            # 2) Drop to 77% used (still > 75% hysteresis exit) then back to 82% -> NO duplicate notification
            t1 = t0 + timedelta(hours=1)
            evaluate_and_dispatch_notifications(
                cfg, {"codex": _ok_codex_view(23.0, reset_t)}, {}, state, t1, t1, dispatch_fn=fake_dispatch
            )
            self.assertEqual(state["providers"]["codex"]["notify_state"]["primary::5h"]["level"], "warning")
            t2 = t0 + timedelta(hours=2)
            evaluate_and_dispatch_notifications(
                cfg, {"codex": _ok_codex_view(18.0, reset_t)}, {}, state, t2, t2, dispatch_fn=fake_dispatch
            )
            self.assertEqual(len(sent), 1, "Hysteresis must prevent bounce spam")

            # 3) Cooldown blocks immediate escalation within 1800s, even if jumping to critical via ETA
            t_fast = t0 + timedelta(minutes=5)
            state["providers"]["codex"]["notify_state"]["primary::5h"]["last_notified_at"] = int(t0.timestamp())
            risk_pace = PaceReport(60.0, 600.0, 10000.0, 40.0, 45.0, "at_risk")
            evaluate_and_dispatch_notifications(
                cfg,
                {"codex": _ok_codex_view(15.0, reset_t)},
                {("codex", "primary::5h"): risk_pace},
                state,
                t_fast,
                t_fast,
                dispatch_fn=fake_dispatch,
            )
            # Level advances to critical, but dispatch suppressed by cooldown
            self.assertEqual(state["providers"]["codex"]["notify_state"]["primary::5h"]["level"], "critical")
            self.assertEqual(len(sent), 1)

            # 4) After cooldown (> 1800s), hit 100% used -> exhausted (fires & sets was_exhausted=True)
            t3 = t0 + timedelta(minutes=45)
            evaluate_and_dispatch_notifications(
                cfg, {"codex": _ok_codex_view(0.0, reset_t)}, {}, state, t3, t3, dispatch_fn=fake_dispatch
            )
            self.assertEqual(len(sent), 2)
            self.assertTrue(state["providers"]["codex"]["notify_state"]["primary::5h"]["was_exhausted"])

            # 5) Window resets after cooldown -> recovery notification fires & clears was_exhausted!
            t4 = t3 + timedelta(hours=4)
            new_reset = t4 + timedelta(hours=5)
            evaluate_and_dispatch_notifications(
                cfg, {"codex": _ok_codex_view(100.0, new_reset)}, {}, state, t4, t4, dispatch_fn=fake_dispatch
            )
            self.assertEqual(len(sent), 3)
            self.assertIn("恢复", sent[-1][2])
            self.assertFalse(state["providers"]["codex"]["notify_state"]["primary::5h"]["was_exhausted"])
            self.assertEqual(state["providers"]["codex"]["notify_state"]["primary::5h"]["level"], "normal")

    def test_exhausted_during_quiet_hours_still_records_was_exhausted_for_morning_recovery(self) -> None:
        """Constraint #4: hitting exhausted during quiet hours suppresses popup but still sets was_exhausted."""
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config({"HOME": tmp})
            state = load_state_v3(cfg)
            sent = []

            def fake_dispatch(title: str, subtitle: str, message: str, group: str) -> None:
                sent.append((title, subtitle, message, group))

            # 01:30 local (inside default 23:00-08:00 quiet hours) -> hits 100% used
            t_night = datetime(2026, 12, 16, 1, 30, 0, tzinfo=timezone.utc)
            reset_t = t_night + timedelta(hours=5)
            evaluate_and_dispatch_notifications(
                cfg,
                {"codex": _ok_codex_view(0.0, reset_t)},
                {},
                state,
                t_night,
                t_night,
                dispatch_fn=fake_dispatch,
            )
            self.assertEqual(len(sent), 0, "Quiet hours must suppress night popup")
            self.assertTrue(state["providers"]["codex"]["notify_state"]["primary::5h"]["was_exhausted"])
            self.assertEqual(state["providers"]["codex"]["notify_state"]["primary::5h"]["level"], "exhausted")

            # 09:00 local (outside quiet hours) -> new window with 0% used -> recovery notification fires!
            t_morning = datetime(2026, 12, 16, 9, 0, 0, tzinfo=timezone.utc)
            new_reset = t_morning + timedelta(hours=5)
            evaluate_and_dispatch_notifications(
                cfg,
                {"codex": _ok_codex_view(100.0, new_reset)},
                {},
                state,
                t_morning,
                t_morning,
                dispatch_fn=fake_dispatch,
            )
            self.assertEqual(len(sent), 1)
            self.assertIn("恢复", sent[0][2])

    def test_stale_and_error_views_never_trigger_notifications_or_state_changes(self) -> None:
        """Constraint #3: stale/error/reauth_required must never drive notifier state machine."""
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config({"HOME": tmp})
            state = load_state_v3(cfg)
            t0 = datetime(2026, 12, 15, 11, 0, 0, tzinfo=timezone.utc)
            stale_codex = _ok_codex_view(0.0, t0 + timedelta(hours=2))
            stale_codex["state"] = "stale"
            sent = []
            evaluate_and_dispatch_notifications(
                cfg,
                {"codex": stale_codex, "gemini_cli": {"state": "reauth_required"}},
                {},
                state,
                t0,
                t0,
                dispatch_fn=lambda *a: sent.append(a),
            )
            self.assertEqual(sent, [])
            self.assertEqual(state["providers"]["codex"]["notify_state"], {})

    def test_osascript_argv_injection_safety_and_terminal_notifier_homebrew_probe(self) -> None:
        # 1) osascript fallback must pass user text via argv (never string interpolation into AppleScript!)
        evil_msg = 'quota "99%" \\ $(touch /tmp/pwn) & `id`'
        evil_title = 'AI "Quota" \'Alert\''
        with mock.patch("ai_quota.notifier.find_terminal_notifier", return_value=None), mock.patch(
            "ai_quota.notifier.subprocess.run"
        ) as run_mock:
            dispatch_macos_notification(evil_title, "Codex", evil_msg, "ai-quota-codex")
            self.assertTrue(run_mock.called)
            cmd = run_mock.call_args[0][0]
            self.assertEqual(cmd[0], "/usr/bin/osascript")
            self.assertIn("on run argv", cmd[2])
            self.assertNotIn("pwn", cmd[2])
            self.assertNotIn("99%", cmd[2])
            self.assertIn(evil_msg, cmd[3:])
            self.assertEqual(run_mock.call_args[1]["timeout"], 3)

        # 2) terminal-notifier explicit Homebrew path probe when PATH lacks /opt/homebrew/bin
        with mock.patch("shutil.which", return_value=None), mock.patch(
            "os.path.isfile", side_effect=lambda p: p == "/opt/homebrew/bin/terminal-notifier"
        ), mock.patch("os.access", return_value=True):
            found = find_terminal_notifier()
            self.assertEqual(found, "/opt/homebrew/bin/terminal-notifier")

    def test_mute_cli_exits_0_without_network_and_concurrent_save_preserves_mute(self) -> None:
        """Constraint #4: --mute/--unmute exit 0 with zero network calls; save_state_v3 preserves disk muted_until."""
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config({"HOME": tmp})
            t0 = datetime(2026, 12, 15, 11, 0, 0, tzinfo=timezone.utc)
            # Load stale in-memory state before mute happens (simulating concurrent scheduled refresh)
            in_flight_state = load_state_v3(cfg)
            self.assertIsNone(in_flight_state["muted_until"])

            # User clicks --mute 3600 while refresh is in flight
            with mock.patch("urllib.request.urlopen", side_effect=AssertionError("Mute must not call network")):
                rc = run_cli(["--mute", "3600"], cfg=cfg, now_utc=t0)
            self.assertEqual(rc, 0)
            disk_after_mute = load_state_v3(cfg)
            self.assertIsNotNone(disk_after_mute["muted_until"])

            # In-flight refresh finishes and saves state_v3 -> MUST preserve disk muted_until!
            saved = save_state_v3(cfg, in_flight_state, now_utc=t0 + timedelta(seconds=5), preserve_disk_mute=True)
            self.assertEqual(saved["muted_until"], disk_after_mute["muted_until"])

            # Renderer shows unmute action when muted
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
            lines_muted = []
            render_dashboard(
                cfg, t0, token_stats, None, None, None, muted_until=saved["muted_until"], emit=lines_muted.append
            )
            self.assertIn("--unmute", "\n".join(lines_muted))

            # Unmute clears muted_until
            rc_unmute = run_cli(["--unmute"], cfg=cfg, now_utc=t0 + timedelta(seconds=10))
            self.assertEqual(rc_unmute, 0)
            self.assertIsNone(load_state_v3(cfg)["muted_until"])

            lines_unmuted = []
            render_dashboard(cfg, t0, token_stats, None, None, None, muted_until=None, emit=lines_unmuted.append)
            self.assertIn("--mute", "\n".join(lines_unmuted))


if __name__ == "__main__":
    unittest.main()
