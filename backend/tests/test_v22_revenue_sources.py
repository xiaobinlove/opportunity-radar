from __future__ import annotations

import gzip
from pathlib import Path

import httpx
import pytest

from collectors import build_collector
from collectors.crux_service import diff_crux_breakouts, is_blocked_crux_page
from collectors.v2_collectors import (
    AppStoreGrossingCollector,
    CruxBreakoutCollector,
    MicronsCollector,
    TrustMRRCollector,
)
from config.settings import GlobalSourceConfig, Settings, SourceConfig
from pipeline.dedup import DedupCandidate
from pipeline.enricher import (
    build_revenue_proof_summary,
    enrich_candidate_signal,
    format_enrichment_for_scorer,
    format_structured_signal_meta,
)
from pipeline.reranker import rerank_candidates_for_push
from pipeline.scorer import _engagement_priority
from pipeline.triage import TriageResult, TriagedSignal


def _make_source(name: str, platform: str, params: dict | None = None) -> SourceConfig:
    return SourceConfig(
        name=name,
        platform=platform,
        collector="api_rss",
        enabled=True,
        params=params or {},
    )


def _gzip_crux_csv(rows: list[tuple[str, int]]) -> bytes:
    lines = ["origin,rank"] + [f"{origin},{rank}" for origin, rank in rows]
    return gzip.compress("\n".join(lines).encode("utf-8"))


@pytest.mark.asyncio
async def test_trustmrr_v22_usd_units_filters_anonymous_and_enriches_md(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_queries: list[dict[str, str]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith("https://trustmrr.com/api/v1/startups"):
            captured_queries.append(dict(request.url.params))
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "name": "Anonymous startup",
                            "slug": "stealth-company-1",
                            "website": None,
                            "category": "SaaS",
                            "revenue": {"mrr": 9500, "last30Days": 11000, "total": 90000},
                        },
                        {
                            "name": "CryptoBet",
                            "slug": "cryptobet",
                            "website": "https://cryptobet.io",
                            "category": "crypto-web3",
                            "revenue": {"mrr": 5000, "last30Days": 6000, "total": 30000},
                        },
                        {
                            "name": "SubMagic Studio",
                            "slug": "submagic-studio",
                            "website": "https://submagic.studio",
                            "category": "ai",
                            "description": "Auto captions for short videos",
                            "paymentProvider": "stripe",
                            "growth30d": 28.4,
                            "onSale": False,
                            "revenue": {
                                "mrr": 14200.5,
                                "last30Days": 16800.0,
                                "total": 210000.0,
                            },
                        },
                    ],
                    "meta": {"hasMore": False},
                },
            )
        if url == "https://trustmrr.com/startup/submagic-studio.md":
            return httpx.Response(
                200,
                text=(
                    "# SubMagic Studio\n"
                    "- Description: AI subtitle and caption tool for creators\n"
                    "- Founder: Jane Doe\n"
                    "- X followers: 3,200\n"
                    "- Verified payment provider API source: Stripe (API key)\n"
                    "- Customers: 640\n"
                    "| Last 30 days | $16,800 |\n"
                    "| Last 12 months | $180,000 |\n"
                    "| All time | $210,000 |\n"
                ),
            )
        if url.startswith("https://submagic.studio"):
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text="<html><head><title>SubMagic Studio</title></head><body>Plans start at $19/mo and $49/mo.</body></html>",
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    orig_client = httpx.AsyncClient

    def mock_client(*args, **kwargs):
        kwargs["transport"] = transport
        return orig_client(*args, **kwargs)

    monkeypatch.setattr("collectors.v2_collectors.httpx.AsyncClient", mock_client)

    collector = TrustMRRCollector(
        _make_source(
            "trustmrr_verified_tools",
            "trustmrr",
            params={
                "min_mrr_usd": 1000,
                "max_mrr_usd": 50000,
                "rate_limit_seconds": 0,
                "detail_enrich_limit": 5,
            },
        ),
        GlobalSourceConfig(),
        Settings(trustmrr_token="tmrr-test"),
    )
    signals = await collector.collect()
    assert len(signals) == 1
    assert captured_queries[0]["minMrr"] == "1000"
    assert captured_queries[0]["maxMrr"] == "50000"

    sig = signals[0]
    assert sig.engagement_meta["mrr_usd"] == 14200.5
    assert sig.engagement_meta["revenue_30d_usd"] == 16800.0
    assert sig.engagement_meta["revenue_12m_usd"] == 180000.0
    assert sig.engagement_meta["customers"] == 640
    assert "$19/mo" in sig.engagement_meta["pricing_hints"]
    assert "$14,200.50/月" in sig.raw_content
    assert "官网首页摘要" in sig.raw_content


@pytest.mark.asyncio
async def test_microns_collector_parses_revenue_and_filters_low_arr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    list_html = """
    <html><body>
      <a href="/startup-listings/ai-pdf-invoice-extractor">AI PDF Invoice Extractor</a>
      <a href="/startup-listings/zero-rev-newsletter">Newsletter</a>
    </body></html>
    """
    good_detail_html = """
    <html><body>
      <h1>AI PDF Invoice Extractor</h1>
      <div>Micro-SaaS</div>
      <div>Extract line items from PDF invoices to CSV in one click.</div>
      <div>$24,000</div><div>Asking Price</div>
      <div>$9,600</div><div>ARR</div>
      <div>84</div><div>Customers</div>
      <div>2025</div><div>Launched</div>
      <div>Business Model</div><div>Monthly Subscription ($19/mo)</div>
      <div>Target Audience</div><div>Small agencies and bookkeepers.</div>
      <div>Competitors</div><div>Docparser, Rossum</div>
      <div>Tech Stack</div><div>Next.js, Python, Stripe</div>
      <div>Growth Opportunity</div><div>Rank for PDF to CSV long-tail keywords.</div>
    </body></html>
    """
    bad_detail_html = """
    <html><body>
      <h1>Weekly AI Digest</h1>
      <div>Newsletter</div>
      <div>$12,000</div><div>ARR</div>
      <div>500</div><div>Customers</div>
    </body></html>
    """

    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "online-businesses" in url:
            return httpx.Response(200, text=list_html)
        if "ai-pdf-invoice-extractor" in url:
            return httpx.Response(200, text=good_detail_html)
        if "zero-rev-newsletter" in url:
            return httpx.Response(200, text=bad_detail_html)
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    orig_client = httpx.AsyncClient

    def mock_client(*args, **kwargs):
        kwargs["transport"] = transport
        return orig_client(*args, **kwargs)

    monkeypatch.setattr("collectors.v2_collectors.httpx.AsyncClient", mock_client)

    src = _make_source(
        "microns_profitable_microsaas",
        "microns",
        params={
            "target_pages": ["https://www.microns.io/online-businesses-and-startups-for-sale"],
            "min_arr_usd": 500,
        },
    )
    collector = build_collector(src, GlobalSourceConfig(), Settings())
    assert isinstance(collector, MicronsCollector)
    signals = await collector.collect()
    assert len(signals) == 1
    sig = signals[0]
    assert sig.source_platform == "microns"
    assert sig.engagement_meta["evidence_level"] == "verified_revenue"
    assert sig.engagement_meta["arr_usd"] == 9600.0
    assert sig.engagement_meta["mrr_usd"] == 800.0
    assert sig.engagement_meta["customers"] == 84
    assert "Docparser" in sig.raw_content


@pytest.mark.asyncio
async def test_appstore_grossing_collector_filters_giants_and_remotes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rss_json = {
        "feed": {
            "entry": [
                {
                    "im:name": {"label": "ChatGPT"},
                    "im:artist": {"label": "OpenAI"},
                    "id": {"label": "https://apps.apple.com/us/app/chatgpt/id1", "attributes": {"im:id": "1"}},
                    "im:price": {"label": "Get"},
                    "summary": {"label": "AI chat"},
                },
                {
                    "im:name": {"label": "TV Remote - Universal Control"},
                    "im:artist": {"label": "Remote Co"},
                    "id": {"label": "https://apps.apple.com/us/app/remote/id2", "attributes": {"im:id": "2"}},
                    "im:price": {"label": "Get"},
                    "summary": {"label": "Control your TV"},
                },
                {
                    "im:name": {"label": "Invoice Simple: Receipt Maker"},
                    "im:artist": {"label": "Invoice Simple Inc"},
                    "id": {"label": "https://apps.apple.com/us/app/invoice-simple/id3", "attributes": {"im:id": "3"}},
                    "im:price": {"label": "Get"},
                    "summary": {"label": "Create invoices in seconds."},
                },
            ]
        }
    }
    lookup_json = {
        "results": [
            {
                "trackId": 3,
                "averageUserRating": 4.82,
                "userRatingCount": 42500,
                "releaseDate": "2020-05-01T00:00:00Z",
                "sellerName": "Invoice Simple Inc",
                "formattedPrice": "Free",
                "trackViewUrl": "https://apps.apple.com/us/app/invoice-simple/id3",
                "description": "Fast invoice and estimate maker. Pro starts at $9.99/mo or $89.99/year.",
            }
        ]
    }

    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "topgrossingapplications" in url:
            return httpx.Response(200, json=rss_json)
        if "itunes.apple.com/lookup" in url:
            return httpx.Response(200, json=lookup_json)
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    orig_client = httpx.AsyncClient

    def mock_client(*args, **kwargs):
        kwargs["transport"] = transport
        return orig_client(*args, **kwargs)

    monkeypatch.setattr("collectors.v2_collectors.httpx.AsyncClient", mock_client)

    src = _make_source(
        "appstore_grossing_tools",
        "appstore_grossing",
        params={"genre_ids": [6007], "max_items": 5, "min_rating_count": 100},
    )
    collector = build_collector(src, GlobalSourceConfig(), Settings())
    assert isinstance(collector, AppStoreGrossingCollector)
    signals = await collector.collect()
    assert len(signals) == 1
    sig = signals[0]
    assert sig.engagement_meta["evidence_level"] == "verified_revenue"
    assert sig.engagement_meta["grossing_rank"] == 3
    assert sig.engagement_meta["rating_count"] == 42500
    assert "$9.99/mo" in sig.engagement_meta["pricing_hints"]


@pytest.mark.asyncio
async def test_crux_blocks_adult_and_piracy_domains(tmp_path: Path) -> None:
    prev_gz = _gzip_crux_csv([("https://steadytool.io", 50000)])
    curr_gz = _gzip_crux_csv(
        [
            ("https://malayalamsexvideo.guru", 10000),
            ("https://y2mateconverter.com", 10000),
            ("https://pdfmergerpro.io", 50000),
        ]
    )
    (tmp_path / "202610.csv.gz").write_bytes(prev_gz)
    (tmp_path / "202611.csv.gz").write_bytes(curr_gz)

    diff = await diff_crux_breakouts("202610.csv.gz", "202611.csv.gz", cache_dir=tmp_path)
    domains = [item["domain"] for item in diff["items"]]
    assert "pdfmergerpro.io" in domains
    assert "malayalamsexvideo.guru" not in domains
    assert "y2mateconverter.com" not in domains
    assert is_blocked_crux_page("Just a moment... Enable JavaScript and cookies to continue") is True
    assert is_blocked_crux_page("A clean SaaS landing page for PDF splitting and merging with $9/mo pro pricing and instant exports.") is False


@pytest.mark.asyncio
async def test_enricher_competitor_pricing_and_revenue_proof(tmp_path: Path) -> None:
    (tmp_path / "current.csv.gz").write_bytes(
        _gzip_crux_csv([("https://paidcompetitor.io", 50000)])
    )

    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "suggestqueries.google.com" in url:
            return httpx.Response(200, json=["q", ["pdf table extractor online"]])
        if "api.github.com" in url:
            return httpx.Response(200, json={"items": []})
        if "google.serper.dev" in url:
            return httpx.Response(
                200,
                json={
                    "organic": [
                        {
                            "title": "PaidCompetitor — PDF Table Extractor",
                            "link": "https://paidcompetitor.io/",
                            "snippet": "Export PDF tables to Excel. Pro plan $19/mo.",
                        }
                    ]
                },
            )
        if "paidcompetitor.io" in url:
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text="<html><body>Pro plan $19/mo, Business $49/mo. Free tier available.</body></html>",
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        enrichment = await enrich_candidate_signal(
            {
                "title": "Need a PDF table extractor",
                "url": "https://reddit.com/r/excel/comments/abc",
                "engagement_meta": {"score": 45},
            },
            "Need reliable PDF table extractor to Excel",
            client=client,
            serper_api_key="serper-test",
            enable_crux=True,
            crux_cache_dir=str(tmp_path),
        )

    assert enrichment["revenue_proof"]["level"] == "pricing_plus_traffic"
    assert enrichment["revenue_proof"]["paid_competitor_count"] == 1
    assert "$19/mo" in enrichment["revenue_proof"]["sample_prices"]
    rendered = format_enrichment_for_scorer(enrichment)
    assert "竞品收入与付费墙核验结论" in rendered
    assert "paidcompetitor.io" in rendered

    meta_line = format_structured_signal_meta({"mrr_usd": 4200, "customers": 120, "evidence_level": "verified_revenue"})
    assert "月MRR($)=4200" in meta_line
    assert "付费客户数=120" in meta_line


@pytest.mark.asyncio
async def test_reranker_prioritizes_verified_revenue_and_caps_pure_oss() -> None:
    candidates = [
        {
            "id": "oss-1",
            "title": "OSS Tool 1",
            "total_score": 76,
            "personal_fit_score": 75,
            "quadrant": "priority",
            "opportunity_track": "oss_workflow",
            "source_platforms": ["github_search"],
            "card_v2_json": {"evidence_tier": "traffic_or_traction"},
        },
        {
            "id": "oss-2",
            "title": "OSS Tool 2",
            "total_score": 75,
            "personal_fit_score": 74,
            "quadrant": "priority",
            "opportunity_track": "oss_workflow",
            "source_platforms": ["github"],
            "card_v2_json": {"evidence_tier": "traffic_or_traction"},
        },
        {
            "id": "oss-3",
            "title": "OSS Tool 3",
            "total_score": 74,
            "personal_fit_score": 74,
            "quadrant": "priority",
            "opportunity_track": "oss_workflow",
            "source_platforms": ["github_search"],
            "card_v2_json": {"evidence_tier": "inferred_hypothesis"},
        },
        {
            "id": "rev-1",
            "title": "Verified MRR Tool",
            "total_score": 72,
            "personal_fit_score": 72,
            "quadrant": "priority",
            "opportunity_track": "early_bird",
            "source_platforms": ["trustmrr"],
            "card_v2_json": {"evidence_tier": "verified_revenue"},
            "enrichment_json": {"revenue_proof": {"level": "verified_direct", "summary": "MRR $8,500/月"}},
        },
        {
            "id": "app-1",
            "title": "Grossing App Web Clone",
            "total_score": 71,
            "personal_fit_score": 71,
            "quadrant": "priority",
            "opportunity_track": "rising_wave",
            "source_platforms": ["appstore_grossing"],
            "card_v2_json": {"evidence_tier": "verified_revenue"},
        },
    ]

    settings = Settings(enable_push_rerank=False, enable_exploration_slot=False, min_push_score=65)
    ranked = await rerank_candidates_for_push(candidates, None, settings, limit=4)
    ids = [item["id"] for item in ranked]
    assert ids[0] == "rev-1"
    assert "app-1" in ids[:2]
    oss_in_top = [i for i in ids if i.startswith("oss-")]
    assert len(oss_in_top) <= 2


def test_scorer_engagement_priority_prefers_verified_revenue() -> None:
    rev_cand = DedupCandidate(
        triaged=TriagedSignal(
            raw_signal={
                "id": "1",
                "engagement_meta": {"evidence_level": "verified_revenue", "mrr_usd": 3200},
            },
            triage=TriageResult(**{"pass": True, "signal_type": "产品化案例", "core_evidence": "MRR $3,200"}),
        ),
        embedding=[],
    )
    gh_cand = DedupCandidate(
        triaged=TriagedSignal(
            raw_signal={
                "id": "2",
                "engagement_meta": {"evidence_level": "demand_signal", "stars_today": 950},
            },
            triage=TriageResult(**{"pass": True, "signal_type": "开源生态红利", "core_evidence": "950 stars"}),
        ),
        embedding=[],
    )
    assert _engagement_priority(rev_cand) > _engagement_priority(gh_cand)
