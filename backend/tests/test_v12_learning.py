from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from fastapi.testclient import TestClient

from agents.learner import PreferenceLearner
from api.app import create_app
from bot.telegram_bot import TelegramFeedbackBot
from config.settings import Settings
from db.repository import InMemoryRepository
from pipeline.dedup import DedupCandidate
from pipeline.scorer import run_deep_scoring
from pipeline.triage import TriagedSignal, TriageResult, run_triage


class CapturePromptLLM:
    def __init__(self) -> None:
        self.triage_prompts: list[str] = []
        self.scorer_prompts: list[str] = []

    async def chat_json(
        self,
        model: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        if "初筛员" in system_prompt:
            self.triage_prompts.append(system_prompt)
            return {
                "pass": True,
                "signal_type": "付费痛点",
                "reject_reason": None,
                "core_evidence": "Merchant needs Klaviyo spam guard",
            }
        self.scorer_prompts.append(system_prompt)
        return {
            "title": "Klaviyo 垃圾注册拦截插件",
            "category": "浏览器/电商插件",
            "total_score": 88,
            "scores": {
                "willingness_to_pay": 26,
                "mvp_feasibility": 22,
                "competition_gap": 17,
                "acquisition_clarity": 14,
                "retention_compounding": 9,
            },
            "target_audience": "Shopify 独立站商家",
            "pain_point_summary": "垃圾注册推高按活跃用户计费档位",
            "monetization_model": "$19/月 账单防护订阅",
            "mvp_action": "Shopify App Webhook + 每日异常增量检测",
            "acquisition_channel": "Shopify App Store",
            "risks_and_traps": "注意 API 限流",
            "tags": ["shopify", "klaviyo"],
        }


def test_feedback_tags_distill_and_public_privacy() -> None:
    repo = InMemoryRepository()
    now_iso = datetime.now(timezone.utc).isoformat()
    opp1 = repo.create_opportunity(
        {
            "title": "Shopify 账单预警插件",
            "category": "浏览器/电商插件",
            "total_score": 88,
            "scores": {"willingness_to_pay": 26, "mvp_feasibility": 22, "competition_gap": 17, "acquisition_clarity": 14, "retention_compounding": 9},
            "target_audience": "Shopify 卖家",
            "pain_point_summary": "账单突然翻倍痛点极强",
            "monetization_model": "$19/月",
            "mvp_action": "Webhook 告警",
            "acquisition_channel": "Shopify App Store",
            "risks_and_traps": "API 变更",
            "source_platforms": ["reddit"],
            "embedding": [1.0, 0.0, 0.0],
            "first_seen_at": now_iso,
            "last_seen_at": now_iso,
        }
    )
    opp2 = repo.create_opportunity(
        {
            "title": "大厂内置的通用 AI 写作插件",
            "category": "浏览器/电商插件",
            "total_score": 78,
            "scores": {"willingness_to_pay": 18, "mvp_feasibility": 20, "competition_gap": 15, "acquisition_clarity": 15, "retention_compounding": 10},
            "target_audience": "泛内容创作者",
            "pain_point_summary": "纯换皮写作助手缺少差异化",
            "monetization_model": "$9/月",
            "mvp_action": "Chrome 侧边栏",
            "acquisition_channel": "Chrome Store",
            "risks_and_traps": "严重红海",
            "source_platforms": ["chrome_web_store"],
            "embedding": [0.0, 1.0, 0.0],
            "first_seen_at": now_iso,
            "last_seen_at": now_iso,
        }
    )

    app = create_app(
        settings=Settings(
            api_token="tok-v12",
            openai_api_key="",
            deepseek_api_key="",
            gemini_api_key="",
        ),
        repository=repo,
        enable_scheduler=False,
    )
    headers = {"Authorization": "Bearer tok-v12"}

    with TestClient(app) as client:
        # 1. 打上收藏与毙掉理由并设置公开 opp1
        r1 = client.patch(
            f"/api/opportunities/{opp1['id']}",
            headers=headers,
            json={
                "user_feedback": "starred",
                "feedback_tags": ["付费痛点极强", "1周可出MVP"],
                "user_notes": "直接关联商家月费流失，极易成单",
                "is_public": True,
            },
        )
        assert r1.status_code == 200
        assert r1.json()["feedback_tags"] == ["付费痛点极强", "1周可出MVP"]

        r2 = client.patch(
            f"/api/opportunities/{opp2['id']}",
            headers=headers,
            json={
                "user_feedback": "dismissed",
                "feedback_tags": ["红海/大厂已做", "伪需求/难收钱"],
                "user_notes": "浏览器原生自带且无壁垒",
            },
        )
        assert r2.status_code == 200

        # 2. 验证 /api/public/digest 绝不泄露 feedback_tags 或 user_notes
        pub_resp = client.get("/api/public/digest")
        assert pub_resp.status_code == 200
        pub_opps = pub_resp.json()["opportunities"]
        assert len(pub_opps) == 1
        assert "feedback_tags" not in pub_opps[0]
        assert "user_notes" not in pub_opps[0]

        # 3. 提炼偏好画像（离线无 key 走确定性统计模板降级）
        distill_resp = client.post("/api/preferences/distill", headers=headers)
        assert distill_resp.status_code == 200
        prof = distill_resp.json()
        assert "付费痛点极强" in prof["summary_md"]
        assert "红海/大厂已做" in prof["summary_md"]
        assert prof["sample_counts"] == {"starred": 1, "dismissed": 1}

        # 4. 人工微调保存偏好画像
        put_resp = client.put(
            "/api/preferences",
            headers=headers,
            json={
                "summary_md": "偏好直接省钱防损插件；排斥通用 AI 写作套壳。",
                "preferred_patterns": ["直接省钱防损"],
                "rejected_patterns": ["通用 AI 写作套壳"],
                "suggested_blacklist": ["通用AI写作助手"],
            },
        )
        assert put_resp.status_code == 200

        # 5. GET /api/sources 返回质量指标（收藏率 / 误报率）
        repo.sync_sources_config([])
        pref_get = client.get("/api/preferences", headers=headers)
        assert pref_get.status_code == 200
        assert len(pref_get.json()["starred_samples"]) == 1
        assert len(pref_get.json()["dismissed_samples"]) == 1


def test_dynamic_vector_few_shot_and_preference_injected_into_triage_and_scorer() -> None:
    repo = InMemoryRepository()
    now_iso = datetime.now(timezone.utc).isoformat()

    pos = repo.create_opportunity(
        {
            "title": "Shopify Klaviyo 异常费用警报器",
            "category": "浏览器/电商插件",
            "total_score": 89,
            "scores": {"willingness_to_pay": 27, "mvp_feasibility": 22, "competition_gap": 18, "acquisition_clarity": 14, "retention_compounding": 8},
            "target_audience": "Shopify 店主",
            "pain_point_summary": "账单保护",
            "monetization_model": "$19/mo",
            "mvp_action": "Webhook",
            "acquisition_channel": "App Store",
            "risks_and_traps": "无",
            "source_platforms": ["shopify_app_store"],
            "embedding": [0.98, 0.10, 0.0],
            "first_seen_at": now_iso,
            "last_seen_at": now_iso,
        }
    )
    repo.update_opportunity_details(
        pos["id"],
        user_feedback="starred",
        feedback_tags=["付费痛点极强"],
        user_notes="直击账单流失",
    )

    neg = repo.create_opportunity(
        {
            "title": "通用 Klaviyo 邮件模板美化包",
            "category": "浏览器/电商插件",
            "total_score": 80,
            "scores": {"willingness_to_pay": 20, "mvp_feasibility": 20, "competition_gap": 15, "acquisition_clarity": 15, "retention_compounding": 10},
            "target_audience": "设计师",
            "pain_point_summary": "一次性资料包",
            "monetization_model": "$9",
            "mvp_action": "PDF",
            "acquisition_channel": "Gumroad",
            "risks_and_traps": "无壁垒",
            "source_platforms": ["reddit"],
            "embedding": [0.95, 0.15, 0.0],
            "first_seen_at": now_iso,
            "last_seen_at": now_iso,
        }
    )
    repo.update_opportunity_details(
        neg["id"],
        user_feedback="dismissed",
        feedback_tags=["伪需求/难收钱"],
        user_notes="一次性资料包无复购",
    )

    repo.upsert_preference_profile(
        {
            "summary_md": "偏好直接保护商家费用的轻插件，排斥一次性素材包。",
            "preferred_patterns": ["费用保护"],
            "rejected_patterns": ["一次性素材"],
            "suggested_blacklist": [],
        }
    )

    sig = repo.insert_raw_signals(
        [
            {
                "source_platform": "reddit",
                "source_name": "reddit_pain_points",
                "url": "https://reddit.com/r/shopify/comments/abc123",
                "title": "Klaviyo profile spike warning?",
                "raw_content": "Bots blew up our Klaviyo bill by $400 overnight",
            }
        ]
    )[0]

    llm = CapturePromptLLM()
    settings = Settings()

    triaged, _, _ = asyncio.run(run_triage([sig], repo, llm, settings))
    assert len(triaged) == 1
    assert "偏好直接保护商家费用的轻插件" in llm.triage_prompts[0]

    cand = DedupCandidate(
        triaged=triaged[0],
        embedding=[0.99, 0.08, 0.0],
    )
    created, err = asyncio.run(run_deep_scoring([cand], repo, llm, settings))
    assert err == 0
    assert len(created) == 1
    scorer_sys = llm.scorer_prompts[0]
    assert "偏好直接保护商家费用的轻插件" in scorer_sys
    assert "语义最相似的历史决策参考" in scorer_sys
    assert "Shopify Klaviyo 异常费用警报器" in scorer_sys
    assert "直击账单流失" in scorer_sys
    assert "通用 Klaviyo 邮件模板美化包" in scorer_sys
    assert "一次性资料包无复购" in scorer_sys


def test_telegram_bot_quick_reason_callback_flow() -> None:
    repo = InMemoryRepository()
    opp = repo.create_opportunity(
        {
            "title": "Chrome 表格自动抓数插件",
            "category": "浏览器/电商插件",
            "total_score": 82,
            "scores": {"willingness_to_pay": 22, "mvp_feasibility": 22, "competition_gap": 16, "acquisition_clarity": 14, "retention_compounding": 8},
            "target_audience": "跨境运营",
            "pain_point_summary": "每天手工复制报价单",
            "monetization_model": "$15/月",
            "mvp_action": "MV3 插件",
            "acquisition_channel": "Chrome Store",
            "risks_and_traps": "DOM 变动",
        }
    )
    bot = TelegramFeedbackBot(
        Settings(telegram_bot_token="bot-tok", telegram_chat_id="10001"),
        repo,
    )
    telegram_calls: list[tuple[str, dict[str, Any]]] = []

    async def _fake_tg(method: str, payload: dict[str, Any]) -> dict[str, Any]:
        telegram_calls.append((method, payload))
        return {"ok": True}

    bot._call_telegram = _fake_tg  # type: ignore[method-assign]

    # 1. 点击 ⭐ 收藏 -> 刷新卡片带 3 个快捷理由按钮行
    asyncio.run(
        bot.handle_callback_query(
            {
                "id": "cb-1",
                "data": f"fb:star:{opp['id']}",
                "message": {"message_id": 88, "chat": {"id": 10001}},
            }
        )
    )
    edit_call = next(p for m, p in telegram_calls if m == "editMessageText")
    keyboard_rows = edit_call["reply_markup"]["inline_keyboard"]
    assert len(keyboard_rows) == 3
    assert keyboard_rows[2][0]["callback_data"] == f"rs:s0:{opp['id']}"

    # 2. 点击快捷理由 rs:s0 -> 写入 feedback_tags 并收起理由行
    telegram_calls.clear()
    asyncio.run(
        bot.handle_callback_query(
            {
                "id": "cb-2",
                "data": f"rs:s0:{opp['id']}",
                "message": {"message_id": 88, "chat": {"id": 10001}},
            }
        )
    )
    latest = repo.get_opportunity_by_id(opp["id"])
    assert latest is not None
    assert latest["user_feedback"] == "starred"
    assert latest["feedback_tags"] == ["搜索词清晰好拿量"]
    edit_call_after = next(p for m, p in telegram_calls if m == "editMessageText")
    assert len(edit_call_after["reply_markup"]["inline_keyboard"]) == 2
