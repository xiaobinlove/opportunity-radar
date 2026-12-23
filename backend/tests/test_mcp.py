from __future__ import annotations

import json
from typing import Any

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
        # 1. 极简直写创建全新机会（仅 title + pain_point_summary），默认 70 分、unreviewed、自动打 source:claude 标签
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
        assert opp["total_score"] == 70
        assert opp["user_feedback"] == "unreviewed"
        assert "source:claude" in opp["tags"]
        assert "claude" in opp["source_platforms"]
        assert opp["theme_id"] is not None
        assert len(fake_notifier.sent_cards) == 0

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
        assert rest_body["opportunity"]["total_score"] == 70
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
        assert data["opportunity"]["total_score"] == 70
        assert fake_llm.score_calls == 0
