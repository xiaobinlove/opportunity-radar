from __future__ import annotations

import logging
import math
import re
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from config.settings import Settings
from db.repository import BaseRepository, _cosine_similarity, _parse_datetime

logger = logging.getLogger(__name__)


def build_theme_anchor_text(title: str, summary: str = "") -> str:
    """构建主题标题锚定文本（title + summary），作为主题向量主判定与质心防漂移基准。"""
    t = (title or "").strip()
    s = (summary or "").strip()
    if t and s:
        return f"{t}\n{s}"
    return t or s

PAID_EVIDENCE_PATTERN = re.compile(
    r"(\$\s?\d+|\busd\b|/mo\b|/month\b|per\s+month|pricing|too\s+expensive|"
    r"willing\s+to\s+pay|pay\s+for|月费|订阅|太贵|付费|报价|预算)",
    re.IGNORECASE,
)


def has_paid_evidence_signal(opp: dict[str, Any]) -> bool:
    """判断一条机会记录是否包含明确的付费强度或价格证据。"""
    scores = opp.get("scores") if isinstance(opp.get("scores"), dict) else {}
    if (
        int(scores.get("monetization_margin") or 0) >= 22
        or int(scores.get("willingness_to_pay") or 0) >= 22
    ):
        return True
    haystack = " ".join(
        [
            str(opp.get("core_evidence") or ""),
            str(opp.get("pain_point_summary") or ""),
            str(opp.get("title") or ""),
        ]
    )
    return bool(PAID_EVIDENCE_PATTERN.search(haystack))


def blend_centroid_embedding(
    old_vec: list[float] | None,
    new_vec: list[float] | None,
    existing_count: int = 1,
    *,
    anchor_vec: list[float] | None = None,
    min_anchor_similarity: float | None = None,
) -> list[float] | None:
    """
    按已有样本数做增量加权平均并 L2 归一化，维护主题质心向量。
    若提供 anchor_vec 与 min_anchor_similarity（质心防漂移上限），单次更新后质心
    与主题标题锚定向量的相似度不得低于下限；超限则尝试阻尼缩放，仍不达标则跳过本次更新。
    """
    if not old_vec and not new_vec:
        return None
    if not old_vec:
        return list(new_vec or [])
    if not new_vec:
        return list(old_vec)
    if len(old_vec) != len(new_vec):
        return list(old_vec)

    weight = max(1, int(existing_count))
    base_alpha = 1.0 / (weight + 1)

    def _compute_step(alpha: float) -> list[float] | None:
        blended = [
            float(a) * (1.0 - alpha) + float(b) * alpha
            for a, b in zip(old_vec, new_vec)
        ]
        norm = math.sqrt(sum(v * v for v in blended))
        if norm <= 1e-12:
            return None
        return [round(v / norm, 6) for v in blended]

    candidate = _compute_step(base_alpha)
    if candidate is None:
        return list(old_vec)

    if (
        anchor_vec is not None
        and min_anchor_similarity is not None
        and len(anchor_vec) == len(old_vec)
    ):
        new_anchor_sim = _cosine_similarity(candidate, anchor_vec)
        old_anchor_sim = _cosine_similarity(old_vec, anchor_vec)
        if new_anchor_sim >= min_anchor_similarity or (
            old_anchor_sim < min_anchor_similarity and new_anchor_sim >= old_anchor_sim
        ):
            return candidate
        for scale in (0.5, 0.25, 0.1):
            damped = _compute_step(base_alpha * scale)
            if damped is not None and _cosine_similarity(damped, anchor_vec) >= min_anchor_similarity:
                return damped
        logger.debug(
            "质心更新触发防漂移上限（old_anchor_sim=%.4f -> new_anchor_sim=%.4f < %.4f），跳过本次 blend。",
            old_anchor_sim,
            new_anchor_sim,
            min_anchor_similarity,
        )
        return list(old_vec)

    return candidate


def compute_theme_metrics(
    opportunities: list[dict[str, Any]],
    *,
    current_status: str = "emerging",
    now: datetime | None = None,
) -> dict[str, Any]:
    """根据主题旗下所有机会，确定性计算客观证据分、4 维拆解、综合分与自动跃迁状态。"""
    ref_now = now or datetime.now(timezone.utc)
    cutoff_7d = ref_now - timedelta(days=7)

    if not opportunities:
        return {
            "evidence_count": 0,
            "opportunity_count": 0,
            "source_platforms": [],
            "paid_evidence_count": 0,
            "recent_7d_count": 0,
            "evidence_score": 0,
            "evidence_breakdown": {
                "volume_score": 0,
                "diversity_score": 0,
                "velocity_score": 0,
                "paid_density_score": 0,
            },
            "avg_opportunity_score": 0,
            "max_personal_fit_score": None,
            "theme_score": 0,
            "status": current_status,
        }

    evidence_count = 0
    platforms: list[str] = []
    seen_platforms: set[str] = set()
    paid_evidence_count = 0
    recent_7d_count = 0
    total_scores: list[int] = []
    fit_scores: list[int] = []

    for opp in opportunities:
        mentions = max(1, int(opp.get("mention_count") or 1))
        evidence_count += mentions
        total_scores.append(int(opp.get("total_score") or 0))
        if opp.get("personal_fit_score") is not None:
            fit_scores.append(int(opp["personal_fit_score"]))

        for plat in opp.get("source_platforms") or []:
            p_str = str(plat).strip()
            if p_str and p_str not in seen_platforms:
                seen_platforms.add(p_str)
                platforms.append(p_str)

        if has_paid_evidence_signal(opp):
            paid_evidence_count += 1

        ev_urls = opp.get("evidence_urls") or []
        opp_recent = 0
        if isinstance(ev_urls, list) and ev_urls:
            for ev in ev_urls:
                if not isinstance(ev, dict):
                    continue
                seen_dt = _parse_datetime(ev.get("seen_at"))
                if seen_dt is None or seen_dt >= cutoff_7d:
                    opp_recent += 1
        if opp_recent > 0:
            recent_7d_count += opp_recent
        else:
            last_dt = _parse_datetime(opp.get("last_seen_at") or opp.get("first_seen_at"))
            if last_dt is None or last_dt >= cutoff_7d:
                recent_7d_count += mentions

    volume_score = min(30, evidence_count * 6)
    diversity_score = min(25, len(platforms) * 9)
    velocity_score = min(20, recent_7d_count * 7)
    paid_density_score = min(25, paid_evidence_count * 9)
    evidence_score = volume_score + diversity_score + velocity_score + paid_density_score

    avg_opp_score = round(sum(total_scores) / len(total_scores))
    max_fit = max(fit_scores) if fit_scores else None
    if max_fit is not None:
        theme_score = round(
            0.45 * evidence_score + 0.35 * avg_opp_score + 0.20 * max_fit
        )
    else:
        theme_score = round(0.55 * evidence_score + 0.45 * avg_opp_score)

    if current_status in ("validated", "archived"):
        next_status = current_status
    elif (len(platforms) >= 2 and evidence_count >= 3) or recent_7d_count >= 3:
        next_status = "accelerating"
    else:
        next_status = "emerging"

    return {
        "evidence_count": evidence_count,
        "opportunity_count": len(opportunities),
        "source_platforms": platforms,
        "paid_evidence_count": paid_evidence_count,
        "recent_7d_count": recent_7d_count,
        "evidence_score": min(100, evidence_score),
        "evidence_breakdown": {
            "volume_score": volume_score,
            "diversity_score": diversity_score,
            "velocity_score": velocity_score,
            "paid_density_score": paid_density_score,
        },
        "avg_opportunity_score": avg_opp_score,
        "max_personal_fit_score": max_fit,
        "theme_score": min(100, theme_score),
        "status": next_status,
    }


def _should_cooldown_alert(theme: dict[str, Any], now: datetime) -> bool:
    last_alerted = _parse_datetime(theme.get("last_alerted_at"))
    if not last_alerted:
        return False
    return (now - last_alerted).total_seconds() < 24 * 3600


def _attach_or_create_theme_for_opportunity(
    opp: dict[str, Any],
    embedding: list[float] | None,
    repository: BaseRepository,
    settings: Settings,
    *,
    now: datetime,
    collect_alerts: bool,
    title_embedding: list[float] | None = None,
    theme_title_embed_fn: Callable[[str], list[float] | None] | None = None,
) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
    """
    将单条机会按双门槛（主判定 TitleSim + 辅助信号 CentSim）挂载到已有主题或创建新主题：
    - 主判定锚定主题标题向量（title_embedding = title + summary），不再以质心向量为主判定。
    - 任一门槛不通过 -> 新建独立主题，绝不硬塞进黑洞主题。
    - 质心更新仅吸收双门槛均过线的条目，且受漂移下限保护（theme_centroid_drift_floor）。
    - 若无向量则保持 theme_id 为空待人工归集。
    返回 (action: 'created'|'updated'|'unassigned', theme_row_or_none, optional_alert_dict)。
    """
    opp_id = str(opp.get("id") or "")
    # 统一向量载体：机会侧优先使用 title + pain_point_summary 向量（title_embedding）与主题锚点比对
    match_vec: list[float] | None = None
    if isinstance(title_embedding, list) and title_embedding:
        match_vec = title_embedding
    elif isinstance(opp.get("title_embedding"), list) and opp.get("title_embedding"):
        match_vec = opp["title_embedding"]
    elif isinstance(embedding, list) and embedding:
        match_vec = embedding

    if not match_vec:
        return "unassigned", None, None

    title_threshold = float(settings.theme_title_similarity_threshold)
    centroid_threshold = float(settings.theme_similarity_threshold)
    drift_floor = float(settings.theme_centroid_drift_floor)
    cross_cat_bonus = float(settings.theme_cross_category_bonus)

    matches = repository.match_similar_themes(
        query_embedding=match_vec,
        match_threshold=title_threshold,
        match_count=5,
    )

    opp_cat = str(opp.get("category") or "").strip()
    matched_theme: dict[str, Any] | None = None
    matched_anchor_emb: list[float] | None = None

    for cand in matches:
        cand_title_emb = (
            cand.get("title_embedding")
            if isinstance(cand.get("title_embedding"), list)
            else None
        )
        if cand_title_emb is None and theme_title_embed_fn is not None:
            anchor_text = build_theme_anchor_text(
                str(cand.get("title") or ""), str(cand.get("summary") or "")
            )
            if anchor_text:
                lazy_emb = theme_title_embed_fn(anchor_text)
                if lazy_emb:
                    cand_title_emb = lazy_emb
                    cand["title_embedding"] = lazy_emb
                    try:
                        repository.update_problem_theme(
                            str(cand["id"]), {"title_embedding": lazy_emb}
                        )
                    except Exception:
                        pass

        if cand_title_emb is not None and len(cand_title_emb) == len(match_vec):
            title_sim = _cosine_similarity(match_vec, cand_title_emb)
        elif cand.get("title_similarity") is not None:
            title_sim = float(cand["title_similarity"])
        else:
            title_sim = float(cand.get("similarity") or 0.0)

        cand_cent_emb = (
            cand.get("centroid_embedding")
            if isinstance(cand.get("centroid_embedding"), list)
            else None
        )
        if cand_cent_emb is not None and len(cand_cent_emb) == len(match_vec):
            cent_sim = _cosine_similarity(match_vec, cand_cent_emb)
        elif cand.get("centroid_similarity") is not None:
            cent_sim = float(cand["centroid_similarity"])
        else:
            cent_sim = None

        theme_cat = str(cand.get("category") or "").strip()
        if opp_cat and theme_cat and opp_cat != theme_cat:
            req_title = min(0.95, title_threshold + cross_cat_bonus)
            req_cent = min(0.95, centroid_threshold + cross_cat_bonus)
        else:
            req_title = title_threshold
            req_cent = centroid_threshold

        # 双门槛：TitleSim 为主判定，CentSim 为辅助门槛，任一不过即拒绝归入
        if title_sim < req_title:
            continue
        if cent_sim is not None and cent_sim < req_cent:
            continue

        matched_theme = cand
        matched_anchor_emb = cand_title_emb
        break

    if matched_theme is not None:
        theme_id = str(matched_theme["id"])
        prev_status = str(matched_theme.get("status") or "emerging")
        prev_opp_count = int(matched_theme.get("opportunity_count") or 1)
        repository.set_opportunity_theme_id(opp_id, theme_id)

        member_opps = repository.list_opportunities_by_theme(theme_id, limit=100)
        if not any(str(m.get("id")) == opp_id for m in member_opps):
            member_opps.append(opp)

        metrics = compute_theme_metrics(
            member_opps, current_status=prev_status, now=now
        )
        new_centroid = blend_centroid_embedding(
            matched_theme.get("centroid_embedding"),
            match_vec,
            existing_count=prev_opp_count,
            anchor_vec=matched_anchor_emb,
            min_anchor_similarity=drift_floor,
        )
        update_payload: dict[str, Any] = {
            "evidence_count": metrics["evidence_count"],
            "opportunity_count": metrics["opportunity_count"],
            "source_platforms": metrics["source_platforms"],
            "paid_evidence_count": metrics["paid_evidence_count"],
            "recent_7d_count": metrics["recent_7d_count"],
            "evidence_score": metrics["evidence_score"],
            "avg_opportunity_score": metrics["avg_opportunity_score"],
            "max_personal_fit_score": metrics["max_personal_fit_score"],
            "theme_score": metrics["theme_score"],
            "status": metrics["status"],
            "last_seen_at": now.isoformat(),
        }
        if new_centroid is not None:
            update_payload["centroid_embedding"] = new_centroid

        updated_theme = repository.update_problem_theme(theme_id, update_payload) or matched_theme
        alert: dict[str, Any] | None = None
        if collect_alerts:
            if bool(updated_theme.get("is_watched")):
                alert = {
                    "alert_type": "watchlist_update",
                    "theme": updated_theme,
                    "trigger_opportunity": opp,
                    "reason": "你关注的 Watchlist 主题收到新的市场需求证据",
                }
            elif (
                prev_status != "accelerating" and metrics["status"] == "accelerating"
            ) or (
                metrics["status"] == "accelerating"
                and not _should_cooldown_alert(matched_theme, now)
            ):
                alert = {
                    "alert_type": "accelerating",
                    "theme": updated_theme,
                    "trigger_opportunity": opp,
                    "reason": (
                        f"已聚合 {metrics['evidence_count']} 条证据、"
                        f"覆盖 {len(metrics['source_platforms'])} 个独立平台，需求信号持续加速"
                    ),
                }
        return "updated", updated_theme, alert

    # 未命中已有主题 -> 新建独立主题（同时持久化统一的 title_embedding 与初始 centroid_embedding）
    metrics = compute_theme_metrics([opp], current_status="emerging", now=now)
    created_theme = repository.create_problem_theme(
        {
            "title": str(opp.get("title") or "未命名需求主题"),
            "summary": str(opp.get("pain_point_summary") or ""),
            "category": str(opp.get("category") or "早鸟新秀跟进"),
            "status": metrics["status"],
            "is_watched": False,
            "evidence_count": metrics["evidence_count"],
            "opportunity_count": metrics["opportunity_count"],
            "source_platforms": metrics["source_platforms"],
            "paid_evidence_count": metrics["paid_evidence_count"],
            "recent_7d_count": metrics["recent_7d_count"],
            "evidence_score": metrics["evidence_score"],
            "avg_opportunity_score": metrics["avg_opportunity_score"],
            "max_personal_fit_score": metrics["max_personal_fit_score"],
            "theme_score": metrics["theme_score"],
            "centroid_embedding": match_vec,
            "title_embedding": match_vec,
            "first_seen_at": opp.get("first_seen_at") or now.isoformat(),
            "last_seen_at": opp.get("last_seen_at") or now.isoformat(),
        }
    )
    theme_id = str(created_theme["id"])
    repository.set_opportunity_theme_id(opp_id, theme_id)

    alert = None
    if collect_alerts and (
        opp.get("quadrant") == "priority"
        or int(opp.get("total_score") or 0) >= settings.theme_first_seen_min_score
    ):
        alert = {
            "alert_type": "first_seen",
            "theme": created_theme,
            "trigger_opportunity": opp,
            "reason": (
                "双高必做象限新主题首现"
                if opp.get("quadrant") == "priority"
                else f"高分新主题首现（机会分 {opp.get('total_score', 0)}）"
            ),
        }
    return "created", created_theme, alert


def sync_themes_for_opportunities(
    created_opportunities: list[dict[str, Any]],
    merged_opportunity_ids: list[str],
    embeddings_by_opp_id: dict[str, list[float]],
    repository: BaseRepository,
    settings: Settings,
    *,
    title_embeddings_by_opp_id: dict[str, list[float]] | None = None,
    theme_title_embed_fn: Callable[[str], list[float] | None] | None = None,
) -> dict[str, Any]:
    """
    在阶段 2 评分与跨日去重完成后，将新增及升温机会聚合到需求主题并生成首现/加速/关注提醒。
    """
    now = datetime.now(timezone.utc)
    themes_created = 0
    themes_updated = 0
    alerts_by_theme: dict[str, dict[str, Any]] = {}

    for opp in created_opportunities:
        opp_id = str(opp.get("id") or "")
        if not opp_id:
            continue
        emb = embeddings_by_opp_id.get(opp_id)
        t_emb = (title_embeddings_by_opp_id or {}).get(opp_id)
        try:
            action, theme_row, alert = _attach_or_create_theme_for_opportunity(
                opp,
                emb,
                repository,
                settings,
                now=now,
                collect_alerts=True,
                title_embedding=t_emb,
                theme_title_embed_fn=theme_title_embed_fn,
            )
            if action == "unassigned" or theme_row is None:
                continue
            opp["theme_id"] = theme_row.get("id")
            if action == "created":
                themes_created += 1
            else:
                themes_updated += 1
            if alert and theme_row.get("id"):
                alerts_by_theme[str(theme_row["id"])] = alert
        except Exception as exc:
            logger.warning("机会 %s 聚类挂载主题失败（忽略继续）: %s", opp_id, exc)

    # 跨日语义去重命中的已有机会，如果已关联主题则刷新主题指标与加速状态
    for opp_id in dict.fromkeys(str(oid) for oid in merged_opportunity_ids if oid):
        try:
            opp = repository.get_opportunity_by_id(opp_id)
            if not opp or not opp.get("theme_id"):
                continue
            theme_id = str(opp["theme_id"])
            existing_theme = repository.get_problem_theme_by_id(theme_id)
            if not existing_theme or existing_theme.get("status") == "archived":
                continue
            prev_status = str(existing_theme.get("status") or "emerging")
            member_opps = repository.list_opportunities_by_theme(theme_id, limit=100)
            metrics = compute_theme_metrics(
                member_opps, current_status=prev_status, now=now
            )
            updated_theme = repository.update_problem_theme(
                theme_id,
                {
                    "evidence_count": metrics["evidence_count"],
                    "opportunity_count": metrics["opportunity_count"],
                    "source_platforms": metrics["source_platforms"],
                    "paid_evidence_count": metrics["paid_evidence_count"],
                    "recent_7d_count": metrics["recent_7d_count"],
                    "evidence_score": metrics["evidence_score"],
                    "avg_opportunity_score": metrics["avg_opportunity_score"],
                    "max_personal_fit_score": metrics["max_personal_fit_score"],
                    "theme_score": metrics["theme_score"],
                    "status": metrics["status"],
                    "last_seen_at": now.isoformat(),
                },
            )
            if updated_theme:
                themes_updated += 1
                if bool(updated_theme.get("is_watched")):
                    alerts_by_theme[theme_id] = {
                        "alert_type": "watchlist_update",
                        "theme": updated_theme,
                        "trigger_opportunity": opp,
                        "reason": "你关注的 Watchlist 主题收到跨源共振新证据",
                    }
                elif (
                    prev_status != "accelerating" and metrics["status"] == "accelerating"
                ) or (
                    metrics["status"] == "accelerating"
                    and not _should_cooldown_alert(existing_theme, now)
                ):
                    alerts_by_theme[theme_id] = {
                        "alert_type": "accelerating",
                        "theme": updated_theme,
                        "trigger_opportunity": opp,
                        "reason": (
                            f"跨源归并新证据后达 {metrics['evidence_count']} 条"
                            f"（{len(metrics['source_platforms'])} 个平台）"
                        ),
                    }
        except Exception as exc:
            logger.warning("归并机会 %s 刷新主题指标失败（忽略继续）: %s", opp_id, exc)

    return {
        "themes_created": themes_created,
        "themes_updated": themes_updated,
        "alerts": list(alerts_by_theme.values()),
    }


def rebuild_themes_from_history(
    repository: BaseRepository,
    settings: Settings,
    *,
    days: int = 90,
    limit: int = 200,
    title_embeddings_by_opp_id: dict[str, list[float]] | None = None,
) -> dict[str, Any]:
    """将历史尚未挂载 theme_id 的存量机会按时间顺序聚合成需求主题。"""
    now = datetime.now(timezone.utc)
    recent_opps = repository.list_recent_opportunities_with_embeddings(
        days=days, limit=limit
    )
    unassigned = [o for o in recent_opps if not o.get("theme_id")]
    unassigned.sort(key=lambda o: str(o.get("first_seen_at") or o.get("last_seen_at") or ""))

    created = 0
    updated = 0
    processed = 0
    for opp in unassigned:
        opp_id = str(opp.get("id") or "")
        if not opp_id:
            continue
        emb = opp.get("embedding") if isinstance(opp.get("embedding"), list) else None
        t_emb = (title_embeddings_by_opp_id or {}).get(opp_id)
        if t_emb is None and isinstance(opp.get("title_embedding"), list):
            t_emb = opp["title_embedding"]
        action, _, _ = _attach_or_create_theme_for_opportunity(
            opp,
            emb,
            repository,
            settings,
            now=now,
            collect_alerts=False,
            title_embedding=t_emb,
        )
        if action == "unassigned":
            continue
        processed += 1
        if action == "created":
            created += 1
        else:
            updated += 1

    return {
        "processed": processed,
        "themes_created": created,
        "themes_updated": updated,
    }


def build_theme_evidence_timeline(
    opportunities: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """把同一主题下所有机会的跨平台 evidence_urls 聚合成去重时间线。"""
    timeline: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for opp in opportunities:
        opp_id = str(opp.get("id") or "")
        opp_title = str(opp.get("title") or "")
        for ev in opp.get("evidence_urls") or []:
            if not isinstance(ev, dict):
                continue
            url = str(ev.get("url") or "").strip()
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            timeline.append(
                {
                    "platform": ev.get("platform") or "unknown",
                    "url": url,
                    "title": ev.get("title") or opp_title,
                    "seen_at": ev.get("seen_at") or opp.get("last_seen_at"),
                    "opportunity_id": opp_id,
                    "opportunity_title": opp_title,
                }
            )
    timeline.sort(key=lambda item: str(item.get("seen_at") or ""), reverse=True)
    return timeline
