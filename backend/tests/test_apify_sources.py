from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import pytest

from collectors.apify_collector import ApifyCollector
from config.settings import GlobalSourceConfig, Settings, SourceConfig, load_sources_config


def test_sources_yaml_g2_upwork_xiaohongshu_config() -> None:
    cfg = load_sources_config()
    by_name = {s.name: s for s in cfg.sources}

    g2 = by_name["g2_b2b_dislikes"]
    assert g2.enabled is False
    assert g2.params["apify_actor"] == "themineworks/g2-reviews-scraper"
    assert g2.params["max_star_rating"] == 3
    assert g2.params["rotation_batch_size"] == 1
    assert g2.params["actor_input"]["maxReviewsPerProduct"] == 20
    assert g2.params["actor_input"]["includeReviewInsights"] is False
    assert len(g2.params["actor_input"]["productUrls"]) >= 2

    g2_collector = ApifyCollector(g2, GlobalSourceConfig(max_items_per_source=40), Settings())
    g2_input = g2_collector._build_actor_input(ordinal=1)
    assert len(g2_input["productUrls"]) == 1

    upwork = by_name["upwork_productizable_jobs"]
    assert upwork.enabled is False
    assert upwork.params["apify_actor"] == "first-penguin/upwork-jobs-scraper"
    assert upwork.params["actor_input"]["keywords"] == ["Shopify QA", "n8n automation"]
    assert upwork.params["actor_input"]["maxResults"] == 10
    assert upwork.params["actor_input"]["maxResultsPerSearch"] == 5
    assert upwork.params["actor_input"]["enrichDetails"] is False

    xhs = by_name["xiaohongshu_info_gap"]
    assert xhs.enabled is False
    assert xhs.params["apify_actor"] == "unitbytes/rednote-xiaohongshu-search-scraper"
    assert xhs.params["actor_input"]["keywords"] == ["跨境电商对账", "独立站客服工具"]
    assert xhs.params["actor_input"]["maxItems"] == 10
    assert xhs.params["actor_input"]["sort"] == "time_descending"
    assert xhs.params["actor_input"]["enrichDetails"] is False


def test_g2_reviews_normalization_and_missing_rating_guard() -> None:
    src = SourceConfig(
        name="g2_b2b_dislikes",
        platform="g2",
        collector="apify",
        params={
            "apify_actor": "themineworks/g2-reviews-scraper",
            "hard_max_items": 10,
            "max_star_rating": 3,
            "min_review_chars": 40,
            "actor_input": {
                "productUrls": ["https://www.g2.com/products/quickbooks-online/reviews"],
                "maxReviewsPerProduct": 10,
                "includeReviewInsights": False,
            },
        },
    )
    collector = ApifyCollector(src, GlobalSourceConfig(max_items_per_source=40), Settings())
    actor_input = collector._build_actor_input()
    assert actor_input["maxReviewsPerProduct"] == 10
    assert "maxItems" not in actor_input

    # 4-star review filtered out
    assert (
        collector._normalize_item(
            {
                "review_id": 1001,
                "product_slug": "quickbooks-online",
                "product_name": "QuickBooks Online",
                "review_title": "Good overall",
                "rating": 4,
                "cons": "Reporting could be slightly faster for multi-entity consolidation.",
            }
        )
        is None
    )

    # Missing rating must NOT be treated as a bad review
    assert (
        collector._normalize_item(
            {
                "review_id": 1002,
                "product_slug": "quickbooks-online",
                "product_name": "QuickBooks Online",
                "review_title": "No rating row",
                "rating": None,
                "cons": "Reconciliation export fails whenever we have more than 500 transactions.",
            }
        )
        is None
    )

    # Valid <= 3 star review without explicit URL builds G2 product URL + review_id
    sig = collector._normalize_item(
        {
            "review_id": 8354937,
            "product_slug": "quickbooks-online",
            "product_name": "QuickBooks Online",
            "review_title": "Bank feed breaks and multi-currency sync is painful",
            "rating": 2.5,
            "pros": "Accountants already know the UI.",
            "cons": "Multi-currency reconciliation breaks every month and requires manual CSV fixes.",
            "reviewer_name": "Alex M.",
            "reviewer_job_title": "Controller",
            "company_size_band": "Small-Business (50 or fewer emp.)",
            "review_date": "Jul 25, 2025",
        }
    )
    assert sig is not None
    assert str(sig.url) == "https://www.g2.com/products/quickbooks-online/reviews?review_id=8354937"
    assert "[g2 2.5★] QuickBooks Online:" in sig.title
    assert sig.author == "Alex M."
    assert "Dislikes (Cons): Multi-currency reconciliation breaks" in sig.raw_content
    assert "Reviewer Role: Controller" in sig.raw_content
    assert sig.engagement_meta["rating"] == 2.5
    assert sig.published_at == datetime(2025, 7, 25, tzinfo=timezone.utc)


def test_upwork_jobs_normalization_budget_separation_and_missing_fields() -> None:
    src = SourceConfig(
        name="upwork_productizable_jobs",
        platform="upwork",
        collector="apify",
        params={
            "apify_actor": "first-penguin/upwork-jobs-scraper",
            "hard_max_items": 10,
            "min_review_chars": 30,
            "actor_input": {
                "keywords": ["Shopify QA", "n8n automation"],
                "maxResults": 10,
                "maxResultsPerSearch": 5,
                "enrichDetails": False,
            },
        },
    )
    collector = ApifyCollector(src, GlobalSourceConfig(max_items_per_source=40), Settings())
    actor_input = collector._build_actor_input()
    assert actor_input["maxResults"] == 10
    assert actor_input["maxResultsPerSearch"] == 5
    assert "maxItems" not in actor_input

    # Fixed price job
    fixed_sig = collector._normalize_item(
        {
            "status": "ok",
            "title": "Build automated Shopify QA checkout regression suite",
            "description": "Need a Playwright + GitHub Actions QA bot checking cart, discount codes and checkout daily.",
            "jobType": "fixed",
            "budgetFixed": 1500,
            "hourlyMin": None,
            "hourlyMax": None,
            "currency": "USD",
            "experienceLevel": "intermediate",
            "skills": ["Shopify", "Playwright", "QA Automation"],
            "proposals": 6,
            "clientCountry": "United States",
            "clientTotalSpent": 24000,
            "clientRating": 4.9,
            "paymentVerified": True,
            "postedAt": "2026-12-07T14:30:00Z",
            "url": "https://www.upwork.com/jobs/~01abc",
        }
    )
    assert fixed_sig is not None
    assert fixed_sig.engagement_meta["budget_fixed"] == 1500
    assert "hourly_min" not in fixed_sig.engagement_meta
    assert "Fixed Budget: USD 1500" in fixed_sig.raw_content
    assert fixed_sig.published_at == datetime(2026, 12, 7, 14, 30, tzinfo=timezone.utc)

    # Hourly job
    hourly_sig = collector._normalize_item(
        {
            "title": "n8n workflow engineer for CRM sync",
            "description": "Looking for someone to automate HubSpot to Slack and billing reconciliation via n8n.",
            "jobType": "hourly",
            "budgetFixed": None,
            "hourlyMin": 35,
            "hourlyMax": 60,
            "currency": "USD",
            "url": "https://www.upwork.com/jobs/~02def",
        }
    )
    assert hourly_sig is not None
    assert "budget_fixed" not in hourly_sig.engagement_meta
    assert hourly_sig.engagement_meta["hourly_min"] == 35
    assert hourly_sig.engagement_meta["hourly_max"] == 60
    assert "Hourly Rate: USD 35-60/hr" in hourly_sig.raw_content

    # Missing budget & missing postedAt must NOT fabricate 0 or current timestamp
    no_budget_sig = collector._normalize_item(
        {
            "title": "Shopify store QA audit",
            "description": "Need an ongoing QA engineer to audit theme updates before peak sales.",
            "url": "https://www.upwork.com/jobs/~03ghi",
        }
    )
    assert no_budget_sig is not None
    assert "budget_fixed" not in no_budget_sig.engagement_meta
    assert "hourly_min" not in no_budget_sig.engagement_meta
    assert "hourly_max" not in no_budget_sig.engagement_meta
    assert "Budget" not in no_budget_sig.raw_content
    assert no_budget_sig.published_at is None


def test_xiaohongshu_search_summary_normalization_and_missing_fields() -> None:
    src = SourceConfig(
        name="xiaohongshu_info_gap",
        platform="xiaohongshu",
        collector="apify",
        params={
            "apify_actor": "unitbytes/rednote-xiaohongshu-search-scraper",
            "hard_max_items": 10,
            "actor_input": {
                "keywords": ["跨境电商对账", "独立站客服工具"],
                "maxItems": 10,
                "sort": "time_descending",
                "enrichDetails": False,
            },
        },
    )
    collector = ApifyCollector(src, GlobalSourceConfig(max_items_per_source=40), Settings())

    # Full summary item
    sig = collector._normalize_item(
        {
            "id": "6753f1a2000000001e01a2b3",
            "url": "https://www.xiaohongshu.com/explore/6753f1a2000000001e01a2b3",
            "title": "亚马逊+独立站多店铺对账太崩溃，求好用工具",
            "desc": "每月财务对账都要手动导 5 个表格，有没有自动匹配手续费和退款的工具？",
            "likedCount": 128,
            "collectedCount": 94,
            "commentCount": 31,
            "sharedCount": 12,
            "tags": ["跨境电商", "财务对账"],
            "author": {"id": "u1", "nickname": "出海财务小王"},
            "publishedAt": "2026-12-06T09:15:00Z",
        }
    )
    assert sig is not None
    assert sig.author == "出海财务小王"
    assert sig.engagement_meta["likedCount"] == 128
    assert sig.engagement_meta["collectedCount"] == 94
    assert sig.engagement_meta["commentCount"] == 31
    assert "每月财务对账都要手动导" in sig.raw_content
    assert sig.published_at == datetime(2026, 12, 6, 9, 15, tzinfo=timezone.utc)

    # Summary-only item with missing desc and missing engagement metrics: leave empty, never fabricate 0
    sparse_sig = collector._normalize_item(
        {
            "id": "6753f1a2000000001e01a2b4",
            "rednoteUrl": "https://www.xiaohongshu.com/explore/6753f1a2000000001e01a2b4",
            "title": "独立站客服工单老漏单怎么办",
        }
    )
    assert sparse_sig is not None
    assert str(sparse_sig.url) == "https://www.xiaohongshu.com/explore/6753f1a2000000001e01a2b4"
    assert "likedCount" not in sparse_sig.engagement_meta
    assert "collectedCount" not in sparse_sig.engagement_meta
    assert "commentCount" not in sparse_sig.engagement_meta
    assert sparse_sig.author is None
    assert sparse_sig.published_at is None


@pytest.mark.asyncio
async def test_apify_collector_empty_and_error_handling() -> None:
    src = SourceConfig(
        name="g2_b2b_dislikes",
        platform="g2",
        collector="apify",
        params={"apify_actor": "themineworks/g2-reviews-scraper"},
    )
    collector = ApifyCollector(src, GlobalSourceConfig(max_items_per_source=40), Settings(apify_api_token="test-token"))

    with patch.object(ApifyCollector, "_run_actor", new=AsyncMock(return_value=[])):
        res = await collector.collect()
        assert res == []

    with patch.object(
        ApifyCollector, "_run_actor", new=AsyncMock(side_effect=RuntimeError("Apify 502 Bad Gateway"))
    ):
        with pytest.raises(RuntimeError, match="502"):
            await collector.collect()
