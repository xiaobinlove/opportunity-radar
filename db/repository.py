from __future__ import annotations

import hashlib
import logging
import math
import uuid
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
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


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_now() -> str:
    return _utc_now().isoformat()


def _cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


class BaseRepository(ABC):
    @abstractmethod
    def sync_sources_config(self, sources: list[SourceConfig]) -> None: ...

    @abstractmethod
    def update_source_run_status(self, source_name: str, error: str | None = None) -> None: ...

    @abstractmethod
    def insert_raw_signals(self, signals: list[dict[str, Any]]) -> list[dict[str, Any]]: ...

    @abstractmethod
    def get_pending_raw_signals(self, limit: int = 200) -> list[dict[str, Any]]: ...

    @abstractmethod
    def get_active_blacklist(self) -> list[str]: ...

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
        candidates = resp.data or []
        selected: list[dict[str, Any]] = []
        for opp in candidates:
            pushed_at = opp.get("pushed_at")
            is_resonance = (
                int(opp.get("mention_count") or 1) >= 3
                and len(set(opp.get("source_platforms") or [])) >= 2
            )
            if not pushed_at:
                selected.append(opp)
            elif is_resonance and str(opp.get("last_seen_at", "")) > str(pushed_at):
                selected.append(opp)

        selected.sort(
            key=lambda o: (
                1
                if (
                    int(o.get("mention_count") or 1) >= 3
                    and len(set(o.get("source_platforms") or [])) >= 2
                )
                else 0,
                int(o.get("total_score") or 0),
                int(o.get("mention_count") or 1),
            ),
            reverse=True,
        )
        return selected[:limit]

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


class InMemoryRepository(BaseRepository):
    """内存仓库：用于 --dry-run 本地调试与单元测试，无需外部 Supabase。"""

    def __init__(self, initial_blacklist: list[str] | None = None) -> None:
        self.sources_config: dict[str, dict[str, Any]] = {}
        self.raw_signals: dict[str, dict[str, Any]] = {}
        self.raw_signals_by_hash: dict[str, str] = {}
        self.opportunities: dict[str, dict[str, Any]] = {}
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

    def get_pending_raw_signals(self, limit: int = 200) -> list[dict[str, Any]]:
        pending = [r for r in self.raw_signals.values() if r["status"] == "pending"]
        pending.sort(key=lambda r: r["fetched_at"], reverse=True)
        return pending[:limit]

    def get_active_blacklist(self) -> list[str]:
        return list(self.blacklist)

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
            last_seen = datetime.fromisoformat(opp["last_seen_at"])
            if last_seen < cutoff:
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
            "first_seen_at": now,
            "last_seen_at": now,
            **opportunity_data,
        }
        self.opportunities[opp_id] = row
        return row

    def get_opportunities_to_push(
        self, min_score: int = 75, limit: int = 5
    ) -> list[dict[str, Any]]:
        selected = []
        for opp in self.opportunities.values():
            if int(opp.get("total_score") or 0) < min_score:
                continue
            if opp.get("user_feedback") == "dismissed":
                continue
            is_resonance = (
                int(opp.get("mention_count") or 1) >= 3
                and len(set(opp.get("source_platforms") or [])) >= 2
            )
            if not opp.get("pushed_at") or (
                is_resonance and str(opp.get("last_seen_at", "")) > str(opp.get("pushed_at", ""))
            ):
                selected.append(opp)

        selected.sort(
            key=lambda o: (
                1
                if (
                    int(o.get("mention_count") or 1) >= 3
                    and len(set(o.get("source_platforms") or [])) >= 2
                )
                else 0,
                int(o.get("total_score") or 0),
                int(o.get("mention_count") or 1),
            ),
            reverse=True,
        )
        return selected[:limit]

    def mark_opportunities_pushed(self, opportunity_ids: list[str]) -> None:
        now = _iso_now()
        for opp_id in opportunity_ids:
            if opp_id in self.opportunities:
                self.opportunities[opp_id]["pushed_at"] = now


def create_repository(settings: Settings, dry_run: bool = False) -> BaseRepository:
    if dry_run or not settings.has_supabase:
        if not dry_run and not settings.has_supabase:
            logger.warning("未配置 SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY，自动切换为内存模式。")
        return InMemoryRepository()
    return SupabaseRepository(settings.supabase_url, settings.supabase_service_role_key)
