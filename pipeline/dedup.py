from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel

from config.settings import Settings
from db.repository import BaseRepository
from pipeline.llm_client import LLMClient
from pipeline.triage import TriagedSignal

logger = logging.getLogger(__name__)


class DedupCandidate(BaseModel):
    triaged: TriagedSignal
    embedding: list[float]


async def run_semantic_dedup(
    triaged_signals: list[TriagedSignal],
    repository: BaseRepository,
    llm_client: LLMClient,
    settings: Settings,
) -> tuple[list[DedupCandidate], int, int]:
    """
    第二层 & 第三层去重：
    1. 基于 core_evidence 生成向量。
    2. 在近 N 天 opportunities 中检索余弦相似度 >= threshold 的已有机会。
    3. 命中则归并（mention_count + 1，追加 evidence_urls）并跳过阶段 2；未命中则进入阶段 2。
    返回 (待深评的全新候选列表, 归并条数, 异常条数)。
    """
    if not triaged_signals:
        return [], 0, 0

    novel_candidates: list[DedupCandidate] = []
    merged_count = 0
    error_count = 0

    for item in triaged_signals:
        sig = item.raw_signal
        evidence = (item.triage.core_evidence or sig.get("title") or "").strip()
        try:
            embedding = await llm_client.embed(evidence)
            matches = repository.match_similar_opportunities(
                query_embedding=embedding,
                match_threshold=settings.similarity_threshold,
                lookback_days=settings.dedup_lookback_days,
                match_count=1,
            )
            if matches:
                top_match = matches[0]
                opp_id = top_match["id"]
                evidence_entry: dict[str, Any] = {
                    "platform": sig.get("source_platform"),
                    "url": sig.get("url"),
                    "title": sig.get("title"),
                    "seen_at": datetime.now(timezone.utc).isoformat(),
                }
                repository.merge_into_opportunity(
                    opportunity_id=opp_id,
                    evidence_item=evidence_entry,
                    platform=sig.get("source_platform", ""),
                )
                repository.mark_signal_merged(
                    signal_id=sig["id"],
                    signal_type=item.triage.signal_type,
                    core_evidence=evidence,
                    opportunity_id=opp_id,
                )
                merged_count += 1
                logger.info(
                    "命中语义去重 (similarity=%.3f): signal=%s -> opportunity=%s",
                    float(top_match.get("similarity", 0.0)),
                    sig.get("id"),
                    opp_id,
                )
            else:
                novel_candidates.append(DedupCandidate(triaged=item, embedding=embedding))
        except Exception as exc:
            logger.exception("语义去重异常 (signal_id=%s): %s", sig.get("id"), exc)
            repository.mark_signal_error(sig["id"], f"dedup_error: {exc}")
            error_count += 1

    logger.info(
        "向量语义去重完成：输入 %d 条 -> 归并旧机会 %d 条，新机会待深评 %d 条，异常 %d 条",
        len(triaged_signals),
        merged_count,
        len(novel_candidates),
        error_count,
    )
    return novel_candidates, merged_count, error_count
