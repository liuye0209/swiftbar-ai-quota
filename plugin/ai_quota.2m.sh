#!/usr/bin/env bash
# <xbar.title>AI Quota & Token Monitor (Antigravity / Gemini / Codex)</xbar.title>
# <xbar.version>v1.3.0</xbar.version>
# <xbar.author>liuye0209</xbar.author>
# <xbar.author.github>liuye0209</xbar.author.github>
# <xbar.desc>Real-time quota monitor & persistent Today/Month/Year Token analytics for Antigravity, Gemini CLI, and Codex CLI</xbar.desc>
# <xbar.dependencies>bash,python3</xbar.dependencies>
# <xbar.abouturl>https://github.com/liuye0209/swiftbar-ai-quota</xbar.abouturl>
# <xbar.var>boolean(VAR_ENABLE_ANTIGRAVITY=true): Enable Antigravity local daemon quota & SQLite token scan</xbar.var>
# <xbar.var>boolean(VAR_ENABLE_GEMINI_OAUTH=true): Enable Gemini CLI OAuth quota & local chat token scan</xbar.var>
# <xbar.var>boolean(VAR_ENABLE_CODEX=true): Enable Codex CLI usage quota & local SQLite token scan</xbar.var>
# <xbar.var>number(VAR_TIMEOUT_SEC=4): Per-request HTTP timeout in seconds (1-15)</xbar.var>
# <xbar.var>string(VAR_DATA_DIR=""): Custom data directory (defaults to ~/.config/swiftbar-ai-quota)</xbar.var>
# <xbar.var>boolean(VAR_ALLOW_LOCAL_SELF_SIGNED_TLS=true): Allow self-signed TLS on 127.0.0.1 local daemon only</xbar.var>
# <xbar.var>boolean(VAR_DEBUG_MODE=false): Show daemon source label & enable verbose local error log</xbar.var>
# <swiftbar.hideAbout>false</swiftbar.hideAbout>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
# <swiftbar.hideLastUpdated>false</swiftbar.hideLastUpdated>
# <swiftbar.hideDisablePlugin>false</swiftbar.hideDisablePlugin>
# <swiftbar.hideSwiftBar>false</swiftbar.hideSwiftBar>
# <swiftbar.runInBash>false</swiftbar.runInBash>
# <swiftbar.refreshOnOpen>false</swiftbar.refreshOnOpen>
# <swiftbar.environment>[PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin, LANG=en_US.UTF-8, LC_ALL=en_US.UTF-8, PYTHONIOENCODING=utf-8]</swiftbar.environment>

set -u

# Fortify GUI PATH & UTF-8 locale (SwiftBar launches plugins with minimal PATH)
BASE_PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
if [ -n "${PATH:-}" ]; then
  export PATH="${BASE_PATH}:${PATH}"
else
  export PATH="${BASE_PATH}"
fi
export LANG="${LANG:-en_US.UTF-8}"
export LC_ALL="${LC_ALL:-en_US.UTF-8}"
export PYTHONIOENCODING="utf-8"
export PYTHONDONTWRITEBYTECODE="1"

render_fallback() {
  local headline="$1"
  local detail="$2"
  printf '⚠️ AI Quota 异常 | font=Menlo size=12 color=#D70015,#FF453A\n'
  printf -- '---\n'
  printf '%s | font=PingFangSC-Regular size=12 color=#D70015,#FF453A\n' "$headline"
  printf '%s | font=PingFangSC-Regular size=12 color=#6E6E73,#98989D\n' "$detail"
  printf '🔄 立即刷新 | refresh=true font=PingFangSC-Regular size=12\n'
}

resolve_script_path() {
  local src="$1"
  local dir=""
  local target=""
  while [ -L "$src" ]; do
    dir="$(cd -P "$(dirname "$src")" >/dev/null 2>&1 && pwd)" || return 1
    target="$(readlink "$src")" || return 1
    case "$target" in
      /*) src="$target" ;;
      *) src="${dir}/${target}" ;;
    esac
  done
  dir="$(cd -P "$(dirname "$src")" >/dev/null 2>&1 && pwd)" || return 1
  printf '%s/%s\n' "$dir" "$(basename "$src")"
}

find_gemini() {
  local cand=""
  local from_path=""
  local nvm_match=""

  if [ -n "${AI_QUOTA_GEMINI_BIN:-}" ]; then
    if [ -x "${AI_QUOTA_GEMINI_BIN}" ]; then
      printf '%s\n' "${AI_QUOTA_GEMINI_BIN}"
      return 0
    fi
    return 1
  fi

  from_path="$(command -v gemini 2>/dev/null || true)"
  for cand in "$from_path" /opt/homebrew/bin/gemini /usr/local/bin/gemini; do
    if [ -n "$cand" ] && [ -x "$cand" ]; then
      printf '%s\n' "$cand"
      return 0
    fi
  done

  if [ -n "${HOME:-}" ]; then
    for cand in \
      "${HOME}/.npm-global/bin/gemini" \
      "${HOME}/.volta/bin/gemini" \
      "${HOME}/.fnm/current/bin/gemini" \
      "${HOME}/.local/bin/gemini"; do
      if [ -x "$cand" ]; then
        printf '%s\n' "$cand"
        return 0
      fi
    done
    for cand in "${HOME}"/.nvm/versions/node/*/bin/gemini; do
      if [ -x "$cand" ]; then
        nvm_match="$cand"
      fi
    done
    if [ -n "$nvm_match" ]; then
      printf '%s\n' "$nvm_match"
      return 0
    fi
  fi
  return 1
}

prepend_node_dir_for_bin() {
  local cur="$1"
  local dir=""
  local target=""
  local node_dir=""
  local hops=0

  while [ "$hops" -lt 20 ]; do
    hops=$((hops + 1))
    dir="$(cd -P "$(dirname "$cur")" >/dev/null 2>&1 && pwd)" || break
    if [ -x "${dir}/node" ]; then
      node_dir="$dir"
    fi
    [ -L "$cur" ] || break
    target="$(readlink "$cur")" || break
    case "$target" in
      /*) cur="$target" ;;
      *) cur="${dir}/${target}" ;;
    esac
  done

  if [ -n "$node_dir" ]; then
    export PATH="${node_dir}:${PATH}"
    return 0
  fi

  if ! command -v node >/dev/null 2>&1 && [ -n "${HOME:-}" ]; then
    local cand=""
    for cand in "${HOME}/.volta/bin/node" "${HOME}/.fnm/current/bin/node" "${HOME}"/.nvm/versions/node/*/bin/node; do
      if [ -x "$cand" ]; then
        node_dir="$(dirname "$cand")"
      fi
    done
    if [ -n "$node_dir" ]; then
      export PATH="${node_dir}:${PATH}"
    fi
  fi
}

launch_gemini() {
  local gemini_bin=""
  gemini_bin="$(find_gemini)" || {
    printf '未找到可用的 Gemini CLI (gemini)。请先安装 @google/gemini-cli 或配置 AI_QUOTA_GEMINI_BIN。\n' >&2
    return 1
  }
  prepend_node_dir_for_bin "$gemini_bin"
  exec "$gemini_bin" "$@"
}

if [ "${1:-}" = "--login-gemini" ]; then
  shift
  launch_gemini "$@"
  exit $?
fi

is_usable_python() {
  local bin="$1"
  if [ -z "$bin" ] || [ ! -x "$bin" ]; then
    return 1
  fi
  # Avoid triggering macOS Xcode CLT GUI popup on /usr/bin/python3 stub
  if [ "$bin" = "/usr/bin/python3" ] && [ "$(uname -s)" = "Darwin" ]; then
    if command -v xcode-select >/dev/null 2>&1; then
      xcode-select -p >/dev/null 2>&1 || return 1
    fi
  fi
  "$bin" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1
}

find_python() {
  local cand=""
  local from_path=""

  if [ -n "${AI_QUOTA_PYTHON:-}" ] && is_usable_python "${AI_QUOTA_PYTHON}"; then
    printf '%s\n' "${AI_QUOTA_PYTHON}"
    return 0
  fi

  from_path="$(command -v python3 2>/dev/null || true)"
  for cand in /opt/homebrew/bin/python3 /usr/local/bin/python3 "$from_path" /usr/bin/python3; do
    if is_usable_python "$cand"; then
      printf '%s\n' "$cand"
      return 0
    fi
  done
  return 1
}

RESOLVED_SCRIPT="$(resolve_script_path "$0")" || {
  render_fallback "无法解析插件脚本路径" "请重新执行 scripts/install.sh 修复软链接"
  exit 0
}
PLUGIN_DIR="$(dirname "$RESOLVED_SCRIPT")"
REPO_ROOT="$(cd -P "${PLUGIN_DIR}/.." >/dev/null 2>&1 && pwd)" || {
  render_fallback "无法定位插件仓库根目录" "请检查软链接目标仓库是否完整"
  exit 0
}

if [ ! -f "${REPO_ROOT}/src/ai_quota/__main__.py" ]; then
  render_fallback "核心模块缺失 (src/ai_quota)" "请检查仓库目录完整性后重试"
  exit 0
fi

PYTHON_BIN="$(find_python)" || {
  render_fallback "未检测到可用的 Python 3.9+ 运行环境" "请通过 Homebrew 安装 python3 (brew install python) 或配置 AI_QUOTA_PYTHON"
  exit 0
}

export AI_QUOTA_REPO_ROOT="$REPO_ROOT"
export AI_QUOTA_PLUGIN_ENTRY="$0"
export PYTHONPATH="${REPO_ROOT}/src${PYTHONPATH:+:${PYTHONPATH}}"

exec "$PYTHON_BIN" -B -m ai_quota "$@"
