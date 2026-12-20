"""SwiftBar menu protocol rendering and fatal-error fallback output."""

from __future__ import annotations

import os
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from .analytics.cost import (
    DEFAULT_USD_TO_CNY,
    CostBreakdown,
    FxRate,
    calculate_sources_cost,
    cost_tier_color,
    format_cny,
    format_usd,
    usd_to_cny,
)
from .analytics.pace import PaceReport, format_duration_compact
from .config import Config
from .formatting import (
    COLOR_ACCENT_BLUE,
    COLOR_ACCENT_GREEN,
    COLOR_ACCENT_PURPLE,
    COLOR_CRITICAL_RED,
    COLOR_MUTED,
    COLOR_PRIMARY,
    COLOR_WARN_ORANGE,
    FONT_HEADER,
    FONT_MONO,
    FONT_MONO_SM,
    FONT_SUBHEADER,
    FONT_UI,
    format_tokens_short,
    group_icon_and_short,
    parse_iso_utc,
    pick_group_headline_pct,
    progress_bar,
    quota_text_color,
    safe_str,
    safe_tooltip,
    status_badge,
    status_dot,
    title_text_color,
    window_label,
)
from .security import collapse_home_path, escape_swiftbar_param, redact_sensitive_text


def format_token_tooltip(period_label: str, bucket: Dict[str, int], extra: str = "") -> str:
    parts = [
        f"{period_label} 精确消耗: {bucket['total']:,} tokens",
        f"输入 {bucket['input']:,}",
        f"缓存命中 {bucket['cache_read']:,}",
    ]
    if bucket["cache_write"] > 0:
        parts.append(f"缓存写入 {bucket['cache_write']:,}")
    parts.append(f"输出 {bucket['output']:,}")
    if bucket["reasoning"] > 0:
        parts.append(f"思考 {bucket['reasoning']:,}")
    parts.append(f"请求 {bucket['requests']:,} 次")
    if extra:
        parts.append(extra)
    return safe_tooltip(" · ".join(parts))


_SOURCE_LABELS: Dict[str, str] = {
    "antigravity": "Antigravity",
    "codex": "Codex CLI",
    "gemini_cli": "Gemini CLI",
    "legacy": "历史存档",
}


def render_today_cost_section(
    today_b: Dict[str, int],
    today_sources: Optional[Dict[str, Dict[str, int]]],
    fx_rate: FxRate,
    emit: Callable[[str], None] = print,
) -> None:
    """Render the top-of-menu Today Token Cost card with aligned USD/CNY breakdown."""
    today_cost, per_source = calculate_sources_cost(today_b, today_sources)
    today_cny = usd_to_cny(today_cost.total_usd, fx_rate.rate)
    est_prefix = "≈" if today_cost.is_estimated else ""

    emit(f"💰 今日 Token 花费 | {FONT_HEADER} color={COLOR_ACCENT_PURPLE}")
    emit(
        f"  今日总花费  {est_prefix}{format_usd(today_cost.total_usd)} ({format_cny(today_cny)}) | {FONT_MONO} trim=false color={cost_tier_color(today_cny)}"
    )

    if per_source and today_sources:
        active_sources = [
            (sn, per_source[sn], today_sources[sn])
            for sn in per_source
            if sn in today_sources and today_sources[sn].get("total", 0) > 0
        ]
        if active_sources:
            emit(f"--📦 按来源花费估算 | {FONT_SUBHEADER} color={COLOR_MUTED}")
            for sn, sc, sb in sorted(active_sources, key=lambda item: item[1].total_usd, reverse=True):
                lbl = safe_str(_SOURCE_LABELS.get(sn, sn))
                sc_cny = usd_to_cny(sc.total_usd, fx_rate.rate)
                emit(
                    f"--  {lbl:<12} {format_tokens_short(sb['total']):>7}  {format_usd(sc.total_usd):>8}  {format_cny(sc_cny):>9}  [{sc.model_key}] | {FONT_MONO_SM} trim=false color={COLOR_PRIMARY}"
                )

    total_tok = today_b.get("total", 0)
    if total_tok > 0:
        rows: List[Tuple[str, int, float]] = [
            ("新增输入", today_b.get("input", 0), today_cost.input_usd),
        ]
        if today_b.get("cache_read", 0) > 0:
            rows.append(("缓存命中", today_b.get("cache_read", 0), today_cost.cache_read_usd))
        if today_b.get("cache_write", 0) > 0:
            rows.append(("缓存写入", today_b.get("cache_write", 0), today_cost.cache_write_usd))
        rows.append(("模型输出", today_b.get("output", 0), today_cost.output_usd))
        if today_cost.unclassified_usd > 0.0:
            comp_sum = (
                today_b.get("input", 0)
                + today_b.get("output", 0)
                + today_b.get("cache_read", 0)
                + today_b.get("cache_write", 0)
            )
            rows.append(("兜底估算", max(0, total_tok - comp_sum), today_cost.unclassified_usd))

        for label, tok_cnt, usd_val in rows:
            cny_val = usd_to_cny(usd_val, fx_rate.rate)
            emit(
                f"  {label}  {format_tokens_short(tok_cnt):>7}  {format_usd(usd_val):>8}  {format_cny(cny_val):>9} | {FONT_MONO} trim=false color={COLOR_PRIMARY}"
            )
    else:
        emit(f"  今日暂无 Token 消耗 | {FONT_MONO_SM} trim=false color={COLOR_MUTED}")

    emit(
        f"  汇率: 1 USD ≈ {fx_rate.rate:.2f} CNY ({fx_rate.label()}) | {FONT_MONO_SM} trim=false color={COLOR_MUTED}"
    )
    emit("---")


def _format_cost_pair(cost: CostBreakdown, fx_rate: FxRate) -> str:
    est = "≈" if cost.is_estimated else ""
    return f"{est}{format_usd(cost.total_usd)} / {format_cny(usd_to_cny(cost.total_usd, fx_rate.rate))}"


def render_token_period_submenu(
    period_title: str,
    bucket: Dict[str, int],
    sources: Dict[str, Dict[str, int]],
    emit: Callable[[str], None] = print,
    active_days: Optional[int] = None,
    daily_rows: Optional[List[Tuple[str, Dict[str, int]]]] = None,
    monthly_rows: Optional[List[Tuple[str, Dict[str, int]]]] = None,
    fx_rate: Optional[FxRate] = None,
    daily_sources: Optional[Dict[str, Dict[str, Dict[str, int]]]] = None,
    monthly_sources: Optional[Dict[str, Dict[str, Dict[str, int]]]] = None,
    show_cost: bool = False,
) -> None:
    """Render exact token breakdown & history submenus under Today / Month / Year."""
    total = bucket["total"]
    inp = bucket["input"]
    cache_read = bucket["cache_read"]
    cache_write = bucket["cache_write"]
    out = bucket["output"]
    reasoning = bucket["reasoning"]
    reqs = bucket["requests"]

    total_in_ctx = inp + cache_read + cache_write
    hit_rate = (cache_read / total_in_ctx * 100.0) if total_in_ctx > 0 else 0.0
    active_fx = fx_rate if fx_rate is not None else FxRate(rate=DEFAULT_USD_TO_CNY, source="default")
    period_cost, per_source = calculate_sources_cost(bucket, sources) if show_cost else (None, {})

    def _cost_cols(usd_val: float) -> str:
        return f"  {format_usd(usd_val):>9}  {format_cny(usd_to_cny(usd_val, active_fx.rate)):>9}"

    emit(f"--{safe_str(period_title)} 精确明细 | {FONT_SUBHEADER} color={COLOR_ACCENT_PURPLE}")
    if show_cost and period_cost is not None:
        emit(
            f"--🔢 精确总计  {total:>14,} tokens  {_format_cost_pair(period_cost, active_fx)} | {FONT_MONO} trim=false color={COLOR_PRIMARY}"
        )
        emit(
            f"--📥 新增输入  {inp:>14,} tokens{_cost_cols(period_cost.input_usd)} | {FONT_MONO_SM} trim=false color={COLOR_MUTED}"
        )
        if cache_read > 0:
            emit(
                f"--⚡ 缓存命中  {cache_read:>14,} tokens{_cost_cols(period_cost.cache_read_usd)}  ({hit_rate:4.1f}%) | {FONT_MONO_SM} trim=false color={COLOR_ACCENT_GREEN}"
            )
        if cache_write > 0:
            emit(
                f"--💾 缓存写入  {cache_write:>14,} tokens{_cost_cols(period_cost.cache_write_usd)} | {FONT_MONO_SM} trim=false color={COLOR_MUTED}"
            )
        rsn_suffix = f"  (含思考 {reasoning:,})" if reasoning > 0 else ""
        emit(
            f"--📤 模型输出  {out:>14,} tokens{_cost_cols(period_cost.output_usd)}{rsn_suffix} | {FONT_MONO_SM} trim=false color={COLOR_MUTED}"
        )
    else:
        emit(f"--🔢 精确总计  {total:>14,} tokens | {FONT_MONO} color={COLOR_PRIMARY}")
        emit(f"--📥 新增输入  {inp:>14,} tokens | {FONT_MONO_SM} color={COLOR_MUTED}")
        if cache_read > 0:
            emit(
                f"--⚡ 缓存命中  {cache_read:>14,} tokens  ({hit_rate:4.1f}%) | {FONT_MONO_SM} color={COLOR_ACCENT_GREEN}"
            )
        if cache_write > 0:
            emit(f"--💾 缓存写入  {cache_write:>14,} tokens | {FONT_MONO_SM} color={COLOR_MUTED}")
        if reasoning > 0:
            emit(
                f"--📤 模型输出  {out:>14,} tokens  (含思考 {reasoning:,}) | {FONT_MONO_SM} color={COLOR_MUTED}"
            )
        else:
            emit(f"--📤 模型输出  {out:>14,} tokens | {FONT_MONO_SM} color={COLOR_MUTED}")
    emit(f"--🔁 请求次数  {reqs:>14,} 次 | {FONT_MONO_SM} color={COLOR_MUTED}")

    if active_days is not None and active_days > 0:
        avg_day = total // active_days
        emit(
            f"--📆 活跃天数  {active_days:>14} 天  (日均 {format_tokens_short(avg_day)}) | {FONT_MONO_SM} color={COLOR_MUTED}"
        )

    if len(sources) > 1:
        emit("-----")
        emit(f"--📦 来源分布 | {FONT_SUBHEADER} color={COLOR_MUTED}")
        for sn, sb in sorted(sources.items(), key=lambda kv: kv[1]["total"], reverse=True):
            lbl = safe_str(_SOURCE_LABELS.get(sn, sn))
            pct = (sb["total"] / total * 100.0) if total > 0 else 0.0
            if show_cost:
                sc = per_source.get(sn) or calculate_sources_cost(sb, {sn: sb})[0]
                emit(
                    f"--  {lbl:<12} {format_tokens_short(sb['total']):>7}  ({pct:4.1f}%){_cost_cols(sc.total_usd)} | {FONT_MONO_SM} trim=false color={COLOR_PRIMARY}"
                )
            else:
                emit(
                    f"--  {lbl:<12} {format_tokens_short(sb['total']):>7}  ({sb['total']:,} · {pct:4.1f}%) | {FONT_MONO_SM} trim=false color={COLOR_PRIMARY}"
                )

    if daily_rows:
        emit("-----")
        shown = daily_rows[:7]
        emit(f"--📅 本月每日记录 (近 {len(shown)} 天) | {FONT_SUBHEADER} color={COLOR_MUTED}")
        max_day = max((b["total"] for _, b in shown), default=0)
        for day_str, db in shown:
            rel_pct = (db["total"] / max_day * 100.0) if max_day > 0 else 0.0
            bar = progress_bar(rel_pct, width=6)
            short = format_tokens_short(db["total"])
            day_srcs = daily_sources.get(day_str) if isinstance(daily_sources, dict) else None
            day_cost, _ = calculate_sources_cost(db, day_srcs)
            cost_suffix = f"  {_format_cost_pair(day_cost, active_fx)}"
            emit(
                f"--  {day_str}  {bar}  {short:>7}  ({db['total']:,}){cost_suffix} | {FONT_MONO_SM} trim=false color={COLOR_PRIMARY}"
            )

    if monthly_rows:
        emit("-----")
        emit(f"--🗓️ 本年各月汇总 ({len(monthly_rows)} 个月) | {FONT_SUBHEADER} color={COLOR_MUTED}")
        max_mon = max((b["total"] for _, b in monthly_rows), default=0)
        for ym_str, mb in monthly_rows[:12]:
            rel_pct = (mb["total"] / max_mon * 100.0) if max_mon > 0 else 0.0
            bar = progress_bar(rel_pct, width=6)
            short = format_tokens_short(mb["total"])
            if show_cost:
                mon_srcs = monthly_sources.get(ym_str) if isinstance(monthly_sources, dict) else None
                mon_cost, _ = calculate_sources_cost(mb, mon_srcs)
                cost_suffix = f"  {_format_cost_pair(mon_cost, active_fx)}"
            else:
                cost_suffix = ""
            emit(
                f"--  {ym_str}     {bar}  {short:>7}  ({mb['total']:,}){cost_suffix} | {FONT_MONO_SM} trim=false color={COLOR_PRIMARY}"
            )


def _ag_own_min_pct(ag: Dict[str, Any]) -> Optional[float]:
    pcts: List[float] = []
    for g in ag.get("groups") or []:
        p = pick_group_headline_pct(g)
        if p is not None:
            pcts.append(p)
    if not pcts:
        for m in ag.get("models") or []:
            if m.get("pct") is not None:
                pcts.append(float(m["pct"]))
    return min(pcts) if pcts else None


def _short_pool_tag(short_name: str) -> str:
    """Compact suffix for disambiguating menu-bar pools that share the same icon."""
    s = short_name.strip()
    for prefix in ("Gemini ", "Claude ", "GPT "):
        if s.lower().startswith(prefix.lower()) and len(s) > len(prefix):
            return s[len(prefix):].strip()
    return s


def _pace_inline_tag(item: Dict[str, Any]) -> str:
    pace = item.get("pace")
    if isinstance(pace, PaceReport) and pace.status == "at_risk" and pace.eta_to_limit_sec is not None:
        return f"  🔥 ~{format_duration_compact(pace.eta_to_limit_sec)}触顶"
    return ""


def _pace_tooltip_suffix(item: Dict[str, Any]) -> str:
    pace = item.get("pace")
    if not isinstance(pace, PaceReport):
        return ""
    parts: List[str] = []
    if pace.burn_rate_per_hour is not None:
        parts.append(f"消耗速率 {pace.burn_rate_per_hour:.1f}%/h")
    if pace.status == "at_risk" and pace.eta_to_limit_sec is not None:
        parts.append(f"预计 {format_duration_compact(pace.eta_to_limit_sec)} 触顶")
    elif pace.status == "sustainable":
        parts.append("当前速率可持续至重置")
    if pace.expected_pct is not None and pace.pace_delta_pct is not None:
        sign = "+" if pace.pace_delta_pct >= 0 else ""
        parts.append(f"均匀基准 {pace.expected_pct:.0f}% ({sign}{pace.pace_delta_pct:.1f}%)")
    return (" · " + " · ".join(parts)) if parts else ""


def _provider_cache_tag(data: Dict[str, Any]) -> str:
    if data.get("stale_badge"):
        return f" · {safe_str(data['stale_badge'])}"
    if data.get("cached") and data.get("cached_at"):
        return f" · 缓存于 {safe_str(data['cached_at'])}"
    return ""


def _render_stale_error_note(cfg: Config, data: Dict[str, Any], emit: Callable[[str], None]) -> None:
    fb_raw = data.get("fallback_error")
    if fb_raw:
        fb = safe_str(redact_sensitive_text(str(fb_raw), cfg.home, max_len=80))
        emit(f"--⚠️ 实时拉取失败 ({fb})，当前展示陈旧缓存 | {FONT_UI} color={COLOR_MUTED}")


def render_quota_section(
    cfg: Config,
    ag: Optional[Dict[str, Any]],
    gemini_cli: Optional[Dict[str, Any]],
    codex: Optional[Dict[str, Any]],
    min_headline: Optional[float],
    emit: Callable[[str], None] = print,
) -> None:
    # --- Card 2: Antigravity Quota ---
    if cfg.enable_antigravity:
        if ag and ag.get("state") == "reauth_required":
            err = safe_str(redact_sensitive_text(str(ag.get("error") or "凭证已过期"), cfg.home, max_len=80))
            emit(f"🔑 Antigravity 需重新授权 ({err}) | {FONT_HEADER} color={COLOR_CRITICAL_RED}")
        elif ag and ag.get("state") == "error":
            err = safe_str(redact_sensitive_text(str(ag.get("error") or "采集失败"), cfg.home, max_len=80))
            emit(f"⚠️ Antigravity 读取失败: {err} | {FONT_HEADER} color={COLOR_WARN_ORANGE}")
        elif ag:
            ag_min = _ag_own_min_pct(ag)
            badge = status_badge(ag_min if ag_min is not None else min_headline)
            cache_tag = _provider_cache_tag(ag)
            emit(
                f"⚡ Antigravity 实时配额 · {safe_str(ag['plan_name'])}{cache_tag}  ({badge}) | {FONT_HEADER} color={COLOR_ACCENT_BLUE}"
            )
            _render_stale_error_note(cfg, ag, emit)
            if ag.get("groups"):
                for g in ag["groups"]:
                    icon, short = group_icon_and_short(g["name"])
                    members = g.get("models") or []
                    tip_attr = (
                        f' tooltip="{safe_tooltip("包含模型: " + ", ".join(str(x) for x in members))}"'
                        if members
                        else ""
                    )
                    emit(f"{icon} {safe_str(short)} 配额池 | {FONT_SUBHEADER} color={COLOR_PRIMARY}{tip_attr}")
                    for b in g["buckets"]:
                        w_lbl = window_label(b["window"])
                        pct = b["pct"]
                        pct_txt = f"{pct:5.1f}%" if pct is not None else "  N/A "
                        used_txt = f"已用 {max(0.0, 100.0 - pct):.1f}%" if pct is not None else "状态未知"
                        dot = status_dot(pct)
                        bar = progress_bar(pct, width=10)
                        col = quota_text_color(pct)
                        tip = safe_tooltip(
                            f"{short} {w_lbl} · 剩余 {pct_txt.strip()} ({used_txt}) · 重置: {b['reset_str']}{_pace_tooltip_suffix(b)}"
                        )
                        pace_tag = _pace_inline_tag(b)
                        emit(
                            f'  {dot} {w_lbl}  {bar}  {pct_txt}  ⏱ {safe_str(b["reset_str"])}{safe_str(pace_tag)} | {FONT_MONO} trim=false color={col} tooltip="{tip}"'
                        )

            if ag.get("credits"):
                cr = ag["credits"]
                pct = cr["pct"]
                dot = status_dot(pct)
                bar = progress_bar(pct, width=10)
                col = quota_text_color(pct)
                used_cr = max(0, cr["monthly"] - cr["available"])
                tip = safe_tooltip(
                    f"Prompt Credits · 剩余 {cr['available']:,} / {cr['monthly']:,} (已用 {used_cr:,}, 占比 {100.0 - pct:.1f}%)"
                )
                emit("---")
                emit(f"💎 Prompt Credits 积分 | {FONT_SUBHEADER} color={COLOR_PRIMARY}")
                emit(
                    f'  {dot} 月度余量  {bar}  {pct:5.1f}%  ({cr["available"]:,}/{cr["monthly"]:,}) | {FONT_MONO} trim=false color={col} tooltip="{tip}"'
                )

            if ag.get("models"):
                emit("---")
                emit(f"📋 模型额度明细 ({len(ag['models'])} 个) | {FONT_SUBHEADER} color={COLOR_MUTED}")
                for m in ag["models"]:
                    pct = m["pct"]
                    pct_txt = f"{pct:5.1f}%" if pct is not None else "  N/A "
                    used_txt = f"已用 {max(0.0, 100.0 - pct):.1f}%" if pct is not None else "未知"
                    dot = status_dot(pct)
                    bar = progress_bar(pct, width=8)
                    col = quota_text_color(pct)
                    label = safe_str(m.get("label") or "Unknown")
                    pool_txt = f" · 配额池: {m['pool']}" if m.get("pool") else ""
                    tip = safe_tooltip(
                        f"{label} · 剩余 {pct_txt.strip()} ({used_txt}) · 重置: {m['reset_str']}{pool_txt}"
                    )
                    emit(
                        f'--{dot} {label:<28} {bar}  {pct_txt}  ⏱ {safe_str(m["reset_str"])} | {FONT_MONO} color={col} tooltip="{tip}"'
                    )
        else:
            emit(f"⚡ Antigravity 未运行或未连接 | {FONT_HEADER} color={COLOR_WARN_ORANGE}")
            emit(f"--请打开 Antigravity / Antigravity IDE 后刷新 | {FONT_UI} color={COLOR_MUTED}")
    else:
        emit(f"⚡ Antigravity · 已在配置中禁用 | {FONT_UI} color={COLOR_MUTED}")

    # --- Card 3: Gemini CLI OAuth (if enabled & present) ---
    if cfg.enable_gemini_oauth and gemini_cli:
        if gemini_cli.get("state") == "reauth_required":
            emit("---")
            err = safe_str(redact_sensitive_text(str(gemini_cli.get("error") or "凭证已过期"), cfg.home, max_len=80))
            emit(f"🔑 Gemini CLI OAuth · 需重新授权 ({err}) | {FONT_SUBHEADER} color={COLOR_CRITICAL_RED}")
        elif gemini_cli.get("state") == "error":
            emit("---")
            err = safe_str(redact_sensitive_text(str(gemini_cli.get("error") or "读取失败"), cfg.home, max_len=80))
            emit(f"⚠️ Gemini CLI OAuth 读取失败: {err} | {FONT_UI} color={COLOR_WARN_ORANGE}")
        elif gemini_cli.get("buckets"):
            emit("---")
            cache_tag = _provider_cache_tag(gemini_cli)
            emit(f"♊ Gemini CLI OAuth{cache_tag} | {FONT_SUBHEADER} color={COLOR_ACCENT_BLUE}")
            _render_stale_error_note(cfg, gemini_cli, emit)
            for b in gemini_cli["buckets"]:
                pct = b["pct"]
                pct_txt = f"{pct:5.1f}%" if pct is not None else "  N/A "
                col = quota_text_color(pct)
                tip = safe_tooltip(
                    f"Gemini CLI {b['label']} · 剩余 {pct_txt.strip()} · 重置: {b['reset_str']}{_pace_tooltip_suffix(b)}"
                )
                pace_tag = _pace_inline_tag(b)
                emit(
                    f'  {status_dot(pct)} {safe_str(b["label"]):<22} {progress_bar(pct, 8)}  {pct_txt}  ⏱ {safe_str(b["reset_str"])}{safe_str(pace_tag)} | {FONT_MONO} trim=false color={col} tooltip="{tip}"'
                )

    # --- Card 4: Codex CLI (if enabled) ---
    if cfg.enable_codex:
        if codex:
            emit("---")
            if codex.get("state") == "reauth_required":
                err = safe_str(redact_sensitive_text(str(codex.get("error") or "凭证已过期"), cfg.home, max_len=80))
                emit(f"🔑 Codex CLI · 需重新授权 ({err}) | {FONT_SUBHEADER} color={COLOR_CRITICAL_RED}")
            elif codex.get("status") == "ok" and codex.get("state") != "error":
                plan = safe_str(str(codex.get("plan", "Codex")))
                cache_tag = _provider_cache_tag(codex)
                emit(f"⚡ Codex CLI · {plan}{cache_tag} | {FONT_SUBHEADER} color={COLOR_ACCENT_GREEN}")
                _render_stale_error_note(cfg, codex, emit)
                for w in codex.get("windows") or []:
                    w_lbl = window_label(w["window"])
                    pct = w["pct"]
                    col = quota_text_color(pct)
                    tip = safe_tooltip(
                        f"Codex {w_lbl} · 剩余 {pct:.1f}% (已用 {max(0.0, 100.0 - pct):.1f}%) · 重置: {w['reset_str']}{_pace_tooltip_suffix(w)}"
                    )
                    pace_tag = _pace_inline_tag(w)
                    emit(
                        f'  {status_dot(pct)} {w_lbl}  {progress_bar(pct, 10)}  {pct:5.1f}%  ⏱ {safe_str(w["reset_str"])}{safe_str(pace_tag)} | {FONT_MONO} trim=false color={col} tooltip="{tip}"'
                    )
                for pool in codex.get("additional_pools") or []:
                    p_name = safe_str(pool.get("name") or "Extra")
                    for w in pool.get("windows") or []:
                        w_lbl = window_label(w["window"])
                        pct = w["pct"]
                        col = quota_text_color(pct)
                        tip = safe_tooltip(
                            f"Codex {p_name} {w_lbl} · 剩余 {pct:.1f}% (已用 {max(0.0, 100.0 - pct):.1f}%) · 重置: {w['reset_str']}{_pace_tooltip_suffix(w)}"
                        )
                        pace_tag = _pace_inline_tag(w)
                        emit(
                            f'  {status_dot(pct)} {p_name} ({w_lbl})  {progress_bar(pct, 8)}  {pct:5.1f}%  ⏱ {safe_str(w["reset_str"])}{safe_str(pace_tag)} | {FONT_MONO_SM} trim=false color={col} tooltip="{tip}"'
                        )
                for w in codex.get("code_review_windows") or []:
                    w_lbl = window_label(w["window"])
                    pct = w["pct"]
                    col = quota_text_color(pct)
                    tip = safe_tooltip(
                        f"Codex Code Review {w_lbl} · 剩余 {pct:.1f}% (已用 {max(0.0, 100.0 - pct):.1f}%) · 重置: {w['reset_str']}{_pace_tooltip_suffix(w)}"
                    )
                    pace_tag = _pace_inline_tag(w)
                    emit(
                        f'  {status_dot(pct)} Review ({w_lbl})  {progress_bar(pct, 8)}  {pct:5.1f}%  ⏱ {safe_str(w["reset_str"])}{safe_str(pace_tag)} | {FONT_MONO_SM} trim=false color={col} tooltip="{tip}"'
                    )
            elif codex.get("status") == "api_key_only":
                emit(f"⚡ Codex CLI · API Key 模式 (无订阅配额) | {FONT_UI} color={COLOR_MUTED}")
            else:
                err = safe_str(redact_sensitive_text(str(codex.get("error", "未知错误")), cfg.home, max_len=80))
                emit(f"⚡ Codex CLI 读取失败: {err} | {FONT_UI} color={COLOR_WARN_ORANGE}")
        else:
            emit("---")
            display_auth = collapse_home_path(cfg.codex_auth_path, cfg.home)
            emit(f"⚡ Codex CLI · 未检测到 {safe_str(display_auth)} | {FONT_MONO_SM} color={COLOR_MUTED}")


def _is_usable_for_headline(data: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(data, dict):
        return False
    return data.get("state") not in ("error", "reauth_required")


def compute_headline_summary(
    ag: Optional[Dict[str, Any]],
    gemini_cli: Optional[Dict[str, Any]],
    codex: Optional[Dict[str, Any]],
) -> Tuple[List[str], Optional[float]]:
    quota_parts: List[str] = []
    min_headline: Optional[float] = None

    if _is_usable_for_headline(ag) and ag and ag.get("groups"):
        entries: List[Tuple[str, str, float]] = []
        icon_counts: Dict[str, int] = {}
        for g in ag["groups"]:
            icon, short = group_icon_and_short(g["name"])
            pct = pick_group_headline_pct(g)
            if pct is not None:
                entries.append((icon, short, pct))
                icon_counts[icon] = icon_counts.get(icon, 0) + 1
                min_headline = pct if min_headline is None else min(min_headline, pct)
        for icon, short, pct in entries:
            if icon_counts.get(icon, 0) > 1:
                tag = _short_pool_tag(short)
                quota_parts.append(f"{icon}{tag} {pct:.0f}%")
            else:
                quota_parts.append(f"{icon}{pct:.0f}%")
    elif _is_usable_for_headline(ag) and ag and ag.get("models"):
        pool_pcts: Dict[str, List[float]] = {}
        pool_order: List[str] = []
        for m in ag["models"]:
            if m.get("pct") is None:
                continue
            raw_pool = str(m.get("pool") or "").strip()
            if not raw_pool:
                low = f"{m.get('id') or ''} {m.get('label') or ''}".lower()
                if "claude" in low or "gpt" in low:
                    raw_pool = "Claude / GPT"
                elif "gemini" in low or "orchestrator" in low:
                    raw_pool = "Gemini"
                else:
                    raw_pool = str(m.get("label") or "Other")
            if raw_pool not in pool_pcts:
                pool_pcts[raw_pool] = []
                pool_order.append(raw_pool)
            pool_pcts[raw_pool].append(float(m["pct"]))
        entries_fb: List[Tuple[str, str, float]] = []
        icon_counts_fb: Dict[str, int] = {}
        for pname in pool_order:
            icon, short = group_icon_and_short(pname)
            p = min(pool_pcts[pname])
            entries_fb.append((icon, short, p))
            icon_counts_fb[icon] = icon_counts_fb.get(icon, 0) + 1
            min_headline = p if min_headline is None else min(min_headline, p)
        for icon, short, p in entries_fb:
            if icon_counts_fb.get(icon, 0) > 1:
                tag = _short_pool_tag(short)
                quota_parts.append(f"{icon}{tag} {p:.0f}%")
            else:
                quota_parts.append(f"{icon}{p:.0f}%")
    elif _is_usable_for_headline(gemini_cli) and gemini_cli and gemini_cli.get("buckets"):
        pcts = [float(b["pct"]) for b in gemini_cli["buckets"] if b.get("pct") is not None]
        if pcts:
            p = min(pcts)
            quota_parts.append(f"♊{p:.0f}%")
            min_headline = p if min_headline is None else min(min_headline, p)

    if _is_usable_for_headline(codex) and codex and codex.get("status") == "ok" and codex.get("windows"):
        c_pcts = [float(w["pct"]) for w in codex["windows"] if w.get("pct") is not None]
        if c_pcts:
            c_pct = min(c_pcts)
            quota_parts.append(f"⚡{c_pct:.0f}%")
            min_headline = c_pct if min_headline is None else min(min_headline, c_pct)

    return quota_parts, min_headline


def render_dashboard(
    cfg: Config,
    now_local: datetime,
    token_stats: Dict[str, Any],
    ag: Optional[Dict[str, Any]],
    gemini_cli: Optional[Dict[str, Any]],
    codex: Optional[Dict[str, Any]],
    warnings: Optional[List[str]] = None,
    muted_until: Optional[str] = None,
    fx_rate: Optional[FxRate] = None,
    emit: Callable[[str], None] = print,
) -> None:
    quota_parts, min_headline = compute_headline_summary(ag, gemini_cli, codex)
    active_fx = fx_rate if fx_rate is not None else FxRate(rate=DEFAULT_USD_TO_CNY, source="default")

    # --- Menu Bar Title Line (before ---) ---
    today_b = token_stats["today"]
    month_b = token_stats["month"]
    year_b = token_stats["year"]
    today_cost, _ = calculate_sources_cost(today_b, token_stats.get("today_sources"))
    month_cost, _ = calculate_sources_cost(month_b, token_stats.get("month_sources"))
    year_cost, _ = calculate_sources_cost(year_b, token_stats.get("year_sources"))
    today_cny = usd_to_cny(today_cost.total_usd, active_fx.rate)
    today_cost_str = _format_cost_pair(today_cost, active_fx)
    month_cost_str = _format_cost_pair(month_cost, active_fx)
    year_cost_str = _format_cost_pair(year_cost, active_fx)
    today_tok_short = format_tokens_short(today_b["total"])
    dot = status_dot(min_headline)
    quota_str = " ".join(quota_parts) if quota_parts else "--"
    title_text = f"{dot} {today_tok_short} · {format_cny(today_cny)} · {quota_str}"
    t_color = title_text_color(min_headline)
    title_tip = safe_tooltip(
        f"今日 Token: {today_b['total']:,} ({today_cost_str}) · 本月: {month_b['total']:,} ({month_cost_str}) · 本年: {year_b['total']:,} ({year_cost_str})"
    )
    emit(f'{safe_str(title_text)} | {FONT_MONO} color={t_color} tooltip="{title_tip}"')
    emit("---")

    entry_param = escape_swiftbar_param(cfg.plugin_entry_path)

    if cfg.enable_gemini_oauth and gemini_cli and gemini_cli.get("state") == "reauth_required":
        err = safe_str(redact_sensitive_text(str(gemini_cli.get("error") or "凭证已过期"), cfg.home, max_len=60))
        emit(
            f'🔑 Gemini CLI 需重新登录 ({err}) · 点击一键重新授权 | shell="{entry_param}" param1=--login-gemini terminal=true refresh=true {FONT_SUBHEADER} color={COLOR_CRITICAL_RED}'
        )
        emit("---")

    if warnings:
        for w in warnings:
            emit(f"⚠️ {safe_str(redact_sensitive_text(w, cfg.home, max_len=100))} | {FONT_UI} color={COLOR_WARN_ORANGE}")
        emit("---")

    # --- Card 0: Today Token Cost (USD + CNY) ---
    render_today_cost_section(today_b, token_stats.get("today_sources"), active_fx, emit=emit)

    # --- Card 1: Token Analytics (Today / This Month / This Year) ---
    emit(f"📊 Token 消耗统计 · 时间维度 | {FONT_HEADER} color={COLOR_ACCENT_PURPLE}")

    today_short = format_tokens_short(today_b["total"])
    today_tip = format_token_tooltip(f"今日 ({token_stats['today_key']})", today_b)
    emit(
        f'  📅 今日  Today  │ {today_short:>7}  · {today_b["requests"]:>6,} 次 | {FONT_MONO} trim=false color={COLOR_PRIMARY} tooltip="{today_tip}"'
    )
    render_token_period_submenu(
        f"📅 今日 ({token_stats['today_key']})",
        today_b,
        token_stats["today_sources"],
        emit=emit,
    )

    month_short = format_tokens_short(month_b["total"])
    month_days_cnt = len(token_stats["month_days"])
    month_tip = format_token_tooltip(
        f"本月 ({token_stats['month_prefix']})",
        month_b,
        extra=f"活跃 {month_days_cnt} 天 · {month_cost_str}",
    )
    emit(
        f'  📅 本月  Month  │ {month_short:>7}  · {month_b["requests"]:>6,} 次  {month_cost_str} | {FONT_MONO} trim=false color={COLOR_PRIMARY} tooltip="{month_tip}"'
    )
    render_token_period_submenu(
        f"📅 本月 ({token_stats['month_prefix']})",
        month_b,
        token_stats["month_sources"],
        emit=emit,
        active_days=month_days_cnt,
        daily_rows=token_stats["month_days"],
        fx_rate=active_fx,
        daily_sources=token_stats.get("month_day_sources"),
        show_cost=True,
    )

    year_short = format_tokens_short(year_b["total"])
    year_days_cnt = token_stats["year_active_days"]
    year_tip = format_token_tooltip(
        f"本年 ({token_stats['year_prefix']})",
        year_b,
        extra=f"活跃 {year_days_cnt} 天 · {year_cost_str}",
    )
    emit(
        f'  📅 本年  Year   │ {year_short:>7}  · {year_b["requests"]:>6,} 次  {year_cost_str} | {FONT_MONO} trim=false color={COLOR_PRIMARY} tooltip="{year_tip}"'
    )
    render_token_period_submenu(
        f"📅 本年 ({token_stats['year_prefix']})",
        year_b,
        token_stats["year_sources"],
        emit=emit,
        active_days=year_days_cnt,
        monthly_rows=token_stats["year_months"],
        fx_rate=active_fx,
        monthly_sources=token_stats.get("year_month_sources"),
        show_cost=True,
    )

    emit("---")

    # --- Cards 2-4: Real-time Quotas ---
    render_quota_section(cfg, ag, gemini_cli, codex, min_headline, emit=emit)

    # --- Footer & Quick Actions (privacy-safe tooltips, shell=/usr/bin/open) ---
    emit("---")
    local_time_str = now_local.strftime("%H:%M:%S")
    src_note = f" · {safe_str(ag['source'])}" if (cfg.debug_mode and ag and ag.get("source")) else ""
    emit(f"🕒 更新于 {local_time_str}{src_note} | {FONT_MONO_SM} color={COLOR_MUTED}")
    emit(f"🔄 立即刷新 | refresh=true {FONT_UI}")

    muted_dt = parse_iso_utc(muted_until) if muted_until else None
    now_cmp = (
        now_local.astimezone(muted_dt.tzinfo)
        if (muted_dt is not None and muted_dt.tzinfo is not None and now_local.tzinfo is not None)
        else now_local
    )
    if muted_dt is not None and now_cmp < muted_dt:
        until_local = muted_dt.astimezone().strftime("%H:%M")
        emit(
            f'🔕 已静音至 {until_local} · 点击取消静音 | shell="{entry_param}" param1=--unmute terminal=false refresh=true {FONT_UI} color={COLOR_WARN_ORANGE}'
        )
    else:
        emit(
            f'🔕 静音通知 1 小时 | shell="{entry_param}" param1=--mute param2=3600 terminal=false refresh=true {FONT_UI}'
        )

    stats_display = safe_tooltip(collapse_home_path(cfg.stats_path, cfg.home))
    stats_param = escape_swiftbar_param(cfg.stats_path)
    emit(
        f'📂 打开统计数据文件 | shell=/usr/bin/open param1=-t param2="{stats_param}" terminal=false {FONT_UI} tooltip="{stats_display}"'
    )
    emit(
        f'📁 在访达中显示数据文件 | shell=/usr/bin/open param1=-R param2="{stats_param}" terminal=false {FONT_UI} tooltip="{stats_display}"'
    )
    if os.path.isfile(cfg.ide_settings_path):
        ide_display = safe_tooltip(collapse_home_path(cfg.ide_settings_path, cfg.home))
        ide_param = escape_swiftbar_param(cfg.ide_settings_path)
        emit(
            f'⚙️ 打开 Antigravity IDE 设置 | shell=/usr/bin/open param1=-t param2="{ide_param}" terminal=false {FONT_UI} tooltip="{ide_display}"'
        )
    if cfg.debug_mode and os.path.isfile(cfg.log_path):
        log_display = safe_tooltip(collapse_home_path(cfg.log_path, cfg.home))
        log_param = escape_swiftbar_param(cfg.log_path)
        emit(
            f'📋 查看运行日志 | shell=/usr/bin/open param1=-t param2="{log_param}" terminal=false {FONT_UI} tooltip="{log_display}"'
        )


def render_fatal_fallback(
    err_summary: str,
    log_path: str,
    home: str,
    emit: Callable[[str], None] = print,
) -> None:
    """Guaranteed-valid SwiftBar menu output when an unexpected top-level error occurs."""
    safe_err = safe_str(redact_sensitive_text(err_summary, home=home, max_len=120))
    log_display = safe_tooltip(collapse_home_path(log_path, home))
    log_param = escape_swiftbar_param(log_path)
    emit(f"⚠️ AI Quota 异常 | {FONT_MONO} color={COLOR_CRITICAL_RED}")
    emit("---")
    emit(f"运行异常: {safe_err} | {FONT_UI} color={COLOR_CRITICAL_RED}")
    emit(f"🔄 立即刷新 | refresh=true {FONT_UI}")
    emit(
        f'📋 查看本地错误日志 | shell=/usr/bin/open param1=-t param2="{log_param}" terminal=false {FONT_UI} tooltip="{log_display}"'
    )
