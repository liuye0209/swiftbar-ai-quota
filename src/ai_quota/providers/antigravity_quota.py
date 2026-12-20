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
from ..security import LOOPBACK_HOSTS, build_local_tls_context
from .base import (
    ERROR_NONE,
    ERROR_PARSE,
    ERROR_TRANSIENT,
    ERROR_UNAVAILABLE,
    FetchResult,
    classify_exception,
    make_error_result,
    window_seconds_from_label,
)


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
    normalized_host = host.strip().lower()
    url_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    scheme = "https" if use_tls else "http"
    url = f"{scheme}://{url_host}:{port}{endpoint}"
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
    if normalized_host in LOOPBACK_HOSTS:
        handlers: List[urllib.request.BaseHandler] = [urllib.request.ProxyHandler({})]
        if ctx is not None:
            handlers.append(urllib.request.HTTPSHandler(context=ctx))
        opener = urllib.request.build_opener(*handlers)
        with opener.open(req, timeout=timeout_sec) as resp:
            return json.loads(resp.read().decode("utf-8"))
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


def _normalize_window(raw_window: Any, bucket_id: str = "", display_name: str = "") -> str:
    combined = f"{raw_window or ''} {bucket_id} {display_name}".lower()
    rw = str(raw_window or "").strip().lower()
    if rw in ("5h", "weekly", "daily", "monthly"):
        return rw
    if "5h" in combined or "five hour" in combined or "5-hour" in combined or "5_hour" in combined:
        return "5h"
    if "weekly" in combined or "week" in combined or "7d" in combined:
        return "weekly"
    if "daily" in combined or "24h" in combined or "1d" in combined:
        return "daily"
    if "monthly" in combined or "month" in combined or "30d" in combined:
        return "monthly"
    return rw or "unknown"


def _parse_group_models(description: str) -> List[str]:
    if not description:
        return []
    m = re.search(r"models within this group\s*:\s*(.+)$", description, flags=re.IGNORECASE)
    if not m:
        return []
    tail = m.group(1).strip().rstrip(".")
    return [part.strip() for part in tail.split(",") if part.strip()]


def _classify_fallback_pool(model_id: str, label: str) -> str:
    low = f"{model_id} {label}".lower()
    if "claude" in low:
        return "Claude"
    if "gpt" in low:
        return "GPT"
    if "gemini" in low or "orchestrator" in low:
        if "flash" in low:
            return "Gemini Flash"
        if "image" in low:
            return "Gemini Image"
        return "Gemini Pro"
    return label.strip() if label and label.strip() else "Other"


def _quota_signature(pct: Optional[float], reset_dt: Optional[datetime]) -> Tuple[Optional[float], Optional[str]]:
    pct_sig = round(float(pct), 2) if pct is not None else None
    rst_sig = reset_dt.isoformat() if isinstance(reset_dt, datetime) else None
    return pct_sig, rst_sig


def _collapse_client_models(
    raw_models: List[Any],
    grouped_models_map: Dict[str, Any],
    now: datetime,
) -> List[Dict[str, Any]]:
    """Parse clientModelConfigs and collapse identical-quota thinking-level variants via groupedModels."""
    slug_info: Dict[str, str] = {}
    id_to_group: Dict[str, Tuple[str, str]] = {}
    label_to_group: Dict[str, Tuple[str, str]] = {}

    if isinstance(grouped_models_map, dict):
        for g_slug, g_obj in grouped_models_map.items():
            if not isinstance(g_slug, str) or not isinstance(g_obj, dict):
                continue
            disp = str(g_obj.get("displayName") or g_slug).strip()
            slug_l = g_slug.strip().lower()
            slug_info[slug_l] = disp
            for lvl in g_obj.get("supportedThinkingLevels") or []:
                if not isinstance(lvl, dict):
                    continue
                suf = str(lvl.get("thinkingSuffix") or "").strip().lower()
                ldisp = str(lvl.get("thinkingDisplayName") or "").strip()
                if suf:
                    id_to_group[f"{slug_l}-{suf}"] = (g_slug, disp)
                    label_to_group[f"{disp} ({suf})".lower()] = (g_slug, disp)
                if ldisp:
                    label_to_group[f"{disp} ({ldisp})".lower()] = (g_slug, disp)

    parsed_rows: List[Dict[str, Any]] = []
    for m in raw_models:
        if not isinstance(m, dict):
            continue
        qi = m.get("quotaInfo") or m.get("quota_info")
        if not qi:
            continue
        reset_raw = qi.get("resetTime") or qi.get("reset_time")
        frac = resolve_remaining_fraction(qi, reset_raw)
        pct = frac * 100.0 if frac is not None else None
        # Antigravity GetUserStatus sets a rolling now+5h resetTime even when 100% full;
        # normalize full models to None so they match RetrieveUserQuotaSummary ("满额 · 无需重置").
        reset_dt = None if (frac is not None and frac >= 1.0) else parse_iso_utc(reset_raw)
        alias_id = str((m.get("modelOrAlias") or m.get("model_or_alias") or {}).get("model") or "")
        model_id = str(m.get("modelId") or m.get("model_id") or alias_id or "")
        label = str(m.get("label") or model_id or "Unknown")

        group_match: Optional[Tuple[str, str]] = None
        mid_l = model_id.strip().lower()
        lbl_l = label.strip().lower()
        if mid_l in id_to_group:
            group_match = id_to_group[mid_l]
        elif lbl_l in label_to_group:
            group_match = label_to_group[lbl_l]
        elif mid_l:
            for slug_l, disp in slug_info.items():
                if mid_l == slug_l or mid_l.startswith(slug_l + "-"):
                    group_match = (slug_l, disp)
                    break

        parsed_rows.append({
            "id": model_id,
            "label": label,
            "pct": pct,
            "reset_dt": reset_dt,
            "reset_str": format_countdown(reset_dt, now),
            "pool": "",
            "_group": group_match,
        })

    # Group thinking-level variants only when they belong to the same groupedModels entry
    # AND share the exact same quota signature (never hiding real per-variant quota differences).
    by_group_sigs: Dict[str, set] = {}
    for row in parsed_rows:
        gm = row["_group"]
        if gm is not None:
            by_group_sigs.setdefault(gm[0], set()).add(_quota_signature(row["pct"], row["reset_dt"]))

    models: List[Dict[str, Any]] = []
    emitted_groups: set = set()
    for row in parsed_rows:
        gm = row.pop("_group")
        if gm is not None and len(by_group_sigs.get(gm[0], set())) == 1:
            g_slug, g_disp = gm
            if g_slug in emitted_groups:
                continue
            emitted_groups.add(g_slug)
            row["id"] = g_slug
            row["label"] = g_disp
        models.append(row)

    return models


def _attach_pools_and_synthesize_groups(
    groups: List[Dict[str, Any]],
    models: List[Dict[str, Any]],
    now: datetime,
) -> List[Dict[str, Any]]:
    """Attach upstream pool names to models; synthesize fallback pools if upstream groups are absent."""
    if groups:
        name_to_group: Dict[str, str] = {}
        for g in groups:
            for m_name in g.get("models") or []:
                name_to_group[m_name.strip().lower()] = g["name"]

        for m in models:
            lbl_l = str(m.get("label") or "").strip().lower()
            matched = name_to_group.get(lbl_l, "")
            if not matched:
                for m_name_l, g_name in name_to_group.items():
                    if lbl_l.startswith(m_name_l + " ("):
                        matched = g_name
                        break
            if not matched:
                fb = _classify_fallback_pool(str(m.get("id") or ""), str(m.get("label") or ""))
                fb_l = fb.lower()
                for g in groups:
                    gn_l = str(g.get("name") or "").lower()
                    if ("gemini" in fb_l and "gemini" in gn_l) or (
                        ("claude" in fb_l or "gpt" in fb_l) and ("claude" in gn_l or "gpt" in gn_l)
                    ):
                        matched = g["name"]
                        break
            m["pool"] = matched
        return groups

    if not models:
        return []

    # Fallback synthesis when RetrieveUserQuotaSummary is unavailable:
    # classify models and merge Gemini Pro/Flash or Claude/GPT only when they share quota signatures.
    raw_pools: Dict[str, List[Dict[str, Any]]] = {}
    pool_order: List[str] = []
    for m in models:
        pname = _classify_fallback_pool(str(m.get("id") or ""), str(m.get("label") or ""))
        if pname not in raw_pools:
            raw_pools[pname] = []
            pool_order.append(pname)
        raw_pools[pname].append(m)

    def _pool_sigs(name: str) -> set:
        return {_quota_signature(x.get("pct"), x.get("reset_dt")) for x in raw_pools.get(name, [])}

    # Merge Gemini Pro + Gemini Flash into "Gemini" if they have identical quota signatures;
    # simplify standalone "Gemini Pro" -> "Gemini" when no Flash/Image peer exists and no model explicitly says "Pro".
    if "Gemini Pro" in raw_pools and "Gemini Flash" in raw_pools:
        if _pool_sigs("Gemini Pro") == _pool_sigs("Gemini Flash"):
            combined = raw_pools.pop("Gemini Pro") + raw_pools.pop("Gemini Flash")
            idx = pool_order.index("Gemini Pro")
            pool_order = [p for p in pool_order if p not in ("Gemini Pro", "Gemini Flash")]
            pool_order.insert(idx, "Gemini")
            raw_pools["Gemini"] = combined
    elif "Gemini Pro" in raw_pools and "Gemini Flash" not in raw_pools and "Gemini Image" not in raw_pools:
        has_explicit_pro = any("pro" in str(x.get("label") or "").lower() for x in raw_pools["Gemini Pro"])
        if not has_explicit_pro:
            raw_pools["Gemini"] = raw_pools.pop("Gemini Pro")
            pool_order = ["Gemini" if p == "Gemini Pro" else p for p in pool_order]

    # Merge Claude + GPT into "Claude / GPT" when both exist and share identical quota signatures
    if "Claude" in raw_pools and "GPT" in raw_pools and _pool_sigs("Claude") == _pool_sigs("GPT"):
        combined = raw_pools.pop("Claude") + raw_pools.pop("GPT")
        idx = pool_order.index("Claude")
        pool_order = [p for p in pool_order if p not in ("Claude", "GPT")]
        pool_order.insert(idx, "Claude / GPT")
        raw_pools["Claude / GPT"] = combined

    synthesized: List[Dict[str, Any]] = []
    for pname in pool_order:
        members = raw_pools.get(pname) or []
        if not members:
            continue
        for m in members:
            m["pool"] = pname
        pcts = [float(x["pct"]) for x in members if x.get("pct") is not None]
        if not pcts:
            continue
        min_pct = min(pcts)
        active_resets = [
            x["reset_dt"] for x in members if isinstance(x.get("reset_dt"), datetime)
        ]
        reset_dt = min(active_resets) if active_resets else None
        synthesized.append({
            "name": pname,
            "description": "",
            "models": [str(x.get("label") or "Unknown") for x in members],
            "buckets": [
                {
                    "bucket_id": "",
                    "window": "5h",
                    "window_sec": 18000,
                    "display_name": "5h",
                    "pct": min_pct,
                    "reset_dt": reset_dt,
                    "reset_str": format_countdown(reset_dt, now),
                }
            ],
        })
    return synthesized


def fetch_antigravity_result(cfg: Config, now: datetime) -> FetchResult:
    if not cfg.enable_antigravity:
        return FetchResult("antigravity", None, ERROR_UNAVAILABLE, "")
    candidates = discover_antigravity_candidates(cfg)
    if not candidates:
        return FetchResult("antigravity", None, ERROR_UNAVAILABLE, "未检测到运行中的本地服务")

    payload = {
        "metadata": {
            "ideName": "antigravity",
            "extensionName": "antigravity",
            "locale": "en",
        }
    }
    last_kind = ERROR_TRANSIENT
    last_summary = "本地服务连接失败"
    for port, token, use_tls, src in candidates:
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
                last_kind = ERROR_PARSE
                last_summary = "返回数据结构异常"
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
                            "pct": max(0.0, min(100.0, (a_val / m_val) * 100.0)),
                        }
                except (TypeError, ValueError):
                    pass

            groups: List[Dict[str, Any]] = []
            raw_groups = ((summary_resp or {}).get("response") or {}).get("groups") or []
            for g in raw_groups:
                if not isinstance(g, dict):
                    continue
                g_name = str(g.get("displayName") or g.get("display_name") or "Unknown")
                g_desc = str(g.get("description") or "")
                g_models = _parse_group_models(g_desc)
                buckets: List[Dict[str, Any]] = []
                for b in g.get("buckets") or []:
                    if not isinstance(b, dict):
                        continue
                    bucket_id = str(b.get("bucketId") or b.get("bucket_id") or "")
                    disp_name = str(b.get("displayName") or b.get("display_name") or "")
                    window = _normalize_window(b.get("window"), bucket_id, disp_name)
                    reset_raw = b.get("resetTime") or b.get("reset_time")
                    frac = resolve_remaining_fraction(b, reset_raw)
                    pct = frac * 100.0 if frac is not None else None
                    reset_dt = parse_iso_utc(reset_raw)
                    buckets.append({
                        "bucket_id": bucket_id,
                        "window": window,
                        "window_sec": window_seconds_from_label(window),
                        "display_name": disp_name or window,
                        "pct": pct,
                        "reset_dt": reset_dt,
                        "reset_str": format_countdown(reset_dt, now),
                    })
                if buckets:
                    win_rank = {"5h": 0, "daily": 1, "weekly": 2, "monthly": 3}
                    buckets.sort(key=lambda x: win_rank.get(x["window"], 9))
                    groups.append({
                        "name": g_name,
                        "description": g_desc,
                        "models": g_models,
                        "buckets": buckets,
                    })

            cascade_cfg = user_status.get("cascadeModelConfigData") or {}
            raw_models = cascade_cfg.get("clientModelConfigs") or []
            grouped_models_map = cascade_cfg.get("groupedModels") or {}
            models = _collapse_client_models(raw_models, grouped_models_map, now)
            groups = _attach_pools_and_synthesize_groups(groups, models, now)

            return FetchResult(
                provider="antigravity",
                snapshot={
                    "source": src,
                    "plan_name": plan_name,
                    "credits": credits,
                    "groups": groups,
                    "models": models,
                },
                error_kind=ERROR_NONE,
                error_summary="",
            )
        except Exception as exc:
            last_kind, last_summary = classify_exception(exc, home=cfg.home)
            continue
    return make_error_result("antigravity", last_kind, last_summary, home=cfg.home)


def fetch_antigravity_quota(cfg: Config, now: datetime) -> Optional[Dict[str, Any]]:
    res = fetch_antigravity_result(cfg, now)
    return res.snapshot if res.ok else None
