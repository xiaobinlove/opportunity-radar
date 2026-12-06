from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from typing import Any

from collectors import build_collector
from config.settings import Settings, SourceConfig, get_settings, load_sources_config
from db.repository import BaseRepository, create_repository
from pipeline.dedup import run_semantic_dedup
from pipeline.llm_client import LLMClient
from pipeline.notifier import Notifier
from pipeline.scorer import run_deep_scoring
from pipeline.triage import run_triage

logger = logging.getLogger("opportunity_radar")


def configure_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


async def run_collectors(
    enabled_sources: list[SourceConfig],
    global_config: Any,
    settings: Settings,
    repository: BaseRepository,
) -> tuple[int, int]:
    """单源隔离执行采集器并写入 raw_signals（URL 硬去重）。"""
    total_collected = 0
    total_inserted = 0

    for src in enabled_sources:
        try:
            collector = build_collector(src, global_config, settings)
            logger.info("开始采集数据源: %s (%s / %s)", src.name, src.platform, src.collector)
            raw_signals = await collector.collect()
            db_rows = [sig.to_db_dict(global_config.max_content_chars) for sig in raw_signals]
            inserted = repository.insert_raw_signals(db_rows)
            repository.update_source_run_status(src.name, error=None)

            total_collected += len(raw_signals)
            total_inserted += len(inserted)
            logger.info(
                "数据源 %s 完成：抓到 %d 条，URL 硬去重后新增 %d 条",
                src.name,
                len(raw_signals),
                len(inserted),
            )
        except Exception as exc:
            logger.exception("数据源 %s 采集失败（已隔离，继续后续源）: %s", src.name, exc)
            try:
                repository.update_source_run_status(src.name, error=str(exc))
            except Exception:
                logger.warning("回写数据源 %s 错误状态失败", src.name)

    return total_collected, total_inserted


async def run_pipeline(args: argparse.Namespace) -> dict[str, Any]:
    settings = get_settings()
    configure_logging(settings.log_level)

    sources_cfg = load_sources_config()
    repository = create_repository(settings, dry_run=args.dry_run)
    notifier = Notifier(settings)

    selected_names = {s.strip() for s in args.sources.split(",") if s.strip()} if args.sources else None
    enabled_sources = [
        src
        for src in sources_cfg.sources
        if (src.name in selected_names if selected_names else src.enabled)
    ]

    try:
        repository.sync_sources_config(sources_cfg.sources)
    except Exception as exc:
        logger.warning("同步 sources_config 失败（不影响主流程）: %s", exc)

    stats: dict[str, Any] = {
        "collected": 0,
        "inserted": 0,
        "pending_processed": 0,
        "triage_passed": 0,
        "triage_rejected": 0,
        "merged": 0,
        "scored": 0,
        "pushed": 0,
    }

    # 1. 分级采集与 URL 硬去重
    if not args.skip_collect:
        collected, inserted = await run_collectors(
            enabled_sources, sources_cfg.global_config, settings, repository
        )
        stats["collected"] = collected
        stats["inserted"] = inserted

    if args.only_collect:
        logger.info("已指定 --only-collect，采集阶段结束。统计: %s", stats)
        return stats

    # 2. 读取待处理信号并运行两段式 AI 漏斗
    pending_signals = repository.get_pending_raw_signals(limit=args.max_pending)
    stats["pending_processed"] = len(pending_signals)

    if pending_signals:
        llm_client = LLMClient(settings)

        # 阶段 1：轻量模型初筛
        triaged_list, rejected_count, _ = await run_triage(
            pending_signals, repository, llm_client, settings
        )
        stats["triage_passed"] = len(triaged_list)
        stats["triage_rejected"] = rejected_count

        # 阶段 2 前置：向量语义去重与多源共振归并
        novel_candidates, merged_count, _ = await run_semantic_dedup(
            triaged_list, repository, llm_client, settings
        )
        stats["merged"] = merged_count

        # 阶段 2：强模型 5 维深度评分
        created_opps, _ = await run_deep_scoring(
            novel_candidates, repository, llm_client, settings
        )
        stats["scored"] = len(created_opps)
    else:
        logger.info("当前没有待处理的 pending 信号，跳过 AI 漏斗。")

    # 3. 筛选每日 Top N 并推送
    if not args.no_push:
        opps_to_push = repository.get_opportunities_to_push(
            min_score=settings.min_push_score,
            limit=settings.max_push_items,
        )
        channels = await notifier.send_daily_digest(
            opps_to_push,
            run_stats=stats,
            dry_run=args.dry_run,
        )
        if opps_to_push and not args.dry_run and any(c in ("feishu", "telegram") for c in channels):
            repository.mark_opportunities_pushed([opp["id"] for opp in opps_to_push])
        stats["pushed"] = len(opps_to_push)

    logger.info("Opportunity Radar 本次运行完成。统计: %s", stats)
    return stats


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Opportunity Radar 商业机会深度采集与打分管道")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="本地试运行模式：使用内存仓库并把日报打印到控制台，不写 Supabase 也不发外部推送",
    )
    parser.add_argument(
        "--only-collect",
        action="store_true",
        help="仅执行数据采集与硬去重，不调用 LLM 和推送",
    )
    parser.add_argument(
        "--skip-collect",
        action="store_true",
        help="跳过采集，仅处理库中现有的 pending 信号并推送",
    )
    parser.add_argument(
        "--no-push",
        action="store_true",
        help="执行采集和打分，但不发送每日推送",
    )
    parser.add_argument(
        "--sources",
        type=str,
        default="",
        help="仅运行指定数据源名称（逗号分隔），例如: reddit_pain_points,github_trending_ai_tools",
    )
    parser.add_argument(
        "--max-pending",
        type=int,
        default=200,
        help="单次最多处理的 pending 信号条数（默认 200）",
    )
    return parser.parse_args(argv)


def main() -> int:
    args = parse_args()
    try:
        asyncio.run(run_pipeline(args))
        return 0
    except Exception as exc:
        logger.exception("Opportunity Radar 主流程运行失败: %s", exc)
        if not args.dry_run:
            try:
                settings = get_settings()
                asyncio.run(Notifier(settings).send_alert("主流程运行异常退出", str(exc)))
            except Exception:
                pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
