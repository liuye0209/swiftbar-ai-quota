"""Offline tests for Phase 2: Gemini OAuth auto-refresh, flock double-check, 401 retry, circuit breaker, and lossless write-back."""

from __future__ import annotations

import io
import json
import os
import stat
import tempfile
import threading
import time
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from unittest import mock

from ai_quota.auth.oauth import (
    AUTH_CIRCUIT_BREAKER_SEC,
    get_valid_gemini_token,
)
from ai_quota.config import load_config
from ai_quota.providers.base import ERROR_AUTH_EXPIRED, ERROR_NONE, ERROR_TRANSIENT
from ai_quota.providers.gemini_quota import fetch_gemini_oauth_result
from ai_quota.renderer import render_dashboard
from ai_quota.storage import empty_bucket, load_state_v3, reconcile_provider_results


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *_args) -> bool:
        return False


def _http_error(code: int, body: str = "{}") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        url="https://oauth2.googleapis.com/token",
        code=code,
        msg=f"HTTP {code}",
        hdrs=None,
        fp=io.BytesIO(body.encode("utf-8")),
    )


class GeminiOAuthRefreshTests(unittest.TestCase):
    def test_fast_path_reuses_valid_token_without_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            creds_path = os.path.join(tmp, ".gemini", "oauth_creds.json")
            os.makedirs(os.path.dirname(creds_path))
            now = datetime(2026, 12, 15, 10, 0, 0, tzinfo=timezone.utc)
            with open(creds_path, "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "access_token": "valid_tok_123",
                        "refresh_token": "ref_tok",
                        "expiry_date": int((now + timedelta(seconds=600)).timestamp() * 1000),
                        "client_id": "cid",
                        "client_secret": "csec",
                    },
                    fh,
                )
            cfg = load_config({"HOME": tmp})
            with mock.patch("urllib.request.urlopen", side_effect=AssertionError("Must not refresh")):
                res = get_valid_gemini_token(cfg, now, state_entry={})
            self.assertEqual(res.error_kind, ERROR_NONE)
            self.assertEqual(res.access_token, "valid_tok_123")
            self.assertFalse(res.refreshed)

    def test_concurrent_refresh_double_checked_flock_calls_upstream_once_and_writes_losslessly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            creds_path = os.path.join(tmp, ".gemini", "oauth_creds.json")
            os.makedirs(os.path.dirname(creds_path))
            now = datetime(2026, 12, 15, 10, 0, 0, tzinfo=timezone.utc)
            orig_creds = {
                "access_token": "expiring_tok",
                "refresh_token": "keep_my_refresh_tok",
                "expiry_date": int((now + timedelta(seconds=120)).timestamp() * 1000),
                "client_id": "cid",
                "client_secret": "csec",
                "id_token": "preserve_id_token",
                "scope": "openid email",
                "custom_unknown_field": {"nested": True},
            }
            with open(creds_path, "w", encoding="utf-8") as fh:
                json.dump(orig_creds, fh)

            cfg = load_config({"HOME": tmp})
            refresh_calls = []
            call_lock = threading.Lock()

            def slow_refresh(*_args, **_kwargs):
                with call_lock:
                    refresh_calls.append(1)
                time.sleep(0.15)
                return _FakeResponse({"access_token": "fresh_tok_999", "expires_in": 3600})

            results = []

            def worker():
                results.append(get_valid_gemini_token(cfg, now, state_entry={}))

            with mock.patch("urllib.request.urlopen", side_effect=slow_refresh):
                t1 = threading.Thread(target=worker)
                t2 = threading.Thread(target=worker)
                t1.start()
                t2.start()
                t1.join(timeout=5)
                t2.join(timeout=5)

            self.assertEqual(len(results), 2)
            self.assertEqual(len(refresh_calls), 1, "Double-checked flock must prevent duplicate refresh_token rotation")
            for r in results:
                self.assertEqual(r.error_kind, ERROR_NONE)
                self.assertEqual(r.access_token, "fresh_tok_999")

            # Verify lossless 0o600 write-back
            self.assertEqual(stat.S_IMODE(os.stat(creds_path).st_mode), 0o600)
            with open(creds_path, "r", encoding="utf-8") as fh:
                saved = json.load(fh)
            self.assertEqual(saved["access_token"], "fresh_tok_999")
            self.assertEqual(saved["refresh_token"], "keep_my_refresh_tok")
            self.assertEqual(saved["id_token"], "preserve_id_token")
            self.assertEqual(saved["scope"], "openid email")
            self.assertEqual(saved["custom_unknown_field"], {"nested": True})
            self.assertGreater(saved["expiry_date"], int((now + timedelta(seconds=3000)).timestamp() * 1000))

    def test_http_401_triggers_single_force_refresh_and_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            creds_path = os.path.join(tmp, ".gemini", "oauth_creds.json")
            os.makedirs(os.path.dirname(creds_path))
            now = datetime(2026, 12, 15, 10, 0, 0, tzinfo=timezone.utc)
            with open(creds_path, "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "access_token": "stale_server_revoked_tok",
                        "refresh_token": "ref_tok",
                        "expiry_date": int((now + timedelta(seconds=1800)).timestamp() * 1000),
                        "client_id": "cid",
                        "client_secret": "csec",
                    },
                    fh,
                )
            cfg = load_config({"HOME": tmp})
            quota_payload = {
                "buckets": [
                    {
                        "modelId": "gemini-2.5-pro",
                        "remainingFraction": 0.8,
                        "resetTime": "2026-12-16T00:00:00Z",
                    }
                ]
            }
            seen_urls = []

            def fake_urlopen(req, **_kwargs):
                seen_urls.append(req.full_url)
                if "oauth2.googleapis.com" in req.full_url:
                    return _FakeResponse({"access_token": "retried_tok", "expires_in": 3600})
                auth_hdr = req.get_header("Authorization")
                if auth_hdr == "Bearer stale_server_revoked_tok":
                    raise _http_error(401, '{"error": "unauthorized"}')
                return _FakeResponse(quota_payload)

            with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
                res = fetch_gemini_oauth_result(cfg, now, state_entry={})

            self.assertTrue(res.ok)
            self.assertEqual(len(seen_urls), 3)  # 401 quota -> refresh -> retry quota
            self.assertAlmostEqual(res.snapshot["buckets"][0]["pct"], 80.0)

    def test_invalid_grant_opens_6h_circuit_breaker_and_creds_update_auto_resets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            creds_path = os.path.join(tmp, ".gemini", "oauth_creds.json")
            os.makedirs(os.path.dirname(creds_path))
            now = datetime(2026, 12, 15, 10, 0, 0, tzinfo=timezone.utc)
            with open(creds_path, "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "access_token": "expired_tok",
                        "refresh_token": "revoked_ref",
                        "expiry_date": int((now - timedelta(seconds=60)).timestamp() * 1000),
                        "client_id": "cid",
                        "client_secret": "csec",
                    },
                    fh,
                )
            cfg = load_config({"HOME": tmp})
            state = load_state_v3(cfg)
            gem_state = state["providers"]["gemini_cli"]

            with mock.patch(
                "urllib.request.urlopen",
                side_effect=_http_error(400, '{"error": "invalid_grant"}'),
            ):
                res1 = fetch_gemini_oauth_result(cfg, now, state_entry=gem_state)

            self.assertEqual(res1.error_kind, ERROR_AUTH_EXPIRED)
            self.assertIsNotNone(gem_state.get("auth_circuit_open_until"))
            self.assertIsNotNone(gem_state.get("auth_circuit_creds_fp"))
            views, persisted = reconcile_provider_results(
                cfg, {"gemini_cli": res1}, now, state=state, persist=True
            )
            self.assertEqual(views["gemini_cli"]["state"], "reauth_required")
            self.assertIsNotNone(persisted["providers"]["gemini_cli"]["auth_circuit_open_until"])

            # 1 hour later with unchanged creds -> circuit breaker must block network call
            t_later = now + timedelta(hours=1)
            with mock.patch("urllib.request.urlopen", side_effect=AssertionError("Circuit must stay open")):
                res2 = fetch_gemini_oauth_result(cfg, t_later, state_entry=persisted["providers"]["gemini_cli"])
            self.assertEqual(res2.error_kind, ERROR_AUTH_EXPIRED)

            # User re-logs in -> creds file updated with fresh valid token -> circuit MUST auto-reset immediately!
            with open(creds_path, "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "access_token": "relogged_fresh_tok",
                        "refresh_token": "new_ref",
                        "expiry_date": int((t_later + timedelta(hours=1)).timestamp() * 1000),
                        "client_id": "cid",
                        "client_secret": "csec",
                    },
                    fh,
                )
            quota_payload = {
                "buckets": [
                    {"modelId": "gemini-2.5-pro", "remainingFraction": 0.9, "resetTime": "2026-12-16T00:00:00Z"}
                ]
            }
            with mock.patch("urllib.request.urlopen", return_value=_FakeResponse(quota_payload)):
                res3 = fetch_gemini_oauth_result(cfg, t_later, state_entry=persisted["providers"]["gemini_cli"])
            self.assertTrue(res3.ok)
            self.assertIsNone(persisted["providers"]["gemini_cli"]["auth_circuit_open_until"])

            # Verify 6-hour duration constant
            self.assertEqual(AUTH_CIRCUIT_BREAKER_SEC, 6 * 3600)

    def test_transient_refresh_5xx_does_not_open_circuit_breaker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            creds_path = os.path.join(tmp, ".gemini", "oauth_creds.json")
            os.makedirs(os.path.dirname(creds_path))
            now = datetime(2026, 12, 15, 10, 0, 0, tzinfo=timezone.utc)
            with open(creds_path, "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "access_token": "expired_tok",
                        "refresh_token": "ref_tok",
                        "expiry_date": int((now - timedelta(seconds=10)).timestamp() * 1000),
                        "client_id": "cid",
                        "client_secret": "csec",
                    },
                    fh,
                )
            cfg = load_config({"HOME": tmp})
            gem_state = {}
            with mock.patch("urllib.request.urlopen", side_effect=_http_error(503, "unavailable")):
                res = fetch_gemini_oauth_result(cfg, now, state_entry=gem_state)
            self.assertEqual(res.error_kind, ERROR_TRANSIENT)
            self.assertIsNone(gem_state.get("auth_circuit_open_until"))

    def test_missing_client_config_allows_non_expired_token_in_300s_margin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            creds_path = os.path.join(tmp, ".gemini", "oauth_creds.json")
            os.makedirs(os.path.dirname(creds_path))
            now = datetime(2026, 12, 15, 10, 0, 0, tzinfo=timezone.utc)
            # Inside 300s proactive margin (120s left), NO client_id / client_secret configured
            with open(creds_path, "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "access_token": "still_valid_120s_tok",
                        "refresh_token": "ref_tok",
                        "expiry_date": int((now + timedelta(seconds=120)).timestamp() * 1000),
                    },
                    fh,
                )
            cfg = load_config({"HOME": tmp})
            gem_state = {}
            quota_payload = {
                "buckets": [
                    {"modelId": "gemini-2.5-flash", "remainingFraction": 0.95, "resetTime": "2026-12-16T00:00:00Z"}
                ]
            }
            with mock.patch("urllib.request.urlopen", return_value=_FakeResponse(quota_payload)):
                res = fetch_gemini_oauth_result(cfg, now, state_entry=gem_state)
            self.assertTrue(res.ok)
            self.assertIsNone(gem_state.get("auth_circuit_open_until"))

            # Once actually expired (now + 180s > expiry_date), degrade to auth_expired
            res_exp = fetch_gemini_oauth_result(cfg, now + timedelta(seconds=180), state_entry=gem_state)
            self.assertEqual(res_exp.error_kind, ERROR_AUTH_EXPIRED)

    def test_renderer_shows_top_relogin_action_when_gemini_reauth_required(self) -> None:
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
            gem_reauth = {
                "status": "reauth_required",
                "state": "reauth_required",
                "error": "OAuth 凭证已失效",
                "error_kind": ERROR_AUTH_EXPIRED,
            }
            lines = []
            render_dashboard(cfg, now_local, token_stats, None, gem_reauth, None, emit=lines.append)
            sep_idx = lines.index("---")
            # Re-login action should appear near the very top right after the menu bar separator
            top_block = "\n".join(lines[sep_idx + 1 : sep_idx + 5])
            self.assertIn("重新登录", top_block)
            self.assertIn("terminal=true", top_block)
            self.assertIn("refresh=true", top_block)


if __name__ == "__main__":
    unittest.main()
