from __future__ import annotations

import logging
from typing import Any

from config.settings import Settings
from pipeline.llm_client import LLMClient

logger = logging.getLogger(__name__)

RERANK_SYSTEM_PROMPT = """# Role
你是一位专注于海外独立网页变现与轻资产赚钱机会的顾问（覆盖「工具产品」以及「内容/目录站、AI产品化服务、数字资产、收购改造/信息差」等赚钱思路）。你需要对今日候选机会池做**横向相对比较（Pairwise / 小组排序）**，挑出最值得立刻行动并拿到第一笔美金的 Top 序列。

# 排序铁律（按优先级依次权衡）
1. **网页端真收入证据最优先**：`verified_web_revenue`（TrustMRR/Microns/Flippa 网页真流水）> `self_reported_revenue`（Reddit/HN/X 自述收入且经官网/CrUX交叉核验）> `app_store_revenue`（仅移动端畅销，迁移网页有风险）> `traffic_or_traction` > `inferred_hypothesis`。
2. **免费竞品天花板与可复制性**：工具产品需通过免费竞品天花板检验且英文搜索词/Chrome 钩子清晰；赚钱思路需不依赖个人大 V 粉丝/露脸、启动快、收入逻辑闭环。
3. **产品与赚钱思路兼顾**：同质化时保留证据更实的那条，并注意保留优质的赚钱思路案例，不要让单一类型或 App Store 霸榜。

# Output Format
仅输出合法 JSON，列出全部输入候选的 ID 排序及一句 15 字以内的相对胜出/排名理由：
{
  "ranked": [
    {"id": "候选id", "reason": "15字以内相对排名理由"}
  ]
}"""


def _evidence_boost(opp: dict[str, Any]) -> float:
    """商业付费证据硬加权：网页端真收入 > 自述收入 > 竞品付费墙+流量 > 移动端畅销 > 纯推测降权。"""
    card_v2 = opp.get("card_v2_json") if isinstance(opp.get("card_v2_json"), dict) else {}
    ev_tier = str(card_v2.get("evidence_tier") or "")
    enrichment = opp.get("enrichment_json") if isinstance(opp.get("enrichment_json"), dict) else {}
    rev_proof = enrichment.get("revenue_proof") if isinstance(enrichment.get("revenue_proof"), dict) else {}
    rev_level = str(rev_proof.get("level") or "")
    has_web_paid_comp = bool(rev_proof.get("has_web_paid_competitor"))

    if ev_tier == "verified_web_revenue" or rev_level == "verified_direct":
        return 9.5
    if ev_tier == "verified_revenue":
        return 8.0
    if ev_tier == "self_reported_revenue":
        return 7.5 if rev_level == "self_reported_verified" else 6.0
    if ev_tier == "app_store_revenue" or rev_level == "app_store_grossing":
        return 5.5 if has_web_paid_comp else 2.5
    if rev_level == "pricing_plus_traffic":
        return 3.5
    if ev_tier == "inferred_hypothesis" and rev_level in ("", "unverified_or_free"):
        return -4.0
    return 0.0


def _is_money_play(opp: dict[str, Any]) -> bool:
    kind = str(opp.get("opportunity_kind") or "tool_product").strip().lower()
    return kind != "" and kind != "tool_product"


def _is_app_store_opportunity(opp: dict[str, Any]) -> bool:
    platforms = {str(p).lower() for p in (opp.get("source_platforms") or []) if p}
    return platforms == {"appstore_grossing"}


def _apply_kind_push_quota(
    ordered: list[dict[str, Any]],
    limit: int,
    min_score: int,
) -> list[dict[str, Any]]:
    """v2.3 每日推送配额：工具产品与赚钱思路按约 3:2 搭配（如 limit=5 -> 3产品+2思路），并限制纯 App Store 最多占 1 位。"""
    if limit <= 1 or len(ordered) <= 1:
        return ordered

    # 先控制纯 App Store 在前排最多占 1 位（若非 App 合格机会充足）
    non_app_qualified = [
        o for o in ordered if not _is_app_store_opportunity(o) and int(o.get("total_score") or 0) >= min_score
    ]
    if len(non_app_qualified) >= max(1, limit - 1):
        capped: list[dict[str, Any]] = []
        deferred_app: list[dict[str, Any]] = []
        app_taken = 0
        for item in ordered:
            if _is_app_store_opportunity(item):
                if app_taken < 1:
                    capped.append(item)
                    app_taken += 1
                else:
                    deferred_app.append(item)
            else:
                capped.append(item)
        ordered = [*capped, *deferred_app]

    if limit < 3:
        return ordered

    products = [o for o in ordered if not _is_money_play(o)]
    money_plays = [o for o in ordered if _is_money_play(o)]
    qualified_money = [o for o in money_plays if int(o.get("total_score") or 0) >= min_score]
    qualified_products = [o for o in products if int(o.get("total_score") or 0) >= min_score]

    if not qualified_money or not qualified_products:
        return ordered

    money_quota = min(2, max(1, limit // 2))
    product_quota = max(1, limit - money_quota)

    picked_products = qualified_products[:product_quota]
    picked_money = qualified_money[:money_quota]
    picked_ids = {str(o.get("id")) for o in (*picked_products, *picked_money)}

    # 保持组内相对顺序，将精选产品与赚钱思路排在最前，其余顺延补位
    top_combined = sorted(
        [*picked_products, *picked_money],
        key=lambda x: ordered.index(x),
    )
    rest = [o for o in ordered if str(o.get("id")) not in picked_ids]
    return [*top_combined, *rest]


def _is_pure_oss_opportunity(opp: dict[str, Any]) -> bool:
    platforms = {str(p).lower() for p in (opp.get("source_platforms") or []) if p}
    if not platforms:
        return opp.get("opportunity_track") == "oss_workflow"
    return platforms.issubset({"github", "github_search"})


def _enforce_source_diversity_cap(
    ordered: list[dict[str, Any]],
    limit: int,
    min_score: int,
) -> list[dict[str, Any]]:
    """防止无收入证明的纯 GitHub 开源项目霸榜：若池中有其他合格高分机会，纯开源最多占一半席位。"""
    if limit <= 1 or len(ordered) <= limit:
        return ordered
    max_oss = max(1, limit // 2)
    selected: list[dict[str, Any]] = []
    deferred_oss: list[dict[str, Any]] = []
    oss_count = 0

    for item in ordered:
        is_oss = _is_pure_oss_opportunity(item)
        has_verified_rev = _evidence_boost(item) >= 8.0
        if is_oss and not has_verified_rev and oss_count >= max_oss:
            deferred_oss.append(item)
            continue
        selected.append(item)
        if is_oss and not has_verified_rev:
            oss_count += 1

    # 将被延后的开源项附在后面作为兜底（若非开源合格项不足 limit 时仍可补满）
    qualified_non_oss = [
        x for x in selected if int(x.get("total_score") or 0) >= min_score
    ]
    if len(qualified_non_oss) < limit:
        return [*selected, *deferred_oss]
    return [*selected, *deferred_oss]


def _composite_priority_key(opp: dict[str, Any]) -> tuple[int, float, int, int]:
    fit = opp.get("personal_fit_score")
    total = int(opp.get("total_score") or 0)
    base_comp = round(total * 0.6 + float(fit) * 0.4, 2) if fit is not None else float(total)
    comp = round(base_comp + _evidence_boost(opp), 2)
    return (
        1 if opp.get("quadrant") == "priority" else 0,
        comp,
        total,
        int(opp.get("mention_count") or 1),
    )


def _apply_exploration_slot(
    ordered: list[dict[str, Any]],
    limit: int,
    min_score: int,
) -> list[dict[str, Any]]:
    """若前 limit 条全部高适配/同质，将池中一条高质量跨界或低适配机会放入第 limit 槽作为探索位。"""
    if limit < 3 or len(ordered) <= limit:
        return ordered[:limit]

    top_slice = ordered[:limit]
    rest = ordered[limit:]

    # 若 Top 中已经存在非 priority / 低适配探索信号，不重复强塞
    if any(
        o.get("quadrant") == "market_only"
        or (o.get("personal_fit_score") is not None and int(o["personal_fit_score"]) < 70)
        for o in top_slice
    ):
        return top_slice

    top_platforms = {
        str(p)
        for o in top_slice[:-1]
        for p in (o.get("source_platforms") or [])
    }

    exploration_pick: dict[str, Any] | None = None
    for cand in rest:
        if int(cand.get("total_score") or 0) < min_score:
            continue
        is_market_only = cand.get("quadrant") == "market_only" or (
            cand.get("personal_fit_score") is not None
            and int(cand["personal_fit_score"]) < 70
        )
        cand_platforms = {str(p) for p in (cand.get("source_platforms") or [])}
        has_new_platform = bool(cand_platforms - top_platforms)
        if is_market_only or has_new_platform:
            exploration_pick = dict(cand)
            exploration_pick["is_exploration"] = True
            exploration_pick["rerank_reason"] = (
                "🧭 探索位：跨界/高市场潜力，防止过滤气泡"
            )
            break

    if exploration_pick is None:
        return top_slice

    return [*top_slice[: limit - 1], exploration_pick]


def _passes_founder_fit_gate(opp: dict[str, Any], min_fit_score: int) -> bool:
    """v2.4 推送硬门：personal_fit_score 低于门槛或命中硬排斥项则不进呈报位。"""
    fit = opp.get("personal_fit_score")
    if fit is not None and int(fit) < min_fit_score:
        return False
    card_v2 = opp.get("card_v2_json") if isinstance(opp.get("card_v2_json"), dict) else {}
    fg = card_v2.get("founder_gate") if isinstance(card_v2.get("founder_gate"), dict) else None
    if fg:
        violated = [r for r in (fg.get("violated_rules") or []) if str(r).strip()]
        if violated or fg.get("zero_cash_acquisition") is False or fg.get("lightweight_ops") is False or fg.get("creem_friendly") is False:
            return False
    return True


def select_practice_candidates(
    candidates: list[dict[str, Any]],
    *,
    limit: int = 3,
    min_fit_score: int = 55,
    exclude_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """
    v2.4 练手档精选（50–69 分 Top 3）：
    必须通过创始人硬门（personal_fit >= 55、非重运维、零现金可测），优先 1 周可上线微工具。
    """
    if not candidates or limit <= 0:
        return []
    excl = exclude_ids or set()
    eligible: list[dict[str, Any]] = []
    for cand in candidates:
        cid = str(cand.get("id") or "")
        if cid and cid in excl:
            continue
        if not _passes_founder_fit_gate(cand, min_fit_score):
            continue
        card_v2 = cand.get("card_v2_json") if isinstance(cand.get("card_v2_json"), dict) else {}
        if card_v2.get("ai_zero_click_risk") in ("zero_click_or_adsense_only", "chatgpt_replaceable"):
            continue
        eligible.append(cand)

    def _practice_rank_key(opp: dict[str, Any]) -> tuple[int, float, int]:
        card_v2 = opp.get("card_v2_json") if isinstance(opp.get("card_v2_json"), dict) else {}
        fg = card_v2.get("founder_gate") if isinstance(card_v2.get("founder_gate"), dict) else {}
        one_week = 1 if fg.get("mvp_within_1_week", True) else 0
        fit = int(opp.get("personal_fit_score") or 60)
        total = int(opp.get("total_score") or 0)
        # 练手档更看重个人适配 + 1 周可上线 + 免费竞品不过度拥挤
        free_bonus = 4.0 if card_v2.get("free_ceiling_verdict") in ("no_good_free", "free_has_clear_gap") else 0.0
        comp = round(total * 0.45 + fit * 0.55 + free_bonus, 2)
        return (one_week, comp, total)

    eligible.sort(key=_practice_rank_key, reverse=True)
    picked: list[dict[str, Any]] = []
    for item in eligible[:limit]:
        copy_item = dict(item)
        copy_item["push_tier"] = "practice"
        if not copy_item.get("rerank_reason"):
            copy_item["rerank_reason"] = "🛠️ 练手档精选：1周可上线 · 零现金可测 · 高适配"
        picked.append(copy_item)
    return picked


async def rerank_candidates_for_push(
    candidates: list[dict[str, Any]],
    llm_client: LLMClient | None,
    settings: Settings,
    *,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """
    推送前小组相对比较排序（Pairwise / Listwise Rerank）+ 探索位保留 + 创始人硬门过滤。
    遇到异常或未启用时优雅降级为综合分排序。
    """
    if not candidates:
        return []

    min_fit = max(0, int(getattr(settings, "min_push_personal_fit", 50)))
    filtered = [c for c in candidates if _passes_founder_fit_gate(c, min_fit)]
    if not filtered:
        return []

    pool = sorted(filtered, key=_composite_priority_key, reverse=True)[
        : max(limit * 2, 10)
    ]

    ordered = [dict(c) for c in pool]
    if (
        settings.enable_push_rerank
        and llm_client is not None
        and len(pool) >= 3
    ):
        try:
            lines = []
            for idx, item in enumerate(pool, start=1):
                fit = item.get("personal_fit_score")
                fit_str = f"适配{fit}" if fit is not None else "未校准适配"
                card_v2 = item.get("card_v2_json") if isinstance(item.get("card_v2_json"), dict) else {}
                positioning = str(card_v2.get("positioning_contrast") or "").strip()
                csp = card_v2.get("cold_start_pack") if isinstance(card_v2.get("cold_start_pack"), dict) else {}
                kws = ", ".join(str(k) for k in (csp.get("search_keywords") or [])[:4])
                ev_tier = str(card_v2.get("evidence_tier") or "")
                free_verdict = str(card_v2.get("free_ceiling_verdict") or "")
                enrichment = item.get("enrichment_json") if isinstance(item.get("enrichment_json"), dict) else {}
                rev_proof = enrichment.get("revenue_proof") if isinstance(enrichment.get("revenue_proof"), dict) else {}
                rev_summary = str(rev_proof.get("summary") or "").strip()
                extra_v2 = ""
                if ev_tier:
                    extra_v2 += f" | 证据={ev_tier}"
                if rev_summary:
                    extra_v2 += f" | 收入核验={rev_summary[:90]}"
                if free_verdict:
                    extra_v2 += f" | 免费天花板={free_verdict}"
                if positioning:
                    extra_v2 += f" | 定位={positioning[:90]}"
                if kws:
                    extra_v2 += f" | 搜索词={kws}"
                lines.append(
                    f"{idx}. id={item['id']} | 标题={item.get('title', '')} | "
                    f"机会分={item.get('total_score', 0)} ({fit_str}) | "
                    f"平台={','.join(item.get('source_platforms') or [])} | "
                    f"核心证据={str(item.get('core_evidence') or item.get('pain_point_summary') or '')[:120]}"
                    f"{extra_v2}"
                )
            user_prompt = "请对以下今日候选机会做相对强弱排序：\n" + "\n".join(lines)
            raw_json = await llm_client.chat_json(
                model=settings.llm_scorer_model,
                system_prompt=RERANK_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                temperature=0.2,
                reasoning_effort=settings.llm_scorer_reasoning_effort,
            )
            ranked_items = raw_json.get("ranked") if isinstance(raw_json, dict) else None
            if isinstance(ranked_items, list) and ranked_items:
                by_id = {str(c["id"]): dict(c) for c in pool}
                new_ordered: list[dict[str, Any]] = []
                seen: set[str] = set()
                for entry in ranked_items:
                    if not isinstance(entry, dict):
                        continue
                    cid = str(entry.get("id") or "").strip()
                    if cid in by_id and cid not in seen:
                        seen.add(cid)
                        opp_copy = by_id[cid]
                        reason = str(entry.get("reason") or "").strip()
                        if reason:
                            opp_copy["rerank_reason"] = reason[:120]
                        new_ordered.append(opp_copy)
                for c in pool:
                    cid = str(c["id"])
                    if cid not in seen:
                        new_ordered.append(dict(c))
                if new_ordered:
                    ordered = new_ordered
        except Exception as exc:
            logger.warning("推送前 Pairwise 排序失败（降级为综合分顺序）: %s", exc)

    ordered = _enforce_source_diversity_cap(ordered, limit, settings.min_push_score)
    ordered = _apply_kind_push_quota(ordered, limit, settings.min_push_score)
    if settings.enable_exploration_slot:
        return _apply_exploration_slot(ordered, limit, settings.min_push_score)
    return ordered[:limit]
