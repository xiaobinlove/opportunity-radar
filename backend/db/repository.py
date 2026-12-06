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
            1 if _is_cross_platform_resonance(o) else 0,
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
        if isinstance(v, uuid.UUID):
            normalized[k] = str(v)
        elif isinstance(v, datetime):
            normalized[k] = v.isoformat()
        elif isinstance(v, Decimal):
            normalized[k] = float(v)
        else:
            normalized[k] = v
    return normalized


class BaseRepository(ABC):
    @abstractmethod
    def sync_sources_config(self, sources: list[SourceConfig]) -> None: ...

    @abstractmethod
    def update_source_run_status(self, source_name: str, error: str | None = None) -> None: ...

    @abstractmethod
    def insert_raw_signals(self, signals: list[dict[str, Any]]) -> list[dict[str, Any]]: ...

    @abstractmethod
    def get_existing_url_hashes(self, url_hashes: list[str]) -> set[str]: ...

    @abstractmethod
    def get_pending_raw_signals(self, limit: int = 200) -> list[dict[str, Any]]: ...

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
        self, min_score: int = 75, limit: int = 5
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    def mark_opportunities_pushed(self, opportunity_ids: list[str]) -> None: ...

    @abstractmethod
    def get_opportunity_by_id(self, opportunity_id: str) -> dict[str, Any] | None: ...

    @abstractmethod
    def update_opportunity_feedback(
        self, opportunity_id: str, feedback: str, notes: str | None = None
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

        sql = """
            INSERT INTO public.sources_config
                (source_name, source_platform, collector_type, config_json, enabled, updated_at)
            VALUES (%s, %s, %s, %s, %s, now())
            ON CONFLICT (source_name) DO UPDATE SET
                source_platform = EXCLUDED.source_platform,
                collector_type = EXCLUDED.collector_type,
                config_json = EXCLUDED.config_json,
                enabled = EXCLUDED.enabled,
                updated_at = now()
        """
        params = [
            (src.name, src.platform, src.collector, Jsonb(src.params), src.enabled)
            for src in sources
        ]
        with self.pool.connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.executemany(sql, params)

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
    def insert_raw_signals(self, signals: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not signals:
            return []
        from psycopg.types.json import Jsonb

        deduped_by_hash: dict[str, dict[str, Any]] = {}
        for item in signals:
            norm_url = normalize_url(item["url"])
            url_hash = compute_url_hash(norm_url)
            if url_hash in deduped_by_hash:
                continue
            deduped_by_hash[url_hash] = {
                "url_hash": url_hash,
                "source_platform": item["source_platform"],
                "source_name": item["source_name"],
                "url": norm_url,
                "title": item["title"],
                "raw_content": item["raw_content"],
                "author": item.get("author"),
                "engagement_meta": Jsonb(item.get("engagement_meta") or {}),
                "published_at": _parse_datetime(item.get("published_at")),
            }

        sql = """
            INSERT INTO public.raw_signals
                (url_hash, source_platform, source_name, url, title, raw_content, author, engagement_meta, published_at, status)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending')
            ON CONFLICT (url_hash) DO NOTHING
            RETURNING *
        """
        params = [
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
            )
            for row in deduped_by_hash.values()
        ]
        inserted: list[dict[str, Any]] = []
        with self.pool.connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.executemany(sql, params, returning=True)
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
            ORDER BY fetched_at DESC
            LIMIT %s
        """
        with self.pool.connection() as conn:
            rows = conn.execute(sql, (limit,)).fetchall()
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
            SELECT id, title, category, total_score, pain_point_summary, user_notes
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
        sql = """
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
        params = (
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
    def get_opportunities_to_push(
        self, min_score: int = 75, limit: int = 5
    ) -> list[dict[str, Any]]:
        sql = """
            SELECT *
            FROM public.opportunities
            WHERE total_score >= %s
              AND last_seen_at >= now() - interval '24 hours'
              AND user_feedback <> 'dismissed'
            ORDER BY total_score DESC
            LIMIT %s
        """
        with self.pool.connection() as conn:
            rows = conn.execute(sql, (min_score, limit * 4)).fetchall()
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
        self, opportunity_id: str, feedback: str, notes: str | None = None
    ) -> dict[str, Any] | None:
        sql = """
            UPDATE public.opportunities
            SET user_feedback = %s,
                user_notes = COALESCE(%s, user_notes)
            WHERE id = %s::uuid
            RETURNING *
        """
        with self.pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(sql, (feedback, notes, opportunity_id)).fetchone()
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
        rows = [
            {
                "source_name": src.name,
                "source_platform": src.platform,
                "collector_type": src.collector,
                "config_json": src.params,
                "enabled": src.enabled,
                "updated_at": _iso_now(),
            }
            for src in sources
        ]
        if not rows:
            return
        self.client.table("sources_config").upsert(rows, on_conflict="source_name").execute()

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
    def insert_raw_signals(self, signals: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not signals:
            return []

        deduped_by_hash: dict[str, dict[str, Any]] = {}
        for item in signals:
            norm_url = normalize_url(item["url"])
            url_hash = compute_url_hash(norm_url)
            if url_hash in deduped_by_hash:
                continue
            row = {
                "url_hash": url_hash,
                "source_platform": item["source_platform"],
                "source_name": item["source_name"],
                "url": norm_url,
                "title": item["title"],
                "raw_content": item["raw_content"],
                "author": item.get("author"),
                "engagement_meta": item.get("engagement_meta") or {},
                "published_at": item.get("published_at"),
                "status": "pending",
            }
            deduped_by_hash[url_hash] = row

        rows = list(deduped_by_hash.values())
        resp = (
            self.client.table("raw_signals")
            .upsert(rows, on_conflict="url_hash", ignore_duplicates=True)
            .execute()
        )
        return resp.data or []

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
            .select("id, title, category, total_score, pain_point_summary, user_notes")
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
        resp = self.client.table("opportunities").insert(opportunity_data).execute()
        return (resp.data or [opportunity_data])[0]

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def get_opportunities_to_push(
        self, min_score: int = 75, limit: int = 5
    ) -> list[dict[str, Any]]:
        since_24h = (_utc_now() - timedelta(hours=24)).isoformat()
        resp = (
            self.client.table("opportunities")
            .select("*")
            .gte("total_score", min_score)
            .gte("last_seen_at", since_24h)
            .neq("user_feedback", "dismissed")
            .order("total_score", desc=True)
            .limit(limit * 4)
            .execute()
        )
        return _select_opportunities_for_push(resp.data or [], limit)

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
        return rows[0] if rows else None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    def update_opportunity_feedback(
        self, opportunity_id: str, feedback: str, notes: str | None = None
    ) -> dict[str, Any] | None:
        payload: dict[str, Any] = {"user_feedback": feedback}
        if notes is not None:
            payload["user_notes"] = notes
        resp = (
            self.client.table("opportunities")
            .update(payload)
            .eq("id", opportunity_id)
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
        return rows[0] if rows else None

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


class InMemoryRepository(BaseRepository):
    """内存仓库：用于 --dry-run 本地调试与单元测试，无需外部数据库。"""

    def __init__(self, initial_blacklist: list[str] | None = None) -> None:
        self.sources_config: dict[str, dict[str, Any]] = {}
        self.raw_signals: dict[str, dict[str, Any]] = {}
        self.raw_signals_by_hash: dict[str, str] = {}
        self.opportunities: dict[str, dict[str, Any]] = {}
        self.pipeline_runs: dict[str, dict[str, Any]] = {}
        self.blacklist: list[str] = list(
            initial_blacklist
            or [
                "加密货币炒币/合约带单",
                "纯大厂融资与股价新闻",
                "灰产/违规爬虫与黑帽SEO",
            ]
        )

    def sync_sources_config(self, sources: list[SourceConfig]) -> None:
        for src in sources:
            self.sources_config[src.name] = {
                "source_name": src.name,
                "source_platform": src.platform,
                "collector_type": src.collector,
                "config_json": src.params,
                "enabled": src.enabled,
                "last_run_at": None,
                "last_error": None,
            }

    def update_source_run_status(self, source_name: str, error: str | None = None) -> None:
        if source_name in self.sources_config:
            self.sources_config[source_name]["last_run_at"] = _iso_now()
            self.sources_config[source_name]["last_error"] = error

    def insert_raw_signals(self, signals: list[dict[str, Any]]) -> list[dict[str, Any]]:
        inserted: list[dict[str, Any]] = []
        for item in signals:
            norm_url = normalize_url(item["url"])
            url_hash = compute_url_hash(norm_url)
            if url_hash in self.raw_signals_by_hash:
                continue
            signal_id = str(uuid.uuid4())
            row = {
                "id": signal_id,
                "url_hash": url_hash,
                "source_platform": item["source_platform"],
                "source_name": item["source_name"],
                "url": norm_url,
                "title": item["title"],
                "raw_content": item["raw_content"],
                "author": item.get("author"),
                "engagement_meta": item.get("engagement_meta") or {},
                "published_at": item.get("published_at"),
                "status": "pending",
                "triage_signal_type": None,
                "triage_reject_reason": None,
                "triage_core_evidence": None,
                "linked_opportunity_id": None,
                "fetched_at": _iso_now(),
            }
            self.raw_signals[signal_id] = row
            self.raw_signals_by_hash[url_hash] = signal_id
            inserted.append(row)
        return inserted

    def get_existing_url_hashes(self, url_hashes: list[str]) -> set[str]:
        return {h for h in url_hashes if h in self.raw_signals_by_hash}

    def get_pending_raw_signals(self, limit: int = 200) -> list[dict[str, Any]]:
        pending = [r for r in self.raw_signals.values() if r["status"] == "pending"]
        pending.sort(key=lambda r: r["fetched_at"], reverse=True)
        return pending[:limit]

    def get_active_blacklist(self) -> list[str]:
        return list(self.blacklist)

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
            "workflow_stage": "inbox",
            "deep_dive_status": "none",
            "is_public": False,
            "telegram_message_id": None,
            "first_seen_at": now,
            "last_seen_at": now,
            **opportunity_data,
        }
        self.opportunities[opp_id] = row
        return row

    def get_opportunities_to_push(
        self, min_score: int = 75, limit: int = 5
    ) -> list[dict[str, Any]]:
        candidates = [
            opp
            for opp in self.opportunities.values()
            if int(opp.get("total_score") or 0) >= min_score
            and opp.get("user_feedback") != "dismissed"
        ]
        return _select_opportunities_for_push(candidates, limit)

    def mark_opportunities_pushed(self, opportunity_ids: list[str]) -> None:
        now = _iso_now()
        for opp_id in opportunity_ids:
            if opp_id in self.opportunities:
                self.opportunities[opp_id]["pushed_at"] = now

    def get_opportunity_by_id(self, opportunity_id: str) -> dict[str, Any] | None:
        return self.opportunities.get(opportunity_id)

    def update_opportunity_feedback(
        self, opportunity_id: str, feedback: str, notes: str | None = None
    ) -> dict[str, Any] | None:
        opp = self.opportunities.get(opportunity_id)
        if not opp:
            return None
        opp["user_feedback"] = feedback
        if notes is not None:
            opp["user_notes"] = notes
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
        return {"keyword": clean_kw, "reason": reason, "active": True}


def create_repository(settings: Settings, dry_run: bool = False) -> BaseRepository:
    if dry_run:
        return InMemoryRepository()
    if settings.has_postgres:
        return PostgresRepository(settings.database_url)
    if settings.has_supabase:
        return SupabaseRepository(settings.supabase_url, settings.supabase_service_role_key)
    logger.warning("未配置 DATABASE_URL 或 Supabase 参数，自动切换为内存模式。")
    return InMemoryRepository()
