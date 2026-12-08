from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field

from config.settings import Settings
from db.repository import BaseRepository, _cosine_similarity
from pipeline.llm_client import LLMClient
from pipeline.triage import TriagedSignal

logger = logging.getLogger(__name__)


class DedupCandidate(BaseModel):
    triaged: TriagedSignal
    embedding: list[float]
    merged_signals: list[TriagedSignal] = Field(default_factory=list)


async def run_semantic_dedup(
    triaged_signals: list[TriagedSignal],
    repository: BaseRepository,
    llm_client: LLMClient,
    settings: Settings,
    *,
    on_merged_opportunity: Callable[[str], None] | None = None,
) -> tuple[list[DedupCandidate], int, int, int]:
    """
    第二层 & 第三层去重：
    1. 基于 core_evidence 生成向量。
    2. 在近 N 天已入库 opportunities 中检索余弦相似度 >= threshold 的记录，命中则归并并跳过阶段 2。
    3. 未命中库中记录时，再与同批次待深评候选做内存余弦比对，避免同批重复生成相似机会卡。
    返回 (待深评的全新主候选列表, 跨日入库归并条数, 同批次合并条数, 异常条数)。
    """
    if not triaged_signals:
        return [], 0, 0, 0

    novel_candidates: list[DedupCandidate] = []
    db_merged_count = 0
    batch_merged_count = 0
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
                if on_merged_opportunity is not None:
                    try:
                        on_merged_opportunity(str(opp_id))
                    except Exception:
                        pass
                db_merged_count += 1
                logger.info(
                    "命中跨日语义去重 (similarity=%.3f): signal=%s -> opportunity=%s",
                    float(top_match.get("similarity", 0.0)),
                    sig.get("id"),
                    opp_id,
                )
                continue

            # 同批次内存向量比对：避免一次运行中多条相似新信号重复调用阶段 2
            best_candidate: DedupCandidate | None = None
            best_sim = -1.0
            for existing in novel_candidates:
                sim = _cosine_similarity(embedding, existing.embedding)
                if sim > best_sim:
                    best_sim = sim
                    best_candidate = existing

            if best_candidate is not None and best_sim >= settings.similarity_threshold:
                best_candidate.merged_signals.append(item)
                batch_merged_count += 1
                logger.info(
                    "命中同批次语义去重 (similarity=%.3f): signal=%s 归并至同批主候选 signal=%s",
                    best_sim,
                    sig.get("id"),
                    best_candidate.triaged.raw_signal.get("id"),
                )
            else:
                novel_candidates.append(DedupCandidate(triaged=item, embedding=embedding))
        except Exception as exc:
            logger.exception("语义去重异常 (signal_id=%s): %s", sig.get("id"), exc)
            repository.mark_signal_error(sig["id"], f"dedup_error: {exc}")
            error_count += 1

    logger.info(
        "向量语义去重完成：输入 %d 条 -> 归并旧机会 %d 条，同批合并 %d 条，新机会待深评 %d 条，异常 %d 条",
        len(triaged_signals),
        db_merged_count,
        batch_merged_count,
        len(novel_candidates),
        error_count,
    )
    return novel_candidates, db_merged_count, batch_merged_count, error_count
