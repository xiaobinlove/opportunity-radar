from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from fastapi.testclient import TestClient

from agents.publisher import ContentPublisher, cluster_opportunities_by_embedding
from api.app import create_app
from config.settings import Settings
from db.repository import InMemoryRepository


class FakePublisherLLM:
    def __init__(self, should_fail: bool = False) -> None:
        self.should_fail = should_fail
        self.calls: int = 0

    async def chat_json(
        self,
        model: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        self.calls += 1
        if self.should_fail:
            raise RuntimeError("Simulated LLM error")
        return {
            "title": "第 50 周微工具与 Shopify 插件商业风向周报",
            "subtitle": "账单保护与轻量自动化正在成为高客单独立 SaaS 的最佳切入点",
            "clusters": [
                {
                    "cluster_index": 1,
                    "theme": "Shopify 计费防护与监控",
                    "summary": "商家对被动翻倍账单与僵尸账号消耗极为敏感，愿意为防损微插件直接付费。",
                },
                {
                    "cluster_index": 2,
                    "theme": "Chrome 工作流提效插件",
                    "summary": "高频重复的数据导出与跨站同步场景仍缺少一键轻工具。",
                },
            ],
            "drafts": {
                "telegram_html": "<b>第 50 周机会雷达精选</b>\n<i>聚焦 Shopify 账单防损与 Chrome 轻量插件</i>",
                "xiaohongshu_md": "# 独立开发周刊｜本周高潜微工具方向\n- Shopify 计费防损",
                "wechat_md": "# 本周商机风向深度拆解\n## 一、Shopify 账单防护",
                "newsletter_md": "# Weekly Intelligence\n## 趋势一：防损类插件高转化",
            },
        }


class FakeChannelNotifier:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.posts: list[dict[str, Any]] = []

    async def send_telegram_channel_post(self, html_text: str) -> dict[str, Any]:
        if not self.settings.has_telegram_channel:
            raise ValueError("未配置 TELEGRAM_BOT_TOKEN 或 TELEGRAM_CHANNEL_ID")
        self.posts.append(
            {
                "channel_id": self.settings.telegram_channel_id,
                "html_text": html_text,
            }
        )
        return {
            "ok": True,
            "message_id": "tg_chan_9527",
            "channel_id": self.settings.telegram_channel_id,
        }


def _seed_opportunities(repo: InMemoryRepository) -> list[str]:
    now_iso = datetime.now(timezone.utc).isoformat()
    samples = [
        {
            "title": "Klaviyo Active Profile 异常激增账单预警器",
            "category": "电商插件",
            "total_score": 89,
            "scores": {"pain": 24, "demand": 23, "feasibility": 22, "monetization": 20},
            "target_audience": "Shopify DTC 品牌独立站运营",
            "pain_point_summary": "垃圾注册导致 Klaviyo 月费暴涨且无法提前 48 小时截断。",
            "monetization_model": "$19/月 账单保护订阅",
            "mvp_action": "Shopify App Webhook + 每日 Profile 增量告警",
            "acquisition_channel": "Shopify App Store / Reddit r/shopify",
            "risks_and_traps": "需注意 Klaviyo API 限流",
            "tags": ["shopify", "klaviyo"],
            "core_evidence": "商家吐槽一夜多付 $300",
            "evidence_urls": [{"platform": "reddit", "url": "https://private.example.com/1"}],
            "source_platforms": ["reddit", "shopify_reviews"],
            "mention_count": 3,
            "embedding": [1.0, 0.0, 0.0],
            "user_feedback": "starred",
            "user_notes": "PRIVATE_NOTE_DO_NOT_LEAK_1",
            "is_public": True,
            "first_seen_at": now_iso,
            "last_seen_at": now_iso,
        },
        {
            "title": "Shopify Checkout 折扣码滥用自动拦截助手",
            "category": "电商插件",
            "total_score": 84,
            "scores": {"pain": 22, "demand": 21, "feasibility": 21, "monetization": 20},
            "target_audience": "中小型跨境独立站卖家",
            "pain_point_summary": "联盟泄露折扣码被爬虫批量套利造成毛利损失。",
            "monetization_model": "$29/月 防薅羊毛版本",
            "mvp_action": "Shopify Function 校验单日单 IP 兑换上限",
            "acquisition_channel": "Shopify 社区与冷启动案例",
            "risks_and_traps": "需要兼容 Shopify Plus 与普通版",
            "tags": ["shopify", "fraud"],
            "core_evidence": "差评呼吁内置频控",
            "evidence_urls": [{"platform": "shopify", "url": "https://private.example.com/2"}],
            "source_platforms": ["shopify_reviews"],
            "mention_count": 2,
            "embedding": [0.97, 0.12, 0.0],
            "user_feedback": "unreviewed",
            "user_notes": "PRIVATE_NOTE_DO_NOT_LEAK_2",
            "is_public": False,
            "first_seen_at": now_iso,
            "last_seen_at": now_iso,
        },
        {
            "title": "Notion 表格一键同步至本地 SQLite Chrome 插件",
            "category": "浏览器插件",
            "total_score": 81,
            "scores": {"pain": 20, "demand": 20, "feasibility": 22, "monetization": 19},
            "target_audience": "自由职业者与轻量数据分析师",
            "pain_point_summary": "Notion API 导全表缓慢，线下需要秒级本地备份。",
            "monetization_model": "$12 买断 + $9/月增量备份",
            "mvp_action": "Chrome MV3 + DuckDB-Wasm 本地导出",
            "acquisition_channel": "Chrome Web Store / Product Hunt",
            "risks_and_traps": "注意大数据库内存占用",
            "tags": ["chrome", "notion"],
            "core_evidence": "Chrome 评论区高赞需求",
            "evidence_urls": [{"platform": "chrome", "url": "https://private.example.com/3"}],
            "source_platforms": ["chrome_reviews"],
            "mention_count": 2,
            "embedding": [0.0, 1.0, 0.0],
            "user_feedback": "unreviewed",
            "user_notes": "PRIVATE_NOTE_DO_NOT_LEAK_3",
            "is_public": True,
            "first_seen_at": now_iso,
            "last_seen_at": now_iso,
        },
    ]

    ids: list[str] = []
    for item in samples:
        is_pub = bool(item.pop("is_public", False))
        fb = str(item.get("user_feedback") or "unreviewed")
        notes = str(item.get("user_notes") or "")
        opp = repo.create_opportunity(item)
        repo.update_opportunity_details(
            opp["id"],
            user_feedback=fb,
            user_notes=notes,
            is_public=is_pub,
        )
        ids.append(opp["id"])
    return ids


def test_cluster_opportunities_groups_similar_embeddings() -> None:
    repo = InMemoryRepository()
    _seed_opportunities(repo)
    recent = repo.list_recent_opportunities_with_embeddings(days=7, limit=20)
    clusters = cluster_opportunities_by_embedding(recent, similarity_threshold=0.8, max_clusters=3)

    assert len(clusters) == 2
    assert len(clusters[0]["opportunity_ids"]) == 2
    assert len(clusters[1]["opportunity_ids"]) == 1
    assert clusters[0]["avg_score"] >= clusters[1]["avg_score"]


def test_publisher_generate_digest_defaults_private_and_no_auto_push() -> None:
    repo = InMemoryRepository()
    _seed_opportunities(repo)
    settings = Settings(
        openai_api_key="test-key",
        telegram_bot_token="bot-token",
        telegram_chat_id="private-chat-id",
        telegram_channel_id="public-channel-id",
    )
    notifier = FakeChannelNotifier(settings)
    llm = FakePublisherLLM()
    publisher = ContentPublisher(settings, repo, llm_client=llm, notifier=notifier)

    edition = asyncio.run(publisher.generate_digest(days=7, topic="Shopify 与插件"))

    assert llm.calls == 1
    assert edition["is_public"] is False
    assert edition["published_telegram_at"] is None
    assert len(edition["clusters_json"]) == 2
    assert "telegram_html" in edition["drafts_json"]
    assert "xiaohongshu_md" in edition["drafts_json"]
    assert "wechat_md" in edition["drafts_json"]
    assert "newsletter_md" in edition["drafts_json"]
    assert notifier.posts == []


def test_studio_endpoints_and_public_digest_sanitization() -> None:
    repo = InMemoryRepository()
    opp_ids = _seed_opportunities(repo)
    settings = Settings(
        api_token="secret-admin-token",
        telegram_bot_token="bot-token",
        telegram_chat_id="private-chat-id",
        telegram_channel_id="@paid_radar_channel",
    )
    notifier = FakeChannelNotifier(settings)
    llm = FakePublisherLLM(should_fail=True)  # 同时验证 LLM 失败时模板降级依然稳定可用

    def _factory(cfg: Settings, r: InMemoryRepository) -> ContentPublisher:
        return ContentPublisher(cfg, r, llm_client=llm, notifier=notifier)

    app = create_app(
        settings=settings,
        repository=repo,
        enable_scheduler=False,
        publisher_factory=_factory,
    )
    headers = {"Authorization": "Bearer secret-admin-token"}

    with TestClient(app) as client:
        # 1. Studio 接口必须校验 Token
        unauth = client.get("/api/digests")
        assert unauth.status_code == 401

        # 2. 生成周报草稿（默认 is_public=False）
        gen_resp = client.post(
            "/api/digests/generate",
            headers=headers,
            json={"days": 7, "topic": "本周精选微工具"},
        )
        assert gen_resp.status_code == 201
        edition = gen_resp.json()
        edition_id = edition["id"]
        assert edition["is_public"] is False
        assert len(edition["clusters_json"]) == 2

        # 3. 公开接口在未设为公开前不能看到该草稿，但可看到已公开且严格脱敏的机会卡片
        pub_before = client.get("/api/public/digest")
        assert pub_before.status_code == 200
        pub_data = pub_before.json()
        assert pub_data["active_edition"] is None
        assert pub_data["editions"] == []
        assert pub_data["total_opportunities"] == 2
        for pub_opp in pub_data["opportunities"]:
            assert pub_opp["is_public"] is True
            assert "user_notes" not in pub_opp
            assert "embedding" not in pub_opp
            assert "evidence_urls" not in pub_opp
            assert "user_feedback" not in pub_opp
            assert pub_opp["id"] in {opp_ids[0], opp_ids[2]}

        # 尝试直接通过 edition_id 读取未公开周报应返回 404
        hidden_resp = client.get(f"/api/public/digest?edition_id={edition_id}")
        assert hidden_resp.status_code == 404

        # 4. 人工编辑草稿并勾选公开展示
        patch_resp = client.patch(
            f"/api/digests/{edition_id}",
            headers=headers,
            json={
                "title": "人工定稿：本周微工具精选刊",
                "is_public": True,
                "drafts_json": {
                    **edition["drafts_json"],
                    "telegram_html": "<b>人工终审版</b> 推送到频道",
                },
            },
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["is_public"] is True

        # 5. 人工确认后推送到对外 Telegram 频道（必须发到 telegram_channel_id）
        pub_tg_resp = client.post(
            f"/api/digests/{edition_id}/publish/telegram",
            headers=headers,
            json={},
        )
        assert pub_tg_resp.status_code == 200
        tg_payload = pub_tg_resp.json()
        assert tg_payload["delivery"]["channel_id"] == "@paid_radar_channel"
        assert tg_payload["delivery"]["message_id"] == "tg_chan_9527"
        assert tg_payload["edition"]["published_telegram_at"] is not None
        assert notifier.posts[0]["channel_id"] == "@paid_radar_channel"
        assert notifier.posts[0]["html_text"] == "<b>人工终审版</b> 推送到频道"

        # 6. 公开展示接口现在返回定稿周报，但不泄露 telegram_message_id / estimated_cost_usd
        pub_after = client.get("/api/public/digest")
        assert pub_after.status_code == 200
        after_data = pub_after.json()
        assert after_data["active_edition"]["title"] == "人工定稿：本周微工具精选刊"
        assert "telegram_message_id" not in after_data["active_edition"]
        assert "estimated_cost_usd" not in after_data["active_edition"]
        assert list(after_data["active_edition"]["drafts_json"].keys()) == ["newsletter_md"]
