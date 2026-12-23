from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from config.settings import Settings, get_settings
from db.repository import BaseRepository, InMemoryRepository, _cosine_similarity, create_repository
from pipeline.llm_client import LLMClient, local_hash_embedding
from pipeline.themes import (
    blend_centroid_embedding,
    build_theme_anchor_text,
    compute_theme_metrics,
)


def _compute_clean_centroid(
    title_emb: list[float] | None,
    seed_members: list[dict[str, Any]],
    *,
    title_threshold: float,
    drift_floor: float,
) -> list[float] | None:
    """只使用 TitleSim 过线的成员重算主题质心，并受防漂移下限保护。"""
    if not title_emb:
        return None
    qualified: list[tuple[float, list[float]]] = []
    for opp in seed_members:
        emb = opp.get("embedding")
        if not isinstance(emb, list) or len(emb) != len(title_emb):
            continue
        t_sim = _cosine_similarity(emb, title_emb)
        if t_sim >= title_threshold:
            qualified.append((t_sim, emb))

    if not qualified:
        return list(title_emb)

    # 先按相似度从高到低吸收，确保质心紧贴主题锚点
    qualified.sort(key=lambda pair: pair[0], reverse=True)
    centroid = list(qualified[0][1])
    count = 1
    for _, emb in qualified[1:]:
        next_cent = blend_centroid_embedding(
            centroid,
            emb,
            existing_count=count,
            anchor_vec=title_emb,
            min_anchor_similarity=drift_floor,
        )
        if next_cent is not None:
            centroid = next_cent
            count += 1
    return centroid


async def plan_theme_reclustering(
    repository: BaseRepository,
    settings: Settings,
    llm_client: LLMClient | None = None,
    *,
    title_threshold: float | None = None,
    centroid_threshold: float | None = None,
    drift_floor: float | None = None,
    cross_cat_bonus: float | None = None,
    use_embeddings_api: bool = True,
    limit: int = 5000,
) -> dict[str, Any]:
    """
    只读规划历史主题重聚方案：
    1. 为每个非归档主题计算/复用 title_embedding（title + summary）。
    2. 先用各主题现有成员中 TitleSim 过线的条目重建干净质心（防漂移上限保护）。
    3. 对所有机会按双门槛（TitleSim + CentSim，含跨分类加成）重新判定归属。
       任一门槛不过 -> 置空 theme_id=None 待人工归集，绝不硬塞进黑洞主题。
    """
    eff_title_t = (
        float(title_threshold)
        if title_threshold is not None
        else float(settings.theme_title_similarity_threshold)
    )
    eff_cent_t = (
        float(centroid_threshold)
        if centroid_threshold is not None
        else float(settings.theme_similarity_threshold)
    )
    eff_drift = (
        float(drift_floor)
        if drift_floor is not None
        else float(settings.theme_centroid_drift_floor)
    )
    eff_bonus = (
        float(cross_cat_bonus)
        if cross_cat_bonus is not None
        else float(settings.theme_cross_category_bonus)
    )

    themes_raw, _ = await asyncio.to_thread(repository.list_problem_themes, limit=1000, offset=0)
    active_themes: dict[str, dict[str, Any]] = {}
    for t in themes_raw:
        if t.get("status") == "archived":
            continue
        tid = str(t["id"])
        full_t = await asyncio.to_thread(
            repository.get_problem_theme_by_id, tid, include_embedding=True
        )
        if full_t:
            active_themes[tid] = full_t

    all_opps = await asyncio.to_thread(
        repository.list_all_opportunities_with_embeddings, limit=max(1, int(limit))
    )
    old_members_by_theme: dict[str, list[dict[str, Any]]] = {tid: [] for tid in active_themes}
    for opp in all_opps:
        old_tid = str(opp.get("theme_id") or "").strip()
        if old_tid and old_tid in old_members_by_theme:
            old_members_by_theme[old_tid].append(opp)

    # 1. 计算/复用每个主题的 title_embedding 与干净质心
    theme_title_embeddings: dict[str, list[float]] = {}
    theme_clean_centroids: dict[str, list[float]] = {}
    for tid, t in active_themes.items():
        stored_title = (
            t.get("title_embedding")
            if isinstance(t.get("title_embedding"), list)
            else None
        )
        anchor_text = build_theme_anchor_text(
            str(t.get("title") or ""), str(t.get("summary") or "")
        )
        title_emb: list[float] | None = stored_title
        if title_emb is None:
            if use_embeddings_api and llm_client is not None and anchor_text:
                title_emb = await llm_client.embed(anchor_text)
            elif not use_embeddings_api and anchor_text:
                title_emb = local_hash_embedding(anchor_text)
            elif isinstance(t.get("centroid_embedding"), list):
                title_emb = list(t["centroid_embedding"])
        if title_emb:
            theme_title_embeddings[tid] = title_emb
            clean_cent = _compute_clean_centroid(
                title_emb,
                old_members_by_theme.get(tid, []),
                title_threshold=eff_title_t,
                drift_floor=eff_drift,
            )
            if clean_cent:
                theme_clean_centroids[tid] = clean_cent

    # 2. 按双门槛重新判定所有机会归属
    new_members_by_theme: dict[str, list[dict[str, Any]]] = {tid: [] for tid in active_themes}
    changes: list[dict[str, Any]] = []
    unassigned_after = 0

    for opp in all_opps:
        oid = str(opp.get("id") or "")
        opp_title = str(opp.get("title") or "")
        opp_cat = str(opp.get("category") or "").strip()
        old_tid = str(opp.get("theme_id") or "").strip() or None
        old_theme_title = (
            str(active_themes[old_tid].get("title") or "")
            if (old_tid and old_tid in active_themes)
            else None
        )
        emb = opp.get("embedding") if isinstance(opp.get("embedding"), list) else None

        old_title_sim: float | None = None
        old_cent_sim: float | None = None
        if emb and old_tid and old_tid in theme_title_embeddings:
            old_title_sim = round(_cosine_similarity(emb, theme_title_embeddings[old_tid]), 4)
            old_cent = active_themes[old_tid].get("centroid_embedding")
            if isinstance(old_cent, list) and len(old_cent) == len(emb):
                old_cent_sim = round(_cosine_similarity(emb, old_cent), 4)

        best_tid: str | None = None
        best_title_sim: float | None = None
        best_cent_sim: float | None = None

        if emb:
            for tid, t in active_themes.items():
                t_emb = theme_title_embeddings.get(tid)
                c_emb = theme_clean_centroids.get(tid)
                if not t_emb or len(t_emb) != len(emb):
                    continue
                t_sim = _cosine_similarity(emb, t_emb)
                c_sim = _cosine_similarity(emb, c_emb) if (c_emb and len(c_emb) == len(emb)) else None

                t_cat = str(t.get("category") or "").strip()
                if opp_cat and t_cat and opp_cat != t_cat:
                    req_t = min(0.95, eff_title_t + eff_bonus)
                    req_c = min(0.95, eff_cent_t + eff_bonus)
                else:
                    req_t = eff_title_t
                    req_c = eff_cent_t

                if t_sim < req_t:
                    continue
                if c_sim is not None and c_sim < req_c:
                    continue

                if best_tid is None or (
                    t_sim > (best_title_sim or -1.0)
                    or (
                        abs(t_sim - (best_title_sim or -1.0)) < 1e-6
                        and (c_sim or 0.0) > (best_cent_sim or -1.0)
                    )
                ):
                    best_tid = tid
                    best_title_sim = t_sim
                    best_cent_sim = c_sim

        if best_tid is not None:
            new_members_by_theme[best_tid].append(opp)
        else:
            unassigned_after += 1

        if best_tid != old_tid:
            changes.append(
                {
                    "opportunity_id": oid,
                    "opportunity_title": opp_title,
                    "old_theme_id": old_tid,
                    "old_theme_title": old_theme_title,
                    "new_theme_id": best_tid,
                    "new_theme_title": (
                        str(active_themes[best_tid].get("title") or "")
                        if best_tid
                        else None
                    ),
                    "title_sim": round(best_title_sim, 4) if best_title_sim is not None else old_title_sim,
                    "cent_sim": round(best_cent_sim, 4) if best_cent_sim is not None else old_cent_sim,
                    "old_title_sim": old_title_sim,
                    "old_cent_sim": old_cent_sim,
                }
            )

    # 3. 统计各主题吐出/吸入明细
    ejected_map: dict[str, int] = {tid: 0 for tid in active_themes}
    absorbed_map: dict[str, int] = {tid: 0 for tid in active_themes}
    for ch in changes:
        o_tid = ch["old_theme_id"]
        n_tid = ch["new_theme_id"]
        if o_tid and o_tid in ejected_map:
            ejected_map[o_tid] += 1
        if n_tid and n_tid in absorbed_map:
            absorbed_map[n_tid] += 1

    theme_deltas: list[dict[str, Any]] = []
    for tid, t in active_themes.items():
        old_c = len(old_members_by_theme.get(tid, []))
        new_c = len(new_members_by_theme.get(tid, []))
        ej = ejected_map[tid]
        ab = absorbed_map[tid]
        if ej > 0 or ab > 0 or old_c != new_c:
            theme_deltas.append(
                {
                    "theme_id": tid,
                    "theme_title": str(t.get("title") or ""),
                    "old_count": old_c,
                    "new_count": new_c,
                    "ejected_count": ej,
                    "absorbed_count": ab,
                    "net_delta": new_c - old_c,
                }
            )
    theme_deltas.sort(key=lambda d: (d["ejected_count"], abs(d["net_delta"])), reverse=True)

    return {
        "thresholds": {
            "title_threshold": eff_title_t,
            "centroid_threshold": eff_cent_t,
            "drift_floor": eff_drift,
            "cross_category_bonus": eff_bonus,
        },
        "total_opportunities": len(all_opps),
        "total_themes": len(active_themes),
        "total_changes": len(changes),
        "unassigned_after": unassigned_after,
        "theme_deltas": theme_deltas,
        "changes": changes,
        "_internal": {
            "active_themes": active_themes,
            "new_members_by_theme": new_members_by_theme,
            "theme_title_embeddings": theme_title_embeddings,
            "all_opps": all_opps,
        },
    }


def apply_theme_reclustering(
    repository: BaseRepository,
    plan: dict[str, Any],
    settings: Settings,
    *,
    backup_path: Path,
) -> dict[str, Any]:
    """
    先备份原 theme_id 与主题向量/指标到 backup_path，再写入新归属、
    并用归属正确的条目重算各主题的干净质心与聚合指标。
    """
    internal = plan["_internal"]
    active_themes: dict[str, dict[str, Any]] = internal["active_themes"]
    new_members_by_theme: dict[str, list[dict[str, Any]]] = internal["new_members_by_theme"]
    theme_title_embeddings: dict[str, list[float]] = internal["theme_title_embeddings"]
    all_opps: list[dict[str, Any]] = internal["all_opps"]
    eff_title_t = float(plan["thresholds"]["title_threshold"])
    eff_drift = float(plan["thresholds"]["drift_floor"])
    now = datetime.now(timezone.utc)

    backup_payload = {
        "created_at": now.isoformat(),
        "thresholds": plan["thresholds"],
        "opportunities": [
            {
                "id": str(o.get("id") or ""),
                "title": o.get("title"),
                "theme_id": str(o["theme_id"]) if o.get("theme_id") else None,
            }
            for o in all_opps
        ],
        "themes": [
            {
                "id": tid,
                "title": t.get("title"),
                "status": t.get("status"),
                "evidence_count": t.get("evidence_count"),
                "opportunity_count": t.get("opportunity_count"),
                "source_platforms": list(t.get("source_platforms") or []),
                "paid_evidence_count": t.get("paid_evidence_count"),
                "recent_7d_count": t.get("recent_7d_count"),
                "evidence_score": t.get("evidence_score"),
                "avg_opportunity_score": t.get("avg_opportunity_score"),
                "max_personal_fit_score": t.get("max_personal_fit_score"),
                "theme_score": t.get("theme_score"),
                "centroid_embedding": t.get("centroid_embedding"),
                "title_embedding": t.get("title_embedding"),
            }
            for tid, t in active_themes.items()
        ],
    }
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    backup_path.write_text(json.dumps(backup_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # 1. 更新变更的机会 theme_id
    for ch in plan["changes"]:
        repository.set_opportunity_theme_id(ch["opportunity_id"], ch["new_theme_id"])

    # 2. 用干净成员重算每个主题的质心与指标，同时写入 title_embedding
    themes_updated = 0
    for tid, t in active_themes.items():
        members = new_members_by_theme.get(tid, [])
        t_emb = theme_title_embeddings.get(tid)
        clean_cent = _compute_clean_centroid(
            t_emb,
            members,
            title_threshold=eff_title_t,
            drift_floor=eff_drift,
        )
        metrics = compute_theme_metrics(
            members,
            current_status=str(t.get("status") or "emerging"),
            now=now,
        )
        updates: dict[str, Any] = {
            "evidence_count": metrics["evidence_count"],
            "opportunity_count": metrics["opportunity_count"],
            "source_platforms": metrics["source_platforms"],
            "paid_evidence_count": metrics["paid_evidence_count"],
            "recent_7d_count": metrics["recent_7d_count"],
            "evidence_score": metrics["evidence_score"],
            "avg_opportunity_score": metrics["avg_opportunity_score"],
            "max_personal_fit_score": metrics["max_personal_fit_score"],
            "theme_score": metrics["theme_score"],
            "status": metrics["status"],
        }
        if t_emb is not None:
            updates["title_embedding"] = t_emb
        if clean_cent is not None:
            updates["centroid_embedding"] = clean_cent
        repository.update_problem_theme(tid, updates)
        themes_updated += 1

    return {
        "backup_path": str(backup_path),
        "opportunities_updated": len(plan["changes"]),
        "themes_updated": themes_updated,
    }


def rollback_theme_reclustering(
    repository: BaseRepository,
    backup_path: Path,
) -> dict[str, Any]:
    """从备份 JSON 完整回滚机会 theme_id 及主题向量/指标。"""
    data = json.loads(backup_path.read_text(encoding="utf-8"))
    opps_restored = 0
    for item in data.get("opportunities") or []:
        oid = str(item.get("id") or "").strip()
        if not oid:
            continue
        repository.set_opportunity_theme_id(oid, item.get("theme_id"))
        opps_restored += 1

    themes_restored = 0
    for t in data.get("themes") or []:
        tid = str(t.get("id") or "").strip()
        if not tid:
            continue
        updates = {
            k: v
            for k, v in t.items()
            if k not in ("id", "title") and v is not None
        }
        repository.update_problem_theme(tid, updates)
        themes_restored += 1

    return {
        "backup_path": str(backup_path),
        "opportunities_restored": opps_restored,
        "themes_restored": themes_restored,
    }


def _build_demo_repository() -> InMemoryRepository:
    repo = InMemoryRepository()
    emb_blog = local_hash_embedding("把博客变成短视频")
    emb_gsc = local_hash_embedding("GSC 关键词蚕食与掉量急救诊断站")
    # 模拟被污染漂移后的黑洞质心
    drifted = [0.55 * a + 0.45 * b for a, b in zip(emb_blog, emb_gsc)]
    t_blog = repo.create_problem_theme(
        {
            "title": "把博客变成短视频",
            "summary": "把博客文章转成短视频脚本与字幕",
            "category": "细分场景工具",
            "opportunity_count": 2,
            "centroid_embedding": drifted,
            "title_embedding": emb_blog,
        }
    )
    o_blog = repo.create_opportunity(
        {
            "title": "把博客变成短视频",
            "category": "细分场景工具",
            "total_score": 76,
            "scores": {},
            "target_audience": "创作者",
            "pain_point_summary": "把博客文章转成短视频脚本与字幕",
            "monetization_model": "$19/mo",
            "mvp_action": "MVP",
            "acquisition_channel": "SEO",
            "risks_and_traps": "无",
            "core_evidence": "blog to short video",
            "embedding": emb_blog,
        }
    )
    repo.set_opportunity_theme_id(o_blog["id"], t_blog["id"])

    o_gsc = repo.create_opportunity(
        {
            "title": "GSC 关键词蚕食与掉量急救诊断站",
            "category": "细分场景工具",
            "total_score": 78,
            "scores": {},
            "target_audience": "独立站站长",
            "pain_point_summary": "GSC 掉量时排查关键词蚕食页面",
            "monetization_model": "$29/次",
            "mvp_action": "CSV 诊断",
            "acquisition_channel": "SEO",
            "risks_and_traps": "低频",
            "core_evidence": "GSC cannibalization",
            "embedding": emb_gsc,
        }
    )
    repo.set_opportunity_theme_id(o_gsc["id"], t_blog["id"])  # 误归集
    return repo


def _print_plan(plan: dict[str, Any], *, max_changes: int = 80) -> None:
    th = plan["thresholds"]
    print(
        f"Theme Reclustering Plan (DRY-RUN) | opps={plan['total_opportunities']} "
        f"| themes={plan['total_themes']} | changes={plan['total_changes']} "
        f"| unassigned_after={plan['unassigned_after']}"
    )
    print(
        f"Thresholds: TitleSim>={th['title_threshold']} | CentSim>={th['centroid_threshold']} "
        f"| DriftFloor>={th['drift_floor']} | CrossCatBonus=+{th['cross_category_bonus']}"
    )
    print("\n=== Per-Theme Ejected / Absorbed Summary ===")
    print(f"{'Theme':<32} | {'Old':>4} | {'New':>4} | {'Eject':>5} | {'Absorb':>6} | {'Net':>5}")
    print("-" * 72)
    for d in plan["theme_deltas"][:30]:
        print(
            f"{d['theme_title'][:30]:<32} | {d['old_count']:>4} | {d['new_count']:>4} | "
            f"{d['ejected_count']:>5} | {d['absorbed_count']:>6} | {d['net_delta']:>+5}"
        )

    print(f"\n=== Opportunity Assignment Changes (showing first {min(max_changes, len(plan['changes']))}/{len(plan['changes'])}) ===")
    print(f"{'TitleSim':>8} | {'CentSim':>8} | {'Opportunity':<30} | {'Old Theme':<22} -> New Theme")
    print("-" * 110)
    for ch in plan["changes"][:max_changes]:
        ts = f"{ch['title_sim']:.4f}" if ch["title_sim"] is not None else "   N/A"
        cs = f"{ch['cent_sim']:.4f}" if ch["cent_sim"] is not None else "   N/A"
        ot = (ch["opportunity_title"] or "")[:28]
        old_t = (ch["old_theme_title"] or "<空>")[:20]
        new_t = (ch["new_theme_title"] or "<置空>")[:24]
        print(f"{ts:>8} | {cs:>8} | {ot:<30} | {old_t:<22} -> {new_t}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="历史主题重聚脚本：按双门槛（TitleSim + CentSim）重新判定归属，支持 dry-run、自动备份与回滚"
    )
    parser.add_argument("--title-threshold", type=float, default=None, help="覆盖 THEME_TITLE_SIMILARITY_THRESHOLD")
    parser.add_argument("--centroid-threshold", type=float, default=None, help="覆盖 THEME_SIMILARITY_THRESHOLD")
    parser.add_argument("--drift-floor", type=float, default=None, help="覆盖 THEME_CENTROID_DRIFT_FLOOR")
    parser.add_argument("--limit", type=int, default=5000, help="最多扫描的机会数（默认 5000）")
    parser.add_argument("--no-embed", action="store_true", help="离线模式：不调用远端 Embedding API")
    parser.add_argument("--apply", action="store_true", help="备份并实际写入数据库（不加则仅 dry-run 预览）")
    parser.add_argument("--yes", action="store_true", help="配合 --apply 跳过交互确认")
    parser.add_argument("--backup-file", type=str, default="", help="备份 JSON 路径（默认 backups/theme_recluster_<ts>.json）")
    parser.add_argument("--rollback", type=str, default="", help="从指定备份 JSON 回滚")
    parser.add_argument("--max-changes", type=int, default=80, help="控制台最多打印的变更行数（默认 80）")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出计划")
    parser.add_argument("--demo", action="store_true", help="使用内置黑洞主题演示数据运行 dry-run")
    args = parser.parse_args()

    settings = get_settings()
    if args.demo:
        repo: BaseRepository = _build_demo_repository()
        use_api = False
        llm: LLMClient | None = None
    else:
        repo = create_repository(settings, dry_run=False)
        use_api = not args.no_embed
        llm = LLMClient(settings) if use_api else None

    try:
        if args.rollback:
            res = rollback_theme_reclustering(repo, Path(args.rollback))
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        plan = asyncio.run(
            plan_theme_reclustering(
                repo,
                settings,
                llm,
                title_threshold=args.title_threshold,
                centroid_threshold=args.centroid_threshold,
                drift_floor=args.drift_floor,
                use_embeddings_api=use_api,
                limit=args.limit,
            )
        )

        if args.json and not args.apply:
            public_plan = {k: v for k, v in plan.items() if k != "_internal"}
            print(json.dumps(public_plan, ensure_ascii=False, indent=2))
            return 0

        _print_plan(plan, max_changes=args.max_changes)
        if not args.apply:
            print("\nDry-run only: no database rows modified. Re-run with --apply after reviewing the list above.")
            return 0

        if not args.yes:
            ans = input(
                f"\nConfirm applying {plan['total_changes']} theme reassignments (with JSON backup)? [y/N]: "
            ).strip().lower()
            if ans not in ("y", "yes"):
                print("Aborted; no rows modified.")
                return 0

        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        backup_path = (
            Path(args.backup_file)
            if args.backup_file
            else Path("backups") / f"theme_recluster_{ts}.json"
        )
        applied = apply_theme_reclustering(repo, plan, settings, backup_path=backup_path)
        print(f"\nApplied cleanly: {json.dumps(applied, ensure_ascii=False)}")
        return 0
    finally:
        close_fn = getattr(repo, "close", None)
        if callable(close_fn):
            close_fn()


if __name__ == "__main__":
    raise SystemExit(main())
