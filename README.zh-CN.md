[English](./README.md) | 简体中文 | [更新日志](./CHANGELOG.md)

# SwiftBar AI Quota & Token Monitor

[![CI](https://github.com/liuye0209/swiftbar-ai-quota/actions/workflows/ci.yml/badge.svg)](https://github.com/liuye0209/swiftbar-ai-quota/actions/workflows/ci.yml)
[![Platform: macOS SwiftBar](https://img.shields.io/badge/macOS-SwiftBar-007AFF?style=flat-square&logo=apple&logoColor=white)](https://github.com/swiftbar/SwiftBar)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Dependencies: Zero](https://img.shields.io/badge/Dependencies-Zero-1E8E3E?style=flat-square)](#架构与工程安全设计)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg?style=flat-square)](./LICENSE)

面向 macOS [SwiftBar](https://github.com/swiftbar/SwiftBar) 的实时 AI 配额监控与本地持久化 Token 统计插件，支持 **Google Antigravity**、**Gemini CLI** 与 **Codex CLI**。零第三方依赖、纯标准库实现，默认采用本地优先与最小权限脱敏设计。

## 状态栏预览

```text
🟢 8.46M · ≈¥18 · ♊87% 🤖100% ⚡99%
────────────────────────────────────────────────────
💰 今日 Token 花费
  今日总花费  ≈$2.68 (≈¥18)                ▶（按来源花费估算明细）
  新增输入    420K    $0.95       ≈¥6
  缓存命中   7.88M    $1.12       ≈¥8
  模型输出    160K    $0.61       ≈¥4
  汇率: 1 USD ≈ 6.71 CNY (缓存)
────────────────────────────────────────────────────
📊 Token 消耗统计 · 时间维度
  📅 今日  Today  │   8.46M  ·     70 次   ▶（输入 / 缓存命中率 / 输出 / 思考 / 来源分布）
  📅 本月  Month  │  56.79M  ·    776 次  ≈$34.20 / ≈¥230  ▶（分项与来源花费 / 近 7 天趋势与每日花费）
  📅 本年  Year   │  56.79M  ·    776 次  ≈$34.20 / ≈¥230  ▶（分项与来源花费 / 各月汇总与月度花费）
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

> 顶部菜单栏紧凑追加今日估算花费（0 Token 时显示 `¥0.00`），且不改变原有配额状态色；鼠标悬停在菜单栏项上时，Tooltip 会同步展示今日 / 本月 / 本年的精确 Token 数及估算 USD / CNY 花费。

## 核心痛点与特性

在本地同时使用多个 AI 编码工具时，各工具的滚动配额重置时间与历史 Token 消耗分散在各自的 SQLite/JSON 状态库与接口中，缺少统一视图。

- **多工具统一状态栏视图**：在一个 macOS 菜单栏入口中聚合 **Google Antigravity**、**Gemini CLI** 与 **Codex CLI** 的实时配额与本地用量。
- **持久化今日/本月/本年 Token 统计**：聚合 Antigravity 本地 SQLite（并查集 Union-Find 跨根目录去重）、Codex CLI 状态库与 Gemini CLI 对话会话，按日单调合并落盘，应用重启或历史日志清理后数据不丢失。
- **浅色/深色双模自适应**：采用 SwiftBar 原生 `#LightHex,#DarkHex` 双色语法与 Menlo / PingFangSC 字体排版。
- **单源陈旧缓存保底与故障隔离（v1.2.0）**：配额状态统一持久化至 `state_v3.json`（自动从旧版 `quota_snapshot.json` 平滑迁移）。单源遇到网络抖动或解析异常时，按 Pool 粒度过滤掉已过 `reset_at` 或超过 `stale_ttl_sec` 的过期窗口，保留有效旧快照并展示 `~Xm前` 角标与折叠脱敏报错；单源异常绝不影响其他正常数据源。
- **Gemini OAuth 自动续期与一键重登（v1.2.0）**：采用无锁快路径（距过期 >300s 直接复用）与 `fcntl.flock` 双检排他锁避免并发刷新触发 Token Rotation 作废；HTTP 401 自动触发单次强制刷新重试；无损 `0600` 原子回写原凭据文件；遇到 `invalid_grant` 自动开启 6 小时熔断（检测到本地凭据更新立即自动解熔断），并在下拉菜单顶部提供一键重新登录入口。
- **消耗速率与触顶 ETA 预测（v1.2.0）**：仅基于 `ok` 新鲜结果维护每 Pool 最多 60 条环形采样，遇窗口重置自动截断旧样本，以 30 分钟回溯内最早有效点（`>=300s` 且增量 `>=1.0%`）过滤量化抖动；单样本冷启动即可提供均匀消耗基准线，预计早于重置触顶（`at_risk`）时直接提示预计触顶倒计时。
- **macOS 分级通知与一键静音（v1.2.0）**：按 `provider + pool_id` 独立维护带回滞状态机（预警 80% / 危急 95% 或 ETA ≤15m / 触顶 100% / 耗尽后新窗口恢复通知），支持冷却时间、同日及跨午夜勿扰时段，优先调用 `terminal-notifier`（含 Homebrew 路径显式探测）或参数防注入的 `osascript`（`on run argv`），并在菜单栏底部提供一键“静音 1 小时 / 取消静音”。
- **今日 / 本月 / 本年美元与人民币估算花费（v1.3.0）**：按来源及 `input` / `cache_read` / `cache_write` / `output` 分别估算 Token 花费（含兜底单价）；顶部栏紧凑追加 `≈¥` 今日花费（0 Token 显示 `¥0.00`，且不覆盖原有配额状态色），悬停 Tooltip 同步展示今日 / 本月 / 本年 Token 总量与 USD / CNY 花费；下拉菜单顶部新增「💰 今日 Token 花费」分级变色面板及按来源估算明细，并在本月、本年子菜单中对齐展示按来源累计花费与历史每日 / 各月花费；人民币统一采用约等于取整规则（0 显示 `¥0.00`，`< ¥1` 保留两位小数如 `≈¥0.48`，`>= ¥1` 四舍五入取整并加 `≈` 如 `≈¥199` / `≈¥2,317`）；自动拉取公开 USD→CNY 汇率并在 `fx_rate_cache.json`（`0600`）本地缓存 24 小时（短超时 ≤ 1.8s，断网或超时自动回退旧缓存或内置 `7.25` 默认值）。

## 架构与工程安全设计

### 模块划分

```text
swiftbar-ai-quota/
├── plugin/ai_quota.2m.sh        # [0755] SwiftBar 入口包装：元数据、GUI $PATH/UTF-8 防护、Python 3.9+ 探测、--login-gemini 启动与 $@ 透传
├── src/ai_quota/                # [0644] 纯标准库 Python 包（避免被 SwiftBar 误扫）
│   ├── __main__.py              # 5 路 ThreadPoolExecutor 并发、硬超时预算、--mute/--unmute CLI 与全局异常兜底
│   ├── config.py                # 严格优先级配置加载（AI_QUOTA_* > VAR_* > config.json / .env > 默认值）
│   ├── security.py              # 0700/0600 原子写入、SHA-256 缓存键、凭据脱敏、回环限定 TLS
│   ├── protobuf_wire.py         # 内置纯 Python Protobuf Wire 解码器
│   ├── storage.py               # 旧数据平滑迁移、flock 串行 state_v3.json、按 Pool 陈旧保底与 60 条环形采样
│   ├── notifier.py              # 按 Pool 回滞通知状态机、勿扰时段、terminal-notifier / osascript argv 安全分发
│   ├── auth/                    # 双检 flock Gemini OAuth 自动续期、6 小时熔断与无损 0600 回写
│   ├── analytics/               # 纯函数消耗速率/ETA 预测与 USD/CNY Token 花费估算（含 24h 汇率缓存）
│   ├── collectors/              # 本地 SQLite / JSON 采集器（Antigravity、Codex CLI、Gemini CLI）
│   ├── providers/               # 统一 FetchResult 配额拉取器与错误信息脱敏
│   └── renderer.py              # SwiftBar v2 协议渲染器（今日花费面板、陈旧角标、Pace ETA、一键重登与静音动作）
├── scripts/
│   ├── install.sh               # [0755] 权限加固、旧版备份与软链接部署
│   └── uninstall.sh             # [0755] 安全移除软链接（默认保留统计数据）
└── tests/                       # 离线 unittest / pytest 套件（无需联网与本机凭据）
```

### 工程与安全防护

- **零第三方依赖与纯 Python Protobuf 解码器**：完全基于 Python 3.9+ 标准库构建，内置轻量 Protobuf Wire 解码器解析本地遥测，免去虚拟环境与 `pip` 依赖维护。
- **5 路并发拉取与硬超时预算**：通过 `ThreadPoolExecutor` 并发执行本地 Token 聚合、24h 汇率缓存解析与 3 个配额数据源，受 `AI_QUOTA_TOTAL_BUDGET_SEC`（默认 `8.0s`）硬预算保护，避免单源卡顿拖慢菜单栏刷新。
- **GUI 极简 `$PATH` / UTF-8 防护与 Python 安全探测**：入口脚本通过 `<swiftbar.environment>` 与运行期 `export` 补全系统路径及 UTF-8（设置 `PYTHONDONTWRITEBYTECODE=1`）；探测 `/usr/bin/python3` 前先检验 `xcode-select -p`，彻底规避 Command Line Tools 弹窗。
- **严格本地权限控制（`0700` / `0600`）**：运行期数据存放在 `~/.config/swiftbar-ai-quota`（`0700`），`token_stats.json`、`scan_cache.json`、`state_v3.json`、`quota_snapshot.json`、`fx_rate_cache.json`、锁文件与日志均通过原子写入并以 `0600` 仅属主可读写落盘。
- **缓存键 SHA-256 脱敏（零路径泄露）**：`scan_cache.json` 使用 `sha256:` 哈希作为键名，不落盘任何本机用户名或会话绝对路径。
- **凭据脱敏、回环直连与回环限定 TLS**：自动剥离 `Bearer` 令牌、代理 URL 凭据与家目录前缀；访问本地回环 Antigravity RPC 时自动绕过系统 HTTP 代理；自签名 TLS 放宽严格限定于回环地址（`127.0.0.1` / `localhost` / `::1`），外网 HTTPS 请求始终强制标准证书校验。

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

`src/ai_quota/config.py` 按严格优先级加载配置：`AI_QUOTA_*` 环境变量 > SwiftBar `<xbar.var>`（`VAR_*`）> `~/.config/swiftbar-ai-quota/config.json` 与 `~/.config/swiftbar-ai-quota/.env` > `<repo>/.env`（见 [`.env.example`](./.env.example)）> 内置默认值。

| 环境变量名 | 对应 SwiftBar `<xbar.var>` | 默认值 | 用途说明 |
| :--- | :--- | :--- | :--- |
| `AI_QUOTA_ENABLE_ANTIGRAVITY` | `VAR_ENABLE_ANTIGRAVITY` | `true` | 启用 Antigravity 本地 Daemon 配额与 SQLite 扫描 |
| `AI_QUOTA_ENABLE_GEMINI_OAUTH` | `VAR_ENABLE_GEMINI_OAUTH` | `true` | 启用 Gemini CLI OAuth 配额与本地会话扫描 |
| `AI_QUOTA_ENABLE_CODEX` | `VAR_ENABLE_CODEX` | `true` | 启用 Codex CLI 订阅配额与本地 SQLite 扫描 |
| `AI_QUOTA_TIMEOUT_SEC` | `VAR_TIMEOUT_SEC` | `4.0`（范围 `1.0`–`15.0`） | 单次 HTTP 请求超时秒数 |
| `AI_QUOTA_TOTAL_BUDGET_SEC` | `VAR_TOTAL_BUDGET_SEC` | `max(8.0, timeout + 3.0)`（`2.0`–`25.0`） | 并发任务总执行硬预算秒数 |
| `AI_QUOTA_STALE_TTL_SEC` | `VAR_STALE_TTL_SEC` | `21600`（6 小时，`60`–`604800`） | 单源陈旧缓存最大保底有效秒数 |
| `AI_QUOTA_NOTIFICATIONS_ENABLED` | `VAR_NOTIFICATIONS_ENABLED` | `true` | macOS 分级通知总开关 |
| `AI_QUOTA_DATA_DIR` | `VAR_DATA_DIR` | `~/.config/swiftbar-ai-quota` | 自定义数据目录（`token_stats.json`、`scan_cache.json`、`state_v3.json`、`fx_rate_cache.json`、`config.json`、`plugin.log`） |
| `AI_QUOTA_CONFIG_PATH` | — | `<AI_QUOTA_DATA_DIR>/config.json` | 覆写 JSON 配置文件路径 |
| `AI_QUOTA_ALLOW_LOCAL_SELF_SIGNED_TLS` | `VAR_ALLOW_LOCAL_SELF_SIGNED_TLS` | `true` | 仅对回环地址本地 Daemon RPC 允许自签名 TLS |
| `AI_QUOTA_DEBUG_MODE` | `VAR_DEBUG_MODE` | `false` | 底部展示 Daemon 来源并开启脱敏错误日志 |
| `AI_QUOTA_CA_BUNDLE` | — | *（空）* | 可选自定义 PEM CA 证书包路径 |
| `AI_QUOTA_PYTHON` | — | *（自动探测 3.9+）* | 显式指定 Python 解释器路径 |
| `AI_QUOTA_GEMINI_BIN` | — | *（自动探测）* | 可选显式指定 `--login-gemini` 使用的 `gemini` CLI 可执行文件路径 |
| `AI_QUOTA_GEMINI_CREDS_PATH` | — | `~/.gemini/oauth_creds.json` | 覆写 Gemini CLI OAuth 凭据路径 |
| `AI_QUOTA_GEMINI_TOKEN_URL` | — | `https://oauth2.googleapis.com/token` | 覆写 Gemini CLI 自动续期所使用的 OAuth Token 端点 |
| `AI_QUOTA_GEMINI_OAUTH_CLIENT_ID` | — | *（可选）* | 当本地 `oauth_creds.json` 不含 `client_id` 时用于自动续期的 OAuth Client ID |
| `AI_QUOTA_GEMINI_OAUTH_CLIENT_SECRET` | — | *（可选）* | 当本地 `oauth_creds.json` 不含 `client_secret` 时用于自动续期的 OAuth Client Secret |
| `AI_QUOTA_GEMINI_CHATS_GLOB` | — | `~/.gemini/tmp/*/chats/*.json` | 覆写 Gemini CLI 会话扫描 Glob（兼容 `*.jsonl`） |
| `AI_QUOTA_CODEX_DIR` | — | `~/.codex` | 覆写 Codex CLI 状态目录 |
| `AI_QUOTA_CODEX_AUTH_PATH` | — | `<AI_QUOTA_CODEX_DIR>/auth.json` | 覆写 Codex CLI 认证文件路径 |
| `AI_QUOTA_IDE_SETTINGS_PATH` | — | `~/Library/Application Support/Antigravity IDE/User/settings.json` | 覆写菜单快捷打开的 IDE 设置路径 |
| `AI_QUOTA_GEMINI_QUOTA_URL` | — | `https://cloudcode-pa.googleapis.com/v1internal:retrieveUserQuota` | 覆写 Gemini CLI 配额接口 URL |
| `AI_QUOTA_CODEX_USAGE_URL` | — | `https://chatgpt.com/backend-api/wham/usage` | 覆写 Codex CLI 用量接口 URL |

> 注：`AI_QUOTA_REPO_ROOT` 与 `AI_QUOTA_PLUGIN_ENTRY` 由入口脚本 `plugin/ai_quota.2m.sh` 在运行时自动注入，通常无需手动设置。

### `config.json` 配置示例（`~/.config/swiftbar-ai-quota/config.json`）

如需自定义陈旧缓存时长、消耗速率算法参数、通知阈值与勿扰时段，或补充 Gemini OAuth 自动续期客户端参数，可创建 `~/.config/swiftbar-ai-quota/config.json`（纯标准库 JSON，未写字段均沿用默认安全值）：

```json
{
  "stale_ttl_sec": 21600,
  "pace": {
    "lookback_sec": 1800,
    "min_window_sec": 300,
    "min_delta_pct": 1.0,
    "reset_tolerance_sec": 60
  },
  "notifications": {
    "enabled": true,
    "warn_pct": 80,
    "critical_pct": 95,
    "hysteresis_pct": 5,
    "critical_eta_sec": 900,
    "cooldown_sec": 1800,
    "quiet_hours": ["23:00", "08:00"]
  },
  "gemini_oauth": {
    "token_url": "https://oauth2.googleapis.com/token",
    "client_id": "",
    "client_secret": ""
  }
}
```

- 将 `"quiet_hours"` 设为 `null` 或 `[]` 可关闭勿扰时段；同时支持跨午夜（`["23:00", "08:00"]`）与同日（`["12:00", "14:00"]`）区间。
- 除菜单栏一键点击「🔕 静音通知 1 小时」外，也支持命令行直接控制：`./plugin/ai_quota.2m.sh --mute 3600`（静音指定秒数）与 `./plugin/ai_quota.2m.sh --unmute`（取消静音）。
- 若 `~/.gemini/oauth_creds.json` 本身已包含 `client_id` / `client_secret`，则 `gemini_oauth` 可留空或省略；若在 `config.json` 中填写客户端密钥，建议保持该文件权限为 `0600`。

### Token 花费估算规则、汇率缓存与自定义

- **人民币约等于取整规则**：
  - 0 Token / 金额为 `0` → `¥0.00`（不加 `≈`）
  - `< ¥1`（精确值 `< 0.995`）→ 保留两位小数并加 `≈`（如 `≈¥0.48`）
  - `>= ¥1` → 四舍五入取整、加 `≈` 并按千分位分组（如 `≈¥1`、`≈¥18`、`≈¥199`、`≈¥2,317`）
- **24 小时本地汇率缓存与断网兜底**：
  - 优先从公开接口 `open.er-api.com`（备用 `api.frankfurter.app`）拉取 USD→CNY 汇率，单次总超时上限 `1.8s`（`FX_TIMEOUT_SEC`），获取后以 `0600` 权限原子写入 `<AI_QUOTA_DATA_DIR>/fx_rate_cache.json` 并缓存 24 小时（`FX_CACHE_TTL_SEC`）。
  - 降级顺序：24h 内有效本地缓存（`缓存`）→ 在线实时拉取（`实时`）→ 断网/超时回退过期旧缓存（`缓存·离线`）→ 内置默认汇率 `DEFAULT_USD_TO_CNY = 7.25`（`内置默认`），确保离线场景不阻塞、不报错。
- **自定义单价与消费警示色阈值（`src/ai_quota/analytics/cost.py`）**：
  - **`MODEL_PRICING`**：各模型单价表（单位：美元 / 百万 Tokens，细分 `input`、`output`、`cache_read`、`cache_write`），内置 `default` 兜底单价。
  - **`SOURCE_DEFAULT_MODEL`**：配置各聚合来源对应的代表计费模型（默认 `antigravity` → `claude-sonnet-4`、`codex` → `gpt-5.2-codex`、`gemini_cli` → `gemini-2.5-pro`、`legacy` → `default`）。
  - **`COST_WARN_CNY` / `COST_HIGH_CNY`**：下拉菜单「今日总花费」主行的每日人民币消费档位变色阈值（默认 `< ¥30` 绿、`¥30~¥100` 橙、`> ¥100` 红）。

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
