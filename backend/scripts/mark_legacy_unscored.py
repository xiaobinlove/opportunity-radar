from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from config.settings import get_settings
from db.repository import BaseRepository, InMemoryRepository, create_repository

LEGACY_MCP_SOURCE_TAGS: frozenset[str] = frozenset(
    {
        "source:mcp",
        "source:claude",
        "source:codex",
        "source:gemini",
        "source:muse",
    }
)


def is_legacy_default_70_unscored(opp: dict[str, Any]) -> bool:
    """
    识别历史上按默认 70 分直写入库的未评分机会：
    - total_score == 70
    - personal_fit_score 为 None
    - scores 为空字典或空值
    - card_v2_json 为 None 或空字典
    - tags 包含 source:mcp/claude/codex/gemini/muse 之一
    - tags 尚未包含 unscored
    """
    if int(opp.get("total_score") or 0) != 70:
        return False
    if opp.get("personal_fit_score") is not None:
        return False
    scores = opp.get("scores")
    if isinstance(scores, dict) and len(scores) > 0:
        return False
    card_v2 = opp.get("card_v2_json")
    if isinstance(card_v2, dict) and len(card_v2) > 0:
        return False
    lower_tags = {str(t).strip().lower() for t in (opp.get("tags") or []) if str(t).strip()}
    if "unscored" in lower_tags:
        return False
    return bool(lower_tags & LEGACY_MCP_SOURCE_TAGS)


def find_legacy_unscored_candidates(
    repository: BaseRepository,
    *,
    limit: int = 2000,
) -> list[dict[str, Any]]:
    items, _ = repository.list_opportunities(
        include_unscored=True,
        limit=max(1, int(limit)),
        offset=0,
    )
    return [opp for opp in items if is_legacy_default_70_unscored(opp)]


def apply_mark_legacy_unscored(
    repository: BaseRepository,
    candidate_ids: list[str],
) -> list[dict[str, Any]]:
    updated: list[dict[str, Any]] = []
    for oid in candidate_ids:
        row = repository.mark_opportunity_unscored(str(oid))
        if row is not None:
            updated.append(row)
    return updated


def _build_demo_repository() -> InMemoryRepository:
    repo = InMemoryRepository()
    # 应被识别的历史直写 70 分未评分条目
    repo.create_opportunity(
        {
            "title": "历史 MCP 直写条目 A（无评分卡）",
            "category": "细分场景工具",
            "total_score": 70,
            "scores": {},
            "target_audience": "独立开发者",
            "pain_point_summary": "演示历史默认 70 分直写条目",
            "monetization_model": "待验证",
            "mvp_action": "MVP",
            "acquisition_channel": "SEO",
            "risks_and_traps": "无",
            "tags": ["source:muse", "seo"],
            "core_evidence": "legacy direct write",
            "evidence_urls": [],
            "source_platforms": ["muse"],
            "card_v2_json": None,
        }
    )
    # 真实评分恰好为 70 分的条目（有 scores / card_v2_json）-> 不应被误标
    repo.create_opportunity(
        {
            "title": "真实 Scorer 评分 70 分条目",
            "category": "细分场景工具",
            "total_score": 70,
            "personal_fit_score": 72,
            "scores": {"cold_start_clarity": 24, "monetization_margin": 20},
            "target_audience": "自由职业者",
            "pain_point_summary": "有完整评分卡，不应被标记为 unscored",
            "monetization_model": "$19/mo",
            "mvp_action": "MVP",
            "acquisition_channel": "Reddit",
            "risks_and_traps": "无",
            "tags": ["source:claude"],
            "core_evidence": "scored opportunity",
            "evidence_urls": [],
            "source_platforms": ["claude"],
            "card_v2_json": {"evidence_tier": "self_reported_revenue"},
        }
    )
    return repo


def _print_candidates(candidates: list[dict[str, Any]]) -> None:
    print(f"Found {len(candidates)} legacy default-70 unscored candidate(s):")
    print("-" * 108)
    print(f"{'ID':<36} | {'Score':>5} | {'Platforms':<14} | {'Tags':<26} | Title")
    print("-" * 108)
    for opp in candidates:
        oid = str(opp.get("id") or "")
        score = int(opp.get("total_score") or 0)
        plats = ",".join(str(p) for p in (opp.get("source_platforms") or []))[:14]
        tags = ",".join(str(t) for t in (opp.get("tags") or []))[:26]
        title = str(opp.get("title") or "")[:36]
        print(f"{oid:<36} | {score:>5} | {plats:<14} | {tags:<26} | {title}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="识别并批量将历史上按默认 70 分直写入库的 MCP 机会标记为 unscored（默认仅预览不改数据）"
    )
    parser.add_argument("--limit", type=int, default=2000, help="最多扫描条数（默认 2000）")
    parser.add_argument("--apply", action="store_true", help="确认后实际批量写入（不加则仅预览清单）")
    parser.add_argument("--yes", action="store_true", help="配合 --apply 跳过交互确认")
    parser.add_argument("--json", action="store_true", help="输出 JSON 格式")
    parser.add_argument("--demo", action="store_true", help="使用内置演示数据运行预览")
    args = parser.parse_args()

    if args.demo:
        repo: BaseRepository = _build_demo_repository()
    else:
        settings = get_settings()
        repo = create_repository(settings, dry_run=False)

    try:
        candidates = find_legacy_unscored_candidates(repo, limit=args.limit)
        if args.json and not args.apply:
            print(
                json.dumps(
                    {
                        "mode": "dry_run",
                        "count": len(candidates),
                        "candidates": [
                            {
                                "id": str(o.get("id") or ""),
                                "title": o.get("title"),
                                "total_score": o.get("total_score"),
                                "tags": list(o.get("tags") or []),
                                "source_platforms": list(o.get("source_platforms") or []),
                                "first_seen_at": o.get("first_seen_at"),
                            }
                            for o in candidates
                        ],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0

        _print_candidates(candidates)
        if not candidates:
            return 0

        if not args.apply:
            print("\nDry-run only: no database rows modified. Re-run with --apply after reviewing the list above.")
            return 0

        if not args.yes:
            answer = input(
                f"\nConfirm marking {len(candidates)} opportunities as unscored (total_score=0)? [y/N]: "
            ).strip().lower()
            if answer not in ("y", "yes"):
                print("Aborted; no rows modified.")
                return 0

        updated = apply_mark_legacy_unscored(repo, [str(o["id"]) for o in candidates if o.get("id")])
        if args.json:
            print(
                json.dumps(
                    {"mode": "applied", "updated_count": len(updated), "updated_ids": [o["id"] for o in updated]},
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print(f"\nUpdated {len(updated)} opportunities: total_score=0, personal_fit_score=NULL, tag='unscored'.")
        return 0
    finally:
        close_fn = getattr(repo, "close", None)
        if callable(close_fn):
            close_fn()


if __name__ == "__main__":
    raise SystemExit(main())
