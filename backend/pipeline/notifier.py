from __future__ import annotations

import html
import logging
from datetime import datetime, timezone
from typing import Any

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from config.settings import Settings

logger = logging.getLogger(__name__)


def is_cross_platform_resonance(opp: dict[str, Any]) -> bool:
    mention_count = int(opp.get("mention_count") or 1)
    platforms = set(opp.get("source_platforms") or [])
    return mention_count >= 3 and len(platforms) >= 2


TRACK_LABELS: dict[str, str] = {
    "early_bird": "🌱 早鸟新秀",
    "rising_wave": "🌊 起势微赛道",
    "oss_workflow": "⚡ 开源/工作流转网页",
}

OPPORTUNITY_KIND_LABELS: dict[str, str] = {
    "tool_product": "🛠️ 工具产品",
    "content_site": "📰 内容/目录站",
    "productized_service": "🤖 AI产品化服务",
    "digital_asset": "📦 数字资产",
    "acquire_or_arbitrage": "♻️ 收购改造/信息差",
}

EVIDENCE_TIER_LABELS: dict[str, str] = {
    "verified_web_revenue": "🟢 网页真收入核验",
    "self_reported_revenue": "🔵 社区/X自述收入",
    "app_store_revenue": "🟣 移动端畅销佐证",
    "verified_revenue": "🟢 真实收入披露",
    "traffic_or_traction": "🟡 流量热度佐证",
    "inferred_hypothesis": "🟠 纯推测假设",
}

FREE_CEILING_LABELS: dict[str, str] = {
    "no_good_free": "✅ 无像样免费竞品",
    "free_has_clear_gap": "⚠️ 免费版有明显硬伤",
    "free_core_paid_layer": "🟡 免费核心+付费层成立",
    "free_good_enough_kill": "🛑 已有免费够用竞品",
}


def _format_search_volume_brief(enrichment: dict[str, Any]) -> str:
    if enrichment.get("enrichment_status") == "failed":
        err = str(enrichment.get("enrichment_error") or "外部核验异常")[:80]
        return f"⚠️ 外部核验失败（已保守封顶 ≤69分 · {err}）"
    sv = enrichment.get("search_volume") if isinstance(enrichment.get("search_volume"), dict) else None
    if not sv:
        return ""
    if sv.get("provider") == "dataforseo_error":
        reason = "余额不足" if sv.get("error_reason") == "insufficient_balance" else "接口异常"
        return f"⚠️ DataForSEO {reason}（已 fail-closed 封顶冷启动 ≤18）"
    if sv.get("provider") != "dataforseo":
        return ""
    if not sv.get("any_volume_found"):
        return "⚠️ DataForSEO 核心词月量 null/0（已封顶冷启动 ≤18）"
    top_items = [
        f"{it.get('keyword')}({int(it['search_volume']):,}/月"
        + (f", CPC ${float(it['cpc']):.2f})" if isinstance(it.get("cpc"), (int, float)) else ")")
        for it in (sv.get("items") or [])[:3]
        if isinstance(it, dict) and isinstance(it.get("search_volume"), int) and it["search_volume"] > 0
    ]
    return "📈 真实月搜：" + " · ".join(top_items) if top_items else ""

QUADRANT_LABELS: dict[str, str] = {
    "priority": "🎯 双高必做",
    "market_only": "📈 市场好·适配弱",
    "niche_fit": "🧩 贴合我·偏小众",
    "skip": "⏸️ 双低观望",
}


def _format_fit_summary(opp: dict[str, Any]) -> str:
    fit_score = opp.get("personal_fit_score")
    if fit_score is None:
        return ""
    quadrant = str(opp.get("quadrant") or "")
    q_label = QUADRANT_LABELS.get(quadrant, "")
    suffix = f" · {q_label}" if q_label else ""
    return f"个人适配 {int(fit_score)}/100{suffix}"


def _format_score_breakdown(scores: dict[str, Any]) -> str:
    if "revenue_proof" in scores or "launch_speed_cost" in scores:
        return (
            f"谁在赚 {scores.get('revenue_proof', 0)}/30 · "
            f"启动速度 {scores.get('launch_speed_cost', 0)}/25 · "
            f"可复制性 {scores.get('replicability', 0)}/20 · "
            f"天花板 {scores.get('ceiling_sustainability', 0)}/15 · "
            f"画像匹配 {scores.get('founder_alignment', 0)}/10"
        )
    if "cold_start_clarity" in scores or "monetization_margin" in scores:
        return (
            f"冷启动 {scores.get('cold_start_clarity', 0)}/35 · "
            f"付费毛利 {scores.get('monetization_margin', 0)}/30 · "
            f"进场窗口 {scores.get('entry_window', 0)}/20 · "
            f"轻运维可验收 {scores.get('lightweight_verifiability', 0)}/15"
        )
    if "mvp_feasibility" in scores or "retention_compounding" in scores:
        return (
            f"付费 {scores.get('willingness_to_pay', 0)}/30 · "
            f"MVP可行性 {scores.get('mvp_feasibility', 0)}/25 · "
            f"竞品缝隙 {scores.get('competition_gap', 0)}/20 · "
            f"分发获客 {scores.get('acquisition_clarity', 0)}/15 · "
            f"留存复利 {scores.get('retention_compounding', 0)}/10"
        )
    return (
        f"付费 {scores.get('willingness_to_pay', 0)}/30 · "
        f"AI杠杆 {scores.get('ai_leverage', 0)}/25 · "
        f"验证速度 {scores.get('validation_speed', 0)}/20 · "
        f"竞争差 {scores.get('competition_gap', 0)}/15 · "
        f"获客 {scores.get('acquisition_clarity', 0)}/10"
    )


def _format_stats_summary(run_stats: dict[str, Any]) -> str:
    batch_merged = int(run_stats.get("batch_merged") or 0)
    batch_part = f" · 同批合并 {batch_merged} 条" if batch_merged > 0 else ""
    return (
        f"采集 {run_stats.get('collected', 0)} 条 · 新增 {run_stats.get('inserted', 0)} 条 · "
        f"初筛通过 {run_stats.get('triage_passed', 0)} 条 · 归并 {run_stats.get('merged', 0)} 条"
        f"{batch_part} · 新入库机会 {run_stats.get('scored', 0)} 条"
    )


def render_markdown_digest(
    opportunities: list[dict[str, Any]],
    run_stats: dict[str, Any] | None = None,
    *,
    practice_opportunities: list[dict[str, Any]] | None = None,
) -> str:
    """渲染终端/日志可读的 Markdown 日报（v2.4 双档：赚钱档 ≥70 + 练手档 50–69 Top 3）。"""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    practice_list = list(practice_opportunities or [])
    lines = [f"# 📡 Opportunity Radar 每日双档机会 ({today})", ""]

    if run_stats:
        lines.append(f"> {_format_stats_summary(run_stats)}")
        lines.append("")

    if not opportunities and not practice_list:
        lines.append("今日暂无达到推送阈值的新增或共振升级机会。")
        return "\n".join(lines)

    if opportunities:
        lines.append(f"## 💰 赚钱档精选（≥70 分 · 共 {len(opportunities)} 条）")
        lines.append("")
    else:
        lines.append("## 💰 赚钱档精选：本轮暂无 ≥70 分且通过硬门的机会（已自动呈报下方练手档）")
        lines.append("")

    combined_sections: list[tuple[str, list[dict[str, Any]]]] = [("money", opportunities)]
    if practice_list:
        combined_sections.append(("practice", practice_list))

    for section_kind, section_items in combined_sections:
        if section_kind == "practice":
            lines.extend(["", f"## 🛠️ 练手档候选（50–69 分 Top {len(section_items)} · 附一周上线/付费墙/零现金核查）", ""])
        for idx, opp in enumerate(section_items, start=1):
            resonance_tag = " 🔥 跨平台共振" if is_cross_platform_resonance(opp) else ""
            explore_tag = " 🧭 探索位" if opp.get("is_exploration") else ""
            tier_tag = " [🛠️练手档]" if section_kind == "practice" or opp.get("push_tier") == "practice" else ""
            track_label = TRACK_LABELS.get(str(opp.get("opportunity_track") or ""), "")
            track_prefix = f"[{track_label}] " if track_label else ""
            platforms = ", ".join(opp.get("source_platforms") or [])
            scores = opp.get("scores") or {}
            tags = " ".join(f"`#{t}`" for t in (opp.get("tags") or []))
            evidence_urls = opp.get("evidence_urls") or []
            first_url = evidence_urls[0].get("url", "") if evidence_urls else ""
            fit_summary = _format_fit_summary(opp)
            fit_reason = str(opp.get("personal_fit_reason") or "").strip()
            rerank_reason = str(opp.get("rerank_reason") or "").strip()
            card_v2 = opp.get("card_v2_json") if isinstance(opp.get("card_v2_json"), dict) else None
            enrichment = opp.get("enrichment_json") if isinstance(opp.get("enrichment_json"), dict) else {}
            rev_proof = enrichment.get("revenue_proof") if isinstance(enrichment.get("revenue_proof"), dict) else {}
            rev_proof_summary = str(rev_proof.get("summary") or "").strip()
            sv_brief = _format_search_volume_brief(enrichment)

            if card_v2:
                kind_key = str(opp.get("opportunity_kind") or "tool_product")
                kind_label = OPPORTUNITY_KIND_LABELS.get(kind_key, "🛠️ 工具产品")
                money_play = card_v2.get("money_play") if isinstance(card_v2.get("money_play"), dict) else None
                is_money = kind_key != "tool_product" and bool(money_play and money_play.get("how_money_flows"))
                pr = card_v2.get("practice_readiness") if isinstance(card_v2.get("practice_readiness"), dict) else None
                ev_tier = EVIDENCE_TIER_LABELS.get(
                    str(card_v2.get("evidence_tier") or ""), "🟠 纯推测假设"
                )
                ev_note = str(card_v2.get("evidence_tier_note") or "").strip()
                free_verdict = FREE_CEILING_LABELS.get(
                    str(card_v2.get("free_ceiling_verdict") or ""), ""
                )
                cheapest_free = str(card_v2.get("cheapest_free_alternative") or "").strip()
                ws = card_v2.get("workflow_steps") or {}
                csp = card_v2.get("cold_start_pack") or {}
                kws = ", ".join(str(k) for k in (csp.get("search_keywords") or [])[:5])
                bms = "；".join(
                    f"{b.get('name', '')} ({b.get('pricing_or_traction', '待验证')})"
                    for b in (card_v2.get("benchmarks") or [])[:3]
                    if isinstance(b, dict)
                )
                billing_tag = (
                    "🪙 AI点数包按次扣费"
                    if card_v2.get("cost_billing_tier") == "medium_high_ai_credits"
                    else "⚡ 免费体验 + $5-$19点数包/买断"
                )
                lines.extend(
                    [
                        f"### {idx}.{tier_tag} [{kind_label}] {track_prefix}[{opp.get('total_score', 0)}分] {opp.get('title', '')}{resonance_tag}{explore_tag}",
                        f"- **类型**：{opp.get('category', '')} | **证据等级**：{ev_tier}" + (f"（{ev_note}）" if ev_note else "") + f" | **来源**：{platforms}",
                        f"- **💰 竞品收入/付费核验**：{rev_proof_summary}" if rev_proof_summary else None,
                        f"- **🔍 搜索量核验**：{sv_brief}" if sv_brief else None,
                        f"- **评分拆解**：{_format_score_breakdown(scores)}",
                        f"- **个人适配**：{fit_summary}" + (f"（{fit_reason}）" if fit_reason else "") if fit_summary else None,
                        f"- **入选理由**：{rerank_reason}" if rerank_reason else None,
                        f"- **一句话人话定位**：{card_v2.get('positioning_contrast', '')}",
                        *(
                            [
                                f"- **一周上线/付费墙/零现金核查**：MVP={pr.get('one_week_mvp', '')} ｜ 付费墙={pr.get('paywall_design', '')} ｜ 获客={pr.get('zero_cash_channel', '')}"
                            ]
                            if section_kind == "practice" and pr and (pr.get("one_week_mvp") or pr.get("paywall_design"))
                            else []
                        ),
                        *(
                            [
                                f"- **钱怎么来**：{money_play.get('how_money_flows', '')}",
                                f"- **谁已经在赚**：{money_play.get('who_is_earning', '')}",
                                f"- **第一周动作**：{money_play.get('first_week_action', '')}",
                                f"- **收入天花板**：{money_play.get('revenue_ceiling', '')}",
                                f"- **最大风险**：{money_play.get('biggest_risk', '') or card_v2.get('honest_red_flag', '')}",
                            ]
                            if is_money and money_play
                            else [
                                f"- **网页 3 步画面**：输入={ws.get('input', '')} → 甜头={ws.get('free_hook', '')} → 收钱={ws.get('paid_trigger', '')}（{billing_tag}）",
                                f"- **免费竞品天花板**：{free_verdict} · {cheapest_free}" if cheapest_free else None,
                                f"- **对标与切口**：{bms or '待验证'} ｜ {card_v2.get('entry_angle_detail', '')}",
                                f"- **首站英文搜索词**：{kws or '待补充'}" + (f" | Chrome钩子：{csp.get('chrome_hook')}" if csp.get("chrome_hook") else ""),
                                f"- **诚实泼冷水**：算力 {card_v2.get('unit_cost_estimate', '未估算')} · {card_v2.get('honest_red_flag', '')}",
                            ]
                        ),
                        f"- **标签**：{tags}" if tags else "",
                        f"- **溯源链接**：{first_url}" if first_url else "",
                        "",
                    ]
                )
            else:
                lines.extend(
                    [
                        f"### {idx}.{tier_tag} [{opp.get('total_score', 0)}分] {opp.get('title', '')}{resonance_tag}{explore_tag}",
                        f"- **类型**：{opp.get('category', '')} | **来源**：{platforms}（提及 {opp.get('mention_count', 1)} 次）",
                        f"- **评分拆解**：{_format_score_breakdown(scores)}",
                        f"- **个人适配**：{fit_summary}" + (f"（{fit_reason}）" if fit_reason else "") if fit_summary else None,
                        f"- **入选理由**：{rerank_reason}" if rerank_reason else None,
                        f"- **目标人群**：{opp.get('target_audience', '')}",
                        f"- **核心痛点**：{opp.get('pain_point_summary', '')}",
                        f"- **变现模式**：{opp.get('monetization_model', '')}",
                        f"- **7 天 MVP 验证**：{opp.get('mvp_action', '')}",
                        f"- **冷启动渠道**：{opp.get('acquisition_channel', '')}",
                        f"- **主要风险**：{opp.get('risks_and_traps', '')}",
                        f"- **标签**：{tags}" if tags else "",
                        f"- **溯源链接**：{first_url}" if first_url else "",
                        "",
                    ]
                )
    return "\n".join(line for line in lines if line is not None)


def build_feishu_card(opportunities: list[dict[str, Any]], run_stats: dict[str, Any] | None = None) -> dict[str, Any]:
    """构建飞书群机器人 Interactive Card 负载。"""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    elements: list[dict[str, Any]] = []

    if run_stats:
        elements.append(
            {
                "tag": "note",
                "elements": [
                    {
                        "tag": "plain_text",
                        "content": f"漏斗统计：{_format_stats_summary(run_stats)}",
                    }
                ],
            }
        )

    for idx, opp in enumerate(opportunities, start=1):
        resonance_badge = " 🔥 跨平台共振" if is_cross_platform_resonance(opp) else ""
        platforms = ", ".join(opp.get("source_platforms") or [])
        scores = opp.get("scores") or {}
        evidence_urls = opp.get("evidence_urls") or []
        links_md = " | ".join(
            f"[{e.get('platform', 'link')}]({e.get('url')})"
            for e in evidence_urls[:3]
            if e.get("url")
        )

        fit_summary = _format_fit_summary(opp)
        fit_reason = str(opp.get("personal_fit_reason") or "").strip()
        fit_line = f"**适配**：{fit_summary}" + (f"（{fit_reason}）\n" if fit_reason else "\n") if fit_summary else ""
        track_label = TRACK_LABELS.get(str(opp.get("opportunity_track") or ""), "")
        track_prefix = f"{track_label} · " if track_label else ""
        card_v2 = opp.get("card_v2_json") if isinstance(opp.get("card_v2_json"), dict) else None
        enrichment = opp.get("enrichment_json") if isinstance(opp.get("enrichment_json"), dict) else {}
        rev_proof = enrichment.get("revenue_proof") if isinstance(enrichment.get("revenue_proof"), dict) else {}
        rev_proof_summary = str(rev_proof.get("summary") or "").strip()
        rev_line = f"**💰 收入核验**：{rev_proof_summary}\n" if rev_proof_summary else ""

        if card_v2:
            ev_tier = EVIDENCE_TIER_LABELS.get(str(card_v2.get("evidence_tier") or ""), "🟠 纯推测假设")
            free_verdict = FREE_CEILING_LABELS.get(str(card_v2.get("free_ceiling_verdict") or ""), "")
            ws = card_v2.get("workflow_steps") or {}
            csp = card_v2.get("cold_start_pack") or {}
            kws = ", ".join(str(k) for k in (csp.get("search_keywords") or [])[:4])
            md = (
                f"**{idx}. [{opp.get('total_score', 0)}分] {track_prefix}{opp.get('title', '')}{resonance_badge}**\n"
                f"类别：`{opp.get('category', '')}` · {ev_tier} · {free_verdict}\n"
                f"{rev_line}"
                f"评分：{_format_score_breakdown(scores)}\n"
                f"{fit_line}"
                f"**定位**：{card_v2.get('positioning_contrast', '')}\n"
                f"**3步画面**：{ws.get('input', '')} → {ws.get('free_hook', '')} → {ws.get('paid_trigger', '')}\n"
                f"**免费天花板**：{card_v2.get('cheapest_free_alternative', '待核查')}\n"
                f"**英文搜索词**：{kws or '待补充'} ｜ **切口**：{card_v2.get('entry_angle_detail', '')}\n"
                f"**泼冷水**：算力 {card_v2.get('unit_cost_estimate', '未估算')} · {card_v2.get('honest_red_flag', '')}"
            )
        else:
            md = (
                f"**{idx}. [{opp.get('total_score', 0)}分] {opp.get('title', '')}{resonance_badge}**\n"
                f"类别：`{opp.get('category', '')}` · 来源：{platforms}（提及 {opp.get('mention_count', 1)} 次）\n"
                f"评分：{_format_score_breakdown(scores)}\n"
                f"{fit_line}"
                f"**人群**：{opp.get('target_audience', '')}\n"
                f"**痛点**：{opp.get('pain_point_summary', '')}\n"
                f"**变现**：{opp.get('monetization_model', '')}\n"
                f"**7天验证**：{opp.get('mvp_action', '')}\n"
                f"**获客**：{opp.get('acquisition_channel', '')}\n"
                f"**风险**：{opp.get('risks_and_traps', '')}"
            )
        if links_md:
            md += f"\n**溯源**：{links_md}"

        elements.append({"tag": "markdown", "content": md})
        if idx < len(opportunities):
            elements.append({"tag": "hr"})

    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "title": {
                    "tag": "plain_text",
                    "content": f"📡 Opportunity Radar 每日高分机会 ({today}) · Top {len(opportunities)}",
                },
                "template": "blue",
            },
            "elements": elements,
        },
    }


def _telegram_status_badges(opp: dict[str, Any]) -> str:
    badges: list[str] = []
    if is_cross_platform_resonance(opp):
        badges.append("🔥 <b>跨平台共振</b>")
    if opp.get("is_exploration"):
        badges.append("🧭 <b>探索位</b>")
    feedback = opp.get("user_feedback")
    if feedback == "starred":
        badges.append("⭐ <b>已收藏</b>")
    elif feedback == "dismissed":
        badges.append("👎 <b>已毙掉</b>")
    if opp.get("workflow_stage") == "researching":
        badges.append("🔍 <b>待深挖</b>")
    dive_status = opp.get("deep_dive_status")
    if dive_status in ("queued", "running"):
        badges.append("⏳ <b>深挖中</b>")
    elif dive_status == "done":
        badges.append("📄 <b>已出研报</b>")
    return (" " + " ".join(badges)) if badges else ""


def build_telegram_summary_message(
    opportunities: list[dict[str, Any]],
    run_stats: dict[str, Any] | None = None,
    *,
    practice_opportunities: list[dict[str, Any]] | None = None,
) -> str:
    """构建 Telegram 每日漏斗总览与双档目录消息（赚钱档 ≥70 + 练手档 50–69）。"""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    e = html.escape
    practice_list = list(practice_opportunities or [])
    lines = [f"<b>📡 Opportunity Radar 每日雷达简报 · 双档 ({e(today)})</b>"]

    if run_stats:
        lines.append(f"<i>{_format_stats_summary(run_stats)}</i>")

    if opportunities:
        lines.append(f"\n<b>💰 赚钱档精选（≥70分 · {len(opportunities)} 条）</b>：")
        for idx, opp in enumerate(opportunities, start=1):
            resonance = " 🔥" if is_cross_platform_resonance(opp) else ""
            fit_score = opp.get("personal_fit_score")
            fit_tag = f" / 适配{int(fit_score)}" if fit_score is not None else ""
            lines.append(
                f"{idx}. <b>[{opp.get('total_score', 0)}分{fit_tag}]</b> {e(str(opp.get('title', '')))}{resonance}"
            )
    else:
        lines.append("\n<b>💰 赚钱档</b>：本轮暂无 ≥70 分且通过硬门的候选，已自动呈现下方练手档。")

    if practice_list:
        lines.append(f"\n<b>🛠️ 练手档候选（50–69分 Top {len(practice_list)} · 1周可上线/零现金可测）</b>：")
        for idx, opp in enumerate(practice_list, start=1):
            fit_score = opp.get("personal_fit_score")
            fit_tag = f" / 适配{int(fit_score)}" if fit_score is not None else ""
            lines.append(
                f"P{idx}. <b>[{opp.get('total_score', 0)}分{fit_tag}]</b> {e(str(opp.get('title', '')))}"
            )

    lines.append("\n<i>请点击下方独立卡片按钮进行反馈 · 常用指令：/blacklist · /ban · /help</i>")
    return "\n".join(lines)


def build_telegram_opportunity_card(opp: dict[str, Any], index: int | None = None) -> str:
    """构建单条机会的 Telegram 独立 HTML 交互卡片。"""
    e = html.escape
    prefix = f"{index}. " if index is not None else ""
    badges = _telegram_status_badges(opp)
    platforms = e(", ".join(opp.get("source_platforms") or []))
    scores = opp.get("scores") or {}
    evidence_urls = opp.get("evidence_urls") or []
    links = " ".join(
        f'<a href="{e(str(item.get("url", "")), quote=True)}">[{e(str(item.get("platform", "src")))}]</a>'
        for item in evidence_urls[:3]
        if item.get("url")
    )

    lines = [
        f"<b>{prefix}[{opp.get('total_score', 0)}分] {e(str(opp.get('title', '')))}</b>{badges}",
        f"• 分类：{e(str(opp.get('category', '')))} | 来源：{platforms} (×{opp.get('mention_count', 1)})",
        f"• 拆解：{e(_format_score_breakdown(scores))}",
    ]
    kind_key = str(opp.get("opportunity_kind") or "tool_product")
    kind_label = OPPORTUNITY_KIND_LABELS.get(kind_key, "🛠️ 工具产品")
    track_label = TRACK_LABELS.get(str(opp.get("opportunity_track") or ""), "")
    card_v2 = opp.get("card_v2_json") if isinstance(opp.get("card_v2_json"), dict) else None
    ev_label = (
        EVIDENCE_TIER_LABELS.get(str(card_v2.get("evidence_tier") or ""), "")
        if card_v2
        else ""
    )
    meta_line_parts = [e(kind_label)]
    if track_label:
        meta_line_parts.append(e(track_label))
    if ev_label:
        meta_line_parts.append(e(ev_label))
    lines.insert(1, "• 形态：" + " | ".join(meta_line_parts))
    fit_summary = _format_fit_summary(opp)
    if fit_summary:
        fit_reason = str(opp.get("personal_fit_reason") or "").strip()
        fit_extra = f"（{e(fit_reason)}）" if fit_reason else ""
        lines.append(f"• 适配：{e(fit_summary)}{fit_extra}")
    rerank_reason = str(opp.get("rerank_reason") or "").strip()
    if rerank_reason:
        lines.append(f"• 入选：{e(rerank_reason)}")
    enrichment = opp.get("enrichment_json") if isinstance(opp.get("enrichment_json"), dict) else {}
    rev_proof = enrichment.get("revenue_proof") if isinstance(enrichment.get("revenue_proof"), dict) else {}
    rev_proof_summary = str(rev_proof.get("summary") or "").strip()
    if rev_proof_summary:
        lines.append(f"• <b>💰 收入核验</b>：{e(rev_proof_summary)}")
    sv_brief = _format_search_volume_brief(enrichment)
    if sv_brief:
        lines.append(f"• <b>🔍 搜索量核验</b>：{e(sv_brief)}")
    if opp.get("push_tier") == "practice" and card_v2:
        pr = card_v2.get("practice_readiness") if isinstance(card_v2.get("practice_readiness"), dict) else None
        if pr and (pr.get("one_week_mvp") or pr.get("paywall_design")):
            lines.append(
                f"• <b>🛠️ 练手三核查</b>：MVP={e(str(pr.get('one_week_mvp', '')))} ｜ 付费墙={e(str(pr.get('paywall_design', '')))} ｜ 获客={e(str(pr.get('zero_cash_channel', '')))}"
            )

    if card_v2:
        money_play = card_v2.get("money_play") if isinstance(card_v2.get("money_play"), dict) else None
        is_money = kind_key != "tool_product" and bool(money_play and money_play.get("how_money_flows"))
        if is_money and money_play:
            lines.extend(
                [
                    f"• <b>定位</b>：{e(str(card_v2.get('positioning_contrast', '')))}",
                    f"• <b>钱怎么来</b>：{e(str(money_play.get('how_money_flows', '')))}",
                    f"• <b>谁已经在赚</b>：{e(str(money_play.get('who_is_earning', '')))}",
                    f"• <b>第一周动作</b>：{e(str(money_play.get('first_week_action', '')))}",
                    f"• <b>收入天花板</b>：{e(str(money_play.get('revenue_ceiling', '')))}",
                    f"• <b>最大风险</b>：{e(str(money_play.get('biggest_risk', '') or card_v2.get('honest_red_flag', '')))}",
                ]
            )
        else:
            ws = card_v2.get("workflow_steps") or {}
            csp = card_v2.get("cold_start_pack") or {}
            kws = ", ".join(str(k) for k in (csp.get("search_keywords") or [])[:4])
            free_verdict = FREE_CEILING_LABELS.get(str(card_v2.get("free_ceiling_verdict") or ""), "")
            cheapest_free = str(card_v2.get("cheapest_free_alternative") or "").strip()
            lines.extend(
                [
                    f"• <b>定位</b>：{e(str(card_v2.get('positioning_contrast', '')))}",
                    f"• <b>3步画面</b>：{e(str(ws.get('input', '')))} → {e(str(ws.get('free_hook', '')))} → {e(str(ws.get('paid_trigger', '')))}",
                    f"• <b>免费天花板</b>：{e(free_verdict)} {e(cheapest_free)}".strip(),
                    f"• <b>切口</b>：{e(str(card_v2.get('entry_angle_detail', '')))}",
                    f"• <b>英文首词</b>：{e(kws or '待补充')}",
                    f"• <b>泼冷水</b>：{e(str(card_v2.get('unit_cost_estimate', '')))} | {e(str(card_v2.get('honest_red_flag', '')))}",
                ]
            )
    else:
        lines.extend(
            [
                f"• 人群：{e(str(opp.get('target_audience', '')))}",
                f"• 痛点：{e(str(opp.get('pain_point_summary', '')))}",
                f"• 变现：{e(str(opp.get('monetization_model', '')))}",
                f"• MVP行动：{e(str(opp.get('mvp_action', '')))}",
                f"• 获客：{e(str(opp.get('acquisition_channel', '')))}",
                f"• 风险：{e(str(opp.get('risks_and_traps', '')))}",
            ]
        )
    if links:
        lines.append(f"• 溯源：{links}")

    card = "\n".join(lines)
    if len(card) > 4000:
        card = card[:3980] + "\n\n<i>...(内容过长已截断)</i>"
    return card


TELEGRAM_QUICK_REASON_MAP: dict[str, tuple[str, str]] = {
    "s0": ("starred", "搜索词清晰好拿量"),
    "s1": ("starred", "点数收钱冲动强"),
    "s2": ("starred", "切口秒懂想开干"),
    "d0": ("dismissed", "已有免费够用竞品"),
    "d1": ("dismissed", "数据偏虚/纯推测"),
    "d2": ("dismissed", "重售后脏活/难冷启动"),
}


def build_telegram_inline_keyboard(
    opp: dict[str, Any], *, show_reason_row: str | None = None
) -> dict[str, Any]:
    """构建 Telegram Inline Keyboard 按钮（所有 callback_data 严格 <= 64 字节）。"""
    opp_id = str(opp.get("id") or "")
    feedback = opp.get("user_feedback")
    stage = opp.get("workflow_stage")

    star_label = "⭐ 已收藏" if feedback == "starred" else "⭐ 收藏"
    drop_label = "👎 已毙掉" if feedback == "dismissed" else "👎 毙掉"
    dive_status = opp.get("deep_dive_status")
    if dive_status in ("queued", "running"):
        dive_label = "⏳ 深挖中..."
    elif dive_status == "done":
        dive_label = "📄 重新深挖"
    elif stage == "researching":
        dive_label = "🔍 一键深挖"
    else:
        dive_label = "🔍 一键深挖"

    rows: list[list[dict[str, str]]] = [
        [
            {"text": star_label, "callback_data": f"fb:star:{opp_id}"},
            {"text": drop_label, "callback_data": f"fb:drop:{opp_id}"},
        ],
        [
            {"text": dive_label, "callback_data": f"wf:dive:{opp_id}"},
            {"text": "🚫 拉黑此类", "callback_data": f"bl:ask:{opp_id}"},
        ],
    ]

    if show_reason_row == "star":
        rows.append(
            [
                {"text": "🔎 搜索词清晰", "callback_data": f"rs:s0:{opp_id}"},
                {"text": "🪙 点数收钱强", "callback_data": f"rs:s1:{opp_id}"},
                {"text": "⚡ 切口秒懂", "callback_data": f"rs:s2:{opp_id}"},
            ]
        )
    elif show_reason_row == "drop":
        rows.append(
            [
                {"text": "🛑 免费竞品够用", "callback_data": f"rs:d0:{opp_id}"},
                {"text": "🟠 数据虚/纯推测", "callback_data": f"rs:d1:{opp_id}"},
                {"text": "🧱 脏活/难冷启动", "callback_data": f"rs:d2:{opp_id}"},
            ]
        )

    return {"inline_keyboard": rows}


def build_telegram_deep_dive_summary(
    opp: dict[str, Any],
    report: dict[str, Any],
    web_public_url: str = "",
) -> str:
    """构建 Deep Dive 研报完成后的 Telegram 精炼摘要卡片。"""
    e = html.escape
    opp_id = str(opp.get("id") or report.get("opportunity_id") or "")
    title = str(opp.get("title") or "未知机会")
    verdict = str(report.get("verdict") or "谨慎试水")
    version = int(report.get("version") or 1)
    summary = str(report.get("executive_summary") or "")
    competitors = report.get("competitors_json") or []
    citations = report.get("citations_json") or []
    cost = float(report.get("estimated_cost_usd") or 0.0)

    verdict_icon = (
        "🟢" if verdict == "强烈建议验证" else "🔴" if verdict == "建议放弃" else "🟡"
    )
    lines = [
        f"<b>📄 Deep Dive 深度研报已就绪 (v{version})</b>",
        f"<b>机会：</b>{e(title)}",
        f"<b>立项建议：</b>{verdict_icon} <b>{e(verdict)}</b>",
        f"<b>核心结论：</b>{e(summary)}",
        f"<b>竞品扫描：</b>{len(competitors)} 个竞品 · {len(citations)} 条联网引用 · 估算费用 ${cost:.2f}",
    ]
    base_url = web_public_url.strip().rstrip("/")
    if base_url and opp_id:
        detail_url = f"{base_url}/opportunities/{opp_id}"
        lines.append(f'👉 <a href="{e(detail_url, quote=True)}">在 Web 工作台查看完整 MVP 蓝图与冷启动文案</a>')
    else:
        lines.append("<i>可在 Web 工作台机会详情页查看完整竞品矩阵、7 天 MVP 蓝图与一键复制冷启动文案。</i>")

    msg = "\n".join(lines)
    if len(msg) > 4000:
        msg = msg[:3980] + "\n\n<i>...(内容过长已截断)</i>"
    return msg


def build_telegram_message(
    opportunities: list[dict[str, Any]], run_stats: dict[str, Any] | None = None
) -> str:
    """向后兼容：构建合并版 Telegram HTML 日报文本。"""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    e = html.escape
    parts = [f"<b>📡 Opportunity Radar 每日高分机会 ({e(today)})</b>"]

    if run_stats:
        parts.append(f"<i>{_format_stats_summary(run_stats)}</i>")

    for idx, opp in enumerate(opportunities, start=1):
        parts.append("\n" + build_telegram_opportunity_card(opp, index=idx))

    message = "\n".join(parts)
    if len(message) > 4000:
        message = message[:3980] + "\n\n<i>...(内容过长已截断)</i>"
    return message


class Notifier:
    """飞书 / Telegram 推送器。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.last_telegram_message_ids: dict[str, int] = {}

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type((httpx.HTTPError, httpx.TimeoutException)),
        reraise=True,
    )
    async def _post_json(self, url: str, payload: dict[str, Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            try:
                data = resp.json()
                return data if isinstance(data, dict) else {}
            except ValueError:
                return {}

    async def send_daily_digest(
        self,
        opportunities: list[dict[str, Any]],
        run_stats: dict[str, Any] | None = None,
        dry_run: bool = False,
        *,
        practice_opportunities: list[dict[str, Any]] | None = None,
    ) -> list[str]:
        """推送每日双档机会卡片（赚钱档 + 练手档），返回成功推送的渠道列表。"""
        self.last_telegram_message_ids = {}
        practice_list = list(practice_opportunities or [])
        all_to_send = [*opportunities, *practice_list]
        if not all_to_send:
            logger.info("今日无满足推送条件的高分或练手档机会，跳过推送。")
            return []

        if dry_run:
            logger.info("Dry-run 模式：跳过外部渠道推送，直接输出 Markdown 日报。")
            print(
                "\n"
                + render_markdown_digest(
                    opportunities, run_stats, practice_opportunities=practice_list
                )
            )
            return ["console"]

        sent_channels: list[str] = []

        if self.settings.has_feishu:
            card = build_feishu_card(all_to_send, run_stats)
            await self._post_json(self.settings.feishu_webhook_url, card)
            sent_channels.append("feishu")
            logger.info(
                "已推送 %d 条机会（赚钱档 %d + 练手档 %d）至飞书群机器人。",
                len(all_to_send),
                len(opportunities),
                len(practice_list),
            )

        if self.settings.has_telegram:
            tg_url = f"https://api.telegram.org/bot{self.settings.telegram_bot_token}/sendMessage"
            summary_payload = {
                "chat_id": self.settings.telegram_chat_id,
                "text": build_telegram_summary_message(
                    opportunities, run_stats, practice_opportunities=practice_list
                ),
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            }
            await self._post_json(tg_url, summary_payload)

            for idx, opp in enumerate(all_to_send, start=1):
                card_payload = {
                    "chat_id": self.settings.telegram_chat_id,
                    "text": build_telegram_opportunity_card(opp, index=idx),
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                    "reply_markup": build_telegram_inline_keyboard(opp),
                }
                resp_data = await self._post_json(tg_url, card_payload)
                msg_id = (resp_data.get("result") or {}).get("message_id")
                opp_id = opp.get("id")
                if opp_id and msg_id is not None:
                    self.last_telegram_message_ids[str(opp_id)] = int(msg_id)

            sent_channels.append("telegram")
            logger.info(
                "已推送 1 条双档总览 + %d 条独立交互卡片（赚钱档 %d + 练手档 %d）至 Telegram。",
                len(all_to_send),
                len(opportunities),
                len(practice_list),
            )

        if not sent_channels:
            logger.warning("未配置飞书或 Telegram 推送参数，改为输出到控制台。")
            print(
                "\n"
                + render_markdown_digest(
                    opportunities, run_stats, practice_opportunities=practice_list
                )
            )
            sent_channels.append("console")

        return sent_channels

    async def send_single_opportunity_card(
        self, opp: dict[str, Any]
    ) -> int | None:
        """推送单条机会交互卡片到私域 Telegram（用于外部 Agent / 手动录入可选提醒）。"""
        if not self.settings.has_telegram:
            return None
        tg_url = f"https://api.telegram.org/bot{self.settings.telegram_bot_token}/sendMessage"
        card_payload = {
            "chat_id": self.settings.telegram_chat_id,
            "text": build_telegram_opportunity_card(opp, index=1),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "reply_markup": build_telegram_inline_keyboard(opp),
        }
        resp_data = await self._post_json(tg_url, card_payload)
        msg_id = (resp_data.get("result") or {}).get("message_id")
        return int(msg_id) if msg_id is not None else None

    async def send_alert(self, title: str, detail: str) -> None:
        """运行失败时发送简短告警到已配置的通知渠道。"""
        text = f"⚠️ Opportunity Radar 告警\n标题：{title}\n详情：{detail[:800]}"
        try:
            if self.settings.has_feishu:
                await self._post_json(
                    self.settings.feishu_webhook_url,
                    {"msg_type": "text", "content": {"text": text}},
                )
            if self.settings.has_telegram:
                tg_url = f"https://api.telegram.org/bot{self.settings.telegram_bot_token}/sendMessage"
                await self._post_json(
                    tg_url,
                    {"chat_id": self.settings.telegram_chat_id, "text": text},
                )
        except Exception as exc:
            logger.error("发送告警通知失败: %s", exc)

    async def send_deep_dive_report_summary(
        self, opp: dict[str, Any], report: dict[str, Any]
    ) -> None:
        """推送 Deep Dive 研报精炼摘要到 Telegram。"""
        if not self.settings.has_telegram:
            return
        tg_url = f"https://api.telegram.org/bot{self.settings.telegram_bot_token}/sendMessage"
        payload = {
            "chat_id": self.settings.telegram_chat_id,
            "text": build_telegram_deep_dive_summary(
                opp, report, web_public_url=self.settings.web_public_url
            ),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        await self._post_json(tg_url, payload)

    async def send_telegram_channel_post(self, html_text: str) -> dict[str, Any]:
        """推送精选周报/情报帖到对外/付费会员 Telegram 频道（使用 TELEGRAM_CHANNEL_ID）。"""
        if not self.settings.has_telegram_channel:
            raise ValueError("未配置 TELEGRAM_BOT_TOKEN 或 TELEGRAM_CHANNEL_ID")

        text = str(html_text or "").strip()
        if not text:
            raise ValueError("待发送的频道内容不能为空")

        if len(text) > 4000:
            truncated = text[:3950]
            # 避免在标签中间或换行中间截断
            last_nl = truncated.rfind("\n")
            if last_nl > 2800:
                truncated = truncated[:last_nl]
            last_lt = truncated.rfind("<")
            last_gt = truncated.rfind(">")
            if last_lt > last_gt:
                truncated = truncated[:last_lt]
            text = truncated.rstrip() + "\n\n...（完整版请查看公开情报墙）"

        tg_url = f"https://api.telegram.org/bot{self.settings.telegram_bot_token}/sendMessage"
        payload = {
            "chat_id": self.settings.telegram_channel_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        resp_data = await self._post_json(tg_url, payload)
        msg_id = (resp_data.get("result") or {}).get("message_id")
        return {
            "ok": True,
            "message_id": str(msg_id) if msg_id is not None else None,
            "channel_id": self.settings.telegram_channel_id,
        }

    async def send_digest_ready_notice(self, edition: dict[str, Any]) -> None:
        """周报草稿定时生成完成后，仅向私域运营 CHAT_ID 发送审稿提醒（不外发频道）。"""
        if not self.settings.has_telegram:
            return
        from html import escape

        ed_key = str(edition.get("edition_key") or "")
        title = str(edition.get("title") or "")
        clusters = edition.get("clusters_json") or []
        studio_url = ""
        if self.settings.web_public_url:
            studio_url = f"\n👉 前往审稿发布：<a href=\"{escape(self.settings.web_public_url.rstrip('/'))}/studio\">Content Studio</a>"
        text = (
            f"📰 <b>本周商机情报周报草稿已就绪 ({escape(ed_key)})</b>\n"
            f"标题：<b>{escape(title)}</b>\n"
            f"聚类趋势：{len(clusters)} 条核心方向（当前为未公开草稿状态）"
            f"{studio_url}"
        )
        tg_url = f"https://api.telegram.org/bot{self.settings.telegram_bot_token}/sendMessage"
        await self._post_json(
            tg_url,
            {
                "chat_id": self.settings.telegram_chat_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
        )

    async def send_theme_alerts(
        self,
        alerts: list[dict[str, Any]],
        *,
        dry_run: bool = False,
    ) -> list[str]:
        """推送需求主题首现 / 加速 / Watchlist 订阅更新提醒。"""
        if not alerts:
            return []

        if dry_run:
            print("\n" + build_theme_alerts_markdown(alerts))
            return ["console"]

        sent_channels: list[str] = []
        if self.settings.has_feishu:
            await self._post_json(
                self.settings.feishu_webhook_url,
                build_theme_alerts_feishu(alerts),
            )
            sent_channels.append("feishu")

        if self.settings.has_telegram:
            tg_url = f"https://api.telegram.org/bot{self.settings.telegram_bot_token}/sendMessage"
            await self._post_json(
                tg_url,
                {
                    "chat_id": self.settings.telegram_chat_id,
                    "text": build_theme_alerts_telegram(
                        alerts, web_public_url=self.settings.web_public_url
                    ),
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
            )
            sent_channels.append("telegram")

        if not sent_channels:
            print("\n" + build_theme_alerts_markdown(alerts))
            sent_channels.append("console")

        return sent_channels


THEME_ALERT_LABELS: dict[str, str] = {
    "accelerating": "🚀 主题加速",
    "watchlist_update": "👁️ Watchlist 关注更新",
    "first_seen": "🌱 新主题首现",
}


def build_theme_alerts_markdown(alerts: list[dict[str, Any]]) -> str:
    lines = ["# 🧭 Opportunity Radar 需求主题趋势提醒", ""]
    for idx, item in enumerate(alerts, start=1):
        alert_type = str(item.get("alert_type") or "first_seen")
        label = THEME_ALERT_LABELS.get(alert_type, "📌 主题动态")
        theme = item.get("theme") or {}
        opp = item.get("trigger_opportunity") or {}
        platforms = ", ".join(theme.get("source_platforms") or [])
        lines.extend(
            [
                f"## {idx}. {label}：{theme.get('title', '')}",
                f"- **主题评分**：{theme.get('theme_score', 0)}/100（客观证据 {theme.get('evidence_score', 0)}/100）",
                f"- **市场证据**：{theme.get('evidence_count', 1)} 条证据 · {len(theme.get('source_platforms') or [])} 个平台 ({platforms}) · 近7日 {theme.get('recent_7d_count', 1)} 条",
                f"- **触发说明**：{item.get('reason', '')}（关联机会：{opp.get('title', '')}）",
                "",
            ]
        )
    return "\n".join(lines)


def build_theme_alerts_telegram(
    alerts: list[dict[str, Any]], web_public_url: str = ""
) -> str:
    e = html.escape
    base = web_public_url.strip().rstrip("/")
    lines = [f"<b>🧭 需求主题趋势提醒 ({len(alerts)} 条)</b>", ""]
    for idx, item in enumerate(alerts, start=1):
        alert_type = str(item.get("alert_type") or "first_seen")
        label = THEME_ALERT_LABELS.get(alert_type, "📌 主题动态")
        theme = item.get("theme") or {}
        opp = item.get("trigger_opportunity") or {}
        platforms = ", ".join(theme.get("source_platforms") or [])
        lines.append(
            f"{idx}. <b>{e(label)}</b>：{e(str(theme.get('title', '')))}\n"
            f"   主题分 <b>{theme.get('theme_score', 0)}</b> · 证据分 <b>{theme.get('evidence_score', 0)}</b> · "
            f"{theme.get('evidence_count', 1)} 条证据 ({e(platforms)})\n"
            f"   <i>{e(str(item.get('reason', '')))}</i> · 触发：{e(str(opp.get('title', '')))}"
        )
        if base and theme.get("id"):
            lines.append(f'   👉 <a href="{e(base, quote=True)}/themes/{e(str(theme["id"]), quote=True)}">查看主题证据链</a>')
    text = "\n".join(lines)
    if len(text) > 4000:
        text = text[:3980] + "\n\n<i>...(内容过长已截断)</i>"
    return text


def build_theme_alerts_feishu(alerts: list[dict[str, Any]]) -> dict[str, Any]:
    elements: list[dict[str, Any]] = []
    for idx, item in enumerate(alerts, start=1):
        alert_type = str(item.get("alert_type") or "first_seen")
        label = THEME_ALERT_LABELS.get(alert_type, "📌 主题动态")
        theme = item.get("theme") or {}
        opp = item.get("trigger_opportunity") or {}
        platforms = ", ".join(theme.get("source_platforms") or [])
        md = (
            f"**{idx}. {label}：{theme.get('title', '')}**\n"
            f"主题分 **{theme.get('theme_score', 0)}** · 证据分 **{theme.get('evidence_score', 0)}** · "
            f"{theme.get('evidence_count', 1)} 条证据（{platforms}）\n"
            f"触发：{item.get('reason', '')}（{opp.get('title', '')}）"
        )
        elements.append({"tag": "markdown", "content": md})
        if idx < len(alerts):
            elements.append({"tag": "hr"})
    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "title": {
                    "tag": "plain_text",
                    "content": f"🧭 Opportunity Radar 需求主题趋势提醒 ({len(alerts)} 条)",
                },
                "template": "turquoise",
            },
            "elements": elements,
        },
    }
