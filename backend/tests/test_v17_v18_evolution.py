from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi.testclient import TestClient

from agents.expander import SourceExpanderAgent, apply_proposal_to_source_config
from agents.learner import compute_sample_weight
from api.app import create_app
from config.settings import Settings, SourceConfig
from db.repository import InMemoryRepository
from pipeline.enricher import (
    extract_search_query,
    format_enrichment_for_scorer,
    format_structured_signal_meta,
)
from pipeline.evolution import (
    compute_north_star_metrics,
    compute_source_health_and_roi,
)
from pipeline.reranker import rerank_candidates_for_push


class _FakeRerankLLM:
    def __init__(self, ranked_ids: list[str] | None = None, fail: bool = False) -> None:
        self.ranked_ids = ranked_ids or []
        self.fail = fail
        self.usage_stats = {
            "calls": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "estimated_cost_usd": 0.0,
        }

    async def chat_json(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        if self.fail:
            raise RuntimeError("mock llm failure")
        return {
            "ranked": [
                {"id": oid, "reason": f"相对排序第{idx}名：付费证据更实"}
                for idx, oid in enumerate(self.ranked_ids, start=1)
            ]
        }


def test_enricher_query_and_formatting() -> None:
    sig = {
        "title": "[WP:woocommerce] CSV invoice export broken and pro is too expensive",
        "engagement_meta": {
            "plugin_slug": "woocommerce",
            "rating": 2,
            "view_count": 320,
            "_source_role": "demand",
        },
    }
    q = extract_search_query(sig, "looking for cheaper export alternative")
    assert "CSV" in q or "csv" in q.lower()
    assert "WP:" not in q

    meta_str = format_structured_signal_meta(sig["engagement_meta"])
    assert "插件=woocommerce" in meta_str
    assert "评分=2" in meta_str
    assert "_source_role" not in meta_str

    unverified_txt = format_enrichment_for_scorer(None)
    assert "待验证" in unverified_txt

    verified_txt = format_enrichment_for_scorer(
        {
            "query": "woocommerce csv export",
            "verified": True,
            "autocomplete_suggestions": ["woocommerce csv export free"],
            "github_repos": [{"name": "org/woo-export", "stars": 420}],
            "market_competitors": [{"title": "Woo Exporter Pro", "url": "https://example.com"}],
        }
    )
    assert "woocommerce csv export free" in verified_txt
    assert "org/woo-export (420★)" in verified_txt
    assert "Woo Exporter Pro" in verified_txt


def test_reranker_pairwise_and_exploration_slot() -> None:
    cands = [
        {
            "id": "opp-1",
            "title": "高分适配1",
            "total_score": 85,
            "personal_fit_score": 88,
            "quadrant": "priority",
            "source_platforms": ["reddit"],
            "mention_count": 2,
            "core_evidence": "evidence 1",
        },
        {
            "id": "opp-2",
            "title": "高分适配2",
            "total_score": 82,
            "personal_fit_score": 84,
            "quadrant": "priority",
            "source_platforms": ["shopify_app_store"],
            "mention_count": 1,
            "core_evidence": "evidence 2",
        },
        {
            "id": "opp-3",
            "title": "高分适配3",
            "total_score": 81,
            "personal_fit_score": 82,
            "quadrant": "priority",
            "source_platforms": ["reddit"],
            "mention_count": 1,
            "core_evidence": "evidence 3",
        },
        {
            "id": "opp-4",
            "title": "跨界高市场机会（探索位）",
            "total_score": 80,
            "personal_fit_score": 52,
            "quadrant": "market_only",
            "source_platforms": ["discourse"],
            "mention_count": 2,
            "core_evidence": "evidence 4",
        },
    ]

    settings = Settings(min_push_score=75, enable_push_rerank=True, enable_exploration_slot=True)
    llm = _FakeRerankLLM(ranked_ids=["opp-2", "opp-1", "opp-3", "opp-4"])
    ranked = asyncio.run(rerank_candidates_for_push(cands, llm, settings, limit=3))  # type: ignore[arg-type]
    assert len(ranked) == 3
    assert ranked[0]["id"] == "opp-2"
    assert "相对排序第1名" in (ranked[0].get("rerank_reason") or "")
    # 第 3 槽应保留探索位 opp-4
    assert ranked[2]["id"] == "opp-4"
    assert ranked[2]["is_exploration"] is True

    # 异常时优雅降级
    failing_llm = _FakeRerankLLM(fail=True)
    fallback = asyncio.run(rerank_candidates_for_push(cands, failing_llm, settings, limit=3))  # type: ignore[arg-type]
    assert len(fallback) == 3
    assert fallback[0]["id"] == "opp-1"


def test_action_funnel_sample_weights() -> None:
    w_rev, lbl_rev = compute_sample_weight({"validation_outcome": "first_revenue"})
    w_paid, _ = compute_sample_weight({"validation_outcome": "paid_intent"})
    w_lp, _ = compute_sample_weight({"validation_outcome": "landing_page"})
    w_none, _ = compute_sample_weight({"validation_outcome": "none", "workflow_stage": "inbox"})
    assert w_rev == 5 and "首单" in lbl_rev
    assert w_rev > w_paid > w_lp > w_none


def test_evolution_source_health_roi_and_north_star() -> None:
    sources = [
        {"source_name": "reddit_vertical_buyers", "source_platform": "reddit", "collector_type": "api_rss"},
        {"source_name": "shopify_app_low_ratings", "source_platform": "shopify_app_store", "collector_type": "apify"},
    ]
    runs = [
        {
            "started_at": "2026-12-08T01:00:00+00:00",
            "source_stats_json": {
                "reddit_vertical_buyers": {"collected": 12},
                "shopify_app_low_ratings": {"collected": 0, "error": "timeout"},
            },
        },
        {
            "started_at": "2026-12-07T01:00:00+00:00",
            "source_stats_json": {
                "reddit_vertical_buyers": {"collected": 10},
                "shopify_app_low_ratings": {"collected": 0},
            },
        },
        {
            "started_at": "2026-12-06T01:00:00+00:00",
            "source_stats_json": {
                "reddit_vertical_buyers": {"collected": 8},
                "shopify_app_low_ratings": {"collected": 0},
            },
        },
    ]
    now = datetime.now(timezone.utc)
    opps = [
        {
            "id": "1",
            "source_platforms": ["reddit"],
            "user_feedback": "starred",
            "pushed_at": now.isoformat(),
            "workflow_stage": "validating",
            "validation_outcome": "paid_intent",
        },
        {
            "id": "2",
            "source_platforms": ["reddit"],
            "user_feedback": "starred",
            "pushed_at": now.isoformat(),
            "workflow_stage": "inbox",
            "validation_outcome": "none",
        },
        {
            "id": "3",
            "source_platforms": ["shopify_app_store"],
            "user_feedback": "dismissed",
            "pushed_at": now.isoformat(),
            "workflow_stage": "inbox",
            "validation_outcome": "none",
        },
    ]
    themes = [
        {"status": "accelerating", "last_seen_at": now.isoformat()},
        {"status": "emerging", "last_seen_at": now.isoformat()},
    ]
    audit_stats = {
        "audited_total": 10,
        "false_negative_count": 1,
        "true_negative_count": 9,
        "false_negative_rate": 10.0,
    }

    hr = compute_source_health_and_roi(sources, runs, opps, seed=42)
    assert hr["reddit_vertical_buyers"]["health"]["health_status"] == "healthy"
    assert hr["reddit_vertical_buyers"]["roi"]["budget_recommendation"] == "boost"
    assert hr["shopify_app_low_ratings"]["health"]["health_status"] == "broken"
    assert hr["shopify_app_low_ratings"]["health"]["consecutive_zero_runs"] == 3

    ns = compute_north_star_metrics(opps, themes, audit_stats, hr, now=now)
    assert ns["precision_at_5"] == 66.7
    assert ns["weekly_actionable_themes"] == 1
    assert ns["false_negative_rate"] == 10.0
    assert ns["validated_action_count"] == 1
    assert ns["broken_sources_count"] == 1


def test_source_expander_fallback_and_apply_config() -> None:
    repo = InMemoryRepository()
    repo.sync_sources_config(
        [
            SourceConfig(
                name="reddit_vertical_buyers",
                platform="reddit",
                collector="api_rss",
                params={"subreddits": ["bookkeeping"], "query_keywords": ["looking for"]},
            ),
            SourceConfig(
                name="reddit_pain_points",
                platform="reddit",
                collector="api_rss",
                params={"subreddits": ["SaaS"], "query_keywords": ["too expensive"]},
            ),
        ]
    )
    repo.create_opportunity(
        {
            "title": "Invoice OCR Tool",
            "category": "微工具/垂直SaaS",
            "total_score": 84,
            "scores": {
                "willingness_to_pay": 26,
                "mvp_feasibility": 22,
                "competition_gap": 16,
                "acquisition_clarity": 12,
                "retention_compounding": 8,
            },
            "target_audience": "Accountants",
            "pain_point_summary": "Manual PDF entry",
            "monetization_model": "$19/mo",
            "mvp_action": "MVP",
            "acquisition_channel": "r/bookkeeping",
            "risks_and_traps": "None",
            "tags": ["invoicing", "automation"],
            "core_evidence": "manual",
            "evidence_urls": [],
            "source_platforms": ["reddit"],
            "user_feedback": "starred",
        }
    )

    agent = SourceExpanderAgent(Settings(), repo)
    created = asyncio.run(agent.generate_proposals(include_dynamic_discovery=False))
    assert len(created) >= 2

    merged_sub = apply_proposal_to_source_config(
        {"proposal_type": "add_subreddit", "proposed_value": "r/Dentistry"},
        {"subreddits": ["bookkeeping"], "per_subreddit_limit": 80},
    )
    assert merged_sub["subreddits"] == ["bookkeeping", "Dentistry"]
    assert merged_sub["per_subreddit_limit"] == 80

    merged_kw = apply_proposal_to_source_config(
        {"proposal_type": "add_keyword", "proposed_value": "replace excel"},
        {"query_keywords": ["looking for"]},
    )
    assert "replace excel" in merged_kw["query_keywords"]


def test_v17_v18_api_audit_proposals_and_north_star() -> None:
    repo = InMemoryRepository()
    repo.sync_sources_config(
        [
            SourceConfig(
                name="reddit_vertical_buyers",
                platform="reddit",
                collector="api_rss",
                params={"subreddits": ["bookkeeping"], "query_keywords": ["looking for"]},
            )
        ]
    )
    opp = repo.create_opportunity(
        {
            "title": "自动化对账插件",
            "category": "微工具/垂直SaaS",
            "total_score": 83,
            "scores": {
                "willingness_to_pay": 25,
                "mvp_feasibility": 22,
                "competition_gap": 16,
                "acquisition_clarity": 12,
                "retention_compounding": 8,
            },
            "target_audience": "记账师",
            "pain_point_summary": "痛点",
            "monetization_model": "$19/mo",
            "mvp_action": "MVP",
            "acquisition_channel": "Reddit",
            "risks_and_traps": "无",
            "tags": ["bookkeeping"],
            "core_evidence": "evidence",
            "evidence_urls": [],
            "source_platforms": ["reddit"],
            "user_feedback": "starred",
            "pushed_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    sigs = repo.insert_raw_signals(
        [
            {
                "source_platform": "reddit",
                "source_name": "reddit_vertical_buyers",
                "url": "https://www.reddit.com/r/bookkeeping/comments/audit1/",
                "title": "Need bulk receipt OCR tool",
                "raw_content": "Spending hours every week typing receipts",
            },
            {
                "source_platform": "reddit",
                "source_name": "reddit_vertical_buyers",
                "url": "https://www.reddit.com/r/bookkeeping/comments/audit2/",
                "title": "Random meme post",
                "raw_content": "Just a funny joke about tax season",
            },
        ]
    )
    repo.mark_signal_rejected(sigs[0]["id"], "噪音", "误判为泛讨论")
    repo.mark_signal_rejected(sigs[1]["id"], "噪音", "纯粹娱乐水贴")

    app = create_app(
        settings=Settings(api_token="sec-18"),
        repository=repo,
        enable_scheduler=False,
    )
    headers = {"Authorization": "Bearer sec-18"}
    with TestClient(app) as client:
        # 1. 更新下游行动验证结果
        r_patch = client.patch(
            f"/api/opportunities/{opp['id']}",
            headers=headers,
            json={"validation_outcome": "paid_intent"},
        )
        assert r_patch.status_code == 200
        assert r_patch.json()["validation_outcome"] == "paid_intent"

        # 2. 盲审抽检与漏报率计算
        r_sample = client.get("/api/audit/rejected-sample", headers=headers)
        assert r_sample.status_code == 200
        assert len(r_sample.json()["items"]) == 2

        r_a1 = client.post(
            f"/api/audit/signals/{sigs[0]['id']}",
            headers=headers,
            json={"verdict": "false_negative", "note": "明显是 OCR 付费刚需"},
        )
        assert r_a1.status_code == 200
        assert r_a1.json()["signal"]["status"] == "pending"  # 自动捞回

        r_a2 = client.post(
            f"/api/audit/signals/{sigs[1]['id']}",
            headers=headers,
            json={"verdict": "true_negative"},
        )
        assert r_a2.status_code == 200
        assert r_a2.json()["stats"]["false_negative_rate"] == 50.0

        # 3. 扩源提案生成与采纳写回配置
        r_gen = client.post(
            "/api/source-proposals/generate",
            headers=headers,
            json={"include_dynamic_discovery": False},
        )
        assert r_gen.status_code == 200
        created_props = r_gen.json()["items"]
        assert len(created_props) >= 1

        target_prop = created_props[0]
        r_res = client.post(
            f"/api/source-proposals/{target_prop['id']}/resolve",
            headers=headers,
            json={"action": "approve"},
        )
        assert r_res.status_code == 200
        assert r_res.json()["proposal"]["status"] == "approved"

        # 4. 北极星指标
        r_ns = client.get("/api/metrics/north-star", headers=headers)
        assert r_ns.status_code == 200
        ns_data = r_ns.json()
        assert ns_data["precision_at_5"] == 100.0
        assert ns_data["false_negative_rate"] == 50.0
        assert ns_data["validated_action_count"] == 1
