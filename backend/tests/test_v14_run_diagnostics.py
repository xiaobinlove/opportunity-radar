from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from fastapi.testclient import TestClient

from api.app import create_app
from api.scheduler import RadarScheduler
from config.settings import Settings
from db.repository import InMemoryRepository
from main import _build_outcome_diagnosis, run_triage
from pipeline.llm_client import LLMClient


def test_run_signals_endpoint_and_rescue_flow() -> None:
    repo = InMemoryRepository()
    run1 = repo.create_pipeline_run()
    inserted = repo.insert_raw_signals(
        [
            {
                "source_platform": "producthunt",
                "source_name": "producthunt_daily_launches",
                "url": "https://www.producthunt.com/posts/demo-1",
                "title": "[PH] Demo 1",
                "raw_content": "Just launched a new tool.",
            },
            {
                "source_platform": "reddit",
                "source_name": "reddit_pain_points",
                "url": "https://reddit.com/r/saas/comments/abc123",
                "title": "Need invoice automation plugin for Shopify",
                "raw_content": "We pay $49/mo right now and hate the buggy exports.",
            },
        ],
        run_id=run1["id"],
    )
    repo.mark_signal_rejected(inserted[0]["id"], "噪音", "仅产品发布，缺乏付费证据")
    repo.mark_signal_rejected(inserted[1]["id"], "噪音", "自荐求反馈")
    repo.finish_pipeline_run(
        run_id=run1["id"],
        status="completed",
        source_stats={},
        funnel_stats={
            "collected": 20,
            "inserted": 2,
            "triage_passed": 0,
            "triage_rejected": 2,
            "scored": 0,
            "outcome": "all_rejected",
        },
        estimated_cost_usd=0.01,
    )

    # 另造一条没有 run_id 的历史 run 验证时间窗兜底
    legacy_run = repo.create_pipeline_run()
    repo.insert_raw_signals(
        [
            {
                "source_platform": "github",
                "source_name": "github_trending_ai_tools",
                "url": "https://github.com/example/legacy-tool",
                "title": "Legacy Tool",
                "raw_content": "Legacy signal without run_id",
            }
        ],
        run_id=None,
    )
    repo.finish_pipeline_run(
        run_id=legacy_run["id"],
        status="completed",
        source_stats={},
        funnel_stats={"collected": 1, "inserted": 1},
        estimated_cost_usd=0.0,
    )

    settings = Settings(api_token="secret-token")
    app = create_app(settings=settings, repository=repo, enable_scheduler=False)
    headers = {"Authorization": "Bearer secret-token"}

    with TestClient(app) as client:
        r_sig = client.get(f"/api/runs/{run1['id']}/signals", headers=headers)
        assert r_sig.status_code == 200
        body = r_sig.json()
        assert body["fallback_by_time"] is False
        assert body["counts"]["total"] == 2
        assert body["counts"]["rejected"] == 2

        # 误杀捞回
        rescue_resp = client.post(
            f"/api/signals/{inserted[1]['id']}/rescue",
            headers=headers,
            json={"note": "真实 Shopify 发票插件付费痛点"},
        )
        assert rescue_resp.status_code == 200
        rescued_sig = rescue_resp.json()["signal"]
        assert rescued_sig["status"] == "pending"
        assert rescued_sig["rescued_at"] is not None
        assert rescued_sig["rescue_note"] == "真实 Shopify 发票插件付费痛点"

        # 校验状态计数更新
        r_sig_after = client.get(f"/api/runs/{run1['id']}/signals", headers=headers)
        assert r_sig_after.json()["counts"]["pending"] == 1
        assert r_sig_after.json()["counts"]["rejected"] == 1

        # 历史无 run_id 记录应按时间窗兜底查到信号
        r_legacy = client.get(f"/api/runs/{legacy_run['id']}/signals", headers=headers)
        assert r_legacy.status_code == 200
        assert r_legacy.json()["fallback_by_time"] is True
        assert r_legacy.json()["counts"]["total"] >= 1


def test_rescued_signal_bypasses_triage_and_feeds_prompt() -> None:
    repo = InMemoryRepository()
    sigs = repo.insert_raw_signals(
        [
            {
                "source_platform": "reddit",
                "source_name": "reddit_pain_points",
                "url": "https://reddit.com/r/shopify/comments/rescued1",
                "title": "Shopify invoice PDF export keeps breaking",
                "raw_content": "Happy to pay $30/mo for a lightweight replacement.",
            },
            {
                "source_platform": "reddit",
                "source_name": "reddit_pain_points",
                "url": "https://reddit.com/r/shopify/comments/normal2",
                "title": "Looking for a clean tax export plugin",
                "raw_content": "Current tool costs $99/mo and lacks CSV export.",
            },
        ]
    )
    repo.mark_signal_rejected(sigs[0]["id"], "噪音", "误判为自荐")
    repo.rescue_raw_signal(sigs[0]["id"], note="明确愿意每月付30美元替代旧插件")

    captured_prompts: list[str] = []

    class FakeLLMClient:
        async def chat_json(
            self,
            *,
            model: str,
            system_prompt: str,
            user_prompt: str,
            temperature: float = 0.2,
            reasoning_effort: str | None = None,
        ) -> dict[str, Any]:
            captured_prompts.append(system_prompt)
            return {
                "pass": True,
                "signal_type": "付费痛点",
                "reject_reason": None,
                "core_evidence": "Current tool costs $99/mo",
            }

    settings = Settings()
    pending = repo.get_pending_raw_signals(limit=10)
    passed, rejected_cnt, err_cnt = asyncio.run(
        run_triage(pending, repo, FakeLLMClient(), settings)  # type: ignore[arg-type]
    )
    assert err_cnt == 0
    assert rejected_cnt == 0
    assert len(passed) == 2
    # 第一条 rescued 信号直接放行，只对第 2 条调用了 LLM，且第 2 条注入了捞回正样本
    assert len(captured_prompts) == 1
    assert "人工从误杀中捞回的正样本" in captured_prompts[0]
    assert "明确愿意每月付30美元替代旧插件" in captured_prompts[0]


def test_outcome_diagnosis_and_scheduler_progress_reporting() -> None:
    diag_rejected = _build_outcome_diagnosis(
        {
            "collected": 104,
            "inserted": 6,
            "pending_processed": 6,
            "triage_passed": 0,
            "triage_rejected": 6,
            "merged": 0,
            "batch_merged": 0,
            "scored": 0,
        },
        {"reddit_pain_points": {"collected": 33, "inserted": 2, "error": None}},
        duration_seconds=59,
        top_reject_reasons=[{"reason": "仅产品发布，缺乏付费证据", "count": 4}],
    )
    assert diag_rejected["outcome"] == "all_rejected"
    assert "59s" in diag_rejected["outcome_detail"]
    assert "98 条已见过" in diag_rejected["outcome_detail"]
    assert diag_rejected["top_reject_reasons"][0]["count"] == 4

    diag_none = _build_outcome_diagnosis(
        {"collected": 50, "inserted": 0, "pending_processed": 0},
        {},
        duration_seconds=12,
        top_reject_reasons=[],
    )
    assert diag_none["outcome"] == "no_new_signals"

    async def _exercise_scheduler() -> None:
        observed_stages: list[str | None] = []

        async def _runner(ns: Any, progress_callback: Any = None) -> dict[str, Any]:
            if progress_callback:
                progress_callback(
                    {
                        "stage": "collecting",
                        "stage_label": "正在采集数据源 (1/3)",
                        "collected": 12,
                        "inserted": 3,
                    }
                )
            observed_stages.append(scheduler.status()["progress"]["stage"])  # type: ignore[index]
            await asyncio.sleep(0.01)
            return {
                "run_id": "run-abc",
                "outcome": "all_rejected",
                "outcome_label": "全部初筛淘汰",
                "outcome_detail": "用时 10s · 新增 3 条全部未通过初筛",
                "top_reject_reasons": [{"reason": "无付费证据", "count": 3}],
                "duration_seconds": 10,
                "estimated_cost_usd": 0.01,
            }

        scheduler = RadarScheduler(Settings(), pipeline_runner=_runner)
        started = scheduler.trigger_run()
        assert started is True
        assert scheduler._active_task is not None
        await scheduler._active_task
        st = scheduler.status()
        assert observed_stages == ["collecting"]
        assert st["is_running"] is False
        assert st["progress"] is None
        assert st["last_run_id"] == "run-abc"
        assert st["last_run_summary"]["outcome"] == "all_rejected"

    asyncio.run(_exercise_scheduler())
