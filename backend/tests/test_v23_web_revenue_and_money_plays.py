from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from collectors import build_collector
from collectors.community_collector import HackerNewsRevenueCollector
from collectors.reddit_collector import RedditCollector
from collectors.v2_collectors import FlippaCollector, TrustMRRCollector
from collectors.web_collector import WebCollector
from collectors.x_collector import XBuildInPublicCollector
from config.settings import GlobalSourceConfig, Settings, SourceConfig, load_sources_config
from db.repository import InMemoryRepository
from main import compute_adaptive_source_update
from pipeline.dedup import DedupCandidate
from pipeline.enricher import build_revenue_proof_summary
from pipeline.notifier import build_telegram_opportunity_card, render_markdown_digest
from pipeline.reranker import rerank_candidates_for_push
from pipeline.scorer import OpportunityCard, _engagement_priority, select_candidates_by_quota
from pipeline.triage import TriageResult, TriagedSignal


def _make_cand(
    cid: str,
    platform: str,
    meta: dict,
    signal_type: str = "产品化案例",
) -> DedupCandidate:
    return DedupCandidate(
        triaged=TriagedSignal(
            raw_signal={
                "id": cid,
                "source_platform": platform,
                "title": f"{platform}-{cid}",
                "engagement_meta": meta,
            },
            triage=TriageResult(
                **{"pass": True, "signal_type": signal_type, "core_evidence": f"evidence-{cid}"}
            ),
        ),
        embedding=[],
    )


def test_sources_yaml_v23_rebalance_and_new_sources() -> None:
    cfg = load_sources_config()
    by_name = {s.name: s for s in cfg.sources}

    assert by_name["crux_monthly_breakouts"].role == "validation"
    assert by_name["appstore_grossing_tools"].params["max_items"] == 4
    assert by_name["trustmrr_verified_tools"].params["max_page_depth"] >= 5
    assert "revenue-desc" in by_name["trustmrr_verified_tools"].params["sort_modes"]
    assert by_name["uneed_daily_tools"].params["require_detail_success"] is True
    assert by_name["microlaunch_indie_tools"].params["require_detail_success"] is True
    assert by_name["microns_profitable_microsaas"].params["allow_money_plays"] is True

    # 新增 P0/P1/P2 网页收入源与赚钱思路源均已启用并可正常构建采集器
    for name, expected_cls in (
        ("reddit_income_cases", RedditCollector),
        ("hackernews_revenue_threads", HackerNewsRevenueCollector),
        ("x_buildinpublic_revenue", XBuildInPublicCollector),
        ("flippa_verified_sites", FlippaCollector),
    ):
        assert name in by_name
        assert by_name[name].enabled is True
        collector = build_collector(by_name[name], cfg.global_config, Settings())
        assert isinstance(collector, expected_cls)


def test_scoring_quota_prevents_appstore_dominance() -> None:
    # 模拟线上故障场景：10 条 App Store + 9 条 TrustMRR/Microns + 6 条社区/开源，争夺 15 个深评名额
    app_cands = [
        _make_cand(
            f"app-{i}",
            "appstore_grossing",
            {"evidence_level": "verified_revenue", "evidence_subtype": "app_store_revenue", "grossing_rank": i},
        )
        for i in range(1, 11)
    ]
    web_cands = [
        _make_cand(
            f"web-{i}",
            "trustmrr",
            {"evidence_level": "verified_revenue", "evidence_subtype": "verified_web_revenue", "mrr_usd": 1000 + i * 300},
        )
        for i in range(1, 10)
    ]
    comm_cands = [
        _make_cand(
            f"comm-{i}",
            "github_search",
            {"evidence_level": "demand_signal", "stars_today": 100 + i * 20},
            signal_type="开源生态红利",
        )
        for i in range(1, 7)
    ]

    # TrustMRR MRR $1,300 必须高于 App Store #1
    assert _engagement_priority(web_cands[0]) > _engagement_priority(app_cands[0])

    selected = select_candidates_by_quota([*app_cands, *web_cands, *comm_cands], max_slots=15)
    assert len(selected) == 15
    platforms = [c.triaged.raw_signal["source_platform"] for c in selected]
    assert platforms.count("appstore_grossing") <= 2
    assert platforms.count("trustmrr") >= 7
    assert platforms.count("github_search") >= 4


def test_trustmrr_cursor_advances_pages_and_sort_modes_and_excludes_mobile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src = SourceConfig(
        name="trustmrr_verified_tools",
        platform="trustmrr",
        collector="api_rss",
        params={
            "categories": ["ai", "saas", "utilities"],
            "max_categories_per_run": 3,
            "max_page_depth": 2,
            "sort_modes": ["growth-desc", "revenue-desc"],
        },
    )
    # 第 1 轮跑完 3 个类目 -> page_cursor 推进到 2
    p1 = compute_adaptive_source_update(src, collected=10, inserted=5)
    assert p1 is not None
    assert p1["_adaptive"]["page_cursor"] == 2
    assert p1["_adaptive"]["sort_cursor"] == 0

    # 第 2 轮跑完 page 2 -> 回绕到 page 1 并切换 sort_cursor 到 1 (revenue-desc)
    src2 = src.model_copy(update={"params": p1})
    p2 = compute_adaptive_source_update(src2, collected=10, inserted=5)
    assert p2 is not None
    assert p2["_adaptive"]["page_cursor"] == 1
    assert p2["_adaptive"]["sort_cursor"] == 1

    collector = TrustMRRCollector(src2, GlobalSourceConfig(), Settings(trustmrr_token="tok"))
    assert collector._is_filtered_out(
        {"name": "FitTracker", "slug": "fit", "website": "https://fit.app", "category": "mobile-apps"}
    ) is True


@pytest.mark.asyncio
async def test_web_collector_skips_cloudflare_and_undrilled_stubs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src = SourceConfig(
        name="microlaunch_indie_tools",
        platform="microlaunch",
        collector="firecrawl",
        params={
            "target_pages": ["https://microlaunch.net/"],
            "drill_down": True,
            "require_detail_success": True,
            "skip_blocked_pages": True,
            "min_detail_chars": 80,
            "max_detail_pages": 1,
            "external_links_only": True,
            "detail_url_keywords": ["ref=microlaunch"],
        },
    )
    collector = WebCollector(src, GlobalSourceConfig(max_items_per_source=10), Settings())

    list_md = "\n".join(
        [
            "[BlockedApp](https://blocked.io/?ref=microlaunch)",
            "[GoodApp](https://goodtool.io/?ref=microlaunch)",
            "[ExtraStub](https://extrastub.io/?ref=microlaunch)",
        ]
    )

    async def fake_jina(client, url: str) -> str:
        if url == "https://microlaunch.net/":
            return list_md
        if "blocked.io" in url:
            return "Title: Just a moment...\nPerforming security verification. Warning: This page maybe requiring CAPTCHA."
        if "goodtool.io" in url:
            return (
                "GoodTool is an online AI batch image background remover and product mockup generator "
                "for e-commerce sellers. Free 3 exports, then $9 one-time credit pack."
            )
        raise AssertionError(f"Should not drill extra stub after quota filled: {url}")

    monkeypatch.setattr(collector, "_scrape_with_jina", fake_jina)
    signals = await collector.collect()
    assert len(signals) == 1
    assert str(signals[0].url) == "https://goodtool.io/?ref=microlaunch"
    assert signals[0].engagement_meta["drilled_down"] is True


@pytest.mark.asyncio
async def test_hackernews_revenue_collector_splits_comments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        if params.get("tags") == "story":
            return httpx.Response(
                200,
                json={
                    "hits": [
                        {
                            "objectID": "420001",
                            "title": "Ask HN: Those making $500+/mo on side projects, what did you build?",
                            "points": 320,
                            "num_comments": 240,
                        }
                    ]
                },
            )
        if params.get("tags") == "comment,story_420001":
            return httpx.Response(
                200,
                json={
                    "hits": [
                        {
                            "objectID": "420010",
                            "parent_id": 420001,
                            "author": "indiedev",
                            "comment_text": (
                                "<p>I built https://csvcleaner.io — a web tool for cleaning messy Stripe &amp; Shopify CSV exports. "
                                "Currently doing $3,400/mo MRR with 180 paying customers via SEO.</p>"
                            ),
                            "created_at": "2026-12-01T10:00:00Z",
                        },
                        {
                            "objectID": "420011",
                            "parent_id": 420010,  # 楼中楼子评论应跳过
                            "author": "replier",
                            "comment_text": "Congrats on $3,400/mo!",
                            "created_at": "2026-12-01T11:00:00Z",
                        },
                    ]
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    orig_client = httpx.AsyncClient
    monkeypatch.setattr(
        "collectors.community_collector.httpx.AsyncClient",
        lambda *a, **kw: orig_client(*a, transport=transport, **kw),
    )

    src = SourceConfig(
        name="hackernews_revenue_threads",
        platform="hackernews_revenue",
        collector="api_rss",
        params={"queries": ["Ask HN side project revenue"], "max_items": 5},
    )
    signals = await HackerNewsRevenueCollector(src, GlobalSourceConfig(), Settings()).collect()
    assert len(signals) == 1
    assert signals[0].source_platform == "hackernews_revenue"
    assert signals[0].engagement_meta["evidence_level"] == "self_reported_revenue"
    assert signals[0].engagement_meta["website"] == "https://csvcleaner.io"
    assert any("3,400" in h for h in signals[0].engagement_meta["revenue_hints"])


@pytest.mark.asyncio
async def test_x_buildinpublic_collector_enriches_url_and_pricing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "api.apify.com" in url:
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "19001",
                        "url": "https://x.com/builder1/status/19001",
                        "text": "Just crossed $4.2k MRR on my simple invoice PDF parser web app! Zero ads, pure Google SEO. Check it out: https://parsepdf.io",
                        "likeCount": 145,
                        "retweetCount": 18,
                        "replyCount": 24,
                        "viewCount": 12000,
                        "createdAt": "2026-12-12T10:00:00Z",
                        "author": {"userName": "builder1", "name": "Builder One", "followers": 2400},
                        "entities": {"urls": [{"expanded_url": "https://parsepdf.io"}]},
                    }
                ],
            )
        if url.startswith("https://parsepdf.io"):
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text="<html><head><title>ParsePDF</title></head><body>Convert PDF invoices to Excel. Starter pack $12 one-time or $19/mo.</body></html>",
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    orig_client = httpx.AsyncClient
    monkeypatch.setattr(
        "collectors.x_collector.httpx.AsyncClient",
        lambda *a, **kw: orig_client(*a, transport=transport, **kw),
    )

    src = SourceConfig(
        name="x_buildinpublic_revenue",
        platform="x_buildinpublic",
        collector="apify",
        params={"hard_max_items": 10, "min_likes": 15},
    )
    signals = await XBuildInPublicCollector(
        src, GlobalSourceConfig(), Settings(apify_api_token="apify-test")
    ).collect()
    assert len(signals) == 1
    sig = signals[0]
    assert sig.source_platform == "x_buildinpublic"
    assert sig.engagement_meta["evidence_level"] == "self_reported_revenue"
    assert sig.engagement_meta["website"] == "https://parsepdf.io"
    assert "$19/mo" in sig.engagement_meta["pricing_hints"]
    assert "官网定价线索" in sig.raw_content


@pytest.mark.asyncio
async def test_flippa_collector_jina_fallback_parses_content_site(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sample_md = """
    ### [Espresso Machine Comparison Affiliate Site](https://flippa.com/11829344-espresso-comparison-site)
    Content / Affiliate · Display Ads
    Net Profit: $1,850/mo
    Revenue: $2,100/mo
    Asking Price: $54,000
    """

    async def handler(request: httpx.Request) -> httpx.Response:
        if "r.jina.ai" in str(request.url):
            return httpx.Response(200, text=sample_md)
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    orig_client = httpx.AsyncClient
    monkeypatch.setattr(
        "collectors.v2_collectors.httpx.AsyncClient",
        lambda *a, **kw: orig_client(*a, transport=transport, **kw),
    )

    src = SourceConfig(
        name="flippa_verified_sites",
        platform="flippa",
        collector="api_rss",
        params={"prefer_jina": True, "max_items": 5, "min_monthly_profit_usd": 200},
    )
    signals = await FlippaCollector(src, GlobalSourceConfig(), Settings()).collect()
    assert len(signals) == 1
    assert signals[0].source_platform == "flippa"
    assert signals[0].engagement_meta["evidence_subtype"] == "verified_web_revenue"
    assert signals[0].engagement_meta["monthly_profit_usd"] == 1850.0


def test_dual_rubric_money_play_and_evidence_tier_caps() -> None:
    # 1. 赚钱思路 5 维评分卡 + self_reported_revenue 上限 26 分强校验
    money_card = OpportunityCard.model_validate(
        {
            "title": "细分咖啡机评测联盟目录站",
            "opportunity_kind": "content_site",
            "category": "内容/目录变现",
            "scores": {
                "revenue_proof": 30,  # 超过 self_reported_revenue 上限 26，应被强制封顶至 26
                "launch_speed_cost": 22,
                "replicability": 18,
                "ceiling_sustainability": 12,
                "founder_alignment": 8,
            },
            "personal_fit_breakdown": {
                "skill_fit": 24,
                "channel_fit": 20,
                "time_feasibility": 20,
                "interest_fit": 16,
            },
            "card_v2": {
                "positioning_contrast": "不是泛科技博客，而是专做家用咖啡机参数对比与 Amazon/品牌联盟导购站",
                "evidence_tier": "self_reported_revenue",
                "evidence_tier_note": "Reddit r/juststart 复盘自述月入 $1,800",
                "money_play": {
                    "how_money_flows": "英文对比长尾词 SEO 引流 → Amazon/品牌独立站联盟佣金 + 展示广告",
                    "who_is_earning": "r/juststart 案例月净利 $1,800/月，Flippa 同类站月利 $1,500-$3,000",
                    "first_week_action": "用程序化模板上线 30 个型号对比页并申请联盟链接",
                    "revenue_ceiling": "单站 $1k-$4k/月，可复制多垂直家电品类矩阵",
                    "biggest_risk": "Google 核心算法更新或联盟佣金比例下调",
                },
                "honest_red_flag": "SEO 起量通常需要 2-3 个月冷启动窗口",
            },
        }
    )
    assert money_card.scores.revenue_proof == 26
    assert money_card.total_score == 26 + 22 + 18 + 12 + 8
    assert money_card.opportunity_kind == "content_site"

    # 2. App Store 证据等级无网页付费竞品时封顶 24 分
    app_card = OpportunityCard.model_validate(
        {
            "title": "网页版证件照抠图工具",
            "opportunity_kind": "tool_product",
            "category": "细分场景工具",
            "scores": {
                "cold_start_clarity": 28,
                "monetization_margin": 29,  # 超过 app_store_revenue 默认上限 24
                "entry_window": 16,
                "lightweight_verifiability": 13,
            },
            "card_v2": {
                "positioning_contrast": "把美区畅销证件照 App 的核心单功能做成免安装英文网页",
                "evidence_tier": "app_store_revenue",
                "free_ceiling_verdict": "free_has_clear_gap",
            },
        }
    )
    assert app_card.scores.monetization_margin == 24
    # v2.4 总分证据封顶：app_store_revenue（无网页付费竞品）总分上限 78
    assert app_card.total_score == 78

    # 3. Notifier 渲染赚钱思路卡片与新证据标签
    opp_dict = {
        "id": "m-1",
        "title": money_card.title,
        "opportunity_kind": money_card.opportunity_kind,
        "category": money_card.category,
        "opportunity_track": money_card.opportunity_track,
        "total_score": money_card.total_score,
        "scores": money_card.scores.model_dump(exclude_none=True),
        "source_platforms": ["flippa"],
        "mention_count": 1,
        "card_v2_json": money_card.card_v2.model_dump(),
    }
    md = render_markdown_digest([opp_dict])
    assert "内容/目录站" in md
    assert "谁在赚 26/30" in md
    assert "钱怎么来" in md
    tg = build_telegram_opportunity_card(opp_dict, index=1)
    assert "钱怎么来" in tg
    assert "社区/X自述收入" in tg


@pytest.mark.asyncio
async def test_reranker_push_quota_mixes_products_and_money_plays() -> None:
    candidates = [
        {
            "id": f"prod-{i}",
            "title": f"Web Tool {i}",
            "opportunity_kind": "tool_product",
            "total_score": 86 - i,
            "personal_fit_score": 80,
            "quadrant": "priority",
            "source_platforms": ["trustmrr"],
            "card_v2_json": {"evidence_tier": "verified_web_revenue"},
        }
        for i in range(4)
    ] + [
        {
            "id": "money-1",
            "title": "Affiliate Directory Play",
            "opportunity_kind": "content_site",
            "total_score": 78,
            "personal_fit_score": 75,
            "quadrant": "priority",
            "source_platforms": ["flippa"],
            "card_v2_json": {"evidence_tier": "verified_web_revenue"},
        },
        {
            "id": "money-2",
            "title": "AI Lead Gen Service",
            "opportunity_kind": "productized_service",
            "total_score": 76,
            "personal_fit_score": 74,
            "quadrant": "priority",
            "source_platforms": ["x_buildinpublic"],
            "card_v2_json": {"evidence_tier": "self_reported_revenue"},
        },
    ]

    settings = Settings(enable_push_rerank=False, enable_exploration_slot=False, min_push_score=65)
    ranked = await rerank_candidates_for_push(candidates, None, settings, limit=5)
    assert len(ranked) == 5
    kinds = [r["opportunity_kind"] for r in ranked]
    assert kinds.count("tool_product") == 3
    assert sum(1 for k in kinds if k != "tool_product") == 2


def test_enricher_splits_web_vs_appstore_vs_self_reported() -> None:
    app_proof = build_revenue_proof_summary(
        {
            "source_platform": "appstore_grossing",
            "engagement_meta": {"evidence_subtype": "app_store_revenue", "grossing_rank": 5, "genre": "Productivity"},
        },
        competitor_pricing=[],
        crux_info=None,
    )
    assert app_proof["level"] == "app_store_grossing"
    assert app_proof["has_web_paid_competitor"] is False

    self_proof = build_revenue_proof_summary(
        {
            "source_platform": "x_buildinpublic",
            "engagement_meta": {"evidence_level": "self_reported_revenue", "revenue_hints": ["$3k MRR"]},
        },
        competitor_pricing=[{"domain": "demo.io", "has_paid_tier": True, "prices": ["$19/mo"]}],
        crux_info={"domain": "demo.io", "in_crux": True, "rank": 100000, "bucket_label": "Top 100K"},
    )
    assert self_proof["level"] == "self_reported_verified"


def test_api_filters_by_opportunity_kind_and_evidence_tier() -> None:
    repo = InMemoryRepository()
    repo.create_opportunity(
        {
            "title": "Web PDF Tool",
            "opportunity_kind": "tool_product",
            "category": "早鸟新秀跟进",
            "total_score": 82,
            "scores": {"cold_start_clarity": 28, "monetization_margin": 26, "entry_window": 16, "lightweight_verifiability": 12},
            "card_v2_json": {"evidence_tier": "verified_web_revenue"},
            "source_platforms": ["trustmrr"],
        }
    )
    repo.create_opportunity(
        {
            "title": "Coffee Affiliate Site",
            "opportunity_kind": "content_site",
            "category": "内容/目录变现",
            "total_score": 80,
            "scores": {"revenue_proof": 26, "launch_speed_cost": 20, "replicability": 16, "ceiling_sustainability": 11, "founder_alignment": 7},
            "card_v2_json": {"evidence_tier": "self_reported_revenue"},
            "source_platforms": ["reddit_income"],
        }
    )

    app = create_app(
        settings=Settings(api_token="", scheduler_enabled=False, weekly_digest_enabled=False),
        repository=repo,
    )
    with TestClient(app) as client:
        r_money = client.get("/api/opportunities?kind=money_plays")
        assert r_money.status_code == 200
        assert r_money.json()["total"] == 1
        assert r_money.json()["items"][0]["opportunity_kind"] == "content_site"

        r_ev = client.get("/api/opportunities?evidence_tier=verified_web_revenue")
        assert r_ev.status_code == 200
        assert r_ev.json()["total"] == 1
        assert r_ev.json()["items"][0]["title"] == "Web PDF Tool"


@pytest.mark.asyncio
async def test_triage_circuit_breaker_and_error_diagnosis() -> None:
    from main import _build_outcome_diagnosis
    from pipeline.triage import run_triage

    repo = InMemoryRepository()
    signals = repo.insert_raw_signals(
        [
            {
                "url": f"https://example.com/item-{i}",
                "source_platform": "trustmrr",
                "source_name": "trustmrr_verified_tools",
                "title": f"Item {i}",
                "raw_content": f"Sample content {i}",
            }
            for i in range(12)
        ]
    )

    class FailingLLM:
        def __init__(self) -> None:
            self.calls = 0

        async def chat_json(self, **kwargs):
            self.calls += 1
            raise RuntimeError("Error code: 502 - Upstream access forbidden")

    llm = FailingLLM()
    err_samples: list[str] = []
    settings = Settings(triage_concurrency=1)
    passed, rejected, errors = await run_triage(
        signals,
        repo,
        llm,  # type: ignore[arg-type]
        settings,
        circuit_breaker_threshold=3,
        error_samples_out=err_samples,
    )
    assert passed == []
    assert rejected == 0
    assert errors == 3
    assert llm.calls == 3  # 熔断生效，未继续空耗剩余 9 条
    assert "502" in err_samples[0]
    # 剩余 9 条保持 pending 可直接重跑
    remaining_pending = repo.get_pending_raw_signals(limit=50)
    assert len(remaining_pending) == 9

    diag = _build_outcome_diagnosis(
        {
            "collected": 12,
            "inserted": 12,
            "pending_processed": 12,
            "triage_passed": 0,
            "triage_rejected": 0,
            "triage_errors": 3,
            "triage_error_sample": err_samples[0],
        },
        {},
        duration_seconds=12,
        top_reject_reasons=[],
    )
    assert diag["outcome"] == "failed"
    assert "AI 初筛调用异常" in diag["outcome_label"]
    assert "502" in diag["outcome_detail"]

