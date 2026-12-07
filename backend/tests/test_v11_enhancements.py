from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi.testclient import TestClient

from api.app import create_app
from api.scheduler import RadarScheduler
from collectors import build_collector
from collectors.apify_collector import ApifyCollector
from collectors.community_collector import HackerNewsCollector, ProductHuntCollector
from config.settings import GlobalSourceConfig, Settings, SourceConfig
from db.repository import InMemoryRepository
from main import _apply_db_source_overrides, _is_source_in_cooldown, run_collectors, run_pipeline
from pipeline.llm_client import LLMClient


def test_hackernews_and_producthunt_collectors_parsing() -> None:
    cfg = GlobalSourceConfig(lookback_hours=24, max_items_per_source=10, max_content_chars=2000)
    settings = Settings()

    hn_src = SourceConfig(
        name="hackernews_pain_points",
        platform="hackernews",
        collector="api_rss",
        enabled=True,
        params={
            "min_points": 5,
            "min_comments": 2,
            "query_keywords": ["alternative", "tool"],
        },
    )
    hn_collector = build_collector(hn_src, cfg, settings)
    assert isinstance(hn_collector, HackerNewsCollector)

    now_iso = datetime.now(timezone.utc).isoformat()
    hn_signals = hn_collector._parse_hits(
        [
            {
                "objectID": "401001",
                "title": "Ask HN: Looking for a simpler alternative to Klaviyo for small Shopify stores?",
                "story_text": "<p>We pay $150/mo just for basic flow alerts.</p>",
                "author": "indie_dev",
                "points": 18,
                "num_comments": 9,
                "created_at": now_iso,
            },
            {
                "objectID": "401002",
                "title": "Low engagement noise",
                "points": 1,
                "num_comments": 0,
                "created_at": now_iso,
            },
        ]
    )
    assert len(hn_signals) == 1
    assert str(hn_signals[0].url) == "https://news.ycombinator.com/item?id=401001"
    assert "Klaviyo" in hn_signals[0].title

    ph_src = SourceConfig(
        name="producthunt_daily_launches",
        platform="producthunt",
        collector="api_rss",
        enabled=True,
    )
    ph_collector = build_collector(ph_src, cfg, settings)
    assert isinstance(ph_collector, ProductHuntCollector)

    atom_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <title>SheetSync Mini</title>
        <link rel="alternate" href="https://www.producthunt.com/posts/sheetsync-mini" />
        <content type="html">&lt;p&gt;1-click Stripe to Google Sheets micro tool&lt;/p&gt;</content>
        <author><name>Alice</name></author>
        <published>{now_iso}</published>
      </entry>
    </feed>"""
    ph_signals = ph_collector._parse_feed_xml(atom_xml)
    assert len(ph_signals) == 1
    assert ph_signals[0].title == "[PH] SheetSync Mini"
    assert "Stripe to Google Sheets" in ph_signals[0].raw_content


def test_apify_collector_deterministic_target_rotation() -> None:
    cfg = GlobalSourceConfig(lookback_hours=24, max_items_per_source=40, max_content_chars=2000)
    src = SourceConfig(
        name="shopify_app_low_ratings",
        platform="shopify_app_store",
        collector="apify",
        enabled=True,
        params={
            "apify_actor": "automation-lab/shopify-app-store-reviews-scraper",
            "hard_max_items": 30,
            "rotation_batch_size": 2,
            "min_interval_hours": 48,
            "actor_input": {
                "appSlugs": ["app1", "app2", "app3", "app4", "app5", "app6"],
                "maxReviews": 30,
            },
        },
    )
    collector = ApifyCollector(src, cfg, Settings())
    day0 = collector._build_actor_input(ordinal=0)
    day1 = collector._build_actor_input(ordinal=1)
    day2 = collector._build_actor_input(ordinal=2)

    assert day0["appSlugs"] == ["app1", "app2"]
    assert day1["appSlugs"] == ["app3", "app4"]
    assert day2["appSlugs"] == ["app5", "app6"]
    assert "rotation_batch_size" not in day0
    assert "min_interval_hours" not in day0


def test_llm_client_usage_cost_tracking() -> None:
    client = LLMClient(Settings())
    assert client.usage_stats["estimated_cost_usd"] == 0.0
    client._record_usage("deepseek-v4-pro", prompt_tokens=1_000_000, completion_tokens=500_000)
    stats = client.usage_stats
    assert stats["calls"] == 1
    assert stats["prompt_tokens"] == 1_000_000
    assert stats["completion_tokens"] == 500_000
    assert stats["estimated_cost_usd"] > 1.5
    client.reset_usage()
    assert client.usage_stats["calls"] == 0


def test_source_sync_preserves_db_overrides_and_api_updates_config() -> None:
    repo = InMemoryRepository()
    src_a = SourceConfig(
        name="reddit_pain_points",
        platform="reddit",
        collector="api_rss",
        enabled=True,
        params={"subreddits": ["shopify"], "min_interval_hours": 12},
    )
    repo.sync_sources_config([src_a])

    app = create_app(
        settings=Settings(api_token="admin-tok"),
        repository=repo,
        enable_scheduler=False,
    )
    headers = {"Authorization": "Bearer admin-tok"}
    with TestClient(app) as client:
        patch_resp = client.patch(
            "/api/sources/reddit_pain_points",
            headers=headers,
            json={
                "enabled": False,
                "config_json": {"subreddits": ["shopify", "SaaS"], "min_interval_hours": 24},
            },
        )
        assert patch_resp.status_code == 200
        body = patch_resp.json()
        assert body["enabled"] is False
        assert body["config_json"]["subreddits"] == ["shopify", "SaaS"]

    # 再次 sync 不能覆盖用户在数据库保存的参数与停用状态
    repo.sync_sources_config([src_a])
    rows = repo.list_sources_status()
    reddit_row = next(r for r in rows if r["source_name"] == "reddit_pain_points")
    assert reddit_row["enabled"] is False
    assert reddit_row["config_json"]["min_interval_hours"] == 24

    overridden = _apply_db_source_overrides([src_a], rows, selected_names=None)
    assert overridden == []


def test_cooldown_skip_and_budget_guardrail(monkeypatch: Any) -> None:
    repo = InMemoryRepository()
    recent_time = (datetime.now(timezone.utc) - timedelta(hours=4)).isoformat()
    src = SourceConfig(
        name="shopify_app_low_ratings",
        platform="shopify_app_store",
        collector="apify",
        enabled=True,
        params={"min_interval_hours": 48},
    )
    in_cd, remain = _is_source_in_cooldown(src, {"last_run_at": recent_time})
    assert in_cd is True
    assert remain > 40

    _, _, stats = asyncio.run(
        run_collectors(
            [src],
            GlobalSourceConfig(),
            Settings(),
            repo,
            db_sources_map={"shopify_app_low_ratings": {"last_run_at": recent_time}},
            respect_cooldown=True,
        )
    )
    assert stats["shopify_app_low_ratings"]["skipped_reason"] == "cooldown"

    # 验证每日预算熔断
    run = repo.create_pipeline_run()
    repo.finish_pipeline_run(
        run_id=run["id"],
        status="completed",
        source_stats={},
        funnel_stats={},
        estimated_cost_usd=2.5,
    )
    alerts: list[str] = []

    async def _fake_alert(self: Any, title: str, detail: str) -> None:
        alerts.append(title)

    monkeypatch.setattr("main.Notifier.send_alert", _fake_alert)
    monkeypatch.setattr("main.get_settings", lambda: Settings(daily_budget_usd=2.0))
    monkeypatch.setattr("main.create_repository", lambda settings, dry_run=False: repo)

    res = asyncio.run(
        run_pipeline(
            argparse.Namespace(
                dry_run=False,
                only_collect=False,
                skip_collect=False,
                no_push=True,
                sources="",
                max_pending=50,
            )
        )
    )
    assert res["budget_guard_triggered"] is True
    assert alerts == ["触发每日预算熔断保护"]


def test_weekly_digest_scheduler_registers_job() -> None:
    async def _noop_pipeline(_ns: Any) -> dict[str, Any]:
        return {}

    async def _noop_weekly() -> dict[str, Any]:
        return {"id": "ed-1"}

    async def _run() -> dict[str, Any]:
        sched = RadarScheduler(
            Settings(
                scheduler_enabled=True,
                scheduler_cron="0 8 * * *",
                weekly_digest_enabled=True,
                weekly_digest_cron="0 20 * * 0",
            ),
            pipeline_runner=_noop_pipeline,
            weekly_digest_runner=_noop_weekly,
        )
        sched.start()
        st = sched.status()
        sched.shutdown()
        return st

    status = asyncio.run(_run())
    assert status["weekly_digest_enabled"] is True
    assert status["next_weekly_digest_time"] is not None
