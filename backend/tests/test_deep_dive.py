from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agents.deep_dive import DeepDiveAgent
from agents.researcher import WebEvidence
from api.app import create_app
from bot.telegram_bot import TelegramFeedbackBot
from config.settings import Settings
from db.repository import InMemoryRepository


class FakeDeepDiveLLM:
    def __init__(self, should_fail_synthesize: bool = False) -> None:
        self.should_fail_synthesize = should_fail_synthesize
        self.synthesize_prompts: list[str] = []

    async def chat_json(
        self,
        model: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        if "商业竞品情报研究员" in system_prompt:
            return {
                "queries": [
                    "Klaviyo billing alert shopify app",
                    "Shopify active profile monitor pricing",
                ]
            }

        if self.should_fail_synthesize:
            raise RuntimeError("Simulated LLM failure during synthesis")

        self.synthesize_prompts.append(user_prompt)
        return {
            "verdict": "强烈建议验证",
            "executive_summary": "痛点直接涉及真实高额月费损失，竞品空白明确，1 周内可上线 Shopify 轻量预警插件验证付费转化。",
            "competitors": [
                {
                    "name": "Klaviyo Native Alerts",
                    "url": "https://apps.shopify.com/klaviyo-email-marketing",
                    "pricing": "$20–$900+/月",
                    "core_features": "邮件营销与自动化",
                    "key_weaknesses": "缺乏低成本 Active Profiles 异常激增预警与自动拦截",
                    "differentiation_angle": "仅做 $19/月 轻量计费防护与 Bot 清理外挂",
                }
            ],
            "positioning_md": "### 定位\n- 砍掉重型营销功能，专注 Klaviyo 账单保护。\n- 定价：$19/月 基础预警，$49/月 自动清理。",
            "mvp_blueprint_md": "### 7 天蓝图\n- Day 1-2: Shopify App OAuth + Klaviyo API Key 接入\n- Day 3-5: 每日 Profile 增量检测与 Slack/邮件告警\n- Day 6-7: 上架落地页并在 r/shopify 冷启动",
            "gtm_assets": {
                "landing_page_zh": {
                    "headline": "别再让僵尸账号悄悄翻倍你的 Klaviyo 账单",
                    "subheadline": "1 分钟接入，异常增长实时预警并自动抑制无效 Profiles，每月省下 $200+",
                    "bullet_points": ["实时阈值预警", "Bot 流量识别", "无侵入只读权限起步"],
                    "cta": "免费扫描最近 30 天浪费账单",
                },
                "landing_page_en": {
                    "headline": "Stop Bot Signups From Doubling Your Klaviyo Bill",
                    "subheadline": "Real-time Active Profile spike alerts & cleanup for Shopify stores.",
                    "bullet_points": ["Instant Spike Alerts", "Bot Profile Detection", "2-min Setup"],
                    "cta": "Audit My Klaviyo Profiles Free",
                },
                "community_posts": [
                    {
                        "channel": "Reddit r/shopify",
                        "title": "Anyone else get hit by sudden Klaviyo tier jumps from bot signups?",
                        "body": "Built a tiny script to alert before the billing cycle closes—happy to share.",
                    }
                ],
                "seo_keywords": [
                    "klaviyo billing protection",
                    "prevent klaviyo overcharge shopify",
                ],
            },
        }


class FakeResearcher:
    async def research_queries(
        self, queries: list[str], max_total_sources: int = 6
    ) -> list[WebEvidence]:
        return [
            WebEvidence(
                title="Klaviyo Email Marketing & SMS - Shopify App Store",
                url="https://apps.shopify.com/klaviyo-email-marketing",
                query=queries[0],
                snippet="Active profiles billing complaints",
                content="Pricing starts at $20/mo and scales rapidly with active profiles.",
                provider="firecrawl_search",
            )
        ]


class FakeNotifier:
    def __init__(self) -> None:
        self.sent: list[tuple[str, int]] = []

    async def send_deep_dive_report_summary(
        self, opp: dict[str, Any], report: dict[str, Any]
    ) -> None:
        self.sent.append((opp["id"], int(report["version"])))


def _seed_opp(repo: InMemoryRepository) -> str:
    opp = repo.create_opportunity(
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
            "tags": ["Shopify", "Klaviyo"],
            "core_evidence": "Klaviyo billed me $900 due to bot profiles",
            "evidence_urls": [
                {"platform": "shopify_app_store", "url": "https://apps.shopify.com/klaviyo?review_id=1"}
            ],
            "source_platforms": ["shopify_app_store"],
        }
    )
    return opp["id"]


@pytest.mark.asyncio
async def test_deep_dive_agent_full_pipeline_and_versioning() -> None:
    repo = InMemoryRepository()
    opp_id = _seed_opp(repo)
    fake_llm = FakeDeepDiveLLM()
    fake_notifier = FakeNotifier()
    settings = Settings(
        telegram_bot_token="bot-token",
        telegram_chat_id="123456",
        web_public_url="https://radar.example.com",
    )

    agent = DeepDiveAgent(
        settings=settings,
        repository=repo,
        llm_client=fake_llm,  # type: ignore[arg-type]
        researcher=FakeResearcher(),  # type: ignore[arg-type]
        notifier=fake_notifier,  # type: ignore[arg-type]
    )

    report_v1 = await agent.run(opp_id, notify_telegram=True)
    assert report_v1["version"] == 1
    assert report_v1["verdict"] == "强烈建议验证"
    assert len(report_v1["citations_json"]) == 1
    assert "https://apps.shopify.com/klaviyo-email-marketing" in fake_llm.synthesize_prompts[0]

    opp_after = repo.get_opportunity_by_id(opp_id)
    assert opp_after is not None
    assert opp_after["deep_dive_status"] == "done"
    assert opp_after["workflow_stage"] == "researching"
    assert fake_notifier.sent == [(opp_id, 1)]

    # 再跑一次应生成 v2
    report_v2 = await agent.run(opp_id, notify_telegram=False)
    assert report_v2["version"] == 2
    reports = repo.list_opportunity_reports(opp_id)
    assert [r["version"] for r in reports] == [2, 1]


@pytest.mark.asyncio
async def test_deep_dive_agent_failure_marks_failed() -> None:
    repo = InMemoryRepository()
    opp_id = _seed_opp(repo)
    agent = DeepDiveAgent(
        settings=Settings(),
        repository=repo,
        llm_client=FakeDeepDiveLLM(should_fail_synthesize=True),  # type: ignore[arg-type]
        researcher=FakeResearcher(),  # type: ignore[arg-type]
        notifier=FakeNotifier(),  # type: ignore[arg-type]
    )

    with pytest.raises(RuntimeError, match="Simulated LLM failure"):
        await agent.run(opp_id, notify_telegram=False)

    opp_after = repo.get_opportunity_by_id(opp_id)
    assert opp_after is not None
    assert opp_after["deep_dive_status"] == "failed"


def test_api_deep_dive_trigger_conflict_and_reports() -> None:
    repo = InMemoryRepository()
    opp_id = _seed_opp(repo)
    gate = asyncio.Event()
    triggered_ids: list[str] = []

    async def fake_runner(target_id: str) -> dict[str, Any]:
        triggered_ids.append(target_id)
        repo.update_opportunity_deep_dive_status(target_id, "running")
        await gate.wait()
        saved = repo.create_opportunity_report(
            {
                "opportunity_id": target_id,
                "verdict": "强烈建议验证",
                "executive_summary": "测试结论",
                "competitors_json": [],
                "positioning_md": "定位",
                "mvp_blueprint_md": "蓝图",
                "gtm_assets_json": {},
                "citations_json": [],
                "estimated_cost_usd": 0.08,
            }
        )
        repo.update_opportunity_deep_dive_status(target_id, "done")
        return saved

    app = create_app(
        settings=Settings(api_token="", scheduler_enabled=False),
        repository=repo,
        enable_scheduler=False,
        deep_dive_runner=fake_runner,
    )

    with TestClient(app) as client:
        assert client.post("/api/opportunities/missing-id/deep-dive").status_code == 404

        res1 = client.post(f"/api/opportunities/{opp_id}/deep-dive")
        assert res1.status_code == 202
        assert res1.json()["deep_dive_status"] == "queued"

        # 处于 queued/running 再次触发返回 409
        res2 = client.post(f"/api/opportunities/{opp_id}/deep-dive")
        assert res2.status_code == 409

        gate.set()

        reports_res = client.get(f"/api/opportunities/{opp_id}/reports")
        assert reports_res.status_code == 200
        assert reports_res.json()["deep_dive_status"] == "done"
        assert len(reports_res.json()["items"]) == 1

        detail_res = client.get(f"/api/opportunities/{opp_id}")
        assert detail_res.status_code == 200
        assert detail_res.json()["latest_report"]["version"] == 1
        assert triggered_ids == [opp_id]


@pytest.mark.asyncio
async def test_telegram_bot_dive_button_triggers_agent() -> None:
    repo = InMemoryRepository()
    opp_id = _seed_opp(repo)
    calls: list[tuple[str, dict[str, Any]]] = []
    ran_ids: list[str] = []

    async def fake_api(method: str, payload: dict[str, Any]) -> dict[str, Any]:
        calls.append((method, payload))
        return {"ok": True, "result": {}}

    async def fake_dive(target_id: str) -> dict[str, Any]:
        ran_ids.append(target_id)
        repo.update_opportunity_deep_dive_status(target_id, "done")
        return {"id": "rep-1", "opportunity_id": target_id, "version": 1}

    bot = TelegramFeedbackBot(
        settings=Settings(telegram_bot_token="bot-token", telegram_chat_id="123456"),
        repository=repo,
        api_caller=fake_api,
        deep_dive_runner=fake_dive,
    )

    await bot.process_update(
        {
            "callback_query": {
                "id": "cb-dive",
                "data": f"wf:dive:{opp_id}",
                "message": {"message_id": 88, "chat": {"id": 123456}},
            }
        }
    )
    # 让后台 create_task 完成
    await asyncio.sleep(0.02)

    assert ran_ids == [opp_id]
    opp_after = repo.get_opportunity_by_id(opp_id)
    assert opp_after is not None
    assert opp_after["deep_dive_status"] == "done"
    assert any(m == "editMessageText" and "已出研报" in p["text"] for m, p in calls)
