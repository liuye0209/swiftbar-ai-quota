[English](./README.md) | 简体中文

# SwiftBar AI Quota & Token Monitor

[![CI](https://github.com/liuye0209/swiftbar-ai-quota/actions/workflows/ci.yml/badge.svg)](https://github.com/liuye0209/swiftbar-ai-quota/actions/workflows/ci.yml)
[![Platform: macOS SwiftBar](https://img.shields.io/badge/macOS-SwiftBar-007AFF?style=flat-square&logo=apple&logoColor=white)](https://github.com/swiftbar/SwiftBar)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Dependencies: Zero](https://img.shields.io/badge/Dependencies-Zero-1E8E3E?style=flat-square)](#架构与工程安全设计)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg?style=flat-square)](./LICENSE)

面向 macOS [SwiftBar](https://github.com/swiftbar/SwiftBar) 的实时 AI 配额监控与本地持久化 Token 统计插件，支持 **Google Antigravity**、**Gemini CLI** 与 **Codex CLI**。零第三方依赖、纯标准库实现，默认采用本地优先与最小权限脱敏设计。

## 状态栏预览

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

> **建议补充的实机截图清单（`docs/screenshots/`）**：
> - [ ] `menubar-dark.png`：macOS 深色模式下展开的 SwiftBar 下拉菜单（隐藏账号标识）
> - [ ] `menubar-light.png`：macOS 浅色模式下展开的下拉菜单，展示 `#LightHex,#DarkHex` 双色对比效果

## 核心痛点与特性

在本地同时使用多个 AI 编码工具时，各工具的滚动配额重置时间与历史 Token 消耗分散在各自的 SQLite/JSON 状态库与接口中，缺少统一视图。

- **多工具统一状态栏视图**：在一个 macOS 菜单栏入口中聚合 **Google Antigravity**、**Gemini CLI** 与 **Codex CLI** 的实时配额与本地用量。
- **持久化今日/本月/本年 Token 统计**：聚合 Antigravity 本地 SQLite（并查集 Union-Find 跨根目录去重）、Codex CLI 状态库与 Gemini CLI 对话会话，按日单调合并落盘，应用重启或历史日志清理后数据不丢失。
- **浅色/深色双模自适应**：采用 SwiftBar 原生 `#LightHex,#DarkHex` 双色语法与 Menlo / PingFangSC 字体排版。
- **断网降级与全局异常兜底**：自动保存脱敏配额快照（不含任何凭据）用于瞬时断网降级展示；任何未捕获异常均渲染为合法的 SwiftBar 兜底菜单与刷新按钮，绝不白屏卡死。

## 架构与工程安全设计

### 模块划分

```text
swiftbar-ai-quota/
├── plugin/ai_quota.2m.sh        # [0755] SwiftBar 入口包装：元数据、GUI $PATH/UTF-8 防护、Python 3.9+ 安全探测
├── src/ai_quota/                # [0644] 纯标准库 Python 包（避免被 SwiftBar 误扫）
│   ├── __main__.py              # 4 路 ThreadPoolExecutor 并发、硬超时预算与全局异常兜底
│   ├── config.py                # 严格优先级配置加载（AI_QUOTA_* > VAR_* > .env > 默认值）
│   ├── security.py              # 0700/0600 原子写入、SHA-256 缓存键、凭据脱敏、回环限定 TLS
│   ├── protobuf_wire.py         # 内置纯 Python Protobuf Wire 解码器
│   ├── storage.py               # 旧数据平滑迁移、按日单调合并、脱敏配额快照
│   ├── collectors/              # 本地 SQLite / JSON 采集器（Antigravity、Codex CLI、Gemini CLI）
│   ├── providers/               # 并发配额拉取器与错误信息脱敏
│   └── renderer.py              # SwiftBar v2 协议渲染器（shell= 动作与 ~ 折叠提示）
├── scripts/
│   ├── install.sh               # [0755] 权限加固、旧版备份与软链接部署
│   └── uninstall.sh             # [0755] 安全移除软链接（默认保留统计数据）
└── tests/                       # 离线 unittest / pytest 套件（无需联网与本机凭据）
```

### 工程与安全防护

- **零第三方依赖与纯 Python Protobuf 解码器**：完全基于 Python 3.9+ 标准库构建，内置轻量 Protobuf Wire 解码器解析本地遥测，免去虚拟环境与 `pip` 依赖维护。
- **4 路并发拉取与硬超时预算**：通过 `ThreadPoolExecutor` 并发执行本地 Token 聚合与 3 个配额数据源，受 `AI_QUOTA_TOTAL_BUDGET_SEC`（默认 `8.0s`）硬预算保护，避免单源卡顿拖慢菜单栏刷新。
- **GUI 极简 `$PATH` / UTF-8 防护与 Python 安全探测**：入口脚本通过 `<swiftbar.environment>` 与运行期 `export` 补全系统路径及 UTF-8（设置 `PYTHONDONTWRITEBYTECODE=1`）；探测 `/usr/bin/python3` 前先检验 `xcode-select -p`，彻底规避 Command Line Tools 弹窗。
- **严格本地权限控制（`0700` / `0600`）**：运行期数据存放在 `~/.config/swiftbar-ai-quota`（`0700`），所有 JSON 与日志均通过原子写入并以 `0600` 仅属主可读写落盘。
- **缓存键 SHA-256 脱敏（零路径泄露）**：`scan_cache.json` 使用 `sha256:` 哈希作为键名，不落盘任何本机用户名或会话绝对路径。
- **凭据脱敏与回环限定 TLS**：自动剥离 `Bearer` 令牌、代理 URL 凭据与家目录前缀；自签名 TLS 放宽严格限定于回环地址（`127.0.0.1` / `localhost` / `::1`），外网 HTTPS 请求始终强制标准证书校验。

## 快速开始

### 环境要求

- **macOS** 与 [SwiftBar](https://github.com/swiftbar/SwiftBar)（`brew install --cask swiftbar`）
- **Python 3.9+**（Homebrew Python 或 Xcode Command Line Tools 自带 Python）
- 本地已安装以下任一工具：Google Antigravity、Gemini CLI 或 Codex CLI

### 一键安装（软链接部署）

```bash
git clone https://github.com/liuye0209/swiftbar-ai-quota.git
cd swiftbar-ai-quota
./scripts/install.sh
```

`scripts/install.sh` 会自动完成插件目录检测、仓库权限加固（入口与脚本 `0755`、`src/**/*.py` `0644`）、旧版单文件插件备份（至 `~/.config/swiftbar-ai-quota/backups/`）以及软链接部署。

| 安装脚本参数 / 环境变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `--plugin-dir <DIR>` / `SWIFTBAR_PLUGIN_DIR` | 自动检测（回退 `~/.swiftbar`） | 手动指定 SwiftBar 插件目录 |
| `--interval <DUR>` / `SWIFTBAR_REFRESH_INTERVAL` | `2m` | 刷新周期后缀（如 `1m`、`2m`、`5m`、`30s`） |
| `--dry-run` | `false` | 仅打印执行动作，不实际修改磁盘 |
| `-h`, `--help` | — | 查看帮助说明 |

安装完成后立即刷新 SwiftBar：

```bash
open -g "swiftbar://refreshplugin?name=ai_quota"
```

### 一键卸载

```bash
# 仅移除插件软链接，默认保留 ~/.config/swiftbar-ai-quota 历史数据
./scripts/uninstall.sh

# 移除软链接并清理 ~/.config/swiftbar-ai-quota（统计、缓存与日志）
./scripts/uninstall.sh --purge-data
```

## 配置说明表

`src/ai_quota/config.py` 按严格优先级加载配置：`AI_QUOTA_*` 环境变量 > SwiftBar `<xbar.var>`（`VAR_*`）> `~/.config/swiftbar-ai-quota/.env` > `<repo>/.env`（见 [`.env.example`](./.env.example)）> 内置默认值。

| 环境变量名 | 对应 SwiftBar `<xbar.var>` | 默认值 | 用途说明 |
| :--- | :--- | :--- | :--- |
| `AI_QUOTA_ENABLE_ANTIGRAVITY` | `VAR_ENABLE_ANTIGRAVITY` | `true` | 启用 Antigravity 本地 Daemon 配额与 SQLite 扫描 |
| `AI_QUOTA_ENABLE_GEMINI_OAUTH` | `VAR_ENABLE_GEMINI_OAUTH` | `true` | 启用 Gemini CLI OAuth 配额与本地会话扫描 |
| `AI_QUOTA_ENABLE_CODEX` | `VAR_ENABLE_CODEX` | `true` | 启用 Codex CLI 订阅配额与本地 SQLite 扫描 |
| `AI_QUOTA_TIMEOUT_SEC` | `VAR_TIMEOUT_SEC` | `4.0`（范围 `1.0`–`15.0`） | 单次 HTTP 请求超时秒数 |
| `AI_QUOTA_TOTAL_BUDGET_SEC` | `VAR_TOTAL_BUDGET_SEC` | `max(8.0, timeout + 3.0)`（`2.0`–`25.0`） | 并发任务总执行硬预算秒数 |
| `AI_QUOTA_DATA_DIR` | `VAR_DATA_DIR` | `~/.config/swiftbar-ai-quota` | 自定义数据目录 |
| `AI_QUOTA_ALLOW_LOCAL_SELF_SIGNED_TLS` | `VAR_ALLOW_LOCAL_SELF_SIGNED_TLS` | `true` | 仅对回环地址本地 Daemon RPC 允许自签名 TLS |
| `AI_QUOTA_DEBUG_MODE` | `VAR_DEBUG_MODE` | `false` | 底部展示 Daemon 来源并开启脱敏错误日志 |
| `AI_QUOTA_CA_BUNDLE` | — | *（空）* | 可选自定义 PEM CA 证书包路径 |
| `AI_QUOTA_PYTHON` | — | *（自动探测 3.9+）* | 显式指定 Python 解释器路径 |
| `AI_QUOTA_GEMINI_CREDS_PATH` | — | `~/.gemini/oauth_creds.json` | 覆写 Gemini CLI OAuth 凭据路径 |
| `AI_QUOTA_GEMINI_CHATS_GLOB` | — | `~/.gemini/tmp/*/chats/*.json` | 覆写 Gemini CLI 会话扫描 Glob（兼容 `*.jsonl`） |
| `AI_QUOTA_CODEX_DIR` | — | `~/.codex` | 覆写 Codex CLI 状态目录 |
| `AI_QUOTA_CODEX_AUTH_PATH` | — | `<AI_QUOTA_CODEX_DIR>/auth.json` | 覆写 Codex CLI 认证文件路径 |
| `AI_QUOTA_IDE_SETTINGS_PATH` | — | `~/Library/Application Support/Antigravity IDE/User/settings.json` | 覆写菜单快捷打开的 IDE 设置路径 |
| `AI_QUOTA_GEMINI_QUOTA_URL` | — | `https://cloudcode-pa.googleapis.com/v1internal:retrieveUserQuota` | 覆写 Gemini CLI 配额接口 URL |
| `AI_QUOTA_CODEX_USAGE_URL` | — | `https://chatgpt.com/backend-api/wham/usage` | 覆写 Codex CLI 用量接口 URL |

## 本地验证与测试

```bash
# 运行离线单元测试（兼容 unittest 与 pytest）
PYTHONPATH=src python3 -B -m unittest discover -s tests -v

# 语法校验与模拟 SwiftBar 极简 GUI $PATH 冷启动冒烟测试
bash -n plugin/ai_quota.2m.sh scripts/install.sh scripts/uninstall.sh
python3 -B -m compileall -q src tests

TMP_HOME="$(mktemp -d)"
env -i HOME="$TMP_HOME" PATH="/usr/bin:/bin:/usr/sbin:/sbin" ./plugin/ai_quota.2m.sh
rm -rf "$TMP_HOME"
```

## 路线图

- 补充 macOS 深色/浅色模式下的实机菜单栏截图至 `docs/screenshots/`。
- 增加按月导出的 CSV/JSON 用量汇总能力。

## 许可证

基于 [MIT License](./LICENSE) 发布 © 2026 [liuye0209](https://github.com/liuye0209).
