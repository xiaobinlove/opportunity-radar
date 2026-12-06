from __future__ import annotations

import asyncio
from typing import Any

from fastapi.testclient import TestClient

from api.app import create_app
from config.settings import Settings, SourceConfig
from db.repository import InMemoryRepository


def _seed_sample_repo() -> tuple[InMemoryRepository, str, str]:
    repo = InMemoryRepository()
    repo.sync_sources_config(
        [
            SourceConfig(
                name="reddit_pain_points",
                platform="reddit",
                collector="api_rss",
                enabled=True,
            ),
            SourceConfig(
                name="shopify_app_low_ratings",
                platform="shopify_app_store",
                collector="apify",
                enabled=False,
            ),
        ]
    )

    opp1 = repo.create_opportunity(
        {
            "title": "Shopify Klaviyo 账单防护插件",
            "category": "浏览器/电商插件",
            "total_score": 88,
            "scores": {
                "willingness_to_pay": 27,
                "mvp_feasibility": 23,
                "competition_gap": 17,
                "acquisition_clarity": 13,
                "retention_compounding": 8,
            },
            "target_audience": "Shopify 中小卖家",
            "pain_point_summary": "bots 导致 Active Profiles 暴涨，月费翻倍到 $900",
            "monetization_model": "$19–$49/月",
            "mvp_action": "API 监控 + 阈值预警",
            "acquisition_channel": "Shopify App Store",
            "risks_and_traps": "官方推出类似预警",
            "tags": ["Shopify", "账单防护"],
            "core_evidence": "Klaviyo billing alert needed",
            "evidence_urls": [
                {"platform": "shopify_app_store", "url": "https://apps.shopify.com/klaviyo?review_id=1"}
            ],
            "source_platforms": ["shopify_app_store", "reddit"],
            "mention_count": 3,
            "user_feedback": "starred",
            "workflow_stage": "researching",
            "embedding": [1.0, 0.0, 0.0, 0.0],
        }
    )

    opp2 = repo.create_opportunity(
        {
            "title": "Chrome 评论批量导出微工具",
            "category": "微工具/垂直SaaS",
            "total_score": 78,
            "scores": {
                "willingness_to_pay": 24,
                "mvp_feasibility": 20,
                "competition_gap": 15,
                "acquisition_clarity": 11,
                "retention_compounding": 8,
            },
            "target_audience": "跨境电商运营",
            "pain_point_summary": "竞品插件按年收费且经常导出失败",
            "monetization_model": "$12/月",
            "mvp_action": "Chrome MV3 插件 MVP",
            "acquisition_channel": "Chrome Web Store",
            "risks_and_traps": "页面 DOM 改版",
            "tags": ["Chrome", "导出"],
            "core_evidence": "Need review export tool",
            "evidence_urls": [
                {"platform": "chrome_web_store", "url": "https://chromewebstore.google.com/detail/a"}
            ],
            "source_platforms": ["chrome_web_store"],
            "mention_count": 1,
            "user_feedback": "unreviewed",
            "workflow_stage": "inbox",
            "embedding": [0.0, 1.0, 0.0, 0.0],
        }
    )

    inserted = repo.insert_raw_signals(
        [
            {
                "source_platform": "reddit",
                "source_name": "reddit_pain_points",
                "url": "https://reddit.com/r/shopify/123",
                "title": "Klaviyo billed me $900 because of bot signups",
                "raw_content": "Need a bot blocker for Klaviyo profiles",
            }
        ]
    )
    repo.mark_signal_scored(
        signal_id=inserted[0]["id"],
        signal_type="付费痛点",
        core_evidence="Klaviyo billed me $900",
        opportunity_id=opp1["id"],
    )

    run = repo.create_pipeline_run()
    repo.finish_pipeline_run(
        run_id=run["id"],
        status="completed",
        source_stats={
            "reddit_pain_points": {
                "platform": "reddit",
                "collected": 20,
                "inserted": 12,
                "triage_total": 12,
                "triage_passed": 3,
                "triage_rejected": 9,
                "pass_rate": 25.0,
                "error": None,
            }
        },
        funnel_stats={"collected": 20, "scored": 1, "pushed": 1},
        estimated_cost_usd=0.12,
    )
    return repo, opp1["id"], opp2["id"]


def test_health_and_api_token_auth() -> None:
    repo, _, _ = _seed_sample_repo()
    settings = Settings(api_token="secret-radar-token", scheduler_enabled=False)
    app = create_app(settings=settings, repository=repo, enable_scheduler=False)

    with TestClient(app) as client:
        # /health 免鉴权
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"
        assert health.json()["repository_type"] == "InMemoryRepository"

        # 未携带 Token 访问 /api/* 返回 401
        unauth = client.get("/api/dashboard")
        assert unauth.status_code == 401

        # Bearer Token 鉴权通过
        ok_bearer = client.get(
            "/api/dashboard",
            headers={"Authorization": "Bearer secret-radar-token"},
        )
        assert ok_bearer.status_code == 200

        # X-API-Key 鉴权通过
        ok_header = client.get(
            "/api/blacklist",
            headers={"X-API-Key": "secret-radar-token"},
        )
        assert ok_header.status_code == 200


def test_opportunities_list_filter_detail_and_patch() -> None:
    repo, opp1_id, opp2_id = _seed_sample_repo()
    app = create_app(settings=Settings(api_token="", scheduler_enabled=False), repository=repo, enable_scheduler=False)

    with TestClient(app) as client:
        # 默认列表包含 2 条且不暴露 embedding
        res_all = client.get("/api/opportunities")
        assert res_all.status_code == 200
        data_all = res_all.json()
        assert data_all["total"] == 2
        assert "embedding" not in data_all["items"][0]

        # 共振过滤 + 最低分过滤
        res_res = client.get("/api/opportunities?resonance_only=true&min_score=80")
        assert res_res.status_code == 200
        assert res_res.json()["total"] == 1
        assert res_res.json()["items"][0]["id"] == opp1_id

        # 关键词检索
        res_q = client.get("/api/opportunities?q=导出")
        assert res_q.status_code == 200
        assert res_q.json()["total"] == 1
        assert res_q.json()["items"][0]["id"] == opp2_id

        # 详情页含 linked_signals
        res_detail = client.get(f"/api/opportunities/{opp1_id}")
        assert res_detail.status_code == 200
        detail = res_detail.json()
        assert len(detail["linked_signals"]) == 1
        assert detail["linked_signals"][0]["source_name"] == "reddit_pain_points"

        # 不存在 ID 返回 404
        assert client.get("/api/opportunities/non-existent-id").status_code == 404

        # PATCH 更新反馈为 dismissed 并写笔记 -> 立即进入负样本池
        res_patch = client.patch(
            f"/api/opportunities/{opp2_id}",
            json={
                "user_feedback": "dismissed",
                "workflow_stage": "archived",
                "user_notes": "DOM 变动太频繁，先放弃",
                "is_public": False,
            },
        )
        assert res_patch.status_code == 200
        patched = res_patch.json()
        assert patched["user_feedback"] == "dismissed"
        assert patched["workflow_stage"] == "archived"
        assert patched["user_notes"] == "DOM 变动太频繁，先放弃"

        neg_res = client.get("/api/negative-samples")
        assert neg_res.status_code == 200
        assert neg_res.json()["total"] == 1
        assert neg_res.json()["items"][0]["id"] == opp2_id


def test_blacklist_crud_endpoints() -> None:
    repo, _, _ = _seed_sample_repo()
    app = create_app(settings=Settings(api_token="", scheduler_enabled=False), repository=repo, enable_scheduler=False)

    with TestClient(app) as client:
        res_list = client.get("/api/blacklist")
        assert res_list.status_code == 200
        assert res_list.json()["total"] == 3

        res_add = client.post(
            "/api/blacklist",
            json={"keyword": "泛 AI 卖课贴", "reason": "无软件产品载体"},
        )
        assert res_add.status_code == 201
        assert res_add.json()["keyword"] == "泛 AI 卖课贴"
        assert client.get("/api/blacklist").json()["total"] == 4

        # 测试带斜杠的预置关键词删除
        res_del = client.delete("/api/blacklist/加密货币炒币/合约带单")
        assert res_del.status_code == 200
        assert res_del.json()["deleted"] is True
        assert client.get("/api/blacklist").json()["total"] == 3

        assert client.delete("/api/blacklist/不存在的词").status_code == 404


def test_sources_aggregation_and_toggle() -> None:
    repo, _, _ = _seed_sample_repo()
    app = create_app(settings=Settings(api_token="", scheduler_enabled=False), repository=repo, enable_scheduler=False)

    with TestClient(app) as client:
        res_sources = client.get("/api/sources")
        assert res_sources.status_code == 200
        items = {item["source_name"]: item for item in res_sources.json()["items"]}
        assert "reddit_pain_points" in items
        reddit_metrics = items["reddit_pain_points"]["metrics"]
        assert reddit_metrics["collected_7d"] == 20
        assert reddit_metrics["triage_passed_7d"] == 3
        assert reddit_metrics["avg_pass_rate"] == 25.0

        # 切换启用状态
        res_toggle = client.patch(
            "/api/sources/shopify_app_low_ratings",
            json={"enabled": True},
        )
        assert res_toggle.status_code == 200
        assert res_toggle.json()["enabled"] is True

        assert (
            client.patch("/api/sources/unknown_source", json={"enabled": False}).status_code
            == 404
        )


def test_dashboard_and_manual_run_trigger() -> None:
    repo, _, _ = _seed_sample_repo()
    gate = asyncio.Event()
    triggered_calls: list[dict[str, Any]] = []

    async def slow_runner(ns: Any) -> dict[str, Any]:
        triggered_calls.append({"sources": ns.sources, "dry_run": ns.dry_run})
        await gate.wait()
        return {"collected": 0}

    app = create_app(
        settings=Settings(api_token="", scheduler_enabled=False),
        repository=repo,
        enable_scheduler=False,
        pipeline_runner=slow_runner,
    )

    with TestClient(app) as client:
        dash = client.get("/api/dashboard?days=7")
        assert dash.status_code == 200
        d = dash.json()
        assert d["total_opportunities"] == 2
        assert d["high_score_count"] == 2
        assert d["starred_count"] == 1
        assert d["resonance_count"] == 1
        assert d["star_rate"] == 100.0
        assert d["estimated_cost_7d_usd"] == 0.12
        assert len(d["recent_runs"]) == 1

        # 第一次手动触发返回 202
        trig1 = client.post(
            "/api/runs/trigger",
            json={"sources": ["reddit_pain_points"], "dry_run": True},
        )
        assert trig1.status_code == 202
        assert trig1.json()["accepted"] is True

        # 任务尚未结束时再次触发返回 409 防并发
        trig2 = client.post("/api/runs/trigger", json={})
        assert trig2.status_code == 409

        # 放行后台任务并检查 runs 列表
        gate.set()
        runs = client.get("/api/runs")
        assert runs.status_code == 200
        assert len(runs.json()["items"]) == 1
        assert len(triggered_calls) == 1
