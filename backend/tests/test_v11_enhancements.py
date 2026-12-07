from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.scheduler import RadarScheduler
from collectors import build_collector
from collectors.apify_collector import ApifyCollector
from collectors.community_collector import HackerNewsCollector, ProductHuntCollector
from config.settings import GlobalSourceConfig, Settings, SourceConfig
from db.repository import InMemoryRepository
from main import (
    _apply_db_source_overrides,
    _is_source_in_cooldown,
    compute_adaptive_source_update,
    run_collectors,
    run_pipeline,
)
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


def test_adaptive_cooldown_backoff_recovery_and_cursor_rotation() -> None:
    base_src = SourceConfig(
        name="shopify_app_low_ratings",
        platform="shopify_app_store",
        collector="apify",
        enabled=True,
        params={
            "apify_actor": "automation-lab/shopify-app-store-reviews-scraper",
            "rotation_batch_size": 4,
            "adaptive_cooldown": True,
            "min_interval_hours": 24,
            "max_interval_hours": 168,
            "active_insert_threshold": 3,
            "actor_input": {
                "appSlugs": [f"app{i}" for i in range(1, 13)],
                "maxReviews": 30,
            },
        },
    )

    # 第 1 次空跑：24h -> 48h，游标 0 -> 4
    p1 = compute_adaptive_source_update(base_src, collected=10, inserted=0)
    assert p1 is not None
    assert p1["_adaptive"]["current_interval_hours"] == 48.0
    assert p1["_adaptive"]["consecutive_empty_runs"] == 1
    assert p1["_adaptive"]["rotation_cursor"] == 4
    assert p1["_adaptive"]["total_targets"] == 12

    # 验证 ApifyCollector 读取游标 4 并切出 app5..app8，同时不透传 _adaptive
    src2 = base_src.model_copy(update={"params": p1})
    batch2 = ApifyCollector(src2, GlobalSourceConfig(), Settings())._build_actor_input()
    assert batch2["appSlugs"] == ["app5", "app6", "app7", "app8"]
    assert "_adaptive" not in batch2
    assert "adaptive_cooldown" not in batch2

    # 连续空跑退避至封顶 168h（48 -> 96 -> 168），游标 4 -> 8 -> 0 回绕
    p2 = compute_adaptive_source_update(src2, collected=10, inserted=0)
    assert p2 is not None
    assert p2["_adaptive"]["current_interval_hours"] == 96.0
    assert p2["_adaptive"]["rotation_cursor"] == 8

    src3 = base_src.model_copy(update={"params": p2})
    p3 = compute_adaptive_source_update(src3, collected=10, inserted=0)
    assert p3 is not None
    assert p3["_adaptive"]["current_interval_hours"] == 168.0
    assert p3["_adaptive"]["consecutive_empty_runs"] == 3
    assert p3["_adaptive"]["rotation_cursor"] == 0

    # 验证 _is_source_in_cooldown 读取 _adaptive.current_interval_hours=168
    now = datetime.now(timezone.utc)
    src4 = base_src.model_copy(update={"params": p3})
    in_cd, remain = _is_source_in_cooldown(
        src4, {"last_run_at": (now - timedelta(hours=100)).isoformat()}, now=now
    )
    assert in_cd is True
    assert remain == 68.0

    # 温和回弹：0 < inserted < 3 -> 168 * 0.75 = 126.0
    p4 = compute_adaptive_source_update(src4, collected=8, inserted=1)
    assert p4 is not None
    assert p4["_adaptive"]["current_interval_hours"] == 126.0
    assert p4["_adaptive"]["consecutive_empty_runs"] == 0

    # 活跃回弹：inserted >= 3 -> 重置回基础值 24.0
    src5 = base_src.model_copy(update={"params": p4})
    p5 = compute_adaptive_source_update(src5, collected=12, inserted=5)
    assert p5 is not None
    assert p5["_adaptive"]["current_interval_hours"] == 24.0
    assert p5["_adaptive"]["last_adjustment"] == "reset_active"


def test_gemini_4_official_pricing_and_thinking_level_mapping() -> None:
    from pipeline.llm_client import _estimate_model_cost, _resolve_gemini_thinking_level

    # 1M input + 1M output 的官方单价验证
    assert _estimate_model_cost("gemini-4-hydrogen", 1_000_000, 1_000_000) == pytest.approx(9.00)
    assert _estimate_model_cost("gemini-4-neon", 1_000_000, 1_000_000) == pytest.approx(18.00)
    assert _estimate_model_cost("gemini-4-carbon", 1_000_000, 1_000_000) == pytest.approx(24.00)
    assert _estimate_model_cost("gemini-3.8-flash", 1_000_000, 1_000_000) == pytest.approx(4.50)
    assert _estimate_model_cost("gemini-3.5-flash-lite", 1_000_000, 1_000_000) == pytest.approx(2.80)

    # thinking_level 映射仅对 Gemini 4 生效
    assert _resolve_gemini_thinking_level("gemini-4-hydrogen", "none") == "LOW"
    assert _resolve_gemini_thinking_level("gemini-4-hydrogen", "low") == "LOW"
    assert _resolve_gemini_thinking_level("gemini-4-neon", "medium") == "MEDIUM"
    assert _resolve_gemini_thinking_level("gemini-4-neon", "high") == "HIGH"
    assert _resolve_gemini_thinking_level("gemini-4-neon", "max") == "XHIGH"
    assert _resolve_gemini_thinking_level("gemini-3.8-flash", "low") is None


def test_gemini_usage_includes_thoughts_tokens() -> None:
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from config.settings import Settings
    from pipeline.llm_client import LLMClient

    captured_configs: list[object] = []

    class FakeModels:
        def generate_content(self, *, model, contents, config):
            captured_configs.append(config)
            return SimpleNamespace(
                text='{"ok": true}',
                usage_metadata=SimpleNamespace(
                    prompt_token_count=100,
                    candidates_token_count=40,
                    thoughts_token_count=260,
                ),
            )

    client = LLMClient(Settings(llm_provider="gemini", gemini_api_key="dummy-key"))
    client._genai_client = SimpleNamespace(models=FakeModels())

    out = asyncio.run(
        client.chat_json(
            model="gemini-4-neon",
            system_prompt="Return JSON",
            user_prompt="Test",
            reasoning_effort="medium",
        )
    )
    assert out == {"ok": True}
    assert len(captured_configs) == 1
    thinking_cfg = getattr(captured_configs[0], "thinking_config", None)
    assert thinking_cfg is not None
    assert str(getattr(thinking_cfg, "thinking_level", "")).endswith("MEDIUM")

    stats = client.usage_stats
    assert stats["prompt_tokens"] == 100
    assert stats["completion_tokens"] == 300  # 40 candidates + 260 thoughts
    expected_cost = (100 * 3.00 + 300 * 15.00) / 1_000_000
    assert stats["estimated_cost_usd"] == pytest.approx(expected_cost, rel=1e-4)


def test_scheduler_api_get_update_persist_and_validation() -> None:
    repo = InMemoryRepository()
    settings = Settings(
        api_token="secret-token",
        scheduler_enabled=True,
        scheduler_cron="30 7 * * *",
        scheduler_timezone="Asia/Shanghai",
        weekly_digest_enabled=True,
        weekly_digest_cron="0 20 * * 0",
    )
    headers = {"Authorization": "Bearer secret-token"}

    app1 = create_app(settings=settings, repository=repo, enable_scheduler=True)
    with TestClient(app1) as client:
        res0 = client.get("/api/scheduler", headers=headers)
        assert res0.status_code == 200
        body0 = res0.json()
        assert body0["enabled"] is True
        assert body0["cron"] == "30 7 * * *"
        assert body0["next_run_time"] is not None

        # 1) 关闭自动触发 + 修改周期 + 关闭周报
        res1 = client.patch(
            "/api/scheduler",
            headers=headers,
            json={
                "enabled": False,
                "cron": "0 */6 * * *",
                "weekly_digest_enabled": False,
            },
        )
        assert res1.status_code == 200
        body1 = res1.json()
        assert body1["enabled"] is False
        assert body1["cron"] == "0 */6 * * *"
        assert body1["next_run_time"] is None
        assert body1["weekly_digest_enabled"] is False
        assert body1["next_weekly_digest_time"] is None

        # 2) 非法 Cron 应返回 422 且不能覆盖已有配置
        bad = client.patch(
            "/api/scheduler",
            headers=headers,
            json={"enabled": True, "cron": "not a cron"},
        )
        assert bad.status_code == 422
        still = client.get("/api/scheduler", headers=headers).json()
        assert still["enabled"] is False
        assert still["cron"] == "0 */6 * * *"

    # 3) 重建应用后应自动从 repo.get_app_setting("scheduler") 恢复配置
    app2 = create_app(settings=settings, repository=repo, enable_scheduler=True)
    with TestClient(app2) as client2:
        restored = client2.get("/api/scheduler", headers=headers).json()
        assert restored["enabled"] is False
        assert restored["cron"] == "0 */6 * * *"
        assert restored["weekly_digest_enabled"] is False


def test_scheduler_hot_reload_jobs() -> None:
    async def _noop_pipeline(_ns: Any) -> dict[str, Any]:
        return {}

    async def _noop_weekly() -> dict[str, Any]:
        return {"id": "ed-1"}

    async def _run() -> None:
        sched = RadarScheduler(
            Settings(
                scheduler_enabled=False,
                scheduler_cron="30 7 * * *",
                weekly_digest_enabled=False,
                weekly_digest_cron="0 20 * * 0",
            ),
            pipeline_runner=_noop_pipeline,
            weekly_digest_runner=_noop_weekly,
        )
        sched.start()
        try:
            st0 = sched.status()
            assert st0["started"] is True
            assert st0["enabled"] is False
            assert st0["next_run_time"] is None

            st1 = sched.update_config(enabled=True, cron="0 */4 * * *")
            assert st1["enabled"] is True
            assert st1["cron"] == "0 */4 * * *"
            assert st1["next_run_time"] is not None

            st2 = sched.update_config(enabled=False)
            assert st2["enabled"] is False
            assert st2["next_run_time"] is None
        finally:
            sched.shutdown()

    asyncio.run(_run())


def test_openai_responses_api_and_extra_headers() -> None:
    from types import SimpleNamespace

    from pipeline.llm_client import LLMClient

    captured: list[dict[str, Any]] = []

    class FakeResponses:
        async def create(self, **kwargs: Any) -> Any:
            captured.append(kwargs)
            return SimpleNamespace(
                output_text='{"ok": true, "note": "responses ok"}',
                usage=SimpleNamespace(input_tokens=40, output_tokens=60),
            )

    settings = Settings(
        llm_provider="openai_compatible",
        openai_api_key="sk-test-proxy",
        openai_base_url="https://proxy.example.com/v1",
        openai_wire_api="responses",
        openai_extra_headers='{"x-openai-actor-authorization": "local-image-extension"}',
    )
    assert settings.openai_extra_headers_dict == {
        "x-openai-actor-authorization": "local-image-extension"
    }

    client = LLMClient(settings)
    openai_cli = client._get_openai_client()
    assert openai_cli.default_headers.get("x-openai-actor-authorization") == "local-image-extension"
    client._openai_client = SimpleNamespace(responses=FakeResponses())

    out = asyncio.run(
        client.chat_json(
            model="gpt-6.2-sol",
            system_prompt="Return JSON",
            user_prompt="Check proxy",
            reasoning_effort="low",
        )
    )
    assert out == {"ok": True, "note": "responses ok"}
    assert len(captured) == 1
    assert captured[0]["model"] == "gpt-6.2-sol"
    assert captured[0]["store"] is False
    assert captured[0]["reasoning"] == {"effort": "low"}
    assert client.usage_stats["prompt_tokens"] == 40
    assert client.usage_stats["completion_tokens"] == 60


def test_llm_api_get_patch_persist_and_restore() -> None:
    repo = InMemoryRepository()
    settings = Settings(
        api_token="secret-token",
        llm_provider="gemini",
        llm_triage_model="gemini-4-hydrogen",
        llm_scorer_model="gemini-4-neon",
        gemini_api_key="gm-secret-should-never-leak",
        openai_api_key="sk-secret-should-never-leak",
        openai_base_url="https://proxy.example.com/v1",
        openai_wire_api="responses",
        deepseek_api_key="",
    )
    headers = {"Authorization": "Bearer secret-token"}

    app1 = create_app(settings=settings, repository=repo, enable_scheduler=False)
    with TestClient(app1) as client:
        r0 = client.get("/api/llm", headers=headers)
        assert r0.status_code == 200
        raw_text = r0.text
        assert "gm-secret" not in raw_text
        assert "sk-secret" not in raw_text
        data0 = r0.json()
        assert data0["llm_provider"] == "gemini"
        assert data0["providers"]["openai_compatible"]["configured"] is True
        assert data0["providers"]["deepseek"]["configured"] is False

        # 未配置 deepseek key 应拒绝切换
        r_bad = client.patch(
            "/api/llm",
            headers=headers,
            json={"llm_provider": "deepseek", "llm_triage_model": "deepseek-chat"},
        )
        assert r_bad.status_code == 400

        # 切换到 ChatGPT 中转站模型
        r1 = client.patch(
            "/api/llm",
            headers=headers,
            json={
                "llm_provider": "openai_compatible",
                "llm_triage_model": "gpt-6.2-sol",
                "llm_scorer_model": "gpt-6.1-terra",
                "llm_triage_reasoning_effort": "low",
                "llm_scorer_reasoning_effort": "medium",
                "openai_wire_api": "responses",
            },
        )
        assert r1.status_code == 200
        data1 = r1.json()
        assert data1["llm_provider"] == "openai_compatible"
        assert data1["llm_triage_model"] == "gpt-6.2-sol"
        assert data1["llm_scorer_model"] == "gpt-6.1-terra"

    # 重建应用应自动从 app_settings['llm'] 恢复
    fresh_settings = Settings(
        api_token="secret-token",
        llm_provider="gemini",
        llm_triage_model="gemini-4-hydrogen",
        llm_scorer_model="gemini-4-neon",
        gemini_api_key="gm-secret",
        openai_api_key="sk-secret",
        openai_base_url="https://proxy.example.com/v1",
    )
    app2 = create_app(settings=fresh_settings, repository=repo, enable_scheduler=False)
    with TestClient(app2) as client2:
        restored = client2.get("/api/llm", headers=headers).json()
        assert restored["llm_provider"] == "openai_compatible"
        assert restored["llm_triage_model"] == "gpt-6.2-sol"
        assert restored["llm_scorer_model"] == "gpt-6.1-terra"
        assert restored["openai_wire_api"] == "responses"
