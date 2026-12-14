from __future__ import annotations

import logging
from typing import Any

from config.settings import Settings
from pipeline.llm_client import LLMClient

logger = logging.getLogger(__name__)

RERANK_SYSTEM_PROMPT = """# Role
你是一位专注于海外 Web / AI 工具站的独立产品投资人。你需要对今日候选机会池做**横向相对比较（Pairwise / 小组排序）**，挑出最值得创业者立刻下场做出网页并拿到第一笔美金的 Top 序列。

# 排序铁律（按优先级依次权衡）
1. **已通过免费竞品天花板检验 + 商业证据更硬优先**：优先排「真实收入披露 / 流量热度佐证」且不存在免费无水印够用竞品的机会；纯推测假设与撞免费天花板的必须往后排。
2. **零预算英文搜索词 / Chrome 钩子冷启动清晰度优先**：明确给出老外真正在搜的英文任务长尾词或 Chrome 钩子形态的机会，排在只靠发帖碰运气或拿多语种翻译凑数的机会前面。
3. **最短 0 → 首笔美金闭环 & 轻运维优先**：交付清爽、不擦屁股、点数毛利算得平的机会优先；同质化时保留证据更实的那条。

# Output Format
仅输出合法 JSON，列出全部输入候选的 ID 排序及一句 15 字以内的相对胜出/排名理由：
{
  "ranked": [
    {"id": "候选id", "reason": "15字以内相对排名理由"}
  ]
}"""


def _evidence_boost(opp: dict[str, Any]) -> float:
    """商业付费证据硬加权：真实竞品收入优先于竞品付费墙+流量，纯推测降权。"""
    card_v2 = opp.get("card_v2_json") if isinstance(opp.get("card_v2_json"), dict) else {}
    ev_tier = str(card_v2.get("evidence_tier") or "")
    enrichment = opp.get("enrichment_json") if isinstance(opp.get("enrichment_json"), dict) else {}
    rev_proof = enrichment.get("revenue_proof") if isinstance(enrichment.get("revenue_proof"), dict) else {}
    rev_level = str(rev_proof.get("level") or "")

    if ev_tier == "verified_revenue" or rev_level == "verified_direct":
        return 8.0
    if rev_level == "pricing_plus_traffic":
        return 3.5
    if ev_tier == "inferred_hypothesis" and rev_level in ("", "unverified_or_free"):
        return -4.0
    return 0.0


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


async def rerank_candidates_for_push(
    candidates: list[dict[str, Any]],
    llm_client: LLMClient | None,
    settings: Settings,
    *,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """
    推送前小组相对比较排序（Pairwise / Listwise Rerank）+ 探索位保留。
    遇到异常或未启用时优雅降级为综合分排序。
    """
    if not candidates:
        return []

    pool = sorted(candidates, key=_composite_priority_key, reverse=True)[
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
    if settings.enable_exploration_slot:
        return _apply_exploration_slot(ordered, limit, settings.min_push_score)
    return ordered[:limit]
