from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx

from config.settings import Settings
from db.repository import InMemoryRepository
from pipeline.enricher import enrich_candidate_signal, format_enrichment_for_scorer
from pipeline.scorer import OpportunityCard, _apply_deterministic_card_caps
from scripts.rescan_free_counterparts import apply_rescan_plan, run_rescan_dry_run


def _base_tool_card(
    *,
    scores: dict[str, int] | None = None,
    card_v2_overrides: dict[str, Any] | None = None,
    risks_and_traps: str = "",
) -> dict[str, Any]:
    card_v2: dict[str, Any] = {
        "positioning_contrast": "不是大而全平台，而是单点工具",
        "workflow_steps": {
            "input": "上传 CSV 或文件",
            "free_hook": "免费预览诊断结果",
            "paid_trigger": "$9 点数包或导出",
        },
        "cost_billing_tier": "zero_low_cost",
        "unit_cost_estimate": "<$0.001",
        "evidence_tier": "verified_web_revenue",
        "evidence_tier_note": "Stripe 核验订阅收入",
        "cheapest_free_alternative": "暂无",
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
        "entry_angle_detail": "精准切入单点",
        "cold_start_pack": {
            "search_keywords": ["gsc cannibalization checker"],
            "chrome_hook": "暂不需要插件",
            "launch_play": "SEO + Reddit",
        },
        "honest_red_flag": "细分人群较小",
    }
    if card_v2_overrides:
        card_v2.update(card_v2_overrides)
    return {
        "title": "测试微工具",
        "opportunity_kind": "tool_product",
        "category": "细分场景工具",
        "total_score": 88,
        "scores": scores
        or {
            "cold_start_clarity": 30,
            "monetization_margin": 28,
            "entry_window": 17,
            "lightweight_verifiability": 13,
        },
        "personal_fit_score": 84,
        "personal_fit_breakdown": {
            "skill_fit": 26,
            "channel_fit": 22,
            "time_feasibility": 20,
            "interest_fit": 16,
        },
        "risks_and_traps": risks_and_traps,
        "card_v2": card_v2,
    }


def _base_money_play_card(*, card_v2_overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    card_v2: dict[str, Any] = {
        "positioning_contrast": "不是自建SaaS，而是数字模板资产",
        "evidence_tier": "verified_web_revenue",
        "evidence_tier_note": "Stripe 核验收入",
        "free_ceiling_verdict": "no_good_free",
        "ai_zero_click_risk": "low",
        "money_play": {
            "how_money_flows": "卖模板收钱",
            "who_is_earning": "某站 $2k MRR",
            "first_week_action": "上架 Gumroad",
            "revenue_ceiling": "$1k-$3k/月",
            "biggest_risk": "易被平台免费覆盖",
        },
        "benchmarks": [],
        "entry_angle": "content_affiliate",
        "entry_angle_detail": "模板切口",
        "cold_start_pack": {"search_keywords": ["ebay template"], "chrome_hook": "", "launch_play": "SEO"},
        "honest_red_flag": "竞争大",
    }
    if card_v2_overrides:
        card_v2.update(card_v2_overrides)
    return {
        "title": "平台模板资产",
        "opportunity_kind": "digital_asset",
        "category": "数字资产变现",
        "total_score": 86,
        "scores": {
            "revenue_proof": 26,
            "launch_speed_cost": 22,
            "replicability": 17,
            "ceiling_sustainability": 12,
            "founder_alignment": 9,
        },
        "personal_fit_score": 80,
        "personal_fit_breakdown": {
            "skill_fit": 24,
            "channel_fit": 20,
            "time_feasibility": 20,
            "interest_fit": 16,
        },
        "card_v2": card_v2,
    }


def test_official_native_free_caps_at_45_and_preserves_raw_score() -> None:
    card = OpportunityCard.model_validate(
        _base_tool_card(
            card_v2_overrides={
                "free_counterpart_check": {
                    "official_native_free": True,
                    "official_native_evidence": "eBay 内置免费 AI description generator",
                    "same_form_free_tool": True,
                    "same_form_free_unlimited_or_sufficient": True,
                    "same_form_free_evidence": "ListingGenie 免费",
                    "generic_free_generator_covered": True,
                    "generic_free_generator_evidence": "ChatGPT 免费写文案",
                    "checked_sources_count": 4,
                    "summary": "eBay 官方已内置免费 AI 描述生成器",
                }
            }
        )
    )
    assert card.raw_total_score == 88
    assert card.total_score == 45
    assert card.score_cap_reason == "official_native_free_cap_45"
    assert card.card_v2 is not None and card.card_v2.free_ceiling_verdict == "free_good_enough_kill"
    assert card.scores.monetization_margin == 10
    assert card.quadrant != "priority"
    assert "eBay 官方已内置免费 AI 描述生成器" in card.risks_and_traps

    # 二次调用（模拟 run_deep_scoring 注入 enrichment 后重算）不得覆盖 raw_total_score
    _apply_deterministic_card_caps(card, checked_sources_count=5)
    assert card.raw_total_score == 88
    assert card.total_score == 45
    assert card.score_cap_reason == "official_native_free_cap_45"

    # 非 tool_product（赚钱思路）同样受官方原生免费 45 分硬封顶
    mp = OpportunityCard.model_validate(
        _base_money_play_card(
            card_v2_overrides={
                "free_counterpart_check": {
                    "official_native_free": True,
                    "official_native_evidence": "官方内置免费模板",
                    "checked_sources_count": 3,
                    "summary": "官方原生已免费内置",
                }
            }
        )
    )
    assert mp.raw_total_score == 86
    assert mp.total_score == 45
    assert mp.score_cap_reason == "official_native_free_cap_45"
    assert mp.scores.revenue_proof == 10


def test_same_form_free_tool_caps_at_50_only_when_sufficient() -> None:
    capped = OpportunityCard.model_validate(
        _base_tool_card(
            card_v2_overrides={
                "free_counterpart_check": {
                    "official_native_free": False,
                    "same_form_free_tool": True,
                    "same_form_free_unlimited_or_sufficient": True,
                    "same_form_free_evidence": "mrkeyword.io 免费 GSC CSV 本地分析不注册",
                    "checked_sources_count": 4,
                    "summary": "存在完全同形态免费工具 mrkeyword.io",
                }
            }
        )
    )
    assert capped.raw_total_score == 88
    assert capped.total_score == 50
    assert capped.score_cap_reason == "same_form_free_tool_cap_50"
    assert capped.card_v2 is not None and capped.card_v2.free_ceiling_verdict == "free_good_enough_kill"
    assert capped.quadrant == "niche_fit"

    # 额度不足/有明显限制 -> 不触发 50 分封顶
    not_capped = OpportunityCard.model_validate(
        _base_tool_card(
            card_v2_overrides={
                "free_counterpart_check": {
                    "official_native_free": False,
                    "same_form_free_tool": True,
                    "same_form_free_unlimited_or_sufficient": False,
                    "same_form_free_evidence": "免费版每天仅限 1 次且带大水印",
                    "checked_sources_count": 4,
                    "summary": "免费工具额度极低",
                }
            }
        )
    )
    assert not_capped.total_score == 88
    assert not_capped.raw_total_score == 88
    assert not_capped.score_cap_reason is None


def test_free_core_paid_layer_is_not_capped_and_keeps_paid_wedge_reason() -> None:
    card = OpportunityCard.model_validate(
        _base_tool_card(
            card_v2_overrides={
                "free_ceiling_verdict": "free_core_paid_layer",
                "free_counterpart_check": {
                    "official_native_free": False,
                    "same_form_free_tool": False,
                    "same_form_free_unlimited_or_sufficient": False,
                    "generic_free_generator_covered": False,
                    "paid_layer_wedge": "批量导出与持续监控 API",
                    "paid_layer_cheapest_competitor_price": "$15/月",
                    "checked_sources_count": 4,
                    "summary": "免费仅支持单次体验，批量监控为清晰付费层",
                },
            }
        )
    )
    assert card.total_score == 88
    assert card.raw_total_score == 88
    assert card.score_cap_reason is None
    assert card.scores.monetization_margin == 28
    assert "批量导出与持续监控 API" in card.risks_and_traps
    assert "$15/月" in card.risks_and_traps


def test_not_found_explicit_declaration_and_bundled_revenue_downgrade() -> None:
    card = OpportunityCard.model_validate(
        _base_tool_card(
            card_v2_overrides={
                "free_ceiling_verdict": "no_good_free",
                "free_counterpart_check": {
                    "official_native_free": False,
                    "same_form_free_tool": False,
                    "generic_free_generator_covered": False,
                    "checked_sources_count": 4,
                    "summary": "",
                },
                "revenue_evidence_audit": {
                    "source_caliber": "bundled_or_mixed_unproven",
                    "is_bundled_revenue": True,
                    "bundled_warning": "Qadence 含 15 个 Agent 打包及教练咨询收款",
                    "what_it_proves": "SEO 咨询与套件有付费需求",
                    "what_it_does_not_prove": "不能证明单点蚕食诊断能卖",
                },
            }
        )
    )
    assert card.card_v2 is not None
    assert card.card_v2.evidence_tier == "traffic_or_traction"
    assert "打包收入，切口付费未证" in card.card_v2.evidence_tier_note
    assert card.scores.monetization_margin == 22
    assert card.raw_total_score == 88
    assert card.total_score == 82
    assert "未发现免费对面（已查 4 个来源）" in card.card_v2.free_counterpart_check.summary
    assert "打包收入，切口付费未证" in card.risks_and_traps

    # 成交价/ARR 推算 -> 盈利上限 24 < 自述 MRR 26 < Stripe 30
    arr_card = OpportunityCard.model_validate(
        _base_tool_card(
            card_v2_overrides={
                "revenue_evidence_audit": {
                    "source_caliber": "asking_price_or_arr_inferred",
                    "is_bundled_revenue": False,
                    "what_it_proves": "75 客户成交",
                    "what_it_does_not_prove": "未核验订阅留存",
                }
            }
        )
    )
    assert arr_card.scores.monetization_margin == 24

    self_card = OpportunityCard.model_validate(
        _base_tool_card(
            card_v2_overrides={
                "revenue_evidence_audit": {
                    "source_caliber": "self_reported_mrr",
                    "is_bundled_revenue": False,
                    "what_it_proves": "作者自述 $2k MRR",
                    "what_it_does_not_prove": "未经支付平台核验",
                }
            }
        )
    )
    assert self_card.scores.monetization_margin == 26


def test_enricher_runs_three_free_counterpart_searches_and_formats() -> None:
    seen_queries: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "google.serper.dev" in url:
            body = json.loads(request.content.decode("utf-8"))
            q = body.get("q", "")
            seen_queries.append(q)
            if "official built-in free" in q:
                return httpx.Response(
                    200,
                    json={
                        "organic": [
                            {
                                "title": "eBay AI Description Generator",
                                "link": "https://www.ebay.com/help/ai-desc",
                                "snippet": "Free built-in AI description generator in listing flow",
                            }
                        ]
                    },
                )
            if "free generator" in q:
                return httpx.Response(
                    200,
                    json={
                        "organic": [
                            {
                                "title": "ListingGenie Free",
                                "link": "https://listinggenie.example.com",
                                "snippet": "Free AI listing description generator from photo",
                            }
                        ]
                    },
                )
            if "no watermark" in q:
                return httpx.Response(
                    200,
                    json={
                        "organic": [
                            {
                                "title": "Free Ebay Copy Tool",
                                "link": "https://free-ebay-copy.example.com",
                                "snippet": "100% free online without signup",
                            }
                        ]
                    },
                )
            return httpx.Response(200, json={"organic": []})
        if "suggestqueries.google.com" in url:
            return httpx.Response(200, json=["ebay listing", ["ebay listing ai free"]])
        if "api.github.com" in url:
            return httpx.Response(200, json={"items": []})
        return httpx.Response(200, text="<html><body>100% free online no sign up</body></html>", headers={"content-type": "text/html"})

    async def _run() -> dict[str, Any]:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            return await enrich_candidate_signal(
                {
                    "source_platform": "microns",
                    "title": "eBay Bulk Listing Copy Generator",
                    "raw_content": "Generate eBay listing descriptions from photos",
                },
                "ebay listing description from photo",
                client=client,
                serper_api_key="test-key",
                enable_crux=False,
                enable_pricing_probe=False,
                triage_keywords=["ebay listing generator from photo"],
            )

    res = asyncio.run(_run())
    fcs = res["free_counterpart_search"]
    assert fcs["checked_sources_count"] >= 4
    assert len(fcs["official_native_results"]) == 1
    assert len(fcs["same_form_free_results"]) == 1
    assert len(fcs["generic_generator_results"]) == 1
    assert any("ebay official built-in free" in q.lower() for q in seen_queries)

    prompt_txt = format_enrichment_for_scorer(res)
    assert "免费对面三问前置检索事实" in prompt_txt
    assert "eBay AI Description Generator" in prompt_txt
    assert "ListingGenie Free" in prompt_txt
    assert "未发现免费对面" in prompt_txt


def test_rescan_dry_run_apply_and_budget_guard(tmp_path: Path) -> None:
    repo = InMemoryRepository()
    opp1 = repo.create_opportunity(
        {
            "title": "GSC 蚕食诊断",
            "category": "细分场景工具",
            "total_score": 78,
            "personal_fit_score": 84,
            "quadrant": "priority",
            "scores": {"cold_start_clarity": 28, "monetization_margin": 25, "entry_window": 13, "lightweight_verifiability": 12},
            "target_audience": "SEO 人员",
            "pain_point_summary": "GSC 关键词蚕食检查",
            "monetization_model": "$9",
            "mvp_action": "上传 CSV",
            "acquisition_channel": "SEO",
            "risks_and_traps": "竞争",
            "core_evidence": "Qadence MRR",
            "card_v2_json": _base_tool_card()["card_v2"],
        }
    )
    opp2 = repo.create_opportunity(
        {
            "title": "付费工作流 SaaS",
            "category": "细分场景工具",
            "total_score": 76,
            "personal_fit_score": 80,
            "quadrant": "priority",
            "scores": {"cold_start_clarity": 27, "monetization_margin": 24, "entry_window": 13, "lightweight_verifiability": 12},
            "target_audience": "跨境卖家",
            "pain_point_summary": "批量监控",
            "monetization_model": "$19/月",
            "mvp_action": "MVP",
            "acquisition_channel": "SEO",
            "risks_and_traps": "无",
            "core_evidence": "Stripe verified",
            "card_v2_json": _base_tool_card()["card_v2"],
        }
    )

    class _FakeLLM:
        def __init__(self) -> None:
            self.calls = 0

        @property
        def usage_stats(self) -> dict[str, Any]:
            return {"estimated_cost_usd": self.calls * 0.01}

        async def chat_json(self, **kwargs: Any) -> dict[str, Any]:
            self.calls += 1
            if "GSC" in kwargs["user_prompt"]:
                return {
                    "free_ceiling_verdict": "free_good_enough_kill",
                    "cheapest_free_alternative": "mrkeyword.io 免费版",
                    "free_counterpart_check": {
                        "official_native_free": False,
                        "same_form_free_tool": True,
                        "same_form_free_unlimited_or_sufficient": True,
                        "same_form_free_evidence": "mrkeyword.io 免费 CSV 分析",
                        "generic_free_generator_covered": False,
                        "summary": "存在同形态免费工具 mrkeyword.io",
                    },
                    "revenue_evidence_audit": {
                        "source_caliber": "bundled_or_mixed_unproven",
                        "is_bundled_revenue": True,
                        "bundled_warning": "打包收入，切口付费未证：15 Agent + 咨询",
                        "what_it_proves": "SEO 咨询能收钱",
                        "what_it_does_not_prove": "不能证明单点工具能收钱",
                    },
                    "evidence_tier_note": "打包收入，切口付费未证",
                }
            return {
                "free_ceiling_verdict": "free_core_paid_layer",
                "cheapest_free_alternative": "免费版仅限单次",
                "free_counterpart_check": {
                    "official_native_free": False,
                    "same_form_free_tool": False,
                    "paid_layer_wedge": "批量监控 API",
                    "paid_layer_cheapest_competitor_price": "$19/月",
                    "summary": "批量监控付费层成立",
                },
                "revenue_evidence_audit": {
                    "source_caliber": "stripe_trustmrr_verified_subscription",
                    "is_bundled_revenue": False,
                    "what_it_proves": "纯订阅付费",
                    "what_it_does_not_prove": "留存待验证",
                },
            }

    async def _fake_enrich(sig: dict[str, Any], *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {
            "enrichment_status": "ok",
            "search_provider": "serper",
            "free_counterpart_search": {
                "checked_sources": ["Web搜索(官方原生免费)", "Web搜索(同形态免费工具)", "Web搜索(通用免费生成器)"],
                "checked_sources_count": 3,
                "official_native_results": [],
                "same_form_free_results": [],
                "generic_generator_results": [],
            },
        }

    plan_path = tmp_path / "plan.json"
    report_path = tmp_path / "report.md"
    settings = Settings(daily_budget_usd=5.0)
    fake_llm = _FakeLLM()

    res = asyncio.run(
        run_rescan_dry_run(
            repo,
            settings,
            fake_llm,  # type: ignore[arg-type]
            limit=20,
            concurrency=1,
            plan_out=plan_path,
            report_out=report_path,
            enrich_fn=_fake_enrich,
        )
    )
    # dry-run 不修改数据库
    assert repo.get_opportunity_by_id(opp1["id"])["total_score"] == 78
    assert res["capped_count"] == 1
    assert plan_path.is_file() and report_path.is_file()
    report_txt = report_path.read_text(encoding="utf-8")
    assert "same_form_free_tool_cap_50" in report_txt
    assert "GSC 蚕食诊断" in report_txt

    # apply 从 plan.json 落库，不重复调用 LLM
    calls_before_apply = fake_llm.calls
    applied = apply_rescan_plan(repo, plan_path)
    assert applied["applied"] == 2
    assert applied["capped_applied"] == 1
    assert fake_llm.calls == calls_before_apply

    after1 = repo.get_opportunity_by_id(opp1["id"])
    after2 = repo.get_opportunity_by_id(opp2["id"])
    assert after1["total_score"] == 50
    assert after1["raw_total_score"] == 78
    assert after1["score_cap_reason"] == "same_form_free_tool_cap_50"
    assert after1["quadrant"] == "niche_fit"
    assert after2["total_score"] == 76
    assert after2["score_cap_reason"] is None

    # 排序已按封顶后分数重排
    ranked, _ = repo.list_opportunities(sort_by="composite_score", limit=10)
    assert ranked[0]["id"] == opp2["id"]
    assert ranked[1]["id"] == opp1["id"]

    # 预算保护：max_budget_usd=0.005 应在 1 条后停止
    plan2 = tmp_path / "plan2.json"
    fake_llm2 = _FakeLLM()
    res_budget = asyncio.run(
        run_rescan_dry_run(
            repo,
            Settings(daily_budget_usd=0.005),
            fake_llm2,  # type: ignore[arg-type]
            only_unchecked=False,
            concurrency=1,
            plan_out=plan2,
            enrich_fn=_fake_enrich,
        )
    )
    assert res_budget["meta"]["budget_stopped"] is True
    assert fake_llm2.calls == 1


def test_extract_search_query_prefers_action_keywords_over_symptom_errors() -> None:
    from pipeline.enricher import extract_search_query

    q = extract_search_query(
        {"title": "KDP Cover"},
        "kdp cover issue",
        triage_keywords=[
            "kdp cover size error",
            "kdp cover bleed fix",
            "how to resize pdf cover for kdp",
        ],
    )
    assert q == "kdp cover bleed fix"


def test_search_serper_skips_google_goto_redirects() -> None:
    from pipeline.enricher import _search_serper

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "organic": [
                    {
                        "title": "Redirected Result",
                        "link": "https://www.google.com/goto?url=CAEScgHEIkXX-abc",
                        "snippet": "should be skipped",
                    },
                    {
                        "title": "Real Free Tool",
                        "link": "https://mrkeyword.io/cannibalization",
                        "snippet": "Free GSC CSV analyzer",
                    },
                ]
            },
        )

    async def _run() -> list[dict[str, Any]]:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            return await _search_serper(
                client,
                "gsc cannibalization checker",
                api_key="test-key",
                max_results=3,
            )

    res = asyncio.run(_run())
    assert len(res) == 1
    assert res[0]["url"] == "https://mrkeyword.io/cannibalization"


def test_probed_strong_free_anti_evasion_safeguard() -> None:
    # 1. free_core_paid_layer 但缺失已核实价格（如 "待核"）-> 强制封顶 50
    evaded = OpportunityCard.model_validate(
        _base_tool_card(
            card_v2_overrides={
                "free_ceiling_verdict": "free_core_paid_layer",
                "free_counterpart_check": {
                    "official_native_free": False,
                    "same_form_free_tool": False,
                    "paid_layer_wedge": "批量历史监控",
                    "paid_layer_cheapest_competitor_price": "待核",
                    "checked_sources_count": 5,
                    "summary": "宣称有免费核心但付费层未核实价格",
                },
            }
        )
    )
    _apply_deterministic_card_caps(evaded, has_probed_strong_free=True)
    assert evaded.raw_total_score == 88
    assert evaded.total_score == 50
    assert evaded.score_cap_reason == "same_form_free_tool_cap_50"

    # 2. free_core_paid_layer 且有明确同类付费竞品价（如 "$15/月"）-> 放行不封顶
    legit = OpportunityCard.model_validate(
        _base_tool_card(
            card_v2_overrides={
                "free_ceiling_verdict": "free_core_paid_layer",
                "free_counterpart_check": {
                    "official_native_free": False,
                    "same_form_free_tool": False,
                    "paid_layer_wedge": "批量历史监控与 API",
                    "paid_layer_cheapest_competitor_price": "$15/月",
                    "checked_sources_count": 5,
                    "summary": "付费层有明确同类收费",
                },
            }
        )
    )
    _apply_deterministic_card_caps(legit, has_probed_strong_free=True)
    assert legit.total_score == 88
    assert legit.score_cap_reason is None


def test_probed_strong_free_skips_non_tool_and_off_topic_pages() -> None:
    from pipeline.enricher import has_relevant_probed_strong_free

    # 1. 非 tool_product 即使传入 has_probed_strong_free=True 也不被误封顶
    mp = OpportunityCard.model_validate(
        _base_money_play_card(
            card_v2_overrides={
                "free_ceiling_verdict": "no_good_free",
                "free_counterpart_check": {
                    "official_native_free": False,
                    "same_form_free_tool": False,
                    "checked_sources_count": 5,
                    "summary": "未发现免费对面（已查 5 个来源）",
                },
            }
        )
    )
    _apply_deterministic_card_caps(mp, has_probed_strong_free=True)
    assert mp.total_score == 86
    assert mp.score_cap_reason is None

    # 2. 跑题页面（域名和标题均不含 query 核心词）返回 False
    off_topic_enr = {
        "query": "imessage crm sync",
        "free_alternatives_probed": [
            {"domain": "random-emoji.com", "title": "100% Free Emoji Picker", "is_strong_free": True}
        ],
    }
    assert has_relevant_probed_strong_free(off_topic_enr, opportunity_kind="tool_product") is False

    # 3. 命中核心词且为 tool_product 返回 True；acquire_or_arbitrage 返回 False
    relevant_enr = {
        "query": "gsc cannibalization checker",
        "free_alternatives_probed": [
            {"domain": "mrkeyword.io", "title": "Free GSC Cannibalization Tool", "is_strong_free": True}
        ],
    }
    assert has_relevant_probed_strong_free(relevant_enr, opportunity_kind="tool_product") is True
    assert has_relevant_probed_strong_free(relevant_enr, opportunity_kind="acquire_or_arbitrage") is False
