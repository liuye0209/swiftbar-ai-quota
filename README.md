English | [简体中文](./README.zh-CN.md)

# SwiftBar AI Quota & Token Monitor

[![CI](https://github.com/liuye0209/swiftbar-ai-quota/actions/workflows/ci.yml/badge.svg)](https://github.com/liuye0209/swiftbar-ai-quota/actions/workflows/ci.yml)
[![Platform: macOS SwiftBar](https://img.shields.io/badge/macOS-SwiftBar-007AFF?style=flat-square&logo=apple&logoColor=white)](https://github.com/swiftbar/SwiftBar)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Dependencies: Zero](https://img.shields.io/badge/Dependencies-Zero-1E8E3E?style=flat-square)](#architecture--engineering-decisions)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg?style=flat-square)](./LICENSE)

Real-time macOS menu bar quota monitor and persistent Today / Month / Year token analytics for **Google Antigravity**, **Gemini CLI**, and **Codex CLI**—built for [SwiftBar](https://github.com/swiftbar/SwiftBar) with zero third-party dependencies and strict local-first privacy boundaries.

## Menu Bar Preview

```text
🟢 8.46M · ♊87% 🤖100% ⚡99%
────────────────────────────────────────────────────
📊 Token 消耗统计 · 时间维度
  📅 今日  Today  │   8.46M  ·     70 次   ▶ (Input / Cache Hit / Output / Reasoning / Source Breakdown)
  📅 本月  Month  │  56.79M  ·    776 次   ▶ (Active Days / Daily Average / Recent 7-Day Trend Bars)
  📅 本年  Year   │  56.79M  ·    776 次   ▶ (Active Days / Monthly Summary Trend Bars)
────────────────────────────────────────────────────
⚡ Antigravity 实时配额 · Pro  (🟢 额度正常)
♊ Gemini 配额池
  🟢 5h 滚动  ▰▰▰▰▰▰▰▰▰▱   87.3%  ⏱ 4h 21m (12/08 02:50)
  🟢 7d 周额  ▰▰▰▰▰▰▰▰▱▱   81.5%  ⏱ 5d 18h (12/13 16:58)
🤖 Claude / GPT 配额池
  🟢 5h 滚动  ▰▰▰▰▰▰▰▰▰▰  100.0%  ⏱ 满额 · 无需重置
  🟡 7d 周额  ▰▰▱▱▱▱▱▱▱▱   23.9%  ⏱ 4d 17h (12/12 15:54)
────────────────────────────────────────────────────
💎 Prompt Credits 积分
  🟢 月度余量  ▰▰▰▰▰▰▰▰▰▱   92.0%  (460/500)
📋 模型额度明细 (N 个)                      ▶ (Per-Model Remaining % & Reset Countdown)
────────────────────────────────────────────────────
♊ Gemini CLI OAuth                          ▶ (Optional, shown when configured)
⚡ Codex CLI · Plan
  🟢 5h 滚动  ▰▰▰▰▰▰▰▰▰▱   99.0%  ⏱ 4h 40m (12/08 03:10)
────────────────────────────────────────────────────
🕒 更新于 22:30:00
🔄 立即刷新
📂 打开统计数据文件
📁 在访达中显示数据文件
```

> **Recommended Screenshots to Add (`docs/screenshots/`)**:
> - [ ] `menubar-dark.png`: Expanded SwiftBar dropdown in macOS Dark Mode showing quota pools + Today/Month/Year bars (redact any account identifiers)
> - [ ] `menubar-light.png`: Expanded dropdown in macOS Light Mode demonstrating `#LightHex,#DarkHex` palette contrast

## Why & Key Features

When juggling multiple AI coding tools across local CLI sessions, quota resets and cumulative token consumption are scattered across opaque local databases and separate endpoints.

- **Unified Multi-Tool Visibility**: Tracks real-time rolling/weekly quotas and token totals for **Google Antigravity**, **Gemini CLI**, and **Codex CLI** in a single macOS menu bar item.
- **Persistent Monotonic Token Analytics**: Aggregates Antigravity SQLite databases (using Union-Find deduplication), Codex CLI SQLite state, and Gemini CLI chat sessions into Today / Month / Year totals that survive app restarts and log rotation.
- **Dual-Mode Native macOS Palette**: Uses SwiftBar `#LightHex,#DarkHex` colors and Menlo / PingFangSC typography for crisp Light and Dark Mode readability.
- **Graceful Degradation**: Caches sanitized quota snapshots (zero credentials) to fall back during transient network outages, and wraps unexpected failures in a valid SwiftBar fallback menu so the menu bar never breaks.

## Architecture & Engineering Decisions

### Modular Architecture

```text
swiftbar-ai-quota/
├── plugin/ai_quota.2m.sh        # [0755] SwiftBar wrapper: metadata, GUI $PATH/UTF-8 guard, Python 3.9+ probe
├── src/ai_quota/                # [0644] Pure-stdlib Python package (never directly scanned by SwiftBar)
│   ├── __main__.py              # 4-way ThreadPoolExecutor concurrency, hard time budget, fatal fallback
│   ├── config.py                # Precedence-ordered config loader (AI_QUOTA_* > VAR_* > .env > defaults)
│   ├── security.py              # 0700/0600 atomic JSON writes, SHA-256 cache keys, redaction, loopback TLS
│   ├── protobuf_wire.py         # Built-in pure-Python Protobuf wire-format decoder
│   ├── storage.py               # Legacy stats migration, monotonic daily merge, sanitized quota snapshots
│   ├── collectors/              # Local SQLite & JSON token collectors (Antigravity, Codex CLI, Gemini CLI)
│   ├── providers/               # Concurrent quota fetchers with feature toggles & error sanitization
│   └── renderer.py              # SwiftBar v2 protocol renderer (shell=, collapsed ~ tooltips)
├── scripts/
│   ├── install.sh               # [0755] Permission hardening, legacy backup, symlink deployment
│   └── uninstall.sh             # [0755] Safe symlink removal (preserves stats by default)
└── tests/                       # Offline unittest / pytest suite (no network or host credentials required)
```

### Engineering & Security Safeguards

- **Zero Third-Party Dependencies**: Runs exclusively on the Python 3.9+ standard library (`sqlite3`, `urllib`, `ssl`, `concurrent.futures`, `json`), including a custom pure-Python Protobuf wire decoder (`protobuf_wire.py`) to eliminate virtualenvs and `pip` packaging drift.
- **4-Way Concurrency & Hard Time Budget**: Runs token collection and all three quota providers concurrently via `ThreadPoolExecutor` under a hard wall-clock budget (`AI_QUOTA_TOTAL_BUDGET_SEC`, default `8.0s`) so one slow upstream never freezes SwiftBar on `Loading`.
- **SwiftBar GUI `$PATH` & Locale Hardening**: `plugin/ai_quota.2m.sh` declares `<swiftbar.environment>`, prepends `/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin`, enforces UTF-8 (`PYTHONDONTWRITEBYTECODE=1`), and checks `xcode-select -p` before probing `/usr/bin/python3` so macOS never pops up the Command Line Tools installer.
- **Owner-Only Persistence (`0700` / `0600`)**: Runtime state lives under `~/.config/swiftbar-ai-quota` (`0700`), with `token_stats.json`, `scan_cache.json`, `quota_snapshot.json`, and `plugin.log` written atomically at `0600`.
- **Zero-Path-Leak Cache Keys**: `scan_cache.json` hashes canonical database paths with `sha256:` so local usernames and conversation UUIDs are never persisted in plaintext.
- **Credential Redaction & Strict Loopback TLS**: Strips `Bearer` tokens, URL credentials, and home-directory prefixes from errors/logs; self-signed TLS relaxation is strictly restricted to loopback (`127.0.0.1` / `localhost` / `::1`) and rejected for all remote hosts.

## Quick Start

### Requirements

- **macOS** with [SwiftBar](https://github.com/swiftbar/SwiftBar) (`brew install --cask swiftbar`)
- **Python 3.9+** (Homebrew Python or Xcode Command Line Tools Python)
- One or more supported local tools: Google Antigravity, Gemini CLI, or Codex CLI

### One-Click Install (Symlink Deployment)

```bash
git clone https://github.com/liuye0209/swiftbar-ai-quota.git
cd swiftbar-ai-quota
./scripts/install.sh
```

`scripts/install.sh` automatically:
1. Detects your SwiftBar plugin directory (`defaults read com.ameba.SwiftBar PluginDirectory`, falling back to `~/.swiftbar`).
2. Sets `0755` on `plugin/ai_quota.2m.sh` and `scripts/*.sh`, and `0644` on `src/**/*.py`.
3. Backs up any legacy single-file `ai_quota*.py` plugin into `~/.config/swiftbar-ai-quota/backups/` (`0700` / `0600`).
4. Symlinks `<plugin-dir>/ai_quota.<interval>.sh -> <repo>/plugin/ai_quota.2m.sh` and prunes stale interval symlinks.

| Installer Flag / Env Var | Default | Description |
| :--- | :--- | :--- |
| `--plugin-dir <DIR>` / `SWIFTBAR_PLUGIN_DIR` | Auto-detected (fallback `~/.swiftbar`) | Override target SwiftBar plugin directory |
| `--interval <DUR>` / `SWIFTBAR_REFRESH_INTERVAL` | `2m` | Refresh interval suffix (e.g. `1m`, `2m`, `5m`, `30s`) |
| `--dry-run` | `false` | Preview actions without modifying files |
| `-h`, `--help` | — | Show usage help |

Trigger an immediate SwiftBar refresh after install:

```bash
open -g "swiftbar://refreshplugin?name=ai_quota"
```

### Uninstall

```bash
# Remove plugin symlink while preserving historical stats in ~/.config/swiftbar-ai-quota
./scripts/uninstall.sh

# Remove plugin symlink AND delete ~/.config/swiftbar-ai-quota (stats, cache, logs)
./scripts/uninstall.sh --purge-data
```

## Configuration Reference

`src/ai_quota/config.py` loads settings in strict precedence order: `AI_QUOTA_*` env vars > SwiftBar `<xbar.var>` (`VAR_*`) > `~/.config/swiftbar-ai-quota/.env` > `<repo>/.env` (see [`.env.example`](./.env.example)) > built-in defaults.

| Environment Variable | SwiftBar `<xbar.var>` | Default | Description |
| :--- | :--- | :--- | :--- |
| `AI_QUOTA_ENABLE_ANTIGRAVITY` | `VAR_ENABLE_ANTIGRAVITY` | `true` | Enable Antigravity local daemon quota & SQLite token scan |
| `AI_QUOTA_ENABLE_GEMINI_OAUTH` | `VAR_ENABLE_GEMINI_OAUTH` | `true` | Enable Gemini CLI OAuth quota & local chat token scan |
| `AI_QUOTA_ENABLE_CODEX` | `VAR_ENABLE_CODEX` | `true` | Enable Codex CLI usage quota & local SQLite token scan |
| `AI_QUOTA_TIMEOUT_SEC` | `VAR_TIMEOUT_SEC` | `4.0` *(1.0–15.0)* | Per-request HTTP timeout in seconds |
| `AI_QUOTA_TOTAL_BUDGET_SEC` | `VAR_TOTAL_BUDGET_SEC` | `max(8.0, timeout + 3.0)` *(2.0–25.0)* | Hard wall-clock timeout budget for concurrent execution |
| `AI_QUOTA_DATA_DIR` | `VAR_DATA_DIR` | `~/.config/swiftbar-ai-quota` | Custom data directory for stats, cache, snapshot, and logs |
| `AI_QUOTA_ALLOW_LOCAL_SELF_SIGNED_TLS` | `VAR_ALLOW_LOCAL_SELF_SIGNED_TLS` | `true` | Allow self-signed TLS **only** on loopback (`127.0.0.1` / `localhost` / `::1`) |
| `AI_QUOTA_DEBUG_MODE` | `VAR_DEBUG_MODE` | `false` | Show daemon source label in footer & enable redacted error logging |
| `AI_QUOTA_CA_BUNDLE` | — | *(empty)* | Optional custom PEM CA bundle path |
| `AI_QUOTA_PYTHON` | — | *(auto-detected 3.9+)* | Explicit Python interpreter path for `plugin/ai_quota.2m.sh` |
| `AI_QUOTA_GEMINI_CREDS_PATH` | — | `~/.gemini/oauth_creds.json` | Override Gemini CLI OAuth credentials path |
| `AI_QUOTA_GEMINI_CHATS_GLOB` | — | `~/.gemini/tmp/*/chats/*.json` | Override Gemini CLI chat glob (auto-scans sibling `*.jsonl`) |
| `AI_QUOTA_CODEX_DIR` | — | `~/.codex` | Override Codex CLI state directory (`sessions/*.jsonl` & `state_*.sqlite`) |
| `AI_QUOTA_CODEX_AUTH_PATH` | — | `<AI_QUOTA_CODEX_DIR>/auth.json` | Override Codex CLI auth file path |
| `AI_QUOTA_IDE_SETTINGS_PATH` | — | `~/Library/Application Support/Antigravity IDE/User/settings.json` | Override IDE settings path for menu quick-open |
| `AI_QUOTA_GEMINI_QUOTA_URL` | — | `https://cloudcode-pa.googleapis.com/v1internal:retrieveUserQuota` | Override Gemini CLI quota API endpoint |
| `AI_QUOTA_CODEX_USAGE_URL` | — | `https://chatgpt.com/backend-api/wham/usage` | Override Codex CLI usage API endpoint |

## Local Verification & Testing

```bash
# Offline unit tests (stdlib unittest or pytest)
PYTHONPATH=src python3 -B -m unittest discover -s tests -v

# Shell & bytecode syntax checks
bash -n plugin/ai_quota.2m.sh scripts/install.sh scripts/uninstall.sh
python3 -B -m compileall -q src tests

# Isolated cold-start smoke test simulating SwiftBar's minimal GUI PATH
TMP_HOME="$(mktemp -d)"
env -i HOME="$TMP_HOME" PATH="/usr/bin:/bin:/usr/sbin:/sbin" ./plugin/ai_quota.2m.sh
rm -rf "$TMP_HOME"
```

## Roadmap

- Add real Light / Dark macOS menu bar screenshots under `docs/screenshots/`.
- Support optional CSV/JSON summary export for monthly token trend reporting.

## License

Released under the [MIT License](./LICENSE) © 2026 [liuye0209](https://github.com/liuye0209).
