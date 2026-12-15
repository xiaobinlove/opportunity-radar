from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from collectors.web_collector import WebCollector
from config.settings import GlobalSourceConfig, Settings, SourceConfig, load_sources_config
from db.repository import InMemoryRepository
from pipeline.enricher import enrich_candidate_signal, format_enrichment_for_scorer
from pipeline.notifier import (
    build_feishu_card,
    build_telegram_opportunity_card,
    render_markdown_digest,
)
from pipeline.scorer import OpportunityCard, SCORER_SYSTEM_PROMPT_TEMPLATE
from pipeline.triage import TRIAGE_SYSTEM_PROMPT_TEMPLATE


def _make_v2_card_payload(**overrides: Any) -> dict[str, Any]:
    card_v2 = {
        "positioning_contrast": "不是通用的长视频摘要工具，而是专门把 YouTube 实操教程转成带操作截图的 PDF 步骤手册。",
        "workflow_steps": {
            "input": "贴入 YouTube 教程链接或通过 Chrome 钩子触发",
            "free_hook": "免登录预览前 3 步图文关键帧",
            "paid_trigger": "导出高清无水印完整 PDF 或批量处理时买 $9 Credits 包",
        },
        "cost_billing_tier": "zero_low_cost",
        "unit_cost_estimate": "约 $0.03-$0.05/次",
        "evidence_tier": "verified_revenue",
        "evidence_tier_note": "原文披露 MRR $1,800（TrustMRR 验证样本）",
        "cheapest_free_alternative": "现有免费字幕站只输出纯文本，不自动截操作关键帧也不做图文排版",
        "free_ceiling_verdict": "free_has_clear_gap",
        "benchmarks": [
            {
                "name": "VidToSOP",
                "url": "https://example.com/vidtosop",
                "pricing_or_traction": "$29/mo",
            }
        ],
        "entry_angle": "unbundle_bloated",
        "entry_angle_detail": "用 $9 点数包剥离竞品 $29/月重订阅",
        "cold_start_pack": {
            "search_keywords": [
                "youtube video to step by step guide pdf",
                "turn youtube tutorial into written guide",
                "video to sop generator",
            ],
            "chrome_hook": "YouTube 页面一键生成图文手册的轻量按钮扩展",
            "launch_play": "做 3 份 Blender/Excel 对比 PDF，发 r/productivity 与导航站",
        },
        "second_stage_multilingual_note": "英文首站跑通后再扩展西语与日语落地页",
        "honest_red_flag": "服务端直拉字幕易被限流，建议配合轻量浏览器插件带回字幕轨",
    }
    if "card_v2" in overrides and isinstance(overrides["card_v2"], dict):
        card_v2.update(overrides.pop("card_v2"))

    payload: dict[str, Any] = {
        "title": "教程视频转图文步骤手册工具",
        "category": "贵价单点剥离",
        "total_score": 0,
        "scores": {
            "cold_start_clarity": 30,
            "monetization_margin": 27,
            "entry_window": 17,
            "lightweight_verifiability": 13,
        },
        "personal_fit_score": 0,
        "personal_fit_breakdown": {
            "skill_fit": 27,
            "channel_fit": 22,
            "time_feasibility": 22,
            "interest_fit": 18,
        },
        "personal_fit_reason": "英文长尾词极明确且无长期重售后",
        "target_audience": "海外效率工作者、教程创作者与客服文档编写者",
        "tags": ["youtube", "pdf", "sop"],
        "card_v2": card_v2,
    }
    payload.update(overrides)
    return payload


def test_web_collector_extracts_nested_images_empty_anchors_and_trips_firecrawl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src = SourceConfig(
        name="microlaunch_indie_tools",
        platform="microlaunch",
        collector="firecrawl",
        params={
            "target_pages": ["https://microlaunch.net/"],
            "drill_down": True,
            "max_detail_pages": 2,
            "external_links_only": True,
            "detail_url_keywords": ["ref=microlaunch"],
            "exclude_domains": ["hackwithus.dev", "x.com"],
        },
    )
    collector = WebCollector(
        src,
        GlobalSourceConfig(max_items_per_source=10),
        Settings(firecrawl_api_key="fc-expired-key"),
    )

    sample_md = "\n".join(
        [
            "##### [Hackathon](http://hackwithus.dev/?ref=microlaunch)",
            "[![Image 1: Alohi](https://microlaunch.net/_next/image?url=logo.png)](https://alohiapp.com/?ref=microlaunch)",
            "3 0[](https://seedance-3.com/?ref=microlaunch)",
            "[Visit Website](https://seedance-3.com/?ref=microlaunch)",
            "[Internal Browse](https://microlaunch.net/browse?ref=microlaunch)",
            "[X Profile](https://x.com/maker?ref=microlaunch)",
            "![Pure Image](https://cdn.example.com/banner.webp)",
        ]
    )

    fc_calls: list[str] = []
    jina_calls: list[str] = []

    async def fake_fc(client: Any, url: str) -> str:
        fc_calls.append(url)
        raise RuntimeError("410 Gone")

    async def fake_jina(client: Any, url: str) -> str:
        jina_calls.append(url)
        if url == "https://microlaunch.net/":
            return sample_md
        return f"Detail page for {url}"

    monkeypatch.setattr(collector, "_scrape_with_firecrawl", fake_fc)
    monkeypatch.setattr(collector, "_scrape_with_jina", fake_jina)

    signals = asyncio.run(collector.collect())
    urls = [str(s.url) for s in signals]
    assert urls == [
        "https://alohiapp.com/?ref=microlaunch",
        "https://seedance-3.com/?ref=microlaunch",
    ]
    assert signals[0].title == "Alohi"
    assert "seedance-3.com" in signals[1].title
    # Firecrawl 熔断后，后续 2 次详情页抓取不再重复调用 Firecrawl
    assert len(fc_calls) == 1
    assert len(jina_calls) == 3


def test_sources_yaml_v2_retires_dirty_sources_and_cleans_reddit() -> None:
    cfg = load_sources_config()
    by_name = {s.name: s for s in cfg.sources}

    for retired in (
        "shopify_app_low_ratings",
        "reddit_vertical_buyers",
        "wordpress_plugin_pain_points",
        "g2_b2b_dislikes",
        "upwork_productizable_jobs",
        "xiaohongshu_info_gap",
        "discourse_feature_requests",
    ):
        assert by_name[retired].enabled is False

    for active_top_down in (
        "trustmrr_verified_tools",
        "uneed_daily_tools",
        "microlaunch_indie_tools",
        "producthunt_daily_launches",
    ):
        assert by_name[active_top_down].enabled is True
        assert by_name[active_top_down].role == "demand"

    reddit_subs = {s.lower() for s in by_name["reddit_pain_points"].params["subreddits"]}
    assert "shopify" not in reddit_subs
    assert "sideproject" in reddit_subs


def test_scorer_guardrails_free_ceiling_and_evidence_tier_caps() -> None:
    # 1. 真实收入披露：允许拿满高分，自动推断 early_bird
    card_verified = OpportunityCard.model_validate(_make_v2_card_payload())
    assert card_verified.total_score == 87
    assert card_verified.opportunity_track == "early_bird"
    assert card_verified.quadrant == "priority"

    # 2. 纯推测假设：monetization_margin 强制封顶 <= 18
    card_inferred = OpportunityCard.model_validate(
        _make_v2_card_payload(
            card_v2={
                "evidence_tier": "inferred_hypothesis",
                "evidence_tier_note": "仅单帖吐槽无收入",
            }
        )
    )
    assert card_inferred.scores.monetization_margin == 18
    # v2.4 总分证据封顶：inferred_hypothesis 总分上限 74
    assert card_inferred.total_score == 74

    # 3. 流量热度佐证：monetization_margin 强制封顶 <= 24
    card_traffic = OpportunityCard.model_validate(
        _make_v2_card_payload(
            card_v2={
                "evidence_tier": "traffic_or_traction",
                "evidence_tier_note": "多条 Google 联想词佐证",
            }
        )
    )
    assert card_traffic.scores.monetization_margin == 24
    # v2.4 总分证据封顶：traffic_or_traction 总分上限 82
    assert card_traffic.total_score == 82

    # 4. 免费无水印且够用竞品：强制 monetization_margin <= 10 且总分 <= 65
    card_free_kill = OpportunityCard.model_validate(
        _make_v2_card_payload(
            card_v2={
                "free_ceiling_verdict": "free_good_enough_kill",
                "cheapest_free_alternative": "UptimeRobot/SSLChecker 免费版完全够用",
            }
        )
    )
    assert card_free_kill.scores.monetization_margin <= 10
    assert card_free_kill.total_score <= 65
    assert card_free_kill.quadrant == "niche_fit"
    assert card_free_kill.quadrant != "priority"

    # 5. 开源转网页分类自动归入 oss_workflow 轨道
    card_oss = OpportunityCard.model_validate(
        _make_v2_card_payload(
            category="开源/工作流转网页",
            card_v2={"entry_angle": "oss_to_web"},
        )
    )
    assert card_oss.opportunity_track == "oss_workflow"


def test_enricher_fetches_and_formats_free_alternatives() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "suggestqueries.google.com" in url:
            return httpx.Response(200, json=["pdf to notion", ["pdf to notion online", "pdf to notion ai"]])
        if "api.github.com" in url:
            return httpx.Response(
                200,
                json={"items": [{"full_name": "demo/pdf2notion", "stargazers_count": 320, "html_url": "https://github.com/demo/pdf2notion", "description": "CLI tool"}]},
            )
        if "html.duckduckgo.com" in url:
            q = request.url.params.get("q", "")
            if "no watermark" in q:
                html = """
                <div class="result">
                  <a class="result__a" href="https://free-pdf-tool.example.com">Free PDF Tool No Watermark</a>
                  <span class="result__snippet">100% free online without watermark</span>
                </div>
                """
            else:
                html = """
                <div class="result">
                  <a class="result__a" href="https://paid-pdf.example.com">Paid PDF Studio</a>
                  <span class="result__snippet">$19/mo subscription</span>
                </div>
                """
            return httpx.Response(200, text=html)
        return httpx.Response(404)

    async def _run() -> dict[str, Any]:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            return await enrich_candidate_signal(
                {"title": "[PH] PDF to Notion Converter"},
                "convert pdf to notion",
                client=client,
            )

    enrichment = asyncio.run(_run())
    assert enrichment["verified"] is True
    assert enrichment["free_alternatives"][0]["url"] == "https://free-pdf-tool.example.com"
    prompt_block = format_enrichment_for_scorer(enrichment)
    assert "最便宜/免费无水印竞品线索" in prompt_block
    assert "Free PDF Tool No Watermark" in prompt_block


def test_api_track_filter_and_notifier_renders_v2_card() -> None:
    repo = InMemoryRepository()
    card = OpportunityCard.model_validate(_make_v2_card_payload())
    saved_v2 = repo.create_opportunity(
        {
            "title": card.title,
            "category": card.category,
            "opportunity_track": card.opportunity_track,
            "card_v2_json": card.card_v2.model_dump() if card.card_v2 else None,
            "total_score": card.total_score,
            "scores": card.scores.model_dump(exclude_none=True),
            "personal_fit_score": card.personal_fit_score,
            "personal_fit_breakdown": card.personal_fit_breakdown.model_dump()
            if card.personal_fit_breakdown
            else None,
            "personal_fit_reason": card.personal_fit_reason,
            "quadrant": card.quadrant,
            "target_audience": card.target_audience,
            "pain_point_summary": card.pain_point_summary,
            "monetization_model": card.monetization_model,
            "mvp_action": card.mvp_action,
            "acquisition_channel": card.acquisition_channel,
            "risks_and_traps": card.risks_and_traps,
            "tags": card.tags,
            "core_evidence": "MRR $1,800",
            "evidence_urls": [{"platform": "trustmrr", "url": "https://trustmrr.com/startup/demo"}],
            "source_platforms": ["trustmrr"],
            "mention_count": 1,
        }
    )
    repo.create_opportunity(
        {
            "title": "旧版开源封装机会",
            "category": "开源/工作流转网页",
            "opportunity_track": "oss_workflow",
            "total_score": 80,
            "scores": {
                "cold_start_clarity": 26,
                "monetization_margin": 22,
                "entry_window": 18,
                "lightweight_verifiability": 14,
            },
            "target_audience": "创作者",
            "pain_point_summary": "开源工具转网页",
            "monetization_model": "$9 Credits",
            "mvp_action": "Web 封装",
            "acquisition_channel": "GitHub",
            "risks_and_traps": "GPU 成本",
            "core_evidence": "1.2k stars",
            "evidence_urls": [],
            "source_platforms": ["github"],
        }
    )

    app = create_app(
        settings=Settings(api_token="v2-token"),
        repository=repo,
        enable_scheduler=False,
    )
    headers = {"Authorization": "Bearer v2-token"}
    with TestClient(app) as client:
        res = client.get("/api/opportunities?track=early_bird", headers=headers)
        assert res.status_code == 200
        body = res.json()
        assert body["total"] == 1
        assert body["items"][0]["opportunity_track"] == "early_bird"
        assert body["items"][0]["card_v2_json"]["evidence_tier"] == "verified_revenue"

    md = render_markdown_digest([saved_v2])
    assert "🌱 早鸟新秀" in md
    assert "🟢 真实收入披露" in md
    assert "不是通用的长视频摘要工具" in md
    assert "youtube video to step by step guide pdf" in md

    feishu_str = str(build_feishu_card([saved_v2]))
    assert "冷启动 30/35" in feishu_str
    assert "付费毛利 27/30" in feishu_str

    tg_html = build_telegram_opportunity_card(saved_v2, index=1)
    assert "🌱 早鸟新秀" in tg_html
    assert "免费天花板" in tg_html
    assert "泼冷水" in tg_html


def test_prompts_contain_v2_five_veto_and_credit_rules() -> None:
    assert "五条一票否决" in TRIAGE_SYSTEM_PROMPT_TEMPLATE
    assert "已有免费无水印且够用的工具" in TRIAGE_SYSTEM_PROMPT_TEMPLATE
    assert "预充值购买 AI 点数包" in TRIAGE_SYSTEM_PROMPT_TEMPLATE
    assert "medium_high_ai_credits" in SCORER_SYSTEM_PROMPT_TEMPLATE
    assert "free_good_enough_kill" in SCORER_SYSTEM_PROMPT_TEMPLATE
    assert "verified_web_revenue" in SCORER_SYSTEM_PROMPT_TEMPLATE
    assert "self_reported_revenue" in SCORER_SYSTEM_PROMPT_TEMPLATE
    assert "app_store_revenue" in SCORER_SYSTEM_PROMPT_TEMPLATE
    assert "首站只跑通英文" in SCORER_SYSTEM_PROMPT_TEMPLATE
