from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone
from typing import Any

from api.schemas import OpportunityCreateRequest, OpportunityEvidenceItem
from config.founder_profile import (
    format_founder_profile_for_scorer,
    normalize_founder_profile,
)
from config.settings import Settings
from db.repository import BaseRepository
from pipeline.dedup import DedupCandidate
from pipeline.enricher import enrich_candidate_signal, format_enrichment_for_scorer
from pipeline.llm_client import LLMClient, is_primarily_non_chinese
from pipeline.notifier import Notifier
from pipeline.scorer import (
    _apply_deterministic_card_caps,
    format_dynamic_feedback_examples,
    format_negative_samples,
    format_preference_profile,
    score_single_candidate,
)
from pipeline.themes import build_theme_anchor_text, sync_themes_for_opportunities
from pipeline.triage import TriageResult, TriagedSignal

logger = logging.getLogger("opportunity_radar.opportunity_service")

DEFAULT_MANUAL_TOTAL_SCORE = 0
DEFAULT_MANUAL_CATEGORY = "细分场景工具"
DEFAULT_MANUAL_KIND = "tool_product"
DEFAULT_MANUAL_PLATFORM = "mcp"
UNSCORED_TAG = "unscored"

OPTIONAL_SUMMARY_FIELDS: frozenset[str] = frozenset(
    {
        "category",
        "opportunity_track",
        "target_audience",
        "monetization_model",
        "mvp_action",
        "acquisition_channel",
        "risks_and_traps",
        "core_evidence",
        "tags",
        "source_platforms",
        "validation_outcome",
        "deep_dive_status",
        "theme_id",
        "first_seen_at",
        "user_notes",
        "scores",
        "unscored",
        "pain_point_summary",
    }
)

MUTATION_SUMMARY_FIELDS: list[str] = [
    "category",
    "opportunity_track",
    "tags",
    "source_platforms",
    "validation_outcome",
    "theme_id",
    "unscored",
]

OPTIONAL_THEME_SUMMARY_FIELDS: frozenset[str] = frozenset(
    {
        "is_watched",
        "watch_notes",
        "evidence_count",
        "source_platforms",
        "first_seen_at",
        "summary",
        "summary_full",
        "avg_opportunity_score",
        "max_personal_fit_score",
    }
)

_EN_SEARCH_STOPWORDS: frozenset[str] = frozenset(
    {
        "to", "for", "the", "and", "with", "from", "into", "that", "this", "your", "our",
        "online", "free", "auto", "based",
        "generator", "checker", "maker", "builder", "finder", "helper", "service", "solution",
    }
)
_ZH_SEARCH_STOPWORDS: frozenset[str] = frozenset(
    {
        "服务", "生成", "生成器", "检测", "检查", "制作", "方案", "网页", "在线", "免费",
    }
)
_ASCII_TOKEN_RE = re.compile(r"[a-z0-9]{2,}", re.IGNORECASE)
_CJK_CHUNK_RE = re.compile(r"[\u4e00-\u9fff]+")
_ZH_PARTICLE_SPLIT_RE = re.compile(r"[的与和转把给做成在用将为到并及或之]+")


def extract_search_keywords(
    query: str,
    expanded_info: dict[str, Any] | None = None,
    *,
    settings: Settings | None = None,
    max_keywords: int = 10,
) -> list[str]:
    """从原始查询与双语扩展结果中提取关键词（核心词优先于泛词，避免泛词挤出核心词）。"""
    generic_set = (
        settings.search_generic_keyword_set if settings is not None else frozenset()
    )
    core_keywords: list[str] = []
    generic_keywords: list[str] = []
    seen: set[str] = set()

    def _add(raw_kw: str) -> None:
        kw = str(raw_kw or "").strip().lower()
        if not kw or kw in seen:
            return
        if kw in _EN_SEARCH_STOPWORDS or kw in _ZH_SEARCH_STOPWORDS:
            return
        if len(kw) < 2 and not ("\u4e00" <= kw <= "\u9fff"):
            return
        seen.add(kw)
        if kw in generic_set:
            generic_keywords.append(kw)
        else:
            core_keywords.append(kw)

    # 1. 原始查询中的英文/数字词（如 pdf, anki, gsc, shopify）
    for tok in _ASCII_TOKEN_RE.findall(query or ""):
        _add(tok)

    # 2. 原始查询中的中文词（按常见连接虚词切分）
    for chunk in _CJK_CHUNK_RE.findall(query or ""):
        for part in _ZH_PARTICLE_SPLIT_RE.split(chunk):
            if len(part) >= 2:
                _add(part)

    # 3. 英文双语扩展输出的中文关键词
    if isinstance(expanded_info, dict):
        for kw in expanded_info.get("zh_keywords") or []:
            kw_s = str(kw or "").strip()
            if not kw_s:
                continue
            _add(kw_s)
            for tok in _ASCII_TOKEN_RE.findall(kw_s):
                _add(tok)
            for chunk in _CJK_CHUNK_RE.findall(kw_s):
                for part in _ZH_PARTICLE_SPLIT_RE.split(chunk):
                    if 2 <= len(part) <= 6:
                        _add(part)

    return (core_keywords + generic_keywords)[:max_keywords]


def compute_keyword_boost(
    opp: dict[str, Any],
    keywords: list[str],
    settings: Settings,
) -> tuple[float, list[str], list[str]]:
    """
    计算单个机会对关键词列表的精确命中加权：
    同一关键词按最高优先级位置计分一次（title > tags > pain_point_summary）；
    区分核心词（1.0x）与泛词（search_generic_keyword_multiplier，默认 0.25x），总量封顶 max_boost。
    返回 (boost_value, matched_keywords, matched_locations)。
    """
    if not keywords:
        return 0.0, [], []

    title_text = str(opp.get("title") or "").lower()
    tags_text = " ".join(str(t or "") for t in (opp.get("tags") or [])).lower()
    summary_text = str(opp.get("pain_point_summary") or "").lower()

    generic_set = settings.search_generic_keyword_set
    generic_mult = max(0.0, float(settings.search_generic_keyword_multiplier))
    w_title = float(settings.search_keyword_title_boost)
    w_tag = float(settings.search_keyword_tag_boost)
    w_summary = float(settings.search_keyword_summary_boost)
    w_cap = float(settings.search_keyword_max_boost)

    total = 0.0
    hits: list[str] = []
    locs: list[str] = []
    for kw in keywords:
        if kw in title_text:
            field, base_w = "title", w_title
        elif kw in tags_text:
            field, base_w = "tag", w_tag
        elif kw in summary_text:
            field, base_w = "summary", w_summary
        else:
            continue
        is_generic = kw in generic_set
        mult = generic_mult if is_generic else 1.0
        w = round(base_w * mult, 4)
        if w <= 0:
            continue
        kind_label = "generic" if is_generic else "core"
        total += w
        hits.append(kw)
        locs.append(f"{kind_label}:{field}:{kw}(+{w:.3f})")

    boost = round(min(w_cap, total), 4)
    return boost, hits, locs


def compute_composite_score(opp: dict[str, Any]) -> float | None:
    """计算综合分（市场总分 60% + 个人适配分 40%），与 repository 排序口径一致。"""
    raw_total = opp.get("total_score")
    fit = opp.get("personal_fit_score")
    if raw_total is None and fit is None:
        return None
    total = float(raw_total or 0)
    if fit is None:
        return round(total, 2)
    return round(total * 0.6 + float(fit) * 0.4, 2)


def is_opportunity_unscored(opp: dict[str, Any]) -> bool:
    """判断一条机会是否带有 unscored 标签（未评分直写条目）。"""
    return any(
        str(t).strip().lower() == UNSCORED_TAG for t in (opp.get("tags") or [])
    )


def _truncate_text(value: Any, max_chars: int = 80) -> str | None:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    if len(text) <= max_chars:
        return text
    if max_chars <= 1:
        return text[:max_chars]
    return text[: max_chars - 1].rstrip() + "…"


def strip_embedding(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    cleaned = dict(row)
    cleaned.pop("embedding", None)
    cleaned.pop("title_embedding", None)
    cleaned.pop("centroid_embedding", None)
    return cleaned


def load_founder_profile(repository: BaseRepository) -> dict[str, Any]:
    raw_setting = repository.get_app_setting("founder_profile")
    raw_val = (
        raw_setting.get("value_json")
        if isinstance(raw_setting, dict)
        else None
    )
    return normalize_founder_profile(raw_val if isinstance(raw_val, dict) else None)


def _slugify_source(value: str | None, fallback: str = DEFAULT_MANUAL_PLATFORM) -> str:
    raw = (value or "").strip().lower()
    if not raw:
        return fallback
    cleaned = re.sub(r"[^a-z0-9_\-]+", "_", raw).strip("_-")
    return cleaned[:48] or fallback


def _normalize_tags(
    tags: list[str],
    source_tag: str,
    *,
    exclude_tags: set[str] | None = None,
) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    excluded = {t.strip().lower() for t in (exclude_tags or set()) if t.strip()}
    for raw in [*tags, source_tag]:
        cleaned = str(raw or "").strip()
        if not cleaned:
            continue
        key = cleaned.lower()
        if key in excluded:
            continue
        if key not in seen:
            seen.add(key)
            result.append(cleaned[:64])
    return result


def _normalize_evidence_urls(
    items: list[OpportunityEvidenceItem | str],
    *,
    default_platform: str,
    default_title: str,
    seen_at: str,
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for item in items:
        if isinstance(item, str):
            url = item.strip()
            title = default_title
            platform = default_platform
        elif isinstance(item, OpportunityEvidenceItem):
            url = item.url.strip()
            title = (item.title or default_title).strip()
            platform = _slugify_source(item.platform, fallback=default_platform)
        elif isinstance(item, dict):
            url = str(item.get("url") or "").strip()
            title = str(item.get("title") or default_title).strip()
            platform = _slugify_source(item.get("platform"), fallback=default_platform)
        else:
            continue
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        normalized.append(
            {
                "platform": platform,
                "url": url,
                "title": title,
                "seen_at": seen_at,
            }
        )
    return normalized


def _parse_iso_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _format_compact_iso_utc(value: Any) -> Any:
    """将时间格式化为秒级精度的标准 RFC3339 UTC（YYYY-MM-DDTHH:MM:SSZ），减少列表冗余微秒字节。"""
    if value is None:
        return None
    parsed = _parse_iso_datetime(value)
    if parsed is None:
        return value
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def compute_today_spend_usd(repository: BaseRepository) -> float:
    try:
        runs = repository.list_pipeline_runs(limit=30)
    except Exception:
        return 0.0
    today_date = datetime.now(timezone.utc).date()
    total = 0.0
    for run in runs:
        started = _parse_iso_datetime(run.get("started_at"))
        if started and started.astimezone(timezone.utc).date() == today_date:
            total += float(run.get("estimated_cost_usd") or 0.0)
    return round(total, 4)


def serialize_opportunity_summary(
    opp: dict[str, Any],
    *,
    fields: list[str] | None = None,
    pain_point_max_chars: int = 80,
) -> dict[str, Any]:
    """分层裁剪后的机会精简摘要字段（默认 12 个核心字段，pain_point_summary 截断至 ≤80 字）。"""
    card_v2 = opp.get("card_v2_json")
    evidence_tier = (
        card_v2.get("evidence_tier") if isinstance(card_v2, dict) else None
    )
    requested = {
        str(f).strip()
        for f in (fields or [])
        if str(f).strip() in OPTIONAL_SUMMARY_FIELDS
    }
    unscored = is_opportunity_unscored(opp)

    pain_point_value = (
        opp.get("pain_point_summary")
        if "pain_point_summary" in requested
        else _truncate_text(opp.get("pain_point_summary"), pain_point_max_chars)
    )

    summary: dict[str, Any] = {
        "id": str(opp.get("id") or ""),
        "title": opp.get("title"),
        "total_score": opp.get("total_score"),
        "personal_fit_score": opp.get("personal_fit_score"),
        "composite_score": compute_composite_score(opp),
        "quadrant": opp.get("quadrant"),
        "evidence_tier": evidence_tier,
        "opportunity_kind": opp.get("opportunity_kind") or DEFAULT_MANUAL_KIND,
        "user_feedback": opp.get("user_feedback") or "unreviewed",
        "workflow_stage": opp.get("workflow_stage") or "inbox",
        "mention_count": int(opp.get("mention_count") or 1),
        "last_seen_at": _format_compact_iso_utc(opp.get("last_seen_at")),
        "pain_point_summary": pain_point_value,
    }
    if "similarity" in opp and opp["similarity"] is not None:
        summary["similarity"] = round(float(opp["similarity"]), 4)
    if "hybrid_score" in opp and opp["hybrid_score"] is not None:
        summary["hybrid_score"] = round(float(opp["hybrid_score"]), 4)
    if opp.get("keyword_hits"):
        summary["keyword_hits"] = list(opp["keyword_hits"])
    if opp.get("match_reason"):
        summary["match_reason"] = str(opp["match_reason"])
    if unscored or "unscored" in requested:
        summary["unscored"] = unscored

    for field in requested:
        if field in ("pain_point_summary", "unscored"):
            continue
        if field in ("tags", "source_platforms"):
            summary[field] = list(opp.get(field) or [])
        elif field == "theme_id":
            summary[field] = str(opp["theme_id"]) if opp.get("theme_id") else None
        elif field == "validation_outcome":
            summary[field] = opp.get("validation_outcome") or "none"
        elif field == "deep_dive_status":
            summary[field] = opp.get("deep_dive_status") or "none"
        else:
            summary[field] = opp.get(field)
    return summary


def serialize_theme_summary(
    theme: dict[str, Any],
    *,
    fields: list[str] | None = None,
    summary_max_chars: int = 80,
    full: bool = False,
) -> dict[str, Any]:
    """
    主题序列化：
    - 默认（full=False）返回 10 个核心字段（不含 summary）；传 fields=["summary"] 返回 ≤80 字截断版，fields=["summary_full"] 返回全文，也可按需索取其他白名单字段。
    - full=True（供 get_theme 使用）保留全部字段与完整 summary。
    """
    if full:
        return {
            "id": str(theme.get("id") or ""),
            "title": theme.get("title"),
            "summary": theme.get("summary"),
            "category": theme.get("category"),
            "status": theme.get("status"),
            "is_watched": bool(theme.get("is_watched")),
            "watch_notes": theme.get("watch_notes"),
            "theme_score": theme.get("theme_score"),
            "evidence_score": theme.get("evidence_score"),
            "evidence_count": theme.get("evidence_count"),
            "opportunity_count": theme.get("opportunity_count"),
            "recent_7d_count": theme.get("recent_7d_count"),
            "paid_evidence_count": theme.get("paid_evidence_count"),
            "avg_opportunity_score": theme.get("avg_opportunity_score"),
            "max_personal_fit_score": theme.get("max_personal_fit_score"),
            "source_platforms": list(theme.get("source_platforms") or []),
            "first_seen_at": theme.get("first_seen_at"),
            "last_seen_at": theme.get("last_seen_at"),
        }

    requested = {
        str(f).strip()
        for f in (fields or [])
        if str(f).strip() in OPTIONAL_THEME_SUMMARY_FIELDS
    }
    out: dict[str, Any] = {
        "id": str(theme.get("id") or ""),
        "title": theme.get("title"),
        "category": theme.get("category"),
        "status": theme.get("status"),
        "theme_score": theme.get("theme_score"),
        "evidence_score": theme.get("evidence_score"),
        "opportunity_count": theme.get("opportunity_count"),
        "recent_7d_count": theme.get("recent_7d_count"),
        "paid_evidence_count": theme.get("paid_evidence_count"),
        "last_seen_at": _format_compact_iso_utc(theme.get("last_seen_at")),
    }
    if "summary_full" in requested:
        out["summary"] = theme.get("summary")
    elif "summary" in requested:
        out["summary"] = _truncate_text(theme.get("summary"), summary_max_chars)
    for field in requested:
        if field in ("summary", "summary_full"):
            continue
        if field == "is_watched":
            out[field] = bool(theme.get("is_watched"))
        elif field == "source_platforms":
            out[field] = list(theme.get("source_platforms") or [])
        else:
            out[field] = theme.get(field)
    return out


def serialize_opportunity_detail(
    opp: dict[str, Any],
    *,
    linked_signals: list[dict[str, Any]] | None = None,
    latest_report: dict[str, Any] | None = None,
    theme: dict[str, Any] | None = None,
    include_enrichment: bool = False,
) -> dict[str, Any]:
    detail = strip_embedding(opp) or {}
    detail["has_enrichment"] = bool(opp.get("enrichment_json"))
    if not include_enrichment:
        detail.pop("enrichment_json", None)
    signals_compact = [
        {
            "id": str(sig.get("id") or ""),
            "title": sig.get("title"),
            "url": sig.get("url"),
            "source_platform": sig.get("source_platform"),
            "source_name": sig.get("source_name"),
            "triage_core_evidence": sig.get("triage_core_evidence"),
            "fetched_at": sig.get("fetched_at"),
        }
        for sig in (linked_signals or [])[:12]
    ]
    report_summary: dict[str, Any] | None = None
    if latest_report:
        report_summary = {
            "id": str(latest_report.get("id") or ""),
            "version": latest_report.get("version"),
            "verdict": latest_report.get("verdict"),
            "executive_summary": latest_report.get("executive_summary"),
            "created_at": latest_report.get("created_at"),
            "has_full_report": True,
        }
    detail["linked_signals"] = signals_compact
    detail["latest_report_summary"] = report_summary
    detail["theme"] = serialize_theme_summary(theme) if theme else None
    detail["unscored"] = is_opportunity_unscored(opp)
    return detail


async def semantic_search_opportunities_service(
    *,
    query: str,
    repository: BaseRepository,
    settings: Settings,
    llm_client: LLMClient,
    threshold: float = 0.65,
    lookback_days: int = 90,
    limit: int = 10,
    fields: list[str] | None = None,
    compact_summary: bool = True,
) -> dict[str, Any]:
    """
    共享语义搜索服务（供 MCP search_opportunities 与 REST semantic-search 共用）：
    1. 若检测到英文/非中文查询，自动做轻量双语扩展（受每日预算保护），并行生成原词与中文扩展向量。
    2. 按相似度合并去重（保留每个机会的最高相似度）。
    3. 若 0 结果且 threshold > 0.45，按 0.55 -> 0.45 逐步放宽阈值重试，并在返回中标注 relaxed_threshold。
    """
    clean_query = (query or "").strip()
    if not clean_query:
        raise ValueError("q must be a non-empty search query")

    safe_threshold = max(0.1, min(float(threshold), 0.99))
    safe_days = max(1, min(int(lookback_days), 365))
    safe_limit = max(1, min(int(limit), 30))

    expanded_info: dict[str, Any] | None = None
    expanded_text = ""
    if is_primarily_non_chinese(clean_query) and hasattr(llm_client, "expand_bilingual_query"):
        budget_ok = True
        if settings.daily_budget_usd > 0:
            today_spend = await asyncio.to_thread(compute_today_spend_usd, repository)
            if today_spend >= settings.daily_budget_usd:
                budget_ok = False
        if budget_ok:
            try:
                expanded_info = await llm_client.expand_bilingual_query(clean_query)
            except Exception as exc:
                logger.warning("语义搜索双语扩展异常（忽略继续原词检索）: %s", exc)
            if isinstance(expanded_info, dict):
                expanded_text = str(expanded_info.get("expanded_text") or "").strip()

    if expanded_text:
        embeddings = list(
            await asyncio.gather(
                llm_client.embed(clean_query),
                llm_client.embed(expanded_text),
            )
        )
    else:
        embeddings = [await llm_client.embed(clean_query)]

    valid_embeddings = [e for e in embeddings if e]
    core_keywords = extract_search_keywords(clean_query, expanded_info, settings=settings)
    max_boost = float(settings.search_keyword_max_boost)
    pool_limit = min(50, max(safe_limit * 3, 20))

    def _hybrid_search_at_threshold(t: float) -> list[dict[str, Any]]:
        recall_threshold = max(0.25, t - max_boost)
        best_by_id: dict[str, dict[str, Any]] = {}
        for emb in valid_embeddings:
            rows = repository.match_similar_opportunities(
                query_embedding=emb,
                match_threshold=recall_threshold,
                lookback_days=safe_days,
                match_count=pool_limit,
            )
            for m in rows:
                oid = str(m.get("id") or "")
                if not oid:
                    continue
                sim = float(m.get("similarity") or 0.0)
                prev = best_by_id.get(oid)
                if prev is None or sim > float(prev.get("similarity") or 0.0):
                    best_by_id[oid] = m

        ranked: list[dict[str, Any]] = []
        for oid, m in best_by_id.items():
            opp = repository.get_opportunity_by_id(oid)
            if not opp:
                continue
            vec_sim = round(float(m.get("similarity") or 0.0), 4)
            boost, kw_hits, kw_locs = compute_keyword_boost(opp, core_keywords, settings)
            hybrid_score = round(min(1.0, vec_sim + boost), 4)
            if vec_sim < t and hybrid_score < t:
                continue
            if boost > 0:
                reason = f"vector={vec_sim:.3f} + keyword(+{boost:.3f}: {','.join(kw_locs)}) = {hybrid_score:.3f}"
            else:
                reason = f"vector={vec_sim:.3f}"
            ranked.append(
                {
                    "opp": opp,
                    "similarity": vec_sim,
                    "hybrid_score": hybrid_score,
                    "keyword_hits": kw_hits,
                    "match_reason": reason,
                }
            )

        ranked.sort(
            key=lambda r: (r["hybrid_score"], r["similarity"]),
            reverse=True,
        )
        return ranked[:safe_limit]

    ranked_hits = await asyncio.to_thread(_hybrid_search_at_threshold, safe_threshold)
    relaxed_threshold = False
    effective_threshold = safe_threshold

    if not ranked_hits and safe_threshold > 0.45:
        fallback_steps = [t for t in (0.55, 0.45) if t < safe_threshold]
        for step_t in fallback_steps:
            step_hits = await asyncio.to_thread(_hybrid_search_at_threshold, step_t)
            effective_threshold = step_t
            relaxed_threshold = True
            if step_hits:
                ranked_hits = step_hits
                break

    items: list[dict[str, Any]] = []
    for entry in ranked_hits:
        opp = entry["opp"]
        row = {
            **opp,
            "similarity": entry["similarity"],
            "hybrid_score": entry["hybrid_score"],
            "keyword_hits": entry["keyword_hits"],
            "match_reason": entry["match_reason"],
        }
        if compact_summary:
            items.append(serialize_opportunity_summary(row, fields=fields))
        else:
            cleaned = strip_embedding(row) or {}
            cleaned["similarity"] = entry["similarity"]
            cleaned["hybrid_score"] = entry["hybrid_score"]
            if entry["keyword_hits"]:
                cleaned["keyword_hits"] = entry["keyword_hits"]
            cleaned["match_reason"] = entry["match_reason"]
            cleaned["unscored"] = is_opportunity_unscored(opp)
            items.append(cleaned)

    result: dict[str, Any] = {
        "query": clean_query,
        "items": items,
        "total": len(items),
        "relaxed_threshold": relaxed_threshold,
        "effective_threshold": effective_threshold,
    }
    if expanded_text:
        result["expanded_query"] = expanded_text
    return result


def _build_scoring_raw_content(payload: OpportunityCreateRequest) -> str:
    sections = [
        f"Title: {payload.title.strip()}",
        f"Pain Point Summary: {payload.pain_point_summary.strip()}",
    ]
    if payload.core_evidence:
        sections.append(f"Core Evidence: {payload.core_evidence.strip()}")
    if payload.target_audience:
        sections.append(f"Target Audience: {payload.target_audience.strip()}")
    if payload.monetization_model:
        sections.append(f"Monetization Model: {payload.monetization_model.strip()}")
    if payload.mvp_action:
        sections.append(f"MVP Action: {payload.mvp_action.strip()}")
    if payload.acquisition_channel:
        sections.append(f"Acquisition Channel: {payload.acquisition_channel.strip()}")
    if payload.risks_and_traps:
        sections.append(f"Risks and Traps: {payload.risks_and_traps.strip()}")
    if payload.user_notes:
        sections.append(f"Agent Notes: {payload.user_notes.strip()}")
    return "\n".join(sections)


async def create_or_merge_opportunity(
    payload: OpportunityCreateRequest,
    *,
    repository: BaseRepository,
    settings: Settings,
    llm_client: LLMClient | None = None,
    notifier: Notifier | None = None,
) -> dict[str, Any]:
    """
    共享机会录入服务（供 REST POST /api/opportunities 与 MCP add_opportunity 共用）：
    1. 计算向量，并在近 N 天（默认 90 天）内执行语义查重合并（force_create=True 可跳过）。
    2. 支持直写模式（默认，仅 title + pain_point_summary 必填）或 auto_score=True 同步调用 Scorer LLM。
    3. 自动同步需求主题（problem_themes），默认不发 Telegram 推送（notify_telegram=True 时发送）。
    """
    now_iso = datetime.now(timezone.utc).isoformat()
    title = payload.title.strip()
    pain_point = payload.pain_point_summary.strip()
    core_evidence = (payload.core_evidence or pain_point).strip()

    resolved_client = _slugify_source(
        payload.source_client,
        fallback=_slugify_source(payload.source_platform, fallback=DEFAULT_MANUAL_PLATFORM),
    )
    resolved_platform = _slugify_source(
        payload.source_platform,
        fallback=resolved_client,
    )
    source_tag = f"source:{resolved_client}"
    merged_tags = _normalize_tags(payload.tags, source_tag)
    evidence_urls = _normalize_evidence_urls(
        payload.evidence_urls,
        default_platform=resolved_platform,
        default_title=title,
        seen_at=now_iso,
    )
    lookback_days = int(
        payload.dedup_lookback_days or settings.mcp_dedup_lookback_days or 90
    )

    llm = llm_client or LLMClient(settings)
    embedding: list[float] | None = None
    embed_parts: list[str] = []
    for part in (title, pain_point, core_evidence):
        if part and part not in embed_parts:
            embed_parts.append(part)
    embed_text = "\n".join(embed_parts)
    try:
        embedding = await llm.embed(embed_text)
    except Exception as exc:
        logger.warning("手动/MCP 机会生成向量失败（降级无向量入库）: %s", exc)

    # 1. 语义查重合并（近 90 天，沿用 similarity_threshold=0.88）
    if not payload.force_create and embedding:
        matches = await asyncio.to_thread(
            repository.match_similar_opportunities,
            query_embedding=embedding,
            match_threshold=settings.similarity_threshold,
            lookback_days=lookback_days,
            match_count=3,
        )
        if matches:
            top = matches[0]
            opp_id = str(top["id"])
            primary_evidence = (
                evidence_urls[0]
                if evidence_urls
                else {
                    "platform": resolved_platform,
                    "url": "",
                    "title": title,
                    "seen_at": now_iso,
                }
            )
            await asyncio.to_thread(
                repository.merge_into_opportunity,
                opp_id,
                primary_evidence,
                resolved_platform,
            )
            # 若存在多条额外 URL，补写进 evidence_urls 而不重复递增 mention_count
            if len(evidence_urls) > 1:
                current = await asyncio.to_thread(repository.get_opportunity_by_id, opp_id)
                if current is not None:
                    existing_urls = list(current.get("evidence_urls") or [])
                    seen_set = {e.get("url") for e in existing_urls if isinstance(e, dict)}
                    for extra in evidence_urls[1:]:
                        if extra["url"] not in seen_set:
                            existing_urls.append(extra)
                            seen_set.add(extra["url"])
                    # InMemory/Postgres 中额外证据通过 notes 或直接返回；主证据已落库

            theme_sync = await asyncio.to_thread(
                sync_themes_for_opportunities,
                [],
                [opp_id],
                {},
                repository,
                settings,
            )
            merged_opp = await asyncio.to_thread(repository.get_opportunity_by_id, opp_id)
            return {
                "action": "merged",
                "opportunity": strip_embedding(merged_opp),
                "merged_from_similarity": round(float(top.get("similarity") or 0.0), 4),
                "similar_matches": [
                    {
                        "id": str(m.get("id") or ""),
                        "title": m.get("title"),
                        "total_score": m.get("total_score"),
                        "similarity": round(float(m.get("similarity") or 0.0), 4),
                    }
                    for m in matches
                ],
                "auto_scored": False,
                "auto_score_error": None,
                "budget_blocked": False,
                "theme_sync": {
                    "themes_created": theme_sync.get("themes_created", 0),
                    "themes_updated": theme_sync.get("themes_updated", 0),
                },
                "telegram_notified": False,
            }

    # 2. 构造新机会数据（默认直写未评分 total_score=0 + unscored 标签，可选 auto_score=True 同步调用 Scorer）
    auto_scored = False
    auto_score_error: str | None = None
    budget_blocked = False
    is_unscored = payload.total_score is None

    opp_payload: dict[str, Any] = {
        "title": title,
        "category": (payload.category or DEFAULT_MANUAL_CATEGORY).strip(),
        "opportunity_kind": payload.opportunity_kind or DEFAULT_MANUAL_KIND,
        "opportunity_track": payload.opportunity_track,
        "total_score": (
            int(payload.total_score)
            if payload.total_score is not None
            else DEFAULT_MANUAL_TOTAL_SCORE
        ),
        "raw_total_score": (
            int(payload.total_score)
            if payload.total_score is not None
            else DEFAULT_MANUAL_TOTAL_SCORE
        ),
        "score_cap_reason": None,
        "free_counterpart_checked_at": None,
        "scores": dict(payload.scores) if payload.scores else {},
        "personal_fit_score": None,
        "target_audience": (
            payload.target_audience or "待进一步明确的目标用户"
        ).strip(),
        "pain_point_summary": pain_point,
        "monetization_model": (
            payload.monetization_model or "待验证变现模式"
        ).strip(),
        "mvp_action": (
            payload.mvp_action or "基于当前痛点快速构建最小可行原型并验证付费意愿"
        ).strip(),
        "acquisition_channel": (
            payload.acquisition_channel or "待补充冷启动获客渠道"
        ).strip(),
        "risks_and_traps": (
            payload.risks_and_traps or "由外部 Agent 录入，需进一步核验市场需求与竞品壁垒"
        ).strip(),
        "tags": merged_tags,
        "core_evidence": core_evidence,
        "evidence_urls": evidence_urls,
        "source_platforms": [resolved_platform],
        "mention_count": 1,
        "embedding": embedding,
        "card_v2_json": payload.card_v2,
    }

    if payload.auto_score:
        today_spend = await asyncio.to_thread(compute_today_spend_usd, repository)
        if settings.daily_budget_usd > 0 and today_spend >= settings.daily_budget_usd:
            budget_blocked = True
            auto_score_error = (
                f"今日累计花费已达 ${today_spend:.4f} >= DAILY_BUDGET_USD "
                f"${settings.daily_budget_usd:.2f}，已跳过 auto_score 并按直写模式入库。"
            )
            logger.warning("%s", auto_score_error)
        else:
            try:
                neg_samples = await asyncio.to_thread(
                    repository.get_recent_negative_samples,
                    lookback_days=settings.negative_sample_days,
                    limit=settings.negative_sample_limit,
                )
                pref_profile = await asyncio.to_thread(
                    repository.get_preference_profile, "default"
                )
                founder_profile = await asyncio.to_thread(
                    load_founder_profile, repository
                )
                pos_matches: list[dict[str, Any]] = []
                neg_matches: list[dict[str, Any]] = []
                if embedding:
                    try:
                        pos_matches = await asyncio.to_thread(
                            repository.get_feedback_examples_by_embedding,
                            query_embedding=embedding,
                            feedback="starred",
                            match_threshold=0.68,
                            limit=2,
                        )
                        neg_matches = await asyncio.to_thread(
                            repository.get_feedback_examples_by_embedding,
                            query_embedding=embedding,
                            feedback="dismissed",
                            match_threshold=0.68,
                            limit=2,
                        )
                    except Exception:
                        pass

                primary_url = evidence_urls[0]["url"] if evidence_urls else ""
                synthetic_signal = {
                    "id": "mcp-manual",
                    "source_platform": resolved_platform,
                    "source_name": f"mcp_{resolved_client}",
                    "url": primary_url,
                    "title": title,
                    "raw_content": _build_scoring_raw_content(payload),
                    "engagement_meta": {},
                }
                triaged = TriagedSignal(
                    raw_signal=synthetic_signal,
                    triage=TriageResult.model_validate(
                        {
                            "pass": True,
                            "signal_type": "付费痛点",
                            "core_evidence": core_evidence,
                            "reject_reason": None,
                        }
                    ),
                )
                cand = DedupCandidate(triaged=triaged, embedding=embedding or [])
                enrichment_data: dict[str, Any] | None = None
                enrichment_text = ""
                if (
                    settings.enable_pre_score_enrichment
                    and isinstance(llm, LLMClient)
                ):
                    try:
                        enrichment_data = await enrich_candidate_signal(
                            synthetic_signal,
                            core_evidence,
                            serper_api_key=settings.serper_api_key,
                            enable_crux=settings.enable_crux_lookup,
                            crux_cache_dir=settings.crux_cache_dir,
                        )
                        enrichment_text = format_enrichment_for_scorer(enrichment_data)
                    except Exception as enr_exc:
                        logger.warning("auto_score 前置免费对面检索降级: %s", enr_exc)
                card = await score_single_candidate(
                    cand,
                    llm,
                    settings,
                    negative_samples_text=format_negative_samples(neg_samples),
                    preference_profile_text=format_preference_profile(pref_profile),
                    dynamic_examples_text=format_dynamic_feedback_examples(
                        pos_matches, neg_matches
                    ),
                    founder_profile_text=format_founder_profile_for_scorer(
                        founder_profile
                    ),
                    enrichment_text=enrichment_text,
                )
                if card.card_v2 is not None:
                    rev_proof = (
                        enrichment_data.get("revenue_proof")
                        if isinstance(enrichment_data, dict)
                        else None
                    )
                    fcs_data = (
                        enrichment_data.get("free_counterpart_search")
                        if isinstance(enrichment_data, dict)
                        else None
                    )
                    probed_list = (
                        (enrichment_data.get("free_alternatives_probed") or [])
                        if isinstance(enrichment_data, dict)
                        else []
                    )
                    _apply_deterministic_card_caps(
                        card,
                        has_web_paid_competitor=bool(
                            isinstance(rev_proof, dict) and rev_proof.get("has_web_paid_competitor")
                        ),
                        has_probed_strong_free=any(
                            bool(fp.get("is_strong_free")) for fp in probed_list if isinstance(fp, dict)
                        ),
                        enrichment_status=(
                            str(enrichment_data.get("enrichment_status") or "ok")
                            if isinstance(enrichment_data, dict)
                            else None
                        ),
                        checked_sources_count=(
                            int(fcs_data.get("checked_sources_count") or 0)
                            if isinstance(fcs_data, dict)
                            else None
                        ),
                        checked_sources=(
                            list(fcs_data.get("checked_sources") or [])
                            if isinstance(fcs_data, dict)
                            else None
                        ),
                    )
                scored_tags = _normalize_tags(
                    [*list(card.tags or []), *payload.tags],
                    source_tag,
                    exclude_tags={UNSCORED_TAG},
                )
                opp_payload.update(
                    {
                        "title": card.title or title,
                        "opportunity_kind": payload.opportunity_kind or card.opportunity_kind,
                        "category": payload.category or card.category,
                        "opportunity_track": payload.opportunity_track or card.opportunity_track,
                        "card_v2_json": (
                            payload.card_v2
                            if payload.card_v2 is not None
                            else (card.card_v2.model_dump() if card.card_v2 else None)
                        ),
                        "enrichment_json": enrichment_data,
                        "total_score": card.total_score,
                        "raw_total_score": (
                            card.raw_total_score
                            if card.raw_total_score is not None
                            else card.total_score
                        ),
                        "score_cap_reason": card.score_cap_reason,
                        "free_counterpart_checked_at": now_iso,
                        "scores": card.scores.model_dump(exclude_none=True),
                        "personal_fit_score": card.personal_fit_score,
                        "personal_fit_breakdown": (
                            card.personal_fit_breakdown.model_dump()
                            if card.personal_fit_breakdown
                            else None
                        ),
                        "personal_fit_reason": card.personal_fit_reason,
                        "quadrant": card.quadrant,
                        "target_audience": card.target_audience,
                        "pain_point_summary": card.pain_point_summary,
                        "monetization_model": card.monetization_model,
                        "mvp_action": card.mvp_action,
                        "acquisition_channel": card.acquisition_channel,
                        "risks_and_traps": card.risks_and_traps,
                        "tags": scored_tags,
                    }
                )
                auto_scored = True
                is_unscored = False
            except Exception as exc:
                auto_score_error = f"auto_score 调用失败，已降级为直写模式入库: {exc}"
                logger.warning("%s", auto_score_error)

    if not auto_scored and is_unscored:
        opp_payload["tags"] = _normalize_tags(
            [*list(opp_payload.get("tags") or []), UNSCORED_TAG],
            source_tag,
        )

    # 在入库前统一生成 title + pain_point_summary 向量载体并持久化（供主题归集直接复用）
    opp_title_emb: list[float] | None = None
    anchor_text = build_theme_anchor_text(
        str(opp_payload.get("title") or title),
        str(opp_payload.get("pain_point_summary") or pain_point),
    )
    if anchor_text:
        try:
            opp_title_emb = await llm.embed(anchor_text)
        except Exception as exc:
            logger.debug("生成机会 title_embedding 失败，回退使用主向量: %s", exc)
            opp_title_emb = embedding
    opp_payload["title_embedding"] = opp_title_emb

    saved = await asyncio.to_thread(repository.create_opportunity, opp_payload)
    opp_id = str(saved["id"])

    # 3. 写入可选的初始反馈 / 工作流阶段 / 备注（兼容 Postgres 与 InMemory）
    if (
        payload.user_feedback is not None
        or payload.workflow_stage is not None
        or payload.user_notes is not None
    ):
        updated = await asyncio.to_thread(
            repository.update_opportunity_details,
            opp_id,
            user_feedback=payload.user_feedback,
            workflow_stage=payload.workflow_stage,
            user_notes=payload.user_notes,
        )
        if updated is not None:
            saved = updated

    # 4. 自动同步需求主题聚类（直接复用入库时保存的 title_embedding，避免重复调用）
    theme_sync = await asyncio.to_thread(
        sync_themes_for_opportunities,
        [saved],
        [],
        {opp_id: embedding} if embedding else {},
        repository,
        settings,
        title_embeddings_by_opp_id={opp_id: opp_title_emb} if opp_title_emb else None,
    )
    refreshed = await asyncio.to_thread(repository.get_opportunity_by_id, opp_id)
    if refreshed is not None:
        saved = refreshed

    # 5. 可选 Telegram 私域卡片提醒（默认关闭）
    telegram_notified = False
    if payload.notify_telegram:
        try:
            active_notifier = notifier or Notifier(settings)
            msg_id = await active_notifier.send_single_opportunity_card(saved)
            if msg_id is not None:
                telegram_notified = True
                try:
                    await asyncio.to_thread(
                        repository.set_opportunity_telegram_message_id, opp_id, msg_id
                    )
                except Exception:
                    pass
        except Exception as exc:
            logger.warning("发送单条机会 Telegram 提醒失败（忽略继续）: %s", exc)

    return {
        "action": "created",
        "opportunity": strip_embedding(saved),
        "merged_from_similarity": None,
        "similar_matches": [],
        "auto_scored": auto_scored,
        "auto_score_error": auto_score_error,
        "budget_blocked": budget_blocked,
        "theme_sync": {
            "themes_created": theme_sync.get("themes_created", 0),
            "themes_updated": theme_sync.get("themes_updated", 0),
        },
        "telegram_notified": telegram_notified,
    }
