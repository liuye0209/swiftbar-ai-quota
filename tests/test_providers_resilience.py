"""Offline resilience tests for Antigravity, Gemini OAuth, and Codex providers."""

from __future__ import annotations

import http.server
import json
import os
import ssl
import tempfile
import threading
import unittest
import urllib.request
from datetime import datetime, timezone
from unittest import mock

from ai_quota.config import load_config
from ai_quota.providers.antigravity_quota import (
    discover_antigravity_candidates,
    fetch_antigravity_quota,
    http_post_json,
)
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

    def test_antigravity_loopback_http_post_bypasses_system_proxy(self) -> None:
        """Loopback Antigravity RPC must bypass macOS/env HTTP proxies (e.g. Clash 127.0.0.1:7890)."""
        received_headers = {}

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                _ = self.rfile.read(length)
                received_headers["csrf"] = self.headers.get("X-Codeium-Csrf-Token")
                body = json.dumps({"userStatus": {"ok": True}}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, _format: str, *_args) -> None:
                return

        server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            broken_proxies = {"http": "http://127.0.0.1:1", "https": "http://127.0.0.1:1"}
            with mock.patch("urllib.request.getproxies", return_value=broken_proxies), mock.patch(
                "urllib.request.proxy_bypass", return_value=False
            ):
                data = http_post_json(
                    port=port,
                    token="loopback-csrf-tok",
                    use_tls=False,
                    endpoint="/exa.language_server_pb.LanguageServerService/GetUserStatus",
                    payload={"metadata": {"ideName": "antigravity"}},
                    timeout_sec=2.0,
                )
            self.assertEqual(data, {"userStatus": {"ok": True}})
            self.assertEqual(received_headers.get("csrf"), "loopback-csrf-tok")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2.0)

    def test_antigravity_loopback_https_uses_no_proxy_opener_with_tls_context(self) -> None:
        """Loopback HTTPS RPC must disable proxies while keeping the loopback SSL context."""

        class _FakeResp:
            def read(self) -> bytes:
                return b'{"ok": true}'

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        captured_handlers = []

        class _FakeOpener:
            def open(self, req, timeout=None):
                self.req = req
                self.timeout = timeout
                return _FakeResp()

        fake_opener = _FakeOpener()

        def _capture_opener(*handlers):
            captured_handlers.extend(handlers)
            return fake_opener

        with mock.patch("urllib.request.build_opener", side_effect=_capture_opener):
            res = http_post_json(
                port=52204,
                token="tok",
                use_tls=True,
                endpoint="/test",
                payload={},
                timeout_sec=3.0,
                allow_self_signed=True,
                host="localhost",
            )

        self.assertEqual(res, {"ok": True})
        proxy_handlers = [h for h in captured_handlers if isinstance(h, urllib.request.ProxyHandler)]
        https_handlers = [h for h in captured_handlers if isinstance(h, urllib.request.HTTPSHandler)]
        self.assertEqual(len(proxy_handlers), 1)
        self.assertEqual(proxy_handlers[0].proxies, {})
        self.assertEqual(len(https_handlers), 1)
        self.assertEqual(https_handlers[0]._context.verify_mode, ssl.CERT_NONE)

    def test_antigravity_non_loopback_refuses_self_signed_tls(self) -> None:
        """Failure path: non-loopback hosts must still refuse insecure self-signed TLS."""
        with self.assertRaises(ValueError):
            http_post_json(
                port=443,
                token="tok",
                use_tls=True,
                endpoint="/test",
                payload={},
                allow_self_signed=True,
                host="example.com",
            )


if __name__ == "__main__":
    unittest.main()
