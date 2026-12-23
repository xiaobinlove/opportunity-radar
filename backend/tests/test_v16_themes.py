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
