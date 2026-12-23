from __future__ import annotations

import hashlib
import logging
import math
import uuid
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from config.settings import Settings, SourceConfig

logger = logging.getLogger(__name__)

TRACKING_QUERY_PARAMS = {
    "ref",
    "fbclid",
    "gclid",
    "igshid",
    "mc_cid",
    "mc_eid",
    "spm",
    "source",
    "s",
    "t",
}


def normalize_url(url: str) -> str:
    """规范化 URL：去除追踪参数、fragment、末尾斜杠，统一小写 scheme/host。"""
    raw = str(url).strip()
    parts = urlsplit(raw)
    scheme = (parts.scheme or "https").lower()
    netloc = parts.netloc.lower()
    path = parts.path.rstrip("/") or "/"

    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if not k.lower().startswith("utm_") and k.lower() not in TRACKING_QUERY_PARAMS
    ]
    filtered_query.sort(key=lambda item: (item[0], item[1]))
    query = urlencode(filtered_query, doseq=True)

    return urlunsplit((scheme, netloc, path, query, ""))


def compute_url_hash(url: str) -> str:
    """对规范化后的 URL 计算 SHA-256 哈希，用于硬去重。"""
    normalized = normalize_url(url)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def format_pgvector(embedding: list[float]) -> str:
    """将浮点向量序列化为 pgvector 文本字面量格式。"""
    return "[" + ",".join(str(float(x)) for x in embedding) + "]"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_now() -> str:
    return _utc_now().isoformat()


def _parse_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def _cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def _is_cross_platform_resonance(opp: dict[str, Any]) -> bool:
    return (
        int(opp.get("mention_count") or 1) >= 3
        and len(set(opp.get("source_platforms") or [])) >= 2
    )


def _composite_opportunity_score(opp: dict[str, Any]) -> float:
    raw_total = opp.get("total_score")
    fit = opp.get("personal_fit_score")
    if raw_total is None and fit is None:
        return -1.0
    total = float(raw_total or 0)
    if fit is None:
        return total
    return round(total * 0.6 + float(fit) * 0.4, 2)


def _select_opportunities_for_push(candidates: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    for opp in candidates:
        pushed_at = _parse_datetime(opp.get("pushed_at"))
        last_seen = _parse_datetime(opp.get("last_seen_at"))
        is_resonance = _is_cross_platform_resonance(opp)
        if not pushed_at:
            selected.append(opp)
        elif is_resonance and last_seen and last_seen > pushed_at:
            selected.append(opp)

    selected.sort(
        key=lambda o: (
            1 if o.get("quadrant") == "priority" else 0,
            1 if _is_cross_platform_resonance(o) else 0,
            _composite_opportunity_score(o),
            int(o.get("total_score") or 0),
            int(o.get("mention_count") or 1),
        ),
        reverse=True,
    )
    return selected[:limit]


def _normalize_pg_row(row: dict[str, Any] | None) -> dict[str, Any]:
    if not row:
        return {}
    normalized: dict[str, Any] = {}
    for k, v in row.items():
        if k in ("embedding", "embedding_text", "title_embedding", "title_embedding_text"):
            continue
        if isinstance(v, uuid.UUID):
            normalized[k] = str(v)
        elif isinstance(v, datetime):
            normalized[k] = v.isoformat()
        elif isinstance(v, Decimal):
            normalized[k] = float(v)
        else:
            normalized[k] = v
    return normalized


def _strip_embedding(row: dict[str, Any] | None) -> dict[str, Any]:
    if not row:
        return {}
    return {
        k: v
        for k, v in row.items()
        if k not in ("embedding", "embedding_text", "title_embedding", "title_embedding_text")
    }


def _strip_theme_embedding(row: dict[str, Any] | None) -> dict[str, Any]:
    if not row:
        return {}
    return {
        k: v
        for k, v in row.items()
        if k
        not in (
            "centroid_embedding",
            "centroid_embedding_text",
            "title_embedding",
            "title_embedding_text",
        )
    }


ALLOWED_THEME_SORT_FIELDS = {
    "theme_score",
    "evidence_score",
    "recent_7d_count",
    "evidence_count",
    "last_seen_at",
    "first_seen_at",
}


def _filter_and_sort_themes(
    rows: list[dict[str, Any]],
    *,
    status: str | None = None,
    watched_only: bool = False,
    category: str | None = None,
    query: str | None = None,
    sort_by: str = "theme_score",
    limit: int = 30,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    q_lower = query.strip().lower() if query and query.strip() else None
    filtered: list[dict[str, Any]] = []
    for t in rows:
        if status and t.get("status") != status:
            continue
        if watched_only and not bool(t.get("is_watched")):
            continue
        if category and t.get("category") != category:
            continue
        if q_lower:
            haystack = " ".join(
                [
                    str(t.get("title") or ""),
                    str(t.get("summary") or ""),
                    str(t.get("watch_notes") or ""),
                    " ".join(str(p) for p in (t.get("source_platforms") or [])),
                ]
            ).lower()
            if q_lower not in haystack:
                continue
        filtered.append(_strip_theme_embedding(t))

    safe_sort = sort_by if sort_by in ALLOWED_THEME_SORT_FIELDS else "theme_score"
    if safe_sort in ("theme_score", "evidence_score", "recent_7d_count", "evidence_count"):
        filtered.sort(
            key=lambda x: (int(x.get(safe_sort) or 0), str(x.get("last_seen_at") or "")),
            reverse=True,
        )
    else:
        filtered.sort(key=lambda x: str(x.get(safe_sort) or ""), reverse=True)

    total = len(filtered)
    return filtered[offset : offset + limit], total


def _parse_pgvector_text(val: Any) -> list[float] | None:
    if val is None:
        return None
    if isinstance(val, (list, tuple)):
        try:
            return [float(x) for x in val]
        except (TypeError, ValueError):
            return None
    if isinstance(val, str):
        stripped = val.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            stripped = stripped[1:-1].strip()
        if not stripped:
            return None
        try:
            return [float(part.strip()) for part in stripped.split(",") if part.strip()]
        except ValueError:
            return None
    return None


PUBLIC_OPPORTUNITY_FIELDS = {
    "id",
    "title",
    "opportunity_kind",
    "category",
    "opportunity_track",
    "card_v2_json",
    "total_score",
    "scores",
    "target_audience",
    "pain_point_summary",
    "monetization_model",
    "mvp_action",
    "acquisition_channel",
    "risks_and_traps",
    "tags",
    "source_platforms",
    "mention_count",
    "first_seen_at",
    "last_seen_at",
    "workflow_stage",
    "is_public",
}


def _to_public_opportunity(row: dict[str, Any] | None) -> dict[str, Any]:
    """严格按白名单脱敏机会字段，剥离 user_notes / embedding / evidence_urls 等私有数据。"""
    if not row:
        return {}
    return {k: v for k, v in row.items() if k in PUBLIC_OPPORTUNITY_FIELDS}


def _aggregate_platform_quality(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """按平台汇总机会总数、收藏率与高分误报率，反哺数据源调优。"""
    stats: dict[str, dict[str, Any]] = {}
    for row in rows:
        platforms = row.get("source_platforms") or []
        fb = str(row.get("user_feedback") or "unreviewed")
        score = int(row.get("total_score") or 0)
        for plat in platforms:
            if not plat:
                continue
            bucket = stats.setdefault(
                str(plat),
                {
                    "total_opps": 0,
                    "starred_count": 0,
                    "dismissed_count": 0,
                    "high_score_total": 0,
                    "high_score_dismissed": 0,
                },
            )
            bucket["total_opps"] += 1
            if fb == "starred":
                bucket["starred_count"] += 1
            elif fb == "dismissed":
                bucket["dismissed_count"] += 1
            if score >= 75:
                bucket["high_score_total"] += 1
                if fb == "dismissed":
                    bucket["high_score_dismissed"] += 1

    out: dict[str, dict[str, Any]] = {}
    for plat, b in stats.items():
        reviewed = b["starred_count"] + b["dismissed_count"]
        star_rate = round((b["starred_count"] / reviewed) * 100, 1) if reviewed > 0 else 0.0
        fp_rate = (
            round((b["high_score_dismissed"] / b["high_score_total"]) * 100, 1)
            if b["high_score_total"] > 0
            else 0.0
        )
        out[plat] = {
            "total_opps": b["total_opps"],
            "starred_count": b["starred_count"],
            "dismissed_count": b["dismissed_count"],
            "reviewed_count": reviewed,
            "star_rate": star_rate,
            "false_positive_rate": fp_rate,
        }
    return out


ALLOWED_OPPORTUNITY_SORT_FIELDS = {
    "last_seen_at",
    "total_score",
    "personal_fit_score",
    "composite_score",
    "mention_count",
    "first_seen_at",
}


def _filter_and_sort_opportunities(
    rows: list[dict[str, Any]],
    *,
    min_score: int | None = None,
    max_score: int | None = None,
    min_fit_score: int | None = None,
    quadrant: str | None = None,
    track: str | None = None,
    kind: str | None = None,
    evidence_tier: str | None = None,
    category: str | None = None,
    platform: str | None = None,
    feedback: str | None = None,
    workflow_stage: str | None = None,
    resonance_only: bool = False,
    include_unscored: bool = True,
    query: str | None = None,
    sort_by: str = "last_seen_at",
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    q_lower = query.strip().lower() if query and query.strip() else None
    filtered: list[dict[str, Any]] = []

    for opp in rows:
        if not include_unscored and any(
            str(t).strip().lower() == "unscored" for t in (opp.get("tags") or [])
        ):
            continue
        if min_score is not None and int(opp.get("total_score") or 0) < min_score:
            continue
        if max_score is not None and int(opp.get("total_score") or 0) > max_score:
            continue
        if min_fit_score is not None:
            fit_val = opp.get("personal_fit_score")
            if fit_val is None or int(fit_val) < min_fit_score:
                continue
        if quadrant and opp.get("quadrant") != quadrant:
            continue
        if track and opp.get("opportunity_track") != track:
            continue
        if kind:
            opp_kind = str(opp.get("opportunity_kind") or "tool_product")
            if kind == "money_plays":
                if opp_kind == "tool_product":
                    continue
            elif opp_kind != kind:
                continue
        if evidence_tier:
            card_v2 = opp.get("card_v2_json") if isinstance(opp.get("card_v2_json"), dict) else {}
            opp_ev = str(card_v2.get("evidence_tier") or "")
            if opp_ev != evidence_tier:
                continue
        if category and opp.get("category") != category:
            continue
        if platform and platform not in (opp.get("source_platforms") or []):
            continue
        if feedback and opp.get("user_feedback") != feedback:
            continue
        if workflow_stage and (opp.get("workflow_stage") or "inbox") != workflow_stage:
            continue
        if resonance_only and not _is_cross_platform_resonance(opp):
            continue
        if q_lower:
            haystack = " ".join(
                [
                    str(opp.get("title") or ""),
                    str(opp.get("pain_point_summary") or ""),
                    str(opp.get("target_audience") or ""),
                    " ".join(str(t) for t in (opp.get("tags") or [])),
                ]
            ).lower()
            if q_lower not in haystack:
                continue
        filtered.append(_strip_embedding(opp))

    safe_sort = sort_by if sort_by in ALLOWED_OPPORTUNITY_SORT_FIELDS else "last_seen_at"
    if safe_sort == "composite_score":
        filtered.sort(
            key=lambda o: (_composite_opportunity_score(o), str(o.get("last_seen_at") or "")),
            reverse=True,
        )
    elif safe_sort == "personal_fit_score":
        filtered.sort(
            key=lambda o: (
                int(o.get("personal_fit_score") or -1),
                int(o.get("total_score") or 0),
                str(o.get("last_seen_at") or ""),
            ),
            reverse=True,
        )
    elif safe_sort in ("total_score", "mention_count"):
        filtered.sort(
            key=lambda o: (int(o.get(safe_sort) or 0), str(o.get("last_seen_at") or "")),
            reverse=True,
        )
    else:
        filtered.sort(key=lambda o: str(o.get(safe_sort) or ""), reverse=True)

    total = len(filtered)
    return filtered[offset : offset + limit], total


def _build_dashboard_summary_from_rows(
    opps: list[dict[str, Any]], runs: list[dict[str, Any]], days: int
) -> dict[str, Any]:
    now = _utc_now()
    since_24h = now - timedelta(hours=24)
    since_days = now - timedelta(days=days)

    high_score_count = 0
    today_new_count = 0
    starred_count = 0
    dismissed_count = 0
    researching_count = 0
    resonance_count = 0
    category_distribution: dict[str, int] = {}

    for opp in opps:
        if int(opp.get("total_score") or 0) >= 75:
            high_score_count += 1
        first_seen = _parse_datetime(opp.get("first_seen_at")) or _parse_datetime(opp.get("last_seen_at"))
        if first_seen and first_seen >= since_24h:
            today_new_count += 1
        fb = opp.get("user_feedback")
        if fb == "starred":
            starred_count += 1
        elif fb == "dismissed":
            dismissed_count += 1
        if opp.get("workflow_stage") == "researching":
            researching_count += 1
        if _is_cross_platform_resonance(opp):
            resonance_count += 1
        cat = str(opp.get("category") or "未分类")
        category_distribution[cat] = category_distribution.get(cat, 0) + 1

    reviewed_total = starred_count + dismissed_count
    star_rate = round((starred_count / reviewed_total) * 100, 1) if reviewed_total > 0 else 0.0

    recent_runs: list[dict[str, Any]] = []
    cost_sum = 0.0
    for run in sorted(runs, key=lambda r: str(r.get("started_at") or ""), reverse=True):
        started = _parse_datetime(run.get("started_at"))
        if started and started < since_days:
            continue
        cost_sum += float(run.get("estimated_cost_usd") or 0.0)
        if len(recent_runs) < 14:
            recent_runs.append(run)

    return {
        "total_opportunities": len(opps),
        "high_score_count": high_score_count,
        "today_new_count": today_new_count,
        "starred_count": starred_count,
        "dismissed_count": dismissed_count,
        "researching_count": researching_count,
        "resonance_count": resonance_count,
        "star_rate": star_rate,
        "category_distribution": category_distribution,
        "recent_runs": recent_runs,
        "estimated_cost_7d_usd": round(cost_sum, 4),
    }


def _serialize_run_signal(row: dict[str, Any]) -> dict[str, Any]:
    raw_content = str(row.get("raw_content") or "").strip()
    preview = raw_content[:180] + ("..." if len(raw_content) > 180 else "")
    meta = row.get("engagement_meta") if isinstance(row.get("engagement_meta"), dict) else {}
    return {
        "id": row.get("id"),
        "source_platform": row.get("source_platform"),
        "source_name": row.get("source_name"),
        "url": row.get("url"),
        "title": row.get("title"),
        "author": row.get("author"),
        "status": row.get("status"),
        "triage_signal_type": row.get("triage_signal_type"),
        "triage_reject_reason": row.get("triage_reject_reason"),
        "triage_core_evidence": row.get("triage_core_evidence"),
        "linked_opportunity_id": row.get("linked_opportunity_id"),
        "fetched_at": row.get("fetched_at"),
        "published_at": row.get("published_at"),
        "run_id": row.get("run_id"),
        "rescued_at": row.get("rescued_at"),
        "rescue_note": meta.get("rescue_note"),
        "content_preview": preview,
    }


def _summarize_run_signals(
    rows: list[dict[str, Any]],
    *,
    status_filter: str | None = None,
    limit: int = 200,
    fallback_by_time: bool = False,
) -> dict[str, Any]:
    counts: dict[str, int] = {
        "total": len(rows),
        "pending": 0,
        "rejected": 0,
        "merged": 0,
        "scored": 0,
        "error": 0,
    }
    for r in rows:
        st = str(r.get("status") or "pending")
        counts[st] = counts.get(st, 0) + 1

    filtered = rows
    if status_filter:
        filtered = [r for r in rows if r.get("status") == status_filter]

    status_rank = {"scored": 0, "merged": 1, "pending": 2, "rejected": 3, "error": 4}
    ordered = sorted(
        filtered,
        key=lambda r: (
            status_rank.get(str(r.get("status") or ""), 9),
            str(r.get("fetched_at") or ""),
        ),
    )
    items = [_serialize_run_signal(r) for r in ordered[: max(1, limit)]]
    return {
        "items": items,
        "counts": counts,
        "fallback_by_time": fallback_by_time,
    }


class BaseRepository(ABC):
    @abstractmethod
    def sync_sources_config(self, sources: list[SourceConfig]) -> None: ...

    @abstractmethod
    def update_source_run_status(self, source_name: str, error: str | None = None) -> None: ...

    @abstractmethod
    def insert_raw_signals(
        self,
        signals: list[dict[str, Any]],
        run_id: str | None = None,
        source_role: str = "demand",
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def attach_signals_to_run(self, signal_ids: list[str], run_id: str) -> None: ...

    @abstractmethod
    def get_existing_url_hashes(self, url_hashes: list[str]) -> set[str]: ...

    @abstractmethod
    def get_pending_raw_signals(self, limit: int = 200) -> list[dict[str, Any]]: ...

    @abstractmethod
    def list_supply_signals(
        self, limit: int = 40, source_name: str | None = None
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def get_active_blacklist(self) -> list[str]: ...

    @abstractmethod
    def get_recent_negative_samples(
        self, min_score: int = 75, lookback_days: int = 30, limit: int = 5
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def create_pipeline_run(self) -> dict[str, Any]: ...

    @abstractmethod
    def finish_pipeline_run(
        self,
        run_id: str,
        status: str,
        source_stats: dict[str, Any],
        funnel_stats: dict[str, Any],
        estimated_cost_usd: float = 0.0,
        error_summary: str | None = None,
    ) -> None: ...

    @abstractmethod
    def mark_signal_rejected(
        self, signal_id: str, signal_type: str, reject_reason: str | None
    ) -> None: ...

    @abstractmethod
    def mark_signal_merged(
        self,
        signal_id: str,
        signal_type: str,
        core_evidence: str,
        opportunity_id: str,
    ) -> None: ...

    @abstractmethod
    def mark_signal_scored(
        self,
        signal_id: str,
        signal_type: str,
        core_evidence: str,
        opportunity_id: str,
    ) -> None: ...

    @abstractmethod
    def mark_signal_error(self, signal_id: str, error_msg: str) -> None: ...

    @abstractmethod
    def match_similar_opportunities(
        self,
        query_embedding: list[float],
        match_threshold: float = 0.88,
        lookback_days: int = 14,
        match_count: int = 3,
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def merge_into_opportunity(
        self,
        opportunity_id: str,
        evidence_item: dict[str, Any],
        platform: str,
    ) -> dict[str, Any] | None: ...

    @abstractmethod
    def create_opportunity(self, opportunity_data: dict[str, Any]) -> dict[str, Any]: ...

    @abstractmethod
    def get_opportunities_to_push(
        self,
        min_score: int = 70,
        limit: int = 5,
        *,
        max_score: int | None = None,
        min_fit_score: int | None = None,
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def mark_opportunities_pushed(self, opportunity_ids: list[str]) -> None: ...

    @abstractmethod
    def get_opportunity_by_id(self, opportunity_id: str) -> dict[str, Any] | None: ...

    @abstractmethod
    def update_opportunity_feedback(
        self,
        opportunity_id: str,
        feedback: str,
        notes: str | None = None,
        feedback_tags: list[str] | None = None,
    ) -> dict[str, Any] | None: ...

    @abstractmethod
    def update_opportunity_workflow_stage(
        self, opportunity_id: str, stage: str
    ) -> dict[str, Any] | None: ...

    @abstractmethod
    def set_opportunity_telegram_message_id(
        self, opportunity_id: str, message_id: int
    ) -> None: ...

    @abstractmethod
    def add_blacklist_rule(self, keyword: str, reason: str | None = None) -> dict[str, Any]: ...

    @abstractmethod
    def list_opportunities(
        self,
        *,
        min_score: int | None = None,
        max_score: int | None = None,
        min_fit_score: int | None = None,
        quadrant: str | None = None,
        track: str | None = None,
        kind: str | None = None,
        evidence_tier: str | None = None,
        category: str | None = None,
        platform: str | None = None,
        feedback: str | None = None,
        workflow_stage: str | None = None,
        resonance_only: bool = False,
        include_unscored: bool = True,
        query: str | None = None,
        sort_by: str = "last_seen_at",
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]: ...

    @abstractmethod
    def mark_opportunity_unscored(self, opportunity_id: str) -> dict[str, Any] | None: ...

    @abstractmethod
    def list_themed_opportunities_with_embeddings(
        self, *, limit: int = 2000
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def list_all_opportunities_with_embeddings(
        self, *, limit: int = 5000
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def update_opportunity_title_embedding(
        self, opportunity_id: str, title_embedding: list[float]
    ) -> bool: ...

    @abstractmethod
    def list_opportunities_missing_title_embedding(
        self, *, limit: int = 500
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def list_scored_opportunities_for_rescan(
        self,
        *,
        limit: int = 500,
        only_unchecked: bool = True,
        opportunity_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def update_opportunity_score_audit(
        self,
        opportunity_id: str,
        *,
        total_score: int,
        raw_total_score: int | None,
        score_cap_reason: str | None,
        quadrant: str | None = None,
        scores: dict[str, Any] | None = None,
        risks_and_traps: str | None = None,
        monetization_model: str | None = None,
        card_v2_json: dict[str, Any] | None = None,
        enrichment_json: dict[str, Any] | None = None,
        free_counterpart_checked_at: str | None = None,
    ) -> dict[str, Any] | None: ...

    @abstractmethod
    def update_opportunity_details(
        self,
        opportunity_id: str,
        *,
        user_feedback: str | None = None,
        workflow_stage: str | None = None,
        user_notes: str | None = None,
        is_public: bool | None = None,
        feedback_tags: list[str] | None = None,
        validation_outcome: str | None = None,
    ) -> dict[str, Any] | None: ...

    @abstractmethod
    def get_linked_raw_signals(
        self, opportunity_id: str, limit: int = 10
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def get_dashboard_summary(self, days: int = 7) -> dict[str, Any]: ...

    @abstractmethod
    def list_sources_status(self) -> list[dict[str, Any]]: ...

    @abstractmethod
    def set_source_enabled(
        self, source_name: str, enabled: bool
    ) -> dict[str, Any] | None: ...

    @abstractmethod
    def update_source_config(
        self,
        source_name: str,
        *,
        enabled: bool | None = None,
        config_json: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None: ...

    @abstractmethod
    def list_blacklist_rules(
        self, include_inactive: bool = False
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def delete_blacklist_rule(self, keyword: str) -> bool: ...

    @abstractmethod
    def list_pipeline_runs(self, limit: int = 20) -> list[dict[str, Any]]: ...

    @abstractmethod
    def get_pipeline_run(self, run_id: str) -> dict[str, Any] | None: ...

    @abstractmethod
    def list_run_signals(
        self,
        run_id: str,
        *,
        status_filter: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]: ...

    @abstractmethod
    def rescue_raw_signal(
        self, signal_id: str, note: str | None = None
    ) -> dict[str, Any] | None: ...

    @abstractmethod
    def list_rescued_signals(self, limit: int = 8) -> list[dict[str, Any]]: ...

    @abstractmethod
    def update_opportunity_deep_dive_status(
        self, opportunity_id: str, status: str
    ) -> dict[str, Any] | None: ...

    @abstractmethod
    def create_opportunity_report(self, report_data: dict[str, Any]) -> dict[str, Any]: ...

    @abstractmethod
    def list_opportunity_reports(self, opportunity_id: str) -> list[dict[str, Any]]: ...

    @abstractmethod
    def get_latest_opportunity_report(
        self, opportunity_id: str
    ) -> dict[str, Any] | None: ...

    @abstractmethod
    def list_recent_opportunities_with_embeddings(
        self,
        *,
        days: int = 7,
        limit: int = 80,
        opportunity_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def create_digest_edition(self, edition_data: dict[str, Any]) -> dict[str, Any]: ...

    @abstractmethod
    def list_digest_editions(
        self, *, limit: int = 20, public_only: bool = False
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def get_digest_edition_by_id(self, edition_id: str) -> dict[str, Any] | None: ...

    @abstractmethod
    def update_digest_edition(
        self, edition_id: str, patch: dict[str, Any]
    ) -> dict[str, Any] | None: ...

    @abstractmethod
    def list_public_opportunities(
        self,
        *,
        limit: int = 30,
        opportunity_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def get_feedback_examples_by_embedding(
        self,
        *,
        query_embedding: list[float],
        feedback: str,
        match_threshold: float = 0.68,
        limit: int = 2,
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def list_feedback_samples(
        self, *, feedback: str, limit: int = 20
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def get_preference_profile(
        self, profile_key: str = "default"
    ) -> dict[str, Any] | None: ...

    @abstractmethod
    def upsert_preference_profile(
        self, profile_data: dict[str, Any], profile_key: str = "default"
    ) -> dict[str, Any]: ...

    @abstractmethod
    def get_source_quality_metrics(self) -> dict[str, dict[str, Any]]: ...

    @abstractmethod
    def get_app_setting(self, setting_key: str) -> dict[str, Any] | None: ...

    @abstractmethod
    def upsert_app_setting(
        self, setting_key: str, value_json: dict[str, Any]
    ) -> dict[str, Any]: ...

    @abstractmethod
    def match_similar_themes(
        self,
        query_embedding: list[float],
        match_threshold: float = 0.76,
        match_count: int = 3,
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def create_problem_theme(self, theme_data: dict[str, Any]) -> dict[str, Any]: ...

    @abstractmethod
    def update_problem_theme(
        self, theme_id: str, updates: dict[str, Any]
    ) -> dict[str, Any] | None: ...

    @abstractmethod
    def get_problem_theme_by_id(
        self, theme_id: str, *, include_embedding: bool = False
    ) -> dict[str, Any] | None: ...

    @abstractmethod
    def list_problem_themes(
        self,
        *,
        status: str | None = None,
        watched_only: bool = False,
        category: str | None = None,
        query: str | None = None,
        sort_by: str = "theme_score",
        limit: int = 30,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]: ...

    @abstractmethod
    def set_opportunity_theme_id(
        self, opportunity_id: str, theme_id: str | None
    ) -> None: ...

    @abstractmethod
    def list_opportunities_by_theme(
        self, theme_id: str, limit: int = 50
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def mark_theme_alerted(self, theme_id: str, alert_type: str) -> None: ...

    @abstractmethod
    def update_opportunity_push_meta(
        self,
        opportunity_id: str,
        *,
        rerank_reason: str | None = None,
        is_exploration: bool | None = None,
    ) -> None: ...

    @abstractmethod
    def sample_rejected_signals_for_audit(
        self, *, days: int = 7, limit: int = 20
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def record_signal_audit_verdict(
        self, signal_id: str, verdict: str, note: str | None = None
    ) -> dict[str, Any] | None: ...

    @abstractmethod
    def get_audit_stats(self, days: int = 30) -> dict[str, Any]: ...

    @abstractmethod
    def create_source_proposals(
        self, proposals: list[dict[str, Any]]
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def list_source_proposals(
        self, *, status: str | None = None, limit: int = 30
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def update_source_proposal_status(
        self, proposal_id: str, status: str
    ) -> dict[str, Any] | None: ...


class PostgresRepository(BaseRepository):
    """基于直连 PostgreSQL + pgvector 的自托管持久化仓库（VPS 推荐主方案）。"""

    def __init__(self, database_url: str) -> None:
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        self.pool = ConnectionPool(
            conninfo=database_url,
            min_size=1,
            max_size=5,
            kwargs={"row_factory": dict_row},
            open=True,
        )

    def close(self) -> None:
        self.pool.close()

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def sync_sources_config(self, sources: list[SourceConfig]) -> None:
        if not sources:
            return
        from psycopg.types.json import Jsonb

        sql_with_role = """
            INSERT INTO public.sources_config
                (source_name, source_platform, collector_type, config_json, enabled, source_role, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, now())
            ON CONFLICT (source_name) DO UPDATE
              SET source_role = EXCLUDED.source_role,
                  updated_at = now()
        """
        params_with_role = [
            (
                src.name,
                src.platform,
                src.collector,
                Jsonb(src.params),
                src.enabled,
                getattr(src, "role", "demand") or "demand",
            )
            for src in sources
        ]
        try:
            with self.pool.connection() as conn:
                with conn.transaction():
                    with conn.cursor() as cur:
                        cur.executemany(sql_with_role, params_with_role)
        except Exception as exc:
            if "source_role" not in str(exc):
                raise
            sql_legacy = """
                INSERT INTO public.sources_config
                    (source_name, source_platform, collector_type, config_json, enabled, updated_at)
                VALUES (%s, %s, %s, %s, %s, now())
                ON CONFLICT (source_name) DO NOTHING
            """
            params_legacy = [
                (src.name, src.platform, src.collector, Jsonb(src.params), src.enabled)
                for src in sources
            ]
            with self.pool.connection() as conn:
                with conn.transaction():
                    with conn.cursor() as cur:
                        cur.executemany(sql_legacy, params_legacy)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_source_run_status(self, source_name: str, error: str | None = None) -> None:
        sql = """
            UPDATE public.sources_config
            SET last_run_at = now(), last_error = %s, updated_at = now()
            WHERE source_name = %s
        """
        with self.pool.connection() as conn:
            with conn.transaction():
                conn.execute(sql, (error[:1000] if error else None, source_name))

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def insert_raw_signals(
        self,
        signals: list[dict[str, Any]],
        run_id: str | None = None,
        source_role: str = "demand",
    ) -> list[dict[str, Any]]:
        if not signals:
            return []
        from psycopg.types.json import Jsonb

        deduped_by_hash: dict[str, dict[str, Any]] = {}
        for item in signals:
            norm_url = normalize_url(item["url"])
            url_hash = compute_url_hash(norm_url)
            if url_hash in deduped_by_hash:
                continue
            eff_role = str(item.get("source_role") or source_role or "demand")
            meta = dict(item.get("engagement_meta") or {})
            meta.setdefault("_source_role", eff_role)
            deduped_by_hash[url_hash] = {
                "url_hash": url_hash,
                "source_platform": item["source_platform"],
                "source_name": item["source_name"],
                "url": norm_url,
                "title": item["title"],
                "raw_content": item["raw_content"],
                "author": item.get("author"),
                "engagement_meta": Jsonb(meta),
                "published_at": _parse_datetime(item.get("published_at")),
                "run_id": run_id or item.get("run_id"),
                "source_role": eff_role,
            }

        sql_with_role = """
            INSERT INTO public.raw_signals
                (url_hash, source_platform, source_name, url, title, raw_content, author, engagement_meta, published_at, status, run_id, source_role)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending', %s::uuid, %s)
            ON CONFLICT (url_hash) DO NOTHING
            RETURNING *
        """
        params_with_role = [
            (
                row["url_hash"],
                row["source_platform"],
                row["source_name"],
                row["url"],
                row["title"],
                row["raw_content"],
                row["author"],
                row["engagement_meta"],
                row["published_at"],
                row["run_id"],
                row["source_role"],
            )
            for row in deduped_by_hash.values()
        ]
        inserted: list[dict[str, Any]] = []
        try:
            with self.pool.connection() as conn:
                with conn.transaction():
                    with conn.cursor() as cur:
                        cur.executemany(sql_with_role, params_with_role, returning=True)
                        while True:
                            rows = cur.fetchall()
                            inserted.extend(_normalize_pg_row(r) for r in rows)
                            if not cur.nextset():
                                break
            return inserted
        except Exception as exc:
            if "source_role" not in str(exc):
                raise
            sql_legacy = """
                INSERT INTO public.raw_signals
                    (url_hash, source_platform, source_name, url, title, raw_content, author, engagement_meta, published_at, status, run_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending', %s::uuid)
                ON CONFLICT (url_hash) DO NOTHING
                RETURNING *
            """
            params_legacy = [row_tuple[:-1] for row_tuple in params_with_role]
            inserted = []
            with self.pool.connection() as conn:
                with conn.transaction():
                    with conn.cursor() as cur:
                        cur.executemany(sql_legacy, params_legacy, returning=True)
                        while True:
                            rows = cur.fetchall()
                            inserted.extend(_normalize_pg_row(r) for r in rows)
                            if not cur.nextset():
                                break
            return inserted

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def attach_signals_to_run(self, signal_ids: list[str], run_id: str) -> None:
        clean_ids = [sid for sid in dict.fromkeys(signal_ids) if sid]
        if not clean_ids or not run_id:
            return
        sql = "UPDATE public.raw_signals SET run_id = %s::uuid WHERE id = ANY(%s::uuid[])"
        with self.pool.connection() as conn:
            with conn.transaction():
                conn.execute(sql, (run_id, clean_ids))

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_existing_url_hashes(self, url_hashes: list[str]) -> set[str]:
        clean_hashes = [h for h in dict.fromkeys(url_hashes) if h]
        if not clean_hashes:
            return set()
        sql = "SELECT url_hash FROM public.raw_signals WHERE url_hash = ANY(%s::text[])"
        with self.pool.connection() as conn:
            rows = conn.execute(sql, (clean_hashes,)).fetchall()
        return {row["url_hash"] for row in rows if row.get("url_hash")}

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_pending_raw_signals(self, limit: int = 200) -> list[dict[str, Any]]:
        sql = """
            SELECT *
            FROM public.raw_signals
            WHERE status = 'pending'
              AND COALESCE(source_role, 'demand') = 'demand'
              AND COALESCE(engagement_meta->>'_source_role', 'demand') = 'demand'
            ORDER BY fetched_at DESC
            LIMIT %s
        """
        try:
            with self.pool.connection() as conn:
                rows = conn.execute(sql, (limit,)).fetchall()
            return [_normalize_pg_row(r) for r in rows]
        except Exception as exc:
            if "source_role" not in str(exc):
                raise
            sql_legacy = """
                SELECT *
                FROM public.raw_signals
                WHERE status = 'pending'
                  AND COALESCE(engagement_meta->>'_source_role', 'demand') = 'demand'
                ORDER BY fetched_at DESC
                LIMIT %s
            """
            with self.pool.connection() as conn:
                rows = conn.execute(sql_legacy, (limit,)).fetchall()
            return [_normalize_pg_row(r) for r in rows]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_supply_signals(
        self, limit: int = 40, source_name: str | None = None
    ) -> list[dict[str, Any]]:
        params: list[Any] = []
        where_extra = " AND source_name = %s" if source_name else ""
        if source_name:
            params.append(source_name)
        params.append(limit)
        sql = f"""
            SELECT *
            FROM public.raw_signals
            WHERE (source_role = 'supply' OR engagement_meta->>'_source_role' = 'supply')
            {where_extra}
            ORDER BY fetched_at DESC
            LIMIT %s
        """
        try:
            with self.pool.connection() as conn:
                rows = conn.execute(sql, params).fetchall()
            return [_normalize_pg_row(r) for r in rows]
        except Exception as exc:
            if "source_role" not in str(exc):
                raise
            sql_legacy = f"""
                SELECT *
                FROM public.raw_signals
                WHERE engagement_meta->>'_source_role' = 'supply'
                {where_extra}
                ORDER BY fetched_at DESC
                LIMIT %s
            """
            with self.pool.connection() as conn:
                rows = conn.execute(sql_legacy, params).fetchall()
            return [_normalize_pg_row(r) for r in rows]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_active_blacklist(self) -> list[str]:
        sql = "SELECT keyword FROM public.blacklist_rules WHERE active = true"
        with self.pool.connection() as conn:
            rows = conn.execute(sql).fetchall()
        return [row["keyword"] for row in rows if row.get("keyword")]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_recent_negative_samples(
        self, min_score: int = 75, lookback_days: int = 30, limit: int = 5
    ) -> list[dict[str, Any]]:
        sql = """
            SELECT id, title, category, total_score, pain_point_summary, user_notes, feedback_tags
            FROM public.opportunities
            WHERE user_feedback = 'dismissed'
              AND total_score >= %s
              AND last_seen_at >= now() - make_interval(days => %s)
            ORDER BY last_seen_at DESC
            LIMIT %s
        """
        with self.pool.connection() as conn:
            rows = conn.execute(sql, (min_score, lookback_days, limit)).fetchall()
        return [_normalize_pg_row(r) for r in rows]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def create_pipeline_run(self) -> dict[str, Any]:
        sql = "INSERT INTO public.pipeline_runs (status) VALUES ('running') RETURNING *"
        with self.pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(sql).fetchone()
        return _normalize_pg_row(row)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def finish_pipeline_run(
        self,
        run_id: str,
        status: str,
        source_stats: dict[str, Any],
        funnel_stats: dict[str, Any],
        estimated_cost_usd: float = 0.0,
        error_summary: str | None = None,
    ) -> None:
        from psycopg.types.json import Jsonb

        sql = """
            UPDATE public.pipeline_runs
            SET finished_at = now(),
                status = %s,
                source_stats_json = %s,
                funnel_stats_json = %s,
                estimated_cost_usd = %s,
                error_summary = %s
            WHERE id = %s::uuid
        """
        with self.pool.connection() as conn:
            with conn.transaction():
                conn.execute(
                    sql,
                    (
                        status,
                        Jsonb(source_stats),
                        Jsonb(funnel_stats),
                        estimated_cost_usd,
                        error_summary[:1000] if error_summary else None,
                        run_id,
                    ),
                )

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def mark_signal_rejected(
        self, signal_id: str, signal_type: str, reject_reason: str | None
    ) -> None:
        sql = """
            UPDATE public.raw_signals
            SET status = 'rejected', triage_signal_type = %s, triage_reject_reason = %s
            WHERE id = %s::uuid
        """
        with self.pool.connection() as conn:
            with conn.transaction():
                conn.execute(sql, (signal_type, reject_reason, signal_id))

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def mark_signal_merged(
        self,
        signal_id: str,
        signal_type: str,
        core_evidence: str,
        opportunity_id: str,
    ) -> None:
        sql = """
            UPDATE public.raw_signals
            SET status = 'merged',
                triage_signal_type = %s,
                triage_core_evidence = %s,
                linked_opportunity_id = %s::uuid
            WHERE id = %s::uuid
        """
        with self.pool.connection() as conn:
            with conn.transaction():
                conn.execute(sql, (signal_type, core_evidence, opportunity_id, signal_id))

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def mark_signal_scored(
        self,
        signal_id: str,
        signal_type: str,
        core_evidence: str,
        opportunity_id: str,
    ) -> None:
        sql = """
            UPDATE public.raw_signals
            SET status = 'scored',
                triage_signal_type = %s,
                triage_core_evidence = %s,
                linked_opportunity_id = %s::uuid
            WHERE id = %s::uuid
        """
        with self.pool.connection() as conn:
            with conn.transaction():
                conn.execute(sql, (signal_type, core_evidence, opportunity_id, signal_id))

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def mark_signal_error(self, signal_id: str, error_msg: str) -> None:
        sql = """
            UPDATE public.raw_signals
            SET status = 'error', triage_reject_reason = %s
            WHERE id = %s::uuid
        """
        with self.pool.connection() as conn:
            with conn.transaction():
                conn.execute(sql, (error_msg[:200], signal_id))

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def match_similar_opportunities(
        self,
        query_embedding: list[float],
        match_threshold: float = 0.88,
        lookback_days: int = 14,
        match_count: int = 3,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM public.match_similar_opportunities(%s::vector, %s, %s, %s)"
        vec_literal = format_pgvector(query_embedding)
        with self.pool.connection() as conn:
            rows = conn.execute(
                sql, (vec_literal, match_threshold, lookback_days, match_count)
            ).fetchall()
        return [_normalize_pg_row(r) for r in rows]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def merge_into_opportunity(
        self,
        opportunity_id: str,
        evidence_item: dict[str, Any],
        platform: str,
    ) -> dict[str, Any] | None:
        from psycopg.types.json import Jsonb

        select_sql = """
            SELECT id, evidence_urls, source_platforms, mention_count
            FROM public.opportunities
            WHERE id = %s::uuid
            FOR UPDATE
        """
        update_sql = """
            UPDATE public.opportunities
            SET evidence_urls = %s,
                source_platforms = %s,
                mention_count = %s,
                last_seen_at = now()
            WHERE id = %s::uuid
            RETURNING *
        """
        with self.pool.connection() as conn:
            with conn.transaction():
                existing = conn.execute(select_sql, (opportunity_id,)).fetchone()
                if not existing:
                    return None
                evidence_urls = list(existing.get("evidence_urls") or [])
                if evidence_item.get("url") not in {e.get("url") for e in evidence_urls}:
                    evidence_urls.append(evidence_item)

                platforms = list(existing.get("source_platforms") or [])
                if platform and platform not in platforms:
                    platforms.append(platform)

                new_mention_count = int(existing.get("mention_count") or 1) + 1
                updated = conn.execute(
                    update_sql,
                    (Jsonb(evidence_urls), platforms, new_mention_count, opportunity_id),
                ).fetchone()
        return _normalize_pg_row(updated)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def create_opportunity(self, opportunity_data: dict[str, Any]) -> dict[str, Any]:
        from psycopg.types.json import Jsonb

        embedding = opportunity_data.get("embedding")
        vec_literal = format_pgvector(embedding) if embedding else None
        title_embedding = opportunity_data.get("title_embedding")
        title_vec_literal = format_pgvector(title_embedding) if title_embedding else None
        fit_breakdown = opportunity_data.get("personal_fit_breakdown")
        fit_score = opportunity_data.get("personal_fit_score")
        enrichment_data = opportunity_data.get("enrichment_json")
        opportunity_track = opportunity_data.get("opportunity_track")
        opportunity_kind = str(opportunity_data.get("opportunity_kind") or "tool_product")
        card_v2_data = opportunity_data.get("card_v2_json")
        raw_total_score = opportunity_data.get("raw_total_score")
        if raw_total_score is None:
            raw_total_score = opportunity_data.get("total_score")
        score_cap_reason = opportunity_data.get("score_cap_reason")
        free_checked_at = opportunity_data.get("free_counterpart_checked_at")
        sql_v26 = """
            INSERT INTO public.opportunities (
                title, category, total_score, scores, target_audience,
                pain_point_summary, monetization_model, mvp_action,
                acquisition_channel, risks_and_traps, tags, core_evidence,
                evidence_urls, source_platforms, mention_count, embedding,
                personal_fit_score, personal_fit_breakdown, personal_fit_reason, quadrant,
                enrichment_json, opportunity_track, card_v2_json, opportunity_kind,
                title_embedding, raw_total_score, score_cap_reason, free_counterpart_checked_at
            )
            VALUES (
                %s, %s, %s, %s, %s,
                %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s, %s::vector,
                %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s::vector, %s, %s, %s
            )
            RETURNING *
        """
        sql_v25 = """
            INSERT INTO public.opportunities (
                title, category, total_score, scores, target_audience,
                pain_point_summary, monetization_model, mvp_action,
                acquisition_channel, risks_and_traps, tags, core_evidence,
                evidence_urls, source_platforms, mention_count, embedding,
                personal_fit_score, personal_fit_breakdown, personal_fit_reason, quadrant,
                enrichment_json, opportunity_track, card_v2_json, opportunity_kind,
                title_embedding
            )
            VALUES (
                %s, %s, %s, %s, %s,
                %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s, %s::vector,
                %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s::vector
            )
            RETURNING *
        """
        sql_v23 = """
            INSERT INTO public.opportunities (
                title, category, total_score, scores, target_audience,
                pain_point_summary, monetization_model, mvp_action,
                acquisition_channel, risks_and_traps, tags, core_evidence,
                evidence_urls, source_platforms, mention_count, embedding,
                personal_fit_score, personal_fit_breakdown, personal_fit_reason, quadrant,
                enrichment_json, opportunity_track, card_v2_json, opportunity_kind
            )
            VALUES (
                %s, %s, %s, %s, %s,
                %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s, %s::vector,
                %s, %s, %s, %s,
                %s, %s, %s, %s
            )
            RETURNING *
        """
        sql_v20 = """
            INSERT INTO public.opportunities (
                title, category, total_score, scores, target_audience,
                pain_point_summary, monetization_model, mvp_action,
                acquisition_channel, risks_and_traps, tags, core_evidence,
                evidence_urls, source_platforms, mention_count, embedding,
                personal_fit_score, personal_fit_breakdown, personal_fit_reason, quadrant,
                enrichment_json, opportunity_track, card_v2_json
            )
            VALUES (
                %s, %s, %s, %s, %s,
                %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s, %s::vector,
                %s, %s, %s, %s,
                %s, %s, %s
            )
            RETURNING *
        """
        sql_v17 = """
            INSERT INTO public.opportunities (
                title, category, total_score, scores, target_audience,
                pain_point_summary, monetization_model, mvp_action,
                acquisition_channel, risks_and_traps, tags, core_evidence,
                evidence_urls, source_platforms, mention_count, embedding,
                personal_fit_score, personal_fit_breakdown, personal_fit_reason, quadrant,
                enrichment_json
            )
            VALUES (
                %s, %s, %s, %s, %s,
                %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s, %s::vector,
                %s, %s, %s, %s,
                %s
            )
            RETURNING *
        """
        base_params = (
            opportunity_data["title"],
            opportunity_data["category"],
            int(opportunity_data["total_score"]),
            Jsonb(opportunity_data["scores"]),
            opportunity_data["target_audience"],
            opportunity_data["pain_point_summary"],
            opportunity_data["monetization_model"],
            opportunity_data["mvp_action"],
            opportunity_data["acquisition_channel"],
            opportunity_data["risks_and_traps"],
            list(opportunity_data.get("tags") or []),
            opportunity_data["core_evidence"],
            Jsonb(opportunity_data.get("evidence_urls") or []),
            list(opportunity_data.get("source_platforms") or []),
            int(opportunity_data.get("mention_count") or 1),
            vec_literal,
        )
        v15_params = (
            *base_params,
            int(fit_score) if fit_score is not None else None,
            Jsonb(fit_breakdown) if fit_breakdown is not None else None,
            opportunity_data.get("personal_fit_reason"),
            opportunity_data.get("quadrant"),
        )
        v17_params = (
            *v15_params,
            Jsonb(enrichment_data) if enrichment_data is not None else None,
        )
        v20_params = (
            *v17_params,
            opportunity_track,
            Jsonb(card_v2_data) if card_v2_data is not None else None,
        )
        v23_params = (
            *v20_params,
            opportunity_kind,
        )
        v25_params = (
            *v23_params,
            title_vec_literal,
        )
        v26_params = (
            *v25_params,
            int(raw_total_score) if raw_total_score is not None else None,
            score_cap_reason,
            free_checked_at,
        )
        try:
            with self.pool.connection() as conn:
                with conn.transaction():
                    row = conn.execute(sql_v26, v26_params).fetchone()
            return _normalize_pg_row(row)
        except Exception as exc_v26:
            err_v26 = str(exc_v26)
            if (
                "raw_total_score" not in err_v26
                and "score_cap_reason" not in err_v26
                and "free_counterpart_checked_at" not in err_v26
                and "title_embedding" not in err_v26
                and "personal_fit" not in err_v26
                and "quadrant" not in err_v26
                and "enrichment_json" not in err_v26
                and "opportunity_track" not in err_v26
                and "card_v2_json" not in err_v26
                and "opportunity_kind" not in err_v26
            ):
                raise
        try:
            with self.pool.connection() as conn:
                with conn.transaction():
                    row = conn.execute(sql_v25, v25_params).fetchone()
            return _normalize_pg_row(row)
        except Exception as exc_v25:
            err_v25 = str(exc_v25)
            if (
                "title_embedding" not in err_v25
                and "personal_fit" not in err_v25
                and "quadrant" not in err_v25
                and "enrichment_json" not in err_v25
                and "opportunity_track" not in err_v25
                and "card_v2_json" not in err_v25
                and "opportunity_kind" not in err_v25
            ):
                raise
            try:
                with self.pool.connection() as conn:
                    with conn.transaction():
                        row = conn.execute(sql_v23, v23_params).fetchone()
                return _normalize_pg_row(row)
            except Exception as exc:
                err_str = str(exc)
            if (
                "personal_fit" not in err_str
                and "quadrant" not in err_str
                and "enrichment_json" not in err_str
                and "opportunity_track" not in err_str
                and "card_v2_json" not in err_str
                and "opportunity_kind" not in err_str
            ):
                raise
            if "opportunity_kind" in err_str:
                try:
                    with self.pool.connection() as conn:
                        with conn.transaction():
                            row = conn.execute(sql_v20, v20_params).fetchone()
                    return _normalize_pg_row(row)
                except Exception as exc_v20:
                    err_str = str(exc_v20)
            if "opportunity_track" in err_str or "card_v2_json" in err_str:
                try:
                    with self.pool.connection() as conn:
                        with conn.transaction():
                            row = conn.execute(sql_v17, v17_params).fetchone()
                    return _normalize_pg_row(row)
                except Exception as exc_v17:
                    if (
                        "personal_fit" not in str(exc_v17)
                        and "quadrant" not in str(exc_v17)
                        and "enrichment_json" not in str(exc_v17)
                    ):
                        raise
            sql_legacy = """
                INSERT INTO public.opportunities (
                    title, category, total_score, scores, target_audience,
                    pain_point_summary, monetization_model, mvp_action,
                    acquisition_channel, risks_and_traps, tags, core_evidence,
                    evidence_urls, source_platforms, mention_count, embedding
                )
                VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s, %s::vector
                )
                RETURNING *
            """
            with self.pool.connection() as conn:
                with conn.transaction():
                    row = conn.execute(sql_legacy, base_params).fetchone()
            return _normalize_pg_row(row)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_opportunities_to_push(
        self,
        min_score: int = 70,
        limit: int = 5,
        *,
        max_score: int | None = None,
        min_fit_score: int | None = None,
    ) -> list[dict[str, Any]]:
        conditions = [
            "total_score >= %s",
            "last_seen_at >= now() - interval '24 hours'",
            "user_feedback <> 'dismissed'",
        ]
        params: list[Any] = [min_score]
        if max_score is not None:
            conditions.append("total_score <= %s")
            params.append(max_score)
        if min_fit_score is not None:
            conditions.append("(personal_fit_score IS NULL OR personal_fit_score >= %s)")
            params.append(min_fit_score)
        params.append(limit * 4)
        sql = f"""
            SELECT *
            FROM public.opportunities
            WHERE {' AND '.join(conditions)}
            ORDER BY total_score DESC, personal_fit_score DESC NULLS LAST
            LIMIT %s
        """
        with self.pool.connection() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        candidates = [_normalize_pg_row(r) for r in rows]
        return _select_opportunities_for_push(candidates, limit)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def mark_opportunities_pushed(self, opportunity_ids: list[str]) -> None:
        if not opportunity_ids:
            return
        sql = "UPDATE public.opportunities SET pushed_at = now() WHERE id = ANY(%s::uuid[])"
        with self.pool.connection() as conn:
            with conn.transaction():
                conn.execute(sql, (opportunity_ids,))

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_opportunity_by_id(self, opportunity_id: str) -> dict[str, Any] | None:
        sql = "SELECT * FROM public.opportunities WHERE id = %s::uuid"
        with self.pool.connection() as conn:
            row = conn.execute(sql, (opportunity_id,)).fetchone()
        return _normalize_pg_row(row) if row else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_opportunity_feedback(
        self,
        opportunity_id: str,
        feedback: str,
        notes: str | None = None,
        feedback_tags: list[str] | None = None,
    ) -> dict[str, Any] | None:
        sql = """
            UPDATE public.opportunities
            SET user_feedback = %s,
                user_notes = COALESCE(%s, user_notes),
                feedback_tags = COALESCE(%s::text[], feedback_tags)
            WHERE id = %s::uuid
            RETURNING *
        """
        with self.pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(
                    sql, (feedback, notes, feedback_tags, opportunity_id)
                ).fetchone()
        return _normalize_pg_row(row) if row else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_opportunity_workflow_stage(
        self, opportunity_id: str, stage: str
    ) -> dict[str, Any] | None:
        sql = """
            UPDATE public.opportunities
            SET workflow_stage = %s
            WHERE id = %s::uuid
            RETURNING *
        """
        with self.pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(sql, (stage, opportunity_id)).fetchone()
        return _normalize_pg_row(row) if row else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def set_opportunity_telegram_message_id(
        self, opportunity_id: str, message_id: int
    ) -> None:
        sql = "UPDATE public.opportunities SET telegram_message_id = %s WHERE id = %s::uuid"
        with self.pool.connection() as conn:
            with conn.transaction():
                conn.execute(sql, (int(message_id), opportunity_id))

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def add_blacklist_rule(self, keyword: str, reason: str | None = None) -> dict[str, Any]:
        clean_kw = keyword.strip()
        sql = """
            INSERT INTO public.blacklist_rules (keyword, reason, active)
            VALUES (%s, %s, true)
            ON CONFLICT (keyword) DO UPDATE SET
                active = true,
                reason = COALESCE(EXCLUDED.reason, public.blacklist_rules.reason)
            RETURNING *
        """
        with self.pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(sql, (clean_kw, reason)).fetchone()
        return _normalize_pg_row(row)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_opportunities(
        self,
        *,
        min_score: int | None = None,
        max_score: int | None = None,
        min_fit_score: int | None = None,
        quadrant: str | None = None,
        track: str | None = None,
        kind: str | None = None,
        evidence_tier: str | None = None,
        category: str | None = None,
        platform: str | None = None,
        feedback: str | None = None,
        workflow_stage: str | None = None,
        resonance_only: bool = False,
        include_unscored: bool = True,
        query: str | None = None,
        sort_by: str = "last_seen_at",
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        conditions: list[str] = []
        params: list[Any] = []

        if not include_unscored:
            conditions.append(
                "NOT EXISTS (SELECT 1 FROM unnest(COALESCE(tags, '{}'::text[])) AS t WHERE lower(t) = 'unscored')"
            )
        if min_score is not None:
            conditions.append("total_score >= %s")
            params.append(min_score)
        if max_score is not None:
            conditions.append("total_score <= %s")
            params.append(max_score)
        if min_fit_score is not None:
            conditions.append("personal_fit_score >= %s")
            params.append(min_fit_score)
        if quadrant:
            conditions.append("quadrant = %s")
            params.append(quadrant)
        if track:
            conditions.append("opportunity_track = %s")
            params.append(track)
        if kind:
            if kind == "money_plays":
                conditions.append("COALESCE(opportunity_kind, 'tool_product') <> 'tool_product'")
            else:
                conditions.append("COALESCE(opportunity_kind, 'tool_product') = %s")
                params.append(kind)
        if evidence_tier:
            conditions.append("card_v2_json->>'evidence_tier' = %s")
            params.append(evidence_tier)
        if category:
            conditions.append("category = %s")
            params.append(category)
        if platform:
            conditions.append("%s = ANY(source_platforms)")
            params.append(platform)
        if feedback:
            conditions.append("user_feedback = %s")
            params.append(feedback)
        if workflow_stage:
            conditions.append("workflow_stage = %s")
            params.append(workflow_stage)
        if resonance_only:
            conditions.append(
                "mention_count >= 3 AND COALESCE(array_length(source_platforms, 1), 0) >= 2"
            )
        if query and query.strip():
            like_kw = f"%{query.strip()}%"
            conditions.append(
                "(title ILIKE %s OR pain_point_summary ILIKE %s OR target_audience ILIKE %s OR array_to_string(tags, ' ') ILIKE %s)"
            )
            params.extend([like_kw, like_kw, like_kw, like_kw])

        where_sql = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        safe_sort = sort_by if sort_by in ALLOWED_OPPORTUNITY_SORT_FIELDS else "last_seen_at"
        if safe_sort == "composite_score":
            order_sql = (
                "COALESCE(total_score * 0.6 + personal_fit_score * 0.4, total_score::numeric) DESC NULLS LAST, "
                "last_seen_at DESC"
            )
        elif safe_sort == "personal_fit_score":
            order_sql = "personal_fit_score DESC NULLS LAST, total_score DESC, last_seen_at DESC"
        else:
            order_sql = f"{safe_sort} DESC, last_seen_at DESC"

        count_sql = f"SELECT COUNT(*) AS total FROM public.opportunities {where_sql}"
        list_sql = f"""
            SELECT * FROM public.opportunities
            {where_sql}
            ORDER BY {order_sql}
            LIMIT %s OFFSET %s
        """
        with self.pool.connection() as conn:
            total_row = conn.execute(count_sql, params).fetchone()
            total = int((total_row or {}).get("total") or 0)
            rows = conn.execute(list_sql, [*params, limit, offset]).fetchall()
        return [_normalize_pg_row(r) for r in rows], total

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_opportunity_details(
        self,
        opportunity_id: str,
        *,
        user_feedback: str | None = None,
        workflow_stage: str | None = None,
        user_notes: str | None = None,
        is_public: bool | None = None,
        feedback_tags: list[str] | None = None,
        validation_outcome: str | None = None,
    ) -> dict[str, Any] | None:
        sets: list[str] = []
        params: list[Any] = []
        if user_feedback is not None:
            sets.append("user_feedback = %s")
            params.append(user_feedback)
        if workflow_stage is not None:
            sets.append("workflow_stage = %s")
            params.append(workflow_stage)
        if user_notes is not None:
            sets.append("user_notes = %s")
            params.append(user_notes)
        if is_public is not None:
            sets.append("is_public = %s")
            params.append(is_public)
        if feedback_tags is not None:
            sets.append("feedback_tags = %s::text[]")
            params.append(list(feedback_tags))
        if validation_outcome is not None:
            sets.append("validation_outcome = %s")
            params.append(validation_outcome)

        if not sets:
            return self.get_opportunity_by_id(opportunity_id)

        sql = f"UPDATE public.opportunities SET {', '.join(sets)} WHERE id = %s::uuid RETURNING *"
        params.append(opportunity_id)
        with self.pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(sql, params).fetchone()
        return _normalize_pg_row(row) if row else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_linked_raw_signals(
        self, opportunity_id: str, limit: int = 10
    ) -> list[dict[str, Any]]:
        sql = """
            SELECT id, source_platform, source_name, url, title,
                   triage_signal_type, triage_core_evidence, fetched_at, published_at
            FROM public.raw_signals
            WHERE linked_opportunity_id = %s::uuid
            ORDER BY fetched_at DESC
            LIMIT %s
        """
        with self.pool.connection() as conn:
            rows = conn.execute(sql, (opportunity_id, limit)).fetchall()
        return [_normalize_pg_row(r) for r in rows]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_dashboard_summary(self, days: int = 7) -> dict[str, Any]:
        opp_sql = """
            SELECT id, category, total_score, source_platforms, mention_count,
                   user_feedback, workflow_stage, first_seen_at, last_seen_at
            FROM public.opportunities
        """
        run_sql = """
            SELECT * FROM public.pipeline_runs
            WHERE started_at >= now() - make_interval(days => %s)
            ORDER BY started_at DESC
            LIMIT 14
        """
        with self.pool.connection() as conn:
            opp_rows = [_normalize_pg_row(r) for r in conn.execute(opp_sql).fetchall()]
            run_rows = [_normalize_pg_row(r) for r in conn.execute(run_sql, (days,)).fetchall()]
        return _build_dashboard_summary_from_rows(opp_rows, run_rows, days)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_sources_status(self) -> list[dict[str, Any]]:
        sql = "SELECT * FROM public.sources_config ORDER BY source_name ASC"
        with self.pool.connection() as conn:
            rows = conn.execute(sql).fetchall()
        return [_normalize_pg_row(r) for r in rows]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def set_source_enabled(
        self, source_name: str, enabled: bool
    ) -> dict[str, Any] | None:
        return self.update_source_config(source_name, enabled=enabled)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_source_config(
        self,
        source_name: str,
        *,
        enabled: bool | None = None,
        config_json: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        from psycopg.types.json import Jsonb

        sets: list[str] = []
        params: list[Any] = []
        if enabled is not None:
            sets.append("enabled = %s")
            params.append(bool(enabled))
        if config_json is not None:
            sets.append("config_json = %s")
            params.append(Jsonb(config_json))
        if not sets:
            sql = "SELECT * FROM public.sources_config WHERE source_name = %s LIMIT 1"
            with self.pool.connection() as conn:
                row = conn.execute(sql, (source_name,)).fetchone()
            return _normalize_pg_row(row) if row else None

        sets.append("updated_at = now()")
        params.append(source_name)
        sql = f"""
            UPDATE public.sources_config
            SET {', '.join(sets)}
            WHERE source_name = %s
            RETURNING *
        """
        with self.pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(sql, tuple(params)).fetchone()
        return _normalize_pg_row(row) if row else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_blacklist_rules(
        self, include_inactive: bool = False
    ) -> list[dict[str, Any]]:
        if include_inactive:
            sql = "SELECT * FROM public.blacklist_rules ORDER BY created_at DESC"
        else:
            sql = "SELECT * FROM public.blacklist_rules WHERE active = true ORDER BY created_at DESC"
        with self.pool.connection() as conn:
            rows = conn.execute(sql).fetchall()
        return [_normalize_pg_row(r) for r in rows]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def delete_blacklist_rule(self, keyword: str) -> bool:
        clean_kw = keyword.strip()
        sql = "UPDATE public.blacklist_rules SET active = false WHERE keyword = %s RETURNING id"
        with self.pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(sql, (clean_kw,)).fetchone()
        return row is not None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_pipeline_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        sql = "SELECT * FROM public.pipeline_runs ORDER BY started_at DESC LIMIT %s"
        with self.pool.connection() as conn:
            rows = conn.execute(sql, (limit,)).fetchall()
        return [_normalize_pg_row(r) for r in rows]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_pipeline_run(self, run_id: str) -> dict[str, Any] | None:
        sql = "SELECT * FROM public.pipeline_runs WHERE id = %s::uuid LIMIT 1"
        with self.pool.connection() as conn:
            row = conn.execute(sql, (run_id,)).fetchone()
        return _normalize_pg_row(row) if row else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_run_signals(
        self,
        run_id: str,
        *,
        status_filter: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        direct_sql = """
            SELECT * FROM public.raw_signals
            WHERE run_id = %s::uuid
            ORDER BY fetched_at DESC
            LIMIT 500
        """
        with self.pool.connection() as conn:
            rows = [_normalize_pg_row(r) for r in conn.execute(direct_sql, (run_id,)).fetchall()]
            fallback_by_time = False
            if not rows:
                run_row = conn.execute(
                    "SELECT started_at, finished_at FROM public.pipeline_runs WHERE id = %s::uuid LIMIT 1",
                    (run_id,),
                ).fetchone()
                if run_row and run_row.get("started_at"):
                    fallback_by_time = True
                    window_sql = """
                        SELECT * FROM public.raw_signals
                        WHERE fetched_at >= (%s::timestamptz - interval '5 seconds')
                          AND fetched_at <= (COALESCE(%s::timestamptz, now()) + interval '10 seconds')
                        ORDER BY fetched_at DESC
                        LIMIT 500
                    """
                    rows = [
                        _normalize_pg_row(r)
                        for r in conn.execute(
                            window_sql, (run_row["started_at"], run_row.get("finished_at"))
                        ).fetchall()
                    ]
        return _summarize_run_signals(
            rows,
            status_filter=status_filter,
            limit=limit,
            fallback_by_time=fallback_by_time,
        )

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def rescue_raw_signal(
        self, signal_id: str, note: str | None = None
    ) -> dict[str, Any] | None:
        from psycopg.types.json import Jsonb

        clean_note = (note or "").strip()[:240]
        select_sql = "SELECT * FROM public.raw_signals WHERE id = %s::uuid LIMIT 1"
        update_sql = """
            UPDATE public.raw_signals
            SET status = 'pending',
                rescued_at = now(),
                engagement_meta = %s,
                triage_core_evidence = COALESCE(NULLIF(%s, ''), triage_core_evidence)
            WHERE id = %s::uuid
            RETURNING *
        """
        with self.pool.connection() as conn:
            with conn.transaction():
                existing = conn.execute(select_sql, (signal_id,)).fetchone()
                if not existing:
                    return None
                meta = dict(existing.get("engagement_meta") or {})
                if clean_note:
                    meta["rescue_note"] = clean_note
                meta["rescued"] = True
                row = conn.execute(
                    update_sql, (Jsonb(meta), clean_note, signal_id)
                ).fetchone()
        return _serialize_run_signal(_normalize_pg_row(row)) if row else None

    def list_rescued_signals(self, limit: int = 8) -> list[dict[str, Any]]:
        sql = """
            SELECT id, source_platform, source_name, title, triage_reject_reason,
                   triage_core_evidence, engagement_meta, rescued_at
            FROM public.raw_signals
            WHERE rescued_at IS NOT NULL
            ORDER BY rescued_at DESC
            LIMIT %s
        """
        try:
            with self.pool.connection() as conn:
                rows = conn.execute(sql, (limit,)).fetchall()
            return [_serialize_run_signal(_normalize_pg_row(r)) for r in rows]
        except Exception as exc:
            logger.debug("读取人工捞回正样本失败（忽略）: %s", exc)
            return []

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_opportunity_deep_dive_status(
        self, opportunity_id: str, status: str
    ) -> dict[str, Any] | None:
        sql = """
            UPDATE public.opportunities
            SET deep_dive_status = %s
            WHERE id = %s::uuid
            RETURNING *
        """
        with self.pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(sql, (status, opportunity_id)).fetchone()
        return _normalize_pg_row(row) if row else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def create_opportunity_report(self, report_data: dict[str, Any]) -> dict[str, Any]:
        from psycopg.types.json import Jsonb

        opp_id = report_data["opportunity_id"]
        ver_sql = """
            SELECT COALESCE(MAX(version), 0) + 1 AS next_ver
            FROM public.opportunity_reports
            WHERE opportunity_id = %s::uuid
        """
        ins_sql = """
            INSERT INTO public.opportunity_reports (
                opportunity_id, version, verdict, executive_summary,
                competitors_json, positioning_md, mvp_blueprint_md,
                gtm_assets_json, citations_json, estimated_cost_usd
            )
            VALUES (%s::uuid, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING *
        """
        with self.pool.connection() as conn:
            with conn.transaction():
                ver_row = conn.execute(ver_sql, (opp_id,)).fetchone()
                next_ver = int((ver_row or {}).get("next_ver") or 1)
                row = conn.execute(
                    ins_sql,
                    (
                        opp_id,
                        next_ver,
                        report_data["verdict"],
                        report_data["executive_summary"],
                        Jsonb(report_data.get("competitors_json") or []),
                        report_data["positioning_md"],
                        report_data["mvp_blueprint_md"],
                        Jsonb(report_data.get("gtm_assets_json") or {}),
                        Jsonb(report_data.get("citations_json") or []),
                        float(report_data.get("estimated_cost_usd") or 0.0),
                    ),
                ).fetchone()
        return _normalize_pg_row(row)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_opportunity_reports(self, opportunity_id: str) -> list[dict[str, Any]]:
        sql = """
            SELECT * FROM public.opportunity_reports
            WHERE opportunity_id = %s::uuid
            ORDER BY version DESC
        """
        with self.pool.connection() as conn:
            rows = conn.execute(sql, (opportunity_id,)).fetchall()
        return [_normalize_pg_row(r) for r in rows]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_latest_opportunity_report(
        self, opportunity_id: str
    ) -> dict[str, Any] | None:
        sql = """
            SELECT * FROM public.opportunity_reports
            WHERE opportunity_id = %s::uuid
            ORDER BY version DESC
            LIMIT 1
        """
        with self.pool.connection() as conn:
            row = conn.execute(sql, (opportunity_id,)).fetchone()
        return _normalize_pg_row(row) if row else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_recent_opportunities_with_embeddings(
        self,
        *,
        days: int = 7,
        limit: int = 80,
        opportunity_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        if opportunity_ids:
            sql_v25 = """
                SELECT *, embedding::text AS embedding_text, title_embedding::text AS title_embedding_text
                FROM public.opportunities
                WHERE id = ANY(%s::uuid[])
                ORDER BY
                    CASE WHEN user_feedback = 'starred' THEN 0 ELSE 1 END,
                    total_score DESC,
                    last_seen_at DESC
                LIMIT %s
            """
            sql_legacy = """
                SELECT *, embedding::text AS embedding_text
                FROM public.opportunities
                WHERE id = ANY(%s::uuid[])
                ORDER BY
                    CASE WHEN user_feedback = 'starred' THEN 0 ELSE 1 END,
                    total_score DESC,
                    last_seen_at DESC
                LIMIT %s
            """
            params: tuple[Any, ...] = (list(opportunity_ids), limit)
        else:
            sql_v25 = """
                SELECT *, embedding::text AS embedding_text, title_embedding::text AS title_embedding_text
                FROM public.opportunities
                WHERE last_seen_at >= now() - make_interval(days => %s)
                  AND coalesce(user_feedback, 'unreviewed') <> 'dismissed'
                ORDER BY
                    CASE WHEN user_feedback = 'starred' THEN 0 ELSE 1 END,
                    total_score DESC,
                    last_seen_at DESC
                LIMIT %s
            """
            sql_legacy = """
                SELECT *, embedding::text AS embedding_text
                FROM public.opportunities
                WHERE last_seen_at >= now() - make_interval(days => %s)
                  AND coalesce(user_feedback, 'unreviewed') <> 'dismissed'
                ORDER BY
                    CASE WHEN user_feedback = 'starred' THEN 0 ELSE 1 END,
                    total_score DESC,
                    last_seen_at DESC
                LIMIT %s
            """
            params = (max(1, int(days)), limit)

        with self.pool.connection() as conn:
            try:
                rows = conn.execute(sql_v25, params).fetchall()
            except Exception as inner_exc:
                if "title_embedding" not in str(inner_exc):
                    raise
                rows = conn.execute(sql_legacy, params).fetchall()
        results: list[dict[str, Any]] = []
        for raw in rows:
            emb_text = raw.get("embedding_text")
            title_emb_text = raw.get("title_embedding_text")
            norm = _normalize_pg_row(raw)
            norm["embedding"] = _parse_pgvector_text(emb_text)
            norm["title_embedding"] = _parse_pgvector_text(title_emb_text)
            results.append(norm)
        return results

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def create_digest_edition(self, edition_data: dict[str, Any]) -> dict[str, Any]:
        from psycopg.types.json import Jsonb

        sql = """
            INSERT INTO public.digest_editions (
                edition_key, title, subtitle, period_days,
                opportunity_ids, clusters_json, drafts_json,
                is_public, estimated_cost_usd
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING *
        """
        params = (
            str(edition_data["edition_key"]),
            str(edition_data["title"]),
            str(edition_data.get("subtitle") or ""),
            int(edition_data.get("period_days") or 7),
            Jsonb(list(edition_data.get("opportunity_ids") or [])),
            Jsonb(list(edition_data.get("clusters_json") or [])),
            Jsonb(dict(edition_data.get("drafts_json") or {})),
            bool(edition_data.get("is_public", False)),
            float(edition_data.get("estimated_cost_usd") or 0.0),
        )
        with self.pool.connection() as conn:
            row = conn.execute(sql, params).fetchone()
        return _normalize_pg_row(row)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_digest_editions(
        self, *, limit: int = 20, public_only: bool = False
    ) -> list[dict[str, Any]]:
        where_clause = "WHERE is_public = true" if public_only else ""
        sql = f"""
            SELECT * FROM public.digest_editions
            {where_clause}
            ORDER BY created_at DESC
            LIMIT %s
        """
        with self.pool.connection() as conn:
            rows = conn.execute(sql, (max(1, int(limit)),)).fetchall()
        return [_normalize_pg_row(r) for r in rows]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_digest_edition_by_id(self, edition_id: str) -> dict[str, Any] | None:
        sql = "SELECT * FROM public.digest_editions WHERE id = %s::uuid LIMIT 1"
        with self.pool.connection() as conn:
            row = conn.execute(sql, (edition_id,)).fetchone()
        return _normalize_pg_row(row) if row else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_digest_edition(
        self, edition_id: str, patch: dict[str, Any]
    ) -> dict[str, Any] | None:
        from psycopg.types.json import Jsonb

        allowed_fields = {
            "title",
            "subtitle",
            "drafts_json",
            "clusters_json",
            "is_public",
            "published_telegram_at",
            "telegram_message_id",
        }
        updates: list[str] = []
        values: list[Any] = []
        for key, val in patch.items():
            if key not in allowed_fields:
                continue
            if key in {"drafts_json", "clusters_json"}:
                updates.append(f"{key} = %s")
                values.append(Jsonb(val))
            elif key == "is_public":
                updates.append("is_public = %s")
                values.append(bool(val))
            else:
                updates.append(f"{key} = %s")
                values.append(val)

        if not updates:
            return self.get_digest_edition_by_id(edition_id)

        updates.append("updated_at = now()")
        values.append(edition_id)
        sql = f"""
            UPDATE public.digest_editions
            SET {', '.join(updates)}
            WHERE id = %s::uuid
            RETURNING *
        """
        with self.pool.connection() as conn:
            row = conn.execute(sql, tuple(values)).fetchone()
        return _normalize_pg_row(row) if row else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_public_opportunities(
        self,
        *,
        limit: int = 30,
        opportunity_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        if opportunity_ids:
            sql = """
                SELECT * FROM public.opportunities
                WHERE is_public = true AND id = ANY(%s::uuid[])
                ORDER BY total_score DESC, last_seen_at DESC
                LIMIT %s
            """
            params: tuple[Any, ...] = (list(opportunity_ids), max(1, int(limit)))
        else:
            sql = """
                SELECT * FROM public.opportunities
                WHERE is_public = true
                ORDER BY total_score DESC, last_seen_at DESC
                LIMIT %s
            """
            params = (max(1, int(limit)),)
        with self.pool.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_to_public_opportunity(_normalize_pg_row(r)) for r in rows]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_feedback_examples_by_embedding(
        self,
        *,
        query_embedding: list[float],
        feedback: str,
        match_threshold: float = 0.68,
        limit: int = 2,
    ) -> list[dict[str, Any]]:
        if not query_embedding:
            return []
        vec_literal = format_pgvector(query_embedding)
        sql = """
            SELECT id, title, category, total_score, pain_point_summary,
                   user_notes, feedback_tags, user_feedback,
                   1 - (embedding <=> %s::vector) AS similarity
            FROM public.opportunities
            WHERE user_feedback = %s
              AND embedding IS NOT NULL
              AND 1 - (embedding <=> %s::vector) >= %s
            ORDER BY embedding <=> %s::vector
            LIMIT %s
        """
        with self.pool.connection() as conn:
            rows = conn.execute(
                sql,
                (vec_literal, feedback, vec_literal, match_threshold, vec_literal, max(1, int(limit))),
            ).fetchall()
        return [_normalize_pg_row(r) for r in rows]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_feedback_samples(
        self, *, feedback: str, limit: int = 20
    ) -> list[dict[str, Any]]:
        sql = """
            SELECT id, title, category, total_score, pain_point_summary,
                   target_audience, tags, workflow_stage, validation_outcome,
                   user_notes, feedback_tags, user_feedback, source_platforms, last_seen_at
            FROM public.opportunities
            WHERE user_feedback = %s
            ORDER BY last_seen_at DESC
            LIMIT %s
        """
        try:
            with self.pool.connection() as conn:
                rows = conn.execute(sql, (feedback, max(1, int(limit)))).fetchall()
            return [_normalize_pg_row(r) for r in rows]
        except Exception as exc:
            if "validation_outcome" not in str(exc):
                raise
            sql_legacy = """
                SELECT id, title, category, total_score, pain_point_summary,
                       target_audience, tags, workflow_stage,
                       user_notes, feedback_tags, user_feedback, source_platforms, last_seen_at
                FROM public.opportunities
                WHERE user_feedback = %s
                ORDER BY last_seen_at DESC
                LIMIT %s
            """
            with self.pool.connection() as conn:
                rows = conn.execute(sql_legacy, (feedback, max(1, int(limit)))).fetchall()
            return [_normalize_pg_row(r) for r in rows]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_preference_profile(
        self, profile_key: str = "default"
    ) -> dict[str, Any] | None:
        sql = "SELECT * FROM public.preference_profiles WHERE profile_key = %s LIMIT 1"
        with self.pool.connection() as conn:
            row = conn.execute(sql, (profile_key,)).fetchone()
        return _normalize_pg_row(row) if row else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def upsert_preference_profile(
        self, profile_data: dict[str, Any], profile_key: str = "default"
    ) -> dict[str, Any]:
        from psycopg.types.json import Jsonb

        sql = """
            INSERT INTO public.preference_profiles (
                profile_key, summary_md, preferred_patterns,
                rejected_patterns, suggested_blacklist, sample_counts, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, now())
            ON CONFLICT (profile_key) DO UPDATE SET
                summary_md = EXCLUDED.summary_md,
                preferred_patterns = EXCLUDED.preferred_patterns,
                rejected_patterns = EXCLUDED.rejected_patterns,
                suggested_blacklist = EXCLUDED.suggested_blacklist,
                sample_counts = EXCLUDED.sample_counts,
                updated_at = now()
            RETURNING *
        """
        params = (
            profile_key,
            str(profile_data.get("summary_md") or ""),
            Jsonb(list(profile_data.get("preferred_patterns") or [])),
            Jsonb(list(profile_data.get("rejected_patterns") or [])),
            Jsonb(list(profile_data.get("suggested_blacklist") or [])),
            Jsonb(dict(profile_data.get("sample_counts") or {})),
        )
        with self.pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(sql, params).fetchone()
        return _normalize_pg_row(row)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_source_quality_metrics(self) -> dict[str, dict[str, Any]]:
        sql = """
            SELECT source_platforms, user_feedback, total_score
            FROM public.opportunities
        """
        with self.pool.connection() as conn:
            rows = conn.execute(sql).fetchall()
        return _aggregate_platform_quality([_normalize_pg_row(r) for r in rows])

    def get_app_setting(self, setting_key: str) -> dict[str, Any] | None:
        sql = """
            SELECT setting_key, value_json, updated_at
            FROM public.app_settings
            WHERE setting_key = %s
            LIMIT 1
        """
        try:
            with self.pool.connection() as conn:
                row = conn.execute(sql, (setting_key,)).fetchone()
            return _normalize_pg_row(row) if row else None
        except Exception as exc:
            err_msg = str(exc)
            if "app_settings" in err_msg or "UndefinedTable" in err_msg:
                logger.warning("app_settings 表尚未创建，返回默认配置: %s", exc)
                return None
            raise

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def upsert_app_setting(
        self, setting_key: str, value_json: dict[str, Any]
    ) -> dict[str, Any]:
        from psycopg.types.json import Jsonb

        sql = """
            INSERT INTO public.app_settings (setting_key, value_json, updated_at)
            VALUES (%s, %s, now())
            ON CONFLICT (setting_key) DO UPDATE SET
                value_json = EXCLUDED.value_json,
                updated_at = now()
            RETURNING setting_key, value_json, updated_at
        """
        with self.pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(
                    sql, (setting_key, Jsonb(dict(value_json or {})))
                ).fetchone()
        return _normalize_pg_row(row)

    def match_similar_themes(
        self,
        query_embedding: list[float],
        match_threshold: float = 0.72,
        match_count: int = 5,
    ) -> list[dict[str, Any]]:
        if not query_embedding:
            return []
        vec_literal = format_pgvector(query_embedding)
        sql_anchored = """
            SELECT *,
                   centroid_embedding::text AS centroid_embedding_text,
                   title_embedding::text AS title_embedding_text,
                   1 - (COALESCE(title_embedding, centroid_embedding) <=> %s::vector) AS title_similarity,
                   CASE
                     WHEN centroid_embedding IS NOT NULL
                     THEN 1 - (centroid_embedding <=> %s::vector)
                     ELSE NULL
                   END AS centroid_similarity,
                   1 - (COALESCE(title_embedding, centroid_embedding) <=> %s::vector) AS similarity
            FROM public.problem_themes
            WHERE COALESCE(title_embedding, centroid_embedding) IS NOT NULL
              AND status <> 'archived'
              AND 1 - (COALESCE(title_embedding, centroid_embedding) <=> %s::vector) >= %s
            ORDER BY COALESCE(title_embedding, centroid_embedding) <=> %s::vector
            LIMIT %s
        """
        sql_legacy = """
            SELECT *,
                   centroid_embedding::text AS centroid_embedding_text,
                   1 - (centroid_embedding <=> %s::vector) AS title_similarity,
                   1 - (centroid_embedding <=> %s::vector) AS centroid_similarity,
                   1 - (centroid_embedding <=> %s::vector) AS similarity
            FROM public.problem_themes
            WHERE centroid_embedding IS NOT NULL
              AND status <> 'archived'
              AND 1 - (centroid_embedding <=> %s::vector) >= %s
            ORDER BY centroid_embedding <=> %s::vector
            LIMIT %s
        """
        try:
            with self.pool.connection() as conn:
                try:
                    rows = conn.execute(
                        sql_anchored,
                        (
                            vec_literal,
                            vec_literal,
                            vec_literal,
                            vec_literal,
                            match_threshold,
                            vec_literal,
                            match_count,
                        ),
                    ).fetchall()
                except Exception as inner_exc:
                    if "title_embedding" not in str(inner_exc):
                        raise
                    rows = conn.execute(
                        sql_legacy,
                        (
                            vec_literal,
                            vec_literal,
                            vec_literal,
                            vec_literal,
                            match_threshold,
                            vec_literal,
                            match_count,
                        ),
                    ).fetchall()
            results: list[dict[str, Any]] = []
            for r in rows:
                norm = _normalize_pg_row(r)
                norm["centroid_embedding"] = _parse_pgvector_text(
                    norm.pop("centroid_embedding_text", None)
                )
                norm["title_embedding"] = _parse_pgvector_text(
                    norm.pop("title_embedding_text", None)
                )
                results.append(norm)
            return results
        except Exception as exc:
            if "problem_themes" in str(exc) or "UndefinedTable" in str(exc):
                logger.warning("problem_themes 表尚未创建，跳过主题匹配: %s", exc)
                return []
            raise

    def create_problem_theme(self, theme_data: dict[str, Any]) -> dict[str, Any]:
        from psycopg.types.json import Jsonb  # noqa: F401

        emb = theme_data.get("centroid_embedding")
        vec_literal = format_pgvector(emb) if emb else None
        title_emb = theme_data.get("title_embedding")
        title_vec_literal = format_pgvector(title_emb) if title_emb else vec_literal
        sql_with_title = """
            INSERT INTO public.problem_themes (
                title, summary, category, status, is_watched, watch_notes,
                evidence_count, opportunity_count, source_platforms,
                paid_evidence_count, recent_7d_count, evidence_score,
                avg_opportunity_score, max_personal_fit_score, theme_score,
                centroid_embedding, title_embedding, first_seen_at, last_seen_at
            )
            VALUES (
                %s, %s, %s, %s, %s, %s,
                %s, %s, %s,
                %s, %s, %s,
                %s, %s, %s,
                %s::vector, %s::vector, COALESCE(%s, now()), COALESCE(%s, now())
            )
            RETURNING *
        """
        sql_legacy = """
            INSERT INTO public.problem_themes (
                title, summary, category, status, is_watched, watch_notes,
                evidence_count, opportunity_count, source_platforms,
                paid_evidence_count, recent_7d_count, evidence_score,
                avg_opportunity_score, max_personal_fit_score, theme_score,
                centroid_embedding, first_seen_at, last_seen_at
            )
            VALUES (
                %s, %s, %s, %s, %s, %s,
                %s, %s, %s,
                %s, %s, %s,
                %s, %s, %s,
                %s::vector, COALESCE(%s, now()), COALESCE(%s, now())
            )
            RETURNING *
        """
        base_params = (
            theme_data["title"],
            theme_data.get("summary") or "",
            theme_data.get("category") or "微工具/垂直SaaS",
            theme_data.get("status") or "emerging",
            bool(theme_data.get("is_watched", False)),
            theme_data.get("watch_notes"),
            int(theme_data.get("evidence_count") or 1),
            int(theme_data.get("opportunity_count") or 1),
            list(theme_data.get("source_platforms") or []),
            int(theme_data.get("paid_evidence_count") or 0),
            int(theme_data.get("recent_7d_count") or 1),
            int(theme_data.get("evidence_score") or 0),
            int(theme_data.get("avg_opportunity_score") or 0),
            int(theme_data["max_personal_fit_score"])
            if theme_data.get("max_personal_fit_score") is not None
            else None,
            int(theme_data.get("theme_score") or 0),
            vec_literal,
        )
        tail_params = (
            _parse_datetime(theme_data.get("first_seen_at")),
            _parse_datetime(theme_data.get("last_seen_at")),
        )
        try:
            with self.pool.connection() as conn:
                with conn.transaction():
                    row = conn.execute(
                        sql_with_title, (*base_params, title_vec_literal, *tail_params)
                    ).fetchone()
        except Exception as exc:
            if "title_embedding" not in str(exc):
                raise
            with self.pool.connection() as conn:
                with conn.transaction():
                    row = conn.execute(
                        sql_legacy, (*base_params, *tail_params)
                    ).fetchone()
        return _strip_theme_embedding(_normalize_pg_row(row))

    def update_problem_theme(
        self, theme_id: str, updates: dict[str, Any]
    ) -> dict[str, Any] | None:
        allowed = {
            "title",
            "summary",
            "category",
            "status",
            "is_watched",
            "watch_notes",
            "evidence_count",
            "opportunity_count",
            "source_platforms",
            "paid_evidence_count",
            "recent_7d_count",
            "evidence_score",
            "avg_opportunity_score",
            "max_personal_fit_score",
            "theme_score",
            "last_seen_at",
            "last_alerted_at",
            "last_alert_type",
        }
        set_clauses: list[str] = []
        params: list[Any] = []
        has_title_emb_update = False
        for key, val in updates.items():
            if key == "centroid_embedding" and val is not None:
                set_clauses.append("centroid_embedding = %s::vector")
                params.append(format_pgvector(val))
            elif key == "title_embedding" and val is not None:
                set_clauses.append("title_embedding = %s::vector")
                params.append(format_pgvector(val))
                has_title_emb_update = True
            elif key in allowed:
                set_clauses.append(f"{key} = %s")
                if key in ("last_seen_at", "last_alerted_at"):
                    params.append(_parse_datetime(val) or val)
                else:
                    params.append(val)
        if not set_clauses:
            return self.get_problem_theme_by_id(theme_id)
        sql = f"""
            UPDATE public.problem_themes
            SET {', '.join(set_clauses)}
            WHERE id = %s::uuid
            RETURNING *
        """
        try:
            with self.pool.connection() as conn:
                with conn.transaction():
                    row = conn.execute(sql, [*params, theme_id]).fetchone()
        except Exception as exc:
            if not has_title_emb_update or "title_embedding" not in str(exc):
                raise
            filtered_updates = {k: v for k, v in updates.items() if k != "title_embedding"}
            return self.update_problem_theme(theme_id, filtered_updates)
        return _strip_theme_embedding(_normalize_pg_row(row)) if row else None

    def get_problem_theme_by_id(
        self, theme_id: str, *, include_embedding: bool = False
    ) -> dict[str, Any] | None:
        extra_with_title = (
            ", centroid_embedding::text AS centroid_embedding_text, title_embedding::text AS title_embedding_text"
            if include_embedding
            else ""
        )
        extra_legacy = (
            ", centroid_embedding::text AS centroid_embedding_text"
            if include_embedding
            else ""
        )
        sql_with_title = f"SELECT *{extra_with_title} FROM public.problem_themes WHERE id = %s::uuid LIMIT 1"
        sql_legacy = f"SELECT *{extra_legacy} FROM public.problem_themes WHERE id = %s::uuid LIMIT 1"
        try:
            with self.pool.connection() as conn:
                try:
                    row = conn.execute(sql_with_title, (theme_id,)).fetchone()
                except Exception as inner_exc:
                    if not include_embedding or "title_embedding" not in str(inner_exc):
                        raise
                    row = conn.execute(sql_legacy, (theme_id,)).fetchone()
            if not row:
                return None
            norm = _normalize_pg_row(row)
            if include_embedding:
                norm["centroid_embedding"] = _parse_pgvector_text(
                    norm.pop("centroid_embedding_text", None)
                )
                norm["title_embedding"] = _parse_pgvector_text(
                    norm.pop("title_embedding_text", None)
                )
                return norm
            return _strip_theme_embedding(norm)
        except Exception as exc:
            if "problem_themes" in str(exc) or "UndefinedTable" in str(exc):
                return None
            raise

    def list_problem_themes(
        self,
        *,
        status: str | None = None,
        watched_only: bool = False,
        category: str | None = None,
        query: str | None = None,
        sort_by: str = "theme_score",
        limit: int = 30,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        conditions: list[str] = []
        params: list[Any] = []
        if status:
            conditions.append("status = %s")
            params.append(status)
        if watched_only:
            conditions.append("is_watched = true")
        if category:
            conditions.append("category = %s")
            params.append(category)
        if query and query.strip():
            like_kw = f"%{query.strip()}%"
            conditions.append("(title ILIKE %s OR summary ILIKE %s OR COALESCE(watch_notes, '') ILIKE %s)")
            params.extend([like_kw, like_kw, like_kw])
        where_sql = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        safe_sort = sort_by if sort_by in ALLOWED_THEME_SORT_FIELDS else "theme_score"
        count_sql = f"SELECT COUNT(*) AS total FROM public.problem_themes {where_sql}"
        list_sql = f"""
            SELECT * FROM public.problem_themes
            {where_sql}
            ORDER BY {safe_sort} DESC, last_seen_at DESC
            LIMIT %s OFFSET %s
        """
        try:
            with self.pool.connection() as conn:
                total_row = conn.execute(count_sql, params).fetchone()
                total = int((total_row or {}).get("total") or 0)
                rows = conn.execute(list_sql, [*params, limit, offset]).fetchall()
            return [_strip_theme_embedding(_normalize_pg_row(r)) for r in rows], total
        except Exception as exc:
            if "problem_themes" in str(exc) or "UndefinedTable" in str(exc):
                logger.warning("problem_themes 表尚未创建，返回空列表: %s", exc)
                return [], 0
            raise

    def set_opportunity_theme_id(
        self, opportunity_id: str, theme_id: str | None
    ) -> None:
        sql = "UPDATE public.opportunities SET theme_id = %s::uuid WHERE id = %s::uuid"
        with self.pool.connection() as conn:
            with conn.transaction():
                conn.execute(sql, (theme_id, opportunity_id))

    def list_opportunities_by_theme(
        self, theme_id: str, limit: int = 50
    ) -> list[dict[str, Any]]:
        sql = """
            SELECT * FROM public.opportunities
            WHERE theme_id = %s::uuid
            ORDER BY total_score DESC, last_seen_at DESC
            LIMIT %s
        """
        try:
            with self.pool.connection() as conn:
                rows = conn.execute(sql, (theme_id, limit)).fetchall()
            return [_strip_embedding(_normalize_pg_row(r)) for r in rows]
        except Exception as exc:
            if "theme_id" in str(exc):
                return []
            raise

    def mark_theme_alerted(self, theme_id: str, alert_type: str) -> None:
        sql = """
            UPDATE public.problem_themes
            SET last_alerted_at = now(), last_alert_type = %s
            WHERE id = %s::uuid
        """
        with self.pool.connection() as conn:
            with conn.transaction():
                conn.execute(sql, (alert_type, theme_id))

    def update_opportunity_push_meta(
        self,
        opportunity_id: str,
        *,
        rerank_reason: str | None = None,
        is_exploration: bool | None = None,
    ) -> None:
        sets: list[str] = []
        params: list[Any] = []
        if rerank_reason is not None:
            sets.append("rerank_reason = %s")
            params.append(rerank_reason)
        if is_exploration is not None:
            sets.append("is_exploration = %s")
            params.append(bool(is_exploration))
        if not sets:
            return
        params.append(opportunity_id)
        sql = f"UPDATE public.opportunities SET {', '.join(sets)} WHERE id = %s::uuid"
        try:
            with self.pool.connection() as conn:
                with conn.transaction():
                    conn.execute(sql, params)
        except Exception as exc:
            if "rerank_reason" in str(exc) or "is_exploration" in str(exc):
                return
            raise

    def sample_rejected_signals_for_audit(
        self, *, days: int = 7, limit: int = 20
    ) -> list[dict[str, Any]]:
        sql = """
            SELECT *
            FROM public.raw_signals
            WHERE status = 'rejected'
              AND fetched_at >= now() - make_interval(days => %s)
            ORDER BY
              CASE WHEN audit_verdict IS NULL THEN 0 ELSE 1 END,
              random()
            LIMIT %s
        """
        try:
            with self.pool.connection() as conn:
                rows = conn.execute(sql, (max(1, int(days)), max(1, int(limit)))).fetchall()
            return [_serialize_run_signal(_normalize_pg_row(r)) for r in rows]
        except Exception as exc:
            if "audit_verdict" in str(exc):
                sql_legacy = """
                    SELECT *
                    FROM public.raw_signals
                    WHERE status = 'rejected'
                      AND fetched_at >= now() - make_interval(days => %s)
                    ORDER BY random()
                    LIMIT %s
                """
                with self.pool.connection() as conn:
                    rows = conn.execute(sql_legacy, (max(1, int(days)), max(1, int(limit)))).fetchall()
                return [_serialize_run_signal(_normalize_pg_row(r)) for r in rows]
            raise

    def record_signal_audit_verdict(
        self, signal_id: str, verdict: str, note: str | None = None
    ) -> dict[str, Any] | None:
        if verdict == "false_negative":
            self.rescue_raw_signal(signal_id, note=note or "盲审抽检识别为误杀")
        sql = """
            UPDATE public.raw_signals
            SET audit_verdict = %s, audited_at = now()
            WHERE id = %s::uuid
            RETURNING *
        """
        try:
            with self.pool.connection() as conn:
                with conn.transaction():
                    row = conn.execute(sql, (verdict, signal_id)).fetchone()
            return _serialize_run_signal(_normalize_pg_row(row)) if row else None
        except Exception as exc:
            if "audit_verdict" in str(exc):
                return None
            raise

    def get_audit_stats(self, days: int = 30) -> dict[str, Any]:
        sql = """
            SELECT
              COUNT(*) FILTER (WHERE audit_verdict IS NOT NULL) AS audited_total,
              COUNT(*) FILTER (WHERE audit_verdict = 'false_negative') AS false_negative_count,
              COUNT(*) FILTER (WHERE audit_verdict = 'true_negative') AS true_negative_count
            FROM public.raw_signals
            WHERE fetched_at >= now() - make_interval(days => %s)
        """
        try:
            with self.pool.connection() as conn:
                row = conn.execute(sql, (max(1, int(days)),)).fetchone() or {}
            total = int(row.get("audited_total") or 0)
            fn = int(row.get("false_negative_count") or 0)
            tn = int(row.get("true_negative_count") or 0)
            fnr = round((fn / total) * 100, 1) if total > 0 else 0.0
            return {
                "audited_total": total,
                "false_negative_count": fn,
                "true_negative_count": tn,
                "false_negative_rate": fnr,
            }
        except Exception as exc:
            if "audit_verdict" in str(exc):
                return {
                    "audited_total": 0,
                    "false_negative_count": 0,
                    "true_negative_count": 0,
                    "false_negative_rate": 0.0,
                }
            raise

    def create_source_proposals(
        self, proposals: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        if not proposals:
            return []
        sql = """
            INSERT INTO public.source_proposals
                (target_source_name, proposal_type, proposed_value, rationale, status)
            VALUES (%s, %s, %s, %s, 'pending')
            RETURNING *
        """
        params = [
            (
                str(p["target_source_name"]),
                str(p["proposal_type"]),
                str(p["proposed_value"]),
                str(p.get("rationale") or ""),
            )
            for p in proposals
        ]
        created: list[dict[str, Any]] = []
        with self.pool.connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.executemany(sql, params, returning=True)
                    while True:
                        rows = cur.fetchall()
                        created.extend(_normalize_pg_row(r) for r in rows)
                        if not cur.nextset():
                            break
        return created

    def list_source_proposals(
        self, *, status: str | None = None, limit: int = 30
    ) -> list[dict[str, Any]]:
        where_sql = "WHERE status = %s" if status else ""
        params: list[Any] = [status] if status else []
        params.append(max(1, int(limit)))
        sql = f"""
            SELECT * FROM public.source_proposals
            {where_sql}
            ORDER BY created_at DESC
            LIMIT %s
        """
        try:
            with self.pool.connection() as conn:
                rows = conn.execute(sql, params).fetchall()
            return [_normalize_pg_row(r) for r in rows]
        except Exception as exc:
            if "source_proposals" in str(exc) or "UndefinedTable" in str(exc):
                return []
            raise

    def update_source_proposal_status(
        self, proposal_id: str, status: str
    ) -> dict[str, Any] | None:
        sql = """
            UPDATE public.source_proposals
            SET status = %s, resolved_at = now()
            WHERE id = %s::uuid
            RETURNING *
        """
        with self.pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(sql, (status, proposal_id)).fetchone()
        return _normalize_pg_row(row) if row else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def mark_opportunity_unscored(self, opportunity_id: str) -> dict[str, Any] | None:
        select_sql = "SELECT tags FROM public.opportunities WHERE id = %s::uuid FOR UPDATE"
        update_sql = """
            UPDATE public.opportunities
            SET total_score = 0,
                personal_fit_score = NULL,
                tags = %s::text[]
            WHERE id = %s::uuid
            RETURNING *
        """
        with self.pool.connection() as conn:
            with conn.transaction():
                existing = conn.execute(select_sql, (opportunity_id,)).fetchone()
                if not existing:
                    return None
                tags = [str(t) for t in (existing.get("tags") or []) if str(t).strip()]
                if not any(t.strip().lower() == "unscored" for t in tags):
                    tags.append("unscored")
                row = conn.execute(update_sql, (tags, opportunity_id)).fetchone()
        return _normalize_pg_row(row) if row else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_themed_opportunities_with_embeddings(
        self, *, limit: int = 2000
    ) -> list[dict[str, Any]]:
        sql_v25 = """
            SELECT *, embedding::text AS embedding_text, title_embedding::text AS title_embedding_text
            FROM public.opportunities
            WHERE theme_id IS NOT NULL
            ORDER BY last_seen_at DESC
            LIMIT %s
        """
        sql_legacy = """
            SELECT *, embedding::text AS embedding_text
            FROM public.opportunities
            WHERE theme_id IS NOT NULL
            ORDER BY last_seen_at DESC
            LIMIT %s
        """
        with self.pool.connection() as conn:
            try:
                rows = conn.execute(sql_v25, (max(1, int(limit)),)).fetchall()
            except Exception as inner_exc:
                if "title_embedding" not in str(inner_exc):
                    raise
                rows = conn.execute(sql_legacy, (max(1, int(limit)),)).fetchall()
        results: list[dict[str, Any]] = []
        for raw in rows:
            emb_text = raw.get("embedding_text")
            title_emb_text = raw.get("title_embedding_text")
            norm = _normalize_pg_row(raw)
            norm["embedding"] = _parse_pgvector_text(emb_text)
            norm["title_embedding"] = _parse_pgvector_text(title_emb_text)
            results.append(norm)
        return results

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_all_opportunities_with_embeddings(
        self, *, limit: int = 5000
    ) -> list[dict[str, Any]]:
        sql_v25 = """
            SELECT *, embedding::text AS embedding_text, title_embedding::text AS title_embedding_text
            FROM public.opportunities
            ORDER BY first_seen_at ASC, last_seen_at ASC
            LIMIT %s
        """
        sql_legacy = """
            SELECT *, embedding::text AS embedding_text
            FROM public.opportunities
            ORDER BY first_seen_at ASC, last_seen_at ASC
            LIMIT %s
        """
        with self.pool.connection() as conn:
            try:
                rows = conn.execute(sql_v25, (max(1, int(limit)),)).fetchall()
            except Exception as inner_exc:
                if "title_embedding" not in str(inner_exc):
                    raise
                rows = conn.execute(sql_legacy, (max(1, int(limit)),)).fetchall()
        results: list[dict[str, Any]] = []
        for raw in rows:
            emb_text = raw.get("embedding_text")
            title_emb_text = raw.get("title_embedding_text")
            norm = _normalize_pg_row(raw)
            norm["embedding"] = _parse_pgvector_text(emb_text)
            norm["title_embedding"] = _parse_pgvector_text(title_emb_text)
            results.append(norm)
        return results

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_opportunity_title_embedding(
        self, opportunity_id: str, title_embedding: list[float]
    ) -> bool:
        if not opportunity_id or not title_embedding:
            return False
        sql = """
            UPDATE public.opportunities
            SET title_embedding = %s::vector
            WHERE id = %s::uuid
        """
        with self.pool.connection() as conn:
            with conn.transaction():
                cur = conn.execute(sql, (format_pgvector(title_embedding), opportunity_id))
                return cur.rowcount > 0

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_opportunities_missing_title_embedding(
        self, *, limit: int = 500
    ) -> list[dict[str, Any]]:
        sql = """
            SELECT id, title, pain_point_summary, category, theme_id, first_seen_at, last_seen_at
            FROM public.opportunities
            WHERE title_embedding IS NULL
            ORDER BY first_seen_at ASC, last_seen_at ASC
            LIMIT %s
        """
        with self.pool.connection() as conn:
            rows = conn.execute(sql, (max(1, int(limit)),)).fetchall()
        return [_normalize_pg_row(r) for r in rows]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_scored_opportunities_for_rescan(
        self,
        *,
        limit: int = 500,
        only_unchecked: bool = True,
        opportunity_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        conditions: list[str] = [
            "total_score > 0",
            "NOT EXISTS (SELECT 1 FROM unnest(COALESCE(tags, '{}'::text[])) AS t WHERE lower(t) = 'unscored')",
        ]
        params: list[Any] = []
        clean_ids = [str(x).strip() for x in (opportunity_ids or []) if str(x).strip()]
        if clean_ids:
            conditions.append("id = ANY(%s::uuid[])")
            params.append(clean_ids)
        elif only_unchecked:
            conditions.append("free_counterpart_checked_at IS NULL")
        where_sql = " AND ".join(conditions)
        sql = f"""
            SELECT *
            FROM public.opportunities
            WHERE {where_sql}
            ORDER BY COALESCE(total_score * 0.6 + personal_fit_score * 0.4, total_score::numeric) DESC NULLS LAST,
                     total_score DESC,
                     last_seen_at DESC
            LIMIT %s
        """
        params.append(max(1, int(limit)))
        with self.pool.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_normalize_pg_row(r) for r in rows]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_opportunity_score_audit(
        self,
        opportunity_id: str,
        *,
        total_score: int,
        raw_total_score: int | None,
        score_cap_reason: str | None,
        quadrant: str | None = None,
        scores: dict[str, Any] | None = None,
        risks_and_traps: str | None = None,
        monetization_model: str | None = None,
        card_v2_json: dict[str, Any] | None = None,
        enrichment_json: dict[str, Any] | None = None,
        free_counterpart_checked_at: str | None = None,
    ) -> dict[str, Any] | None:
        from psycopg.types.json import Jsonb

        sets: list[str] = [
            "total_score = %s",
            "raw_total_score = %s",
            "score_cap_reason = %s",
            "free_counterpart_checked_at = COALESCE(%s::timestamptz, now())",
        ]
        params: list[Any] = [
            int(total_score),
            int(raw_total_score) if raw_total_score is not None else int(total_score),
            score_cap_reason,
            free_counterpart_checked_at,
        ]
        if quadrant is not None:
            sets.append("quadrant = %s")
            params.append(quadrant)
        if scores is not None:
            sets.append("scores = %s")
            params.append(Jsonb(scores))
        if risks_and_traps is not None:
            sets.append("risks_and_traps = %s")
            params.append(risks_and_traps)
        if monetization_model is not None:
            sets.append("monetization_model = %s")
            params.append(monetization_model)
        if card_v2_json is not None:
            sets.append("card_v2_json = %s")
            params.append(Jsonb(card_v2_json))
        if enrichment_json is not None:
            sets.append("enrichment_json = %s")
            params.append(Jsonb(enrichment_json))
        params.append(opportunity_id)
        sql = f"""
            UPDATE public.opportunities
            SET {', '.join(sets)}
            WHERE id = %s::uuid
            RETURNING *
        """
        with self.pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(sql, params).fetchone()
        return _normalize_pg_row(row) if row else None


class SupabaseRepository(BaseRepository):
    """基于 Supabase (PostgreSQL + pgvector) 的持久化仓库。"""

    def __init__(self, url: str, service_role_key: str) -> None:
        from supabase import create_client

        self.client = create_client(url, service_role_key)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def sync_sources_config(self, sources: list[SourceConfig]) -> None:
        if not sources:
            return
        existing_resp = self.client.table("sources_config").select("source_name").execute()
        existing_names = {
            str(r.get("source_name")) for r in (existing_resp.data or []) if r.get("source_name")
        }
        new_rows = [
            {
                "source_name": src.name,
                "source_platform": src.platform,
                "collector_type": src.collector,
                "config_json": src.params,
                "enabled": src.enabled,
                "source_role": getattr(src, "role", "demand") or "demand",
                "updated_at": _iso_now(),
            }
            for src in sources
            if src.name not in existing_names
        ]
        if new_rows:
            try:
                self.client.table("sources_config").insert(new_rows).execute()
            except Exception as exc:
                if "source_role" not in str(exc):
                    raise
                for row in new_rows:
                    row.pop("source_role", None)
                self.client.table("sources_config").insert(new_rows).execute()

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_source_run_status(self, source_name: str, error: str | None = None) -> None:
        payload = {
            "last_run_at": _iso_now(),
            "last_error": error[:1000] if error else None,
            "updated_at": _iso_now(),
        }
        self.client.table("sources_config").update(payload).eq("source_name", source_name).execute()

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def insert_raw_signals(
        self,
        signals: list[dict[str, Any]],
        run_id: str | None = None,
        source_role: str = "demand",
    ) -> list[dict[str, Any]]:
        if not signals:
            return []

        deduped_by_hash: dict[str, dict[str, Any]] = {}
        for item in signals:
            norm_url = normalize_url(item["url"])
            url_hash = compute_url_hash(norm_url)
            if url_hash in deduped_by_hash:
                continue
            eff_role = str(item.get("source_role") or source_role or "demand")
            meta = dict(item.get("engagement_meta") or {})
            meta.setdefault("_source_role", eff_role)
            row = {
                "url_hash": url_hash,
                "source_platform": item["source_platform"],
                "source_name": item["source_name"],
                "url": norm_url,
                "title": item["title"],
                "raw_content": item["raw_content"],
                "author": item.get("author"),
                "engagement_meta": meta,
                "published_at": item.get("published_at"),
                "status": "pending",
                "source_role": eff_role,
            }
            eff_run_id = run_id or item.get("run_id")
            if eff_run_id:
                row["run_id"] = eff_run_id
            deduped_by_hash[url_hash] = row

        rows = list(deduped_by_hash.values())
        try:
            resp = (
                self.client.table("raw_signals")
                .upsert(rows, on_conflict="url_hash", ignore_duplicates=True)
                .execute()
            )
            return resp.data or []
        except Exception as exc:
            if "source_role" not in str(exc):
                raise
            for r in rows:
                r.pop("source_role", None)
            resp = (
                self.client.table("raw_signals")
                .upsert(rows, on_conflict="url_hash", ignore_duplicates=True)
                .execute()
            )
            return resp.data or []

    def attach_signals_to_run(self, signal_ids: list[str], run_id: str) -> None:
        clean_ids = [sid for sid in dict.fromkeys(signal_ids) if sid]
        if not clean_ids or not run_id:
            return
        self.client.table("raw_signals").update({"run_id": run_id}).in_("id", clean_ids).execute()

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_opportunity_deep_dive_status(
        self, opportunity_id: str, status: str
    ) -> dict[str, Any] | None:
        resp = (
            self.client.table("opportunities")
            .update({"deep_dive_status": status})
            .eq("id", opportunity_id)
            .execute()
        )
        rows = resp.data or []
        return _strip_embedding(rows[0]) if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def create_opportunity_report(self, report_data: dict[str, Any]) -> dict[str, Any]:
        opp_id = report_data["opportunity_id"]
        existing = (
            self.client.table("opportunity_reports")
            .select("version")
            .eq("opportunity_id", opp_id)
            .order("version", desc=True)
            .limit(1)
            .execute()
            .data
            or []
        )
        next_ver = int(existing[0]["version"]) + 1 if existing else 1
        payload = {
            "opportunity_id": opp_id,
            "version": next_ver,
            "verdict": report_data["verdict"],
            "executive_summary": report_data["executive_summary"],
            "competitors_json": report_data.get("competitors_json") or [],
            "positioning_md": report_data["positioning_md"],
            "mvp_blueprint_md": report_data["mvp_blueprint_md"],
            "gtm_assets_json": report_data.get("gtm_assets_json") or {},
            "citations_json": report_data.get("citations_json") or [],
            "estimated_cost_usd": float(report_data.get("estimated_cost_usd") or 0.0),
        }
        resp = self.client.table("opportunity_reports").insert(payload).execute()
        return (resp.data or [payload])[0]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_opportunity_reports(self, opportunity_id: str) -> list[dict[str, Any]]:
        resp = (
            self.client.table("opportunity_reports")
            .select("*")
            .eq("opportunity_id", opportunity_id)
            .order("version", desc=True)
            .execute()
        )
        return resp.data or []

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_latest_opportunity_report(
        self, opportunity_id: str
    ) -> dict[str, Any] | None:
        resp = (
            self.client.table("opportunity_reports")
            .select("*")
            .eq("opportunity_id", opportunity_id)
            .order("version", desc=True)
            .limit(1)
            .execute()
        )
        rows = resp.data or []
        return rows[0] if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_existing_url_hashes(self, url_hashes: list[str]) -> set[str]:
        clean_hashes = [h for h in dict.fromkeys(url_hashes) if h]
        if not clean_hashes:
            return set()
        existing: set[str] = set()
        chunk_size = 100
        for idx in range(0, len(clean_hashes), chunk_size):
            chunk = clean_hashes[idx : idx + chunk_size]
            resp = (
                self.client.table("raw_signals")
                .select("url_hash")
                .in_("url_hash", chunk)
                .execute()
            )
            existing.update(row["url_hash"] for row in (resp.data or []) if row.get("url_hash"))
        return existing

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_pending_raw_signals(self, limit: int = 200) -> list[dict[str, Any]]:
        resp = (
            self.client.table("raw_signals")
            .select("*")
            .eq("status", "pending")
            .order("fetched_at", desc=True)
            .limit(limit * 2)
            .execute()
        )
        items = [
            r
            for r in (resp.data or [])
            if (r.get("source_role") or (r.get("engagement_meta") or {}).get("_source_role") or "demand")
            == "demand"
        ]
        return items[:limit]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_supply_signals(
        self, limit: int = 40, source_name: str | None = None
    ) -> list[dict[str, Any]]:
        req = (
            self.client.table("raw_signals")
            .select("*")
            .order("fetched_at", desc=True)
            .limit(max(limit * 4, 100))
        )
        if source_name:
            req = req.eq("source_name", source_name)
        resp = req.execute()
        items = [
            r
            for r in (resp.data or [])
            if (r.get("source_role") == "supply")
            or ((r.get("engagement_meta") or {}).get("_source_role") == "supply")
        ]
        return items[:limit]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_opportunity_deep_dive_status(
        self, opportunity_id: str, status: str
    ) -> dict[str, Any] | None:
        resp = (
            self.client.table("opportunities")
            .update({"deep_dive_status": status})
            .eq("id", opportunity_id)
            .execute()
        )
        rows = resp.data or []
        return _strip_embedding(rows[0]) if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def create_opportunity_report(self, report_data: dict[str, Any]) -> dict[str, Any]:
        opp_id = report_data["opportunity_id"]
        existing = (
            self.client.table("opportunity_reports")
            .select("version")
            .eq("opportunity_id", opp_id)
            .order("version", desc=True)
            .limit(1)
            .execute()
            .data
            or []
        )
        next_ver = int(existing[0]["version"]) + 1 if existing else 1
        payload = {
            "opportunity_id": opp_id,
            "version": next_ver,
            "verdict": report_data["verdict"],
            "executive_summary": report_data["executive_summary"],
            "competitors_json": report_data.get("competitors_json") or [],
            "positioning_md": report_data["positioning_md"],
            "mvp_blueprint_md": report_data["mvp_blueprint_md"],
            "gtm_assets_json": report_data.get("gtm_assets_json") or {},
            "citations_json": report_data.get("citations_json") or [],
            "estimated_cost_usd": float(report_data.get("estimated_cost_usd") or 0.0),
        }
        resp = self.client.table("opportunity_reports").insert(payload).execute()
        return (resp.data or [payload])[0]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_opportunity_reports(self, opportunity_id: str) -> list[dict[str, Any]]:
        resp = (
            self.client.table("opportunity_reports")
            .select("*")
            .eq("opportunity_id", opportunity_id)
            .order("version", desc=True)
            .execute()
        )
        return resp.data or []

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_latest_opportunity_report(
        self, opportunity_id: str
    ) -> dict[str, Any] | None:
        resp = (
            self.client.table("opportunity_reports")
            .select("*")
            .eq("opportunity_id", opportunity_id)
            .order("version", desc=True)
            .limit(1)
            .execute()
        )
        rows = resp.data or []
        return rows[0] if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_active_blacklist(self) -> list[str]:
        resp = (
            self.client.table("blacklist_rules")
            .select("keyword")
            .eq("active", True)
            .execute()
        )
        return [row["keyword"] for row in (resp.data or []) if row.get("keyword")]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_recent_negative_samples(
        self, min_score: int = 75, lookback_days: int = 30, limit: int = 5
    ) -> list[dict[str, Any]]:
        since_iso = (_utc_now() - timedelta(days=lookback_days)).isoformat()
        resp = (
            self.client.table("opportunities")
            .select("id, title, category, total_score, pain_point_summary, user_notes, feedback_tags")
            .eq("user_feedback", "dismissed")
            .gte("total_score", min_score)
            .gte("last_seen_at", since_iso)
            .order("last_seen_at", desc=True)
            .limit(limit)
            .execute()
        )
        return resp.data or []

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_opportunity_deep_dive_status(
        self, opportunity_id: str, status: str
    ) -> dict[str, Any] | None:
        resp = (
            self.client.table("opportunities")
            .update({"deep_dive_status": status})
            .eq("id", opportunity_id)
            .execute()
        )
        rows = resp.data or []
        return _strip_embedding(rows[0]) if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def create_opportunity_report(self, report_data: dict[str, Any]) -> dict[str, Any]:
        opp_id = report_data["opportunity_id"]
        existing = (
            self.client.table("opportunity_reports")
            .select("version")
            .eq("opportunity_id", opp_id)
            .order("version", desc=True)
            .limit(1)
            .execute()
            .data
            or []
        )
        next_ver = int(existing[0]["version"]) + 1 if existing else 1
        payload = {
            "opportunity_id": opp_id,
            "version": next_ver,
            "verdict": report_data["verdict"],
            "executive_summary": report_data["executive_summary"],
            "competitors_json": report_data.get("competitors_json") or [],
            "positioning_md": report_data["positioning_md"],
            "mvp_blueprint_md": report_data["mvp_blueprint_md"],
            "gtm_assets_json": report_data.get("gtm_assets_json") or {},
            "citations_json": report_data.get("citations_json") or [],
            "estimated_cost_usd": float(report_data.get("estimated_cost_usd") or 0.0),
        }
        resp = self.client.table("opportunity_reports").insert(payload).execute()
        return (resp.data or [payload])[0]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_opportunity_reports(self, opportunity_id: str) -> list[dict[str, Any]]:
        resp = (
            self.client.table("opportunity_reports")
            .select("*")
            .eq("opportunity_id", opportunity_id)
            .order("version", desc=True)
            .execute()
        )
        return resp.data or []

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_latest_opportunity_report(
        self, opportunity_id: str
    ) -> dict[str, Any] | None:
        resp = (
            self.client.table("opportunity_reports")
            .select("*")
            .eq("opportunity_id", opportunity_id)
            .order("version", desc=True)
            .limit(1)
            .execute()
        )
        rows = resp.data or []
        return rows[0] if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def create_pipeline_run(self) -> dict[str, Any]:
        resp = self.client.table("pipeline_runs").insert({"status": "running"}).execute()
        return (resp.data or [{}])[0]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def finish_pipeline_run(
        self,
        run_id: str,
        status: str,
        source_stats: dict[str, Any],
        funnel_stats: dict[str, Any],
        estimated_cost_usd: float = 0.0,
        error_summary: str | None = None,
    ) -> None:
        self.client.table("pipeline_runs").update(
            {
                "finished_at": _iso_now(),
                "status": status,
                "source_stats_json": source_stats,
                "funnel_stats_json": funnel_stats,
                "estimated_cost_usd": estimated_cost_usd,
                "error_summary": error_summary[:1000] if error_summary else None,
            }
        ).eq("id", run_id).execute()

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def mark_signal_rejected(
        self, signal_id: str, signal_type: str, reject_reason: str | None
    ) -> None:
        self.client.table("raw_signals").update(
            {
                "status": "rejected",
                "triage_signal_type": signal_type,
                "triage_reject_reason": reject_reason,
            }
        ).eq("id", signal_id).execute()

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def mark_signal_merged(
        self,
        signal_id: str,
        signal_type: str,
        core_evidence: str,
        opportunity_id: str,
    ) -> None:
        self.client.table("raw_signals").update(
            {
                "status": "merged",
                "triage_signal_type": signal_type,
                "triage_core_evidence": core_evidence,
                "linked_opportunity_id": opportunity_id,
            }
        ).eq("id", signal_id).execute()

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def mark_signal_scored(
        self,
        signal_id: str,
        signal_type: str,
        core_evidence: str,
        opportunity_id: str,
    ) -> None:
        self.client.table("raw_signals").update(
            {
                "status": "scored",
                "triage_signal_type": signal_type,
                "triage_core_evidence": core_evidence,
                "linked_opportunity_id": opportunity_id,
            }
        ).eq("id", signal_id).execute()

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def mark_signal_error(self, signal_id: str, error_msg: str) -> None:
        self.client.table("raw_signals").update(
            {
                "status": "error",
                "triage_reject_reason": error_msg[:200],
            }
        ).eq("id", signal_id).execute()

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def match_similar_opportunities(
        self,
        query_embedding: list[float],
        match_threshold: float = 0.88,
        lookback_days: int = 14,
        match_count: int = 3,
    ) -> list[dict[str, Any]]:
        resp = self.client.rpc(
            "match_similar_opportunities",
            {
                "query_embedding": query_embedding,
                "match_threshold": match_threshold,
                "lookback_days": lookback_days,
                "match_count": match_count,
            },
        ).execute()
        return resp.data or []

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_opportunity_deep_dive_status(
        self, opportunity_id: str, status: str
    ) -> dict[str, Any] | None:
        resp = (
            self.client.table("opportunities")
            .update({"deep_dive_status": status})
            .eq("id", opportunity_id)
            .execute()
        )
        rows = resp.data or []
        return _strip_embedding(rows[0]) if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def create_opportunity_report(self, report_data: dict[str, Any]) -> dict[str, Any]:
        opp_id = report_data["opportunity_id"]
        existing = (
            self.client.table("opportunity_reports")
            .select("version")
            .eq("opportunity_id", opp_id)
            .order("version", desc=True)
            .limit(1)
            .execute()
            .data
            or []
        )
        next_ver = int(existing[0]["version"]) + 1 if existing else 1
        payload = {
            "opportunity_id": opp_id,
            "version": next_ver,
            "verdict": report_data["verdict"],
            "executive_summary": report_data["executive_summary"],
            "competitors_json": report_data.get("competitors_json") or [],
            "positioning_md": report_data["positioning_md"],
            "mvp_blueprint_md": report_data["mvp_blueprint_md"],
            "gtm_assets_json": report_data.get("gtm_assets_json") or {},
            "citations_json": report_data.get("citations_json") or [],
            "estimated_cost_usd": float(report_data.get("estimated_cost_usd") or 0.0),
        }
        resp = self.client.table("opportunity_reports").insert(payload).execute()
        return (resp.data or [payload])[0]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_opportunity_reports(self, opportunity_id: str) -> list[dict[str, Any]]:
        resp = (
            self.client.table("opportunity_reports")
            .select("*")
            .eq("opportunity_id", opportunity_id)
            .order("version", desc=True)
            .execute()
        )
        return resp.data or []

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_latest_opportunity_report(
        self, opportunity_id: str
    ) -> dict[str, Any] | None:
        resp = (
            self.client.table("opportunity_reports")
            .select("*")
            .eq("opportunity_id", opportunity_id)
            .order("version", desc=True)
            .limit(1)
            .execute()
        )
        rows = resp.data or []
        return rows[0] if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def merge_into_opportunity(
        self,
        opportunity_id: str,
        evidence_item: dict[str, Any],
        platform: str,
    ) -> dict[str, Any] | None:
        existing_resp = (
            self.client.table("opportunities")
            .select("id, evidence_urls, source_platforms, mention_count")
            .eq("id", opportunity_id)
            .single()
            .execute()
        )
        existing = existing_resp.data
        if not existing:
            return None

        evidence_urls: list[dict[str, Any]] = list(existing.get("evidence_urls") or [])
        existing_url_set = {e.get("url") for e in evidence_urls}
        if evidence_item.get("url") not in existing_url_set:
            evidence_urls.append(evidence_item)

        platforms: list[str] = list(existing.get("source_platforms") or [])
        if platform and platform not in platforms:
            platforms.append(platform)

        new_mention_count = int(existing.get("mention_count") or 1) + 1
        update_resp = (
            self.client.table("opportunities")
            .update(
                {
                    "evidence_urls": evidence_urls,
                    "source_platforms": platforms,
                    "mention_count": new_mention_count,
                    "last_seen_at": _iso_now(),
                }
            )
            .eq("id", opportunity_id)
            .execute()
        )
        return (update_resp.data or [None])[0]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def create_opportunity(self, opportunity_data: dict[str, Any]) -> dict[str, Any]:
        try:
            resp = self.client.table("opportunities").insert(opportunity_data).execute()
            return (resp.data or [opportunity_data])[0]
        except Exception as exc:
            err_str = str(exc)
            if (
                "personal_fit" not in err_str
                and "quadrant" not in err_str
                and "enrichment_json" not in err_str
                and "opportunity_track" not in err_str
                and "card_v2_json" not in err_str
                and "raw_total_score" not in err_str
                and "score_cap_reason" not in err_str
                and "free_counterpart_checked_at" not in err_str
            ):
                raise
            fallback = {
                k: v
                for k, v in opportunity_data.items()
                if k
                not in (
                    "personal_fit_score",
                    "personal_fit_breakdown",
                    "personal_fit_reason",
                    "quadrant",
                    "enrichment_json",
                    "opportunity_track",
                    "card_v2_json",
                    "raw_total_score",
                    "score_cap_reason",
                    "free_counterpart_checked_at",
                )
            }
            resp = self.client.table("opportunities").insert(fallback).execute()
            return (resp.data or [fallback])[0]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_opportunities_to_push(
        self,
        min_score: int = 70,
        limit: int = 5,
        *,
        max_score: int | None = None,
        min_fit_score: int | None = None,
    ) -> list[dict[str, Any]]:
        since_24h = (_utc_now() - timedelta(hours=24)).isoformat()
        req = (
            self.client.table("opportunities")
            .select("*")
            .gte("total_score", min_score)
            .gte("last_seen_at", since_24h)
            .neq("user_feedback", "dismissed")
        )
        if max_score is not None:
            req = req.lte("total_score", max_score)
        resp = req.order("total_score", desc=True).limit(limit * 4).execute()
        rows = resp.data or []
        if min_fit_score is not None:
            rows = [
                r
                for r in rows
                if r.get("personal_fit_score") is None
                or int(r["personal_fit_score"]) >= min_fit_score
            ]
        return _select_opportunities_for_push(rows, limit)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def mark_opportunities_pushed(self, opportunity_ids: list[str]) -> None:
        if not opportunity_ids:
            return
        self.client.table("opportunities").update({"pushed_at": _iso_now()}).in_(
            "id", opportunity_ids
        ).execute()

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_opportunity_by_id(self, opportunity_id: str) -> dict[str, Any] | None:
        resp = (
            self.client.table("opportunities")
            .select("*")
            .eq("id", opportunity_id)
            .limit(1)
            .execute()
        )
        rows = resp.data or []
        return _strip_embedding(rows[0]) if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_opportunity_feedback(
        self,
        opportunity_id: str,
        feedback: str,
        notes: str | None = None,
        feedback_tags: list[str] | None = None,
    ) -> dict[str, Any] | None:
        payload: dict[str, Any] = {"user_feedback": feedback}
        if notes is not None:
            payload["user_notes"] = notes
        if feedback_tags is not None:
            payload["feedback_tags"] = list(feedback_tags)
        resp = (
            self.client.table("opportunities")
            .update(payload)
            .eq("id", opportunity_id)
            .execute()
        )
        rows = resp.data or []
        return _strip_embedding(rows[0]) if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_opportunity_workflow_stage(
        self, opportunity_id: str, stage: str
    ) -> dict[str, Any] | None:
        resp = (
            self.client.table("opportunities")
            .update({"workflow_stage": stage})
            .eq("id", opportunity_id)
            .execute()
        )
        rows = resp.data or []
        return _strip_embedding(rows[0]) if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def set_opportunity_telegram_message_id(
        self, opportunity_id: str, message_id: int
    ) -> None:
        self.client.table("opportunities").update({"telegram_message_id": int(message_id)}).eq(
            "id", opportunity_id
        ).execute()

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def add_blacklist_rule(self, keyword: str, reason: str | None = None) -> dict[str, Any]:
        clean_kw = keyword.strip()
        payload: dict[str, Any] = {"keyword": clean_kw, "active": True}
        if reason is not None:
            payload["reason"] = reason
        resp = (
            self.client.table("blacklist_rules")
            .upsert(payload, on_conflict="keyword")
            .execute()
        )
        rows = resp.data or []
        return rows[0] if rows else payload

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_opportunities(
        self,
        *,
        min_score: int | None = None,
        max_score: int | None = None,
        min_fit_score: int | None = None,
        quadrant: str | None = None,
        track: str | None = None,
        kind: str | None = None,
        evidence_tier: str | None = None,
        category: str | None = None,
        platform: str | None = None,
        feedback: str | None = None,
        workflow_stage: str | None = None,
        resonance_only: bool = False,
        include_unscored: bool = True,
        query: str | None = None,
        sort_by: str = "last_seen_at",
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        req = self.client.table("opportunities").select(
            "id, title, opportunity_kind, category, opportunity_track, card_v2_json, total_score, scores, target_audience, "
            "pain_point_summary, monetization_model, mvp_action, acquisition_channel, "
            "risks_and_traps, tags, core_evidence, evidence_urls, source_platforms, "
            "mention_count, pushed_at, user_feedback, user_notes, first_seen_at, "
            "last_seen_at, workflow_stage, deep_dive_status, is_public, telegram_message_id, "
            "personal_fit_score, personal_fit_breakdown, personal_fit_reason, quadrant"
        )
        if min_score is not None:
            req = req.gte("total_score", min_score)
        if max_score is not None:
            req = req.lte("total_score", max_score)
        if min_fit_score is not None:
            req = req.gte("personal_fit_score", min_fit_score)
        if quadrant:
            req = req.eq("quadrant", quadrant)
        if track:
            req = req.eq("opportunity_track", track)
        if kind and kind != "money_plays":
            req = req.eq("opportunity_kind", kind)
        if category:
            req = req.eq("category", category)
        if feedback:
            req = req.eq("user_feedback", feedback)
        if workflow_stage:
            req = req.eq("workflow_stage", workflow_stage)
        if platform:
            req = req.contains("source_platforms", [platform])
        rows = req.limit(500).execute().data or []
        return _filter_and_sort_opportunities(
            rows,
            min_score=min_score,
            max_score=max_score,
            min_fit_score=min_fit_score,
            quadrant=quadrant,
            track=track,
            kind=kind,
            evidence_tier=evidence_tier,
            category=category,
            platform=platform,
            feedback=feedback,
            workflow_stage=workflow_stage,
            resonance_only=resonance_only,
            include_unscored=include_unscored,
            query=query,
            sort_by=sort_by,
            limit=limit,
            offset=offset,
        )

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_opportunity_details(
        self,
        opportunity_id: str,
        *,
        user_feedback: str | None = None,
        workflow_stage: str | None = None,
        user_notes: str | None = None,
        is_public: bool | None = None,
        feedback_tags: list[str] | None = None,
        validation_outcome: str | None = None,
    ) -> dict[str, Any] | None:
        payload: dict[str, Any] = {}
        if user_feedback is not None:
            payload["user_feedback"] = user_feedback
        if workflow_stage is not None:
            payload["workflow_stage"] = workflow_stage
        if user_notes is not None:
            payload["user_notes"] = user_notes
        if is_public is not None:
            payload["is_public"] = is_public
        if feedback_tags is not None:
            payload["feedback_tags"] = list(feedback_tags)
        if validation_outcome is not None:
            payload["validation_outcome"] = validation_outcome
        if not payload:
            return self.get_opportunity_by_id(opportunity_id)
        resp = (
            self.client.table("opportunities")
            .update(payload)
            .eq("id", opportunity_id)
            .execute()
        )
        rows = resp.data or []
        return _strip_embedding(rows[0]) if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_linked_raw_signals(
        self, opportunity_id: str, limit: int = 10
    ) -> list[dict[str, Any]]:
        resp = (
            self.client.table("raw_signals")
            .select(
                "id, source_platform, source_name, url, title, "
                "triage_signal_type, triage_core_evidence, fetched_at, published_at"
            )
            .eq("linked_opportunity_id", opportunity_id)
            .order("fetched_at", desc=True)
            .limit(limit)
            .execute()
        )
        return resp.data or []

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_opportunity_deep_dive_status(
        self, opportunity_id: str, status: str
    ) -> dict[str, Any] | None:
        resp = (
            self.client.table("opportunities")
            .update({"deep_dive_status": status})
            .eq("id", opportunity_id)
            .execute()
        )
        rows = resp.data or []
        return _strip_embedding(rows[0]) if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def create_opportunity_report(self, report_data: dict[str, Any]) -> dict[str, Any]:
        opp_id = report_data["opportunity_id"]
        existing = (
            self.client.table("opportunity_reports")
            .select("version")
            .eq("opportunity_id", opp_id)
            .order("version", desc=True)
            .limit(1)
            .execute()
            .data
            or []
        )
        next_ver = int(existing[0]["version"]) + 1 if existing else 1
        payload = {
            "opportunity_id": opp_id,
            "version": next_ver,
            "verdict": report_data["verdict"],
            "executive_summary": report_data["executive_summary"],
            "competitors_json": report_data.get("competitors_json") or [],
            "positioning_md": report_data["positioning_md"],
            "mvp_blueprint_md": report_data["mvp_blueprint_md"],
            "gtm_assets_json": report_data.get("gtm_assets_json") or {},
            "citations_json": report_data.get("citations_json") or [],
            "estimated_cost_usd": float(report_data.get("estimated_cost_usd") or 0.0),
        }
        resp = self.client.table("opportunity_reports").insert(payload).execute()
        return (resp.data or [payload])[0]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_opportunity_reports(self, opportunity_id: str) -> list[dict[str, Any]]:
        resp = (
            self.client.table("opportunity_reports")
            .select("*")
            .eq("opportunity_id", opportunity_id)
            .order("version", desc=True)
            .execute()
        )
        return resp.data or []

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_latest_opportunity_report(
        self, opportunity_id: str
    ) -> dict[str, Any] | None:
        resp = (
            self.client.table("opportunity_reports")
            .select("*")
            .eq("opportunity_id", opportunity_id)
            .order("version", desc=True)
            .limit(1)
            .execute()
        )
        rows = resp.data or []
        return rows[0] if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_dashboard_summary(self, days: int = 7) -> dict[str, Any]:
        opp_rows = (
            self.client.table("opportunities")
            .select(
                "id, category, total_score, source_platforms, mention_count, "
                "user_feedback, workflow_stage, first_seen_at, last_seen_at"
            )
            .execute()
            .data
            or []
        )
        since_iso = (_utc_now() - timedelta(days=days)).isoformat()
        run_rows = (
            self.client.table("pipeline_runs")
            .select("*")
            .gte("started_at", since_iso)
            .order("started_at", desc=True)
            .limit(14)
            .execute()
            .data
            or []
        )
        return _build_dashboard_summary_from_rows(opp_rows, run_rows, days)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_sources_status(self) -> list[dict[str, Any]]:
        resp = (
            self.client.table("sources_config")
            .select("*")
            .order("source_name")
            .execute()
        )
        return resp.data or []

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_opportunity_deep_dive_status(
        self, opportunity_id: str, status: str
    ) -> dict[str, Any] | None:
        resp = (
            self.client.table("opportunities")
            .update({"deep_dive_status": status})
            .eq("id", opportunity_id)
            .execute()
        )
        rows = resp.data or []
        return _strip_embedding(rows[0]) if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def create_opportunity_report(self, report_data: dict[str, Any]) -> dict[str, Any]:
        opp_id = report_data["opportunity_id"]
        existing = (
            self.client.table("opportunity_reports")
            .select("version")
            .eq("opportunity_id", opp_id)
            .order("version", desc=True)
            .limit(1)
            .execute()
            .data
            or []
        )
        next_ver = int(existing[0]["version"]) + 1 if existing else 1
        payload = {
            "opportunity_id": opp_id,
            "version": next_ver,
            "verdict": report_data["verdict"],
            "executive_summary": report_data["executive_summary"],
            "competitors_json": report_data.get("competitors_json") or [],
            "positioning_md": report_data["positioning_md"],
            "mvp_blueprint_md": report_data["mvp_blueprint_md"],
            "gtm_assets_json": report_data.get("gtm_assets_json") or {},
            "citations_json": report_data.get("citations_json") or [],
            "estimated_cost_usd": float(report_data.get("estimated_cost_usd") or 0.0),
        }
        resp = self.client.table("opportunity_reports").insert(payload).execute()
        return (resp.data or [payload])[0]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_opportunity_reports(self, opportunity_id: str) -> list[dict[str, Any]]:
        resp = (
            self.client.table("opportunity_reports")
            .select("*")
            .eq("opportunity_id", opportunity_id)
            .order("version", desc=True)
            .execute()
        )
        return resp.data or []

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_latest_opportunity_report(
        self, opportunity_id: str
    ) -> dict[str, Any] | None:
        resp = (
            self.client.table("opportunity_reports")
            .select("*")
            .eq("opportunity_id", opportunity_id)
            .order("version", desc=True)
            .limit(1)
            .execute()
        )
        rows = resp.data or []
        return rows[0] if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def set_source_enabled(
        self, source_name: str, enabled: bool
    ) -> dict[str, Any] | None:
        return self.update_source_config(source_name, enabled=enabled)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_source_config(
        self,
        source_name: str,
        *,
        enabled: bool | None = None,
        config_json: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        payload: dict[str, Any] = {}
        if enabled is not None:
            payload["enabled"] = bool(enabled)
        if config_json is not None:
            payload["config_json"] = config_json
        if not payload:
            resp = (
                self.client.table("sources_config")
                .select("*")
                .eq("source_name", source_name)
                .limit(1)
                .execute()
            )
            rows = resp.data or []
            return _strip_embedding(rows[0]) if rows else None

        payload["updated_at"] = _iso_now()
        resp = (
            self.client.table("sources_config")
            .update(payload)
            .eq("source_name", source_name)
            .execute()
        )
        rows = resp.data or []
        return _strip_embedding(rows[0]) if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_blacklist_rules(
        self, include_inactive: bool = False
    ) -> list[dict[str, Any]]:
        req = self.client.table("blacklist_rules").select("*")
        if not include_inactive:
            req = req.eq("active", True)
        resp = req.order("created_at", desc=True).execute()
        return resp.data or []

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_opportunity_deep_dive_status(
        self, opportunity_id: str, status: str
    ) -> dict[str, Any] | None:
        resp = (
            self.client.table("opportunities")
            .update({"deep_dive_status": status})
            .eq("id", opportunity_id)
            .execute()
        )
        rows = resp.data or []
        return _strip_embedding(rows[0]) if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def create_opportunity_report(self, report_data: dict[str, Any]) -> dict[str, Any]:
        opp_id = report_data["opportunity_id"]
        existing = (
            self.client.table("opportunity_reports")
            .select("version")
            .eq("opportunity_id", opp_id)
            .order("version", desc=True)
            .limit(1)
            .execute()
            .data
            or []
        )
        next_ver = int(existing[0]["version"]) + 1 if existing else 1
        payload = {
            "opportunity_id": opp_id,
            "version": next_ver,
            "verdict": report_data["verdict"],
            "executive_summary": report_data["executive_summary"],
            "competitors_json": report_data.get("competitors_json") or [],
            "positioning_md": report_data["positioning_md"],
            "mvp_blueprint_md": report_data["mvp_blueprint_md"],
            "gtm_assets_json": report_data.get("gtm_assets_json") or {},
            "citations_json": report_data.get("citations_json") or [],
            "estimated_cost_usd": float(report_data.get("estimated_cost_usd") or 0.0),
        }
        resp = self.client.table("opportunity_reports").insert(payload).execute()
        return (resp.data or [payload])[0]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_opportunity_reports(self, opportunity_id: str) -> list[dict[str, Any]]:
        resp = (
            self.client.table("opportunity_reports")
            .select("*")
            .eq("opportunity_id", opportunity_id)
            .order("version", desc=True)
            .execute()
        )
        return resp.data or []

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_latest_opportunity_report(
        self, opportunity_id: str
    ) -> dict[str, Any] | None:
        resp = (
            self.client.table("opportunity_reports")
            .select("*")
            .eq("opportunity_id", opportunity_id)
            .order("version", desc=True)
            .limit(1)
            .execute()
        )
        rows = resp.data or []
        return rows[0] if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def delete_blacklist_rule(self, keyword: str) -> bool:
        clean_kw = keyword.strip()
        resp = (
            self.client.table("blacklist_rules")
            .update({"active": False})
            .eq("keyword", clean_kw)
            .execute()
        )
        return bool(resp.data)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_pipeline_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        resp = (
            self.client.table("pipeline_runs")
            .select("*")
            .order("started_at", desc=True)
            .limit(limit)
            .execute()
        )
        return resp.data or []

    def get_pipeline_run(self, run_id: str) -> dict[str, Any] | None:
        resp = (
            self.client.table("pipeline_runs")
            .select("*")
            .eq("id", run_id)
            .limit(1)
            .execute()
        )
        rows = resp.data or []
        return rows[0] if rows else None

    def list_run_signals(
        self,
        run_id: str,
        *,
        status_filter: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        resp = (
            self.client.table("raw_signals")
            .select("*")
            .eq("run_id", run_id)
            .order("fetched_at", desc=True)
            .limit(500)
            .execute()
        )
        rows = resp.data or []
        fallback_by_time = False
        if not rows:
            run_row = self.get_pipeline_run(run_id)
            if run_row and run_row.get("started_at"):
                fallback_by_time = True
                start_dt = _parse_datetime(run_row["started_at"])
                end_dt = _parse_datetime(run_row.get("finished_at")) or _utc_now()
                if start_dt:
                    q = (
                        self.client.table("raw_signals")
                        .select("*")
                        .gte("fetched_at", (start_dt - timedelta(seconds=5)).isoformat())
                        .lte("fetched_at", (end_dt + timedelta(seconds=10)).isoformat())
                        .order("fetched_at", desc=True)
                        .limit(500)
                        .execute()
                    )
                    rows = q.data or []
        return _summarize_run_signals(
            rows,
            status_filter=status_filter,
            limit=limit,
            fallback_by_time=fallback_by_time,
        )

    def rescue_raw_signal(
        self, signal_id: str, note: str | None = None
    ) -> dict[str, Any] | None:
        resp = (
            self.client.table("raw_signals")
            .select("*")
            .eq("id", signal_id)
            .limit(1)
            .execute()
        )
        rows = resp.data or []
        if not rows:
            return None
        existing = rows[0]
        clean_note = (note or "").strip()[:240]
        meta = dict(existing.get("engagement_meta") or {})
        if clean_note:
            meta["rescue_note"] = clean_note
        meta["rescued"] = True
        patch: dict[str, Any] = {
            "status": "pending",
            "rescued_at": _iso_now(),
            "engagement_meta": meta,
        }
        if clean_note:
            patch["triage_core_evidence"] = clean_note
        upd = (
            self.client.table("raw_signals")
            .update(patch)
            .eq("id", signal_id)
            .execute()
        )
        upd_rows = upd.data or []
        return _serialize_run_signal(upd_rows[0]) if upd_rows else None

    def list_rescued_signals(self, limit: int = 8) -> list[dict[str, Any]]:
        try:
            resp = (
                self.client.table("raw_signals")
                .select("*")
                .not_.is_("rescued_at", "null")
                .order("rescued_at", desc=True)
                .limit(limit)
                .execute()
            )
            return [_serialize_run_signal(r) for r in (resp.data or [])]
        except Exception:
            return []

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_opportunity_deep_dive_status(
        self, opportunity_id: str, status: str
    ) -> dict[str, Any] | None:
        resp = (
            self.client.table("opportunities")
            .update({"deep_dive_status": status})
            .eq("id", opportunity_id)
            .execute()
        )
        rows = resp.data or []
        return _strip_embedding(rows[0]) if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def create_opportunity_report(self, report_data: dict[str, Any]) -> dict[str, Any]:
        opp_id = report_data["opportunity_id"]
        existing = (
            self.client.table("opportunity_reports")
            .select("version")
            .eq("opportunity_id", opp_id)
            .order("version", desc=True)
            .limit(1)
            .execute()
            .data
            or []
        )
        next_ver = int(existing[0]["version"]) + 1 if existing else 1
        payload = {
            "opportunity_id": opp_id,
            "version": next_ver,
            "verdict": report_data["verdict"],
            "executive_summary": report_data["executive_summary"],
            "competitors_json": report_data.get("competitors_json") or [],
            "positioning_md": report_data["positioning_md"],
            "mvp_blueprint_md": report_data["mvp_blueprint_md"],
            "gtm_assets_json": report_data.get("gtm_assets_json") or {},
            "citations_json": report_data.get("citations_json") or [],
            "estimated_cost_usd": float(report_data.get("estimated_cost_usd") or 0.0),
        }
        resp = self.client.table("opportunity_reports").insert(payload).execute()
        return (resp.data or [payload])[0]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_opportunity_reports(self, opportunity_id: str) -> list[dict[str, Any]]:
        resp = (
            self.client.table("opportunity_reports")
            .select("*")
            .eq("opportunity_id", opportunity_id)
            .order("version", desc=True)
            .execute()
        )
        return resp.data or []

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_latest_opportunity_report(
        self, opportunity_id: str
    ) -> dict[str, Any] | None:
        resp = (
            self.client.table("opportunity_reports")
            .select("*")
            .eq("opportunity_id", opportunity_id)
            .order("version", desc=True)
            .limit(1)
            .execute()
        )
        rows = resp.data or []
        return rows[0] if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_recent_opportunities_with_embeddings(
        self,
        *,
        days: int = 7,
        limit: int = 80,
        opportunity_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        query = self.client.table("opportunities").select("*")
        if opportunity_ids:
            query = query.in_("id", list(opportunity_ids))
        else:
            since_iso = (datetime.now(timezone.utc) - timedelta(days=max(1, int(days)))).isoformat()
            query = query.gte("last_seen_at", since_iso)
        resp = query.order("total_score", desc=True).limit(limit).execute()
        rows = resp.data or []
        results: list[dict[str, Any]] = []
        for row in rows:
            if not opportunity_ids and row.get("user_feedback") == "dismissed":
                continue
            item = dict(row)
            item["embedding"] = _parse_pgvector_text(item.get("embedding"))
            item["title_embedding"] = _parse_pgvector_text(item.get("title_embedding"))
            results.append(item)
        results.sort(
            key=lambda r: (
                1 if r.get("user_feedback") == "starred" else 0,
                int(r.get("total_score") or 0),
                str(r.get("last_seen_at") or ""),
            ),
            reverse=True,
        )
        return results[:limit]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def create_digest_edition(self, edition_data: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "edition_key": str(edition_data["edition_key"]),
            "title": str(edition_data["title"]),
            "subtitle": str(edition_data.get("subtitle") or ""),
            "period_days": int(edition_data.get("period_days") or 7),
            "opportunity_ids": list(edition_data.get("opportunity_ids") or []),
            "clusters_json": list(edition_data.get("clusters_json") or []),
            "drafts_json": dict(edition_data.get("drafts_json") or {}),
            "is_public": bool(edition_data.get("is_public", False)),
            "estimated_cost_usd": float(edition_data.get("estimated_cost_usd") or 0.0),
        }
        resp = self.client.table("digest_editions").insert(payload).execute()
        return (resp.data or [payload])[0]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_digest_editions(
        self, *, limit: int = 20, public_only: bool = False
    ) -> list[dict[str, Any]]:
        query = self.client.table("digest_editions").select("*")
        if public_only:
            query = query.eq("is_public", True)
        resp = query.order("created_at", desc=True).limit(max(1, int(limit))).execute()
        return resp.data or []

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_digest_edition_by_id(self, edition_id: str) -> dict[str, Any] | None:
        resp = (
            self.client.table("digest_editions")
            .select("*")
            .eq("id", edition_id)
            .limit(1)
            .execute()
        )
        rows = resp.data or []
        return rows[0] if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_digest_edition(
        self, edition_id: str, patch: dict[str, Any]
    ) -> dict[str, Any] | None:
        allowed_fields = {
            "title",
            "subtitle",
            "drafts_json",
            "clusters_json",
            "is_public",
            "published_telegram_at",
            "telegram_message_id",
        }
        payload = {k: v for k, v in patch.items() if k in allowed_fields}
        if not payload:
            return self.get_digest_edition_by_id(edition_id)
        payload["updated_at"] = _iso_now()
        resp = (
            self.client.table("digest_editions")
            .update(payload)
            .eq("id", edition_id)
            .execute()
        )
        rows = resp.data or []
        return rows[0] if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_public_opportunities(
        self,
        *,
        limit: int = 30,
        opportunity_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        query = self.client.table("opportunities").select("*").eq("is_public", True)
        if opportunity_ids:
            query = query.in_("id", list(opportunity_ids))
        resp = (
            query.order("total_score", desc=True)
            .limit(max(1, int(limit)))
            .execute()
        )
        return [_to_public_opportunity(r) for r in (resp.data or [])]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_feedback_examples_by_embedding(
        self,
        *,
        query_embedding: list[float],
        feedback: str,
        match_threshold: float = 0.68,
        limit: int = 2,
    ) -> list[dict[str, Any]]:
        if not query_embedding:
            return []
        resp = (
            self.client.table("opportunities")
            .select("id, title, category, total_score, pain_point_summary, user_notes, feedback_tags, user_feedback, embedding")
            .eq("user_feedback", feedback)
            .order("last_seen_at", desc=True)
            .limit(80)
            .execute()
        )
        matches: list[dict[str, Any]] = []
        for row in resp.data or []:
            emb = _parse_pgvector_text(row.get("embedding"))
            if not emb:
                continue
            sim = _cosine_similarity(query_embedding, emb)
            if sim >= match_threshold:
                item = _strip_embedding(row)
                item["similarity"] = round(sim, 4)
                matches.append(item)
        matches.sort(key=lambda r: float(r.get("similarity") or 0.0), reverse=True)
        return matches[: max(1, int(limit))]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_feedback_samples(
        self, *, feedback: str, limit: int = 20
    ) -> list[dict[str, Any]]:
        resp = (
            self.client.table("opportunities")
            .select(
                "id, title, category, total_score, pain_point_summary, target_audience, tags, "
                "workflow_stage, validation_outcome, user_notes, feedback_tags, user_feedback, "
                "source_platforms, last_seen_at"
            )
            .eq("user_feedback", feedback)
            .order("last_seen_at", desc=True)
            .limit(max(1, int(limit)))
            .execute()
        )
        return resp.data or []

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_preference_profile(
        self, profile_key: str = "default"
    ) -> dict[str, Any] | None:
        resp = (
            self.client.table("preference_profiles")
            .select("*")
            .eq("profile_key", profile_key)
            .limit(1)
            .execute()
        )
        rows = resp.data or []
        return rows[0] if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def upsert_preference_profile(
        self, profile_data: dict[str, Any], profile_key: str = "default"
    ) -> dict[str, Any]:
        payload = {
            "profile_key": profile_key,
            "summary_md": str(profile_data.get("summary_md") or ""),
            "preferred_patterns": list(profile_data.get("preferred_patterns") or []),
            "rejected_patterns": list(profile_data.get("rejected_patterns") or []),
            "suggested_blacklist": list(profile_data.get("suggested_blacklist") or []),
            "sample_counts": dict(profile_data.get("sample_counts") or {}),
            "updated_at": _iso_now(),
        }
        resp = (
            self.client.table("preference_profiles")
            .upsert(payload, on_conflict="profile_key")
            .execute()
        )
        return (resp.data or [payload])[0]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_source_quality_metrics(self) -> dict[str, dict[str, Any]]:
        resp = (
            self.client.table("opportunities")
            .select("source_platforms, user_feedback, total_score")
            .limit(2000)
            .execute()
        )
        return _aggregate_platform_quality(resp.data or [])

    def get_app_setting(self, setting_key: str) -> dict[str, Any] | None:
        try:
            resp = (
                self.client.table("app_settings")
                .select("*")
                .eq("setting_key", setting_key)
                .limit(1)
                .execute()
            )
            rows = resp.data or []
            return rows[0] if rows else None
        except Exception as exc:
            if "app_settings" in str(exc):
                logger.warning("app_settings 表尚未创建，返回默认配置: %s", exc)
                return None
            raise

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def upsert_app_setting(
        self, setting_key: str, value_json: dict[str, Any]
    ) -> dict[str, Any]:
        payload = {
            "setting_key": setting_key,
            "value_json": dict(value_json or {}),
            "updated_at": _iso_now(),
        }
        resp = (
            self.client.table("app_settings")
            .upsert(payload, on_conflict="setting_key")
            .execute()
        )
        return (resp.data or [payload])[0]

    def match_similar_themes(
        self,
        query_embedding: list[float],
        match_threshold: float = 0.72,
        match_count: int = 5,
    ) -> list[dict[str, Any]]:
        if not query_embedding:
            return []
        try:
            resp = (
                self.client.table("problem_themes")
                .select("*")
                .neq("status", "archived")
                .limit(200)
                .execute()
            )
        except Exception as exc:
            if "problem_themes" in str(exc):
                return []
            raise
        matches: list[dict[str, Any]] = []
        for row in resp.data or []:
            cent_emb = _parse_pgvector_text(row.get("centroid_embedding"))
            title_emb = _parse_pgvector_text(row.get("title_embedding"))
            anchor_emb = title_emb or cent_emb
            if not anchor_emb:
                continue
            title_sim = _cosine_similarity(query_embedding, anchor_emb)
            cent_sim = _cosine_similarity(query_embedding, cent_emb) if cent_emb else None
            if title_sim >= match_threshold:
                item = dict(row)
                item["centroid_embedding"] = cent_emb
                item["title_embedding"] = title_emb
                item["title_similarity"] = round(title_sim, 4)
                item["centroid_similarity"] = round(cent_sim, 4) if cent_sim is not None else None
                item["similarity"] = round(title_sim, 4)
                matches.append(item)
        matches.sort(
            key=lambda r: (
                float(r.get("title_similarity") or 0.0),
                float(r.get("centroid_similarity") or 0.0),
            ),
            reverse=True,
        )
        return matches[: max(1, int(match_count))]

    def create_problem_theme(self, theme_data: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "title": theme_data["title"],
            "summary": theme_data.get("summary") or "",
            "category": theme_data.get("category") or "微工具/垂直SaaS",
            "status": theme_data.get("status") or "emerging",
            "is_watched": bool(theme_data.get("is_watched", False)),
            "watch_notes": theme_data.get("watch_notes"),
            "evidence_count": int(theme_data.get("evidence_count") or 1),
            "opportunity_count": int(theme_data.get("opportunity_count") or 1),
            "source_platforms": list(theme_data.get("source_platforms") or []),
            "paid_evidence_count": int(theme_data.get("paid_evidence_count") or 0),
            "recent_7d_count": int(theme_data.get("recent_7d_count") or 1),
            "evidence_score": int(theme_data.get("evidence_score") or 0),
            "avg_opportunity_score": int(theme_data.get("avg_opportunity_score") or 0),
            "max_personal_fit_score": theme_data.get("max_personal_fit_score"),
            "theme_score": int(theme_data.get("theme_score") or 0),
            "centroid_embedding": theme_data.get("centroid_embedding"),
            "title_embedding": theme_data.get("title_embedding") or theme_data.get("centroid_embedding"),
            "first_seen_at": theme_data.get("first_seen_at") or _iso_now(),
            "last_seen_at": theme_data.get("last_seen_at") or _iso_now(),
        }
        resp = self.client.table("problem_themes").insert(payload).execute()
        return _strip_theme_embedding((resp.data or [payload])[0])

    def update_problem_theme(
        self, theme_id: str, updates: dict[str, Any]
    ) -> dict[str, Any] | None:
        if not updates:
            return self.get_problem_theme_by_id(theme_id)
        resp = (
            self.client.table("problem_themes")
            .update(updates)
            .eq("id", theme_id)
            .execute()
        )
        rows = resp.data or []
        return _strip_theme_embedding(rows[0]) if rows else None

    def get_problem_theme_by_id(
        self, theme_id: str, *, include_embedding: bool = False
    ) -> dict[str, Any] | None:
        try:
            resp = (
                self.client.table("problem_themes")
                .select("*")
                .eq("id", theme_id)
                .limit(1)
                .execute()
            )
        except Exception as exc:
            if "problem_themes" in str(exc):
                return None
            raise
        rows = resp.data or []
        if not rows:
            return None
        row = dict(rows[0])
        if include_embedding:
            row["centroid_embedding"] = _parse_pgvector_text(row.get("centroid_embedding"))
            row["title_embedding"] = _parse_pgvector_text(row.get("title_embedding"))
            return row
        return _strip_theme_embedding(row)

    def list_problem_themes(
        self,
        *,
        status: str | None = None,
        watched_only: bool = False,
        category: str | None = None,
        query: str | None = None,
        sort_by: str = "theme_score",
        limit: int = 30,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        try:
            rows = self.client.table("problem_themes").select("*").limit(500).execute().data or []
        except Exception as exc:
            if "problem_themes" in str(exc):
                return [], 0
            raise
        return _filter_and_sort_themes(
            rows,
            status=status,
            watched_only=watched_only,
            category=category,
            query=query,
            sort_by=sort_by,
            limit=limit,
            offset=offset,
        )

    def set_opportunity_theme_id(
        self, opportunity_id: str, theme_id: str | None
    ) -> None:
        self.client.table("opportunities").update({"theme_id": theme_id}).eq("id", opportunity_id).execute()

    def list_opportunities_by_theme(
        self, theme_id: str, limit: int = 50
    ) -> list[dict[str, Any]]:
        try:
            resp = (
                self.client.table("opportunities")
                .select("*")
                .eq("theme_id", theme_id)
                .order("total_score", desc=True)
                .limit(limit)
                .execute()
            )
            return [_strip_embedding(r) for r in (resp.data or [])]
        except Exception as exc:
            if "theme_id" in str(exc):
                return []
            raise

    def mark_theme_alerted(self, theme_id: str, alert_type: str) -> None:
        self.client.table("problem_themes").update(
            {"last_alerted_at": _iso_now(), "last_alert_type": alert_type}
        ).eq("id", theme_id).execute()

    def update_opportunity_push_meta(
        self,
        opportunity_id: str,
        *,
        rerank_reason: str | None = None,
        is_exploration: bool | None = None,
    ) -> None:
        payload: dict[str, Any] = {}
        if rerank_reason is not None:
            payload["rerank_reason"] = rerank_reason
        if is_exploration is not None:
            payload["is_exploration"] = bool(is_exploration)
        if not payload:
            return
        try:
            self.client.table("opportunities").update(payload).eq("id", opportunity_id).execute()
        except Exception:
            pass

    def sample_rejected_signals_for_audit(
        self, *, days: int = 7, limit: int = 20
    ) -> list[dict[str, Any]]:
        since_iso = (_utc_now() - timedelta(days=max(1, int(days)))).isoformat()
        resp = (
            self.client.table("raw_signals")
            .select("*")
            .eq("status", "rejected")
            .gte("fetched_at", since_iso)
            .order("fetched_at", desc=True)
            .limit(max(1, int(limit) * 3))
            .execute()
        )
        rows = list(resp.data or [])
        rows.sort(key=lambda r: 0 if r.get("audit_verdict") is None else 1)
        return [_serialize_run_signal(r) for r in rows[:limit]]

    def record_signal_audit_verdict(
        self, signal_id: str, verdict: str, note: str | None = None
    ) -> dict[str, Any] | None:
        if verdict == "false_negative":
            self.rescue_raw_signal(signal_id, note=note or "盲审抽检识别为误杀")
        resp = (
            self.client.table("raw_signals")
            .update({"audit_verdict": verdict, "audited_at": _iso_now()})
            .eq("id", signal_id)
            .execute()
        )
        rows = resp.data or []
        return _serialize_run_signal(rows[0]) if rows else None

    def get_audit_stats(self, days: int = 30) -> dict[str, Any]:
        since_iso = (_utc_now() - timedelta(days=max(1, int(days)))).isoformat()
        try:
            resp = (
                self.client.table("raw_signals")
                .select("audit_verdict")
                .gte("fetched_at", since_iso)
                .not_.is_("audit_verdict", "null")
                .execute()
            )
            rows = resp.data or []
        except Exception:
            rows = []
        total = len(rows)
        fn = sum(1 for r in rows if r.get("audit_verdict") == "false_negative")
        tn = sum(1 for r in rows if r.get("audit_verdict") == "true_negative")
        return {
            "audited_total": total,
            "false_negative_count": fn,
            "true_negative_count": tn,
            "false_negative_rate": round((fn / total) * 100, 1) if total > 0 else 0.0,
        }

    def create_source_proposals(
        self, proposals: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        if not proposals:
            return []
        rows = [
            {
                "target_source_name": str(p["target_source_name"]),
                "proposal_type": str(p["proposal_type"]),
                "proposed_value": str(p["proposed_value"]),
                "rationale": str(p.get("rationale") or ""),
                "status": "pending",
            }
            for p in proposals
        ]
        resp = self.client.table("source_proposals").insert(rows).execute()
        return resp.data or rows

    def list_source_proposals(
        self, *, status: str | None = None, limit: int = 30
    ) -> list[dict[str, Any]]:
        try:
            req = self.client.table("source_proposals").select("*")
            if status:
                req = req.eq("status", status)
            resp = req.order("created_at", desc=True).limit(max(1, int(limit))).execute()
            return resp.data or []
        except Exception:
            return []

    def update_source_proposal_status(
        self, proposal_id: str, status: str
    ) -> dict[str, Any] | None:
        resp = (
            self.client.table("source_proposals")
            .update({"status": status, "resolved_at": _iso_now()})
            .eq("id", proposal_id)
            .execute()
        )
        rows = resp.data or []
        return rows[0] if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def mark_opportunity_unscored(self, opportunity_id: str) -> dict[str, Any] | None:
        existing = self.get_opportunity_by_id(opportunity_id)
        if not existing:
            return None
        tags = [str(t) for t in (existing.get("tags") or []) if str(t).strip()]
        if not any(t.strip().lower() == "unscored" for t in tags):
            tags.append("unscored")
        resp = (
            self.client.table("opportunities")
            .update({"total_score": 0, "personal_fit_score": None, "tags": tags})
            .eq("id", opportunity_id)
            .execute()
        )
        rows = resp.data or []
        return _strip_embedding(rows[0]) if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_themed_opportunities_with_embeddings(
        self, *, limit: int = 2000
    ) -> list[dict[str, Any]]:
        resp = (
            self.client.table("opportunities")
            .select("*")
            .not_.is_("theme_id", "null")
            .order("last_seen_at", desc=True)
            .limit(max(1, int(limit)))
            .execute()
        )
        results: list[dict[str, Any]] = []
        for raw in resp.data or []:
            row = dict(raw)
            row["embedding"] = _parse_pgvector_text(row.get("embedding"))
            row["title_embedding"] = _parse_pgvector_text(row.get("title_embedding"))
            results.append(row)
        return results

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_all_opportunities_with_embeddings(
        self, *, limit: int = 5000
    ) -> list[dict[str, Any]]:
        resp = (
            self.client.table("opportunities")
            .select("*")
            .order("first_seen_at", desc=False)
            .limit(max(1, int(limit)))
            .execute()
        )
        results: list[dict[str, Any]] = []
        for raw in resp.data or []:
            row = dict(raw)
            row["embedding"] = _parse_pgvector_text(row.get("embedding"))
            row["title_embedding"] = _parse_pgvector_text(row.get("title_embedding"))
            results.append(row)
        return results

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_opportunity_title_embedding(
        self, opportunity_id: str, title_embedding: list[float]
    ) -> bool:
        if not opportunity_id or not title_embedding:
            return False
        resp = (
            self.client.table("opportunities")
            .update({"title_embedding": title_embedding})
            .eq("id", opportunity_id)
            .execute()
        )
        return bool(resp.data)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_opportunities_missing_title_embedding(
        self, *, limit: int = 500
    ) -> list[dict[str, Any]]:
        resp = (
            self.client.table("opportunities")
            .select("id, title, pain_point_summary, category, theme_id, first_seen_at, last_seen_at")
            .is_("title_embedding", "null")
            .order("first_seen_at", desc=False)
            .limit(max(1, int(limit)))
            .execute()
        )
        return list(resp.data or [])

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def list_scored_opportunities_for_rescan(
        self,
        *,
        limit: int = 500,
        only_unchecked: bool = True,
        opportunity_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        q = self.client.table("opportunities").select("*").gt("total_score", 0)
        clean_ids = [str(x).strip() for x in (opportunity_ids or []) if str(x).strip()]
        if clean_ids:
            q = q.in_("id", clean_ids)
        elif only_unchecked:
            q = q.is_("free_counterpart_checked_at", "null")
        resp = q.limit(max(1, int(limit))).execute()
        rows = [
            r
            for r in (resp.data or [])
            if not any(str(t).strip().lower() == "unscored" for t in (r.get("tags") or []))
        ]
        rows.sort(
            key=lambda o: (_composite_opportunity_score(o), int(o.get("total_score") or 0)),
            reverse=True,
        )
        return rows[: max(1, int(limit))]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_opportunity_score_audit(
        self,
        opportunity_id: str,
        *,
        total_score: int,
        raw_total_score: int | None,
        score_cap_reason: str | None,
        quadrant: str | None = None,
        scores: dict[str, Any] | None = None,
        risks_and_traps: str | None = None,
        monetization_model: str | None = None,
        card_v2_json: dict[str, Any] | None = None,
        enrichment_json: dict[str, Any] | None = None,
        free_counterpart_checked_at: str | None = None,
    ) -> dict[str, Any] | None:
        patch: dict[str, Any] = {
            "total_score": int(total_score),
            "raw_total_score": int(raw_total_score) if raw_total_score is not None else int(total_score),
            "score_cap_reason": score_cap_reason,
            "free_counterpart_checked_at": free_counterpart_checked_at or _iso_now(),
        }
        if quadrant is not None:
            patch["quadrant"] = quadrant
        if scores is not None:
            patch["scores"] = scores
        if risks_and_traps is not None:
            patch["risks_and_traps"] = risks_and_traps
        if monetization_model is not None:
            patch["monetization_model"] = monetization_model
        if card_v2_json is not None:
            patch["card_v2_json"] = card_v2_json
        if enrichment_json is not None:
            patch["enrichment_json"] = enrichment_json
        resp = (
            self.client.table("opportunities")
            .update(patch)
            .eq("id", opportunity_id)
            .execute()
        )
        return (resp.data or [None])[0]


class InMemoryRepository(BaseRepository):
    """内存仓库：用于 --dry-run 本地调试与单元测试，无需外部数据库。"""

    def __init__(self, initial_blacklist: list[str] | None = None) -> None:
        self.sources_config: dict[str, dict[str, Any]] = {}
        self.raw_signals: dict[str, dict[str, Any]] = {}
        self.raw_signals_by_hash: dict[str, str] = {}
        self.opportunities: dict[str, dict[str, Any]] = {}
        self.opportunity_reports: dict[str, list[dict[str, Any]]] = {}
        self.digest_editions: dict[str, dict[str, Any]] = {}
        self.preference_profiles: dict[str, dict[str, Any]] = {}
        self.app_settings: dict[str, dict[str, Any]] = {}
        self.problem_themes: dict[str, dict[str, Any]] = {}
        self.source_proposals: dict[str, dict[str, Any]] = {}
        self.pipeline_runs: dict[str, dict[str, Any]] = {}
        self.blacklist: list[str] = list(
            initial_blacklist
            or [
                "加密货币炒币/合约带单",
                "纯大厂融资与股价新闻",
                "灰产/违规爬虫与黑帽SEO",
            ]
        )
        now = _iso_now()
        self.blacklist_rules: dict[str, dict[str, Any]] = {
            kw: {
                "id": str(uuid.uuid4()),
                "keyword": kw,
                "reason": "系统预置规则",
                "active": True,
                "created_at": now,
            }
            for kw in self.blacklist
        }

    def sync_sources_config(self, sources: list[SourceConfig]) -> None:
        for src in sources:
            role = getattr(src, "role", "demand") or "demand"
            if src.name in self.sources_config:
                self.sources_config[src.name]["source_role"] = role
                continue
            self.sources_config[src.name] = {
                "source_name": src.name,
                "source_platform": src.platform,
                "collector_type": src.collector,
                "config_json": dict(src.params),
                "enabled": src.enabled,
                "source_role": role,
                "last_run_at": None,
                "last_error": None,
            }

    def update_source_run_status(self, source_name: str, error: str | None = None) -> None:
        if source_name in self.sources_config:
            self.sources_config[source_name]["last_run_at"] = _iso_now()
            self.sources_config[source_name]["last_error"] = error

    def insert_raw_signals(
        self,
        signals: list[dict[str, Any]],
        run_id: str | None = None,
        source_role: str = "demand",
    ) -> list[dict[str, Any]]:
        inserted: list[dict[str, Any]] = []
        for item in signals:
            norm_url = normalize_url(item["url"])
            url_hash = compute_url_hash(norm_url)
            if url_hash in self.raw_signals_by_hash:
                continue
            signal_id = str(uuid.uuid4())
            eff_role = str(item.get("source_role") or source_role or "demand")
            meta = dict(item.get("engagement_meta") or {})
            meta.setdefault("_source_role", eff_role)
            row = {
                "id": signal_id,
                "url_hash": url_hash,
                "source_platform": item["source_platform"],
                "source_name": item["source_name"],
                "url": norm_url,
                "title": item["title"],
                "raw_content": item["raw_content"],
                "author": item.get("author"),
                "engagement_meta": meta,
                "published_at": item.get("published_at"),
                "status": "pending",
                "source_role": eff_role,
                "triage_signal_type": None,
                "triage_reject_reason": None,
                "triage_core_evidence": None,
                "linked_opportunity_id": None,
                "run_id": run_id or item.get("run_id"),
                "rescued_at": None,
                "fetched_at": _iso_now(),
            }
            self.raw_signals[signal_id] = row
            self.raw_signals_by_hash[url_hash] = signal_id
            inserted.append(row)
        return inserted

    def attach_signals_to_run(self, signal_ids: list[str], run_id: str) -> None:
        if not run_id:
            return
        for sid in signal_ids:
            if sid in self.raw_signals:
                self.raw_signals[sid]["run_id"] = run_id

    def get_existing_url_hashes(self, url_hashes: list[str]) -> set[str]:
        return {h for h in url_hashes if h in self.raw_signals_by_hash}

    def get_pending_raw_signals(self, limit: int = 200) -> list[dict[str, Any]]:
        pending = [
            r
            for r in self.raw_signals.values()
            if r["status"] == "pending"
            and (
                r.get("source_role")
                or (r.get("engagement_meta") or {}).get("_source_role")
                or "demand"
            )
            == "demand"
        ]
        pending.sort(key=lambda r: r["fetched_at"], reverse=True)
        return pending[:limit]

    def list_supply_signals(
        self, limit: int = 40, source_name: str | None = None
    ) -> list[dict[str, Any]]:
        items = [
            dict(r)
            for r in self.raw_signals.values()
            if (
                r.get("source_role") == "supply"
                or (r.get("engagement_meta") or {}).get("_source_role") == "supply"
            )
            and (not source_name or r.get("source_name") == source_name)
        ]
        items.sort(key=lambda r: str(r.get("fetched_at") or ""), reverse=True)
        return items[:limit]

    def get_active_blacklist(self) -> list[str]:
        active_kws = [
            rule["keyword"]
            for rule in self.blacklist_rules.values()
            if rule.get("active", True)
        ]
        for kw in self.blacklist:
            if kw not in active_kws:
                active_kws.append(kw)
        return active_kws

    def get_recent_negative_samples(
        self, min_score: int = 75, lookback_days: int = 30, limit: int = 5
    ) -> list[dict[str, Any]]:
        cutoff = _utc_now() - timedelta(days=lookback_days)
        matched: list[dict[str, Any]] = []
        for opp in self.opportunities.values():
            if opp.get("user_feedback") != "dismissed":
                continue
            if int(opp.get("total_score") or 0) < min_score:
                continue
            last_seen = _parse_datetime(opp.get("last_seen_at"))
            if last_seen and last_seen < cutoff:
                continue
            matched.append(opp)
        matched.sort(key=lambda o: str(o.get("last_seen_at") or ""), reverse=True)
        return [
            {
                "id": o["id"],
                "title": o.get("title", ""),
                "category": o.get("category", ""),
                "total_score": o.get("total_score", 0),
                "pain_point_summary": o.get("pain_point_summary", ""),
                "user_notes": o.get("user_notes"),
                "feedback_tags": list(o.get("feedback_tags") or []),
            }
            for o in matched[:limit]
        ]

    def create_pipeline_run(self) -> dict[str, Any]:
        run_id = str(uuid.uuid4())
        row = {
            "id": run_id,
            "started_at": _iso_now(),
            "finished_at": None,
            "status": "running",
            "source_stats_json": {},
            "funnel_stats_json": {},
            "estimated_cost_usd": 0.0,
            "error_summary": None,
        }
        self.pipeline_runs[run_id] = row
        return row

    def finish_pipeline_run(
        self,
        run_id: str,
        status: str,
        source_stats: dict[str, Any],
        funnel_stats: dict[str, Any],
        estimated_cost_usd: float = 0.0,
        error_summary: str | None = None,
    ) -> None:
        if run_id not in self.pipeline_runs:
            return
        self.pipeline_runs[run_id].update(
            {
                "finished_at": _iso_now(),
                "status": status,
                "source_stats_json": source_stats,
                "funnel_stats_json": funnel_stats,
                "estimated_cost_usd": estimated_cost_usd,
                "error_summary": error_summary[:1000] if error_summary else None,
            }
        )

    def mark_signal_rejected(
        self, signal_id: str, signal_type: str, reject_reason: str | None
    ) -> None:
        row = self.raw_signals[signal_id]
        row["status"] = "rejected"
        row["triage_signal_type"] = signal_type
        row["triage_reject_reason"] = reject_reason

    def mark_signal_merged(
        self,
        signal_id: str,
        signal_type: str,
        core_evidence: str,
        opportunity_id: str,
    ) -> None:
        row = self.raw_signals[signal_id]
        row["status"] = "merged"
        row["triage_signal_type"] = signal_type
        row["triage_core_evidence"] = core_evidence
        row["linked_opportunity_id"] = opportunity_id

    def mark_signal_scored(
        self,
        signal_id: str,
        signal_type: str,
        core_evidence: str,
        opportunity_id: str,
    ) -> None:
        row = self.raw_signals[signal_id]
        row["status"] = "scored"
        row["triage_signal_type"] = signal_type
        row["triage_core_evidence"] = core_evidence
        row["linked_opportunity_id"] = opportunity_id

    def mark_signal_error(self, signal_id: str, error_msg: str) -> None:
        row = self.raw_signals[signal_id]
        row["status"] = "error"
        row["triage_reject_reason"] = error_msg[:200]

    def match_similar_opportunities(
        self,
        query_embedding: list[float],
        match_threshold: float = 0.88,
        lookback_days: int = 14,
        match_count: int = 3,
    ) -> list[dict[str, Any]]:
        cutoff = _utc_now() - timedelta(days=lookback_days)
        matches: list[dict[str, Any]] = []
        for opp in self.opportunities.values():
            emb = opp.get("embedding")
            if not emb:
                continue
            last_seen = _parse_datetime(opp.get("last_seen_at"))
            if last_seen and last_seen < cutoff:
                continue
            sim = _cosine_similarity(query_embedding, emb)
            if sim >= match_threshold:
                matches.append(
                    {
                        "id": opp["id"],
                        "title": opp["title"],
                        "total_score": opp["total_score"],
                        "mention_count": opp["mention_count"],
                        "source_platforms": opp["source_platforms"],
                        "similarity": sim,
                    }
                )
        matches.sort(key=lambda m: m["similarity"], reverse=True)
        return matches[:match_count]

    def merge_into_opportunity(
        self,
        opportunity_id: str,
        evidence_item: dict[str, Any],
        platform: str,
    ) -> dict[str, Any] | None:
        opp = self.opportunities.get(opportunity_id)
        if not opp:
            return None
        evidence_urls = list(opp.get("evidence_urls") or [])
        if evidence_item.get("url") not in {e.get("url") for e in evidence_urls}:
            evidence_urls.append(evidence_item)
        platforms = list(opp.get("source_platforms") or [])
        if platform and platform not in platforms:
            platforms.append(platform)
        opp["evidence_urls"] = evidence_urls
        opp["source_platforms"] = platforms
        opp["mention_count"] = int(opp.get("mention_count") or 1) + 1
        opp["last_seen_at"] = _iso_now()
        return opp

    def create_opportunity(self, opportunity_data: dict[str, Any]) -> dict[str, Any]:
        opp_id = opportunity_data.get("id") or str(uuid.uuid4())
        now = _iso_now()
        row = {
            "id": opp_id,
            "mention_count": 1,
            "pushed_at": None,
            "user_feedback": "unreviewed",
            "user_notes": None,
            "feedback_tags": [],
            "workflow_stage": "inbox",
            "deep_dive_status": "none",
            "is_public": False,
            "telegram_message_id": None,
            "personal_fit_score": None,
            "personal_fit_breakdown": None,
            "personal_fit_reason": None,
            "quadrant": None,
            "theme_id": None,
            "title_embedding": None,
            "enrichment_json": None,
            "opportunity_kind": "tool_product",
            "opportunity_track": None,
            "card_v2_json": None,
            "validation_outcome": "none",
            "rerank_reason": None,
            "is_exploration": False,
            "raw_total_score": opportunity_data.get("total_score"),
            "score_cap_reason": None,
            "free_counterpart_checked_at": None,
            "first_seen_at": now,
            "last_seen_at": now,
            **opportunity_data,
        }
        self.opportunities[opp_id] = row
        return row

    def get_opportunities_to_push(
        self,
        min_score: int = 70,
        limit: int = 5,
        *,
        max_score: int | None = None,
        min_fit_score: int | None = None,
    ) -> list[dict[str, Any]]:
        candidates = [
            opp
            for opp in self.opportunities.values()
            if int(opp.get("total_score") or 0) >= min_score
            and (max_score is None or int(opp.get("total_score") or 0) <= max_score)
            and (
                min_fit_score is None
                or opp.get("personal_fit_score") is None
                or int(opp["personal_fit_score"]) >= min_fit_score
            )
            and opp.get("user_feedback") != "dismissed"
        ]
        return _select_opportunities_for_push(candidates, limit)

    def mark_opportunities_pushed(self, opportunity_ids: list[str]) -> None:
        now = _iso_now()
        for opp_id in opportunity_ids:
            if opp_id in self.opportunities:
                self.opportunities[opp_id]["pushed_at"] = now

    def get_opportunity_by_id(self, opportunity_id: str) -> dict[str, Any] | None:
        opp = self.opportunities.get(opportunity_id)
        return _strip_embedding(opp) if opp else None

    def update_opportunity_feedback(
        self,
        opportunity_id: str,
        feedback: str,
        notes: str | None = None,
        feedback_tags: list[str] | None = None,
    ) -> dict[str, Any] | None:
        opp = self.opportunities.get(opportunity_id)
        if not opp:
            return None
        opp["user_feedback"] = feedback
        if notes is not None:
            opp["user_notes"] = notes
        if feedback_tags is not None:
            opp["feedback_tags"] = list(feedback_tags)
        return opp

    def update_opportunity_workflow_stage(
        self, opportunity_id: str, stage: str
    ) -> dict[str, Any] | None:
        opp = self.opportunities.get(opportunity_id)
        if not opp:
            return None
        opp["workflow_stage"] = stage
        return opp

    def set_opportunity_telegram_message_id(
        self, opportunity_id: str, message_id: int
    ) -> None:
        opp = self.opportunities.get(opportunity_id)
        if opp:
            opp["telegram_message_id"] = int(message_id)

    def add_blacklist_rule(self, keyword: str, reason: str | None = None) -> dict[str, Any]:
        clean_kw = keyword.strip()
        if clean_kw and clean_kw not in self.blacklist:
            self.blacklist.append(clean_kw)
        existing = self.blacklist_rules.get(clean_kw)
        if existing:
            existing["active"] = True
            if reason is not None:
                existing["reason"] = reason
            return dict(existing)
        rule = {
            "id": str(uuid.uuid4()),
            "keyword": clean_kw,
            "reason": reason,
            "active": True,
            "created_at": _iso_now(),
        }
        if clean_kw:
            self.blacklist_rules[clean_kw] = rule
        return dict(rule)

    def list_opportunities(
        self,
        *,
        min_score: int | None = None,
        max_score: int | None = None,
        min_fit_score: int | None = None,
        quadrant: str | None = None,
        track: str | None = None,
        kind: str | None = None,
        evidence_tier: str | None = None,
        category: str | None = None,
        platform: str | None = None,
        feedback: str | None = None,
        workflow_stage: str | None = None,
        resonance_only: bool = False,
        include_unscored: bool = True,
        query: str | None = None,
        sort_by: str = "last_seen_at",
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        return _filter_and_sort_opportunities(
            list(self.opportunities.values()),
            min_score=min_score,
            max_score=max_score,
            min_fit_score=min_fit_score,
            quadrant=quadrant,
            track=track,
            kind=kind,
            evidence_tier=evidence_tier,
            category=category,
            platform=platform,
            feedback=feedback,
            workflow_stage=workflow_stage,
            resonance_only=resonance_only,
            include_unscored=include_unscored,
            query=query,
            sort_by=sort_by,
            limit=limit,
            offset=offset,
        )

    def update_opportunity_details(
        self,
        opportunity_id: str,
        *,
        user_feedback: str | None = None,
        workflow_stage: str | None = None,
        user_notes: str | None = None,
        is_public: bool | None = None,
        feedback_tags: list[str] | None = None,
        validation_outcome: str | None = None,
    ) -> dict[str, Any] | None:
        opp = self.opportunities.get(opportunity_id)
        if not opp:
            return None
        if user_feedback is not None:
            opp["user_feedback"] = user_feedback
        if workflow_stage is not None:
            opp["workflow_stage"] = workflow_stage
        if user_notes is not None:
            opp["user_notes"] = user_notes
        if is_public is not None:
            opp["is_public"] = is_public
        if feedback_tags is not None:
            opp["feedback_tags"] = list(feedback_tags)
        if validation_outcome is not None:
            opp["validation_outcome"] = validation_outcome
        return _strip_embedding(opp)

    def get_linked_raw_signals(
        self, opportunity_id: str, limit: int = 10
    ) -> list[dict[str, Any]]:
        linked = [
            {
                "id": sig["id"],
                "source_platform": sig.get("source_platform"),
                "source_name": sig.get("source_name"),
                "url": sig.get("url"),
                "title": sig.get("title"),
                "triage_signal_type": sig.get("triage_signal_type"),
                "triage_core_evidence": sig.get("triage_core_evidence"),
                "fetched_at": sig.get("fetched_at"),
                "published_at": sig.get("published_at"),
            }
            for sig in self.raw_signals.values()
            if sig.get("linked_opportunity_id") == opportunity_id
        ]
        linked.sort(key=lambda r: str(r.get("fetched_at") or ""), reverse=True)
        return linked[:limit]

    def get_dashboard_summary(self, days: int = 7) -> dict[str, Any]:
        return _build_dashboard_summary_from_rows(
            list(self.opportunities.values()),
            list(self.pipeline_runs.values()),
            days,
        )

    def list_sources_status(self) -> list[dict[str, Any]]:
        return sorted(
            [dict(v) for v in self.sources_config.values()],
            key=lambda s: str(s.get("source_name") or ""),
        )

    def set_source_enabled(
        self, source_name: str, enabled: bool
    ) -> dict[str, Any] | None:
        return self.update_source_config(source_name, enabled=enabled)

    def update_source_config(
        self,
        source_name: str,
        *,
        enabled: bool | None = None,
        config_json: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        src = self.sources_config.get(source_name)
        if not src:
            return None
        if enabled is not None:
            src["enabled"] = bool(enabled)
        if config_json is not None:
            src["config_json"] = dict(config_json)
        src["updated_at"] = _iso_now()
        return dict(src)

    def list_blacklist_rules(
        self, include_inactive: bool = False
    ) -> list[dict[str, Any]]:
        rules = [
            dict(r)
            for r in self.blacklist_rules.values()
            if include_inactive or r.get("active", True)
        ]
        rules.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
        return rules

    def delete_blacklist_rule(self, keyword: str) -> bool:
        clean_kw = keyword.strip()
        rule = self.blacklist_rules.get(clean_kw)
        if not rule:
            return False
        rule["active"] = False
        if clean_kw in self.blacklist:
            self.blacklist.remove(clean_kw)
        return True

    def list_pipeline_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        runs = [dict(r) for r in self.pipeline_runs.values()]
        runs.sort(key=lambda r: str(r.get("started_at") or ""), reverse=True)
        return runs[:limit]

    def get_pipeline_run(self, run_id: str) -> dict[str, Any] | None:
        row = self.pipeline_runs.get(run_id)
        return dict(row) if row else None

    def list_run_signals(
        self,
        run_id: str,
        *,
        status_filter: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        rows = [r for r in self.raw_signals.values() if r.get("run_id") == run_id]
        fallback_by_time = False
        if not rows:
            run_row = self.pipeline_runs.get(run_id)
            if run_row and run_row.get("started_at"):
                start_dt = _parse_datetime(run_row["started_at"])
                end_dt = _parse_datetime(run_row.get("finished_at")) or _utc_now()
                if start_dt:
                    fallback_by_time = True
                    low = start_dt - timedelta(seconds=5)
                    high = end_dt + timedelta(seconds=10)
                    for r in self.raw_signals.values():
                        ft = _parse_datetime(r.get("fetched_at"))
                        if ft and low <= ft <= high:
                            rows.append(r)
        return _summarize_run_signals(
            rows,
            status_filter=status_filter,
            limit=limit,
            fallback_by_time=fallback_by_time,
        )

    def rescue_raw_signal(
        self, signal_id: str, note: str | None = None
    ) -> dict[str, Any] | None:
        row = self.raw_signals.get(signal_id)
        if not row:
            return None
        clean_note = (note or "").strip()[:240]
        meta = dict(row.get("engagement_meta") or {})
        if clean_note:
            meta["rescue_note"] = clean_note
        meta["rescued"] = True
        row["status"] = "pending"
        row["rescued_at"] = _iso_now()
        row["engagement_meta"] = meta
        if clean_note:
            row["triage_core_evidence"] = clean_note
        return _serialize_run_signal(row)

    def list_rescued_signals(self, limit: int = 8) -> list[dict[str, Any]]:
        rescued = [r for r in self.raw_signals.values() if r.get("rescued_at")]
        rescued.sort(key=lambda r: str(r.get("rescued_at") or ""), reverse=True)
        return [_serialize_run_signal(r) for r in rescued[:limit]]

    def update_opportunity_deep_dive_status(
        self, opportunity_id: str, status: str
    ) -> dict[str, Any] | None:
        opp = self.opportunities.get(opportunity_id)
        if not opp:
            return None
        opp["deep_dive_status"] = status
        return _strip_embedding(opp)

    def create_opportunity_report(self, report_data: dict[str, Any]) -> dict[str, Any]:
        opp_id = report_data["opportunity_id"]
        existing = self.opportunity_reports.setdefault(opp_id, [])
        next_ver = max((int(r.get("version") or 0) for r in existing), default=0) + 1
        row = {
            "id": str(uuid.uuid4()),
            "opportunity_id": opp_id,
            "version": next_ver,
            "verdict": report_data["verdict"],
            "executive_summary": report_data["executive_summary"],
            "competitors_json": report_data.get("competitors_json") or [],
            "positioning_md": report_data["positioning_md"],
            "mvp_blueprint_md": report_data["mvp_blueprint_md"],
            "gtm_assets_json": report_data.get("gtm_assets_json") or {},
            "citations_json": report_data.get("citations_json") or [],
            "estimated_cost_usd": float(report_data.get("estimated_cost_usd") or 0.0),
            "created_at": _iso_now(),
        }
        existing.append(row)
        return dict(row)

    def list_opportunity_reports(self, opportunity_id: str) -> list[dict[str, Any]]:
        reports = list(self.opportunity_reports.get(opportunity_id) or [])
        reports.sort(key=lambda r: int(r.get("version") or 0), reverse=True)
        return [dict(r) for r in reports]

    def get_latest_opportunity_report(
        self, opportunity_id: str
    ) -> dict[str, Any] | None:
        reports = self.list_opportunity_reports(opportunity_id)
        return reports[0] if reports else None

    def list_recent_opportunities_with_embeddings(
        self,
        *,
        days: int = 7,
        limit: int = 80,
        opportunity_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        if opportunity_ids:
            id_set = set(opportunity_ids)
            candidates = [
                dict(o) for oid, o in self.opportunities.items() if oid in id_set
            ]
        else:
            cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, int(days)))
            candidates = []
            for o in self.opportunities.values():
                if o.get("user_feedback") == "dismissed":
                    continue
                dt = _parse_datetime(o.get("last_seen_at") or o.get("first_seen_at"))
                if dt is None or dt >= cutoff:
                    candidates.append(dict(o))
        candidates.sort(
            key=lambda r: (
                1 if r.get("user_feedback") == "starred" else 0,
                int(r.get("total_score") or 0),
                str(r.get("last_seen_at") or ""),
            ),
            reverse=True,
        )
        return candidates[:limit]

    def create_digest_edition(self, edition_data: dict[str, Any]) -> dict[str, Any]:
        now = _iso_now()
        edition_id = str(uuid.uuid4())
        row = {
            "id": edition_id,
            "edition_key": str(edition_data["edition_key"]),
            "title": str(edition_data["title"]),
            "subtitle": str(edition_data.get("subtitle") or ""),
            "period_days": int(edition_data.get("period_days") or 7),
            "opportunity_ids": list(edition_data.get("opportunity_ids") or []),
            "clusters_json": list(edition_data.get("clusters_json") or []),
            "drafts_json": dict(edition_data.get("drafts_json") or {}),
            "is_public": bool(edition_data.get("is_public", False)),
            "published_telegram_at": None,
            "telegram_message_id": None,
            "estimated_cost_usd": float(edition_data.get("estimated_cost_usd") or 0.0),
            "created_at": now,
            "updated_at": now,
        }
        self.digest_editions[edition_id] = row
        return dict(row)

    def list_digest_editions(
        self, *, limit: int = 20, public_only: bool = False
    ) -> list[dict[str, Any]]:
        rows = [
            dict(ed)
            for ed in self.digest_editions.values()
            if not public_only or bool(ed.get("is_public"))
        ]
        rows.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
        return rows[: max(1, int(limit))]

    def get_digest_edition_by_id(self, edition_id: str) -> dict[str, Any] | None:
        ed = self.digest_editions.get(edition_id)
        return dict(ed) if ed else None

    def update_digest_edition(
        self, edition_id: str, patch: dict[str, Any]
    ) -> dict[str, Any] | None:
        ed = self.digest_editions.get(edition_id)
        if not ed:
            return None
        allowed_fields = {
            "title",
            "subtitle",
            "drafts_json",
            "clusters_json",
            "is_public",
            "published_telegram_at",
            "telegram_message_id",
        }
        changed = False
        for key, val in patch.items():
            if key in allowed_fields:
                ed[key] = bool(val) if key == "is_public" else val
                changed = True
        if changed:
            ed["updated_at"] = _iso_now()
        return dict(ed)

    def list_public_opportunities(
        self,
        *,
        limit: int = 30,
        opportunity_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        id_set = set(opportunity_ids) if opportunity_ids else None
        rows = [
            o
            for oid, o in self.opportunities.items()
            if bool(o.get("is_public")) and (id_set is None or oid in id_set)
        ]
        rows.sort(
            key=lambda r: (
                int(r.get("total_score") or 0),
                str(r.get("last_seen_at") or ""),
            ),
            reverse=True,
        )
        return [_to_public_opportunity(r) for r in rows[: max(1, int(limit))]]

    def get_feedback_examples_by_embedding(
        self,
        *,
        query_embedding: list[float],
        feedback: str,
        match_threshold: float = 0.68,
        limit: int = 2,
    ) -> list[dict[str, Any]]:
        if not query_embedding:
            return []
        matches: list[dict[str, Any]] = []
        for opp in self.opportunities.values():
            if opp.get("user_feedback") != feedback:
                continue
            emb = opp.get("embedding")
            if not emb:
                continue
            sim = _cosine_similarity(query_embedding, emb)
            if sim >= match_threshold:
                item = _strip_embedding(opp)
                item["similarity"] = round(sim, 4)
                matches.append(item)
        matches.sort(key=lambda r: float(r.get("similarity") or 0.0), reverse=True)
        return matches[: max(1, int(limit))]

    def list_feedback_samples(
        self, *, feedback: str, limit: int = 20
    ) -> list[dict[str, Any]]:
        rows = [
            _strip_embedding(o)
            for o in self.opportunities.values()
            if o.get("user_feedback") == feedback
        ]
        rows.sort(key=lambda r: str(r.get("last_seen_at") or ""), reverse=True)
        return rows[: max(1, int(limit))]

    def get_preference_profile(
        self, profile_key: str = "default"
    ) -> dict[str, Any] | None:
        prof = self.preference_profiles.get(profile_key)
        return dict(prof) if prof else None

    def upsert_preference_profile(
        self, profile_data: dict[str, Any], profile_key: str = "default"
    ) -> dict[str, Any]:
        existing = self.preference_profiles.get(profile_key)
        row = {
            "id": existing["id"] if existing else str(uuid.uuid4()),
            "profile_key": profile_key,
            "summary_md": str(profile_data.get("summary_md") or ""),
            "preferred_patterns": list(profile_data.get("preferred_patterns") or []),
            "rejected_patterns": list(profile_data.get("rejected_patterns") or []),
            "suggested_blacklist": list(profile_data.get("suggested_blacklist") or []),
            "sample_counts": dict(profile_data.get("sample_counts") or {}),
            "updated_at": _iso_now(),
        }
        self.preference_profiles[profile_key] = row
        return dict(row)

    def get_source_quality_metrics(self) -> dict[str, dict[str, Any]]:
        return _aggregate_platform_quality(list(self.opportunities.values()))

    def get_app_setting(self, setting_key: str) -> dict[str, Any] | None:
        item = self.app_settings.get(setting_key)
        return dict(item) if item else None

    def upsert_app_setting(
        self, setting_key: str, value_json: dict[str, Any]
    ) -> dict[str, Any]:
        row = {
            "setting_key": setting_key,
            "value_json": dict(value_json or {}),
            "updated_at": _iso_now(),
        }
        self.app_settings[setting_key] = row
        return dict(row)

    def match_similar_themes(
        self,
        query_embedding: list[float],
        match_threshold: float = 0.72,
        match_count: int = 5,
    ) -> list[dict[str, Any]]:
        if not query_embedding:
            return []
        matches: list[dict[str, Any]] = []
        for theme in self.problem_themes.values():
            if theme.get("status") == "archived":
                continue
            cent_emb = theme.get("centroid_embedding")
            title_emb = theme.get("title_embedding")
            anchor_emb = title_emb or cent_emb
            if not anchor_emb:
                continue
            title_sim = _cosine_similarity(query_embedding, anchor_emb)
            cent_sim = _cosine_similarity(query_embedding, cent_emb) if cent_emb else None
            if title_sim >= match_threshold:
                item = dict(theme)
                item["title_similarity"] = round(title_sim, 4)
                item["centroid_similarity"] = round(cent_sim, 4) if cent_sim is not None else None
                item["similarity"] = round(title_sim, 4)
                matches.append(item)
        matches.sort(
            key=lambda t: (
                float(t.get("title_similarity") or 0.0),
                float(t.get("centroid_similarity") or 0.0),
            ),
            reverse=True,
        )
        return matches[: max(1, int(match_count))]

    def create_problem_theme(self, theme_data: dict[str, Any]) -> dict[str, Any]:
        theme_id = theme_data.get("id") or str(uuid.uuid4())
        now = _iso_now()
        row = {
            "id": theme_id,
            "title": theme_data["title"],
            "summary": theme_data.get("summary") or "",
            "category": theme_data.get("category") or "微工具/垂直SaaS",
            "status": theme_data.get("status") or "emerging",
            "is_watched": bool(theme_data.get("is_watched", False)),
            "watch_notes": theme_data.get("watch_notes"),
            "evidence_count": int(theme_data.get("evidence_count") or 1),
            "opportunity_count": int(theme_data.get("opportunity_count") or 1),
            "source_platforms": list(theme_data.get("source_platforms") or []),
            "paid_evidence_count": int(theme_data.get("paid_evidence_count") or 0),
            "recent_7d_count": int(theme_data.get("recent_7d_count") or 1),
            "evidence_score": int(theme_data.get("evidence_score") or 0),
            "avg_opportunity_score": int(theme_data.get("avg_opportunity_score") or 0),
            "max_personal_fit_score": theme_data.get("max_personal_fit_score"),
            "theme_score": int(theme_data.get("theme_score") or 0),
            "centroid_embedding": theme_data.get("centroid_embedding"),
            "title_embedding": theme_data.get("title_embedding") or theme_data.get("centroid_embedding"),
            "first_seen_at": theme_data.get("first_seen_at") or now,
            "last_seen_at": theme_data.get("last_seen_at") or now,
            "last_alerted_at": None,
            "last_alert_type": None,
        }
        self.problem_themes[theme_id] = row
        return _strip_theme_embedding(row)

    def update_problem_theme(
        self, theme_id: str, updates: dict[str, Any]
    ) -> dict[str, Any] | None:
        theme = self.problem_themes.get(theme_id)
        if not theme:
            return None
        for key, val in updates.items():
            theme[key] = val
        return _strip_theme_embedding(theme)

    def get_problem_theme_by_id(
        self, theme_id: str, *, include_embedding: bool = False
    ) -> dict[str, Any] | None:
        theme = self.problem_themes.get(theme_id)
        if not theme:
            return None
        return dict(theme) if include_embedding else _strip_theme_embedding(theme)

    def list_problem_themes(
        self,
        *,
        status: str | None = None,
        watched_only: bool = False,
        category: str | None = None,
        query: str | None = None,
        sort_by: str = "theme_score",
        limit: int = 30,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        return _filter_and_sort_themes(
            list(self.problem_themes.values()),
            status=status,
            watched_only=watched_only,
            category=category,
            query=query,
            sort_by=sort_by,
            limit=limit,
            offset=offset,
        )

    def set_opportunity_theme_id(
        self, opportunity_id: str, theme_id: str | None
    ) -> None:
        if opportunity_id in self.opportunities:
            self.opportunities[opportunity_id]["theme_id"] = theme_id

    def list_opportunities_by_theme(
        self, theme_id: str, limit: int = 50
    ) -> list[dict[str, Any]]:
        items = [
            _strip_embedding(o)
            for o in self.opportunities.values()
            if o.get("theme_id") == theme_id
        ]
        items.sort(
            key=lambda o: (int(o.get("total_score") or 0), str(o.get("last_seen_at") or "")),
            reverse=True,
        )
        return items[:limit]

    def mark_theme_alerted(self, theme_id: str, alert_type: str) -> None:
        if theme_id in self.problem_themes:
            self.problem_themes[theme_id]["last_alerted_at"] = _iso_now()
            self.problem_themes[theme_id]["last_alert_type"] = alert_type

    def update_opportunity_push_meta(
        self,
        opportunity_id: str,
        *,
        rerank_reason: str | None = None,
        is_exploration: bool | None = None,
    ) -> None:
        opp = self.opportunities.get(opportunity_id)
        if not opp:
            return
        if rerank_reason is not None:
            opp["rerank_reason"] = rerank_reason
        if is_exploration is not None:
            opp["is_exploration"] = bool(is_exploration)

    def sample_rejected_signals_for_audit(
        self, *, days: int = 7, limit: int = 20
    ) -> list[dict[str, Any]]:
        cutoff = _utc_now() - timedelta(days=max(1, int(days)))
        rows = []
        for sig in self.raw_signals.values():
            if sig.get("status") != "rejected":
                continue
            dt = _parse_datetime(sig.get("fetched_at"))
            if dt and dt < cutoff:
                continue
            rows.append(sig)
        rows.sort(
            key=lambda r: (
                0 if r.get("audit_verdict") is None else 1,
                str(r.get("fetched_at") or ""),
            ),
        )
        return [_serialize_run_signal(r) for r in rows[:limit]]

    def record_signal_audit_verdict(
        self, signal_id: str, verdict: str, note: str | None = None
    ) -> dict[str, Any] | None:
        sig = self.raw_signals.get(signal_id)
        if not sig:
            return None
        if verdict == "false_negative":
            self.rescue_raw_signal(signal_id, note=note or "盲审抽检识别为误杀")
        sig["audit_verdict"] = verdict
        sig["audited_at"] = _iso_now()
        return _serialize_run_signal(sig)

    def get_audit_stats(self, days: int = 30) -> dict[str, Any]:
        cutoff = _utc_now() - timedelta(days=max(1, int(days)))
        audited = []
        for sig in self.raw_signals.values():
            if not sig.get("audit_verdict"):
                continue
            dt = _parse_datetime(sig.get("fetched_at"))
            if dt and dt < cutoff:
                continue
            audited.append(sig["audit_verdict"])
        total = len(audited)
        fn = sum(1 for v in audited if v == "false_negative")
        tn = sum(1 for v in audited if v == "true_negative")
        return {
            "audited_total": total,
            "false_negative_count": fn,
            "true_negative_count": tn,
            "false_negative_rate": round((fn / total) * 100, 1) if total > 0 else 0.0,
        }

    def create_source_proposals(
        self, proposals: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        created: list[dict[str, Any]] = []
        now = _iso_now()
        for p in proposals:
            pid = str(uuid.uuid4())
            row = {
                "id": pid,
                "target_source_name": str(p["target_source_name"]),
                "proposal_type": str(p["proposal_type"]),
                "proposed_value": str(p["proposed_value"]),
                "rationale": str(p.get("rationale") or ""),
                "status": "pending",
                "created_at": now,
                "resolved_at": None,
            }
            self.source_proposals[pid] = row
            created.append(dict(row))
        return created

    def list_source_proposals(
        self, *, status: str | None = None, limit: int = 30
    ) -> list[dict[str, Any]]:
        items = [
            dict(p)
            for p in self.source_proposals.values()
            if not status or p.get("status") == status
        ]
        items.sort(key=lambda p: str(p.get("created_at") or ""), reverse=True)
        return items[: max(1, int(limit))]

    def update_source_proposal_status(
        self, proposal_id: str, status: str
    ) -> dict[str, Any] | None:
        prop = self.source_proposals.get(proposal_id)
        if not prop:
            return None
        prop["status"] = status
        prop["resolved_at"] = _iso_now()
        return dict(prop)

    def mark_opportunity_unscored(self, opportunity_id: str) -> dict[str, Any] | None:
        opp = self.opportunities.get(opportunity_id)
        if not opp:
            return None
        tags = [str(t) for t in (opp.get("tags") or []) if str(t).strip()]
        if not any(t.strip().lower() == "unscored" for t in tags):
            tags.append("unscored")
        opp["total_score"] = 0
        opp["personal_fit_score"] = None
        opp["tags"] = tags
        return _strip_embedding(opp)

    def list_themed_opportunities_with_embeddings(
        self, *, limit: int = 2000
    ) -> list[dict[str, Any]]:
        items = [dict(o) for o in self.opportunities.values() if o.get("theme_id")]
        items.sort(key=lambda o: str(o.get("last_seen_at") or ""), reverse=True)
        return items[: max(1, int(limit))]

    def list_all_opportunities_with_embeddings(
        self, *, limit: int = 5000
    ) -> list[dict[str, Any]]:
        items = [dict(o) for o in self.opportunities.values()]
        items.sort(
            key=lambda o: (
                str(o.get("first_seen_at") or ""),
                str(o.get("last_seen_at") or ""),
            )
        )
        return items[: max(1, int(limit))]

    def update_opportunity_title_embedding(
        self, opportunity_id: str, title_embedding: list[float]
    ) -> bool:
        opp = self.opportunities.get(opportunity_id)
        if not opp or not title_embedding:
            return False
        opp["title_embedding"] = list(title_embedding)
        return True

    def list_opportunities_missing_title_embedding(
        self, *, limit: int = 500
    ) -> list[dict[str, Any]]:
        items = [
            _strip_embedding(o)
            for o in self.opportunities.values()
            if not o.get("title_embedding")
        ]
        items.sort(
            key=lambda o: (
                str(o.get("first_seen_at") or ""),
                str(o.get("last_seen_at") or ""),
            )
        )
        return items[: max(1, int(limit))]

    def list_scored_opportunities_for_rescan(
        self,
        *,
        limit: int = 500,
        only_unchecked: bool = True,
        opportunity_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        clean_ids = {str(x).strip() for x in (opportunity_ids or []) if str(x).strip()}
        items: list[dict[str, Any]] = []
        for opp in self.opportunities.values():
            if int(opp.get("total_score") or 0) <= 0:
                continue
            if any(str(t).strip().lower() == "unscored" for t in (opp.get("tags") or [])):
                continue
            oid = str(opp.get("id") or "")
            if clean_ids:
                if oid not in clean_ids:
                    continue
            elif only_unchecked and opp.get("free_counterpart_checked_at"):
                continue
            items.append(_strip_embedding(opp))
        items.sort(
            key=lambda o: (_composite_opportunity_score(o), int(o.get("total_score") or 0)),
            reverse=True,
        )
        return items[: max(1, int(limit))]

    def update_opportunity_score_audit(
        self,
        opportunity_id: str,
        *,
        total_score: int,
        raw_total_score: int | None,
        score_cap_reason: str | None,
        quadrant: str | None = None,
        scores: dict[str, Any] | None = None,
        risks_and_traps: str | None = None,
        monetization_model: str | None = None,
        card_v2_json: dict[str, Any] | None = None,
        enrichment_json: dict[str, Any] | None = None,
        free_counterpart_checked_at: str | None = None,
    ) -> dict[str, Any] | None:
        opp = self.opportunities.get(opportunity_id)
        if not opp:
            return None
        opp["total_score"] = int(total_score)
        opp["raw_total_score"] = int(raw_total_score) if raw_total_score is not None else int(total_score)
        opp["score_cap_reason"] = score_cap_reason
        opp["free_counterpart_checked_at"] = free_counterpart_checked_at or _iso_now()
        if quadrant is not None:
            opp["quadrant"] = quadrant
        if scores is not None:
            opp["scores"] = dict(scores)
        if risks_and_traps is not None:
            opp["risks_and_traps"] = risks_and_traps
        if monetization_model is not None:
            opp["monetization_model"] = monetization_model
        if card_v2_json is not None:
            opp["card_v2_json"] = dict(card_v2_json)
        if enrichment_json is not None:
            opp["enrichment_json"] = dict(enrichment_json)
        return _strip_embedding(opp)


def create_repository(settings: Settings, dry_run: bool = False) -> BaseRepository:
    if dry_run:
        return InMemoryRepository()
    if settings.has_postgres:
        return PostgresRepository(settings.database_url)
    if settings.has_supabase:
        return SupabaseRepository(settings.supabase_url, settings.supabase_service_role_key)
    logger.warning("未配置 DATABASE_URL 或 Supabase 参数，自动切换为内存模式。")
    return InMemoryRepository()
