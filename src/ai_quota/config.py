"""Configuration loading from SwiftBar <xbar.var>, environment, and optional .env."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Dict, Mapping, Optional, Tuple


DEFAULT_GEMINI_QUOTA_URL = "https://cloudcode-pa.googleapis.com/v1internal:retrieveUserQuota"
DEFAULT_CODEX_USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
SAFE_GUI_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"


def _parse_bool(raw: Optional[str], default: bool) -> bool:
    if raw is None:
        return default
    val = raw.strip().lower()
    if val in ("1", "true", "yes", "on", "y"):
        return True
    if val in ("0", "false", "no", "off", "n"):
        return False
    return default


def _parse_float(raw: Optional[str], default: float, min_val: float, max_val: float) -> float:
    if raw is None or not raw.strip():
        return default
    try:
        parsed = float(raw.strip())
    except ValueError:
        return default
    return max(min_val, min(max_val, parsed))


def parse_dotenv_file(path: str) -> Dict[str, str]:
    """Parse a lightweight KEY=VALUE .env file without external dependencies."""
    values: Dict[str, str] = {}
    if not path or not os.path.isfile(path):
        return values
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    line = line[7:].strip()
                if "=" not in line:
                    continue
                key, val = line.split("=", 1)
                key = key.strip()
                val = val.strip()
                if not key:
                    continue
                if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                    val = val[1:-1]
                values[key] = val
    except OSError:
        return {}
    return values


def _expand_path(raw: str, home: str) -> str:
    raw = raw.strip()
    if raw == "~":
        return home
    if raw.startswith("~/"):
        return os.path.join(home, raw[2:])
    return os.path.abspath(os.path.expanduser(raw))


@dataclass(frozen=True)
class Config:
    home: str
    repo_root: str
    plugin_entry_path: str
    data_dir: str
    stats_path: str
    scan_cache_path: str
    quota_snapshot_path: str
    log_path: str
    legacy_stats_path: str
    enable_antigravity: bool
    enable_gemini_oauth: bool
    enable_codex: bool
    timeout_sec: float
    total_budget_sec: float
    allow_local_self_signed_tls: bool
    ca_bundle: Optional[str]
    debug_mode: bool
    antigravity_roots: Tuple[str, ...]
    antigravity_daemon_globs: Tuple[str, ...]
    gemini_creds_path: str
    gemini_chats_glob: str
    codex_dir: str
    codex_auth_path: str
    ide_settings_path: str
    gemini_quota_url: str
    codex_usage_url: str


def load_config(environ: Optional[Mapping[str, str]] = None) -> Config:
    """
    Build runtime configuration.

    Precedence (highest to lowest):
      1. Explicit process env AI_QUOTA_*
      2. SwiftBar <xbar.var> process env VAR_*
      3. Optional local .env in data_dir or repo_root
      4. Safe defaults
    """
    proc_env = dict(os.environ if environ is None else environ)
    home = os.path.abspath(proc_env.get("HOME") or os.path.expanduser("~"))

    default_repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    repo_root = _expand_path(proc_env.get("AI_QUOTA_REPO_ROOT") or default_repo_root, home)
    plugin_entry_path = _expand_path(
        proc_env.get("AI_QUOTA_PLUGIN_ENTRY")
        or os.path.join(repo_root, "plugin", "ai_quota.2m.sh"),
        home,
    )

    # Determine data directory before loading optional .env inside it
    raw_data_dir = (
        proc_env.get("AI_QUOTA_DATA_DIR")
        or proc_env.get("VAR_DATA_DIR")
        or ""
    ).strip()
    if raw_data_dir:
        data_dir = _expand_path(raw_data_dir, home)
    else:
        data_dir = os.path.join(home, ".config", "swiftbar-ai-quota")

    # Optional .env overrides (repo .env < data_dir .env < process env)
    dotenv_values: Dict[str, str] = {}
    dotenv_values.update(parse_dotenv_file(os.path.join(repo_root, ".env")))
    dotenv_values.update(parse_dotenv_file(os.path.join(data_dir, ".env")))

    def get_val(primary: str, var_alias: Optional[str] = None, default: Optional[str] = None) -> Optional[str]:
        if primary in proc_env and proc_env[primary] != "":
            return proc_env[primary]
        if var_alias and var_alias in proc_env and proc_env[var_alias] != "":
            return proc_env[var_alias]
        if primary in dotenv_values and dotenv_values[primary] != "":
            return dotenv_values[primary]
        if var_alias and var_alias in dotenv_values and dotenv_values[var_alias] != "":
            return dotenv_values[var_alias]
        return default

    # Allow .env to redirect data_dir if neither proc env nor VAR_DATA_DIR set it
    if not raw_data_dir:
        env_data_dir = (dotenv_values.get("AI_QUOTA_DATA_DIR") or dotenv_values.get("VAR_DATA_DIR") or "").strip()
        if env_data_dir:
            data_dir = _expand_path(env_data_dir, home)

    gemini_dir = os.path.join(home, ".gemini")
    antigravity_roots = (
        os.path.join(gemini_dir, "antigravity"),
        os.path.join(gemini_dir, "antigravity-cli"),
        os.path.join(gemini_dir, "antigravity-ide"),
        os.path.join(gemini_dir, "antigravity-backup"),
    )
    antigravity_daemon_globs = (
        os.path.join(gemini_dir, "antigravity", "daemon", "hub_*.json"),
        os.path.join(gemini_dir, "antigravity-ide", "daemon", "hub_*.json"),
    )

    codex_dir = _expand_path(
        get_val("AI_QUOTA_CODEX_DIR", default=os.path.join(home, ".codex")) or os.path.join(home, ".codex"),
        home,
    )
    codex_auth_default = os.path.join(codex_dir, "auth.json")
    codex_auth_path = _expand_path(
        get_val("AI_QUOTA_CODEX_AUTH_PATH", default=codex_auth_default) or codex_auth_default,
        home,
    )
    gemini_creds_default = os.path.join(gemini_dir, "oauth_creds.json")
    gemini_creds_path = _expand_path(
        get_val("AI_QUOTA_GEMINI_CREDS_PATH", default=gemini_creds_default) or gemini_creds_default,
        home,
    )
    gemini_chats_default = os.path.join(gemini_dir, "tmp", "*", "chats", "*.json")
    raw_gemini_chats = get_val("AI_QUOTA_GEMINI_CHATS_GLOB", default=gemini_chats_default) or gemini_chats_default
    gemini_chats_glob = (
        os.path.join(home, raw_gemini_chats[2:])
        if raw_gemini_chats.startswith("~/")
        else raw_gemini_chats
    )

    ide_settings_default = os.path.join(
        home, "Library", "Application Support", "Antigravity IDE", "User", "settings.json"
    )
    ide_settings_path = _expand_path(
        get_val("AI_QUOTA_IDE_SETTINGS_PATH", default=ide_settings_default) or ide_settings_default,
        home,
    )

    raw_ca = (get_val("AI_QUOTA_CA_BUNDLE", default="") or "").strip()
    ca_bundle = _expand_path(raw_ca, home) if raw_ca else None

    timeout_sec = _parse_float(get_val("AI_QUOTA_TIMEOUT_SEC", "VAR_TIMEOUT_SEC"), 4.0, 1.0, 15.0)
    total_budget_sec = _parse_float(
        get_val("AI_QUOTA_TOTAL_BUDGET_SEC", "VAR_TOTAL_BUDGET_SEC"),
        max(8.0, timeout_sec + 3.0),
        2.0,
        25.0,
    )

    return Config(
        home=home,
        repo_root=repo_root,
        plugin_entry_path=plugin_entry_path,
        data_dir=data_dir,
        stats_path=os.path.join(data_dir, "token_stats.json"),
        scan_cache_path=os.path.join(data_dir, "scan_cache.json"),
        quota_snapshot_path=os.path.join(data_dir, "quota_snapshot.json"),
        log_path=os.path.join(data_dir, "plugin.log"),
        legacy_stats_path=os.path.join(home, ".config", "swiftbar_token_stats.json"),
        enable_antigravity=_parse_bool(get_val("AI_QUOTA_ENABLE_ANTIGRAVITY", "VAR_ENABLE_ANTIGRAVITY"), True),
        enable_gemini_oauth=_parse_bool(get_val("AI_QUOTA_ENABLE_GEMINI_OAUTH", "VAR_ENABLE_GEMINI_OAUTH"), True),
        enable_codex=_parse_bool(get_val("AI_QUOTA_ENABLE_CODEX", "VAR_ENABLE_CODEX"), True),
        timeout_sec=timeout_sec,
        total_budget_sec=total_budget_sec,
        allow_local_self_signed_tls=_parse_bool(
            get_val("AI_QUOTA_ALLOW_LOCAL_SELF_SIGNED_TLS", "VAR_ALLOW_LOCAL_SELF_SIGNED_TLS"),
            True,
        ),
        ca_bundle=ca_bundle,
        debug_mode=_parse_bool(get_val("AI_QUOTA_DEBUG_MODE", "VAR_DEBUG_MODE"), False),
        antigravity_roots=antigravity_roots,
        antigravity_daemon_globs=antigravity_daemon_globs,
        gemini_creds_path=gemini_creds_path,
        gemini_chats_glob=gemini_chats_glob,
        codex_dir=codex_dir,
        codex_auth_path=codex_auth_path,
        ide_settings_path=ide_settings_path,
        gemini_quota_url=(get_val("AI_QUOTA_GEMINI_QUOTA_URL", default=DEFAULT_GEMINI_QUOTA_URL) or DEFAULT_GEMINI_QUOTA_URL).strip(),
        codex_usage_url=(get_val("AI_QUOTA_CODEX_USAGE_URL", default=DEFAULT_CODEX_USAGE_URL) or DEFAULT_CODEX_USAGE_URL).strip(),
    )
