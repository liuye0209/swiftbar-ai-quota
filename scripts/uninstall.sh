#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
REPO_ROOT="$(cd -P "${SCRIPT_DIR}/.." >/dev/null 2>&1 && pwd)"
SOURCE_PLUGIN="${REPO_ROOT}/plugin/ai_quota.2m.sh"

PLUGIN_DIR="${SWIFTBAR_PLUGIN_DIR:-}"
PURGE_DATA="false"
DRY_RUN="false"

usage() {
  cat <<'EOF'
Usage: scripts/uninstall.sh [OPTIONS]

Uninstall the SwiftBar AI Quota plugin symlink while preserving historical token stats by default.

Options:
  --plugin-dir <DIR>   Override SwiftBar plugin directory
  --purge-data         Also remove ~/.config/swiftbar-ai-quota (stats, cache, logs)
  --dry-run            Print actions without making changes
  -h, --help           Show this help message
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --plugin-dir)
      [ $# -ge 2 ] || { echo "Error: --plugin-dir requires a value" >&2; exit 1; }
      PLUGIN_DIR="$2"
      shift 2
      ;;
    --purge-data)
      PURGE_DATA="true"
      shift
      ;;
    --dry-run)
      DRY_RUN="true"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Error: unknown argument: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

detect_plugin_dir() {
  if [ -n "$PLUGIN_DIR" ]; then
    printf '%s\n' "$PLUGIN_DIR"
    return 0
  fi
  if [ "$(uname -s)" = "Darwin" ] && command -v defaults >/dev/null 2>&1; then
    local configured=""
    configured="$(defaults read com.ameba.SwiftBar PluginDirectory 2>/dev/null || true)"
    if [ -n "$configured" ]; then
      printf '%s\n' "${configured/#\~/$HOME}"
      return 0
    fi
  fi
  printf '%s\n' "${HOME}/.swiftbar"
}

run_cmd() {
  if [ "$DRY_RUN" = "true" ]; then
    printf '[dry-run]'
    printf ' %q' "$@"
    printf '\n'
  else
    "$@"
  fi
}

TARGET_DIR="$(detect_plugin_dir)"
DATA_DIR="${AI_QUOTA_DATA_DIR:-${HOME}/.config/swiftbar-ai-quota}"
REMOVED=0

if [ -d "$TARGET_DIR" ]; then
  shopt -s nullglob
  for entry in "${TARGET_DIR}"/ai_quota*.sh; do
    if [ -L "$entry" ]; then
      link_dest="$(readlink "$entry" || true)"
      if [ "$link_dest" = "$SOURCE_PLUGIN" ]; then
        echo "==> Removing plugin symlink: ${entry}"
        run_cmd rm -f "$entry"
        REMOVED=$((REMOVED + 1))
      fi
    fi
  done
  shopt -u nullglob
fi

if [ "$REMOVED" -eq 0 ]; then
  echo "No matching symlinks found in ${TARGET_DIR}."
fi

if [ "$PURGE_DATA" = "true" ]; then
  if [ -d "$DATA_DIR" ]; then
    echo "==> Purging plugin data directory: ${DATA_DIR}"
    run_cmd rm -rf "$DATA_DIR"
  fi
else
  echo "Historical stats preserved at: ${DATA_DIR} (pass --purge-data to remove)."
fi
