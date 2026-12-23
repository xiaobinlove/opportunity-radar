from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi.testclient import TestClient

from api.app import create_app
from config.settings import Settings
from db.repository import InMemoryRepository
from pipeline.notifier import (
    build_theme_alerts_feishu,
    build_theme_alerts_markdown,
    build_theme_alerts_telegram,
)
from pipeline.themes import (
    blend_centroid_embedding,
    compute_theme_metrics,
    has_paid_evidence_signal,
    rebuild_themes_from_history,
    sync_themes_for_opportunities,
)


def _make_opp_payload(
    title: str,
    platform: str,
    *,
    total_score: int = 82,
    fit_score: int | None = 80,
    wtp: int = 24,
    mentions: int = 1,
    pain: str = "We pay $49/mo for a bloated tool",
) -> dict[str, Any]:
    now_iso = datetime.now(timezone.utc).isoformat()
    return {
        "title": title,
        "category": "微工具/垂直SaaS",
        "total_score": total_score,
        "scores": {
            "willingness_to_pay": wtp,
            "mvp_feasibility": 21,
            "competition_gap": 16,
            "acquisition_clarity": 12,
            "retention_compounding": 9,
        },
        "personal_fit_score": fit_score,
        "quadrant": "priority" if (total_score >= 75 and (fit_score or 0) >= 70) else "market_only",
        "target_audience": "Shopify 商家",
        "pain_point_summary": pain,
        "monetization_model": "$19/mo",
        "mvp_action": "Chrome 插件 MVP",
        "acquisition_channel": "Shopify App Store",
        "risks_and_traps": "API 限制",
        "tags": ["SaaS"],
        "core_evidence": pain,
        "evidence_urls": [
            {
                "platform": platform,
                "url": f"https://example.com/{platform}/{title}",
                "title": title,
                "seen_at": now_iso,
            }
        ],
        "source_platforms": [platform],
        "mention_count": mentions,
    }


def test_compute_theme_metrics_and_centroid_blend() -> None:
    assert has_paid_evidence_signal({"scores": {"willingness_to_pay": 22}}) is True
    assert has_paid_evidence_signal({"pain_point_summary": "Costs $99/mo too expensive"}) is True
    assert has_paid_evidence_signal({"scores": {"willingness_to_pay": 10}, "pain_point_summary": "nice idea"}) is False

    now = datetime.now(timezone.utc)
    opps = [
        _make_opp_payload("Shopify 发票导出工具", "reddit", total_score=82, fit_score=84, mentions=2),
        _make_opp_payload("Shopify 对账插件平替", "shopify_app_store", total_score=84, fit_score=78, mentions=1),
    ]
    metrics = compute_theme_metrics(opps, current_status="emerging", now=now)
    assert metrics["evidence_count"] == 3
    assert metrics["opportunity_count"] == 2
    assert set(metrics["source_platforms"]) == {"reddit", "shopify_app_store"}
    assert metrics["paid_evidence_count"] == 2
    assert metrics["status"] == "accelerating"
    assert metrics["evidence_breakdown"]["volume_score"] == 18  # min(30, 3*6)
    assert metrics["evidence_breakdown"]["diversity_score"] == 18  # min(25, 2*9)
    assert metrics["evidence_score"] > 50
    assert metrics["theme_score"] > 60

    # validated 状态不应被自动降回 emerging
    validated_metrics = compute_theme_metrics([opps[0]], current_status="validated", now=now)
    assert validated_metrics["status"] == "validated"

    blended = blend_centroid_embedding([1.0, 0.0], [0.0, 1.0], existing_count=1)
    assert blended is not None
    assert abs(blended[0] - blended[1]) < 1e-5
    assert abs(sum(x * x for x in blended) - 1.0) < 1e-4


def test_sync_themes_first_seen_accelerating_and_watchlist_alerts() -> None:
    repo = InMemoryRepository()
    settings = Settings(theme_similarity_threshold=0.75, theme_first_seen_min_score=80)

    # 1. 第 1 条高分机会创建新主题并产生 first_seen 提醒
    opp1 = repo.create_opportunity(
        _make_opp_payload("Shopify 批量发票导出工具", "reddit", total_score=82, fit_score=85)
    )
    emb1 = [0.9, 0.1, 0.0, 0.0]
    res1 = sync_themes_for_opportunities(
        [opp1], [], {opp1["id"]: emb1}, repo, settings
    )
    assert res1["themes_created"] == 1
    assert len(res1["alerts"]) == 1
    assert res1["alerts"][0]["alert_type"] == "first_seen"
    theme_id = opp1["theme_id"]
    assert theme_id is not None

    # 2. 再来两条跨平台相似机会，自动挂载到同一主题并触发 accelerating
    opp2 = repo.create_opportunity(
        _make_opp_payload("Shopify 账单导出插件差评平替", "shopify_app_store", total_score=84, fit_score=80)
    )
    opp3 = repo.create_opportunity(
        _make_opp_payload("QuickBooks Shopify 同步需求", "stackexchange", total_score=80, fit_score=76)
    )
    emb2 = [0.88, 0.12, 0.0, 0.0]
    emb3 = [0.86, 0.14, 0.0, 0.0]
    res2 = sync_themes_for_opportunities(
        [opp2, opp3],
        [],
        {opp2["id"]: emb2, opp3["id"]: emb3},
        repo,
        settings,
    )
    assert res2["themes_created"] == 0
    assert res2["themes_updated"] >= 1
    assert opp2["theme_id"] == theme_id
    assert opp3["theme_id"] == theme_id
    theme_row = repo.get_problem_theme_by_id(theme_id)
    assert theme_row is not None
    assert theme_row["status"] == "accelerating"
    assert theme_row["evidence_count"] == 3
    assert len(theme_row["source_platforms"]) == 3
    assert res2["alerts"][0]["alert_type"] == "accelerating"

    # 3. 加入 Watchlist 后，当 dedup 归并命中 opp1 时产生 watchlist_update 提醒
    repo.update_problem_theme(theme_id, {"is_watched": True})
    repo.merge_into_opportunity(
        opp1["id"],
        {"platform": "wordpress_org", "url": "https://wp.org/support/1", "title": "WP support", "seen_at": datetime.now(timezone.utc).isoformat()},
        "wordpress_org",
    )
    res3 = sync_themes_for_opportunities([], [opp1["id"]], {}, repo, settings)
    assert res3["themes_updated"] == 1
    assert len(res3["alerts"]) == 1
    assert res3["alerts"][0]["alert_type"] == "watchlist_update"


def test_rebuild_themes_from_history() -> None:
    repo = InMemoryRepository()
    settings = Settings(theme_similarity_threshold=0.75)

    o1 = repo.create_opportunity({**_make_opp_payload("主题A-1", "reddit"), "embedding": [1.0, 0.0, 0.0]})
    o2 = repo.create_opportunity({**_make_opp_payload("主题A-2", "discourse"), "embedding": [0.98, 0.05, 0.0]})
    o3 = repo.create_opportunity({**_make_opp_payload("主题B-1", "github"), "embedding": [0.0, 0.0, 1.0]})

    out = rebuild_themes_from_history(repo, settings, days=30)
    assert out["processed"] == 3
    assert out["themes_created"] == 2
    assert out["themes_updated"] == 1

    themes, total = repo.list_problem_themes()
    assert total == 2
    assert repo.get_opportunity_by_id(o1["id"])["theme_id"] == repo.get_opportunity_by_id(o2["id"])["theme_id"]
    assert repo.get_opportunity_by_id(o3["id"])["theme_id"] != repo.get_opportunity_by_id(o1["id"])["theme_id"]


def test_v16_themes_api_endpoints_and_opportunity_link() -> None:
    repo = InMemoryRepository()
    settings = Settings(api_token="sec-16", theme_similarity_threshold=0.75)
    o1 = repo.create_opportunity({**_make_opp_payload("主题API-1", "reddit"), "embedding": [1.0, 0.0]})
    o2 = repo.create_opportunity({**_make_opp_payload("主题API-2", "stackexchange"), "embedding": [0.95, 0.05]})

    app = create_app(settings=settings, repository=repo, enable_scheduler=False)
    headers = {"Authorization": "Bearer sec-16"}

    with TestClient(app) as client:
        # 1. 重建历史聚类
        r_rebuild = client.post("/api/themes/rebuild", headers=headers, json={"days": 30})
        assert r_rebuild.status_code == 200
        assert r_rebuild.json()["themes_created"] == 1
        assert r_rebuild.json()["themes_updated"] == 1

        # 2. 列表与 summary
        r_list = client.get("/api/themes", headers=headers)
        assert r_list.status_code == 200
        body = r_list.json()
        assert body["total"] == 1
        assert body["summary"]["total_themes"] == 1
        theme_id = body["items"][0]["id"]

        # 3. PATCH Watchlist 与备注
        r_patch = client.patch(
            f"/api/themes/{theme_id}",
            headers=headers,
            json={"is_watched": True, "status": "validated", "watch_notes": "重点跟踪下周增长"},
        )
        assert r_patch.status_code == 200
        assert r_patch.json()["is_watched"] is True
        assert r_patch.json()["status"] == "validated"

        # 4. watched_only 过滤
        r_watched = client.get("/api/themes?watched_only=true", headers=headers)
        assert r_watched.status_code == 200
        assert r_watched.json()["total"] == 1

        # 5. 主题详情 + 证据时间线 + 关联机会
        r_detail = client.get(f"/api/themes/{theme_id}", headers=headers)
        assert r_detail.status_code == 200
        detail = r_detail.json()
        assert len(detail["opportunities"]) == 2
        assert len(detail["evidence_timeline"]) == 2
        assert detail["evidence_breakdown"]["diversity_score"] == 18

        # 6. 机会详情自动携带 theme
        r_opp = client.get(f"/api/opportunities/{o1['id']}", headers=headers)
        assert r_opp.status_code == 200
        assert r_opp.json()["theme"]["id"] == theme_id
        assert o2["id"] in {o["id"] for o in detail["opportunities"]}


def test_notifier_renders_theme_alerts() -> None:
    alerts = [
        {
            "alert_type": "accelerating",
            "reason": "已聚合 3 条证据、覆盖 2 个独立平台",
            "theme": {
                "id": "theme-123",
                "title": "Shopify 批量发票导出痛点",
                "theme_score": 84,
                "evidence_score": 76,
                "evidence_count": 3,
                "recent_7d_count": 3,
                "source_platforms": ["reddit", "shopify_app_store"],
            },
            "trigger_opportunity": {"title": "Shopify 账单插件平替"},
        }
    ]
    md = build_theme_alerts_markdown(alerts)
    assert "🚀 主题加速" in md
    assert "Shopify 批量发票导出痛点" in md

    tg = build_theme_alerts_telegram(alerts, web_public_url="https://radar.example.com")
    assert "🚀 主题加速" in tg
    assert "https://radar.example.com/themes/theme-123" in tg

    fs = build_theme_alerts_feishu(alerts)
    assert "Shopify 批量发票导出痛点" in str(fs)


def test_theme_clustering_guards_unrelated_and_missing_embedding() -> None:
    repo = InMemoryRepository()
    settings = Settings(theme_similarity_threshold=0.80)

    # 1. 已有主题 A（向量 [1, 0, 0]）
    opp_a = repo.create_opportunity(
        {**_make_opp_payload("把博客变成短视频", "reddit"), "category": "内容增长工具"}
    )
    sync_themes_for_opportunities([opp_a], [], {opp_a["id"]: [1.0, 0.0, 0.0]}, repo, settings)
    theme_a_id = opp_a["theme_id"]
    assert theme_a_id is not None

    # 2. 低相似度无关机会（sim < 0.75）-> 必须新建独立主题，不得硬塞进主题 A
    opp_unrelated = repo.create_opportunity(
        {**_make_opp_payload("GSC 关键词蚕食诊断", "reddit"), "category": "SEO 工具"}
    )
    sync_themes_for_opportunities(
        [opp_unrelated], [], {opp_unrelated["id"]: [0.3, 0.95, 0.0]}, repo, settings
    )
    assert opp_unrelated["theme_id"] is not None
    assert opp_unrelated["theme_id"] != theme_a_id

    # 3. 跨分类且相似度处于 0.80..0.84（低于 base + 0.05 = 0.85）-> 也不得强行合并
    opp_cross_cat = repo.create_opportunity(
        {**_make_opp_payload("跨分类边界测试", "reddit"), "category": "SEO 工具"}
    )
    sync_themes_for_opportunities(
        [opp_cross_cat], [], {opp_cross_cat["id"]: [0.82, 0.572, 0.0]}, repo, settings
    )
    assert opp_cross_cat["theme_id"] != theme_a_id

    # 4. 缺失向量 -> 保持 theme_id=None 待人工归集
    opp_no_emb = repo.create_opportunity(_make_opp_payload("无向量待归集机会", "mcp"))
    res_no_emb = sync_themes_for_opportunities([opp_no_emb], [], {}, repo, settings)
    assert opp_no_emb.get("theme_id") is None
    assert res_no_emb["themes_created"] == 0


def test_audit_theme_alignment_read_only() -> None:
    import asyncio
    from scripts.audit_theme_alignment import _build_demo_repository, audit_theme_alignment

    repo = _build_demo_repository()
    before_opps = {oid: o.get("theme_id") for oid, o in repo.opportunities.items()}
    report = asyncio.run(
        audit_theme_alignment(repo, llm_client=None, top_n=20, threshold=0.75, use_embeddings_api=False)
    )
    assert report["total_themed"] == 3
    assert report["below_threshold_count"] >= 1
    worst = report["lowest_items"][0]
    assert worst["opportunity_title"] == "GSC 关键词蚕食与掉量急救诊断站"
    assert worst["theme_title"] == "把博客变成短视频"
    assert worst["suspected_misaligned"] is True
    # 确认只读，未改动任何 theme_id
    after_opps = {oid: o.get("theme_id") for oid, o in repo.opportunities.items()}
    assert before_opps == after_opps


def test_blend_centroid_embedding_drift_cap() -> None:
    from db.repository import _cosine_similarity

    anchor = [1.0, 0.0, 0.0]
    old_cent = [0.95, 0.3122, 0.0]  # sim with anchor = 0.95
    far_vec = [0.0, 1.0, 0.0]       # orthogonal outlier

    # 带防漂移上限（>= 0.75）：直接 blend (weight=1) 会把相似度拉到 ~0.68，必须阻尼或跳过以维持 >= 0.75
    capped = blend_centroid_embedding(
        old_cent,
        far_vec,
        existing_count=1,
        anchor_vec=anchor,
        min_anchor_similarity=0.75,
    )
    assert capped is not None
    assert _cosine_similarity(capped, anchor) >= 0.75

    # 当旧质心已处于下限附近且新向量只会更偏 -> 跳过本次 blend，保持原质心
    edge_cent = [0.75, (1.0 - 0.75**2) ** 0.5, 0.0]
    skipped = blend_centroid_embedding(
        edge_cent,
        far_vec,
        existing_count=1,
        anchor_vec=anchor,
        min_anchor_similarity=0.75,
    )
    assert skipped == edge_cent


def test_dual_gate_rejects_drifted_black_hole_theme() -> None:
    repo = InMemoryRepository()
    settings = Settings(
        theme_title_similarity_threshold=0.72,
        theme_similarity_threshold=0.80,
        theme_centroid_drift_floor=0.75,
        theme_cross_category_bonus=0.05,
    )

    # 新机会向量与漂移质心极近（CentSim≈0.80+），但与主题标题很远（TitleSim≈0.55，放在独立第三轴以代表无关主题）
    black_hole = repo.create_problem_theme(
        {
            "title": "把博客变成短视频",
            "summary": "博客转短视频脚本",
            "category": "细分场景工具",
            "opportunity_count": 36,
            "title_embedding": [1.0, 0.0, 0.0],
            "centroid_embedding": [0.55, 0.835, 0.0],
        }
    )

    gsc_emb = [0.55, 0.835, 0.0]  # 对黑洞质心 CentSim=1.00，但对标题 TitleSim=0.55 < 0.72
    opp_gsc = repo.create_opportunity(
        {**_make_opp_payload("GSC 关键词蚕食与掉量急救诊断站", "reddit"), "category": "细分场景工具"}
    )
    sync_themes_for_opportunities([opp_gsc], [], {opp_gsc["id"]: gsc_emb}, repo, settings)
    assert opp_gsc["theme_id"] != black_hole["id"]

    # 另一个真正同类机会：TitleSim=0.85 且 CentSim=0.91 -> 双门槛通过，应归入 black_hole
    # 注意：用正交的 z 轴分量使其与 opp_gsc 保持区分
    same_emb = [0.85, 0.5268, 0.0]
    # 把 black_hole 的 z 轴置小、opp_gsc 的 y 轴换到 z 轴以便隔离
    repo.update_problem_theme(
        opp_gsc["theme_id"],
        {"title_embedding": [0.0, 0.0, 1.0], "centroid_embedding": [0.0, 0.0, 1.0]},
    )
    opp_same = repo.create_opportunity(
        {**_make_opp_payload("博客文章自动拆成短视频", "reddit"), "category": "细分场景工具"}
    )
    sync_themes_for_opportunities([opp_same], [], {opp_same["id"]: same_emb}, repo, settings)
    assert opp_same["theme_id"] == black_hole["id"]


def test_recluster_themes_plan_apply_and_rollback(tmp_path) -> None:
    import asyncio
    from scripts.recluster_themes import (
        apply_theme_reclustering,
        plan_theme_reclustering,
        rollback_theme_reclustering,
    )

    repo = InMemoryRepository()
    settings = Settings(
        theme_title_similarity_threshold=0.72,
        theme_similarity_threshold=0.80,
        theme_centroid_drift_floor=0.75,
        theme_cross_category_bonus=0.05,
    )
    emb_blog = [1.0, 0.0, 0.0]
    emb_gsc = [0.2, 0.98, 0.0]
    drifted = [0.6, 0.8, 0.0]
    t_blog = repo.create_problem_theme(
        {
            "title": "把博客变成短视频",
            "summary": "博客转短视频",
            "category": "细分场景工具",
            "opportunity_count": 2,
            "title_embedding": emb_blog,
            "centroid_embedding": drifted,
        }
    )
    o_blog = repo.create_opportunity(
        {**_make_opp_payload("把博客变成短视频", "reddit"), "category": "细分场景工具", "embedding": emb_blog}
    )
    o_gsc = repo.create_opportunity(
        {**_make_opp_payload("GSC 关键词蚕食与掉量急救诊断站", "reddit"), "category": "细分场景工具", "embedding": emb_gsc}
    )
    repo.set_opportunity_theme_id(o_blog["id"], t_blog["id"])
    repo.set_opportunity_theme_id(o_gsc["id"], t_blog["id"])

    plan = asyncio.run(
        plan_theme_reclustering(repo, settings, llm_client=None, use_embeddings_api=False)
    )
    assert plan["total_changes"] == 1
    assert plan["changes"][0]["opportunity_id"] == o_gsc["id"]
    assert plan["changes"][0]["new_theme_id"] is None
    assert plan["theme_deltas"][0]["ejected_count"] == 1
    assert plan["theme_deltas"][0]["new_count"] == 1

    # dry-run 不改库
    assert repo.get_opportunity_by_id(o_gsc["id"])["theme_id"] == t_blog["id"]

    # apply + backup
    backup_file = tmp_path / "recluster_backup.json"
    res_apply = apply_theme_reclustering(repo, plan, settings, backup_path=backup_file)
    assert res_apply["opportunities_updated"] == 1
    assert backup_file.is_file()
    assert repo.get_opportunity_by_id(o_gsc["id"])["theme_id"] is None
    assert repo.get_opportunity_by_id(o_blog["id"])["theme_id"] == t_blog["id"]
    updated_theme = repo.get_problem_theme_by_id(t_blog["id"], include_embedding=True)
    assert updated_theme["opportunity_count"] == 1
    assert updated_theme["centroid_embedding"][0] > 0.99  # 仅保留干净成员，质心恢复锚点

    # rollback 恢复原值
    res_rb = rollback_theme_reclustering(repo, backup_file)
    assert res_rb["opportunities_restored"] == 2
    assert repo.get_opportunity_by_id(o_gsc["id"])["theme_id"] == t_blog["id"]
    restored_theme = repo.get_problem_theme_by_id(t_blog["id"], include_embedding=True)
    assert restored_theme["centroid_embedding"] == drifted


def test_unified_carrier_seed_not_ejected_and_online_match() -> None:
    import asyncio
    from scripts.recluster_themes import plan_theme_reclustering

    repo = InMemoryRepository()
    settings = Settings()
    assert settings.theme_cross_category_bonus == 0.03

    title_vec = [1.0, 0.0, 0.0]
    core_ev_vec = [0.3, 0.9539, 0.0]  # 与主题 title_embedding 相似度仅 0.30（旧 core_evidence 错位场景）

    theme = repo.create_problem_theme(
        {
            "title": "销售冷邮件外展开源托管版",
            "summary": "开源冷邮件工具免部署托管",
            "category": "开源托管封装",
            "opportunity_count": 1,
            "title_embedding": title_vec,
            "centroid_embedding": title_vec,
        }
    )
    seed_opp = repo.create_opportunity(
        {
            **_make_opp_payload("销售冷邮件外展开源托管版", "github"),
            "category": "开源托管封装",
            "embedding": core_ev_vec,
            "title_embedding": title_vec,
        }
    )
    repo.set_opportunity_theme_id(seed_opp["id"], theme["id"])

    # 1) 重聚规划必须优先使用 title_embedding，种子条正常保留（无误吐、无需 seed_exempt）
    plan = asyncio.run(
        plan_theme_reclustering(repo, settings, llm_client=None, use_embeddings_api=False)
    )
    assert plan["carrier_stats"]["with_title_embedding"] == 1
    assert plan["carrier_stats"]["missing_title_embedding"] == 0
    assert plan["total_changes"] == 0
    assert len(plan["seed_exemptions"]) == 0
    assert len(plan["rejected_seeds"]) == 0

    # 2) 在线 _attach_or_create_theme_for_opportunity 也必须使用 opp.title_embedding
    new_opp = repo.create_opportunity(
        {
            **_make_opp_payload("冷邮件外展托管平台", "reddit"),
            "category": "开源托管封装",
            "embedding": core_ev_vec,
            "title_embedding": [0.95, 0.3122, 0.0],
        }
    )
    sync_themes_for_opportunities(
        [new_opp],
        [],
        {new_opp["id"]: core_ev_vec},
        repo,
        settings,
    )
    assert new_opp["theme_id"] == theme["id"]


def test_cross_category_bonus_003_boundary() -> None:
    repo = InMemoryRepository()
    settings = Settings(
        theme_title_similarity_threshold=0.72,
        theme_similarity_threshold=0.80,
        theme_centroid_drift_floor=0.75,
        theme_cross_category_bonus=0.03,
    )

    anchor = [1.0, 0.0, 0.0]
    cent = [0.95, 0.3122, 0.0]
    t_parenting = repo.create_problem_theme(
        {
            "title": "育儿数字资料站收购与买量套利评估",
            "summary": "母婴数字资料站收购",
            "category": "收购改造/信息差",
            "opportunity_count": 2,
            "title_embedding": anchor,
            "centroid_embedding": cent,
        }
    )

    # 跨分类 TitleSim=0.76 >= 0.75 (0.72+0.03) 且 CentSim≈0.92 >= 0.83 -> 必须通过
    opp_pass = repo.create_opportunity(
        {**_make_opp_payload("母婴数字资料包独立站（买量套利型）", "flippa"), "category": "数字资产变现"}
    )
    pass_vec = [0.76, 0.6499, 0.0]
    sync_themes_for_opportunities(
        [opp_pass],
        [],
        {opp_pass["id"]: pass_vec},
        repo,
        settings,
        title_embeddings_by_opp_id={opp_pass["id"]: pass_vec},
    )
    assert opp_pass["theme_id"] == t_parenting["id"]

    # 跨分类 TitleSim=0.74 < 0.75 -> 必须被拒绝
    opp_fail = repo.create_opportunity(
        {**_make_opp_payload("跨分类差一点不过线", "flippa"), "category": "数字资产变现"}
    )
    fail_vec = [0.74, 0.0, (1.0 - 0.74**2) ** 0.5]
    sync_themes_for_opportunities(
        [opp_fail],
        [],
        {opp_fail["id"]: fail_vec},
        repo,
        settings,
        title_embeddings_by_opp_id={opp_fail["id"]: fail_vec},
    )
    assert opp_fail["theme_id"] != t_parenting["id"]


def test_recluster_seed_exempt_and_rejected_seed() -> None:
    import asyncio
    from scripts.recluster_themes import plan_theme_reclustering

    repo = InMemoryRepository()
    settings = Settings(
        theme_title_similarity_threshold=0.72,
        theme_similarity_threshold=0.80,
        theme_centroid_drift_floor=0.75,
        theme_cross_category_bonus=0.03,
        theme_seed_exempt_min_title_similarity=0.68,
    )

    # 1) 同名种子 TitleSim=0.69 (>=0.68, <0.72) -> 保留并标 seed_exempt
    t_keep = repo.create_problem_theme(
        {
            "title": "种子豁免边界测试",
            "summary": "s",
            "category": "细分场景工具",
            "title_embedding": [1.0, 0.0, 0.0, 0.0],
            "centroid_embedding": [1.0, 0.0, 0.0, 0.0],
        }
    )
    o_keep = repo.create_opportunity(
        {
            **_make_opp_payload("种子豁免边界测试", "github"),
            "category": "细分场景工具",
            "title_embedding": [0.69, (1.0 - 0.69**2) ** 0.5, 0.0, 0.0],
        }
    )
    repo.set_opportunity_theme_id(o_keep["id"], t_keep["id"])

    # 2) 同名种子 TitleSim=0.60 (<0.68) -> 不豁免，照常吐出并进入 rejected_seeds
    t_drop = repo.create_problem_theme(
        {
            "title": "低相似度不豁免种子",
            "summary": "d",
            "category": "细分场景工具",
            "title_embedding": [0.0, 0.0, 1.0, 0.0],
            "centroid_embedding": [0.0, 0.0, 1.0, 0.0],
        }
    )
    o_drop = repo.create_opportunity(
        {
            **_make_opp_payload("低相似度不豁免种子", "github"),
            "category": "细分场景工具",
            "title_embedding": [0.0, 0.0, 0.60, 0.80],
        }
    )
    repo.set_opportunity_theme_id(o_drop["id"], t_drop["id"])

    plan = asyncio.run(
        plan_theme_reclustering(repo, settings, llm_client=None, use_embeddings_api=False)
    )
    assert len(plan["seed_exemptions"]) == 1
    assert plan["seed_exemptions"][0]["opportunity_id"] == o_keep["id"]
    assert plan["seed_exemptions"][0]["seed_exempt"] is True

    assert len(plan["rejected_seeds"]) == 1
    assert plan["rejected_seeds"][0]["opportunity_id"] == o_drop["id"]
    assert plan["rejected_seeds"][0]["seed_exempt"] is False
    assert [c["opportunity_id"] for c in plan["changes"]] == [o_drop["id"]]
    assert plan["changes"][0]["new_theme_id"] is None


def test_backfill_opportunity_title_embeddings_resume_and_budget_guard() -> None:
    import asyncio
    from scripts.backfill_opportunity_title_embeddings import backfill_opportunity_title_embeddings

    class FakeEmbedLLM:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def embed(self, text: str) -> list[float]:
            self.calls.append(text)
            return [0.1, 0.2, 0.3]

    repo = InMemoryRepository()
    o1 = repo.create_opportunity(
        {**_make_opp_payload("已有向量", "reddit"), "title_embedding": [1.0, 0.0, 0.0]}
    )
    o2 = repo.create_opportunity(_make_opp_payload("待回填向量", "reddit"))

    fake_llm = FakeEmbedLLM()
    res = asyncio.run(
        backfill_opportunity_title_embeddings(repo, Settings(daily_budget_usd=2.0), fake_llm, limit=10)
    )
    assert res["budget_stopped"] is False
    assert res["total_missing_scanned"] == 1
    assert res["updated"] == 1
    assert res["remaining_estimate"] == 0
    assert repo.opportunities[o2["id"]]["title_embedding"] == [0.1, 0.2, 0.3]
    assert repo.opportunities[o1["id"]]["title_embedding"] == [1.0, 0.0, 0.0]
    assert "title_embedding" not in repo.get_opportunity_by_id(o2["id"])

    # 模拟今日预算已耗尽 -> 必须立即熔断停止
    o3 = repo.create_opportunity(_make_opp_payload("超预算不应回填", "reddit"))
    run = repo.create_pipeline_run()
    repo.finish_pipeline_run(run["id"], status="completed", source_stats={}, funnel_stats={}, estimated_cost_usd=2.5)
    fake_llm2 = FakeEmbedLLM()
    res_blocked = asyncio.run(
        backfill_opportunity_title_embeddings(repo, Settings(daily_budget_usd=2.0), fake_llm2, limit=10)
    )
    assert res_blocked["budget_stopped"] is True
    assert res_blocked["updated"] == 0
    assert res_blocked["remaining_estimate"] == 1
    assert len(fake_llm2.calls) == 0
    assert repo.opportunities[o3["id"]]["title_embedding"] is None
