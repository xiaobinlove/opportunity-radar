from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from api.opportunity_service import compute_composite_score, compute_today_spend_usd
from config.founder_profile import format_founder_profile_for_scorer
from config.settings import (
    Settings,
    apply_runtime_enrichment_settings,
    apply_runtime_llm_settings,
    get_settings,
)
from db.repository import BaseRepository, create_repository
from pipeline.dedup import DedupCandidate
from pipeline.enricher import (
    build_failed_enrichment_payload,
    enrich_candidate_signal,
    format_enrichment_for_scorer,
)
from pipeline.llm_client import LLMClient
from pipeline.scorer import (
    FreeCounterpartCheck,
    RevenueEvidenceAudit,
    _apply_deterministic_card_caps,
    _append_reason_if_missing,
    compute_quadrant,
    evaluate_free_counterpart_cap,
    score_single_candidate,
)
from pipeline.triage import TriageResult, TriagedSignal

AUDIT_SYSTEM_PROMPT = """你是一位冷酷的商业机会「免费对面 & 竞品收入口径」审计专家。
你的唯一任务是：**基于上方外部实时检索事实 + 你的行业知识，诚实核查该机会是否存在免费对面，以及对标收入是否被误读**。
注意：你**不要自己封顶分数**，最终封顶完全由系统代码层根据你返回的证据字段硬性执行。

# 必须逐项核查三个免费对面问题
1. **官方原生免费（`official_native_free`）**：
   目标平台或官方是否已经内置**同形态免费功能**？
   （例：eBay listing 表单内置免费 AI description generator；Amazon KDP 官方免费 Cover Studio / Cover Creator / Cover Calculator；Google 官方免费工具）
2. **同形态免费工具（`same_form_free_tool`）**：
   是否存在免费且**交付形态相同**的工具？
   （例：mrkeyword.io 免费粘贴 GSC CSV 本地分析关键词蚕食且不注册；BookPros / kdptoolsbox 免费同形态 KDP 封面修复器）
   **重要区分**：只查「形态相同」！免费核心 + 付费层（如批量/去水印/API/持续监控/团队协作）且已有同类收费，**不算同形态免费打穿**，应把 `same_form_free_tool` 设为 `false`，并把 `free_ceiling_verdict` 设为 `"free_core_paid_layer"`，同时填清 `paid_layer_wedge` 和 `paid_layer_cheapest_competitor_price`！
   如果确实存在同形态免费工具，必须诚实判定 `same_form_free_unlimited_or_sufficient`（是否不限量或额度足够日常使用）。
3. **免费生成器层（`generic_free_generator_covered`）**：
   该能力是否已被通用免费 AI/在线生成器覆盖？（例：照片生文案、AI 写标题、ListingGenie 等）

如果三问检索后均未发现明确免费对面，必须在 `summary` 显式写：「未发现免费对面（已查 X 个来源）」，不许默认没有或留空。

# 四条硬性反规避铁律（严禁钻空子）
1. **锚定现有机会标题与核心单点任务，严禁临时脑补增值工作流躲避封顶**：必须按下方给出的「机会标题」与「核心痛点/切口」判定 `official_native_free` 与 `same_form_free_tool`，严禁为了规避免费对面而脑补升级成「多站周期历史+代理商客户报告」或「双平台批量校对导出」来填 `false`。
2. **官方原生免费判定口径**：只要目标平台官方已内置免费功能覆盖核心任务（如 eBay 官方内置免费 AI 描述 / Magic AI Lister、Amazon KDP 官方免费 Cover Creator / Cover Studio / Cover Calculator、Google Search Console 官方报表），即使可设想跨平台/批量增强版，核心单点仍必须判 `official_native_free: true`。
3. **禁止以「未实测具体额度」规避 `same_form_free_unlimited_or_sufficient`**：只要检出 ≥1 个宣称免费/免注册/在线可用的同形态免费工具（如 gscdump、RankPortfolio、mrkeyword、Prolisto、BookPros 等），且页面/摘要未见明确严苛限额或重水印，默认判 `same_form_free_unlimited_or_sufficient: true`。
4. **`free_core_paid_layer` 严格准入条件**：只有当「付费切口层（批量/去水印/API/持续监控等）」本身是该机会核心卖点、**且**已有可核查的同类付费竞品价格时，才允许判 `free_core_paid_layer` 并放行不封顶；**严禁在 `paid_layer_cheapest_competitor_price` 填「待核/暂无/未知」却仍判 `free_core_paid_layer`**。

# 竞品收入证据分级（`revenue_evidence_audit`）
严格按可信度标注口径：
- `"stripe_trustmrr_verified_subscription"`：Stripe/TrustMRR 核验的订阅收入（纯单点产品）
- `"self_reported_mrr"`：社区/X 自述 MRR
- `"asking_price_or_arr_inferred"`：挂牌成交价 / ARR 推算
- `"bundled_or_mixed_unproven"`：**打包收入或混合收入**（多功能订阅、多 Agent 套装、AI 整书生成、教练/咨询混合付款，例如 Qadence 15 Agent 打包+咨询、kdpbook.io 整书生成）。不得直接作为单点切口的付费证据！必须设 `is_bundled_revenue: true`、`bundled_warning: "打包收入，切口付费未证：..."`。
- `"none"`：无收入披露

必须在 `what_it_proves` 和 `what_it_does_not_prove` 中写清：这笔收入到底证明了什么、没证明什么。

# Output Format（严格 JSON，使用简体中文说明）
{
  "free_ceiling_verdict": "no_good_free" | "free_has_clear_gap" | "free_core_paid_layer" | "free_good_enough_kill",
  "cheapest_free_alternative": "列出最相关的官方原生免费/同形态免费工具/免费生成器，或写明未发现免费对面（已查 X 个来源）",
  "free_counterpart_check": {
    "official_native_free": false,
    "official_native_evidence": "具体平台功能名与证据，没有则写未发现",
    "same_form_free_tool": false,
    "same_form_free_unlimited_or_sufficient": false,
    "same_form_free_evidence": "工具名/URL 与额度情况（免费核心+付费层不算同形态）",
    "generic_free_generator_covered": false,
    "generic_free_generator_evidence": "通用免费生成器工具名与覆盖情况",
    "paid_layer_wedge": "若为 free_core_paid_layer 必填付费切口层，否则留空",
    "paid_layer_cheapest_competitor_price": "若为 free_core_paid_layer 必填最便宜竞品价，否则留空",
    "summary": "1-2句总结（未发现则显式写 '未发现免费对面（已查 X 个来源）'）"
  },
  "revenue_evidence_audit": {
    "source_caliber": "stripe_trustmrr_verified_subscription" | "self_reported_mrr" | "asking_price_or_arr_inferred" | "bundled_or_mixed_unproven" | "none",
    "is_bundled_revenue": false,
    "bundled_warning": "打包收入时写 '打包收入，切口付费未证：...'，否则留空",
    "what_it_proves": "这笔收入证明了什么",
    "what_it_does_not_prove": "这笔收入没证明什么"
  },
  "evidence_tier_note": "1句话补充说明证据口径（打包收入时须含 '打包收入，切口付费未证'）"
}
"""


def _extract_rescan_keywords(opp: dict[str, Any], linked_signals: list[dict[str, Any]]) -> list[str]:
    card_v2 = opp.get("card_v2_json") if isinstance(opp.get("card_v2_json"), dict) else {}
    csp = card_v2.get("cold_start_pack") if isinstance(card_v2.get("cold_start_pack"), dict) else {}
    kws = [str(k).strip() for k in (csp.get("search_keywords") or []) if str(k).strip()]
    if kws:
        return kws[:3]
    for sig in linked_signals:
        meta = sig.get("engagement_meta") if isinstance(sig.get("engagement_meta"), dict) else {}
        if meta.get("search_keywords"):
            return [str(k).strip() for k in meta["search_keywords"] if str(k).strip()][:3]
    return []


def _build_synthetic_signal(opp: dict[str, Any], linked_signals: list[dict[str, Any]]) -> dict[str, Any]:
    opp_anchor = "\n".join(
        [
            "=== 待重评机会锚点（请严格针对当前机会标题与核心切口评估，不要另造新产品方向规避免费对面） ===",
            f"机会标题：{opp.get('title') or ''}",
            f"核心切口：{opp.get('pain_point_summary') or ''}",
            f"当前变现模式：{opp.get('monetization_model') or ''}",
            f"目标人群：{opp.get('target_audience') or ''}",
            "==========================================================================",
        ]
    )
    if linked_signals:
        primary = dict(linked_signals[0])
        orig_content = str(primary.get("raw_content") or "").strip()
        if orig_content:
            primary["raw_content"] = f"{opp_anchor}\n\n原始信号：\n{orig_content}"
        else:
            primary["raw_content"] = opp_anchor
        return primary
    ev_urls = opp.get("evidence_urls") or []
    first_url = ""
    if ev_urls and isinstance(ev_urls[0], dict):
        first_url = str(ev_urls[0].get("url") or "")
    platforms = opp.get("source_platforms") or ["unknown"]
    card_v2 = opp.get("card_v2_json") if isinstance(opp.get("card_v2_json"), dict) else {}
    bms = card_v2.get("benchmarks") or []
    bm_text = " | ".join(
        f"{b.get('name', '')}: {b.get('pricing_or_traction', '')}"
        for b in bms[:4]
        if isinstance(b, dict)
    )
    raw_content = "\n".join(
        [
            opp_anchor,
            f"Acquisition Channel: {opp.get('acquisition_channel') or ''}",
            f"Core Evidence: {opp.get('core_evidence') or ''}",
            f"Benchmarks: {bm_text}" if bm_text else "",
        ]
    ).strip()
    return {
        "id": str(opp.get("id") or "rescan"),
        "source_platform": str(platforms[0] if platforms else "unknown"),
        "source_name": "rescan_free_counterparts",
        "url": first_url,
        "title": str(opp.get("title") or ""),
        "raw_content": raw_content,
        "engagement_meta": {},
    }


def _build_audit_user_prompt(
    opp: dict[str, Any],
    enrichment_text: str,
    linked_signals: list[dict[str, Any]],
) -> str:
    card_v2 = opp.get("card_v2_json") if isinstance(opp.get("card_v2_json"), dict) else {}
    bms = card_v2.get("benchmarks") or []
    bm_lines = [
        f"- {b.get('name', '')} ({b.get('url', '')}): {b.get('pricing_or_traction', '')}"
        for b in bms[:5]
        if isinstance(b, dict)
    ]
    sig_titles = [
        f"- [{s.get('source_platform', '')}] {s.get('title', '')} | {str(s.get('triage_core_evidence') or s.get('raw_content') or '')[:260]}"
        for s in linked_signals[:2]
    ]
    return "\n".join(
        [
            f"机会标题：{opp.get('title', '')}",
            f"形态：{opp.get('opportunity_kind', 'tool_product')} | 分类：{opp.get('category', '')} | 当前总分：{opp.get('total_score', 0)}",
            f"核心痛点/切口：{opp.get('pain_point_summary', '')}",
            f"变现模式：{opp.get('monetization_model', '')}",
            f"目标人群：{opp.get('target_audience', '')}",
            f"获客/搜索词：{opp.get('acquisition_channel', '')}",
            f"核心证据：{opp.get('core_evidence', '')}",
            f"当前免费替代描述：{card_v2.get('cheapest_free_alternative', '')}",
            f"当前证据等级：{card_v2.get('evidence_tier', '')} ({card_v2.get('evidence_tier_note', '')})",
            "对标信息：\n" + ("\n".join(bm_lines) if bm_lines else "（无）"),
            "关联原始信号：\n" + ("\n".join(sig_titles) if sig_titles else "（无）"),
            "",
            enrichment_text,
        ]
    )


def _compute_composite_for_values(total_score: int, personal_fit_score: int | None) -> float:
    if personal_fit_score is None:
        return round(float(total_score), 2)
    return round(float(total_score) * 0.6 + float(personal_fit_score) * 0.4, 2)


def _build_plan_entry_from_audit(
    opp: dict[str, Any],
    audit_json: dict[str, Any],
    enrichment_data: dict[str, Any] | None,
    now_iso: str,
) -> dict[str, Any]:
    oid = str(opp.get("id") or "")
    old_total = int(opp.get("total_score") or 0)
    old_raw = int(opp.get("raw_total_score")) if opp.get("raw_total_score") is not None else old_total
    baseline_raw = max(old_total, old_raw)
    fit_score = int(opp["personal_fit_score"]) if opp.get("personal_fit_score") is not None else None
    old_card_v2 = dict(opp.get("card_v2_json")) if isinstance(opp.get("card_v2_json"), dict) else None
    had_card_v2 = old_card_v2 is not None

    fcs = (enrichment_data or {}).get("free_counterpart_search") if isinstance(enrichment_data, dict) else {}
    checked_sources = [str(s) for s in (fcs.get("checked_sources") or []) if s] if isinstance(fcs, dict) else []
    checked_cnt = int(fcs.get("checked_sources_count") or len(checked_sources)) if isinstance(fcs, dict) else 0

    fcc_raw = audit_json.get("free_counterpart_check") if isinstance(audit_json.get("free_counterpart_check"), dict) else {}
    fcc = FreeCounterpartCheck.model_validate(
        {
            **fcc_raw,
            "checked_sources_count": int(fcc_raw.get("checked_sources_count") or checked_cnt),
            "checked_sources": list(fcc_raw.get("checked_sources") or checked_sources),
        }
    )
    if (
        not fcc.official_native_free
        and not fcc.same_form_free_tool
        and not fcc.generic_free_generator_covered
        and "未发现免费对面" not in (fcc.summary or "")
    ):
        declared = f"未发现免费对面（已查 {max(0, fcc.checked_sources_count)} 个来源）"
        fcc.summary = f"{declared}。{fcc.summary}".strip("。") if fcc.summary else declared

    rea_raw = audit_json.get("revenue_evidence_audit") if isinstance(audit_json.get("revenue_evidence_audit"), dict) else {}
    rea = RevenueEvidenceAudit.model_validate(rea_raw)
    if rea.is_bundled_revenue or rea.source_caliber == "bundled_or_mixed_unproven":
        rea.is_bundled_revenue = True
        rea.source_caliber = "bundled_or_mixed_unproven"
        if "打包收入，切口付费未证" not in (rea.bundled_warning or ""):
            rea.bundled_warning = f"打包收入，切口付费未证：{rea.bundled_warning}".rstrip("：")

    raw_verdict = str(audit_json.get("free_ceiling_verdict") or "free_has_clear_gap")
    if raw_verdict not in ("no_good_free", "free_has_clear_gap", "free_core_paid_layer", "free_good_enough_kill"):
        raw_verdict = "free_has_clear_gap"

    probed_list = (enrichment_data or {}).get("free_alternatives_probed") if isinstance(enrichment_data, dict) else []
    has_probed_strong_free = any(
        bool(fp.get("is_strong_free")) for fp in (probed_list or []) if isinstance(fp, dict)
    )
    cap_val, cap_reason = evaluate_free_counterpart_cap(
        fcc,
        raw_verdict,
        has_probed_strong_free=has_probed_strong_free,
    )
    effective_verdict = "free_good_enough_kill" if cap_val is not None else raw_verdict
    if cap_val is not None:
        new_total = min(baseline_raw, cap_val)
        effective_reason = cap_reason if baseline_raw > cap_val else None
    else:
        new_total = baseline_raw
        effective_reason = None

    # 同步风险/评分理由
    new_risks = str(opp.get("risks_and_traps") or "")
    if fcc.summary:
        new_risks = _append_reason_if_missing(
            new_risks,
            f"免费对面核查：{fcc.summary}",
            marker=fcc.summary[:24],
        )
    if effective_verdict == "free_core_paid_layer" and (
        fcc.paid_layer_wedge or fcc.paid_layer_cheapest_competitor_price
    ):
        new_risks = _append_reason_if_missing(
            new_risks,
            f"付费切口层：{fcc.paid_layer_wedge or '待明确'}（最便宜竞品：{fcc.paid_layer_cheapest_competitor_price or '待核验'}）",
            marker="付费切口层：",
        )
    if rea.is_bundled_revenue and rea.bundled_warning:
        new_risks = _append_reason_if_missing(
            new_risks,
            rea.bundled_warning,
            marker="打包收入，切口付费未证",
        )

    new_quadrant = compute_quadrant(new_total, fit_score) if fit_score is not None else opp.get("quadrant")
    new_card_v2: dict[str, Any] | None = None
    if had_card_v2 and old_card_v2 is not None:
        new_card_v2 = dict(old_card_v2)
        new_card_v2["free_ceiling_verdict"] = effective_verdict
        if audit_json.get("cheapest_free_alternative"):
            new_card_v2["cheapest_free_alternative"] = str(audit_json["cheapest_free_alternative"])
        new_card_v2["free_counterpart_check"] = fcc.model_dump()
        new_card_v2["revenue_evidence_audit"] = rea.model_dump()
        if rea.is_bundled_revenue and new_card_v2.get("evidence_tier") in ("verified_web_revenue", "verified_revenue"):
            new_card_v2["evidence_tier"] = "traffic_or_traction"
        ev_note = str(audit_json.get("evidence_tier_note") or new_card_v2.get("evidence_tier_note") or "")
        if rea.is_bundled_revenue and "打包收入，切口付费未证" not in ev_note:
            ev_note = _append_reason_if_missing(ev_note, rea.bundled_warning, marker="打包收入，切口付费未证")
        if ev_note:
            new_card_v2["evidence_tier_note"] = ev_note

    new_enrichment = dict(opp.get("enrichment_json")) if isinstance(opp.get("enrichment_json"), dict) else {}
    if isinstance(enrichment_data, dict):
        new_enrichment.update(enrichment_data)
    new_enrichment["free_counterpart_audit"] = {
        "free_ceiling_verdict": effective_verdict,
        "cheapest_free_alternative": str(audit_json.get("cheapest_free_alternative") or ""),
        "free_counterpart_check": fcc.model_dump(),
        "revenue_evidence_audit": rea.model_dump(),
        "checked_at": now_iso,
    }

    return {
        "id": oid,
        "title": str(opp.get("title") or ""),
        "opportunity_kind": str(opp.get("opportunity_kind") or "tool_product"),
        "had_card_v2": had_card_v2,
        "old_total_score": old_total,
        "raw_total_score": baseline_raw,
        "new_total_score": new_total,
        "personal_fit_score": fit_score,
        "old_composite_score": _compute_composite_for_values(old_total, fit_score),
        "new_composite_score": _compute_composite_for_values(new_total, fit_score),
        "old_quadrant": opp.get("quadrant"),
        "new_quadrant": new_quadrant,
        "score_cap_reason": effective_reason,
        "was_capped": new_total < old_total,
        "free_ceiling_verdict": effective_verdict,
        "official_native_free": fcc.official_native_free,
        "same_form_free_tool": fcc.same_form_free_tool,
        "same_form_free_unlimited_or_sufficient": fcc.same_form_free_unlimited_or_sufficient,
        "generic_free_generator_covered": fcc.generic_free_generator_covered,
        "is_bundled_revenue": rea.is_bundled_revenue,
        "revenue_source_caliber": rea.source_caliber,
        "checked_sources_count": fcc.checked_sources_count,
        "search_provider": str((enrichment_data or {}).get("search_provider") or "none"),
        "summary": fcc.summary,
        "risks_and_traps": new_risks,
        "card_v2_json": new_card_v2,
        "enrichment_json": new_enrichment,
        "checked_at": now_iso,
        "mode": "audit",
    }


def _build_plan_entry_from_full_rescore(
    opp: dict[str, Any],
    card: Any,
    enrichment_data: dict[str, Any] | None,
    now_iso: str,
) -> dict[str, Any]:
    oid = str(opp.get("id") or "")
    old_total = int(opp.get("total_score") or 0)
    old_fit = int(opp["personal_fit_score"]) if opp.get("personal_fit_score") is not None else None
    new_fit = int(card.personal_fit_score) if card.personal_fit_score is not None else old_fit
    fcc = card.card_v2.free_counterpart_check if card.card_v2 is not None else None
    rea = card.card_v2.revenue_evidence_audit if card.card_v2 is not None else None
    raw_total = int(card.raw_total_score) if card.raw_total_score is not None else int(card.total_score)

    return {
        "id": oid,
        "title": str(opp.get("title") or card.title),
        "new_title": card.title,
        "opportunity_kind": str(card.opportunity_kind),
        "had_card_v2": True,
        "old_total_score": old_total,
        "raw_total_score": raw_total,
        "new_total_score": int(card.total_score),
        "personal_fit_score": new_fit,
        "old_composite_score": _compute_composite_for_values(old_total, old_fit),
        "new_composite_score": _compute_composite_for_values(int(card.total_score), new_fit),
        "old_quadrant": opp.get("quadrant"),
        "new_quadrant": card.quadrant,
        "score_cap_reason": card.score_cap_reason,
        "was_capped": int(card.total_score) < raw_total or int(card.total_score) < old_total,
        "free_ceiling_verdict": card.card_v2.free_ceiling_verdict if card.card_v2 else None,
        "official_native_free": bool(fcc.official_native_free) if fcc else False,
        "same_form_free_tool": bool(fcc.same_form_free_tool) if fcc else False,
        "same_form_free_unlimited_or_sufficient": bool(fcc.same_form_free_unlimited_or_sufficient) if fcc else False,
        "generic_free_generator_covered": bool(fcc.generic_free_generator_covered) if fcc else False,
        "is_bundled_revenue": bool(rea.is_bundled_revenue) if rea else False,
        "revenue_source_caliber": str(rea.source_caliber) if rea else "none",
        "checked_sources_count": int(fcc.checked_sources_count) if fcc else 0,
        "search_provider": str((enrichment_data or {}).get("search_provider") or "none"),
        "summary": str(fcc.summary) if fcc else "",
        "free_counterpart_check": fcc.model_dump() if fcc else None,
        "revenue_evidence_audit": rea.model_dump() if rea else None,
        "scores": card.scores.model_dump(exclude_none=True),
        "risks_and_traps": card.risks_and_traps,
        "monetization_model": card.monetization_model,
        "card_v2_json": card.card_v2.model_dump() if card.card_v2 else None,
        "enrichment_json": enrichment_data,
        "checked_at": now_iso,
        "mode": "full_rescore",
    }


def generate_rescan_report_md(
    entries: list[dict[str, Any]],
    *,
    all_scored_baseline: list[dict[str, Any]] | None = None,
    meta: dict[str, Any] | None = None,
) -> str:
    """生成 Markdown 简报：封顶统计、原因分布、Top 20 变化、拟封顶清单。"""
    total = len(entries)
    capped = [e for e in entries if e.get("was_capped")]
    reason_counts = Counter(
        str(e.get("score_cap_reason") or "uncapped") for e in entries
    )
    verdict_counts = Counter(
        str(e.get("free_ceiling_verdict") or "unknown") for e in entries
    )
    bundled_cnt = sum(1 for e in entries if e.get("is_bundled_revenue"))
    paid_layer_cnt = verdict_counts.get("free_core_paid_layer", 0)
    err_cnt = int((meta or {}).get("errors") or 0)

    # 构建全库前后 Top 20 对照
    by_id_entry = {str(e["id"]): e for e in entries}
    baseline_rows = list(all_scored_baseline or entries)
    old_board: list[dict[str, Any]] = []
    new_board: list[dict[str, Any]] = []
    for row in baseline_rows:
        oid = str(row.get("id") or "")
        e = by_id_entry.get(oid)
        old_total = int(e["old_total_score"]) if e else int(row.get("old_total_score", row.get("total_score") or 0))
        old_fit = row.get("personal_fit_score")
        old_comp = (
            float(e["old_composite_score"])
            if e
            else float(row.get("old_composite_score", compute_composite_score(row) or 0))
        )
        new_total = int(e["new_total_score"]) if e else old_total
        new_comp = float(e["new_composite_score"]) if e else old_comp
        old_board.append({"id": oid, "title": row.get("title") or (e or {}).get("title", ""), "total": old_total, "fit": old_fit, "comp": old_comp})
        new_board.append(
            {
                "id": oid,
                "title": row.get("title") or (e or {}).get("title", ""),
                "old_total": old_total,
                "new_total": new_total,
                "fit": (e or {}).get("personal_fit_score", old_fit),
                "old_comp": old_comp,
                "new_comp": new_comp,
                "cap_reason": (e or {}).get("score_cap_reason"),
            }
        )

    old_board.sort(key=lambda x: (x["comp"], x["total"]), reverse=True)
    new_board.sort(key=lambda x: (x["new_comp"], x["new_total"]), reverse=True)
    old_rank_map = {item["id"]: idx + 1 for idx, item in enumerate(old_board)}
    new_rank_map = {item["id"]: idx + 1 for idx, item in enumerate(new_board)}

    lines = [
        "# 免费对面存量回扫简报（Dry-Run）",
        "",
        f"- 扫描时间：{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        f"- 扫描总数：**{total}** 条（异常跳过 {err_cnt} 条）",
        f"- 拟封顶降分：**{len(capped)}** 条（占比 {round(len(capped) * 100.0 / total, 1) if total else 0.0}%）",
        f"- 免费核心+付费层放行（不封顶）：**{paid_layer_cnt}** 条",
        f"- 识别打包/混合收入并降级：**{bundled_cnt}** 条",
    ]
    if meta:
        lines.append(
            f"- 费用与预算：本轮估算 `${float(meta.get('session_cost_usd') or 0):.4f}`，"
            f"今日累计 `${float(meta.get('base_today_spend_usd') or 0) + float(meta.get('session_cost_usd') or 0):.4f}` / "
            f"`${float(meta.get('daily_budget_usd') or 0):.2f}`"
            + ("（⚠️ 已触发预算保护提前停止）" if meta.get("budget_stopped") else "")
        )

    lines.extend(["", "## 1. 封顶原因分布", "", "| 封顶原因 | 条数 |", "| --- | ---: |"])
    for k, v in reason_counts.most_common():
        lines.append(f"| `{k}` | {v} |")

    lines.extend(["", "## 2. 免费天花板判定分布", "", "| 判定 | 条数 |", "| --- | ---: |"])
    for k, v in verdict_counts.most_common():
        lines.append(f"| `{k}` | {v} |")

    lines.extend(
        [
            "",
            "## 3. 原前 20 名变化",
            "",
            "| 原排名 | 新排名 | 标题 | 原总分→新总分 | 原综合→新综合 | 封顶原因 |",
            "| ---: | ---: | --- | --- | --- | --- |",
        ]
    )
    for idx, item in enumerate(old_board[:20], start=1):
        oid = item["id"]
        e = by_id_entry.get(oid)
        nr = new_rank_map.get(oid, idx)
        new_total = int(e["new_total_score"]) if e else item["total"]
        new_comp = float(e["new_composite_score"]) if e else item["comp"]
        reason = (e or {}).get("score_cap_reason") or "-"
        delta = " (掉出前20)" if nr > 20 else ""
        lines.append(
            f"| #{idx} | #{nr}{delta} | {item['title']} | {item['total']} → {new_total} | {item['comp']:.1f} → {new_comp:.1f} | `{reason}` |"
        )

    lines.extend(
        [
            "",
            "## 4. 新前 20 名榜单",
            "",
            "| 新排名 | 原排名 | 标题 | 原总分→新总分 | 新综合分 | 判定 |",
            "| ---: | ---: | --- | --- | ---: | --- |",
        ]
    )
    for idx, item in enumerate(new_board[:20], start=1):
        oid = item["id"]
        orr = old_rank_map.get(oid, idx)
        e = by_id_entry.get(oid)
        verdict = (e or {}).get("free_ceiling_verdict") or "-"
        tag = " (新进前20)" if orr > 20 else ""
        lines.append(
            f"| #{idx} | #{orr}{tag} | {item['title']} | {item['old_total']} → {item['new_total']} | {item['new_comp']:.1f} | `{verdict}` |"
        )

    if capped:
        lines.extend(
            [
                "",
                "## 5. 全部拟封顶机会清单",
                "",
                "| ID | 标题 | 原分→新分 | 封顶原因 | 证据摘要 |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for e in sorted(capped, key=lambda x: x.get("old_composite_score", 0), reverse=True):
            short_id = str(e.get("id") or "")[:8]
            summary = str(e.get("summary") or "").replace("\n", " ").replace("|", "/")[:120]
            lines.append(
                f"| `{short_id}` | {e.get('title', '')} | {e.get('old_total_score')} → {e.get('new_total_score')} | `{e.get('score_cap_reason')}` | {summary} |"
            )

    return "\n".join(lines) + "\n"


def _load_existing_plan(plan_path: Path) -> list[dict[str, Any]]:
    if not plan_path.is_file():
        return []
    try:
        data = json.loads(plan_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("entries"), list):
            return list(data["entries"])
        if isinstance(data, list):
            return list(data)
    except Exception:
        pass
    return []


def _save_plan(plan_path: Path, entries: list[dict[str, Any]], meta: dict[str, Any]) -> None:
    plan_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "meta": meta,
        "entries": entries,
    }
    plan_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


async def run_rescan_dry_run(
    repository: BaseRepository,
    settings: Settings,
    llm_client: LLMClient,
    *,
    limit: int = 200,
    opportunity_ids: list[str] | None = None,
    only_unchecked: bool = True,
    full_rescore: bool = False,
    concurrency: int = 3,
    max_budget_usd: float | None = None,
    plan_out: Path | None = None,
    report_out: Path | None = None,
    enrich_fn: Any = None,
    score_fn: Any = None,
) -> dict[str, Any]:
    """执行非破坏性 dry-run 回扫并生成 plan.json 与 Markdown 简报。"""
    active_enrich = enrich_fn or enrich_candidate_signal
    active_score = score_fn or score_single_candidate

    all_baseline = await asyncio.to_thread(
        repository.list_scored_opportunities_for_rescan,
        limit=1000,
        only_unchecked=False,
        opportunity_ids=None,
    )
    targets = await asyncio.to_thread(
        repository.list_scored_opportunities_for_rescan,
        limit=max(1, int(limit)),
        only_unchecked=only_unchecked if not opportunity_ids else False,
        opportunity_ids=opportunity_ids,
    )

    entries: list[dict[str, Any]] = _load_existing_plan(plan_out) if plan_out else []
    done_ids = {str(e.get("id") or "") for e in entries}
    pending = [t for t in targets if str(t.get("id") or "") not in done_ids]

    base_today_spend = await asyncio.to_thread(compute_today_spend_usd, repository)
    if max_budget_usd is not None and settings.daily_budget_usd > 0:
        effective_budget = min(settings.daily_budget_usd, float(max_budget_usd))
    elif max_budget_usd is not None:
        effective_budget = float(max_budget_usd)
    else:
        effective_budget = float(settings.daily_budget_usd)

    founder_profile_text = ""
    if full_rescore:
        try:
            fs = await asyncio.to_thread(repository.get_app_setting, "founder_profile")
            founder_raw = fs.get("value_json") if isinstance(fs, dict) else None
        except Exception:
            founder_raw = None
        founder_profile_text = format_founder_profile_for_scorer(founder_raw)

    errors = 0
    budget_stopped = False
    processed_now = 0
    stop_flag = asyncio.Event()
    semaphore = asyncio.Semaphore(max(1, int(concurrency)))

    def _current_cost() -> float:
        stats = getattr(llm_client, "usage_stats", None) or {}
        return float(stats.get("estimated_cost_usd") or 0.0)

    def _budget_exceeded() -> bool:
        return effective_budget > 0 and (base_today_spend + _current_cost()) >= effective_budget

    async def _process_one(opp: dict[str, Any]) -> None:
        nonlocal errors, budget_stopped, processed_now
        if stop_flag.is_set():
            return
        async with semaphore:
            if stop_flag.is_set() or _budget_exceeded():
                if _budget_exceeded():
                    budget_stopped = True
                    stop_flag.set()
                return
            oid = str(opp.get("id") or "")
            try:
                linked = await asyncio.to_thread(repository.get_linked_raw_signals, oid, 3)
                kws = _extract_rescan_keywords(opp, linked)
                sig = _build_synthetic_signal(opp, linked)
                core_ev = str(opp.get("core_evidence") or opp.get("pain_point_summary") or "")
                try:
                    enrichment_data = await active_enrich(
                        sig,
                        core_ev,
                        serper_api_key=settings.serper_api_key,
                        enable_crux=settings.enable_crux_lookup,
                        crux_cache_dir=settings.crux_cache_dir,
                        triage_keywords=kws or None,
                    )
                except Exception as enr_exc:
                    enrichment_data = build_failed_enrichment_payload(
                        sig, str(enr_exc), triage_keywords=kws or None
                    )
                enrichment_text = format_enrichment_for_scorer(enrichment_data)
                now_iso = datetime.now(timezone.utc).isoformat()

                if full_rescore:
                    triaged = TriagedSignal(
                        raw_signal=sig,
                        triage=TriageResult.model_validate(
                            {
                                "pass": True,
                                "signal_type": "产品化案例",
                                "core_evidence": core_ev,
                                "search_keywords": kws,
                            }
                        ),
                    )
                    cand = DedupCandidate(triaged=triaged, embedding=[])
                    card = await active_score(
                        cand,
                        llm_client,
                        settings,
                        founder_profile_text=founder_profile_text,
                        enrichment_text=enrichment_text,
                    )
                    if card.card_v2 is not None:
                        rev_proof = (enrichment_data or {}).get("revenue_proof") if isinstance(enrichment_data, dict) else None
                        fcs = (enrichment_data or {}).get("free_counterpart_search") if isinstance(enrichment_data, dict) else None
                        probed_list = (enrichment_data or {}).get("free_alternatives_probed") if isinstance(enrichment_data, dict) else []
                        has_probed_strong_free = any(
                            bool(fp.get("is_strong_free")) for fp in (probed_list or []) if isinstance(fp, dict)
                        )
                        _apply_deterministic_card_caps(
                            card,
                            has_web_paid_competitor=bool(isinstance(rev_proof, dict) and rev_proof.get("has_web_paid_competitor")),
                            has_probed_strong_free=has_probed_strong_free,
                            enrichment_status=str((enrichment_data or {}).get("enrichment_status") or "ok"),
                            checked_sources_count=int(fcs.get("checked_sources_count") or 0) if isinstance(fcs, dict) else None,
                            checked_sources=list(fcs.get("checked_sources") or []) if isinstance(fcs, dict) else None,
                        )
                    entry = _build_plan_entry_from_full_rescore(opp, card, enrichment_data, now_iso)
                else:
                    user_prompt = _build_audit_user_prompt(opp, enrichment_text, linked)
                    audit_json = await llm_client.chat_json(
                        model=settings.llm_scorer_model,
                        system_prompt=AUDIT_SYSTEM_PROMPT,
                        user_prompt=user_prompt,
                        temperature=0.1,
                        reasoning_effort="low",
                    )
                    entry = _build_plan_entry_from_audit(opp, audit_json, enrichment_data, now_iso)

                entries.append(entry)
                done_ids.add(oid)
                processed_now += 1
                if plan_out and processed_now % 10 == 0:
                    _save_plan(
                        plan_out,
                        entries,
                        {
                            "dry_run": True,
                            "full_rescore": full_rescore,
                            "processed_now": processed_now,
                            "errors": errors,
                            "budget_stopped": budget_stopped,
                            "base_today_spend_usd": round(base_today_spend, 6),
                            "session_cost_usd": round(_current_cost(), 6),
                            "daily_budget_usd": settings.daily_budget_usd,
                        },
                    )
            except Exception as exc:
                errors += 1
                print(f"[rescan] ERROR opp={oid} title={opp.get('title', '')}: {exc}", file=sys.stderr, flush=True)

    await asyncio.gather(*(_process_one(opp) for opp in pending))

    meta = {
        "dry_run": True,
        "full_rescore": full_rescore,
        "total_targets": len(targets),
        "total_entries": len(entries),
        "processed_now": processed_now,
        "errors": errors,
        "budget_stopped": budget_stopped,
        "base_today_spend_usd": round(base_today_spend, 6),
        "session_cost_usd": round(_current_cost(), 6),
        "daily_budget_usd": settings.daily_budget_usd,
    }
    if plan_out:
        _save_plan(plan_out, entries, meta)

    report_md = generate_rescan_report_md(
        entries,
        all_scored_baseline=all_baseline,
        meta=meta,
    )
    if report_out:
        report_out.parent.mkdir(parents=True, exist_ok=True)
        report_out.write_text(report_md, encoding="utf-8")

    return {
        "meta": meta,
        "entries": entries,
        "capped_count": sum(1 for e in entries if e.get("was_capped")),
        "report_md": report_md,
    }


def apply_rescan_plan(
    repository: BaseRepository,
    plan_path: Path,
) -> dict[str, Any]:
    """从已确认的 dry-run plan.json 零重复计费写入数据库。"""
    entries = _load_existing_plan(plan_path)
    if not entries:
        raise ValueError(f"Plan file is empty or missing: {plan_path}")
    updated = 0
    capped = 0
    missing = 0
    for e in entries:
        oid = str(e.get("id") or "").strip()
        if not oid:
            continue
        res = repository.update_opportunity_score_audit(
            oid,
            total_score=int(e["new_total_score"]),
            raw_total_score=int(e["raw_total_score"]),
            score_cap_reason=e.get("score_cap_reason"),
            quadrant=e.get("new_quadrant"),
            scores=e.get("scores"),
            risks_and_traps=e.get("risks_and_traps"),
            monetization_model=e.get("monetization_model"),
            card_v2_json=e.get("card_v2_json"),
            enrichment_json=e.get("enrichment_json"),
            free_counterpart_checked_at=e.get("checked_at"),
        )
        if res is not None:
            updated += 1
            if e.get("was_capped"):
                capped += 1
        else:
            missing += 1
    return {
        "applied": updated,
        "capped_applied": capped,
        "missing": missing,
        "total_in_plan": len(entries),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="存量机会免费对面回扫与封顶脚本（先 --dry-run 出清单确认，再 --apply --from-plan 零重复计费落库）"
    )
    mode_group = parser.add_mutually_exclusive_group(required=True)
    mode_group.add_argument("--dry-run", action="store_true", help="仅检索审计并生成 plan.json + 简报，绝不写库")
    mode_group.add_argument("--apply", action="store_true", help="从已确认的 plan.json 落库更新")
    parser.add_argument("--from-plan", type=Path, help="--apply 必填：dry-run 生成的 plan.json 路径")
    parser.add_argument("--plan-out", type=Path, default=Path("/tmp/free_counterpart_rescan_plan.json"))
    parser.add_argument("--report-out", type=Path, default=Path("/tmp/free_counterpart_rescan_report.md"))
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument("--ids", type=str, default="", help="逗号分隔的机会 UUID（用于指定案例验证）")
    parser.add_argument("--include-checked", action="store_true", help="包含已回扫过的记录")
    parser.add_argument("--full-rescore", action="store_true", help="走完整新版 Scorer 重评（推荐用于 3 案例验证）")
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--max-budget-usd", type=float, default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    settings = get_settings()
    repo = create_repository(settings, dry_run=False)
    try:
        apply_runtime_llm_settings(settings, repo)
        apply_runtime_enrichment_settings(settings, repo)

        if args.apply:
            if not args.from_plan:
                parser.error("--apply 必须指定 --from-plan <path.json>")
            summary = apply_rescan_plan(repo, args.from_plan)
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 0

        opp_ids = [x.strip() for x in args.ids.split(",") if x.strip()] if args.ids else None
        llm = LLMClient(settings)
        res = asyncio.run(
            run_rescan_dry_run(
                repo,
                settings,
                llm,
                limit=args.limit,
                opportunity_ids=opp_ids,
                only_unchecked=not args.include_checked,
                full_rescore=args.full_rescore,
                concurrency=args.concurrency,
                max_budget_usd=args.max_budget_usd,
                plan_out=args.plan_out,
                report_out=args.report_out,
            )
        )
        if args.json:
            print(json.dumps({"meta": res["meta"], "capped_count": res["capped_count"], "entries": res["entries"]}, ensure_ascii=False, indent=2))
        else:
            print(res["report_md"])
            print(f"\nPlan saved: {args.plan_out} | Report saved: {args.report_out}")
        return 0
    finally:
        close_fn = getattr(repo, "close", None)
        if callable(close_fn):
            close_fn()


if __name__ == "__main__":
    raise SystemExit(main())
