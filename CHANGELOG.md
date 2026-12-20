# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.3.0] - 2026-12-20

### Added
- Pure-stdlib USD & CNY token cost analytics (`src/ai_quota/analytics/cost.py`) with per-source and per-type (`input`, `cache_read`, `cache_write`, `output`) pricing and `default` fallback rates.
- 24-hour local USD→CNY FX rate caching (`fx_rate_cache.json`, `0600` atomic writes, `≤ 1.8s` timeout) with multi-level offline fallback (`cache` → `live` → `cache_stale` → built-in `7.25` default).
- Approximate CNY formatting (`0` → `¥0.00`, `< ¥1` → two decimals `≈¥0.48`, `>= ¥1` → rounded integer `≈¥199` / `≈¥2,317`).
- Compact `≈¥` daily spend in the menu bar (without overriding quota status colors) and Today / Month / Year token & USD/CNY cost totals in the menu bar tooltip.
- Top-of-menu **Today Token Cost** (`💰 今日 Token 花费`) panel with tiered daily CNY spend colors (`< ¥30` green, `¥30–¥100` orange, `> ¥100` red) and per-source cost breakdown submenu.
- Aligned USD/CNY cost columns across Month and Year submenus, including per-source cumulative costs and daily / monthly history rows (`month_day_sources` & `year_month_sources` in `storage.py`).
- `--login-gemini` launcher in `plugin/ai_quota.2m.sh` (with optional `AI_QUOTA_GEMINI_BIN` override) that resolves symlinked Node / Gemini CLI binary paths for SwiftBar GUI environments.
- 15 new offline unit tests covering cost calculation, FX caching/fallback, CNY formatting, proxy bypass, and renderer output.

### Fixed
- Bypass system HTTP proxies when calling local loopback (`127.0.0.1` / `localhost` / `::1`) Antigravity RPC endpoints so local proxy rules never break daemon polling.

## [1.2.0] - 2026-12-15

### Added
- Unified `FetchResult` provider model and `fcntl.flock`-serialized `state_v3.json` persistence (auto-migrated from legacy `quota_snapshot.json`) with per-pool stale fallback (`reset_at` & `stale_ttl_sec` filtering, `~Xm前` badges) and 60-point `ok`-only ring buffers.
- Gemini CLI OAuth auto-renewal (`src/ai_quota/auth/oauth.py`) using a lock-free fast path plus `fcntl.flock` double-checked locking, single HTTP 401 retry, lossless `0600` write-back, 6-hour `invalid_grant` circuit breaker (auto-reset on local credential update), and top-of-menu one-click re-login item.
- Pure-function burn-rate pace & ETA-to-limit analytics (`src/ai_quota/analytics/pace.py`) with continuous window slicing, anti-jitter threshold filtering, cold-start uniform burn baselines, and `at_risk` countdown alerts.
- Tiered macOS notifications (`src/ai_quota/notifier.py`) with per-pool hysteresis state machine (`normal` → `warning` → `critical` → `exhausted` + recovery), cooldown, same-day & cross-midnight quiet hours, `terminal-notifier` / argv-safe `osascript` delivery, and `--mute` / `--unmute` CLI & menu actions.
- Structured `~/.config/swiftbar-ai-quota/config.json` configuration support and bilingual `README.md` / `README.zh-CN.md`.
- 27 new offline unit tests covering v3 state migration, stale fallback, OAuth refresh, pace analytics, and notification delivery.

## [1.1.0] - 2026-12-08

### Fixed
- WAL-safe read-only SQLite reader (`sqlite_utils.py`, `0700`/`0600` temp WAL fallback) so cleanly-closed Antigravity and Codex databases are never silently skipped.
- Codex CLI rollout JSONL parsing/deduplication, numeric `state_*.sqlite` ordering, Gemini CLI `.jsonl` discovery with cached/thoughts token accounting, and v1→v2 storage reconciliation.
- Multi-window quota bottleneck selection, dynamic Codex window labels & additional pools, Antigravity `groupedModels` collapsing / fallback pool synthesis, Gemini `_vertex` / `tokenType` deduplication, and provider status badge isolation.

### Changed
- Pinned Python 3.9 CI test job to `ubuntu-24.04` and hardened `.gitignore`.

## [1.0.0] - 2026-12-07

### Added
- Initial open-source release of **SwiftBar AI Quota & Token Monitor** for macOS SwiftBar (Python 3.9+, zero third-party dependencies).
- Real-time quota monitoring and persistent Today / Month / Year token analytics for Google Antigravity, Gemini CLI, and Codex CLI.
- Built-in pure-Python Protobuf wire decoder (`protobuf_wire.py`), Union-Find deduplication for Antigravity SQLite token logs, SHA-256 cache keys, `0700`/`0600` owner-only storage, credential redaction, and loopback-only self-signed TLS relaxation.
- Symlink-based `scripts/install.sh` and `scripts/uninstall.sh` deployment scripts, `.env.example`, and offline test suite.

[1.3.0]: https://github.com/liuye0209/swiftbar-ai-quota/compare/v1.2.0...v1.3.0
[1.2.0]: https://github.com/liuye0209/swiftbar-ai-quota/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/liuye0209/swiftbar-ai-quota/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/liuye0209/swiftbar-ai-quota/releases/tag/v1.0.0
