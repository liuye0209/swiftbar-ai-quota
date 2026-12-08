# SwiftBar AI Quota & Token Monitor

[![CI](https://github.com/liuye0209/swiftbar-ai-quota/actions/workflows/ci.yml/badge.svg)](https://github.com/liuye0209/swiftbar-ai-quota/actions/workflows/ci.yml)
[![Platform: macOS SwiftBar](https://img.shields.io/badge/macOS-SwiftBar-007AFF?logo=apple&logoColor=white)](https://github.com/swiftbar/SwiftBar)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Dependencies: Zero](https://img.shields.io/badge/Dependencies-Zero-1E8E3E)](#architecture--security)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](./LICENSE)

**English** | [**简体中文**](#简体中文)

Real-time macOS menu bar quota monitor and persistent Today / Month / Year token analytics for **Google Antigravity**, **Gemini CLI**, and **Codex CLI** — built for [SwiftBar](https://github.com/swiftbar/SwiftBar) with zero third-party dependencies and strict local-first privacy.

### Table of Contents

- **English**: [Menu Bar Preview](#menu-bar-preview) · [Architecture & Security](#architecture--security) · [Requirements & Installation](#requirements--installation) · [Configuration Reference](#configuration-reference) · [Local Verification & Testing](#local-verification--testing)
- **简体中文**: [状态栏预览](#状态栏预览) · [核心架构与安全特性](#核心架构与安全特性) · [环境要求与一键安装卸载](#环境要求与一键安装卸载) · [配置说明表](#配置说明表) · [本地验证与测试命令](#本地验证与测试命令)

---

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

- **Dual-Mode macOS Palette**: Uses native SwiftBar `#LightHex,#DarkHex` colors and Menlo / PingFangSC typography for crisp Light & Dark Mode rendering.
- **Persistent Token Analytics**: Aggregates local usage across Antigravity SQLite databases (with Union-Find deduplication), Codex CLI SQLite state, and Gemini CLI chat sessions into monotonic Today / Month / Year totals that survive app restarts and log cleanups.
- **Graceful Degradation**: Automatically caches sanitized quota snapshots (zero credentials) to fall back cleanly during transient network outages, and wraps all failures in a valid SwiftBar fallback menu so the menu bar never breaks.

---

## Architecture & Security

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

### Engineering & Privacy Safeguards

- **Zero Third-Party Dependencies**: Runs exclusively on the Python 3.9+ standard library (`sqlite3`, `urllib`, `ssl`, `concurrent.futures`, `json`), including a custom pure-Python Protobuf wire decoder for local telemetry.
- **4-Way Concurrency & Hard Time Budget**: Runs token aggregation and all three quota providers concurrently via `ThreadPoolExecutor` under a hard wall-clock budget (`AI_QUOTA_TOTAL_BUDGET_SEC`, default `8.0s`), preventing SwiftBar from stalling on `Loading`.
- **SwiftBar GUI `$PATH` & Locale Hardening**: `plugin/ai_quota.2m.sh` declares `<swiftbar.environment>`, prepends `/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin`, forces UTF-8 (`LANG`, `LC_ALL`, `PYTHONIOENCODING=utf-8`, `PYTHONDONTWRITEBYTECODE=1`), and probes Python 3.9+ safely (checks `xcode-select -p` before `/usr/bin/python3` on macOS to avoid triggering the Command Line Tools installer popup).
- **Owner-Only Persistence (`0700` / `0600`)**: Runtime state lives under `~/.config/swiftbar-ai-quota` (`0700`), with `token_stats.json`, `scan_cache.json`, `quota_snapshot.json`, and `plugin.log` written atomically at `0600`.
- **Zero-Path-Leak Cache Keys**: `scan_cache.json` hashes canonical database paths with `sha256:` so local usernames and conversation UUIDs are never persisted in plaintext.
- **Credential & Error Redaction**: Strips `Bearer` tokens, URL credentials (`https://user:pass@...`), token fields, and home-directory prefixes from UI errors and logs; local daemon source labels remain hidden unless `VAR_DEBUG_MODE=true`; SwiftBar actions declare `<swiftbar.runInBash>false</swiftbar.runInBash>` and use `shell=/usr/bin/open`.
- **Strict Loopback TLS Policy**: Self-signed TLS relaxation is strictly rejected for any non-loopback host (`127.0.0.1` / `localhost` / `::1` only). All remote HTTPS requests strictly enforce certificate verification.

---

## Requirements & Installation

### Requirements

- **macOS** with [SwiftBar](https://github.com/swiftbar/SwiftBar) installed (`brew install --cask swiftbar`)
- **Python 3.9+** (Homebrew Python or macOS Xcode Command Line Tools Python)
- One or more supported local tools: Google Antigravity, Gemini CLI, or Codex CLI

### One-Click Install (Symlink Deployment)

```bash
git clone https://github.com/liuye0209/swiftbar-ai-quota.git
cd swiftbar-ai-quota
./scripts/install.sh
```

`scripts/install.sh` automatically:
1. Detects your configured SwiftBar plugin directory (`defaults read com.ameba.SwiftBar PluginDirectory`, falling back to `~/.swiftbar`).
2. Enforces `0755` permissions on `plugin/ai_quota.2m.sh` and `scripts/*.sh`, and `0644` on all `src/**/*.py` modules.
3. Moves any legacy single-file `ai_quota*.py` plugin out of SwiftBar's plugin directory into `~/.config/swiftbar-ai-quota/backups/` (`0700` dir / `0600` backup file) so duplicate plugins never run.
4. Symlinks `<plugin-dir>/ai_quota.<interval>.sh` -> `<repo>/plugin/ai_quota.2m.sh` and removes stale symlinks from previous intervals.

**Installer Options (`scripts/install.sh`)**:

| Flag / Env Var | Default | Description |
| :--- | :--- | :--- |
| `--plugin-dir <DIR>` / `SWIFTBAR_PLUGIN_DIR` | Auto-detected (fallback `~/.swiftbar`) | Override target SwiftBar plugin directory |
| `--interval <DUR>` / `SWIFTBAR_REFRESH_INTERVAL` | `2m` | Refresh interval suffix (alphanumeric, e.g. `1m`, `2m`, `5m`, `30s`) |
| `--dry-run` | `false` | Preview actions without modifying files |
| `-h`, `--help` | — | Show usage help |

After installation, refresh SwiftBar immediately:

```bash
open -g "swiftbar://refreshplugin?name=ai_quota"
```

**Smooth Data Migration**: On the first run, if `~/.config/swiftbar-ai-quota/token_stats.json` does not exist yet and a legacy `~/.config/swiftbar_token_stats.json` is present, all historical daily stats are automatically imported and merged monotonically into the new `0600` file (the legacy file is left untouched as a fallback).

### Uninstall

```bash
# Remove plugin symlink while preserving historical stats in ~/.config/swiftbar-ai-quota
./scripts/uninstall.sh

# Remove plugin symlink AND delete ~/.config/swiftbar-ai-quota (stats, cache, logs)
./scripts/uninstall.sh --purge-data
```

**Uninstaller Options (`scripts/uninstall.sh`)**: `--plugin-dir <DIR>` (or `SWIFTBAR_PLUGIN_DIR`), `--purge-data`, `--dry-run`, `-h` / `--help`.

---

## Configuration Reference

Configuration is loaded in `src/ai_quota/config.py` with the following **strict precedence** (highest to lowest):

1. Explicit process environment variables: `AI_QUOTA_*`
2. SwiftBar Plugin Variables (`<xbar.var>`): `VAR_*`
3. Optional local `.env` files (`~/.config/swiftbar-ai-quota/.env` overrides `<repo>/.env`; see [`.env.example`](./.env.example))
4. Built-in safe defaults

| Environment Variable | SwiftBar `<xbar.var>` | Default | Description |
| :--- | :--- | :--- | :--- |
| `AI_QUOTA_ENABLE_ANTIGRAVITY` | `VAR_ENABLE_ANTIGRAVITY` | `true` | Enable Antigravity local daemon quota & SQLite token scan |
| `AI_QUOTA_ENABLE_GEMINI_OAUTH` | `VAR_ENABLE_GEMINI_OAUTH` | `true` | Enable Gemini CLI OAuth quota & local chat token scan |
| `AI_QUOTA_ENABLE_CODEX` | `VAR_ENABLE_CODEX` | `true` | Enable Codex CLI usage quota & local SQLite token scan |
| `AI_QUOTA_TIMEOUT_SEC` | `VAR_TIMEOUT_SEC` | `4.0` *(range `1.0`–`15.0`)* | Per-request HTTP timeout in seconds |
| `AI_QUOTA_TOTAL_BUDGET_SEC` | `VAR_TOTAL_BUDGET_SEC` *(env/.env alias)* | `max(8.0, timeout_sec + 3.0)` *(range `2.0`–`25.0`)* | Hard wall-clock timeout budget for concurrent execution |
| `AI_QUOTA_DATA_DIR` | `VAR_DATA_DIR` | `~/.config/swiftbar-ai-quota` | Custom data directory (`token_stats.json`, `scan_cache.json`, `quota_snapshot.json`, `plugin.log`) |
| `AI_QUOTA_ALLOW_LOCAL_SELF_SIGNED_TLS` | `VAR_ALLOW_LOCAL_SELF_SIGNED_TLS` | `true` | Allow self-signed TLS **only** on loopback (`127.0.0.1` / `localhost` / `::1`) local daemon RPC |
| `AI_QUOTA_DEBUG_MODE` | `VAR_DEBUG_MODE` | `false` | Display local daemon source label in footer & enable verbose redacted error logging |
| `AI_QUOTA_CA_BUNDLE` | — | *(empty)* | Optional custom PEM CA bundle path for TLS verification |
| `AI_QUOTA_PYTHON` | — | *(auto-detected Python 3.9+)* | Explicit Python interpreter path used by `plugin/ai_quota.2m.sh` |
| `AI_QUOTA_GEMINI_CREDS_PATH` | — | `~/.gemini/oauth_creds.json` | Override Gemini CLI OAuth credentials file path |
| `AI_QUOTA_GEMINI_CHATS_GLOB` | — | `~/.gemini/tmp/*/chats/*.json` | Override glob pattern for Gemini CLI local chat session files (also scans sibling `*.jsonl` automatically) |
| `AI_QUOTA_CODEX_DIR` | — | `~/.codex` | Override Codex CLI state directory (`sessions/*.jsonl` & `state_*.sqlite`) |
| `AI_QUOTA_CODEX_AUTH_PATH` | — | `<AI_QUOTA_CODEX_DIR>/auth.json` | Override Codex CLI auth file path |
| `AI_QUOTA_IDE_SETTINGS_PATH` | — | `~/Library/Application Support/Antigravity IDE/User/settings.json` | Override Antigravity IDE settings file path for the menu quick-open item |
| `AI_QUOTA_GEMINI_QUOTA_URL` | — | `https://cloudcode-pa.googleapis.com/v1internal:retrieveUserQuota` | Override Gemini CLI quota API endpoint URL |
| `AI_QUOTA_CODEX_USAGE_URL` | — | `https://chatgpt.com/backend-api/wham/usage` | Override Codex CLI usage API endpoint URL |

> Note: `AI_QUOTA_REPO_ROOT` and `AI_QUOTA_PLUGIN_ENTRY` are exported automatically by `plugin/ai_quota.2m.sh` at runtime and generally do not need manual configuration.

---

## Local Verification & Testing

Run the offline unit test suite (zero external packages required; compatible with both `unittest` and `pytest`):

```bash
PYTHONPATH=src python3 -B -m unittest discover -s tests -v
```

Validate syntax and simulate SwiftBar's minimal GUI `$PATH` environment:

```bash
bash -n plugin/ai_quota.2m.sh scripts/install.sh scripts/uninstall.sh
python3 -B -m compileall -q src tests

# Isolated cold-start smoke test (minimal GUI PATH, empty HOME)
TMP_HOME="$(mktemp -d)"
env -i HOME="$TMP_HOME" PATH="/usr/bin:/bin:/usr/sbin:/sbin" ./plugin/ai_quota.2m.sh
rm -rf "$TMP_HOME"

# Live smoke test against installed symlink
env -i HOME="$HOME" PATH="/usr/bin:/bin:/usr/sbin:/sbin" ~/.swiftbar/ai_quota.2m.sh
```

---

## 简体中文

面向 macOS [SwiftBar](https://github.com/swiftbar/SwiftBar) 的实时 AI 配额监控与本地持久化 Token 统计插件，支持 **Google Antigravity**、**Gemini CLI** 与 **Codex CLI**。零第三方依赖、纯标准库实现，默认采用本地优先与最小权限脱敏设计。

### 目录

[状态栏预览](#状态栏预览) · [核心架构与安全特性](#核心架构与安全特性) · [环境要求与一键安装卸载](#环境要求与一键安装卸载) · [配置说明表](#配置说明表) · [本地验证与测试命令](#本地验证与测试命令)

---

### 状态栏预览

```text
🟢 8.46M · ♊87% 🤖100% ⚡99%
────────────────────────────────────────────────────
📊 Token 消耗统计 · 时间维度
  📅 今日  Today  │   8.46M  ·     70 次   ▶（输入 / 缓存命中率 / 输出 / 思考 / 来源分布）
  📅 本月  Month  │  56.79M  ·    776 次   ▶（活跃天数 / 日均消耗 / 近 7 天趋势进度条）
  📅 本年  Year   │  56.79M  ·    776 次   ▶（活跃天数 / 各月汇总趋势进度条）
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
📋 模型额度明细 (N 个)                      ▶（各模型剩余百分比与重置倒计时）
────────────────────────────────────────────────────
♊ Gemini CLI OAuth                          ▶（检测到本地凭据时自动展示）
⚡ Codex CLI · Plan
  🟢 5h 滚动  ▰▰▰▰▰▰▰▰▰▱   99.0%  ⏱ 4h 40m (12/08 03:10)
────────────────────────────────────────────────────
🕒 更新于 22:30:00
🔄 立即刷新
📂 打开统计数据文件
📁 在访达中显示数据文件
```

- **浅色/深色双模自适应**：采用 SwiftBar 原生 `#LightHex,#DarkHex` 双色语法与 Menlo / PingFangSC 字体排版。
- **持久化今日/本月/本年 Token 统计**：聚合 Antigravity 本地 SQLite（并查集 Union-Find 跨根目录去重）、Codex CLI 状态库与 Gemini CLI 对话会话，按日单调合并落盘，应用重启或历史日志清理后数据不丢失。
- **断网降级与全局异常兜底**：自动保存脱敏配额快照（不含任何凭据）用于瞬时断网降级展示；任何未捕获异常均会渲染为合法的 SwiftBar 兜底菜单与刷新按钮，绝不白屏卡死。

---

### 核心架构与安全特性

- **零第三方依赖与纯 Python Protobuf 解码器**：完全基于 Python 3.9+ 标准库构建，内置轻量 Protobuf Wire 解码器解析本地使用遥测，免去虚拟环境与 `pip` 依赖维护。
- **4 路并发拉取与硬超时预算**：通过 `ThreadPoolExecutor` 并发执行本地 Token 聚合与 3 个配额数据源，受 `AI_QUOTA_TOTAL_BUDGET_SEC`（默认 `8.0s`）硬预算保护，避免单源卡顿拖慢菜单栏刷新。
- **GUI 极简 `$PATH` / UTF-8 防护与 Python 3.9+ 安全探测**：入口脚本 `plugin/ai_quota.2m.sh` 同时通过 `<swiftbar.environment>` 与运行期 `export` 补全 `/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin` 及 UTF-8 编码（并设置 `PYTHONDONTWRITEBYTECODE=1`）；探测 `/usr/bin/python3` 前先检验 `xcode-select -p`，彻底规避未装 Command Line Tools 时的系统弹窗。
- **严格本地权限控制（`0700` / `0600`）**：运行期数据集中存放在 `~/.config/swiftbar-ai-quota`（目录权限 `0700`），`token_stats.json`、`scan_cache.json`、`quota_snapshot.json` 与 `plugin.log` 全部通过原子写入并强制设置 `0600` 仅属主可读写。
- **缓存键 SHA-256 脱敏（零路径泄露）**：`scan_cache.json` 使用 `sha256:` 哈希作为键名，不落盘任何本机用户名或会话绝对路径。
- **凭据与异常全链路脱敏**：自动过滤 `Bearer` 令牌、代理 URL 凭据（`https://user:pass@...`）、敏感字段及家目录前缀；菜单栏动作显式声明 `<swiftbar.runInBash>false</swiftbar.runInBash>` 并使用 `shell=/usr/bin/open`，Tooltip 路径折叠为 `~`；本地 Daemon 来源标识仅在 `VAR_DEBUG_MODE=true` 时显示。
- **本地回环限定 TLS 策略**：仅允许对本地回环地址（`127.0.0.1` / `localhost` / `::1`）在开关开启时跳过自签名证书校验，任何非回环主机若尝试跳过校验将被直接拒绝，外网 HTTPS 请求始终强制标准证书校验。

---

### 环境要求与一键安装卸载

#### 环境要求

- **macOS** 与 [SwiftBar](https://github.com/swiftbar/SwiftBar)（`brew install --cask swiftbar`）
- **Python 3.9+**（Homebrew Python 或 Xcode Command Line Tools 自带 Python 3.9+）
- 本地已安装以下任一工具：Google Antigravity、Gemini CLI 或 Codex CLI

#### 一键安装（软链接部署）

```bash
git clone https://github.com/liuye0209/swiftbar-ai-quota.git
cd swiftbar-ai-quota
./scripts/install.sh
```

`scripts/install.sh` 会自动完成：
1. 自动识别 SwiftBar 配置的插件目录（`defaults read com.ameba.SwiftBar PluginDirectory`，未配置时回退至 `~/.swiftbar`）。
2. 自动加固仓库权限：入口与脚本设为 `0755`，`src/` 下全部 `.py` 模块设为 `0644`（防止 SwiftBar 误扫核心包）。
3. **旧版插件自动备份**：若插件目录中存在旧版单文件 `ai_quota*.py`，会自动移出插件目录并备份到 `~/.config/swiftbar-ai-quota/backups/`（目录 `0700`、备份文件 `0600`），避免重复加载。
4. 创建 `<plugin-dir>/ai_quota.<interval>.sh -> <repo>/plugin/ai_quota.2m.sh` 软链接，并清理指向本仓库的旧周期软链接。

**安装脚本参数（`scripts/install.sh`）**：

| 参数 / 环境变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `--plugin-dir <DIR>` / `SWIFTBAR_PLUGIN_DIR` | 自动检测（回退 `~/.swiftbar`） | 手动指定 SwiftBar 插件目录 |
| `--interval <DUR>` / `SWIFTBAR_REFRESH_INTERVAL` | `2m` | 刷新周期后缀（字母数字组合，如 `1m`、`2m`、`5m`、`30s`） |
| `--dry-run` | `false` | 仅打印执行动作，不实际修改磁盘 |
| `-h`, `--help` | — | 查看帮助说明 |

安装完成后立即触发刷新：

```bash
open -g "swiftbar://refreshplugin?name=ai_quota"
```

**历史数据平滑迁移**：首次运行时，若 `~/.config/swiftbar-ai-quota/token_stats.json` 尚不存在且检测到旧版 `~/.config/swiftbar_token_stats.json`，插件会自动读取并单调合并全部历史日统计到新的 `0600` 文件中（原旧文件保持不变作为安全兜底）。

#### 一键卸载

```bash
# 仅移除插件软链接，默认完整保留 ~/.config/swiftbar-ai-quota 历史数据
./scripts/uninstall.sh

# 移除插件软链接，同时清理 ~/.config/swiftbar-ai-quota（统计、缓存与日志）
./scripts/uninstall.sh --purge-data
```

**卸载脚本参数（`scripts/uninstall.sh`）**：`--plugin-dir <DIR>`（或 `SWIFTBAR_PLUGIN_DIR`）、`--purge-data`、`--dry-run`、`-h` / `--help`。

---

### 配置说明表

`src/ai_quota/config.py` 按以下**严格优先级**加载配置（由高到低）：

1. 进程显式环境变量：`AI_QUOTA_*`
2. SwiftBar 插件偏好面板变量（`<xbar.var>`）：`VAR_*`
3. 可选本地 `.env` 文件（`~/.config/swiftbar-ai-quota/.env` 覆盖 `<repo>/.env`，参考 [`.env.example`](./.env.example)）
4. 内置安全默认值

| 环境变量名 | 对应 SwiftBar `<xbar.var>` | 默认值 | 用途说明 |
| :--- | :--- | :--- | :--- |
| `AI_QUOTA_ENABLE_ANTIGRAVITY` | `VAR_ENABLE_ANTIGRAVITY` | `true` | 启用 Antigravity 本地 Daemon 配额与 SQLite Token 扫描 |
| `AI_QUOTA_ENABLE_GEMINI_OAUTH` | `VAR_ENABLE_GEMINI_OAUTH` | `true` | 启用 Gemini CLI OAuth 配额与本地会话 Token 扫描 |
| `AI_QUOTA_ENABLE_CODEX` | `VAR_ENABLE_CODEX` | `true` | 启用 Codex CLI 订阅配额与本地 SQLite Token 扫描 |
| `AI_QUOTA_TIMEOUT_SEC` | `VAR_TIMEOUT_SEC` | `4.0`（范围 `1.0`–`15.0`） | 单次 HTTP 请求超时秒数 |
| `AI_QUOTA_TOTAL_BUDGET_SEC` | `VAR_TOTAL_BUDGET_SEC`（环境/`.env` 别名） | `max(8.0, timeout_sec + 3.0)`（范围 `2.0`–`25.0`） | 并发任务总执行硬预算秒数 |
| `AI_QUOTA_DATA_DIR` | `VAR_DATA_DIR` | `~/.config/swiftbar-ai-quota` | 自定义数据目录（存放 `token_stats.json`、`scan_cache.json`、`quota_snapshot.json`、`plugin.log`） |
| `AI_QUOTA_ALLOW_LOCAL_SELF_SIGNED_TLS` | `VAR_ALLOW_LOCAL_SELF_SIGNED_TLS` | `true` | 仅对回环地址（`127.0.0.1` / `localhost` / `::1`）本地 Daemon RPC 允许自签名 TLS |
| `AI_QUOTA_DEBUG_MODE` | `VAR_DEBUG_MODE` | `false` | 在底部展示本地 Daemon 来源标签，并开启脱敏本地错误日志记录 |
| `AI_QUOTA_CA_BUNDLE` | — | *（空）* | 可选自定义 PEM CA 证书包路径 |
| `AI_QUOTA_PYTHON` | — | *（自动探测 Python 3.9+）* | 为 `plugin/ai_quota.2m.sh` 显式指定 Python 解释器路径 |
| `AI_QUOTA_GEMINI_CREDS_PATH` | — | `~/.gemini/oauth_creds.json` | 覆写 Gemini CLI OAuth 凭据文件路径 |
| `AI_QUOTA_GEMINI_CHATS_GLOB` | — | `~/.gemini/tmp/*/chats/*.json` | 覆写 Gemini CLI 本地聊天记录扫描 Glob 路径（自动兼容扫描同级 `*.jsonl`） |
| `AI_QUOTA_CODEX_DIR` | — | `~/.codex` | 覆写 Codex CLI 本地状态目录（`sessions/*.jsonl` 与 `state_*.sqlite`） |
| `AI_QUOTA_CODEX_AUTH_PATH` | — | `<AI_QUOTA_CODEX_DIR>/auth.json` | 覆写 Codex CLI 认证文件路径 |
| `AI_QUOTA_IDE_SETTINGS_PATH` | — | `~/Library/Application Support/Antigravity IDE/User/settings.json` | 覆写菜单快捷打开的 Antigravity IDE 设置文件路径 |
| `AI_QUOTA_GEMINI_QUOTA_URL` | — | `https://cloudcode-pa.googleapis.com/v1internal:retrieveUserQuota` | 覆写 Gemini CLI 配额接口 URL |
| `AI_QUOTA_CODEX_USAGE_URL` | — | `https://chatgpt.com/backend-api/wham/usage` | 覆写 Codex CLI 用量接口 URL |

> 注：`AI_QUOTA_REPO_ROOT` 与 `AI_QUOTA_PLUGIN_ENTRY` 由入口脚本 `plugin/ai_quota.2m.sh` 在运行时自动注入，通常无需手动设置。

---

### 本地验证与测试命令

运行离线单元测试（无需外网与第三方包，同时兼容 `unittest` 与 `pytest`）：

```bash
PYTHONPATH=src python3 -B -m unittest discover -s tests -v
```

语法校验与模拟 SwiftBar 极简 GUI `$PATH` 冒烟测试：

```bash
bash -n plugin/ai_quota.2m.sh scripts/install.sh scripts/uninstall.sh
python3 -B -m compileall -q src tests

# 隔离空家目录冷启动冒烟测试（模拟 SwiftBar 极简 GUI PATH）
TMP_HOME="$(mktemp -d)"
env -i HOME="$TMP_HOME" PATH="/usr/bin:/bin:/usr/sbin:/sbin" ./plugin/ai_quota.2m.sh
rm -rf "$TMP_HOME"

# 对已安装的软链接执行实机极简 GUI 环境测试
env -i HOME="$HOME" PATH="/usr/bin:/bin:/usr/sbin:/sbin" ~/.swiftbar/ai_quota.2m.sh
```

---

## License

Released under the [MIT License](./LICENSE) © 2026 [liuye0209](https://github.com/liuye0209).
