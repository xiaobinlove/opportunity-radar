from __future__ import annotations

import asyncio
from typing import Any

import httpx
from fastapi.testclient import TestClient

from api.app import create_app
from config.settings import Settings, get_app_version
from db.repository import InMemoryRepository
from pipeline.dedup import DedupCandidate
from pipeline.enricher import (
    build_failed_enrichment_payload,
    build_search_volume_summary,
    extract_candidate_keywords,
    extract_search_query,
    fetch_dataforseo_balance,
    fetch_dataforseo_search_volumes_detailed,
    format_enrichment_for_scorer,
)
from pipeline.notifier import render_markdown_digest
from pipeline.reranker import rerank_candidates_for_push, select_practice_candidates
from pipeline.scorer import (
    OpportunityCard,
    _apply_deterministic_card_caps,
    select_candidates_by_quota,
)
from pipeline.triage import TriageResult, TriagedSignal


def _make_cand(
    *,
    platform: str,
    source_name: str,
    title: str,
    meta: dict[str, Any] | None = None,
) -> DedupCandidate:
    return DedupCandidate(
        triaged=TriagedSignal(
            raw_signal={
                "id": f"sig-{source_name}-{title}",
                "source_platform": platform,
                "source_name": source_name,
                "title": title,
                "url": f"https://example.com/{title}",
                "raw_content": title,
                "engagement_meta": meta or {},
            },
            triage=TriageResult(
                **{
                    "pass": True,
                    "signal_type": "产品化案例",
                    "core_evidence": title,
                    "search_keywords": ["kdp cover resizer"],
                }
            ),
        ),
        embedding=[],
    )


def _base_card_payload(**overrides: Any) -> dict[str, Any]:
    card_v2: dict[str, Any] = {
        "positioning_contrast": "不是泛用编辑器，而是 KDP 封面尺寸出血一键校验器",
        "workflow_steps": {
            "input": "上传封面 PDF",
            "free_hook": "免费检测尺寸与出血",
            "paid_trigger": "$9 一键修复导出",
        },
        "cost_billing_tier": "zero_low_cost",
        "unit_cost_estimate": "<$0.001",
        "evidence_tier": "verified_web_revenue",
        "evidence_tier_note": "TrustMRR 核验",
        "cheapest_free_alternative": "Canva 需手动算出血",
        "free_ceiling_verdict": "free_has_clear_gap",
        "ai_zero_click_risk": "low",
        "founder_gate": {
            "mvp_within_1_week": True,
            "zero_cash_acquisition": True,
            "lightweight_ops": True,
            "creem_friendly": True,
            "violated_rules": [],
        },
        "benchmarks": [],
        "entry_angle": "vertical_niche",
        "entry_angle_detail": "精准解决 KDP 拒稿痛点",
        "cold_start_pack": {
            "search_keywords": ["kdp cover resizer"],
            "chrome_hook": "暂不需要插件",
            "launch_play": "英文长尾 SEO + Reddit KDP 演示",
        },
        "honest_red_flag": "细分人群盘子有限",
    }
    card_v2.update(overrides.pop("card_v2_overrides", {}))
    payload: dict[str, Any] = {
        "title": "KDP 作者封面一键修复",
        "opportunity_kind": "tool_product",
        "category": "细分场景工具",
        "total_score": 90,
        "scores": {
            "cold_start_clarity": 30,
            "monetization_margin": 28,
            "entry_window": 18,
            "lightweight_verifiability": 14,
        },
        "personal_fit_score": 85,
        "personal_fit_breakdown": {
            "skill_fit": 27,
            "channel_fit": 21,
            "time_feasibility": 21,
            "interest_fit": 16,
        },
        "card_v2": card_v2,
    }
    payload.update(overrides)
    return payload


def test_extract_search_query_prefers_triage_keywords_and_strips_mrr_noise() -> None:
    sig = {
        "source_platform": "trustmrr",
        "title": "[TrustMRR] Pishi LLC FZ ($3,200 MRR/mo · Marketing · Stripe Verified)",
        "raw_content": "简介: Automated KDP paperback cover resizer and bleed checker for indie authors.",
    }
    assert extract_search_query(sig, "KDP cover fixer", triage_keywords=["kdp cover resizer"]) == "kdp cover resizer"

    fallback_q = extract_search_query(sig, "KDP cover bleed checker")
    assert "MRR" not in fallback_q
    assert "Stripe" not in fallback_q
    assert "LLC" not in fallback_q
    assert "kdp" in fallback_q.lower()

    kws = extract_candidate_keywords(sig, "KDP cover fixer", triage_keywords=["kdp cover resizer", "kdp bleed checker"])
    assert kws == ["kdp cover resizer", "kdp bleed checker"]


def test_dataforseo_volume_summary_and_cold_start_cap() -> None:
    sv_null = build_search_volume_summary(
        ["obscure ai wrapper"], {"obscure ai wrapper": {"keyword": "obscure ai wrapper", "search_volume": None}}, dataforseo_enabled=True
    )
    assert sv_null["verdict"] == "unverified_null"

    card = OpportunityCard.model_validate(_base_card_payload())
    _apply_deterministic_card_caps(card, search_volume_verdict="unverified_null")
    assert card.scores.cold_start_clarity == 18
    assert card.card_v2 is not None and card.card_v2.search_volume_verdict == "unverified_null"

    sv_high = build_search_volume_summary(
        ["pdf to excel"],
        {"pdf to excel": {"keyword": "pdf to excel", "search_volume": 27100, "cpc": 1.71}},
        dataforseo_enabled=True,
    )
    assert sv_high["verdict"] == "verified_high"
    assert sv_high["max_monthly_volume"] == 27100


def test_four_tier_free_gate_zero_click_and_evidence_total_caps() -> None:
    # v2.6: free_core_paid_layer should NOT be capped (no 22/72 cap when paid layer exists)
    card_paid_layer = OpportunityCard.model_validate(
        _base_card_payload(card_v2_overrides={"free_ceiling_verdict": "free_core_paid_layer"})
    )
    assert card_paid_layer.scores.monetization_margin == 28
    assert card_paid_layer.total_score == 90
    assert card_paid_layer.raw_total_score == 90
    assert card_paid_layer.score_cap_reason is None

    # zero_click_or_adsense_only -> <= 49
    card_zero_click = OpportunityCard.model_validate(
        _base_card_payload(card_v2_overrides={"ai_zero_click_risk": "zero_click_or_adsense_only"})
    )
    assert card_zero_click.total_score <= 49

    # chatgpt_replaceable -> <= 58 and monetization <= 12
    card_gpt = OpportunityCard.model_validate(
        _base_card_payload(card_v2_overrides={"ai_zero_click_risk": "chatgpt_replaceable"})
    )
    assert card_gpt.scores.monetization_margin == 12
    assert card_gpt.total_score <= 58

    # inferred_hypothesis total cap <= 74 (even if other dims maxed out)
    card_inferred = OpportunityCard.model_validate(
        _base_card_payload(
            scores={
                "cold_start_clarity": 35,
                "monetization_margin": 30,
                "entry_window": 20,
                "lightweight_verifiability": 15,
            },
            card_v2_overrides={"evidence_tier": "inferred_hypothesis"},
        )
    )
    assert card_inferred.scores.monetization_margin == 18
    assert card_inferred.total_score == 74


def test_founder_hard_gate_breaks_halo_effect_and_blocks_push() -> None:
    card = OpportunityCard.model_validate(
        _base_card_payload(
            card_v2_overrides={
                "founder_gate": {
                    "mvp_within_1_week": False,
                    "zero_cash_acquisition": False,
                    "lightweight_ops": False,
                    "creem_friendly": True,
                    "violated_rules": ["重数据管线与运维"],
                }
            }
        )
    )
    assert card.personal_fit_score is not None and card.personal_fit_score <= 35
    assert card.quadrant in ("market_only", "skip")

    settings = Settings(enable_push_rerank=False, min_push_personal_fit=50)
    bad_opp = {
        "id": "bad-1",
        "title": "重运维卫星地图告警",
        "total_score": 77,
        "personal_fit_score": 35,
        "quadrant": "market_only",
        "source_platforms": ["trustmrr"],
        "card_v2_json": card.card_v2.model_dump() if card.card_v2 else {},
    }
    good_opp = {
        "id": "good-1",
        "title": "KDP 封面修复",
        "total_score": 73,
        "personal_fit_score": 82,
        "quadrant": "niche_fit",
        "source_platforms": ["trustmrr"],
        "card_v2_json": {"founder_gate": {"mvp_within_1_week": True, "zero_cash_acquisition": True, "lightweight_ops": True, "creem_friendly": True, "violated_rules": []}},
    }
    pushed = asyncio.run(rerank_candidates_for_push([bad_opp, good_opp], None, settings, limit=5))
    assert [o["id"] for o in pushed] == ["good-1"]


def test_quota_enforces_trustmrr_cap_and_protects_self_reported_and_practice() -> None:
    cands: list[DedupCandidate] = []
    # 12 high-MRR TrustMRR items
    for i in range(12):
        cands.append(
            _make_cand(
                platform="trustmrr",
                source_name="trustmrr_verified_tools",
                title=f"tmrr-{i}",
                meta={"mrr_usd": 10000 - i * 100, "evidence_subtype": "verified_web_revenue"},
            )
        )
    # 4 self-reported web items (Reddit Income, HN Revenue, X)
    for i, (plat, sname) in enumerate(
        [
            ("reddit_income", "reddit_income_cases"),
            ("hackernews_revenue", "hackernews_revenue_threads"),
            ("x_buildinpublic", "x_buildinpublic_revenue"),
            ("reddit_income", "reddit_income_cases"),
        ]
    ):
        cands.append(
            _make_cand(
                platform=plat,
                source_name=sname,
                title=f"self-{i}",
                meta={"evidence_subtype": "self_reported_revenue", "likes": 100 - i},
            )
        )
    # 8 community/OSS items
    for i in range(8):
        cands.append(
            _make_cand(
                platform="reddit" if i % 2 == 0 else "github",
                source_name="reddit_pain_points" if i % 2 == 0 else "github_trending_ai_tools",
                title=f"comm-{i}",
                meta={"stars_today": 200 - i * 10},
            )
        )
    # 4 appstore items
    for i in range(4):
        cands.append(
            _make_cand(
                platform="appstore_grossing",
                source_name="appstore_grossing_tools",
                title=f"app-{i}",
                meta={"grossing_rank": i + 1, "evidence_subtype": "app_store_revenue"},
            )
        )

    selected = select_candidates_by_quota(cands, 15)
    assert len(selected) == 15
    tmrr_cnt = sum(1 for c in selected if c.triaged.raw_signal["source_platform"] == "trustmrr")
    self_cnt = sum(
        1
        for c in selected
        if c.triaged.raw_signal["source_platform"] in ("reddit_income", "hackernews_revenue", "x_buildinpublic")
    )
    comm_cnt = sum(
        1
        for c in selected
        if c.triaged.raw_signal["source_platform"] in ("reddit", "github")
    )
    app_cnt = sum(1 for c in selected if c.triaged.raw_signal["source_platform"] == "appstore_grossing")

    assert tmrr_cnt <= 4  # <= 27% cap!
    assert self_cnt >= 3  # self-reported protected!
    assert comm_cnt >= 6  # >= 40% practice track!
    assert app_cnt <= 2


def test_practice_tier_selection_and_dual_markdown_digest() -> None:
    pool = [
        {
            "id": "p1",
            "title": "YouTube 字幕提取单点工具",
            "category": "细分场景工具",
            "total_score": 64,
            "personal_fit_score": 78,
            "scores": {"cold_start_clarity": 22, "monetization_margin": 18, "entry_window": 12, "lightweight_verifiability": 12},
            "source_platforms": ["github"],
            "card_v2_json": {
                "positioning_contrast": "不是剪辑软件，而是免登录导出字幕的轻工具",
                "free_ceiling_verdict": "free_has_clear_gap",
                "founder_gate": {"mvp_within_1_week": True, "zero_cash_acquisition": True, "lightweight_ops": True, "creem_friendly": True, "violated_rules": []},
                "practice_readiness": {"one_week_mvp": "Next.js + Whisper 3天上线", "paywall_design": "$9 买断 100 次", "zero_cash_channel": "英文长尾 SEO"},
            },
        },
        {
            "id": "p2",
            "title": "重运维多平台反爬监控",
            "category": "细分场景工具",
            "total_score": 68,
            "personal_fit_score": 40,
            "source_platforms": ["trustmrr"],
            "card_v2_json": {
                "founder_gate": {"mvp_within_1_week": False, "zero_cash_acquisition": False, "lightweight_ops": False, "creem_friendly": True, "violated_rules": ["重运维"]},
            },
        },
    ]
    picked = select_practice_candidates(pool, limit=3, min_fit_score=55)
    assert [x["id"] for x in picked] == ["p1"]
    assert picked[0]["push_tier"] == "practice"

    md = render_markdown_digest([], practice_opportunities=picked)
    assert "练手档候选" in md
    assert "YouTube 字幕提取单点工具" in md
    assert "Next.js + Whisper 3天上线" in md


def test_enrichment_toggle_api_and_dynamic_health_version() -> None:
    repo = InMemoryRepository()
    settings = Settings(
        dataforseo_login="demo_login_123456",
        dataforseo_password="secret_password",
        enable_dataforseo=False,
        scheduler_enabled=False,
        api_token="",
    )
    app = create_app(settings=settings, repository=repo)
    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["version"] == get_app_version()

        res_get = client.get("/api/enrichment")
        assert res_get.status_code == 200
        data = res_get.json()
        assert data["enable_dataforseo"] is False
        assert data["dataforseo_configured"] is True

        res_patch = client.patch("/api/enrichment", json={"enable_dataforseo": True})
        assert res_patch.status_code == 200
        assert res_patch.json()["enable_dataforseo"] is True
        saved = repo.get_app_setting("enrichment")
        assert saved is not None and saved["value_json"]["enable_dataforseo"] is True


def test_dataforseo_balance_guard_and_fail_closed_degraded_cap() -> None:
    async def _handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/appendix/user_data" in url:
            return httpx.Response(
                200,
                json={"status_code": 20000, "cost": 0, "tasks": [{"result": [{"money": {"balance": 0.05}}]}]},
            )
        return httpx.Response(
            200,
            json={"status_code": 40200, "status_message": "Payment Required.", "cost": 0},
        )

    async def _run():
        transport = httpx.MockTransport(_handler)
        async with httpx.AsyncClient(transport=transport) as client:
            bal = await fetch_dataforseo_balance(login="demo", password="pw", client=client)
            det = await fetch_dataforseo_search_volumes_detailed(
                ["kdp cover resizer"], login="demo", password="pw", client=client
            )
            return bal, det

    bal, det = asyncio.run(_run())
    assert bal["ok"] is True
    assert bal["balance_usd"] == 0.05
    assert bal["balance_status"] == "exhausted"
    assert det["ok"] is False
    assert det["error_reason"] == "insufficient_balance"

    # Build fail-closed search volume summary and verify cold_start <= 18 cap still fires!
    sv_err = build_search_volume_summary(
        ["kdp cover resizer"],
        None,
        dataforseo_enabled=True,
        dataforseo_error="insufficient_balance",
        dataforseo_error_detail="余额仅剩 $0.05",
    )
    assert sv_err["provider"] == "dataforseo_error"
    assert sv_err["verdict"] == "unverified_degraded"

    card = OpportunityCard.model_validate(_base_card_payload())
    _apply_deterministic_card_caps(card, search_volume_verdict="unverified_degraded")
    assert card.scores.cold_start_clarity == 18
    assert card.card_v2 is not None and card.card_v2.search_volume_verdict == "unverified_degraded"


def test_enrichment_failure_is_fail_visible_and_capped_below_money_tier() -> None:
    failed_payload = build_failed_enrichment_payload(
        {"source_platform": "trustmrr", "title": "Demo Tool"},
        "ConnectTimeout: serper unreachable",
        triage_keywords=["demo tool"],
        dataforseo_enabled=True,
    )
    assert failed_payload["enrichment_status"] == "failed"
    assert "ConnectTimeout" in failed_payload["enrichment_error"]
    prompt_block = format_enrichment_for_scorer(failed_payload)
    assert "fail-closed" in prompt_block

    card = OpportunityCard.model_validate(_base_card_payload())
    _apply_deterministic_card_caps(card, enrichment_status="failed")
    assert card.scores.cold_start_clarity == 18
    assert card.total_score <= 69  # Blocked from entering >=70 Money Tier!
    assert card.card_v2 is not None and card.card_v2.enrichment_status == "failed"
