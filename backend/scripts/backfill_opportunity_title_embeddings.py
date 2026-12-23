from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from api.opportunity_service import compute_today_spend_usd
from config.settings import Settings, get_settings
from db.repository import BaseRepository, InMemoryRepository, create_repository
from pipeline.llm_client import LLMClient, local_hash_embedding
from pipeline.themes import build_theme_anchor_text

DEFAULT_EMBED_COST_PER_1K_CHARS_USD = 0.00015


async def backfill_opportunity_title_embeddings(
    repository: BaseRepository,
    settings: Settings,
    llm_client: LLMClient | None,
    *,
    limit: int = 500,
    dry_run: bool = False,
    cost_per_1k_chars_usd: float = DEFAULT_EMBED_COST_PER_1K_CHARS_USD,
) -> dict[str, Any]:
    """
    为存量缺少 title_embedding 的机会批量回填 title + pain_point_summary 向量。
    - 天然支持断点续跑：每次仅扫描 title_embedding IS NULL 的记录。
    - 严格遵守每日预算保护（DAILY_BUDGET_USD）：超预算立即停止并输出已处理/剩余进度，绝不绕过。
    """
    missing = await asyncio.to_thread(
        repository.list_opportunities_missing_title_embedding,
        limit=max(1, int(limit)),
    )
    base_today_spend = await asyncio.to_thread(compute_today_spend_usd, repository)
    session_cost_usd = 0.0
    updated = 0
    errors = 0
    budget_stopped = False
    processed = 0

    for opp in missing:
        if (
            settings.daily_budget_usd > 0
            and (base_today_spend + session_cost_usd) >= settings.daily_budget_usd
        ):
            budget_stopped = True
            break

        oid = str(opp.get("id") or "")
        anchor_text = build_theme_anchor_text(
            str(opp.get("title") or ""),
            str(opp.get("pain_point_summary") or ""),
        )
        if not oid or not anchor_text:
            processed += 1
            continue

        if dry_run:
            processed += 1
            continue

        try:
            vec = (
                await llm_client.embed(anchor_text)
                if llm_client is not None
                else local_hash_embedding(anchor_text)
            )
            est_cost = (max(1, len(anchor_text)) / 1000.0) * cost_per_1k_chars_usd
            session_cost_usd += est_cost
            ok = await asyncio.to_thread(
                repository.update_opportunity_title_embedding, oid, vec
            )
            if ok:
                updated += 1
            processed += 1
        except Exception as exc:
            errors += 1
            processed += 1
            print(f"[backfill] ERROR opp={oid}: {exc}", file=sys.stderr, flush=True)

    remaining_after = len(missing) - processed
    return {
        "dry_run": dry_run,
        "total_missing_scanned": len(missing),
        "processed": processed,
        "updated": updated,
        "remaining_estimate": remaining_after,
        "errors": errors,
        "budget_stopped": budget_stopped,
        "base_today_spend_usd": round(base_today_spend, 6),
        "session_cost_usd": round(session_cost_usd, 6),
        "daily_budget_usd": settings.daily_budget_usd,
    }


def _build_demo_repository() -> InMemoryRepository:
    repo = InMemoryRepository()
    repo.create_opportunity(
        {
            "title": "销售冷邮件外展开源托管版",
            "category": "开源托管封装",
            "total_score": 78,
            "scores": {},
            "target_audience": "销售团队",
            "pain_point_summary": "开源冷邮件工具部署与域名预热门槛高",
            "monetization_model": "$29/mo",
            "mvp_action": "托管版",
            "acquisition_channel": "GitHub",
            "risks_and_traps": "投递率",
            "core_evidence": "Star 飙升 8694 星",
        }
    )
    repo.create_opportunity(
        {
            "title": "已有 title_embedding 的条目",
            "category": "细分场景工具",
            "total_score": 75,
            "scores": {},
            "target_audience": "开发者",
            "pain_point_summary": "已回填，不应重复扫描",
            "monetization_model": "$19/mo",
            "mvp_action": "MVP",
            "acquisition_channel": "SEO",
            "risks_and_traps": "无",
            "core_evidence": "already backfilled",
            "title_embedding": local_hash_embedding("已有 title_embedding 的条目"),
        }
    )
    return repo


def main() -> int:
    parser = argparse.ArgumentParser(
        description="批量回填存量机会的 title_embedding（title + pain_point_summary），支持断点续跑与每日预算保护"
    )
    parser.add_argument("--limit", type=int, default=500, help="本次最多扫描处理条数（默认 500）")
    parser.add_argument("--dry-run", action="store_true", help="仅统计缺失条数，不调 API、不写库")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出统计")
    parser.add_argument("--demo", action="store_true", help="使用内存演示数据运行")
    args = parser.parse_args()

    settings = get_settings()
    if args.demo:
        repo: BaseRepository = _build_demo_repository()
        llm: LLMClient | None = None
    else:
        repo = create_repository(settings, dry_run=False)
        llm = None if args.dry_run else LLMClient(settings)

    try:
        res = asyncio.run(
            backfill_opportunity_title_embeddings(
                repo,
                settings,
                llm,
                limit=args.limit,
                dry_run=args.dry_run,
            )
        )
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(
                f"Backfill opportunity title_embedding | dry_run={res['dry_run']} "
                f"| scanned={res['total_missing_scanned']} | updated={res['updated']} "
                f"| remaining={res['remaining_estimate']} | errors={res['errors']} "
                f"| budget_stopped={res['budget_stopped']} "
                f"| spend=${res['base_today_spend_usd']:.4f}+${res['session_cost_usd']:.4f}/${res['daily_budget_usd']:.2f}"
            )
            if res["budget_stopped"]:
                print(
                    "STOPPED due to DAILY_BUDGET_USD guardrail. Re-run tomorrow or after budget resets to resume automatically."
                )
        return 0
    finally:
        close_fn = getattr(repo, "close", None)
        if callable(close_fn):
            close_fn()


if __name__ == "__main__":
    raise SystemExit(main())
