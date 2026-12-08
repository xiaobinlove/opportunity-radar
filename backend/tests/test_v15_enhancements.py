from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from fastapi.testclient import TestClient

from api.app import create_app
from collectors import (
    DiscourseCollector,
    StackExchangeCollector,
    WordPressSupportCollector,
    build_collector,
)
from config.founder_profile import (
    format_founder_profile_for_scorer,
    format_founder_profile_for_triage,
    is_founder_profile_configured,
)
from config.settings import GlobalSourceConfig, Settings, SourceConfig
from db.repository import InMemoryRepository
from pipeline.dedup import DedupCandidate
from pipeline.notifier import (
    build_feishu_card,
    build_telegram_opportunity_card,
    build_telegram_summary_message,
    render_markdown_digest,
)
from pipeline.scorer import OpportunityCard, compute_quadrant, run_deep_scoring
from pipeline.triage import TriageResult, TriagedSignal, run_triage


class _FakeLLMClient:
    def __init__(self, *, triage_pass: bool = True) -> None:
        self.triage_pass = triage_pass
        self.triage_prompts: list[str] = []
        self.scorer_prompts: list[str] = []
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
        if "商业信号初筛员" in system_prompt:
            self.triage_prompts.append(system_prompt)
            if self.triage_pass:
                return {
                    "pass": True,
                    "signal_type": "付费痛点",
                    "reject_reason": None,
                    "core_evidence": "Users complain about spending 3 hours weekly reconciling CSVs.",
                }
            return {
                "pass": False,
                "signal_type": "噪音",
                "reject_reason": "命中硬排斥方向",
                "core_evidence": None,
            }

        self.scorer_prompts.append(system_prompt)
        return {
            "title": "会计师对账 CSV 自动清洗插件",
            "category": "微工具/垂直SaaS",
            "total_score": 10,  # deliberately wrong to verify recalculation
            "scores": {
                "willingness_to_pay": 25,
                "mvp_feasibility": 21,
                "competition_gap": 16,
                "acquisition_clarity": 12,
                "retention_compounding": 8,
            },
            "personal_fit_score": 5,  # deliberately wrong to verify recalculation
            "personal_fit_breakdown": {
                "skill_fit": 26,
                "channel_fit": 19,
                "time_feasibility": 21,
                "interest_fit": 16,
            },
            "personal_fit_reason": "完全匹配创始人 Python + Chrome 扩展技术栈，15 小时/周即可推进。",
            "target_audience": "美国中小账房与记账师 (r/bookkeeping)",
            "pain_point_summary": "每周手工清洗银行导出 CSV 耗时数小时。",
            "monetization_model": "月订阅 $19/月",
            "mvp_action": "7 天内用 Chrome 插件做银行流水一键格式化并去 r/bookkeeping 招募内测。",
            "acquisition_channel": "r/bookkeeping 与 QuickBooks 插件关键词",
            "risks_and_traps": "需兼容多家银行 CSV 格式变化",
            "tags": ["财税", "Chrome插件", "CSV"],
        }


def test_build_collector_supports_v15_free_platforms() -> None:
    g_cfg = GlobalSourceConfig()
    settings = Settings()

    se = build_collector(
        SourceConfig(name="se", platform="stackexchange", collector="api_rss"),
        g_cfg,
        settings,
    )
    wp = build_collector(
        SourceConfig(name="wp", platform="wordpress_org", collector="api_rss"),
        g_cfg,
        settings,
    )
    dc = build_collector(
        SourceConfig(name="dc", platform="discourse", collector="api_rss"),
        g_cfg,
        settings,
    )
    assert isinstance(se, StackExchangeCollector)
    assert isinstance(wp, WordPressSupportCollector)
    assert isinstance(dc, DiscourseCollector)


def test_stackexchange_collector_parsing() -> None:
    src = SourceConfig(
        name="stackexchange_software_recs",
        platform="stackexchange",
        collector="api_rss",
        params={
            "sites": ["softwarerecs", "webapps"],
            "bypass_keyword_sites": ["softwarerecs"],
            "query_keywords": ["alternative", "automate"],
            "min_views": 15,
            "min_content_chars": 40,
        },
    )
    collector = StackExchangeCollector(src, GlobalSourceConfig(), Settings())
    now_ts = int(datetime.now(timezone.utc).timestamp())

    questions = [
        {
            "question_id": 101,
            "title": "Invoice PDF extractor for small accounting firm",
            "body": "<p>We manually copy totals from 200 PDFs a week &amp; need a desktop/web tool.</p>",
            "link": "https://softwarerecs.stackexchange.com/questions/101/invoice-pdf-extractor",
            "score": 4,
            "view_count": 120,
            "answer_count": 1,
            "is_answered": False,
            "tags": ["pdf", "accounting", "ocr"],
            "creation_date": now_ts,
            "owner": {"display_name": "CPA_Bob"},
        },
        {
            "question_id": 102,
            "title": "Low view noise",
            "body": "<p>Short body that exceeds forty characters just to test view count filter.</p>",
            "link": "https://softwarerecs.stackexchange.com/questions/102/low-view",
            "score": 0,
            "view_count": 3,
            "creation_date": now_ts,
        },
    ]

    # softwarerecs 应豁免关键词过滤
    sr_signals = collector._parse_questions(questions, "softwarerecs")
    assert len(sr_signals) == 1
    sig = sr_signals[0]
    assert sig.source_platform == "stackexchange"
    assert sig.author == "CPA_Bob"
    assert "& need" in sig.raw_content
    assert sig.engagement_meta["site"] == "softwarerecs"
    assert sig.engagement_meta["view_count"] == 120

    # webapps 应触发关键词过滤（未包含 alternative / automate，故应过滤）
    wa_signals = collector._parse_questions(questions, "webapps")
    assert wa_signals == []


def test_wordpress_support_collector_parsing() -> None:
    src = SourceConfig(
        name="wordpress_plugin_pain_points",
        platform="wordpress_org",
        collector="api_rss",
        params={
            "min_content_chars": 40,
            "query_keywords": ["export", "expensive"],
        },
    )
    collector = WordPressSupportCollector(src, GlobalSourceConfig(), Settings())
    xml_text = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"
         xmlns:content="http://purl.org/rss/1.0/modules/content/"
         xmlns:dc="http://purl.org/dc/elements/1.1/">
      <channel>
        <item>
          <title>CSV export broken after update and pro plan is too expensive</title>
          <link>https://wordpress.org/support/topic/csv-export-broken-123/</link>
          <pubDate>Mon, 07 Dec 2026 10:00:00 +0000</pubDate>
          <dc:creator>store_admin</dc:creator>
          <content:encoded><![CDATA[<p>Every week we need to export order tax lines to QuickBooks and the pro add-on costs $199/year.</p>]]></content:encoded>
        </item>
        <item>
          <title>Thanks great plugin</title>
          <link>https://wordpress.org/support/topic/thanks-456/</link>
          <pubDate>Mon, 07 Dec 2026 09:00:00 +0000</pubDate>
          <description>Works well for my blog thank you so much for sharing this free tool.</description>
        </item>
      </channel>
    </rss>"""

    signals = collector._parse_feed_xml(xml_text, "woocommerce", "support")
    assert len(signals) == 1
    assert signals[0].source_platform == "wordpress_org"
    assert signals[0].author == "store_admin"
    assert signals[0].engagement_meta["plugin_slug"] == "woocommerce"
    assert signals[0].engagement_meta["feed_type"] == "support"


def test_discourse_collector_parsing() -> None:
    src = SourceConfig(
        name="discourse_feature_requests",
        platform="discourse",
        collector="api_rss",
        params={"min_likes": 5, "min_views": 50},
    )
    collector = DiscourseCollector(src, GlobalSourceConfig(), Settings())
    payload = {
        "topic_list": {
            "topics": [
                {
                    "id": 9001,
                    "title": "Native batch retry webhook queue with dead letter alert",
                    "slug": "native-batch-retry-webhook-queue",
                    "like_count": 24,
                    "vote_count": 48,
                    "views": 640,
                    "reply_count": 11,
                    "last_posted_at": datetime.now(timezone.utc).isoformat(),
                    "tags": ["webhooks", "reliability"],
                    "excerpt": "We lose client events when downstream CRM rate-limits.",
                },
                {
                    "id": 9002,
                    "title": "Pinned welcome topic",
                    "slug": "pinned",
                    "pinned": True,
                    "like_count": 100,
                    "views": 5000,
                },
            ]
        }
    }
    signals = collector._parse_topics(
        payload,
        {"name": "n8n", "base_url": "https://community.n8n.io"},
    )
    assert len(signals) == 1
    sig = signals[0]
    assert str(sig.url) == "https://community.n8n.io/t/native-batch-retry-webhook-queue/9001"
    assert sig.engagement_meta["vote_count"] == 48
    assert sig.engagement_meta["forum"] == "n8n"


def test_opportunity_card_dual_axis_and_quadrants() -> None:
    assert compute_quadrant(80, 82) == "priority"
    assert compute_quadrant(80, 60) == "market_only"
    assert compute_quadrant(68, 78) == "niche_fit"
    assert compute_quadrant(60, 50) == "skip"
    assert compute_quadrant(80, None) is None

    # 兼容无 personal_fit 字段的旧输入
    legacy_card = OpportunityCard.model_validate(
        {
            "title": "旧版单轴卡片",
            "category": "微工具/垂直SaaS",
            "total_score": 0,
            "scores": {
                "willingness_to_pay": 24,
                "mvp_feasibility": 20,
                "competition_gap": 15,
                "acquisition_clarity": 11,
                "retention_compounding": 7,
            },
            "target_audience": "Shopify 卖家",
            "pain_point_summary": "痛点摘要",
            "monetization_model": "$19/月",
            "mvp_action": "7天验证",
            "acquisition_channel": "Shopify App Store",
            "risks_and_traps": "API 变更",
            "tags": ["SaaS"],
        }
    )
    assert legacy_card.total_score == 77
    assert legacy_card.personal_fit_score is None
    assert legacy_card.quadrant is None

    # 新版双轴自动求和与象限划分
    dual_card = OpportunityCard.model_validate(
        {
            "title": "新版双轴卡片",
            "category": "浏览器/电商插件",
            "total_score": 1,
            "scores": {
                "willingness_to_pay": 26,
                "mvp_feasibility": 22,
                "competition_gap": 16,
                "acquisition_clarity": 12,
                "retention_compounding": 8,
            },
            "personal_fit_score": 1,
            "personal_fit_breakdown": {
                "skill_fit": 27,
                "channel_fit": 20,
                "time_feasibility": 21,
                "interest_fit": 17,
            },
            "personal_fit_reason": "匹配 TS 与 Chrome 扩展栈",
            "target_audience": "跨境卖家",
            "pain_point_summary": "需要一键导出",
            "monetization_model": "$15/月",
            "mvp_action": "Chrome 扩展 MVP",
            "acquisition_channel": "Chrome Web Store",
            "risks_and_traps": "页面改版",
            "tags": ["Chrome"],
        }
    )
    assert dual_card.total_score == 84
    assert dual_card.personal_fit_score == 85
    assert dual_card.quadrant == "priority"


def test_triage_and_scorer_inject_founder_profile() -> None:
    repo = InMemoryRepository()
    profile = {
        "skills": ["Python / FastAPI", "Chrome 浏览器扩展"],
        "channels_assets": ["SEO / 英文内容博客"],
        "weekly_hours": 12,
        "target_mrr_usd": 3000,
        "preferred_models": ["微工具 / 单点效率插件"],
        "hard_exclusions": ["重资产 / 线下履约"],
        "bio_notes": "偏爱财税自动化工具",
    }
    repo.upsert_app_setting("founder_profile", profile)
    assert is_founder_profile_configured(profile) is True
    assert "重资产 / 线下履约" in format_founder_profile_for_triage(profile)
    assert "12 小时/周" in format_founder_profile_for_scorer(profile)

    inserted = repo.insert_raw_signals(
        [
            {
                "source_platform": "reddit",
                "source_name": "reddit_vertical_buyers",
                "url": "https://www.reddit.com/r/bookkeeping/comments/xyz1/csv_pain/",
                "title": "Looking for tool to clean bank CSVs",
                "raw_content": "We spend 3 hours weekly manually fixing bank CSV exports.",
            }
        ],
        source_role="demand",
    )
    fake_llm = _FakeLLMClient(triage_pass=True)
    settings = Settings()

    triaged, rejected, err = asyncio.run(
        run_triage(inserted, repo, fake_llm, settings)  # type: ignore[arg-type]
    )
    assert len(triaged) == 1
    assert rejected == 0 and err == 0
    assert "重资产 / 线下履约" in fake_llm.triage_prompts[0]

    candidates = [DedupCandidate(triaged=triaged[0], embedding=[0.1] * 8)]
    created, s_err = asyncio.run(
        run_deep_scoring(candidates, repo, fake_llm, settings)  # type: ignore[arg-type]
    )
    assert s_err == 0
    assert len(created) == 1
    assert "Python / FastAPI" in fake_llm.scorer_prompts[0]
    saved = created[0]
    assert saved["total_score"] == 82
    assert saved["personal_fit_score"] == 82
    assert saved["quadrant"] == "priority"
    assert saved["personal_fit_breakdown"]["skill_fit"] == 26


def test_source_roles_isolate_supply_from_funnel() -> None:
    repo = InMemoryRepository()
    repo.insert_raw_signals(
        [
            {
                "source_platform": "producthunt",
                "source_name": "producthunt_daily_launches",
                "url": "https://www.producthunt.com/posts/new-ai-app",
                "title": "[PH] New AI App",
                "raw_content": "Product Hunt Launch: New AI App",
            }
        ],
        source_role="supply",
    )
    repo.insert_raw_signals(
        [
            {
                "source_platform": "stackexchange",
                "source_name": "stackexchange_software_recs",
                "url": "https://softwarerecs.stackexchange.com/questions/888/need-tool",
                "title": "Need invoice reconciliation tool",
                "raw_content": "Looking for software to automate invoice matching.",
            }
        ],
        source_role="demand",
    )

    pending = repo.get_pending_raw_signals(limit=50)
    assert len(pending) == 1
    assert pending[0]["source_platform"] == "stackexchange"

    supply = repo.list_supply_signals(limit=50)
    assert len(supply) == 1
    assert supply[0]["source_platform"] == "producthunt"


def test_v15_api_endpoints_founder_profile_supply_and_quadrant_filter() -> None:
    repo = InMemoryRepository()
    repo.sync_sources_config(
        [
            SourceConfig(name="reddit_vertical_buyers", platform="reddit", collector="api_rss", role="demand"),
            SourceConfig(name="producthunt_daily_launches", platform="producthunt", collector="api_rss", role="supply"),
        ]
    )
    repo.insert_raw_signals(
        [
            {
                "source_platform": "producthunt",
                "source_name": "producthunt_daily_launches",
                "url": "https://www.producthunt.com/posts/supply-demo",
                "title": "[PH] Supply Demo",
                "raw_content": "Launch summary",
            }
        ],
        source_role="supply",
    )
    repo.create_opportunity(
        {
            "title": "双高机会",
            "category": "微工具/垂直SaaS",
            "total_score": 84,
            "scores": {
                "willingness_to_pay": 26,
                "mvp_feasibility": 22,
                "competition_gap": 16,
                "acquisition_clarity": 12,
                "retention_compounding": 8,
            },
            "personal_fit_score": 88,
            "quadrant": "priority",
            "target_audience": "会计师",
            "pain_point_summary": "痛点",
            "monetization_model": "$19/mo",
            "mvp_action": "MVP",
            "acquisition_channel": "Reddit",
            "risks_and_traps": "无",
            "tags": ["财税"],
            "core_evidence": "evidence",
            "evidence_urls": [],
            "source_platforms": ["reddit"],
            "mention_count": 1,
        }
    )
    repo.create_opportunity(
        {
            "title": "市场好但我不擅长",
            "category": "微工具/垂直SaaS",
            "total_score": 86,
            "scores": {
                "willingness_to_pay": 27,
                "mvp_feasibility": 22,
                "competition_gap": 17,
                "acquisition_clarity": 12,
                "retention_compounding": 8,
            },
            "personal_fit_score": 45,
            "quadrant": "market_only",
            "target_audience": "医疗机构",
            "pain_point_summary": "痛点",
            "monetization_model": "$99/mo",
            "mvp_action": "MVP",
            "acquisition_channel": "直销",
            "risks_and_traps": "合规",
            "tags": ["医疗"],
            "core_evidence": "evidence",
            "evidence_urls": [],
            "source_platforms": ["reddit"],
            "mention_count": 1,
        }
    )

    app = create_app(
        settings=Settings(api_token="secret-token"),
        repository=repo,
        enable_scheduler=False,
    )
    headers = {"Authorization": "Bearer secret-token"}
    with TestClient(app) as client:
        # 1. Founder Profile GET / PUT
        res_get = client.get("/api/founder-profile", headers=headers)
        assert res_get.status_code == 200
        assert res_get.json()["configured"] is False
        assert "skills" in res_get.json()["presets"]

        res_put = client.put(
            "/api/founder-profile",
            headers=headers,
            json={
                "skills": ["TypeScript / Next.js", "Chrome 浏览器扩展"],
                "channels_assets": ["SEO / 英文内容博客"],
                "weekly_hours": 20,
                "target_mrr_usd": 3000,
                "preferred_models": ["微工具 / 单点效率插件"],
                "hard_exclusions": ["重资产 / 线下履约"],
                "bio_notes": "专注 B2B 小微插件",
            },
        )
        assert res_put.status_code == 200
        assert res_put.json()["configured"] is True
        assert res_put.json()["profile"]["weekly_hours"] == 20

        # 2. Supply signals endpoint
        res_supply = client.get("/api/supply-signals", headers=headers)
        assert res_supply.status_code == 200
        assert res_supply.json()["total"] == 1
        assert res_supply.json()["items"][0]["title"] == "[PH] Supply Demo"

        # 3. Sources endpoint carries source_role
        res_sources = client.get("/api/sources", headers=headers)
        assert res_sources.status_code == 200
        role_map = {s["source_name"]: s["source_role"] for s in res_sources.json()["items"]}
        assert role_map["producthunt_daily_launches"] == "supply"
        assert role_map["reddit_vertical_buyers"] == "demand"

        # 4. Opportunities quadrant filter & composite_score sort
        res_priority = client.get("/api/opportunities?quadrant=priority", headers=headers)
        assert res_priority.status_code == 200
        assert res_priority.json()["total"] == 1
        assert res_priority.json()["items"][0]["title"] == "双高机会"

        res_comp = client.get("/api/opportunities?sort_by=composite_score", headers=headers)
        assert res_comp.status_code == 200
        titles = [item["title"] for item in res_comp.json()["items"]]
        # 84*0.6 + 88*0.4 = 85.6 > 86*0.6 + 45*0.4 = 69.6
        assert titles[0] == "双高机会"


def test_notifier_renders_dual_axis_fit() -> None:
    opp = {
        "id": "opp-1",
        "title": "会计师对账插件",
        "category": "浏览器/电商插件",
        "total_score": 84,
        "personal_fit_score": 88,
        "quadrant": "priority",
        "personal_fit_reason": "匹配 TS 与 Chrome 扩展栈",
        "scores": {
            "willingness_to_pay": 26,
            "mvp_feasibility": 22,
            "competition_gap": 16,
            "acquisition_clarity": 12,
            "retention_compounding": 8,
        },
        "target_audience": "会计师",
        "pain_point_summary": "每周对账耗时长",
        "monetization_model": "$19/月",
        "mvp_action": "Chrome 插件",
        "acquisition_channel": "r/bookkeeping",
        "risks_and_traps": "CSV 格式变化",
        "source_platforms": ["reddit"],
        "mention_count": 2,
        "evidence_urls": [{"platform": "reddit", "url": "https://reddit.com/r/bookkeeping/1"}],
    }

    md = render_markdown_digest([opp])
    assert "个人适配 88/100" in md
    assert "🎯 双高必做" in md

    feishu = build_feishu_card([opp])
    feishu_str = str(feishu)
    assert "个人适配 88/100" in feishu_str

    tg_summary = build_telegram_summary_message([opp])
    assert "适配88" in tg_summary

    tg_card = build_telegram_opportunity_card(opp, index=1)
    assert "个人适配 88/100" in tg_card
    assert "匹配 TS 与 Chrome 扩展栈" in tg_card
