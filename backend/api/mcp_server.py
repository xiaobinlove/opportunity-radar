from __future__ import annotations

import asyncio
import json
import logging
import secrets
from collections.abc import Callable
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.streamable_http_manager import StreamableHTTPASGIApp
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from api.opportunity_service import (
    create_or_merge_opportunity,
    load_founder_profile,
    serialize_opportunity_detail,
    serialize_opportunity_summary,
    serialize_theme_summary,
    strip_embedding,
)
from api.schemas import OpportunityCreateRequest, OpportunityPatchRequest
from config.settings import Settings
from db.repository import BaseRepository
from pipeline.llm_client import LLMClient
from pipeline.notifier import Notifier
from pipeline.themes import build_theme_evidence_timeline, compute_theme_metrics

logger = logging.getLogger("opportunity_radar.mcp")


class MCPBearerAuthASGIApp:
    """
    Fail-closed Bearer / X-API-Key 鉴权包装器，专为 /mcp 端点设计：
    - 若 MCP_API_TOKEN 未配置（为空），默认拒绝全部请求（503），防止意外裸奔。
    - 校验 Authorization: Bearer <token> 或 X-API-Key: <token>。
    """

    def __init__(
        self,
        inner_app: ASGIApp,
        get_settings_fn: Callable[[], Settings],
    ) -> None:
        self._inner_app = inner_app
        self._get_settings_fn = get_settings_fn

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._inner_app(scope, receive, send)
            return

        if scope.get("method", "").upper() == "OPTIONS":
            await self._inner_app(scope, receive, send)
            return

        settings = self._get_settings_fn()
        expected = (settings.mcp_api_token or "").strip()
        if not expected:
            resp = JSONResponse(
                status_code=503,
                content={
                    "detail": "MCP endpoint is disabled because MCP_API_TOKEN is not configured"
                },
            )
            await resp(scope, receive, send)
            return

        headers = {
            k.decode("latin1").lower(): v.decode("latin1")
            for k, v in scope.get("headers") or []
        }
        token = ""
        auth_header = headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()
        if not token:
            token = headers.get("x-api-key", "").strip()

        if not token or not secrets.compare_digest(token, expected):
            resp = JSONResponse(
                status_code=401,
                content={"detail": "Invalid or missing MCP API token"},
                headers={"WWW-Authenticate": "Bearer"},
            )
            await resp(scope, receive, send)
            return

        await self._inner_app(scope, receive, send)


def create_mcp_server(
    get_state_fn: Callable[[], tuple[Settings, BaseRepository]],
    *,
    version: str = "",
    llm_client_factory: Callable[[Settings], LLMClient] | None = None,
    notifier_factory: Callable[[Settings], Notifier] | None = None,
) -> tuple[MCPServer, MCPBearerAuthASGIApp]:
    """构建 Opportunity Radar MCPServer 并返回 (mcp_server, auth_wrapped_asgi_app)。"""

    mcp = MCPServer(
        name="opportunity-radar",
        title="Opportunity Radar",
        description="商业机会雷达 MCP 服务：供外部 Agent 读取商业机会、需求主题、创始人画像，并录入/更新机会。",
        instructions=(
            "You are connected to Opportunity Radar, a commercial opportunity discovery "
            "and decision workbench for micro-tools, vertical SaaS, extensions, and indie money plays.\n"
            "- Call `get_radar_context` (or read `radar://founder-profile`) first to understand the "
            "founder's skills, preferred business models, and hard exclusions.\n"
            "- Use `list_opportunities` for filtered browsing and `search_opportunities` for natural-language "
            "semantic search; both return compact summaries to save context.\n"
            "- Use `get_opportunity` for full `card_v2_json`, linked signals, and report summary, and "
            "`get_opportunity_reports` when you need full Deep Dive markdown.\n"
            "- Use `add_opportunity` to save newly discovered opportunities. Only `title` and "
            "`pain_point_summary` are required; pass `source_client` (e.g. 'gemini', 'muse', 'codex', 'claude'). "
            "By default it checks the last 90 days for semantically similar opportunities and merges evidence; "
            "set `force_create=true` to force a new card, or `auto_score=true` to run Opportunity Radar's "
            "own Scorer LLM synchronously."
        ),
        version=version,
    )

    def _build_llm(cfg: Settings) -> LLMClient:
        if llm_client_factory is not None:
            return llm_client_factory(cfg)
        return LLMClient(cfg)

    def _build_notifier(cfg: Settings) -> Notifier:
        if notifier_factory is not None:
            return notifier_factory(cfg)
        return Notifier(cfg)

    @mcp.tool(
        name="list_opportunities",
        description=(
            "按多维条件筛选并分页读取机会摘要列表（默认 10 条，上限 50 条）。"
            "返回精简字段以节省上下文，需要完整 card_v2 或研报请继续调用 get_opportunity。"
        ),
        annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
    )
    async def list_opportunities(
        min_score: int | None = None,
        max_score: int | None = None,
        min_fit_score: int | None = None,
        quadrant: Literal["priority", "market_only", "niche_fit", "skip"] | None = None,
        track: Literal["early_bird", "rising_wave", "oss_workflow"] | None = None,
        kind: Literal[
            "tool_product",
            "content_site",
            "productized_service",
            "digital_asset",
            "acquire_or_arbitrage",
            "money_plays",
        ]
        | None = None,
        evidence_tier: str | None = None,
        category: str | None = None,
        platform: str | None = None,
        feedback: Literal["unreviewed", "starred", "archived", "dismissed"] | None = None,
        workflow_stage: Literal[
            "inbox", "researching", "validating", "launched", "archived"
        ]
        | None = None,
        resonance_only: bool = False,
        q: str | None = None,
        sort_by: Literal[
            "last_seen_at",
            "total_score",
            "personal_fit_score",
            "composite_score",
            "mention_count",
            "first_seen_at",
        ] = "last_seen_at",
        limit: int = 10,
        offset: int = 0,
    ) -> dict[str, Any]:
        _, repo = get_state_fn()
        safe_limit = max(1, min(int(limit), 50))
        safe_offset = max(0, int(offset))
        items, total = await asyncio.to_thread(
            repo.list_opportunities,
            min_score=min_score,
            max_score=max_score,
            min_fit_score=min_fit_score,
            quadrant=quadrant,
            track=track,
            kind=kind,
            evidence_tier=evidence_tier,
            category=category,
            platform=platform,
            feedback=feedback,
            workflow_stage=workflow_stage,
            resonance_only=resonance_only,
            query=q,
            sort_by=sort_by,
            limit=safe_limit,
            offset=safe_offset,
        )
        return {
            "items": [serialize_opportunity_summary(item) for item in items],
            "total": total,
            "limit": safe_limit,
            "offset": safe_offset,
        }

    @mcp.tool(
        name="search_opportunities",
        description=(
            "使用自然语言进行向量语义检索，查找历史上最相关的机会摘要列表（附带 similarity 相似度）。"
        ),
        annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
    )
    async def search_opportunities(
        q: str,
        threshold: float = 0.65,
        lookback_days: int = 90,
        limit: int = 10,
    ) -> dict[str, Any]:
        query = (q or "").strip()
        if not query:
            raise ValueError("q must be a non-empty search query")
        cfg, repo = get_state_fn()
        safe_threshold = max(0.1, min(float(threshold), 0.99))
        safe_days = max(1, min(int(lookback_days), 365))
        safe_limit = max(1, min(int(limit), 30))

        llm = _build_llm(cfg)
        embedding = await llm.embed(query)
        matches = await asyncio.to_thread(
            repo.match_similar_opportunities,
            query_embedding=embedding,
            match_threshold=safe_threshold,
            lookback_days=safe_days,
            match_count=safe_limit,
        )

        def _hydrate(match_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
            hydrated: list[dict[str, Any]] = []
            for m in match_rows:
                opp = repo.get_opportunity_by_id(str(m["id"]))
                if opp:
                    hydrated.append(
                        serialize_opportunity_summary(
                            {**opp, "similarity": float(m.get("similarity") or 0.0)}
                        )
                    )
            return hydrated

        items = await asyncio.to_thread(_hydrate, matches)
        return {"query": query, "items": items, "total": len(items)}

    @mcp.tool(
        name="get_opportunity",
        description=(
            "读取单条机会的完整详情，包括 card_v2_json（竞品/变现/冷启动包）、关联原始信号摘要、"
            "最新 Deep Dive 研报摘要及所属需求主题。"
        ),
        annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
    )
    async def get_opportunity(opportunity_id: str) -> dict[str, Any]:
        oid = (opportunity_id or "").strip()
        if not oid:
            raise ValueError("opportunity_id is required")
        _, repo = get_state_fn()

        def _fetch() -> dict[str, Any] | None:
            opp = repo.get_opportunity_by_id(oid)
            if not opp:
                return None
            linked = repo.get_linked_raw_signals(oid)
            latest_report = repo.get_latest_opportunity_report(oid)
            theme = (
                repo.get_problem_theme_by_id(str(opp["theme_id"]))
                if opp.get("theme_id")
                else None
            )
            return serialize_opportunity_detail(
                opp,
                linked_signals=linked,
                latest_report=latest_report,
                theme=theme,
            )

        detail = await asyncio.to_thread(_fetch)
        if detail is None:
            raise ValueError(f"Opportunity not found: {oid}")
        return detail

    @mcp.tool(
        name="get_opportunity_reports",
        description="按需读取某条机会的历次 Deep Dive 联网深挖研报全文与版本列表。",
        annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
    )
    async def get_opportunity_reports(opportunity_id: str) -> dict[str, Any]:
        oid = (opportunity_id or "").strip()
        if not oid:
            raise ValueError("opportunity_id is required")
        _, repo = get_state_fn()

        def _fetch() -> dict[str, Any] | None:
            opp = repo.get_opportunity_by_id(oid)
            if not opp:
                return None
            reports = repo.list_opportunity_reports(oid)
            return {
                "opportunity_id": oid,
                "title": opp.get("title"),
                "deep_dive_status": opp.get("deep_dive_status") or "none",
                "items": reports,
                "total": len(reports),
            }

        payload = await asyncio.to_thread(_fetch)
        if payload is None:
            raise ValueError(f"Opportunity not found: {oid}")
        return payload

    @mcp.tool(
        name="list_themes",
        description="按状态、Watchlist 关注、分类或关键词查询需求主题聚类摘要列表。",
        annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
    )
    async def list_themes(
        status: Literal["emerging", "accelerating", "validated", "archived"] | None = None,
        watched_only: bool = False,
        category: str | None = None,
        q: str | None = None,
        sort_by: Literal[
            "theme_score", "evidence_score", "recent_7d_count", "last_seen_at"
        ] = "theme_score",
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        _, repo = get_state_fn()
        safe_limit = max(1, min(int(limit), 50))
        safe_offset = max(0, int(offset))
        items, total = await asyncio.to_thread(
            repo.list_problem_themes,
            status=status,
            watched_only=watched_only,
            category=category,
            query=q,
            sort_by=sort_by,
            limit=safe_limit,
            offset=safe_offset,
        )
        return {
            "items": [serialize_theme_summary(t) for t in items],
            "total": total,
            "limit": safe_limit,
            "offset": safe_offset,
        }

    @mcp.tool(
        name="get_theme",
        description="读取单个需求主题详情、4 维证据分拆解、关联机会摘要与跨源证据时间线。",
        annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
    )
    async def get_theme(theme_id: str) -> dict[str, Any]:
        tid = (theme_id or "").strip()
        if not tid:
            raise ValueError("theme_id is required")
        _, repo = get_state_fn()

        def _fetch() -> dict[str, Any] | None:
            theme = repo.get_problem_theme_by_id(tid)
            if not theme:
                return None
            opps = repo.list_opportunities_by_theme(tid, limit=50)
            metrics = compute_theme_metrics(
                opps, current_status=str(theme.get("status") or "emerging")
            )
            timeline = build_theme_evidence_timeline(opps)[:30]
            return {
                **serialize_theme_summary(theme),
                "evidence_breakdown": metrics["evidence_breakdown"],
                "opportunities": [serialize_opportunity_summary(o) for o in opps],
                "evidence_timeline": timeline,
            }

        detail = await asyncio.to_thread(_fetch)
        if detail is None:
            raise ValueError(f"Problem theme not found: {tid}")
        return detail

    @mcp.tool(
        name="get_radar_context",
        description=(
            "获取创始人画像（技能栈/渠道/时间预算/目标 MRR/硬排斥项）、历史偏好画像与近 N 天雷达概览，"
            "帮助外部 Agent 在检索或添加机会前先对齐选品口径。"
        ),
        annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
    )
    async def get_radar_context(days: int = 7) -> dict[str, Any]:
        _, repo = get_state_fn()
        safe_days = max(1, min(int(days), 90))

        def _fetch() -> dict[str, Any]:
            founder = load_founder_profile(repo)
            pref = repo.get_preference_profile("default")
            dashboard = repo.get_dashboard_summary(days=safe_days)
            themes, _ = repo.list_problem_themes(sort_by="theme_score", limit=5, offset=0)
            return {
                "founder_profile": founder,
                "preference_profile": pref,
                "dashboard_summary": {
                    "days": safe_days,
                    "total_opportunities": dashboard.get("total_opportunities"),
                    "starred_count": dashboard.get("starred_count"),
                    "dismissed_count": dashboard.get("dismissed_count"),
                    "star_rate": dashboard.get("star_rate"),
                    "estimated_cost_7d_usd": dashboard.get("estimated_cost_7d_usd"),
                    "category_distribution": dashboard.get("category_distribution"),
                },
                "top_themes": [serialize_theme_summary(t) for t in themes],
            }

        return await asyncio.to_thread(_fetch)

    @mcp.tool(
        name="add_opportunity",
        description=(
            "向 Opportunity Radar 添加一条新商业机会（默认低门槛直写：仅 title 与 pain_point_summary 必填，"
            "未传分数时默认 70 分、unreviewed，自动加 source:<client> 标签、计算向量并归入主题）。"
            "入库前会自动回溯近 90 天做语义查重，命中高相似旧机会时自动合并证据并让 mention_count +1；"
            "传 force_create=true 可强制新建，传 auto_score=true 可同步调用系统 Scorer LLM 同口径打分。"
        ),
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False),
    )
    async def add_opportunity(
        title: str,
        pain_point_summary: str,
        category: str | None = None,
        opportunity_kind: Literal[
            "tool_product",
            "content_site",
            "productized_service",
            "digital_asset",
            "acquire_or_arbitrage",
        ]
        | None = None,
        opportunity_track: Literal["early_bird", "rising_wave", "oss_workflow"] | None = None,
        target_audience: str | None = None,
        monetization_model: str | None = None,
        mvp_action: str | None = None,
        acquisition_channel: str | None = None,
        risks_and_traps: str | None = None,
        core_evidence: str | None = None,
        total_score: int | None = None,
        scores: dict[str, int | float] | None = None,
        tags: list[str] | None = None,
        evidence_urls: list[str | dict[str, Any]] | None = None,
        source_platform: str | None = None,
        source_client: str | None = None,
        user_feedback: Literal["unreviewed", "starred", "archived", "dismissed"] | None = None,
        workflow_stage: Literal[
            "inbox", "researching", "validating", "launched", "archived"
        ]
        | None = None,
        user_notes: str | None = None,
        card_v2: dict[str, Any] | None = None,
        auto_score: bool = False,
        force_create: bool = False,
        notify_telegram: bool = False,
        dedup_lookback_days: int | None = None,
    ) -> dict[str, Any]:
        cfg, repo = get_state_fn()
        payload = OpportunityCreateRequest(
            title=title,
            pain_point_summary=pain_point_summary,
            category=category,
            opportunity_kind=opportunity_kind,
            opportunity_track=opportunity_track,
            target_audience=target_audience,
            monetization_model=monetization_model,
            mvp_action=mvp_action,
            acquisition_channel=acquisition_channel,
            risks_and_traps=risks_and_traps,
            core_evidence=core_evidence,
            total_score=total_score,
            scores=scores,
            tags=list(tags or []),
            evidence_urls=list(evidence_urls or []),
            source_platform=source_platform,
            source_client=source_client,
            user_feedback=user_feedback,
            workflow_stage=workflow_stage,
            user_notes=user_notes,
            card_v2=card_v2,
            auto_score=auto_score,
            force_create=force_create,
            notify_telegram=notify_telegram,
            dedup_lookback_days=dedup_lookback_days,
        )
        result = await create_or_merge_opportunity(
            payload,
            repository=repo,
            settings=cfg,
            llm_client=_build_llm(cfg),
            notifier=_build_notifier(cfg),
        )
        opp = result.get("opportunity")
        return {
            **result,
            "opportunity": serialize_opportunity_summary(opp) if opp else None,
        }

    @mcp.tool(
        name="update_opportunity",
        description=(
            "轻量更新已有机会的人工流转状态：收藏/毙掉（user_feedback）、工作流阶段（workflow_stage）、"
            "备注（user_notes）、原因标签（feedback_tags）、验证结果（validation_outcome）或公开状态（is_public）。"
        ),
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True),
    )
    async def update_opportunity(
        opportunity_id: str,
        user_feedback: Literal["unreviewed", "starred", "archived", "dismissed"] | None = None,
        workflow_stage: Literal[
            "inbox", "researching", "validating", "launched", "archived"
        ]
        | None = None,
        user_notes: str | None = None,
        feedback_tags: list[str] | None = None,
        validation_outcome: Literal[
            "none", "landing_page", "interview_positive", "paid_intent", "first_revenue"
        ]
        | None = None,
        is_public: bool | None = None,
    ) -> dict[str, Any]:
        oid = (opportunity_id or "").strip()
        if not oid:
            raise ValueError("opportunity_id is required")
        patch = OpportunityPatchRequest(
            user_feedback=user_feedback,
            workflow_stage=workflow_stage,
            user_notes=user_notes,
            feedback_tags=feedback_tags,
            validation_outcome=validation_outcome,
            is_public=is_public,
        )
        if not patch.model_dump(exclude_none=True):
            raise ValueError("At least one field to update must be provided")

        _, repo = get_state_fn()
        updated = await asyncio.to_thread(
            repo.update_opportunity_details,
            oid,
            user_feedback=patch.user_feedback,
            workflow_stage=patch.workflow_stage,
            user_notes=patch.user_notes,
            is_public=patch.is_public,
            feedback_tags=patch.feedback_tags,
            validation_outcome=patch.validation_outcome,
        )
        if updated is None:
            raise ValueError(f"Opportunity not found: {oid}")
        cleaned = strip_embedding(updated) or {}
        return {
            "updated": True,
            "opportunity": serialize_opportunity_summary(cleaned),
            "user_notes": cleaned.get("user_notes"),
            "feedback_tags": cleaned.get("feedback_tags") or [],
            "is_public": bool(cleaned.get("is_public")),
        }

    @mcp.resource(
        "radar://founder-profile",
        name="founder_profile",
        title="Founder & Preference Profile",
        description="创始人显式画像（技能栈/渠道/时间/硬排斥项）与历史偏好画像（JSON）。",
        mime_type="application/json",
    )
    async def read_founder_profile_resource() -> str:
        _, repo = get_state_fn()

        def _fetch() -> dict[str, Any]:
            return {
                "founder_profile": load_founder_profile(repo),
                "preference_profile": repo.get_preference_profile("default"),
            }

        data = await asyncio.to_thread(_fetch)
        return json.dumps(data, ensure_ascii=False, indent=2, default=str)

    @mcp.resource(
        "radar://radar-summary",
        name="radar_summary",
        title="Opportunity Radar 7-Day Summary",
        description="近 7 天机会雷达看板概览与高优先级需求主题（JSON）。",
        mime_type="application/json",
    )
    async def read_radar_summary_resource() -> str:
        _, repo = get_state_fn()

        def _fetch() -> dict[str, Any]:
            dashboard = repo.get_dashboard_summary(days=7)
            themes, _ = repo.list_problem_themes(sort_by="theme_score", limit=8, offset=0)
            return {
                "dashboard_7d": dashboard,
                "top_themes": [serialize_theme_summary(t) for t in themes],
            }

        data = await asyncio.to_thread(_fetch)
        return json.dumps(data, ensure_ascii=False, indent=2, default=str)

    @mcp.prompt(
        name="add_opportunity_guide",
        title="Opportunity Radar 录入机会指南",
        description="引导外部 Agent 按 Opportunity Radar 标准调研、查重并规范录入一条高信噪比商业机会。",
    )
    def add_opportunity_guide(
        raw_idea: str = "",
        source_url: str = "",
        source_client: str = "",
    ) -> str:
        idea_block = f"\n待评估想法/线索：{raw_idea}" if raw_idea.strip() else ""
        url_block = f"\n参考链接：{source_url}" if source_url.strip() else ""
        client_hint = source_client.strip() or "你的客户端名称（如 gemini / muse / codex / claude）"
        return (
            "请按以下 3 步将商业机会整理并录入 Opportunity Radar：\n"
            "1. 先调用 `get_radar_context`（或读取 `radar://founder-profile`）了解创始人技能栈、偏好商业模式与硬排斥项，避免录入硬排斥方向。\n"
            "2. 用核心痛点调用 `search_opportunities` 检索库内是否已有高度相似机会；如只是已有机会的新证据，可直接调用 `add_opportunity` 让系统自动合并。\n"
            "3. 调用 `add_opportunity` 录入：至少提供清晰的 `title` 和 `pain_point_summary`，尽量补充 `target_audience`、`monetization_model`、`mvp_action`、`core_evidence`、`evidence_urls`、`opportunity_kind`（tool_product / content_site / productized_service / digital_asset / acquire_or_arbitrage）以及 `source_client`="
            f"\"{client_hint}\"。如需使用系统官方 5 维/双轴口径打分，请传 `auto_score=true`。"
            f"{idea_block}{url_block}"
        )

    # 初始化 Stateless Streamable HTTP session manager（禁用默认 localhost DNS rebinding 拦截以支持域名与反代）
    mcp.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        host="0.0.0.0",
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
    )
    raw_asgi = StreamableHTTPASGIApp(mcp.session_manager)
    auth_asgi = MCPBearerAuthASGIApp(raw_asgi, lambda: get_state_fn()[0])
    return mcp, auth_asgi
