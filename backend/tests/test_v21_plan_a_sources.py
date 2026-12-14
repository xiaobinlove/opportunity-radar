from __future__ import annotations

import gzip
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from agents.researcher import WebResearcher
from collectors.community_collector import ProductHuntCollector
from collectors.crux_service import (
    _CRUX_MEM_CACHE,
    diff_crux_breakouts,
    lookup_crux_rank,
    normalize_domain,
    parse_crux_csv_gz,
)
from collectors.v2_collectors import (
    CruxBreakoutCollector,
    GitHubSearchCollector,
    TrustMRRCollector,
)
from config.settings import GlobalSourceConfig, Settings, SourceConfig
from pipeline.enricher import enrich_candidate_signal, format_enrichment_for_scorer


def _make_source(name: str, platform: str, collector: str = "api_rss", params: dict | None = None) -> SourceConfig:
    return SourceConfig(
        name=name,
        platform=platform,
        collector=collector,
        role="demand",
        enabled=True,
        description="test",
        params=params or {},
    )


def _gzip_crux_csv(rows: list[tuple[str, int]]) -> bytes:
    lines = ["origin,rank"] + [f"{origin},{rank}" for origin, rank in rows]
    return gzip.compress("\n".join(lines).encode("utf-8"))


@pytest.mark.asyncio
async def test_trustmrr_collector_official_api_cents_conversion(monkeypatch: pytest.MonkeyPatch) -> None:
    captured_params: dict = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        if "trustmrr.com/api/v1/startups" in str(request.url):
            captured_params.update(dict(request.url.params))
            assert request.headers.get("Authorization") == "Bearer tmrr-secret"
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "name": "TinyPDF Studio",
                            "slug": "tinypdf-studio",
                            "website": "https://tinypdf.studio",
                            "category": "PDF Tools",
                            "description": "Compress and split PDFs in browser",
                            "paymentProvider": "stripe",
                            "onSale": True,
                            "askingPrice": 25000,
                            "growth30d": 32,
                            "foundedDate": "2026-06-01T00:00:00Z",
                            "revenue": {
                                "mrr": 1800,
                                "last30Days": 2100,
                                "total": 9500,
                            },
                        }
                    ],
                    "meta": {"hasMore": False},
                },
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
            params={"min_mrr_cents": 50000, "max_mrr_cents": 1000000, "min_growth": 0.05},
        ),
        GlobalSourceConfig(),
        Settings(trustmrr_token="tmrr-secret"),
    )
    signals = await collector.collect()
    assert len(signals) == 1
    assert captured_params["minMrr"] == "500"
    assert captured_params["maxMrr"] == "10000"
    sig = signals[0]
    assert str(sig.url) == "https://tinypdf.studio/"
    assert sig.engagement_meta["evidence_level"] == "verified_revenue"
    assert sig.engagement_meta["mrr_usd"] == 1800.0
    assert sig.engagement_meta["asking_price_usd"] == 25000.0
    assert sig.engagement_meta["on_sale"] is True
    assert sig.engagement_meta["survivorship_bias_warning"] is True
    assert "$1,800.00/月" in sig.raw_content
    assert "挂牌出售中" in sig.raw_content


@pytest.mark.asyncio
async def test_trustmrr_collector_zero_key_falls_back_to_web(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_collect = AsyncMock(return_value=[])
    monkeypatch.setattr("collectors.v2_collectors.WebCollector.collect", mock_collect)

    collector = TrustMRRCollector(
        _make_source(
            "trustmrr_verified_tools",
            "trustmrr",
            params={"target_pages": ["https://trustmrr.com/"]},
        ),
        GlobalSourceConfig(),
        Settings(trustmrr_token=""),
    )
    res = await collector.collect()
    assert res == []
    mock_collect.assert_awaited_once()


@pytest.mark.asyncio
async def test_producthunt_collector_graphql_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v2/api/graphql"
        assert request.headers.get("Authorization") == "Bearer ph-token"
        return httpx.Response(
            200,
            json={
                "data": {
                    "posts": {
                        "edges": [
                            {
                                "node": {
                                    "id": "1",
                                    "name": "ClipScribe",
                                    "tagline": "Auto subtitles for tutorials",
                                    "description": "Convert tutorial videos into step-by-step docs.",
                                    "url": "https://www.producthunt.com/posts/clipscribe",
                                    "website": "https://clipscribe.app",
                                    "votesCount": 145,
                                    "commentsCount": 18,
                                    "createdAt": "2026-12-12T10:00:00Z",
                                    "topics": {"edges": [{"node": {"name": "Productivity"}}]},
                                }
                            },
                            {
                                "node": {
                                    "id": "2",
                                    "name": "LowVote",
                                    "tagline": "Skip me",
                                    "url": "https://www.producthunt.com/posts/low",
                                    "website": "https://low.app",
                                    "votesCount": 5,
                                    "commentsCount": 0,
                                    "createdAt": "2026-12-12T10:00:00Z",
                                    "topics": {"edges": []},
                                }
                            },
                        ]
                    }
                }
            },
        )

    transport = httpx.MockTransport(handler)
    orig_client = httpx.AsyncClient

    def mock_client(*args, **kwargs):
        kwargs["transport"] = transport
        return orig_client(*args, **kwargs)

    monkeypatch.setattr("collectors.community_collector.httpx.AsyncClient", mock_client)

    collector = ProductHuntCollector(
        _make_source("producthunt_daily_launches", "producthunt", params={"min_votes": 50}),
        GlobalSourceConfig(),
        Settings(producthunt_token="ph-token"),
    )
    signals = await collector.collect()
    assert len(signals) == 1
    assert str(signals[0].url) == "https://clipscribe.app/"
    assert signals[0].engagement_meta["evidence_level"] == "discovery_signal"
    assert signals[0].engagement_meta["votes_not_revenue"] is True
    assert "严禁当作付费收入证据" in signals[0].raw_content

    # When GraphQL fails, falls back cleanly to Atom XML
    async def fallback_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v2/api/graphql":
            return httpx.Response(500, text="error")
        return httpx.Response(
            200,
            text="""<?xml version="1.0" encoding="UTF-8"?>
            <feed xmlns="http://www.w3.org/2005/Atom">
              <entry>
                <title>FallbackTool</title>
                <link href="https://www.producthunt.com/posts/fallbacktool"/>
                <summary>Simple PDF fixer</summary>
              </entry>
            </feed>""",
        )

    fallback_transport = httpx.MockTransport(fallback_handler)

    def mock_fallback_client(*args, **kwargs):
        kwargs["transport"] = fallback_transport
        return orig_client(*args, **kwargs)

    monkeypatch.setattr("collectors.community_collector.httpx.AsyncClient", mock_fallback_client)
    fallback_signals = await collector.collect()
    assert len(fallback_signals) == 1
    assert fallback_signals[0].title == "[PH] FallbackTool"
    assert fallback_signals[0].engagement_meta["evidence_level"] == "discovery_signal"


@pytest.mark.asyncio
async def test_github_search_collector_velocity_and_license_check(monkeypatch: pytest.MonkeyPatch) -> None:
    created_5d_ago = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()

    async def handler(request: httpx.Request) -> httpx.Response:
        if "api.github.com" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "full_name": "indie/mit-pdf-tool",
                            "html_url": "https://github.com/indie/mit-pdf-tool",
                            "description": "Fast PDF merger",
                            "stargazers_count": 250,
                            "forks_count": 20,
                            "created_at": created_5d_ago,
                            "default_branch": "main",
                            "language": "TypeScript",
                            "topics": ["pdf", "converter"],
                            "homepage": "https://mitpdf.dev",
                            "license": {"spdx_id": "MIT"},
                            "owner": {"login": "indie"},
                        },
                        {
                            "full_name": "copyleft/agpl-remover",
                            "html_url": "https://github.com/copyleft/agpl-remover",
                            "description": "Watermark remover",
                            "stargazers_count": 150,
                            "forks_count": 10,
                            "created_at": created_5d_ago,
                            "default_branch": "main",
                            "language": "Python",
                            "topics": ["image-processing"],
                            "homepage": "",
                            "license": {"spdx_id": "AGPL-3.0"},
                            "owner": {"login": "copyleft"},
                        },
                    ]
                },
            )
        return httpx.Response(200, text="# Readme\nQuick CLI usage")

    transport = httpx.MockTransport(handler)
    orig_client = httpx.AsyncClient

    def mock_client(*args, **kwargs):
        kwargs["transport"] = transport
        return orig_client(*args, **kwargs)

    monkeypatch.setattr("collectors.v2_collectors.httpx.AsyncClient", mock_client)

    collector = GitHubSearchCollector(
        _make_source(
            "github_breakout_tools",
            "github_search",
            params={"query_groups": ["topic:pdf"], "max_queries": 1},
        ),
        GlobalSourceConfig(),
        Settings(github_token=""),
    )
    signals = await collector.collect()
    assert len(signals) == 2

    mit_sig = next(s for s in signals if "mit-pdf-tool" in s.title)
    agpl_sig = next(s for s in signals if "agpl-remover" in s.title)
    assert mit_sig.engagement_meta["commercial_license_risk"] is False
    assert mit_sig.engagement_meta["stars_per_day"] >= 45.0
    assert agpl_sig.engagement_meta["commercial_license_risk"] is True
    assert "商业授权风险" in agpl_sig.raw_content
    assert agpl_sig.engagement_meta["evidence_level"] == "demand_signal"


@pytest.mark.asyncio
async def test_crux_service_and_breakout_collector(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _CRUX_MEM_CACHE.clear()
    assert normalize_domain("https://www.TinyWow.com/pdf?x=1") == "tinywow.com"

    prev_gz = _gzip_crux_csv(
        [
            ("https://google.com", 1),
            ("https://oldpdf.io", 500000),
            ("https://slowblog.example", 50000),
        ]
    )
    curr_gz = _gzip_crux_csv(
        [
            ("https://google.com", 1),
            ("https://oldpdf.io", 100000),
            ("https://newimagecompress.app", 100000),
            ("https://randomnews.example", 50000),
        ]
    )
    (tmp_path / "202610.csv.gz").write_bytes(prev_gz)
    (tmp_path / "202611.csv.gz").write_bytes(curr_gz)
    (tmp_path / "current.csv.gz").write_bytes(curr_gz)

    parsed = parse_crux_csv_gz(curr_gz)
    assert parsed["oldpdf.io"] == 100000

    rank_hit = await lookup_crux_rank("https://www.newimagecompress.app/demo", cache_dir=tmp_path)
    assert rank_hit is not None
    assert rank_hit["in_crux"] is True
    assert rank_hit["rank"] == 100000

    rank_miss = await lookup_crux_rank("https://brandnewsite.dev", cache_dir=tmp_path)
    assert rank_miss is not None
    assert rank_miss["in_crux"] is False
    assert rank_miss["rank"] is None

    diff = await diff_crux_breakouts("202610.csv.gz", "202611.csv.gz", cache_dir=tmp_path)
    domains = [item["domain"] for item in diff["items"]]
    assert "newimagecompress.app" in domains
    assert "oldpdf.io" in domains
    assert "google.com" not in domains
    assert "randomnews.example" not in domains

    # Test CruxBreakoutCollector using mocked github directory listing + Jina
    async def handler(request: httpx.Request) -> httpx.Response:
        if "contents/data/global" in str(request.url):
            return httpx.Response(
                200,
                json=[{"name": "202610.csv.gz"}, {"name": "202611.csv.gz"}],
            )
        if "r.jina.ai" in str(request.url):
            return httpx.Response(200, text="Compress PNG and JPG online for free.")
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    orig_client = httpx.AsyncClient

    def mock_client(*args, **kwargs):
        kwargs["transport"] = transport
        return orig_client(*args, **kwargs)

    monkeypatch.setattr("collectors.crux_service.httpx.AsyncClient", mock_client)
    monkeypatch.setattr("collectors.v2_collectors.httpx.AsyncClient", mock_client)

    collector = CruxBreakoutCollector(
        _make_source("crux_monthly_breakouts", "crux_breakouts", params={"enrich_jina_limit": 2}),
        GlobalSourceConfig(),
        Settings(crux_cache_dir=str(tmp_path)),
    )
    signals = await collector.collect()
    assert len(signals) == 2
    assert all(s.engagement_meta["evidence_level"] == "traffic_estimate" for s in signals)
    assert any("newimagecompress.app" in s.title for s in signals)


@pytest.mark.asyncio
async def test_enricher_and_researcher_use_serper_and_crux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _CRUX_MEM_CACHE.clear()
    (tmp_path / "current.csv.gz").write_bytes(
        _gzip_crux_csv([("https://pdftiny.com", 50000)])
    )

    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "google.serper.dev" in url:
            assert request.headers.get("X-API-KEY") == "serper-key"
            return httpx.Response(
                200,
                json={
                    "organic": [
                        {
                            "title": "Smallpdf Pricing",
                            "link": "https://smallpdf.com/pricing",
                            "snippet": "$12/mo PDF converter",
                        }
                    ]
                },
            )
        if "suggestqueries.google.com" in url:
            return httpx.Response(200, json=["pdf splitter", ["pdf splitter free"]])
        if "api.github.com/search" in url:
            return httpx.Response(200, json={"items": []})
        if "r.jina.ai" in url:
            return httpx.Response(200, text="Pricing starts at $12/month.")
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        enrichment = await enrich_candidate_signal(
            {
                "title": "pdftiny.com PDF splitter online",
                "url": "https://pdftiny.com/split",
                "raw_content": "Split large PDF files online fast.",
                "engagement_meta": {"website": "https://pdftiny.com"},
            },
            core_evidence="pdf splitter online",
            client=client,
            serper_api_key="serper-key",
            enable_crux=True,
            crux_cache_dir=str(tmp_path),
        )

    assert enrichment["verified"] is True
    assert enrichment["search_provider"] == "serper"
    assert enrichment["crux_traffic"]["rank"] == 50000
    assert enrichment["market_competitors"][0]["url"] == "https://smallpdf.com/pricing"
    prompt_block = format_enrichment_for_scorer(enrichment)
    assert "Google CrUX 全球流量核验" in prompt_block
    assert "50,000" in prompt_block

    # WebResearcher prioritizes serper_jina when serper_api_key is configured
    orig_client = httpx.AsyncClient

    def mock_client(*args, **kwargs):
        kwargs["transport"] = transport
        return orig_client(*args, **kwargs)

    monkeypatch.setattr("agents.researcher.httpx.AsyncClient", mock_client)
    researcher = WebResearcher(Settings(serper_api_key="serper-key"))
    evidences = await researcher.research_queries(["pdf splitter pricing"], max_total_sources=2)
    assert len(evidences) == 1
    assert evidences[0].provider == "serper_jina"
    assert evidences[0].url == "https://smallpdf.com/pricing"
