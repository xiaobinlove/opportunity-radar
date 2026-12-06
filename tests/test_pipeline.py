from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from collectors.reddit_collector import RedditCollector
from config.settings import GlobalSourceConfig, Settings, SourceConfig, load_sources_config
from db.repository import InMemoryRepository, compute_url_hash, normalize_url
from pipeline.dedup import run_semantic_dedup
from pipeline.llm_client import (
    LLMClient,
    extract_json_object,
    local_hash_embedding,
    normalize_openai_base_url,
)
from pipeline.notifier import (
    build_feishu_card,
    build_telegram_message,
    is_cross_platform_resonance,
    render_markdown_digest,
)
from pipeline.scorer import OpportunityCard, run_deep_scoring
from pipeline.triage import run_triage


class FakeLLMClient:
    """离线测试用 Mock LLMClient，模拟两段式打分与向量化。"""

    async def chat_json(
        self,
        model: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        if "商业信号初筛员" in system_prompt:
            if "noise" in user_prompt.lower():
                return {
                    "pass": False,
                    "signal_type": "噪音",
                    "reject_reason": "纯大厂新闻无个人落地空间",
                    "core_evidence": None,
                }
            return {
                "pass": True,
                "signal_type": "付费痛点",
                "reject_reason": None,
                "core_evidence": "Shopify 商家抱怨竞品插件月费 $99 太贵，求轻量替代品",
            }

        # 阶段 2：故意返回一个算错的 total_score（999），验证 Pydantic 是否自动重算覆盖
        return {
            "title": "Shopify 轻量发票自动生成插件",
            "category": "付费痛点-微工具/SaaS",
            "total_score": 999,
            "scores": {
                "willingness_to_pay": 26,
                "ai_leverage": 20,
                "validation_speed": 17,
                "competition_gap": 11,
                "acquisition_clarity": 8,
            },
            "target_audience": "月销 $5k–$50k 的中小 Shopify 独立站卖家",
            "pain_point_summary": "现有发票插件月费高达 $99 且功能臃肿，卖家只需自动生成多语言 PDF 发票。",
            "monetization_model": "月订阅 $9–$19 美元或一次性买断模板 $29",
            "mvp_action": "1. 在 r/shopify 发帖征集 10 个痛点字段；2. 用轻量脚本+落地页预售；3. 手动/半自动交付首批付费单。",
            "acquisition_channel": "Reddit r/shopify、Shopify 社区与插件差评区",
            "risks_and_traps": "需兼容欧洲 VAT 税率规则，避免后期客服成本过高",
            "tags": ["Shopify", "微SaaS", "平替"],
        }

    async def embed(self, text: str) -> list[float]:
        # 返回固定单位向量，方便验证第 2 条相似信号命中语义去重
        return [1.0, 0.0, 0.0, 0.0]


def test_url_normalization_and_hash_dedup() -> None:
    url1 = "https://www.Reddit.com/r/shopify/comments/abc123/post/?utm_source=twitter&ref=home#top"
    url2 = "https://www.reddit.com/r/shopify/comments/abc123/post"
    assert normalize_url(url1) == normalize_url(url2)
    assert compute_url_hash(url1) == compute_url_hash(url2)


def test_extract_json_object_from_fenced_markdown() -> None:
    raw = '模型输出如下：\n```json\n{"pass": true, "signal_type": "付费痛点"}\n```'
    parsed = extract_json_object(raw)
    assert parsed["pass"] is True
    assert parsed["signal_type"] == "付费痛点"


def test_cli_proxy_url_routing_and_local_embedding() -> None:
    assert normalize_openai_base_url("https://cpa.883168.xyz") == "https://cpa.883168.xyz/v1"
    assert normalize_openai_base_url("https://cpa.883168.xyz/v1/") == "https://cpa.883168.xyz/v1"

    proxy_settings = Settings(
        llm_provider="auto",
        openai_base_url="https://cpa.883168.xyz",
        openai_api_key="sk-test",
        gemini_api_key="",
    )
    client = LLMClient(proxy_settings)
    assert client._resolve_chat_backend("gemini-2.5-flash") == "openai_compatible"

    # DeepSeek 聊天 + Gemini 向量混搭
    deepseek_hybrid_settings = Settings(
        llm_provider="deepseek",
        deepseek_api_key="sk-ds-test",
        gemini_api_key="gm-test",
        embedding_model="gemini-embedding-001",
    )
    ds_client = LLMClient(deepseek_hybrid_settings)
    assert ds_client._resolve_chat_backend("deepseek-chat") == "deepseek"
    assert ds_client._resolve_chat_backend("deepseek-reasoner") == "deepseek"
    assert ds_client._resolve_embedding_backend("gemini-embedding-001") == "gemini"

    # 纯 DeepSeek 无 Gemini/OpenAI Key 时，Embedding 自动降级为 local
    deepseek_only_settings = Settings(
        llm_provider="auto",
        deepseek_api_key="sk-ds-test",
        openai_api_key="",
        gemini_api_key="",
        embedding_model="text-embedding-3-small",
    )
    ds_only = LLMClient(deepseek_only_settings)
    assert ds_only._resolve_chat_backend("deepseek-chat") == "deepseek"
    assert ds_only._resolve_embedding_backend("text-embedding-3-small") == "local"

    v1 = local_hash_embedding("Shopify invoice app too expensive", dimensions=64)
    v2 = local_hash_embedding("Shopify invoice app too expensive!", dimensions=64)
    v3 = local_hash_embedding("完全无关的旅游攻略内容", dimensions=64)
    assert len(v1) == 64
    sim_same = sum(a * b for a, b in zip(v1, v2))
    sim_diff = sum(a * b for a, b in zip(v1, v3))
    assert sim_same > 0.85
    assert sim_same > sim_diff


def test_opportunity_card_recalculates_total_score() -> None:
    card = OpportunityCard.model_validate(
        {
            "title": "测试机会",
            "category": "AI服务/工作流交付",
            "total_score": 100,  # 故意错填
            "scores": {
                "willingness_to_pay": 25,
                "ai_leverage": 22,
                "validation_speed": 16,
                "competition_gap": 10,
                "acquisition_clarity": 8,
            },
            "target_audience": "电商卖家",
            "pain_point_summary": "人工写商品详情页耗时。",
            "monetization_model": "按单收费 299 元",
            "mvp_action": "咸鱼上架接单",
            "acquisition_channel": "闲鱼与小红书",
            "risks_and_traps": "低价内卷",
            "tags": ["AI交付"],
        }
    )
    assert card.total_score == 81


def test_load_sources_config() -> None:
    cfg = load_sources_config()
    enabled = [s.name for s in cfg.sources if s.enabled]
    assert "reddit_pain_points" in enabled
    assert "github_trending_ai_tools" in enabled
    assert len(enabled) == 4


def test_reddit_arctic_shift_post_parsing() -> None:
    src = SourceConfig(
        name="reddit_pain_points",
        platform="reddit",
        collector="api_rss",
        params={"subreddits": ["shopify"], "query_keywords": ["too expensive", "looking for"]},
    )
    collector = RedditCollector(src, GlobalSourceConfig(), Settings())
    now = datetime.now(timezone.utc)
    cutoff = datetime.fromtimestamp(now.timestamp() - 86400, tz=timezone.utc)

    valid_post = {
        "id": "abc123",
        "title": "Looking for a cheaper Shopify invoice tool",
        "selftext": "Our current app is too expensive at $99/mo and we do half of it manually every week.",
        "author": "store_owner",
        "permalink": "/r/shopify/comments/abc123/looking_for_a_cheaper_tool/",
        "created_utc": now.timestamp(),
        "score": 1,
        "num_comments": 2,
    }
    signal = collector._parse_post_to_signal(
        post=valid_post,
        subreddit="shopify",
        keywords=["too expensive", "looking for"],
        min_content_chars=50,
        cutoff=cutoff,
    )
    assert signal is not None
    assert str(signal.url) == "https://www.reddit.com/r/shopify/comments/abc123/looking_for_a_cheaper_tool/"
    assert signal.engagement_meta["provider"] == "arctic_shift"

    removed_post = {**valid_post, "selftext": "[removed]"}
    assert (
        collector._parse_post_to_signal(
            post=removed_post,
            subreddit="shopify",
            keywords=["looking for"],
            min_content_chars=50,
            cutoff=cutoff,
        )
        is None
    )


@pytest.mark.asyncio
async def test_full_funnel_triage_dedup_score_and_resonance() -> None:
    repo = InMemoryRepository()
    settings = Settings(
        similarity_threshold=0.88,
        min_push_score=75,
        max_deep_score_per_run=50,
    )
    fake_llm = FakeLLMClient()

    # 插入 3 条信号：1 条噪音 + 2 条跨平台相似机会
    inserted = repo.insert_raw_signals(
        [
            {
                "source_platform": "reddit",
                "source_name": "reddit_pain_points",
                "url": "https://reddit.com/r/shopify/1?utm_source=x",
                "title": "Need cheaper Shopify invoice app",
                "raw_content": "Paying $99/mo for invoice app is too expensive, looking for alternative",
            },
            {
                "source_platform": "reddit",
                "source_name": "reddit_pain_points",
                "url": "https://reddit.com/r/shopify/1",  # 重复 URL，应被硬去重拦掉
                "title": "Duplicate URL",
                "raw_content": "Duplicate",
            },
            {
                "source_platform": "reddit",
                "source_name": "reddit_pain_points",
                "url": "https://reddit.com/r/tech/2",
                "title": "Big tech noise news",
                "raw_content": "Pure noise funding announcement",
            },
        ]
    )
    assert len(inserted) == 2

    # 第一轮漏斗：1 条被淘汰，1 条新入库（82 分）
    pending = repo.get_pending_raw_signals()
    triaged, rejected, triage_err = await run_triage(pending, repo, fake_llm, settings)
    assert len(triaged) == 1
    assert rejected == 1
    assert triage_err == 0

    candidates, merged, dedup_err = await run_semantic_dedup(triaged, repo, fake_llm, settings)
    assert len(candidates) == 1
    assert merged == 0
    assert dedup_err == 0

    created, score_err = await run_deep_scoring(candidates, repo, fake_llm, settings)
    assert len(created) == 1
    assert score_err == 0
    assert created[0]["total_score"] == 82

    # 第二轮：来自不同平台（upwork）的 2 条相似信号，应归并到同一机会并触发跨平台共振
    repo.insert_raw_signals(
        [
            {
                "source_platform": "upwork",
                "source_name": "upwork_ai_arbitrage_jobs",
                "url": "https://upwork.com/jobs/101",
                "title": "Build lightweight Shopify invoice generator",
                "raw_content": "Budget $300 to replace expensive invoice app",
            },
            {
                "source_platform": "indiehackers",
                "source_name": "indiehackers_revenue_cases",
                "url": "https://indiehackers.com/post/202",
                "title": "How I made $3k/mo with a Shopify invoice tool",
                "raw_content": "Simple invoice tool for small Shopify stores",
            },
        ]
    )
    pending2 = repo.get_pending_raw_signals()
    triaged2, _, _ = await run_triage(pending2, repo, fake_llm, settings)
    candidates2, merged2, _ = await run_semantic_dedup(triaged2, repo, fake_llm, settings)
    assert len(candidates2) == 0
    assert merged2 == 2

    to_push = repo.get_opportunities_to_push(min_score=75, limit=5)
    assert len(to_push) == 1
    opp = to_push[0]
    assert opp["mention_count"] == 3
    assert is_cross_platform_resonance(opp) is True

    # 验证飞书卡片、Telegram HTML、Markdown 日报均能正常渲染并带共振标记
    feishu_card = build_feishu_card(to_push, {"collected": 3, "scored": 1})
    assert feishu_card["msg_type"] == "interactive"
    assert "跨平台共振" in str(feishu_card)

    tg_msg = build_telegram_message(to_push, {"collected": 3, "scored": 1})
    assert "跨平台共振" in tg_msg

    md = render_markdown_digest(to_push, {"collected": 3, "scored": 1})
    assert "跨平台共振" in md
