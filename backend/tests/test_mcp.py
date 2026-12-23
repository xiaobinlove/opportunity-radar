from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from config.settings import Settings
from db.repository import InMemoryRepository
from pipeline.scorer import CardV2, OpportunityCard, OpportunityScores, PersonalFitScores

MCP_HEADERS_BASE = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


class DeterministicFakeLLM:
    """离线可控假 LLM：根据关键词生成可复现向量，并支持模拟 Scorer 返回完整 OpportunityCard。"""

    def __init__(self, *, score_override: dict[str, Any] | None = None, fail_score: bool = False):
        self.score_override = score_override
        self.fail_score = fail_score
        self.score_calls: int = 0
        self.embed_calls: list[str] = []

    async def embed(self, text: str) -> list[float]:
        self.embed_calls.append(text)
        low = text.lower()
        # 构造 4 个正交桶，便于精确测试高相似度合并 vs 独立新建
        vec = [0.0] * 16
        if "invoice" in low or "pdf" in low:
            vec[0] = 1.0
        elif "shopify" in low or "refund" in low:
            vec[1] = 1.0
        elif "podcast" in low or "transcript" in low:
            vec[2] = 1.0
        else:
            vec[3] = 1.0
        return vec

    async def chat_json(self, **kwargs: Any) -> dict[str, Any]:
        self.score_calls += 1
        if self.fail_score:
            raise RuntimeError("simulated llm failure")
        if self.score_override is not None:
            return dict(self.score_override)
        card = OpportunityCard(
            title="AI Invoice PDF Cleaner（Scorer 精评）",
            opportunity_kind="tool_product",
            category="细分场景工具",
            opportunity_track="early_bird",
            total_score=86,
            scores=OpportunityScores(
                cold_start_clarity=30,
                monetization_margin=26,
                entry_window=17,
                lightweight_verifiability=13,
            ),
            personal_fit_score=88,
            personal_fit_breakdown=PersonalFitScores(
                skill_fit=30,
                channel_fit=22,
                time_feasibility=18,
                interest_fit=18,
            ),
            personal_fit_reason="完全契合独立全栈与自动化工具背景",
            quadrant="priority",
            target_audience="跨境独立开发者与小微财务",
            pain_point_summary="多币种发票 PDF 整理与报销归档耗时极高",
            monetization_model="$19/mo 订阅",
            mvp_action="一周内上线 PDF 拖拽解析 + CSV 导出 Web 工具",
            acquisition_channel="Reddit r/freelance + SEO 长尾词",
            risks_and_traps="需避免与大型会计软件正面竞争",
            tags=["invoice", "pdf", "automation"],
            card_v2=CardV2(
                positioning_contrast="比全功能会计软件轻量 10 倍，专注多币种 PDF 发票自动清洗",
                evidence_tier="self_reported_revenue",
                evidence_tier_note="多位自由职业者反馈愿为月省 5 小时付费",
                cheapest_free_alternative="手动复制粘贴到 Google Sheets",
                free_ceiling_verdict="free_has_clear_gap",
            ),
        )
        return card.model_dump()


class FakeNotifier:
    def __init__(self) -> None:
        self.sent_cards: list[dict[str, Any]] = []

    async def send_single_opportunity_card(self, opp: dict[str, Any]) -> int | None:
        self.sent_cards.append(opp)
        return 987654


def _seed_repo() -> InMemoryRepository:
    repo = InMemoryRepository()
    opp1 = repo.create_opportunity(
        {
            "title": "跨境发票 PDF 自动提取与归档工具",
            "category": "Micro-SaaS",
            "opportunity_kind": "tool_product",
            "opportunity_track": "early_bird",
            "total_score": 84,
            "personal_fit_score": 82,
            "quadrant": "priority",
            "scores": {"pain_intensity": 22, "willingness_to_pay": 20},
            "target_audience": "自由职业者与小微电商",
            "pain_point_summary": "每月手动整理多币种 PDF 发票非常耗时",
            "monetization_model": "$15/月订阅",
            "mvp_action": "提供 PDF 上传自动结构化导出 Excel",
            "acquisition_channel": "SEO + Reddit",
            "risks_and_traps": "OCR 准确率与税务字段差异",
            "tags": ["invoice", "pdf"],
            "core_evidence": "Users complain about invoice PDF reconciliation every month",
            "evidence_urls": [
                {
                    "platform": "reddit",
                    "url": "https://reddit.com/r/freelance/1",
                    "title": "Need invoice pdf tool",
                    "seen_at": "2026-12-20T00:00:00+00:00",
                }
            ],
            "source_platforms": ["reddit"],
            "mention_count": 2,
            "embedding": [1.0] + [0.0] * 15,
            "card_v2_json": {
                "evidence_tier": "self_reported_revenue",
                "honest_red_flag": "需要做好多语言税单解析",
            },
        }
    )
    opp2 = repo.create_opportunity(
        {
            "title": "Shopify 退款争议自动化举证服务",
            "category": "E-commerce",
            "opportunity_kind": "productized_service",
            "opportunity_track": "rising_wave",
            "total_score": 76,
            "personal_fit_score": 65,
            "quadrant": "market_only",
            "scores": {"pain_intensity": 20},
            "target_audience": "Shopify DTC 卖家",
            "pain_point_summary": "恶意退单举证流程繁琐导致高拒付损失",
            "monetization_model": "按单抽成 15%",
            "mvp_action": "手动代处理 + 模板自动化",
            "acquisition_channel": "Shopify 社群",
            "risks_and_traps": "强依赖支付网关规则",
            "tags": ["shopify", "chargeback"],
            "core_evidence": "Shopify merchants losing thousands to friendly fraud",
            "evidence_urls": [],
            "source_platforms": ["shopify"],
            "mention_count": 1,
            "embedding": [0.0, 1.0] + [0.0] * 14,
            "card_v2_json": {"evidence_tier": "verified_web_revenue"},
        }
    )
    repo.create_opportunity_report(
        {
            "opportunity_id": opp1["id"],
            "verdict": "强烈建议验证",
            "executive_summary": "痛点高频刚需，适合一周上线 MVP。",
            "competitors_json": [{"name": "Docparser"}],
            "positioning_md": "聚焦跨境自由职业者轻量报销",
            "mvp_blueprint_md": "Day1-7 路线图",
            "gtm_assets_json": {"seo_keywords": ["invoice pdf to csv"]},
            "citations_json": [],
            "estimated_cost_usd": 0.08,
        }
    )
    theme = repo.create_problem_theme(
        {
            "title": "中小微财务自动化与发票整理",
            "summary": "跨平台高频出现的发票与票据结构化需求",
            "category": "Micro-SaaS",
            "status": "accelerating",
            "is_watched": True,
            "watch_notes": "重点跟踪",
            "evidence_count": 3,
            "opportunity_count": 1,
            "source_platforms": ["reddit"],
            "paid_evidence_count": 1,
            "recent_7d_count": 2,
            "evidence_score": 78,
            "avg_opportunity_score": 84,
            "max_personal_fit_score": 82,
            "theme_score": 82,
            "centroid_embedding": [1.0] + [0.0] * 15,
        }
    )
    repo.set_opportunity_theme_id(opp1["id"], theme["id"])
    repo.upsert_app_setting(
        "founder_profile",
        {
            "skills": ["Python", "Next.js", "AI Agents"],
            "channels_assets": ["SEO", "X"],
            "weekly_hours": 15,
            "target_mrr_usd": 3000,
            "preferred_models": ["Micro-SaaS", "Web Tool"],
            "hard_exclusions": ["重线下交付"],
            "bio_notes": "独立全栈开发者",
        },
    )
    repo.upsert_preference_profile(
        {
            "profile_key": "default",
            "summary_md": "偏好高频小工具与明确付费痛点",
            "preferred_patterns": ["单点自动化"],
            "rejected_patterns": ["纯内容资讯"],
            "suggested_blacklist": [],
            "sample_counts": {"starred": 3, "dismissed": 2},
        }
    )
    # 挂到 repo 属性方便测试取用
    repo._seed_ids = {"opp1": opp1["id"], "opp2": opp2["id"], "theme1": theme["id"]}  # type: ignore[attr-defined]
    return repo


def _mcp_rpc(
    client: TestClient,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    token: str | None = "secret-mcp-token",
    path: str = "/mcp",
    req_id: int = 1,
    use_api_key_header: bool = False,
):
    headers = dict(MCP_HEADERS_BASE)
    if token is not None:
        if use_api_key_header:
            headers["X-API-Key"] = token
        else:
            headers["Authorization"] = f"Bearer {token}"
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        body["params"] = params
    return client.post(path, headers=headers, json=body, follow_redirects=False)


def _extract_tool_json(resp_json: dict[str, Any]) -> dict[str, Any]:
    assert "result" in resp_json, resp_json
    result = resp_json["result"]
    assert result.get("isError") is False, result
    if isinstance(result.get("structuredContent"), dict):
        return result["structuredContent"]
    content = result.get("content") or []
    assert content and content[0].get("type") == "text", result
    return json.loads(content[0]["text"])


def test_mcp_fail_closed_and_token_auth():
    repo = _seed_repo()
    # 1) MCP_API_TOKEN 为空时 fail-closed 返回 503
    disabled_app = create_app(
        settings=Settings(api_token="admin-token", mcp_api_token=""),
        repository=repo,
        enable_scheduler=False,
    )
    with TestClient(disabled_app) as client:
        health = client.get("/health").json()
        assert health["mcp"] == {"enabled": False, "path": "/mcp"}
        r = _mcp_rpc(client, "tools/list", token="anything")
        assert r.status_code == 503

    # 2) 配置 MCP_API_TOKEN 后校验 Bearer 与 X-API-Key，且与 API_TOKEN 隔离
    enabled_app = create_app(
        settings=Settings(api_token="admin-token", mcp_api_token="secret-mcp-token"),
        repository=repo,
        enable_scheduler=False,
    )
    with TestClient(enabled_app) as client:
        health = client.get("/health").json()
        assert health["mcp"] == {"enabled": True, "path": "/mcp"}

        # 缺失 Token -> 401
        r_no = _mcp_rpc(client, "tools/list", token=None)
        assert r_no.status_code == 401
        assert "Bearer" in r_no.headers.get("www-authenticate", "")

        # 用管理端 API_TOKEN 访问 MCP -> 401（隔离验证）
        r_wrong = _mcp_rpc(client, "tools/list", token="admin-token")
        assert r_wrong.status_code == 401

        # 正确 Bearer Token -> 200（无 307 重定向，兼容 /mcp 与 /mcp/）
        r_ok = _mcp_rpc(client, "tools/list", token="secret-mcp-token", path="/mcp")
        assert r_ok.status_code == 200
        tools = {t["name"] for t in r_ok.json()["result"]["tools"]}
        assert tools == {
            "list_opportunities",
            "search_opportunities",
            "get_opportunity",
            "get_opportunity_reports",
            "list_themes",
            "get_theme",
            "get_radar_context",
            "add_opportunity",
            "update_opportunity",
        }

        # 正确 X-API-Key 访问 /mcp/ -> 200
        r_slash = _mcp_rpc(
            client,
            "initialize",
            params={
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "codex", "version": "1.0"},
            },
            token="secret-mcp-token",
            path="/mcp/",
            use_api_key_header=True,
        )
        assert r_slash.status_code == 200
        assert r_slash.json()["result"]["serverInfo"]["name"] == "opportunity-radar"


def test_mcp_read_tools_resources_and_prompt():
    repo = _seed_repo()
    seed_ids = repo._seed_ids  # type: ignore[attr-defined]
    fake_llm = DeterministicFakeLLM()
    app = create_app(
        settings=Settings(api_token="admin-token", mcp_api_token="secret-mcp-token"),
        repository=repo,
        enable_scheduler=False,
        mcp_llm_client_factory=lambda _cfg: fake_llm,
    )

    with TestClient(app) as client:
        # 1. list_opportunities 分层摘要（不含 card_v2_json 与 embedding）
        r_list = _mcp_rpc(
            client,
            "tools/call",
            {"name": "list_opportunities", "arguments": {"min_score": 80, "limit": 5}},
        )
        data = _extract_tool_json(r_list.json())
        assert data["total"] == 1
        item = data["items"][0]
        assert item["id"] == seed_ids["opp1"]
        assert item["evidence_tier"] == "self_reported_revenue"
        assert "card_v2_json" not in item
        assert "embedding" not in item

        # 2. list_opportunities 支持 money_plays 过滤
        r_mp = _mcp_rpc(
            client,
            "tools/call",
            {"name": "list_opportunities", "arguments": {"kind": "money_plays"}},
        )
        mp_data = _extract_tool_json(r_mp.json())
        assert mp_data["total"] == 1
        assert mp_data["items"][0]["id"] == seed_ids["opp2"]

        # 3. search_opportunities 语义搜索
        r_search = _mcp_rpc(
            client,
            "tools/call",
            {
                "name": "search_opportunities",
                "arguments": {"q": "invoice pdf extraction tool", "threshold": 0.8},
            },
        )
        search_data = _extract_tool_json(r_search.json())
        assert search_data["total"] == 1
        assert search_data["items"][0]["id"] == seed_ids["opp1"]
        assert search_data["items"][0]["similarity"] >= 0.99

        # 4. get_opportunity 返回完整详情（含 card_v2_json、研报摘要与主题）
        r_detail = _mcp_rpc(
            client,
            "tools/call",
            {"name": "get_opportunity", "arguments": {"opportunity_id": seed_ids["opp1"]}},
        )
        detail = _extract_tool_json(r_detail.json())
        assert detail["card_v2_json"]["evidence_tier"] == "self_reported_revenue"
        assert detail["latest_report_summary"]["verdict"] == "强烈建议验证"
        assert detail["theme"]["id"] == seed_ids["theme1"]
        assert "embedding" not in detail

        # 5. get_opportunity_reports 读取完整研报
        r_reports = _mcp_rpc(
            client,
            "tools/call",
            {
                "name": "get_opportunity_reports",
                "arguments": {"opportunity_id": seed_ids["opp1"]},
            },
        )
        reports_data = _extract_tool_json(r_reports.json())
        assert reports_data["total"] == 1
        assert reports_data["items"][0]["mvp_blueprint_md"] == "Day1-7 路线图"

        # 6. list_themes & get_theme
        r_themes = _mcp_rpc(
            client,
            "tools/call",
            {"name": "list_themes", "arguments": {"watched_only": True}},
        )
        themes_data = _extract_tool_json(r_themes.json())
        assert themes_data["total"] == 1
        assert themes_data["items"][0]["id"] == seed_ids["theme1"]

        r_theme = _mcp_rpc(
            client,
            "tools/call",
            {"name": "get_theme", "arguments": {"theme_id": seed_ids["theme1"]}},
        )
        theme_detail = _extract_tool_json(r_theme.json())
        assert theme_detail["id"] == seed_ids["theme1"]
        assert len(theme_detail["opportunities"]) == 1
        assert "evidence_breakdown" in theme_detail

        # 7. get_radar_context
        r_ctx = _mcp_rpc(
            client,
            "tools/call",
            {"name": "get_radar_context", "arguments": {"days": 7}},
        )
        ctx = _extract_tool_json(r_ctx.json())
        assert "Python" in ctx["founder_profile"]["skills"]
        assert ctx["preference_profile"]["profile_key"] == "default"
        assert ctx["dashboard_summary"]["total_opportunities"] == 2

        # 8. Resources & Prompt
        r_res_list = _mcp_rpc(client, "resources/list")
        uris = {r["uri"] for r in r_res_list.json()["result"]["resources"]}
        assert {"radar://founder-profile", "radar://radar-summary"} <= uris

        r_res_read = _mcp_rpc(
            client, "resources/read", {"uri": "radar://founder-profile"}
        )
        res_payload = json.loads(r_res_read.json()["result"]["contents"][0]["text"])
        assert "Python" in res_payload["founder_profile"]["skills"]

        r_prompt = _mcp_rpc(
            client,
            "prompts/get",
            {
                "name": "add_opportunity_guide",
                "arguments": {"raw_idea": "播客自动剪辑工具", "source_client": "claude"},
            },
        )
        prompt_text = r_prompt.json()["result"]["messages"][0]["content"]["text"]
        assert "播客自动剪辑工具" in prompt_text
        assert "claude" in prompt_text


def test_mcp_add_dedup_force_create_auto_score_and_update():
    repo = _seed_repo()
    seed_ids = repo._seed_ids  # type: ignore[attr-defined]
    fake_llm = DeterministicFakeLLM()
    fake_notifier = FakeNotifier()

    app = create_app(
        settings=Settings(
            api_token="admin-token",
            mcp_api_token="secret-mcp-token",
            daily_budget_usd=2.0,
        ),
        repository=repo,
        enable_scheduler=False,
        mcp_llm_client_factory=lambda _cfg: fake_llm,
        mcp_notifier_factory=lambda _cfg: fake_notifier,
    )

    with TestClient(app) as client:
        # 1. 极简直写创建全新机会（仅 title + pain_point_summary），默认 0 分、personal_fit_score=null、unscored、source:claude 标签
        r_new = _mcp_rpc(
            client,
            "tools/call",
            {
                "name": "add_opportunity",
                "arguments": {
                    "title": "Podcast Transcript SEO Repurposer",
                    "pain_point_summary": "播客创作者很难把长音频快速转成带时间戳的 SEO 博客文章",
                    "source_client": "claude",
                    "evidence_urls": ["https://example.com/podcast-pain"],
                },
            },
        )
        created = _extract_tool_json(r_new.json())
        assert created["action"] == "created"
        assert created["auto_scored"] is False
        assert created["telegram_notified"] is False
        opp = created["opportunity"]
        assert opp["total_score"] == 0
        assert "personal_fit_score" not in opp  # compact=true 省略 null 字段
        assert opp["unscored"] is True
        assert opp["user_feedback"] == "unreviewed"
        assert "source:claude" in opp["tags"]
        assert "unscored" in opp["tags"]
        assert "claude" in opp["source_platforms"]
        assert opp["theme_id"] is not None
        assert len(fake_notifier.sent_cards) == 0

        # 验证 list_opportunities 默认与 min_score=70 都排除 unscored，include_unscored=true 可查到
        r_list_default = _mcp_rpc(
            client,
            "tools/call",
            {"name": "list_opportunities", "arguments": {"limit": 20}},
        )
        default_ids = {i["id"] for i in _extract_tool_json(r_list_default.json())["items"]}
        assert opp["id"] not in default_ids

        r_list_70 = _mcp_rpc(
            client,
            "tools/call",
            {"name": "list_opportunities", "arguments": {"min_score": 70, "limit": 20}},
        )
        high_ids = {i["id"] for i in _extract_tool_json(r_list_70.json())["items"]}
        assert opp["id"] not in high_ids

        r_list_inc = _mcp_rpc(
            client,
            "tools/call",
            {"name": "list_opportunities", "arguments": {"include_unscored": True, "limit": 20}},
        )
        inc_ids = {i["id"] for i in _extract_tool_json(r_list_inc.json())["items"]}
        assert opp["id"] in inc_ids

        # 2. 语义查重合并：输入与既有 opp1（invoice/pdf）高度相似 -> 自动合并并 mention_count +1
        r_merge = _mcp_rpc(
            client,
            "tools/call",
            {
                "name": "add_opportunity",
                "arguments": {
                    "title": "Freelancer Invoice PDF Organizer",
                    "pain_point_summary": "整理多币种 invoice PDF 报销单非常痛苦",
                    "source_client": "codex",
                    "evidence_urls": ["https://news.ycombinator.com/item?id=999"],
                },
            },
        )
        merged = _extract_tool_json(r_merge.json())
        assert merged["action"] == "merged"
        assert merged["opportunity"]["id"] == seed_ids["opp1"]
        assert merged["opportunity"]["mention_count"] == 3
        assert "codex" in merged["opportunity"]["source_platforms"]
        assert merged["merged_from_similarity"] >= 0.99

        # 3. force_create=True + auto_score=True + notify_telegram=True
        r_scored = _mcp_rpc(
            client,
            "tools/call",
            {
                "name": "add_opportunity",
                "arguments": {
                    "title": "Invoice PDF AI Auditor",
                    "pain_point_summary": "小微团队核对 PDF 发票与银行流水耗时巨大",
                    "source_client": "gemini",
                    "force_create": True,
                    "auto_score": True,
                    "notify_telegram": True,
                },
            },
        )
        scored_res = _extract_tool_json(r_scored.json())
        assert scored_res["action"] == "created"
        assert scored_res["auto_scored"] is True
        assert scored_res["budget_blocked"] is False
        assert scored_res["telegram_notified"] is True
        assert scored_res["opportunity"]["total_score"] == 86
        assert scored_res["opportunity"]["personal_fit_score"] == 88
        assert scored_res["opportunity"]["quadrant"] == "priority"
        assert scored_res["opportunity"]["unscored"] is False
        assert "unscored" not in scored_res["opportunity"]["tags"]
        assert "source:gemini" in scored_res["opportunity"]["tags"]
        assert fake_llm.score_calls == 1
        assert len(fake_notifier.sent_cards) == 1

        # 4. update_opportunity 更新反馈、阶段、备注与验证结果
        new_id = opp["id"]
        r_upd = _mcp_rpc(
            client,
            "tools/call",
            {
                "name": "update_opportunity",
                "arguments": {
                    "opportunity_id": new_id,
                    "user_feedback": "starred",
                    "workflow_stage": "validating",
                    "user_notes": "周末先做个 Landing Page 测试转化",
                    "feedback_tags": ["痛点真实", "可快速做MVP"],
                    "validation_outcome": "landing_page",
                },
            },
        )
        upd = _extract_tool_json(r_upd.json())
        assert upd["updated"] is True
        assert upd["opportunity"]["user_feedback"] == "starred"
        assert upd["opportunity"]["workflow_stage"] == "validating"
        assert upd["opportunity"]["validation_outcome"] == "landing_page"
        assert upd["user_notes"] == "周末先做个 Landing Page 测试转化"

        # 5. 共享 REST POST /api/opportunities 正常工作
        r_rest = client.post(
            "/api/opportunities",
            headers={"Authorization": "Bearer admin-token"},
            json={
                "title": "独立开发者冷邮件文案诊断工具",
                "pain_point_summary": "冷邮件打开率低且不清楚触发了哪些垃圾邮件规则",
                "source_client": "muse",
            },
        )
        assert r_rest.status_code == 201
        rest_body = r_rest.json()
        assert rest_body["action"] == "created"
        assert rest_body["opportunity"]["total_score"] == 0
        assert rest_body["opportunity"]["personal_fit_score"] is None
        assert "unscored" in rest_body["opportunity"]["tags"]
        assert "source:muse" in rest_body["opportunity"]["tags"]


def test_mcp_auto_score_respects_daily_budget_guardrail():
    repo = _seed_repo()
    # 记录一笔今日已花 $2.50 的运行记录，超过 daily_budget_usd=2.0
    run = repo.create_pipeline_run()
    repo.finish_pipeline_run(
        run["id"],
        status="completed",
        source_stats={},
        funnel_stats={},
        estimated_cost_usd=2.5,
    )
    fake_llm = DeterministicFakeLLM()
    app = create_app(
        settings=Settings(
            api_token="admin-token",
            mcp_api_token="secret-mcp-token",
            daily_budget_usd=2.0,
        ),
        repository=repo,
        enable_scheduler=False,
        mcp_llm_client_factory=lambda _cfg: fake_llm,
    )

    with TestClient(app) as client:
        r = _mcp_rpc(
            client,
            "tools/call",
            {
                "name": "add_opportunity",
                "arguments": {
                    "title": "超预算测试新机会",
                    "pain_point_summary": "测试每日预算熔断时是否优雅降级直写",
                    "auto_score": True,
                    "force_create": True,
                },
            },
        )
        data = _extract_tool_json(r.json())
        assert data["action"] == "created"
        assert data["budget_blocked"] is True
        assert data["auto_scored"] is False
        assert data["opportunity"]["total_score"] == 0
        assert data["opportunity"]["unscored"] is True
        assert "unscored" in data["opportunity"]["tags"]
        assert fake_llm.score_calls == 0


def test_mcp_p0_dedup_compact_fields_and_pagination():
    repo = InMemoryRepository()
    long_pain = "痛点长段落描述" * 35  # 245 chars
    long_para = "变现与MVP长文本说明" * 45  # 450+ chars
    for i in range(12):
        repo.create_opportunity(
            {
                "title": f"商业机会样本 #{i + 1:02d}：垂直微工具",
                "category": "细分场景工具",
                "opportunity_kind": "tool_product",
                "opportunity_track": "early_bird",
                "total_score": 70 + i,
                "personal_fit_score": 68 + i,
                "quadrant": "priority",
                "scores": {"cold_start_clarity": 28},
                "target_audience": f"跨境独立站卖家与自由职业者群体 {i}",
                "pain_point_summary": long_pain,
                "monetization_model": long_para,
                "mvp_action": long_para,
                "acquisition_channel": "SEO + Reddit",
                "risks_and_traps": "竞争加剧风险",
                "tags": ["saas", "tool", f"t{i}"],
                "core_evidence": long_para,
                "evidence_urls": [],
                "source_platforms": ["reddit", "trustmrr"],
                "mention_count": 2,
                "card_v2_json": {
                    "evidence_tier": "self_reported_revenue",
                    "positioning_contrast": "轻量级单点自动化替代方案",
                },
            }
        )

    app = create_app(
        settings=Settings(api_token="admin-token", mcp_api_token="secret-mcp-token"),
        repository=repo,
        enable_scheduler=False,
    )
    with TestClient(app) as client:
        # P0-1: 默认 compact=true -> structuredContent 含完整数据，content 仅一句话摘要（不重复 JSON）
        r_list10 = _mcp_rpc(
            client,
            "tools/call",
            {"name": "list_opportunities", "arguments": {"limit": 10}},
        )
        assert r_list10.status_code == 200
        raw_bytes_10 = len(r_list10.content)
        res10 = r_list10.json()["result"]
        assert "structuredContent" in res10 and isinstance(res10["structuredContent"], dict)
        summary_text = res10["content"][0]["text"]
        assert not summary_text.lstrip().startswith("{")
        assert len(summary_text) < 120
        assert raw_bytes_10 <= 8 * 1024, f"list_opportunities limit=10 too large: {raw_bytes_10} bytes"

        # P0-2: 默认只含核心摘要字段（含 composite_score；compact=true 时 null 字段省略，本夹具均非空）
        sc10 = res10["structuredContent"]
        expected_base_keys = {
            "id",
            "title",
            "total_score",
            "personal_fit_score",
            "composite_score",
            "quadrant",
            "evidence_tier",
            "opportunity_kind",
            "user_feedback",
            "workflow_stage",
            "mention_count",
            "last_seen_at",
            "pain_point_summary",
        }
        first_item = sc10["items"][0]
        assert set(first_item.keys()) == expected_base_keys
        assert all(v is not None for v in first_item.values())
        assert len(first_item["pain_point_summary"]) <= 80
        for removed in ("monetization_model", "mvp_action", "target_audience", "tags", "source_platforms"):
            assert removed not in first_item

        # P0-2: 传 fields=["monetization_model", "tags"] 时按需返回
        r_fields = _mcp_rpc(
            client,
            "tools/call",
            {
                "name": "list_opportunities",
                "arguments": {"limit": 2, "fields": ["monetization_model", "tags"]},
            },
        )
        f_item = _extract_tool_json(r_fields.json())["items"][0]
        assert f_item["monetization_model"] == long_para
        assert "saas" in f_item["tags"]
        assert "mvp_action" not in f_item

        # P0-1: compact=false -> JSON 只在 content，structuredContent 不出现（仍去重）
        r_non_compact = _mcp_rpc(
            client,
            "tools/call",
            {"name": "list_opportunities", "arguments": {"limit": 5, "compact": False}},
        )
        res_nc = r_non_compact.json()["result"]
        assert res_nc.get("structuredContent") is None
        parsed_nc = json.loads(res_nc["content"][0]["text"])
        assert len(parsed_nc["items"]) == 5
        assert parsed_nc["total"] == 12
        assert parsed_nc["has_more"] is True

        # P0-1: get_opportunity 返回体积 <= 10KB 且去重；默认省略 enrichment_json（include_enrichment=true 按需返回）
        target_id = first_item["id"]
        repo.opportunities[target_id]["enrichment_json"] = {"blob": "x" * 6000}
        r_detail = _mcp_rpc(
            client,
            "tools/call",
            {"name": "get_opportunity", "arguments": {"opportunity_id": target_id}},
        )
        detail_bytes = len(r_detail.content)
        detail_sc = r_detail.json()["result"]["structuredContent"]
        assert detail_bytes <= 10 * 1024, f"get_opportunity too large: {detail_bytes} bytes"
        assert detail_sc["has_enrichment"] is True
        assert "enrichment_json" not in detail_sc
        assert not r_detail.json()["result"]["content"][0]["text"].lstrip().startswith("{")

        r_detail_enr = _mcp_rpc(
            client,
            "tools/call",
            {
                "name": "get_opportunity",
                "arguments": {"opportunity_id": target_id, "include_enrichment": True},
            },
        )
        detail_enr_sc = r_detail_enr.json()["result"]["structuredContent"]
        assert detail_enr_sc["has_enrichment"] is True
        assert detail_enr_sc["enrichment_json"]["blob"] == "x" * 6000

        # P2-6: 分页 total / limit / offset / has_more
        r_page1 = _mcp_rpc(
            client,
            "tools/call",
            {"name": "list_opportunities", "arguments": {"limit": 5, "offset": 0}},
        )
        p1 = _extract_tool_json(r_page1.json())
        assert p1["total"] == 12
        assert p1["limit"] == 5
        assert p1["offset"] == 0
        assert p1["has_more"] is True
        assert len(p1["items"]) == 5

        r_page3 = _mcp_rpc(
            client,
            "tools/call",
            {"name": "list_opportunities", "arguments": {"limit": 5, "offset": 10}},
        )
        p3 = _extract_tool_json(r_page3.json())
        assert p3["total"] == 12
        assert p3["limit"] == 5
        assert p3["offset"] == 10
        assert p3["has_more"] is False
        assert len(p3["items"]) == 2


def test_mcp_p1_bilingual_search_and_relaxed_threshold():
    class BilingualFakeLLM:
        def __init__(self) -> None:
            self.expanded_calls: list[str] = []

        async def expand_bilingual_query(self, query: str) -> dict[str, Any] | None:
            self.expanded_calls.append(query)
            low = query.lower()
            if "reseller" in low or "listing" in low:
                return {
                    "zh_query": "二手倒爷批量传图生成多平台商品上架文案工具",
                    "zh_keywords": ["二手倒爷", "批量传图", "商品上架文案"],
                    "expanded_text": "二手倒爷批量传图生成多平台商品上架文案工具 二手倒爷 批量传图 商品上架文案",
                }
            if "gsc" in low or "cannibalization" in low:
                return {
                    "zh_query": "GSC 关键词蚕食与掉量急救诊断站",
                    "zh_keywords": ["GSC", "关键词蚕食", "掉量诊断"],
                    "expanded_text": "GSC 关键词蚕食与掉量急救诊断站 GSC 关键词蚕食 掉量诊断",
                }
            return None

        async def embed(self, text: str) -> list[float]:
            vec = [0.0] * 8
            if "二手倒爷" in text or "上架文案" in text:
                vec[0] = 1.0
            elif "gsc" in text.lower() or "蚕食" in text:
                vec[1] = 1.0
            elif "weak-match-query" in text.lower():
                # 与 vec[0] 的余弦相似度为 0.50，触发 0.65 -> 0.55 -> 0.45 回退
                vec[0] = 0.5
                vec[2] = (1.0 - 0.25) ** 0.5
            else:
                vec[7] = 1.0
            return vec

    repo = InMemoryRepository()
    opp_reseller = repo.create_opportunity(
        {
            "title": "二手倒爷批量传图生成多平台商品上架文案工具",
            "category": "电商效率",
            "total_score": 81,
            "scores": {"cold_start_clarity": 28},
            "target_audience": "二手转卖卖家",
            "pain_point_summary": "每天手工拍照写 eBay/闲鱼/Poshmark 上架文案耗时极高",
            "monetization_model": "$19/mo",
            "mvp_action": "批量上传图片自动识别品类与生成标题描述",
            "acquisition_channel": "Reddit r/flipping",
            "risks_and_traps": "视觉模型成本",
            "tags": ["reseller"],
            "core_evidence": "Resellers spend hours writing cross-platform listings",
            "evidence_urls": [],
            "source_platforms": ["reddit"],
            "embedding": [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        }
    )
    opp_gsc = repo.create_opportunity(
        {
            "title": "GSC 关键词蚕食与掉量急救诊断站",
            "category": "SEO 工具",
            "total_score": 79,
            "scores": {"cold_start_clarity": 26},
            "target_audience": "独立站站长",
            "pain_point_summary": "Google Search Console 流量暴跌时难以定位关键词蚕食页面",
            "monetization_model": "$29/次报告",
            "mvp_action": "上传 GSC 导出 CSV 生成蚕食诊断清单",
            "acquisition_channel": "SEO",
            "risks_and_traps": "低频工具",
            "tags": ["gsc", "seo"],
            "core_evidence": "Site owners panic during traffic drops",
            "evidence_urls": [],
            "source_platforms": ["reddit"],
            "embedding": [0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        }
    )

    fake_llm = BilingualFakeLLM()
    app = create_app(
        settings=Settings(api_token="admin-token", mcp_api_token="secret-mcp-token"),
        repository=repo,
        enable_scheduler=False,
        mcp_llm_client_factory=lambda _cfg: fake_llm,
    )
    with TestClient(app) as client:
        r1 = _mcp_rpc(
            client,
            "tools/call",
            {
                "name": "search_opportunities",
                "arguments": {"q": "reseller photo to listing copy"},
            },
        )
        d1 = _extract_tool_json(r1.json())
        assert d1["total"] == 1
        assert d1["items"][0]["id"] == opp_reseller["id"]
        assert d1["relaxed_threshold"] is False
        assert "二手倒爷" in d1["expanded_query"]

        r2 = _mcp_rpc(
            client,
            "tools/call",
            {
                "name": "search_opportunities",
                "arguments": {"q": "gsc keyword cannibalization checker"},
            },
        )
        d2 = _extract_tool_json(r2.json())
        assert d2["total"] == 1
        assert d2["items"][0]["id"] == opp_gsc["id"]
        assert d2["relaxed_threshold"] is False

        # 触发阈值自动放宽 0.65 -> 0.55 -> 0.45
        r3 = _mcp_rpc(
            client,
            "tools/call",
            {
                "name": "search_opportunities",
                "arguments": {"q": "weak-match-query", "threshold": 0.65},
            },
        )
        d3 = _extract_tool_json(r3.json())
        assert d3["total"] == 1
        assert d3["items"][0]["id"] == opp_reseller["id"]
        assert d3["relaxed_threshold"] is True
        assert d3["effective_threshold"] == 0.45


def test_p2_mark_legacy_unscored_script():
    from scripts.mark_legacy_unscored import (
        apply_mark_legacy_unscored,
        find_legacy_unscored_candidates,
    )

    repo = InMemoryRepository()
    legacy_muse = repo.create_opportunity(
        {
            "title": "旧版 Muse 默认 70 分未评分",
            "category": "细分场景工具",
            "total_score": 70,
            "scores": {},
            "target_audience": "待定",
            "pain_point_summary": "legacy",
            "monetization_model": "待定",
            "mvp_action": "mvp",
            "acquisition_channel": "seo",
            "risks_and_traps": "none",
            "tags": ["source:muse"],
            "core_evidence": "ev",
            "source_platforms": ["mcp"],
            "card_v2_json": None,
        }
    )
    real_70 = repo.create_opportunity(
        {
            "title": "真实评分 70 分条目",
            "category": "细分场景工具",
            "total_score": 70,
            "personal_fit_score": 75,
            "scores": {"cold_start_clarity": 25},
            "target_audience": "开发者",
            "pain_point_summary": "scored",
            "monetization_model": "$19/mo",
            "mvp_action": "mvp",
            "acquisition_channel": "seo",
            "risks_and_traps": "none",
            "tags": ["source:claude"],
            "core_evidence": "ev",
            "card_v2_json": {"evidence_tier": "self_reported_revenue"},
        }
    )

    candidates = find_legacy_unscored_candidates(repo)
    assert [c["id"] for c in candidates] == [legacy_muse["id"]]

    updated = apply_mark_legacy_unscored(repo, [c["id"] for c in candidates])
    assert len(updated) == 1
    assert updated[0]["total_score"] == 0
    assert updated[0]["personal_fit_score"] is None
    assert "unscored" in updated[0]["tags"]
    assert repo.get_opportunity_by_id(real_70["id"])["total_score"] == 70


@pytest.mark.asyncio
async def test_llm_client_expand_bilingual_query_and_cache(monkeypatch):
    from pipeline.llm_client import _BILINGUAL_QUERY_CACHE, LLMClient, is_primarily_non_chinese

    assert is_primarily_non_chinese("reseller photo to listing copy") is True
    assert is_primarily_non_chinese("二手倒爷批量传图生成文案") is False
    assert is_primarily_non_chinese("GSC 关键词蚕食诊断") is False

    _BILINGUAL_QUERY_CACHE.clear()
    client = LLMClient(Settings(gemini_api_key="fake-key", llm_triage_model="gemini-4-hydrogen"))
    calls = 0

    async def fake_chat_json(**kwargs):
        nonlocal calls
        calls += 1
        return {
            "zh_query": "PDF 转 Anki 闪卡生成器",
            "zh_keywords": ["PDF", "Anki", "闪卡", "自动生成"],
        }

    monkeypatch.setattr(client, "chat_json", fake_chat_json)
    first = await client.expand_bilingual_query("pdf to anki flashcard generator")
    second = await client.expand_bilingual_query("PDF to Anki flashcard generator")
    assert first is not None and "Anki" in first["expanded_text"]
    assert second == first
    assert calls == 1


def test_mcp_round2_compact_themes_hybrid_search_default_sort_and_null_pruning():
    from datetime import datetime, timedelta, timezone

    repo = InMemoryRepository()
    long_summary = "这是一个需求主题的详细长段落摘要，包含跨平台证据背景与用户痛点说明。" * 8  # ~256 chars
    now = datetime.now(timezone.utc)

    # 1. Seed 50 themes for P0 volume test
    theme_ids: list[str] = []
    for i in range(50):
        t = repo.create_problem_theme(
            {
                "title": f"需求主题样本 #{i + 1:02d}：垂直工具需求",
                "summary": long_summary,
                "category": "细分场景工具",
                "status": "accelerating" if i % 2 == 0 else "emerging",
                "is_watched": i == 0,
                "watch_notes": f"跟踪备注 {i}" if i == 0 else None,
                "evidence_count": 3,
                "opportunity_count": 2,
                "source_platforms": ["reddit", "trustmrr"],
                "paid_evidence_count": 1,
                "recent_7d_count": 2,
                "evidence_score": 70,
                "theme_score": 90 - i,
            }
        )
        theme_ids.append(t["id"])

    # 2. Seed opportunities for P1 hybrid search + P2 default composite_score sort + P2 null pruning
    o_photo_pdf = repo.create_opportunity(
        {
            "title": "照片转扫描件PDF与OCR网页平替",
            "category": "细分场景工具",
            "total_score": 35,
            "personal_fit_score": 38,
            "quadrant": "skip",
            "scores": {},
            "target_audience": "学生",
            "pain_point_summary": "把手机照片转成扫描件 PDF",
            "monetization_model": "$5/次",
            "mvp_action": "OCR",
            "acquisition_channel": "SEO",
            "risks_and_traps": "红海",
            "tags": ["pdf", "ocr"],
            "core_evidence": "photo to pdf",
            "source_platforms": ["reddit"],
            "embedding": [0.657, (1.0 - 0.657**2) ** 0.5, 0.0, 0.0],
            "last_seen_at": now.isoformat(),  # 最新但分最低
        }
    )
    o_anki_pdf = repo.create_opportunity(
        {
            "title": "PDF 转 Anki 闪卡自动生成器",
            "category": "教育工具",
            "total_score": 82,
            "personal_fit_score": 86,
            "quadrant": "priority",
            "scores": {"cold_start_clarity": 28},
            "target_audience": "医学生/考研党",
            "pain_point_summary": "将教材 PDF 一键生成 Anki 闪卡并导出牌组",
            "monetization_model": "$12/mo",
            "mvp_action": "PDF 解析生成问答卡",
            "acquisition_channel": "Reddit + SEO",
            "risks_and_traps": "解析公式",
            "tags": ["pdf", "anki", "闪卡"],
            "core_evidence": "pdf to anki flashcards",
            "source_platforms": ["reddit"],
            "embedding": [0.610, (1.0 - 0.610**2) ** 0.5, 0.0, 0.0],
            "last_seen_at": (now - timedelta(days=5)).isoformat(),
        }
    )
    o_null_fields = repo.create_opportunity(
        {
            "title": "无适配分与无主题条目",
            "category": "细分场景工具",
            "total_score": 50,
            "personal_fit_score": None,
            "quadrant": None,
            "scores": {},
            "target_audience": "待定",
            "pain_point_summary": "验证 null 字段省略与 bool false 保留",
            "monetization_model": "待定",
            "mvp_action": "MVP",
            "acquisition_channel": "SEO",
            "risks_and_traps": "无",
            "tags": ["test"],
            "core_evidence": "ev",
            "source_platforms": ["mcp"],
            "card_v2_json": None,
            "enrichment_json": None,
            "theme_id": None,
            "embedding": [0.0, 0.0, 1.0, 0.0],
            "last_seen_at": (now - timedelta(days=10)).isoformat(),
        }
    )

    class HybridFakeLLM:
        async def expand_bilingual_query(self, query: str) -> dict[str, Any] | None:
            if "anki" in query.lower():
                return {
                    "zh_query": "将 PDF 文档自动转换为 Anki 闪卡",
                    "zh_keywords": ["PDF", "Anki", "闪卡", "问答卡片"],
                    "expanded_text": "将 PDF 文档自动转换为 Anki 闪卡 PDF Anki 闪卡 问答卡片",
                }
            return None

        async def embed(self, text: str) -> list[float]:
            return [1.0, 0.0, 0.0, 0.0]

    app = create_app(
        settings=Settings(api_token="admin-token", mcp_api_token="secret-mcp-token"),
        repository=repo,
        enable_scheduler=False,
        mcp_llm_client_factory=lambda _cfg: HybridFakeLLM(),
    )
    with TestClient(app) as client:
        # P0: list_themes limit=50 精简到 10 核心字段（默认不含 summary），体积 <= 15KB
        r_th = _mcp_rpc(
            client,
            "tools/call",
            {"name": "list_themes", "arguments": {"limit": 50}},
        )
        assert r_th.status_code == 200
        th_bytes = len(r_th.content)
        th_sc = r_th.json()["result"]["structuredContent"]
        assert th_sc["total"] == 50
        assert len(th_sc["items"]) == 50
        assert th_bytes <= 15 * 1024, f"list_themes limit=50 too large: {th_bytes} bytes"
        expected_theme_keys = {
            "id",
            "title",
            "category",
            "status",
            "theme_score",
            "evidence_score",
            "opportunity_count",
            "recent_7d_count",
            "paid_evidence_count",
            "last_seen_at",
        }
        assert set(th_sc["items"][0].keys()) == expected_theme_keys
        assert "summary" not in th_sc["items"][0]

        # P0: list_themes fields opt-in（summary 返回 <=80 字截断版，summary_full 返回全文）
        r_th_f = _mcp_rpc(
            client,
            "tools/call",
            {
                "name": "list_themes",
                "arguments": {"limit": 1, "fields": ["watch_notes", "source_platforms", "summary"]},
            },
        )
        tf_item = _extract_tool_json(r_th_f.json())["items"][0]
        assert tf_item["watch_notes"] == "跟踪备注 0"
        assert tf_item["source_platforms"] == ["reddit", "trustmrr"]
        assert len(tf_item["summary"]) <= 80
        assert tf_item["summary"] != long_summary

        r_th_full = _mcp_rpc(
            client,
            "tools/call",
            {
                "name": "list_themes",
                "arguments": {"limit": 1, "fields": ["summary_full"]},
            },
        )
        tf_full_item = _extract_tool_json(r_th_full.json())["items"][0]
        assert tf_full_item["summary"] == long_summary

        # P0: get_theme keeps full summary
        r_th_det = _mcp_rpc(
            client,
            "tools/call",
            {"name": "get_theme", "arguments": {"theme_id": theme_ids[0]}},
        )
        td_sc = _extract_tool_json(r_th_det.json())
        assert td_sc["summary"] == long_summary
        assert td_sc["is_watched"] is True

        # P0: get_radar_context.top_themes omits summary by default
        r_ctx = _mcp_rpc(
            client,
            "tools/call",
            {"name": "get_radar_context", "arguments": {"days": 7}},
        )
        ctx_top = _extract_tool_json(r_ctx.json())["top_themes"]
        assert len(ctx_top) == 5
        assert "summary" not in ctx_top[0]
        assert "watch_notes" not in ctx_top[0]

        # P1: English query 'pdf to anki flashcard generator' ranks Anki flashcard #1 ahead of Photo-to-PDF
        # with generic keyword 'pdf' downweighted to 0.25x (+0.015) vs core keywords (+0.060)
        r_en = _mcp_rpc(
            client,
            "tools/call",
            {
                "name": "search_opportunities",
                "arguments": {"q": "pdf to anki flashcard generator"},
            },
        )
        en_items = _extract_tool_json(r_en.json())["items"]
        assert len(en_items) == 2
        assert en_items[0]["id"] == o_anki_pdf["id"]
        assert en_items[1]["id"] == o_photo_pdf["id"]
        assert en_items[0]["hybrid_score"] > en_items[1]["hybrid_score"]
        assert "anki" in en_items[0]["keyword_hits"]
        assert "core:title:anki(+0.060)" in en_items[0]["match_reason"]
        assert "core:title:闪卡(+0.060)" in en_items[0]["match_reason"]
        assert "generic:title:pdf(+0.015)" in en_items[0]["match_reason"]
        assert "generic:title:pdf(+0.015)" in en_items[1]["match_reason"]
        assert "+0.060" not in en_items[1]["match_reason"]

        # P1: Chinese query '闪卡 PDF' keeps Anki flashcard #1 and labels core/generic
        r_zh = _mcp_rpc(
            client,
            "tools/call",
            {"name": "search_opportunities", "arguments": {"q": "闪卡 PDF"}},
        )
        zh_items = _extract_tool_json(r_zh.json())["items"]
        assert zh_items[0]["id"] == o_anki_pdf["id"]
        assert "闪卡" in zh_items[0]["keyword_hits"]
        assert "core:title:闪卡(+0.060)" in zh_items[0]["match_reason"]
        assert "generic:title:pdf(+0.015)" in zh_items[0]["match_reason"]

        # P1: Chinese generic word '工具' downweighted to generic: (+0.015) while '闪卡' is core: (+0.060)
        from api.opportunity_service import compute_keyword_boost, extract_search_keywords

        test_cfg = Settings()
        zh_kws = extract_search_keywords("闪卡 工具", settings=test_cfg)
        zh_boost, zh_hits, zh_locs = compute_keyword_boost(
            {"title": "闪卡效率工具", "tags": [], "pain_point_summary": ""},
            zh_kws,
            test_cfg,
        )
        assert zh_boost == 0.075
        assert "闪卡" in zh_hits and "工具" in zh_hits
        assert "core:title:闪卡(+0.060)" in zh_locs
        assert "generic:title:工具(+0.015)" in zh_locs

        # P2: Default list_opportunities sorts by composite_score and exposes composite_score in items
        r_def = _mcp_rpc(
            client,
            "tools/call",
            {"name": "list_opportunities", "arguments": {"limit": 10}},
        )
        def_res = r_def.json()["result"]
        def_items = def_res["structuredContent"]["items"]
        assert def_items[0]["id"] == o_anki_pdf["id"]
        assert def_items[-1]["id"] == o_photo_pdf["id"]
        assert "最高综合分" in def_res["content"][0]["text"]
        comp_scores = [item["composite_score"] for item in def_items]
        assert comp_scores == [83.6, 50.0, 36.2]
        assert comp_scores == sorted(comp_scores, reverse=True)
        # P2: ZERO null values in compact=true list items
        for item in def_items:
            assert all(v is not None for v in item.values())

        # Explicit sort_by=last_seen_at still returns newest first
        r_latest = _mcp_rpc(
            client,
            "tools/call",
            {"name": "list_opportunities", "arguments": {"limit": 10, "sort_by": "last_seen_at"}},
        )
        latest_items = _extract_tool_json(r_latest.json())["items"]
        assert latest_items[0]["id"] == o_photo_pdf["id"]

        # P2: get_opportunity omits nulls when compact=true, preserves false booleans; compact=false keeps nulls
        r_det_c = _mcp_rpc(
            client,
            "tools/call",
            {"name": "get_opportunity", "arguments": {"opportunity_id": o_null_fields["id"]}},
        )
        dc = _extract_tool_json(r_det_c.json())
        assert "personal_fit_score" not in dc
        assert "quadrant" not in dc
        assert "theme" not in dc
        assert "latest_report_summary" not in dc
        assert dc["has_enrichment"] is False
        assert dc["unscored"] is False
        assert all(v is not None for v in dc.values())

        r_det_nc = _mcp_rpc(
            client,
            "tools/call",
            {
                "name": "get_opportunity",
                "arguments": {"opportunity_id": o_null_fields["id"], "compact": False},
            },
        )
        dnc = json.loads(r_det_nc.json()["result"]["content"][0]["text"])
        assert "personal_fit_score" in dnc and dnc["personal_fit_score"] is None
        assert "theme" in dnc and dnc["theme"] is None
