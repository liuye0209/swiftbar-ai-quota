"""Local Antigravity daemon / language server quota provider."""

from __future__ import annotations

import glob
import json
import os
import re
import subprocess
import urllib.request
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from ..config import Config, SAFE_GUI_PATH
from ..formatting import format_countdown, parse_iso_utc, resolve_remaining_fraction
from ..security import build_local_tls_context


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _safe_mtime(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return -1.0


def _subprocess_env() -> Dict[str, str]:
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    existing_path = env.get("PATH", "")
    env["PATH"] = f"{SAFE_GUI_PATH}:{existing_path}" if existing_path else SAFE_GUI_PATH
    return env


def http_post_json(
    port: int,
    token: str,
    use_tls: bool,
    endpoint: str,
    payload: Dict[str, Any],
    timeout_sec: float = 4.0,
    allow_self_signed: bool = True,
    ca_bundle: Optional[str] = None,
    host: str = "127.0.0.1",
) -> Dict[str, Any]:
    scheme = "https" if use_tls else "http"
    url = f"{scheme}://{host}:{port}{endpoint}"
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "X-Codeium-Csrf-Token": token,
        },
    )
    ctx = (
        build_local_tls_context(host, allow_self_signed=allow_self_signed, ca_bundle=ca_bundle)
        if use_tls
        else None
    )
    with urllib.request.urlopen(req, timeout=timeout_sec, context=ctx) as resp:
        return json.loads(resp.read().decode("utf-8"))


def discover_antigravity_candidates(cfg: Config) -> List[Tuple[int, str, bool, str]]:
    """Return list of (port, csrf_token, use_tls, source_label) ordered by priority."""
    candidates: List[Tuple[int, str, bool, str]] = []
    seen: set = set()

    hub_files: List[str] = []
    for pattern in cfg.antigravity_daemon_globs:
        hub_files.extend(glob.glob(pattern))

    hub_files.sort(key=_safe_mtime, reverse=True)
    for path in hub_files:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            pid = int(data.get("pid") or 0)
            token = str(data.get("csrfToken") or "")
            if not pid or not token or not pid_alive(pid):
                continue
            label = os.path.basename(path)
            for key, tls in (("httpPort", False), ("httpsPort", True)):
                port = int(data.get(key) or 0)
                if port > 0 and (port, tls) not in seen:
                    seen.add((port, tls))
                    candidates.append((port, token, tls, label))
        except Exception:
            continue

    if not candidates:
        pgrep_bin = "/usr/bin/pgrep" if os.path.exists("/usr/bin/pgrep") else "pgrep"
        lsof_bin = "/usr/sbin/lsof" if os.path.exists("/usr/sbin/lsof") else "lsof"
        env = _subprocess_env()
        try:
            pgrep_cmd = [pgrep_bin]
            if hasattr(os, "getuid"):
                pgrep_cmd.extend(["-u", str(os.getuid())])
            pgrep_cmd.extend(["-fl", "(agy|language_server)"])
            out = subprocess.check_output(
                pgrep_cmd,
                env=env,
                stderr=subprocess.DEVNULL,
                timeout=3,
            ).decode("utf-8", errors="ignore")
            for line in out.splitlines():
                lower = line.lower()
                if "antigravity" not in lower and "--hub" not in lower:
                    continue
                m_tok = re.search(r"--csrf_token[=\s]+([A-Za-z0-9\-]+)", line)
                if not m_tok:
                    continue
                token = m_tok.group(1)
                parts = line.strip().split()
                if not parts:
                    continue
                pid = int(parts[0])
                ports: List[int] = []
                m_port = re.search(r"--(?:extension_server_port|hub-port)[=\s]+(\d+)", line)
                if m_port:
                    ports.append(int(m_port.group(1)))
                try:
                    lsof_out = subprocess.check_output(
                        [lsof_bin, "-nP", "-a", "-iTCP", "-sTCP:LISTEN", "-p", str(pid)],
                        env=env,
                        stderr=subprocess.DEVNULL,
                        timeout=3,
                    ).decode("utf-8", errors="ignore")
                    for pm in re.finditer(r":(\d+)\s+\(LISTEN\)", lsof_out):
                        p = int(pm.group(1))
                        if p not in ports:
                            ports.append(p)
                except Exception:
                    pass
                is_hub = "--hub" in lower
                protos = (False, True) if is_hub else (True, False)
                for p in ports:
                    for tls in protos:
                        if (p, tls) not in seen:
                            seen.add((p, tls))
                            candidates.append((p, token, tls, f"pid:{pid}"))
        except Exception:
            pass

    return candidates


def fetch_antigravity_quota(cfg: Config, now: datetime) -> Optional[Dict[str, Any]]:
    if not cfg.enable_antigravity:
        return None
    payload = {
        "metadata": {
            "ideName": "antigravity",
            "extensionName": "antigravity",
            "locale": "en",
        }
    }
    for port, token, use_tls, src in discover_antigravity_candidates(cfg):
        try:
            status_resp = http_post_json(
                port=port,
                token=token,
                use_tls=use_tls,
                endpoint="/exa.language_server_pb.LanguageServerService/GetUserStatus",
                payload=payload,
                timeout_sec=cfg.timeout_sec,
                allow_self_signed=cfg.allow_local_self_signed_tls,
                ca_bundle=cfg.ca_bundle,
            )
            user_status = status_resp.get("userStatus")
            if not isinstance(user_status, dict):
                continue

            summary_resp: Optional[Dict[str, Any]] = None
            try:
                summary_resp = http_post_json(
                    port=port,
                    token=token,
                    use_tls=use_tls,
                    endpoint="/exa.language_server_pb.LanguageServerService/RetrieveUserQuotaSummary",
                    payload=payload,
                    timeout_sec=cfg.timeout_sec,
                    allow_self_signed=cfg.allow_local_self_signed_tls,
                    ca_bundle=cfg.ca_bundle,
                )
            except Exception:
                summary_resp = None

            plan_status = user_status.get("planStatus") or {}
            plan_info = plan_status.get("planInfo") or {}
            plan_name = str(plan_info.get("planName") or "Antigravity")
            avail_credits = plan_status.get("availablePromptCredits")
            monthly_credits = plan_info.get("monthlyPromptCredits")
            credits = None
            if avail_credits is not None and monthly_credits:
                try:
                    a_val = float(avail_credits)
                    m_val = float(monthly_credits)
                    if m_val > 0:
                        credits = {
                            "available": int(a_val),
                            "monthly": int(m_val),
                            "pct": (a_val / m_val) * 100.0,
                        }
                except (TypeError, ValueError):
                    pass

            groups: List[Dict[str, Any]] = []
            raw_groups = ((summary_resp or {}).get("response") or {}).get("groups") or []
            for g in raw_groups:
                if not isinstance(g, dict):
                    continue
                g_name = str(g.get("displayName") or g.get("display_name") or "Unknown")
                buckets: List[Dict[str, Any]] = []
                for b in g.get("buckets") or []:
                    if not isinstance(b, dict):
                        continue
                    window = str(b.get("window") or "unknown")
                    reset_raw = b.get("resetTime") or b.get("reset_time")
                    frac = resolve_remaining_fraction(b, reset_raw)
                    pct = frac * 100.0 if frac is not None else None
                    reset_dt = parse_iso_utc(reset_raw)
                    buckets.append({
                        "window": window,
                        "display_name": str(b.get("displayName") or b.get("display_name") or window),
                        "pct": pct,
                        "reset_dt": reset_dt,
                        "reset_str": format_countdown(reset_dt, now),
                    })
                if buckets:
                    buckets.sort(key=lambda x: (0 if x["window"] == "5h" else 1 if x["window"] == "weekly" else 2))
                    groups.append({
                        "name": g_name,
                        "buckets": buckets,
                    })

            models: List[Dict[str, Any]] = []
            raw_models = (user_status.get("cascadeModelConfigData") or {}).get("clientModelConfigs") or []
            for m in raw_models:
                if not isinstance(m, dict):
                    continue
                qi = m.get("quotaInfo") or m.get("quota_info")
                if not qi:
                    continue
                reset_raw = qi.get("resetTime") or qi.get("reset_time")
                frac = resolve_remaining_fraction(qi, reset_raw)
                pct = frac * 100.0 if frac is not None else None
                reset_dt = parse_iso_utc(reset_raw)
                mid = str((m.get("modelOrAlias") or m.get("model_or_alias") or {}).get("model") or "")
                label = str(m.get("label") or mid or "Unknown")
                models.append({
                    "id": mid,
                    "label": label,
                    "pct": pct,
                    "reset_dt": reset_dt,
                    "reset_str": format_countdown(reset_dt, now),
                })

            return {
                "source": src,
                "plan_name": plan_name,
                "credits": credits,
                "groups": groups,
                "models": models,
            }
        except Exception:
            continue
    return None
