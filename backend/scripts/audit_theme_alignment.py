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

from config.settings import get_settings
from db.repository import BaseRepository, InMemoryRepository, _cosine_similarity, create_repository
from pipeline.llm_client import LLMClient, local_hash_embedding
from pipeline.themes import build_theme_anchor_text


async def audit_theme_alignment(
    repository: BaseRepository,
    llm_client: LLMClient | None = None,
    *,
    top_n: int = 20,
    threshold: float = 0.75,
    use_embeddings_api: bool = True,
    limit: int = 2000,
) -> dict[str, Any]:
    """
    只读审计脚本核心函数：
    列出每条已归集机会与其所属主题标题之间的语义相似度，返回相似度最低的 top_n 条供人工复核。
    绝不修改数据库中的任何数据。
    """
    themed_opps = await asyncio.to_thread(
        repository.list_themed_opportunities_with_embeddings,
        limit=max(1, int(limit)),
    )
    theme_cache: dict[str, dict[str, Any] | None] = {}
    theme_title_emb_cache: dict[str, list[float] | None] = {}
    rows: list[dict[str, Any]] = []

    for opp in themed_opps:
        theme_id = str(opp.get("theme_id") or "").strip()
        if not theme_id:
            continue

        if theme_id not in theme_cache:
            theme_cache[theme_id] = await asyncio.to_thread(
                repository.get_problem_theme_by_id,
                theme_id,
                include_embedding=True,
            )
        theme = theme_cache[theme_id]
        if not theme:
            continue

        theme_title = str(theme.get("title") or "").strip()
        theme_summary = str(theme.get("summary") or "").strip()
        theme_anchor_text = build_theme_anchor_text(theme_title, theme_summary)
        theme_centroid_emb = (
            theme.get("centroid_embedding")
            if isinstance(theme.get("centroid_embedding"), list)
            else None
        )
        stored_title_emb = (
            theme.get("title_embedding")
            if isinstance(theme.get("title_embedding"), list)
            else None
        )

        if theme_id not in theme_title_emb_cache:
            title_emb: list[float] | None = stored_title_emb
            if title_emb is None:
                if use_embeddings_api and llm_client is not None and theme_anchor_text:
                    title_emb = await llm_client.embed(theme_anchor_text)
                elif theme_centroid_emb:
                    title_emb = theme_centroid_emb
                elif theme_anchor_text:
                    title_emb = local_hash_embedding(theme_anchor_text)
            theme_title_emb_cache[theme_id] = title_emb

        theme_title_emb = theme_title_emb_cache[theme_id]

        opp_emb = (
            opp.get("title_embedding")
            if isinstance(opp.get("title_embedding"), list) and opp.get("title_embedding")
            else (opp.get("embedding") if isinstance(opp.get("embedding"), list) else None)
        )
        if opp_emb is None:
            opp_text = build_theme_anchor_text(
                str(opp.get("title") or ""), str(opp.get("pain_point_summary") or "")
            )
            if use_embeddings_api and llm_client is not None and opp_text:
                opp_emb = await llm_client.embed(opp_text)
            elif not use_embeddings_api and opp_text:
                opp_emb = local_hash_embedding(opp_text)

        title_sim: float | None = None
        if opp_emb and theme_title_emb and len(opp_emb) == len(theme_title_emb):
            title_sim = round(_cosine_similarity(opp_emb, theme_title_emb), 4)

        centroid_sim: float | None = None
        if opp_emb and theme_centroid_emb and len(opp_emb) == len(theme_centroid_emb):
            centroid_sim = round(_cosine_similarity(opp_emb, theme_centroid_emb), 4)

        suspected = title_sim is not None and title_sim < threshold
        rows.append(
            {
                "opportunity_id": str(opp.get("id") or ""),
                "opportunity_title": str(opp.get("title") or ""),
                "opportunity_category": str(opp.get("category") or ""),
                "theme_id": theme_id,
                "theme_title": theme_title,
                "theme_category": str(theme.get("category") or ""),
                "title_similarity": title_sim,
                "centroid_similarity": centroid_sim,
                "suspected_misaligned": suspected,
            }
        )

    rows.sort(
        key=lambda r: (
            1 if r["title_similarity"] is None else 0,
            r["title_similarity"] if r["title_similarity"] is not None else 9.0,
        )
    )
    valid_sims = [r["title_similarity"] for r in rows if r["title_similarity"] is not None]
    below_count = sum(1 for r in rows if r["suspected_misaligned"])
    avg_sim = round(sum(valid_sims) / len(valid_sims), 4) if valid_sims else None

    return {
        "total_themed": len(rows),
        "threshold": threshold,
        "below_threshold_count": below_count,
        "avg_title_similarity": avg_sim,
        "lowest_items": rows[: max(1, int(top_n))],
    }


def _build_demo_repository() -> InMemoryRepository:
    repo = InMemoryRepository()
    emb_video = local_hash_embedding("把博客变成短视频")
    emb_gsc = local_hash_embedding("GSC 关键词蚕食与掉量急救诊断站")
    emb_invoice = local_hash_embedding("跨境发票 PDF 自动提取与归档工具")

    t_video = repo.create_problem_theme(
        {
            "title": "把博客变成短视频",
            "summary": "将长博客内容自动拆解为短视频脚本和字幕",
            "category": "内容增长工具",
            "centroid_embedding": emb_video,
        }
    )
    t_invoice = repo.create_problem_theme(
        {
            "title": "跨境发票 PDF 自动提取与归档工具",
            "summary": "自动提取多币种发票 PDF 并导出报销表格",
            "category": "细分场景工具",
            "centroid_embedding": emb_invoice,
        }
    )

    o_gsc = repo.create_opportunity(
        {
            "title": "GSC 关键词蚕食与掉量急救诊断站",
            "category": "SEO 工具",
            "total_score": 78,
            "scores": {},
            "target_audience": "独立站站长",
            "pain_point_summary": "GSC 数据骤降时难以定位关键词蚕食页面",
            "monetization_model": "$19/月",
            "mvp_action": "上传 GSC CSV 生成诊断报告",
            "acquisition_channel": "SEO",
            "risks_and_traps": "依赖 GSC 数据导出格式",
            "core_evidence": "GSC traffic drops from keyword cannibalization",
            "embedding": emb_gsc,
        }
    )
    repo.set_opportunity_theme_id(o_gsc["id"], t_video["id"])  # 模拟误归集

    o_blog = repo.create_opportunity(
        {
            "title": "博客文章一键生成竖屏短视频脚本工具",
            "category": "内容增长工具",
            "total_score": 74,
            "scores": {},
            "target_audience": "内容创作者",
            "pain_point_summary": "把博客变成短视频需要大量人工剪辑与改写",
            "monetization_model": "$15/月",
            "mvp_action": "粘贴 URL 自动产出分镜脚本",
            "acquisition_channel": "Twitter/X",
            "risks_and_traps": "同质化竞争",
            "core_evidence": "Blog to short video workflow",
            "embedding": local_hash_embedding("博客文章一键生成竖屏短视频脚本工具"),
        }
    )
    repo.set_opportunity_theme_id(o_blog["id"], t_video["id"])

    o_inv = repo.create_opportunity(
        {
            "title": "自由职业者多币种发票 PDF 清洗导出器",
            "category": "细分场景工具",
            "total_score": 82,
            "scores": {},
            "target_audience": "自由职业者",
            "pain_point_summary": "多币种发票 PDF 整理报销耗时",
            "monetization_model": "$19/月",
            "mvp_action": "PDF 上传导出 Excel",
            "acquisition_channel": "Reddit",
            "risks_and_traps": "多语言 OCR",
            "core_evidence": "Freelancers struggling with invoice PDFs",
            "embedding": local_hash_embedding("跨境发票 PDF 自动提取与归档工具 报销"),
        }
    )
    repo.set_opportunity_theme_id(o_inv["id"], t_invoice["id"])
    return repo


def _print_report(report: dict[str, Any]) -> None:
    print(
        f"Theme Alignment Audit (READ-ONLY) | total_themed={report['total_themed']} "
        f"| threshold={report['threshold']} "
        f"| below_threshold={report['below_threshold_count']} "
        f"| avg_title_similarity={report['avg_title_similarity']}"
    )
    print("-" * 100)
    print(f"{'TitleSim':>8} | {'CentSim':>8} | {'Flag':<6} | {'Opportunity':<34} | Theme")
    print("-" * 100)
    for row in report["lowest_items"]:
        t_sim = f"{row['title_similarity']:.4f}" if row["title_similarity"] is not None else "   N/A"
        c_sim = f"{row['centroid_similarity']:.4f}" if row["centroid_similarity"] is not None else "   N/A"
        flag = "LOW" if row["suspected_misaligned"] else "OK"
        opp_t = row["opportunity_title"][:32]
        theme_t = row["theme_title"][:32]
        print(f"{t_sim:>8} | {c_sim:>8} | {flag:<6} | {opp_t:<34} | {theme_t}")


def main() -> int:
    parser = argparse.ArgumentParser(description="只读审计：检查机会与其所属需求主题标题的语义相似度")
    parser.add_argument("--top", type=int, default=20, help="输出相似度最低的前 N 条（默认 20）")
    parser.add_argument("--threshold", type=float, default=0.75, help="疑似错位告警阈值（默认 0.75）")
    parser.add_argument("--limit", type=int, default=2000, help="最多扫描的机会条数（默认 2000）")
    parser.add_argument("--no-embed", action="store_true", help="不调用远端 Embedding API，使用质心/本地哈希向量")
    parser.add_argument("--json", action="store_true", help="输出 JSON 格式")
    parser.add_argument("--demo", action="store_true", help="使用内置演示数据（含 GSC 误归集示例）运行")
    args = parser.parse_args()

    if args.demo:
        repo: BaseRepository = _build_demo_repository()
        llm: LLMClient | None = None
        use_api = False
    else:
        settings = get_settings()
        repo = create_repository(settings, dry_run=False)
        use_api = not args.no_embed
        llm = LLMClient(settings) if use_api else None

    report = asyncio.run(
        audit_theme_alignment(
            repo,
            llm,
            top_n=args.top,
            threshold=args.threshold,
            use_embeddings_api=use_api,
            limit=args.limit,
        )
    )
    close_fn = getattr(repo, "close", None)
    if callable(close_fn):
        close_fn()

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_report(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
