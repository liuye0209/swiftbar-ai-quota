"""Offline resilience tests for Antigravity, Gemini OAuth, and Codex providers."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from ai_quota.config import load_config
from ai_quota.providers.antigravity_quota import discover_antigravity_candidates, fetch_antigravity_quota
from ai_quota.providers.codex_quota import fetch_codex_quota
from ai_quota.providers.gemini_quota import fetch_gemini_oauth_quota


class ProvidersResilienceTests(unittest.TestCase):
    def test_hub_file_deleted_mid_sort_does_not_crash(self) -> None:
        """Regression test for unguarded os.path.getmtime FileNotFoundError race."""
        with tempfile.TemporaryDirectory() as tmp:
            daemon_dir = os.path.join(tmp, ".gemini", "antigravity", "daemon")
            os.makedirs(daemon_dir)
            hub_a = os.path.join(daemon_dir, "hub_a.json")
            hub_b = os.path.join(daemon_dir, "hub_b.json")
            for p in (hub_a, hub_b):
                with open(p, "w", encoding="utf-8") as fh:
                    json.dump({"pid": 99999999, "csrfToken": "tok", "httpPort": 12345}, fh)

            cfg = load_config({"HOME": tmp})
            real_getmtime = os.path.getmtime

            def flaky_getmtime(path: str) -> float:
                if path.endswith("hub_a.json"):
                    raise FileNotFoundError(path)
                return real_getmtime(path)

            with mock.patch("os.path.getmtime", side_effect=flaky_getmtime), mock.patch(
                "ai_quota.providers.antigravity_quota.subprocess.check_output",
                side_effect=OSError("no pgrep"),
            ):
                candidates = discover_antigravity_candidates(cfg)
            self.assertIsInstance(candidates, list)

    def test_feature_toggles_disable_credential_reads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            creds_path = os.path.join(tmp, ".gemini", "oauth_creds.json")
            codex_path = os.path.join(tmp, ".codex", "auth.json")
            os.makedirs(os.path.dirname(creds_path))
            os.makedirs(os.path.dirname(codex_path))
            with open(creds_path, "w", encoding="utf-8") as fh:
                json.dump({"access_token": "should-not-be-read"}, fh)
            with open(codex_path, "w", encoding="utf-8") as fh:
                json.dump({"access_token": "should-not-be-read"}, fh)

            cfg = load_config({
                "HOME": tmp,
                "AI_QUOTA_ENABLE_ANTIGRAVITY": "false",
                "AI_QUOTA_ENABLE_GEMINI_OAUTH": "false",
                "AI_QUOTA_ENABLE_CODEX": "false",
            })
            now = datetime.now(timezone.utc)
            with mock.patch("urllib.request.urlopen", side_effect=AssertionError("Network must not be called")):
                self.assertIsNone(fetch_antigravity_quota(cfg, now))
                self.assertIsNone(fetch_gemini_oauth_quota(cfg, now))
                self.assertIsNone(fetch_codex_quota(cfg, now))

    def test_codex_error_is_sanitized(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            auth_path = os.path.join(tmp, ".codex", "auth.json")
            os.makedirs(os.path.dirname(auth_path))
            with open(auth_path, "w", encoding="utf-8") as fh:
                json.dump({"tokens": {"access_token": "top_secret_codex_jwt"}}, fh)

            cfg = load_config({"HOME": tmp})
            now = datetime.now(timezone.utc)
            boom = RuntimeError("proxy https://me:my_pwd@corp.local failed with Bearer top_secret_codex_jwt")
            with mock.patch("urllib.request.urlopen", side_effect=boom):
                res = fetch_codex_quota(cfg, now)
            self.assertIsNotNone(res)
            self.assertEqual(res["status"], "error")
            self.assertNotIn("my_pwd", res["error"])
            self.assertNotIn("top_secret_codex_jwt", res["error"])

    def test_antigravity_handles_none_model_label(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config({"HOME": tmp})
            now = datetime.now(timezone.utc)
            fake_status = {
                "userStatus": {
                    "planStatus": {"planInfo": {"planName": "Team"}},
                    "cascadeModelConfigData": {
                        "clientModelConfigs": [
                            {
                                "label": None,
                                "modelOrAlias": {"model": None},
                                "quotaInfo": {"remainingFraction": 0.6},
                            }
                        ]
                    },
                }
            }
            with mock.patch(
                "ai_quota.providers.antigravity_quota.discover_antigravity_candidates",
                return_value=[(12345, "tok", False, "hub_1.json")],
            ), mock.patch(
                "ai_quota.providers.antigravity_quota.http_post_json",
                side_effect=[fake_status, {"response": {"groups": []}}],
            ):
                res = fetch_antigravity_quota(cfg, now)
            self.assertIsNotNone(res)
            self.assertEqual(res["models"][0]["label"], "Unknown")
            self.assertIsInstance(res["models"][0]["label"].lower(), str)


if __name__ == "__main__":
    unittest.main()
