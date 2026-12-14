from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from bot.telegram_bot import TelegramFeedbackBot
from collectors.apify_collector import ApifyCollector
from collectors.reddit_collector import GitHubTrendingCollector, RedditCollector
from collectors.web_collector import WebCollector
from config.settings import GlobalSourceConfig, Settings, SourceConfig, load_sources_config
from db.repository import (
    InMemoryRepository,
    PostgresRepository,
    compute_url_hash,
    create_repository,
    format_pgvector,
    normalize_url,
)
from main import compute_source_triage_stats
from pipeline.dedup import run_semantic_dedup
from pipeline.llm_client import (
    LLMClient,
    extract_json_object,
    local_hash_embedding,
    normalize_openai_base_url,
)
from pipeline.notifier import (
    build_feishu_card,
    build_telegram_inline_keyboard,
    build_telegram_message,
    build_telegram_opportunity_card,
    build_telegram_summary_message,
    is_cross_platform_resonance,
    render_markdown_digest,
)
from pipeline.scorer import OpportunityCard, run_deep_scoring
from pipeline.triage import TriagedSignal, TriageResult, run_triage


class FakeLLMClient:
    """离线测试用 Mock LLMClient，模拟两段式打分与向量化。"""

    def __init__(self) -> None:
        self.scorer_system_prompts: list[str] = []
        self.scorer_calls: int = 0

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

        self.scorer_calls += 1
        self.scorer_system_prompts.append(system_prompt)
        # 阶段 2：故意返回一个算错的 total_score（999），验证 Pydantic 是否自动重算覆盖
        return {
            "title": "Shopify 轻量发票自动生成插件",
            "category": "浏览器/电商插件",
            "total_score": 999,
            "scores": {
                "willingness_to_pay": 26,
                "mvp_feasibility": 20,
                "competition_gap": 17,
                "acquisition_clarity": 11,
                "retention_compounding": 8,
            },
            "target_audience": "月销 $5k–$50k 的中小 Shopify 独立站卖家",
            "pain_point_summary": "现有发票插件月费高达 $99 且功能臃肿，卖家只需自动生成多语言 PDF 发票。",
            "monetization_model": "月订阅 $9–$19 美元或一次性买断 $29",
            "mvp_action": "1. 在 r/shopify 发帖征集 10 个痛点字段；2. 用轻量脚本+落地页预售；3. 上架 Shopify 轻量插件。",
            "acquisition_channel": "Reddit r/shopify、Shopify 应用商店关键词与插件差评区",
            "risks_and_traps": "需兼容欧洲 VAT 税率规则，避免后期客服成本过高",
            "tags": ["Shopify", "微SaaS", "平替"],
        }

    async def embed(self, text: str) -> list[float]:
        # 返回固定单位向量，方便验证相似信号命中语义去重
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
            "title": "测试微工具机会",
            "category": "微工具/垂直SaaS",
            "total_score": 100,  # 故意错填
            "scores": {
                "willingness_to_pay": 25,
                "mvp_feasibility": 22,
                "competition_gap": 16,
                "acquisition_clarity": 10,
                "retention_compounding": 8,
            },
            "target_audience": "独立站卖家",
            "pain_point_summary": "多语言发票导出依赖重型昂贵插件。",
            "monetization_model": "月订阅 $12",
            "mvp_action": "Chrome/Shopify 轻量插件 MVP",
            "acquisition_channel": "Shopify App Store 与 r/shopify",
            "risks_and_traps": "需兼容税率规则",
            "tags": ["SaaS", "平替"],
        }
    )
    assert card.total_score == 81


def test_load_sources_config() -> None:
    cfg = load_sources_config()
    enabled = {s.name for s in cfg.sources if s.enabled}
    assert enabled == {
        "trustmrr_verified_tools",
        "microns_profitable_microsaas",
        "flippa_verified_sites",
        "reddit_income_cases",
        "hackernews_revenue_threads",
        "x_buildinpublic_revenue",
        "appstore_grossing_tools",
        "crux_monthly_breakouts",
        "uneed_daily_tools",
        "microlaunch_indie_tools",
        "producthunt_daily_launches",
        "hackernews_pain_points",
        "chrome_web_store_low_ratings",
        "github_breakout_tools",
        "github_trending_ai_tools",
        "reddit_pain_points",
        "stackexchange_software_recs",
    }
    roles = {s.name: s.role for s in cfg.sources}
    assert roles["producthunt_daily_launches"] == "demand"
    assert roles["trustmrr_verified_tools"] == "demand"
    assert roles["stackexchange_software_recs"] == "demand"
    assert roles["crux_monthly_breakouts"] == "validation"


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

    # 插入 3 条信号：2 条重复 URL（保留 1 条）+ 1 条噪音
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

    candidates, db_merged, batch_merged, dedup_err = await run_semantic_dedup(
        triaged, repo, fake_llm, settings
    )
    assert len(candidates) == 1
    assert db_merged == 0
    assert batch_merged == 0
    assert dedup_err == 0

    created, score_err = await run_deep_scoring(candidates, repo, fake_llm, settings)
    assert len(created) == 1
    assert score_err == 0
    assert created[0]["total_score"] == 82

    # 第二轮：来自不同平台（upwork & indiehackers）的 2 条相似信号，应归并到同一旧机会并触发跨平台共振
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
    candidates2, db_merged2, batch_merged2, _ = await run_semantic_dedup(
        triaged2, repo, fake_llm, settings
    )
    assert len(candidates2) == 0
    assert db_merged2 == 2
    assert batch_merged2 == 0

    to_push = repo.get_opportunities_to_push(min_score=75, limit=5)
    assert len(to_push) == 1
    opp = to_push[0]
    assert opp["mention_count"] == 3
    assert is_cross_platform_resonance(opp) is True

    # 验证飞书卡片、Telegram HTML、Markdown 日报均能正常渲染并带共振标记与新 5 维指标
    feishu_card = build_feishu_card(to_push, {"collected": 3, "scored": 1})
    assert feishu_card["msg_type"] == "interactive"
    assert "跨平台共振" in str(feishu_card)
    assert "MVP可行性" in str(feishu_card)

    tg_msg = build_telegram_message(to_push, {"collected": 3, "scored": 1})
    assert "跨平台共振" in tg_msg
    assert "MVP可行性" in tg_msg

    md = render_markdown_digest(to_push, {"collected": 3, "scored": 1, "batch_merged": 1})
    assert "跨平台共振" in md
    assert "同批合并 1 条" in md


@pytest.mark.asyncio
async def test_same_batch_semantic_dedup_merges_before_scoring() -> None:
    repo = InMemoryRepository()
    settings = Settings(similarity_threshold=0.88, min_push_score=75)
    fake_llm = FakeLLMClient()

    inserted = repo.insert_raw_signals(
        [
            {
                "source_platform": "reddit",
                "source_name": "reddit_pain_points",
                "url": "https://reddit.com/r/shopify/batch-1",
                "title": "Need cheaper Shopify invoice plugin",
                "raw_content": "Shopify invoice plugin is too expensive",
            },
            {
                "source_platform": "shopify_app_store",
                "source_name": "shopify_app_low_ratings",
                "url": "https://apps.shopify.com/some-invoice-app/reviews/999",
                "title": "1-star review: invoice app overpriced",
                "raw_content": "Charging $99/mo just for PDF invoices is crazy",
            },
        ]
    )
    assert len(inserted) == 2

    pending = repo.get_pending_raw_signals()
    triaged, _, _ = await run_triage(pending, repo, fake_llm, settings)
    assert len(triaged) == 2

    candidates, db_merged, batch_merged, dedup_err = await run_semantic_dedup(
        triaged, repo, fake_llm, settings
    )
    assert dedup_err == 0
    assert db_merged == 0
    assert batch_merged == 1
    assert len(candidates) == 1
    assert len(candidates[0].merged_signals) == 1

    created, score_err = await run_deep_scoring(candidates, repo, fake_llm, settings)
    assert score_err == 0
    assert fake_llm.scorer_calls == 1
    assert len(created) == 1

    opp = created[0]
    assert opp["mention_count"] == 2
    assert len(opp["evidence_urls"]) == 2
    assert set(opp["source_platforms"]) == {"reddit", "shopify_app_store"}

    statuses = {sig["status"] for sig in repo.raw_signals.values()}
    assert statuses == {"scored", "merged"}


@pytest.mark.asyncio
async def test_negative_samples_injected_into_scorer_prompt() -> None:
    repo = InMemoryRepository()
    settings = Settings(
        similarity_threshold=0.88,
        min_push_score=75,
        negative_sample_days=30,
        negative_sample_limit=5,
    )
    fake_llm = FakeLLMClient()

    # 预先写入 1 条人工毙掉的历史高分机会
    repo.create_opportunity(
        {
            "title": "泛 AI 提示词合集 PDF 售卖",
            "category": "跨市场产品化",
            "total_score": 85,
            "scores": {
                "willingness_to_pay": 25,
                "mvp_feasibility": 24,
                "competition_gap": 15,
                "acquisition_clarity": 12,
                "retention_compounding": 9,
            },
            "target_audience": "自媒体新手",
            "pain_point_summary": "售卖一次性提示词合集包，无软件留存壁垒",
            "monetization_model": "单次 $9.9",
            "mvp_action": "做落地页",
            "acquisition_channel": "小红书",
            "risks_and_traps": "同质化严重",
            "core_evidence": "Prompt bundle",
            "user_feedback": "dismissed",
            "user_notes": "纯资料包没有产品复利，不要推",
        }
    )

    repo.insert_raw_signals(
        [
            {
                "source_platform": "reddit",
                "source_name": "reddit_pain_points",
                "url": "https://reddit.com/r/SaaS/999",
                "title": "Looking for lightweight Chrome extension for tab export",
                "raw_content": "Happy to pay $10/mo for a clean tool",
            }
        ]
    )
    pending = repo.get_pending_raw_signals()
    triaged, _, _ = await run_triage(pending, repo, fake_llm, settings)
    candidates, _, _, _ = await run_semantic_dedup(triaged, repo, fake_llm, settings)
    created, err = await run_deep_scoring(candidates, repo, fake_llm, settings)

    assert err == 0
    assert len(created) == 1
    assert len(fake_llm.scorer_system_prompts) == 1
    injected_prompt = fake_llm.scorer_system_prompts[0]
    assert "历史高分误判反例" in injected_prompt
    assert "泛 AI 提示词合集 PDF 售卖" in injected_prompt
    assert "纯资料包没有产品复利" in injected_prompt


def test_pipeline_run_tracking_and_repository_routing() -> None:
    assert format_pgvector([1.0, -0.5]) == "[1.0,-0.5]"

    repo = InMemoryRepository()
    run_row = repo.create_pipeline_run()
    assert run_row["status"] == "running"
    run_id = run_row["id"]

    repo.finish_pipeline_run(
        run_id=run_id,
        status="completed",
        source_stats={"reddit_pain_points": {"collected": 10, "inserted": 4, "error": None}},
        funnel_stats={"collected": 10, "scored": 1},
        estimated_cost_usd=0.05,
    )
    saved_run = repo.pipeline_runs[run_id]
    assert saved_run["status"] == "completed"
    assert saved_run["finished_at"] is not None
    assert saved_run["source_stats_json"]["reddit_pain_points"]["inserted"] == 4

    # 验证 create_repository 的 dry_run 与空配置兜底路由
    empty_settings = Settings(database_url="", supabase_url="", supabase_service_role_key="")
    assert isinstance(create_repository(empty_settings, dry_run=True), InMemoryRepository)
    assert isinstance(create_repository(empty_settings, dry_run=False), InMemoryRepository)

    pg_settings = Settings(database_url="postgresql://radar:pass@localhost:5432/opportunity_radar")
    assert pg_settings.has_postgres is True
    assert isinstance(create_repository(pg_settings, dry_run=True), InMemoryRepository)
    assert PostgresRepository is not None


@pytest.mark.asyncio
async def test_reddit_comment_tree_extraction_and_enrichment(monkeypatch: pytest.MonkeyPatch) -> None:
    tree_payload = {
        "data": [
            {
                "author": "AutoModerator",
                "score": 999,
                "body": "Please follow subreddit rules",
                "replies": [],
            },
            {
                "author": "merchant_1",
                "score": 12,
                "body": "We tried AppX and paid $79/mo but export is broken.",
                "replies": {
                    "data": {
                        "children": [
                            {
                                "data": {
                                    "author": "founder_2",
                                    "score": 45,
                                    "body": "Same here, I would pay $15/mo for a clean CSV + PDF plugin.",
                                    "replies": [],
                                }
                            },
                            {
                                "data": {
                                    "author": "deleted_user",
                                    "score": 100,
                                    "body": "[removed]",
                                    "replies": [],
                                }
                            },
                        ]
                    }
                },
            },
        ]
    }
    extracted = RedditCollector._extract_top_comments(tree_payload, limit=2)
    assert len(extracted) == 2
    assert extracted[0]["author"] == "founder_2"
    assert extracted[0]["score"] == 45
    assert extracted[1]["author"] == "merchant_1"

    src = SourceConfig(
        name="reddit_pain_points",
        platform="reddit",
        collector="api_rss",
        params={
            "subreddits": ["shopify"],
            "query_keywords": ["looking for"],
            "fetch_comments": True,
            "top_comments_limit": 2,
            "min_content_chars": 20,
        },
    )
    collector = RedditCollector(src, GlobalSourceConfig(), Settings())
    now_ts = datetime.now(timezone.utc).timestamp()

    async def fake_fetch_posts(client: Any, sub: str, after_ts: int, limit: int) -> list[dict[str, Any]]:
        return [
            {
                "id": "post777",
                "title": "Looking for simpler invoice plugin",
                "selftext": "Current Shopify invoice app costs $99/mo and is bloated.",
                "author": "seller_a",
                "permalink": "/r/shopify/comments/post777/looking_for_simpler_invoice_plugin/",
                "created_utc": now_ts,
                "score": 10,
                "num_comments": 5,
            }
        ]

    async def fake_fetch_comments(client: Any, post_id: str, limit: int = 10) -> list[dict[str, Any]]:
        assert post_id == "post777"
        return extracted

    monkeypatch.setattr(collector, "_fetch_subreddit_posts", fake_fetch_posts)
    monkeypatch.setattr(collector, "_fetch_post_comments", fake_fetch_comments)

    signals = await collector.collect()
    assert len(signals) == 1
    assert "--- Top Comments ---" in signals[0].raw_content
    assert "would pay $15/mo" in signals[0].raw_content
    assert signals[0].engagement_meta["comments_fetched"] == 2


@pytest.mark.asyncio
async def test_github_readme_cleaning_and_enrichment(monkeypatch: pytest.MonkeyPatch) -> None:
    raw_md = """
    <!-- banner -->
    [![Build](https://img.shields.io/badge/build-passing-green)](https://ci.example.com)
    <div><h1>AutoInvoice</h1></div>
    A lightweight self-hosted invoice generator for Shopify stores.
    """
    cleaned = GitHubTrendingCollector._clean_readme_text(raw_md, max_chars=200)
    assert "img.shields.io" not in cleaned
    assert "<div>" not in cleaned
    assert "AutoInvoice" in cleaned

    src = SourceConfig(
        name="github_trending_ai_tools",
        platform="github",
        collector="api_rss",
        params={
            "since": "daily",
            "languages": ["python"],
            "focus_topics": ["invoice", "ai"],
            "min_stars_today": 50,
            "fetch_readme": True,
            "readme_max_chars": 500,
        },
    )
    collector = GitHubTrendingCollector(src, GlobalSourceConfig(), Settings())
    fake_html = """
    <html><body>
      <article class="Box-row">
        <h2><a href="/acme/ai-invoice-bot">acme/ai-invoice-bot</a></h2>
        <p>AI invoice automation tool for small stores</p>
        <span itemprop="programmingLanguage">Python</span>
        <a href="/acme/ai-invoice-bot/stargazers">1,200</a>
        <span class="d-inline-block float-sm-right">150 stars today</span>
      </article>
    </body></html>
    """

    async def fake_trending(client: Any, lang: str, since: str) -> str:
        return fake_html

    async def fake_readme(client: Any, repo_name: str, max_chars: int = 2000) -> str:
        assert repo_name == "acme/ai-invoice-bot"
        return cleaned

    monkeypatch.setattr(collector, "_fetch_trending_html", fake_trending)
    monkeypatch.setattr(collector, "_fetch_repo_readme", fake_readme)

    signals = await collector.collect()
    assert len(signals) == 1
    assert "--- README Summary ---" in signals[0].raw_content
    assert "AutoInvoice" in signals[0].raw_content
    assert signals[0].engagement_meta["has_readme"] is True


@pytest.mark.asyncio
async def test_web_collector_skips_existing_urls_and_drills_down(monkeypatch: pytest.MonkeyPatch) -> None:
    existing_url = "https://www.indiehackers.com/post/old-case-1"
    new_url_1 = "https://www.indiehackers.com/post/new-case-2"
    new_url_2 = "https://www.indiehackers.com/post/new-case-3"
    existing_hash = compute_url_hash(existing_url)

    src = SourceConfig(
        name="indiehackers_revenue_cases",
        platform="indiehackers",
        collector="firecrawl",
        params={
            "target_pages": ["https://www.indiehackers.com/milestones"],
            "drill_down": True,
            "max_detail_pages": 1,
            "detail_url_keywords": ["/post/"],
        },
    )
    collector = WebCollector(
        src,
        GlobalSourceConfig(),
        Settings(firecrawl_api_key=""),
        existing_hash_lookup=lambda hashes: {h for h in hashes if h == existing_hash},
    )

    list_markdown = (
        f"- [Old verified SaaS post here]({existing_url}) $5k MRR\n"
        f"- [New Shopify plugin story]({new_url_1}) $8k MRR\n"
        f"- [Another Chrome extension post]({new_url_2}) $3k MRR\n"
        "- [Account Login Page](https://www.indiehackers.com/login)\n"
    )
    scraped_urls: list[str] = []

    async def fake_scrape_jina(client: Any, url: str) -> str:
        scraped_urls.append(url)
        if url == "https://www.indiehackers.com/milestones":
            return list_markdown
        if url == new_url_1:
            return "Full article detail: Built a $8k MRR Shopify app solving tax invoice pain."
        raise AssertionError(f"Unexpected detail scrape for {url}")

    monkeypatch.setattr(collector, "_scrape_with_jina", fake_scrape_jina)

    signals = await collector.collect()
    assert len(signals) == 2
    assert [str(s.url) for s in signals] == [new_url_1, new_url_2]
    assert scraped_urls == ["https://www.indiehackers.com/milestones", new_url_1]
    assert signals[0].engagement_meta["drilled_down"] is True
    assert "Full article detail" in signals[0].raw_content
    assert signals[1].engagement_meta["drilled_down"] is False


def test_apify_review_normalization_dedup_url_and_rating_guard() -> None:
    src = SourceConfig(
        name="shopify_app_low_ratings",
        platform="shopify_app_store",
        collector="apify",
        params={
            "apify_actor": "fabrikit/shopify-app-store-reviews-scraper",
            "hard_max_items": 20,
            "max_star_rating": 3,
            "min_review_chars": 40,
            "actor_input": {
                "appUrlsOrSlugs": ["klaviyo-email-marketing"],
                "maxReviewsPerApp": 500,
                "sortBy": "newest",
            },
        },
    )
    collector = ApifyCollector(src, GlobalSourceConfig(max_items_per_source=40), Settings())
    actor_input = collector._build_actor_input()
    assert actor_input["maxReviewsPerApp"] == 20
    assert "max_star_rating" not in actor_input

    good_review = {
        "appName": "Expensive App",
        "reviewId": "rev_101",
        "rating": 5,
        "title": "Love it",
        "body": "Great support and works smoothly for our store for over a year now.",
        "url": "https://apps.shopify.com/expensive-app",
    }
    assert collector._normalize_item(good_review) is None

    short_bad_review = {
        "appName": "Expensive App",
        "reviewId": "rev_102",
        "rating": 1,
        "title": "Bad",
        "body": "Too expensive",
        "url": "https://apps.shopify.com/expensive-app",
    }
    assert collector._normalize_item(short_bad_review) is None

    bad_review_1 = {
        "appName": "Expensive App",
        "reviewId": "rev_103",
        "rating": 1,
        "title": "Way too expensive after price hike",
        "body": "They doubled pricing to $99/mo and broke CSV invoice export completely.",
        "usingAppFor": "Over 1 year",
        "developerReply": {"body": "Please upgrade to Pro tier."},
        "url": "https://apps.shopify.com/expensive-app",
    }
    bad_review_2 = {**bad_review_1, "reviewId": "rev_104", "rating": 2}

    sig1 = collector._normalize_item(bad_review_1)
    sig2 = collector._normalize_item(bad_review_2)
    assert sig1 is not None and sig2 is not None
    assert "review_id=rev_103" in str(sig1.url)
    assert compute_url_hash(str(sig1.url)) != compute_url_hash(str(sig2.url))
    assert "[shopify_app_store 1★]" in sig1.title
    assert "Developer Reply" in sig1.raw_content
    assert sig1.engagement_meta["usingAppFor"] == "Over 1 year"


def test_source_triage_pass_rate_stats() -> None:
    pending = [
        {"id": "1", "source_name": "reddit_pain_points", "source_platform": "reddit"},
        {"id": "2", "source_name": "reddit_pain_points", "source_platform": "reddit"},
        {"id": "3", "source_name": "reddit_pain_points", "source_platform": "reddit"},
        {"id": "4", "source_name": "github_trending_ai_tools", "source_platform": "github"},
    ]
    triaged = [
        TriagedSignal(
            raw_signal=pending[0],
            triage=TriageResult(
                **{
                    "pass": True,
                    "signal_type": "付费痛点",
                    "reject_reason": None,
                    "core_evidence": "Willing to pay $20/mo",
                }
            ),
        )
    ]
    existing = {
        "reddit_pain_points": {"platform": "reddit", "collected": 10, "inserted": 3, "error": None}
    }
    merged = compute_source_triage_stats(pending, triaged, existing)
    assert merged["reddit_pain_points"]["triage_total"] == 3
    assert merged["reddit_pain_points"]["triage_passed"] == 1
    assert merged["reddit_pain_points"]["triage_rejected"] == 2
    assert merged["reddit_pain_points"]["pass_rate"] == 33.3
    assert merged["github_trending_ai_tools"]["pass_rate"] == 0.0


def test_apify_chrome_review_body_normalization() -> None:
    src = SourceConfig(
        name="chrome_web_store_low_ratings",
        platform="chrome_web_store",
        collector="apify",
        params={
            "apify_actor": "automation-lab/chrome-web-store-reviews-scraper",
            "hard_max_items": 30,
            "max_star_rating": 3,
            "min_review_chars": 40,
        },
    )
    collector = ApifyCollector(src, GlobalSourceConfig(max_items_per_source=40), Settings())
    sample = {
        "extensionId": "kbfnbcaeplbcioakkpcpgfkobkghlhen",
        "extensionName": "Grammarly",
        "extensionUrl": "https://chromewebstore.google.com/detail/grammarly/kbfnbcaeplbcioakkpcpgfkobkghlhen",
        "reviewId": "cws-rev-001",
        "reviewerName": "Alex Chen",
        "rating": 2,
        "reviewTitle": "Too expensive and slows down Google Docs",
        "reviewBody": "They paywalled basic tone suggestions and the popup blocks my cursor constantly.",
        "reviewDate": "2026-12-04T11:12:52.000Z",
        "helpfulCount": 14,
        "extensionVersion": "14.1200.0",
        "developerResponse": "Thanks for your feedback, please check our Pro plan.",
    }
    sig = collector._normalize_item(sample)
    assert sig is not None
    assert sig.author == "Alex Chen"
    assert "review_id=cws-rev-001" in str(sig.url)
    assert "[chrome_web_store 2★] Grammarly" in sig.title
    assert "Version: 14.1200.0" in sig.raw_content
    assert "Developer Reply: Thanks for your feedback" in sig.raw_content
    assert sig.engagement_meta["helpfulCount"] == 14


def test_telegram_independent_card_and_inline_keyboard() -> None:
    opp = {
        "id": "550e8400-e29b-41d4-a716-446655440000",
        "title": "Klaviyo 账单防护插件",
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
        "pain_point_summary": "bots 激增导致账单暴涨至 $900+",
        "monetization_model": "$19/月",
        "mvp_action": "API 监控 + 阈值预警",
        "acquisition_channel": "Shopify App Store",
        "risks_and_traps": "官方可能上线类似功能",
        "source_platforms": ["shopify_app_store", "reddit"],
        "mention_count": 3,
        "user_feedback": "starred",
        "workflow_stage": "researching",
        "evidence_urls": [{"platform": "shopify_app_store", "url": "https://apps.shopify.com/klaviyo"}],
    }
    summary = build_telegram_summary_message([opp], {"collected": 7, "scored": 1})
    assert "每日雷达简报" in summary
    assert "[88分]" in summary

    card = build_telegram_opportunity_card(opp, index=1)
    assert "跨平台共振" in card
    assert "已收藏" in card
    assert "待深挖" in card

    kb = build_telegram_inline_keyboard(opp)
    buttons = [btn for row in kb["inline_keyboard"] for btn in row]
    assert len(buttons) == 4
    for btn in buttons:
        assert len(btn["callback_data"].encode("utf-8")) <= 64
    assert buttons[0]["text"] == "⭐ 已收藏"
    assert buttons[2]["text"] == "🔍 一键深挖"


@pytest.mark.asyncio
async def test_telegram_bot_callback_and_blacklist_flow() -> None:
    repo = InMemoryRepository()
    opp = repo.create_opportunity(
        {
            "title": "Chrome 批量导出评论插件",
            "category": "浏览器/电商插件",
            "total_score": 84,
            "scores": {
                "willingness_to_pay": 26,
                "mvp_feasibility": 22,
                "competition_gap": 16,
                "acquisition_clarity": 12,
                "retention_compounding": 8,
            },
            "target_audience": "亚马逊卖家",
            "pain_point_summary": "现有导出插件经常失效且月费高",
            "monetization_model": "$15/月",
            "mvp_action": "Manifest V3 插件 MVP",
            "acquisition_channel": "Chrome Web Store",
            "risks_and_traps": "DOM 结构变化",
            "core_evidence": "Need reliable review exporter",
            "evidence_urls": [{"platform": "chrome_web_store", "url": "https://chromewebstore.google.com/detail/x"}],
            "source_platforms": ["chrome_web_store"],
        }
    )
    opp_id = opp["id"]
    calls: list[tuple[str, dict[str, Any]]] = []

    async def fake_api(method: str, payload: dict[str, Any]) -> dict[str, Any]:
        calls.append((method, payload))
        return {"ok": True, "result": {}}

    async def fake_dive_runner(target_opp_id: str) -> dict[str, Any]:
        repo.update_opportunity_deep_dive_status(target_opp_id, "done")
        return {"id": "rep-1", "opportunity_id": target_opp_id, "version": 1}

    settings = Settings(telegram_bot_token="bot-token", telegram_chat_id="123456")
    bot = TelegramFeedbackBot(
        settings=settings,
        repository=repo,
        api_caller=fake_api,
        deep_dive_runner=fake_dive_runner,
    )

    # 1. 未授权 chat_id 应被拦截
    await bot.process_update(
        {
            "callback_query": {
                "id": "cb-unauth",
                "data": f"fb:star:{opp_id}",
                "message": {"message_id": 1, "chat": {"id": 999999}},
            }
        }
    )
    assert repo.get_opportunity_by_id(opp_id)["user_feedback"] == "unreviewed"
    assert calls == []

    # 2. 点击收藏
    await bot.process_update(
        {
            "callback_query": {
                "id": "cb-1",
                "data": f"fb:star:{opp_id}",
                "message": {"message_id": 10, "chat": {"id": 123456}},
            }
        }
    )
    assert repo.get_opportunity_by_id(opp_id)["user_feedback"] == "starred"
    assert any(m == "editMessageText" and "已收藏" in p["text"] for m, p in calls)

    # 3. 点击标记深挖
    await bot.process_update(
        {
            "callback_query": {
                "id": "cb-2",
                "data": f"wf:dive:{opp_id}",
                "message": {"message_id": 10, "chat": {"id": 123456}},
            }
        }
    )
    assert repo.get_opportunity_by_id(opp_id)["workflow_stage"] == "researching"

    # 4. 点击毙掉 -> 立即可在负样本池检索到
    await bot.process_update(
        {
            "callback_query": {
                "id": "cb-3",
                "data": f"fb:drop:{opp_id}",
                "message": {"message_id": 10, "chat": {"id": 123456}},
            }
        }
    )
    assert repo.get_opportunity_by_id(opp_id)["user_feedback"] == "dismissed"
    neg_samples = repo.get_recent_negative_samples(min_score=75)
    assert len(neg_samples) == 1
    assert neg_samples[0]["id"] == opp_id

    # 5. 点击拉黑此类并回复关键词
    await bot.process_update(
        {
            "callback_query": {
                "id": "cb-4",
                "data": f"bl:ask:{opp_id}",
                "message": {"message_id": 10, "chat": {"id": 123456}},
            }
        }
    )
    await bot.process_update(
        {
            "message": {
                "chat": {"id": 123456},
                "text": "纯爬虫脚本,高封号风险",
            }
        }
    )
    bl = repo.get_active_blacklist()
    assert "纯爬虫脚本" in bl and "高封号风险" in bl

    # 6. /ban 与 /blacklist 指令
    await bot.process_update({"message": {"chat": {"id": 123456}, "text": "/ban 卖课引流"}})
    assert "卖课引流" in repo.get_active_blacklist()

    calls.clear()
    await bot.process_update({"message": {"chat": {"id": 123456}, "text": "/blacklist"}})
    assert any(m == "sendMessage" and "卖课引流" in p["text"] for m, p in calls)
