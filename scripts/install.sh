#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
REPO_ROOT="$(cd -P "${SCRIPT_DIR}/.." >/dev/null 2>&1 && pwd)"
SOURCE_PLUGIN="${REPO_ROOT}/plugin/ai_quota.2m.sh"

INTERVAL="${SWIFTBAR_REFRESH_INTERVAL:-2m}"
PLUGIN_DIR="${SWIFTBAR_PLUGIN_DIR:-}"
DRY_RUN="false"

usage() {
  cat <<'EOF'
Usage: scripts/install.sh [OPTIONS]

Install the SwiftBar AI Quota plugin via symlink into the SwiftBar plugin directory.

Options:
  --plugin-dir <DIR>   Override SwiftBar plugin directory
  --interval <DUR>     Refresh interval suffix (default: 2m, e.g. 1m, 2m, 5m)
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
    --interval)
      [ $# -ge 2 ] || { echo "Error: --interval requires a value" >&2; exit 1; }
      INTERVAL="$2"
      shift 2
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

case "$INTERVAL" in
  *[!A-Za-z0-9]*)
    echo "Error: invalid refresh interval '${INTERVAL}' (expected e.g. 2m, 5m, 30s)" >&2
    exit 1
    ;;
  "")
    echo "Error: refresh interval cannot be empty" >&2
    exit 1
    ;;
esac

if [ ! -f "$SOURCE_PLUGIN" ]; then
  echo "Error: plugin entrypoint not found at ${SOURCE_PLUGIN}" >&2
  exit 1
fi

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

TARGET_DIR="$(detect_plugin_dir)"
TARGET_LINK="${TARGET_DIR}/ai_quota.${INTERVAL}.sh"
BACKUP_DIR="${HOME}/.config/swiftbar-ai-quota/backups"

run_cmd() {
  if [ "$DRY_RUN" = "true" ]; then
    printf '[dry-run]'
    printf ' %q' "$@"
    printf '\n'
  else
    "$@"
  fi
}

echo "==> Enforcing repository file permissions"
run_cmd chmod 0755 "$SOURCE_PLUGIN" "${REPO_ROOT}/scripts/install.sh" "${REPO_ROOT}/scripts/uninstall.sh"
if [ "$DRY_RUN" = "true" ]; then
  echo "[dry-run] chmod 0644 all *.py under ${REPO_ROOT}/src"
else
  find "${REPO_ROOT}/src" -type f -name '*.py' -exec chmod 0644 {} +
fi

echo "==> Preparing SwiftBar plugin directory: ${TARGET_DIR}"
run_cmd mkdir -p "$TARGET_DIR"

# Safely back up any legacy single-file ai_quota*.py plugins OUTSIDE SwiftBar's plugin folder
shopt -s nullglob
LEGACY_FILES=("${TARGET_DIR}"/ai_quota*.py)
if [ "${#LEGACY_FILES[@]}" -gt 0 ]; then
  STAMP="$(date +%Y%m%d_%H%M%S)"
  echo "==> Backing up legacy Python plugin(s) to ${BACKUP_DIR}"
  run_cmd mkdir -p "$BACKUP_DIR"
  run_cmd chmod 0700 "$BACKUP_DIR"
  for legacy in "${LEGACY_FILES[@]}"; do
    base_name="$(basename "$legacy")"
    backup_target="${BACKUP_DIR}/${base_name}.${STAMP}.bak"
    run_cmd mv "$legacy" "$backup_target"
    run_cmd chmod 0600 "$backup_target"
  done
fi

# Remove any older symlinks in TARGET_DIR pointing to this repo's plugin with a different interval
for link in "${TARGET_DIR}"/ai_quota.*.sh; do
  if [ -L "$link" ] && [ "$link" != "$TARGET_LINK" ]; then
    link_dest="$(readlink "$link" || true)"
    if [ "$link_dest" = "$SOURCE_PLUGIN" ]; then
      echo "==> Removing previous interval symlink: ${link}"
      run_cmd rm -f "$link"
    fi
  fi
done
shopt -u nullglob

echo "==> Linking ${TARGET_LINK} -> ${SOURCE_PLUGIN}"
run_cmd ln -sfn "$SOURCE_PLUGIN" "$TARGET_LINK"

if [ "$DRY_RUN" != "true" ]; then
  if [ ! -L "$TARGET_LINK" ] || [ ! -x "$TARGET_LINK" ]; then
    echo "Error: installation verification failed for ${TARGET_LINK}" >&2
    exit 1
  fi
fi

echo ""
echo "Installation complete!"
echo "  Plugin symlink : ${TARGET_LINK}"
echo "  Repository     : ${REPO_ROOT}"
echo "  Data directory : ${HOME}/.config/swiftbar-ai-quota (mode 0700 / files 0600)"
echo ""
echo "Tip: Refresh SwiftBar via:"
echo '  open -g "swiftbar://refreshplugin?name=ai_quota"'
