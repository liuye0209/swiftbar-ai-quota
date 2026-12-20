"""Offline tests for SwiftBar rendering, global fallback, timeout budget, and install scripts."""

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

from ai_quota.__main__ import run_plugin
from ai_quota.config import load_config
from ai_quota.renderer import render_dashboard
from ai_quota.storage import empty_bucket


REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PLUGIN_SH = os.path.join(REPO_ROOT, "plugin", "ai_quota.2m.sh")
INSTALL_SH = os.path.join(REPO_ROOT, "scripts", "install.sh")
UNINSTALL_SH = os.path.join(REPO_ROOT, "scripts", "uninstall.sh")


class RendererAndEntryTests(unittest.TestCase):
    def test_dashboard_redacts_home_and_gates_debug_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = os.path.join(tmp, "alice_home")
            os.makedirs(fake_home)
            cfg = load_config({"HOME": fake_home, "AI_QUOTA_DEBUG_MODE": "false"})
            now_local = datetime(2026, 12, 7, 17, 0, 0, tzinfo=timezone.utc)
            token_stats = {
                "today_key": "2026-12-07",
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
            ag = {
                "source": "hub_private_999.json",
                "plan_name": "Pro",
                "credits": None,
                "groups": [],
                "models": [],
            }
            lines = []
            render_dashboard(cfg, now_local, token_stats, ag, None, None, emit=lines.append)
            joined = "\n".join(lines)

            self.assertIn("---", lines)
            self.assertIn("shell=/usr/bin/open", joined)
            self.assertNotIn("bash=/usr/bin/open", joined)
            self.assertIn('tooltip="~/.config/swiftbar-ai-quota/token_stats.json"', joined)
            self.assertNotIn("hub_private_999.json", joined)

            # Debug mode explicitly reveals local daemon source label
            cfg_debug = load_config({"HOME": fake_home, "AI_QUOTA_DEBUG_MODE": "true"})
            debug_lines = []
            render_dashboard(cfg_debug, now_local, token_stats, ag, None, None, emit=debug_lines.append)
            self.assertIn("hub_private_999.json", "\n".join(debug_lines))

    def test_global_fallback_catches_fatal_errors_and_sanitizes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config({"HOME": tmp})
            lines = []
            fatal_exc = RuntimeError(f"boom Bearer secret_xyz_123 at {tmp}/secret.json")
            with mock.patch("ai_quota.__main__.render_dashboard", side_effect=fatal_exc), mock.patch(
                "ai_quota.__main__.sync_and_aggregate_token_stats",
                return_value={
                    "today_key": "2026-12-07",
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
                },
            ), mock.patch("ai_quota.__main__.fetch_antigravity_quota", return_value=None), mock.patch(
                "ai_quota.__main__.fetch_gemini_oauth_quota", return_value=None
            ), mock.patch("ai_quota.__main__.fetch_codex_quota", return_value=None):
                rc = run_plugin(cfg=cfg, emit=lines.append)

            self.assertEqual(rc, 0)
            output = "\n".join(lines)
            self.assertIn("⚠️ AI Quota 异常", lines[0])
            self.assertIn("---", lines)
            self.assertIn("refresh=true", output)
            self.assertNotIn("secret_xyz_123", output)
            self.assertTrue(os.path.isfile(cfg.log_path))
            self.assertEqual(stat.S_IMODE(os.stat(cfg.log_path).st_mode), 0o600)
            with open(cfg.log_path, "r", encoding="utf-8") as fh:
                self.assertNotIn("secret_xyz_123", fh.read())

    def test_total_budget_prevents_hanging_worker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config({"HOME": tmp, "AI_QUOTA_TOTAL_BUDGET_SEC": "2"})

            def slow_worker(*_args, **_kwargs):
                time.sleep(5)
                return None

            lines = []
            start = time.monotonic()
            with mock.patch("ai_quota.__main__.sync_and_aggregate_token_stats", return_value={
                "today_key": "2026-12-07",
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
            }), mock.patch("ai_quota.__main__.fetch_antigravity_quota", side_effect=slow_worker), mock.patch(
                "ai_quota.__main__.fetch_gemini_oauth_quota", return_value=None
            ), mock.patch("ai_quota.__main__.fetch_codex_quota", return_value=None):
                rc = run_plugin(cfg=cfg, emit=lines.append)
            elapsed = time.monotonic() - start

            self.assertEqual(rc, 0)
            self.assertLess(elapsed, 3.8)
            self.assertIn("antigravity 拉取超时", "\n".join(lines))

    def test_minimal_gui_path_shell_wrapper_and_install_uninstall(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plugin_dir = os.path.join(tmp, "swiftbar_plugins")
            os.makedirs(plugin_dir)
            legacy_py = os.path.join(plugin_dir, "ai_quota.2m.py")
            with open(legacy_py, "w", encoding="utf-8") as fh:
                fh.write("# legacy plugin\n")

            env = {
                "HOME": tmp,
                "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            }
            # Install into isolated plugin_dir
            res_install = subprocess.run(
                [INSTALL_SH, "--plugin-dir", plugin_dir, "--interval", "2m"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_install.returncode, 0, res_install.stderr)
            installed_link = os.path.join(plugin_dir, "ai_quota.2m.sh")
            self.assertTrue(os.path.islink(installed_link))
            self.assertFalse(os.path.exists(legacy_py))

            # Verify backup was moved OUTSIDE plugin_dir with 0600 permissions
            backup_dir = os.path.join(tmp, ".config", "swiftbar-ai-quota", "backups")
            backups = os.listdir(backup_dir)
            self.assertEqual(len(backups), 1)
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(backup_dir, backups[0])).st_mode), 0o600)

            # Run symlinked plugin under minimal GUI PATH
            res_run = subprocess.run(
                [installed_link],
                env=env,
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
            )
            self.assertEqual(res_run.returncode, 0, res_run.stderr)
            self.assertIn("\n---\n", res_run.stdout)
            self.assertIn("refresh=true", res_run.stdout)

            # Uninstall preserves data by default
            res_uninstall = subprocess.run(
                [UNINSTALL_SH, "--plugin-dir", plugin_dir],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_uninstall.returncode, 0, res_uninstall.stderr)
            self.assertFalse(os.path.exists(installed_link))
            self.assertTrue(os.path.isdir(os.path.join(tmp, ".config", "swiftbar-ai-quota")))

    def test_renderer_reauth_action_uses_plugin_entry_login_gemini(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plugin_entry = os.path.join(tmp, "ai_quota.2m.sh")
            cfg = load_config({"HOME": tmp, "AI_QUOTA_PLUGIN_ENTRY": plugin_entry})
            now_local = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)
            token_stats = {
                "today_key": "2026-12-16",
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
            gem_reauth = {
                "status": "reauth_required",
                "state": "reauth_required",
                "error": "OAuth 凭证已过期",
            }
            lines = []
            render_dashboard(cfg, now_local, token_stats, None, gem_reauth, None, emit=lines.append)
            joined = "\n".join(lines)
            self.assertIn(f'shell="{plugin_entry}" param1=--login-gemini terminal=true refresh=true', joined)
            self.assertNotIn("shell=/usr/bin/env param1=gemini", joined)

    def test_login_gemini_resolves_symlink_sibling_node_and_handles_missing_bin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            real_bin = os.path.join(tmp, "nvm", "v22.23.5", "bin")
            link_bin = os.path.join(tmp, "links")
            os.makedirs(real_bin)
            os.makedirs(link_bin)

            fake_node = os.path.join(real_bin, "node")
            with open(fake_node, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\necho 'fake-node-ok'\n")
            os.chmod(fake_node, 0o755)

            fake_gemini = os.path.join(real_bin, "gemini")
            with open(fake_gemini, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\ncommand -v node\nnode\necho \"ARGS:$*\"\n")
            os.chmod(fake_gemini, 0o755)

            linked_gemini = os.path.join(link_bin, "gemini")
            os.symlink(fake_gemini, linked_gemini)

            # Happy/edge path: symlinked gemini whose sibling node only exists in real_bin
            res_ok = subprocess.run(
                [PLUGIN_SH, "--login-gemini", "--version"],
                env={
                    "HOME": tmp,
                    "PATH": "/usr/bin:/bin",
                    "AI_QUOTA_GEMINI_BIN": linked_gemini,
                },
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            self.assertEqual(res_ok.returncode, 0, res_ok.stderr)
            self.assertIn(os.path.realpath(fake_node), res_ok.stdout)
            self.assertIn("fake-node-ok", res_ok.stdout)
            self.assertIn("ARGS:--version", res_ok.stdout)

            # Failure path: explicit nonexistent AI_QUOTA_GEMINI_BIN returns clear error
            res_missing = subprocess.run(
                [PLUGIN_SH, "--login-gemini"],
                env={
                    "HOME": tmp,
                    "PATH": "/usr/bin:/bin",
                    "AI_QUOTA_GEMINI_BIN": os.path.join(tmp, "missing-gemini"),
                },
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            self.assertNotEqual(res_missing.returncode, 0)
            self.assertIn("gemini", (res_missing.stdout + res_missing.stderr).lower())


if __name__ == "__main__":
    unittest.main()
