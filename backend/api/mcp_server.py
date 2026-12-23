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
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from api.opportunity_service import (
    MUTATION_SUMMARY_FIELDS,
    create_or_merge_opportunity,
    is_opportunity_unscored,
    load_founder_profile,
    semantic_search_opportunities_service,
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


def _to_jsonable(obj: Any) -> Any:
    return json.loads(json.dumps(obj, ensure_ascii=False, default=str))


def _prune_nulls(obj: Any) -> Any:
    """递归省略字典中值为 None 的字段，保留 False / 0 / 空串 / 空数组（如 has_enrichment=false, unscored=false）。"""
    if isinstance(obj, dict):
        return {k: _prune_nulls(v) for k, v in obj.items() if v is not None}
    if isinstance(obj, list):
        return [_prune_nulls(item) for item in obj]
    return obj


def _build_tool_result(
    payload: dict[str, Any],
    summary: str,
    *,
    compact: bool = True,
) -> CallToolResult:
    """
    去重构造 CallToolResult：
    - 默认 compact=true：完整 JSON 仅放 structuredContent，并省略值为 null 的字段（保留 bool false）；content 仅放一句话人类可读摘要。
    - 若客户端仅读取 content（如旧版适配器）：传 compact=false，仅在 content 返回压缩 JSON（保留全字段含 null），structuredContent 留空。
    """
    clean_payload = _to_jsonable(payload)
    if compact:
        return CallToolResult(
            content=[TextContent(type="text", text=summary)],
            structured_content=_prune_nulls(clean_payload),
            is_error=False,
        )
    return CallToolResult(
        content=[
            TextContent(
                type="text",
                text=json.dumps(clean_payload, ensure_ascii=False, separators=(",", ":")),
            )
        ],
        structured_content=None,
        is_error=False,
    )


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
            "semantic search; both return compact core summaries (including `composite_score`, with `pain_point_summary` truncated to <=80 chars). "
            "Pass `fields=[...]` to opt in to extra fields on demand. By default `list_opportunities` excludes "
            "`unscored` manual drafts; pass `include_unscored=true` to include them.\n"
            "- `list_themes` and `get_radar_context.top_themes` omit `summary` by default (10 core fields); "
            "pass `fields=[\"summary\"]` for truncated <=80 chars or `fields=[\"summary_full\"]` for full text.\n"
            "- Responses are deduplicated by default (`compact=true`): full JSON lives only in `structuredContent` "
            "and `content` holds a one-line summary. If your client only reads `content` (e.g. legacy Codex / "
            "Gemini CLI wrappers), pass `compact=false` to receive minified JSON in `content` only.\n"
            "- Use `get_opportunity` for full `card_v2_json`, linked signals, and report summary, and "
            "`get_opportunity_reports` when you need full Deep Dive markdown.\n"
            "- Use `add_opportunity` to save newly discovered opportunities. Only `title` and "
            "`pain_point_summary` are required; pass `source_client` (e.g. 'gemini', 'muse', 'codex', 'claude'). "
            "Direct writes without a score default to `total_score=0`, `personal_fit_score=null`, and tag `unscored`. "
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
            "按多维条件筛选并分页读取机会精简摘要列表（默认 10 条，上限 50 条，返回 total/limit/offset/has_more）。"
            "默认按 composite_score（综合分）降序排列；看新进用 sort_by=last_seen_at，看市场分用 total_score，看适配用 personal_fit_score。"
            "默认仅返回核心摘要字段（含 composite_score，pain_point_summary 截断至 ≤80 字），可用 fields 参数按需索取额外字段；"
            "默认排除 unscored 未评分条目（include_unscored=true 可包含）。"
            "默认 compact=true 仅在 structuredContent 返回数据并省略 null 字段（保留 bool false）；仅读 content 的客户端请传 compact=false。"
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
        include_unscored: bool = False,
        q: str | None = None,
        sort_by: Literal[
            "composite_score",
            "last_seen_at",
            "total_score",
            "personal_fit_score",
            "mention_count",
            "first_seen_at",
        ] = "composite_score",
        limit: int = 10,
        offset: int = 0,
        fields: list[str] | None = None,
        compact: bool = True,
    ) -> CallToolResult:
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
            include_unscored=include_unscored,
            query=q,
            sort_by=sort_by,
            limit=safe_limit,
            offset=safe_offset,
        )
        serialized = [serialize_opportunity_summary(item, fields=fields) for item in items]
        has_more = (safe_offset + len(serialized)) < total
        payload = {
            "items": serialized,
            "total": total,
            "limit": safe_limit,
            "offset": safe_offset,
            "has_more": has_more,
        }
        if serialized:
            comp_vals = [
                float(item["composite_score"])
                for item in serialized
                if item.get("composite_score") is not None
            ]
            top_score = max(int(item.get("total_score") or 0) for item in serialized)
            if comp_vals:
                summary = (
                    f"返回 {len(serialized)} 条机会（共 {total} 条，has_more={has_more}），"
                    f"当前页最高综合分 {max(comp_vals):.2f}（最高总分 {top_score}）。"
                )
            else:
                summary = f"返回 {len(serialized)} 条机会（共 {total} 条，has_more={has_more}），当前页最高分 {top_score}。"
        else:
            summary = f"未找到符合条件的机会（共 {total} 条）。"
        return _build_tool_result(payload, summary, compact=compact)

    @mcp.tool(
        name="search_opportunities",
        description=(
            "使用自然语言进行混合语义检索（向量相似度 + title/tags/pain_point_summary 关键词精确命中加权；核心词 1.0x，泛词按配置降权），"
            "返回精简摘要（含 composite_score）及 similarity、hybrid_score、keyword_hits、match_reason（标注 core:/generic: 与各自加分）。"
            "自动对英文/非中文查询做轻量中英扩展；若 0 结果会自动将阈值从默认 0.65 放宽至 0.55/0.45 重试并标注 relaxed_threshold=true。"
            "可用 fields 参数索取额外字段；默认 compact=true 仅在 structuredContent 返回数据并省略 null 字段（仅读 content 的客户端请传 compact=false）。"
        ),
        annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
    )
    async def search_opportunities(
        q: str,
        threshold: float = 0.65,
        lookback_days: int = 90,
        limit: int = 10,
        fields: list[str] | None = None,
        compact: bool = True,
    ) -> CallToolResult:
        cfg, repo = get_state_fn()
        payload = await semantic_search_opportunities_service(
            query=q,
            repository=repo,
            settings=cfg,
            llm_client=_build_llm(cfg),
            threshold=threshold,
            lookback_days=lookback_days,
            limit=limit,
            fields=fields,
            compact_summary=True,
        )
        parts = [f"语义检索命中 {payload['total']} 条机会"]
        if payload.get("relaxed_threshold"):
            parts.append(f"已放宽阈值至 {payload.get('effective_threshold')}")
        if payload.get("expanded_query"):
            parts.append("已启用中英双语扩展")
        summary = "，".join(parts) + "。"
        return _build_tool_result(payload, summary, compact=compact)

    @mcp.tool(
        name="get_opportunity",
        description=(
            "读取单条机会的完整详情，包括 card_v2_json（竞品/变现/冷启动包）、关联原始信号摘要、"
            "最新 Deep Dive 研报摘要及所属需求主题。"
            "默认不返回体积较大的 enrichment_json 以保证响应 ≤10KB（会附带 has_enrichment 标记）；"
            "如需原始搜索量/核验数据请传 include_enrichment=true。"
            "默认 compact=true 仅在 structuredContent 返回数据（仅读 content 的客户端请传 compact=false）。"
        ),
        annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
    )
    async def get_opportunity(
        opportunity_id: str,
        include_enrichment: bool = False,
        compact: bool = True,
    ) -> CallToolResult:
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
                include_enrichment=include_enrichment,
            )

        detail = await asyncio.to_thread(_fetch)
        if detail is None:
            raise ValueError(f"Opportunity not found: {oid}")
        summary = (
            f"机会详情：{detail.get('title')}（总分 {detail.get('total_score')}，"
            f"关联信号 {len(detail.get('linked_signals') or [])} 条）。"
        )
        return _build_tool_result(detail, summary, compact=compact)

    @mcp.tool(
        name="get_opportunity_reports",
        description=(
            "按需读取某条机会的历次 Deep Dive 联网深挖研报全文与版本列表。"
            "默认 compact=true 仅在 structuredContent 返回数据（仅读 content 的客户端请传 compact=false）。"
        ),
        annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
    )
    async def get_opportunity_reports(
        opportunity_id: str,
        compact: bool = True,
    ) -> CallToolResult:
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
        summary = f"返回 {payload['total']} 份 Deep Dive 研报（{payload.get('title')}）。"
        return _build_tool_result(payload, summary, compact=compact)

    @mcp.tool(
        name="list_themes",
        description=(
            "按状态、Watchlist 关注、分类或关键词查询需求主题聚类精简摘要列表（返回 total/limit/offset/has_more）。"
            "默认仅返回 10 个核心字段（不含 summary），可用 fields 参数按需索取额外字段（fields=[\"summary\"] 返回 ≤80 字截断版，fields=[\"summary_full\"] 返回全文，以及 watch_notes、source_platforms 等）。"
            "默认 compact=true 仅在 structuredContent 返回数据并省略 null 字段（仅读 content 的客户端请传 compact=false）。"
        ),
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
        fields: list[str] | None = None,
        compact: bool = True,
    ) -> CallToolResult:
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
        serialized = [serialize_theme_summary(t, fields=fields) for t in items]
        has_more = (safe_offset + len(serialized)) < total
        payload = {
            "items": serialized,
            "total": total,
            "limit": safe_limit,
            "offset": safe_offset,
            "has_more": has_more,
        }
        summary = f"返回 {len(serialized)} 个需求主题（共 {total} 个，has_more={has_more}）。"
        return _build_tool_result(payload, summary, compact=compact)

    @mcp.tool(
        name="get_theme",
        description=(
            "读取单个需求主题完整详情（保留全文 summary）、4 维证据分拆解、关联机会摘要与跨源证据时间线。"
            "默认 compact=true 仅在 structuredContent 返回数据并省略 null 字段（仅读 content 的客户端请传 compact=false）。"
        ),
        annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
    )
    async def get_theme(
        theme_id: str,
        compact: bool = True,
    ) -> CallToolResult:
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
                **serialize_theme_summary(theme, full=True),
                "evidence_breakdown": metrics["evidence_breakdown"],
                "opportunities": [serialize_opportunity_summary(o) for o in opps],
                "evidence_timeline": timeline,
            }

        detail = await asyncio.to_thread(_fetch)
        if detail is None:
            raise ValueError(f"Problem theme not found: {tid}")
        summary = (
            f"主题详情：{detail.get('title')}（主题分 {detail.get('theme_score')}，"
            f"关联机会 {len(detail.get('opportunities') or [])} 条）。"
        )
        return _build_tool_result(detail, summary, compact=compact)

    @mcp.tool(
        name="get_radar_context",
        description=(
            "获取创始人画像（技能栈/渠道/时间预算/目标 MRR/硬排斥项）、历史偏好画像与近 N 天雷达概览（top_themes 默认不含 summary），"
            "帮助外部 Agent 在检索或添加机会前先对齐选品口径。"
            "默认 compact=true 仅在 structuredContent 返回数据（仅读 content 的客户端请传 compact=false）。"
        ),
        annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
    )
    async def get_radar_context(
        days: int = 7,
        compact: bool = True,
    ) -> CallToolResult:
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

        payload = await asyncio.to_thread(_fetch)
        total_opps = payload["dashboard_summary"].get("total_opportunities") or 0
        summary = f"已加载创始人画像与近 {safe_days} 天雷达概览（共 {total_opps} 条机会）。"
        return _build_tool_result(payload, summary, compact=compact)

    @mcp.tool(
        name="add_opportunity",
        description=(
            "向 Opportunity Radar 添加一条新商业机会（默认低门槛直写：仅 title 与 pain_point_summary 必填，"
            "未传分数时默认 total_score=0、personal_fit_score=null 并打 unscored 标签，避免污染高分榜；"
            "自动加 source:<client> 标签、计算向量并归入主题）。"
            "入库前会自动回溯近 90 天做语义查重，命中高相似旧机会时自动合并证据并让 mention_count +1；"
            "传 force_create=true 可强制新建，传 auto_score=true 可同步调用系统 Scorer LLM 同口径打分。"
            "默认 compact=true 仅在 structuredContent 返回数据（仅读 content 的客户端请传 compact=false）。"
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
        compact: bool = True,
    ) -> CallToolResult:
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
        out = {
            **result,
            "opportunity": (
                serialize_opportunity_summary(opp, fields=MUTATION_SUMMARY_FIELDS)
                if opp
                else None
            ),
        }
        action_label = "已合并" if result.get("action") == "merged" else "已创建"
        opp_title = (opp or {}).get("title") or title
        opp_score = (opp or {}).get("total_score")
        unscored_flag = is_opportunity_unscored(opp) if opp else False
        summary = f"{action_label}机会：{opp_title}（total_score={opp_score}，unscored={unscored_flag}）。"
        return _build_tool_result(out, summary, compact=compact)

    @mcp.tool(
        name="update_opportunity",
        description=(
            "轻量更新已有机会的人工流转状态：收藏/毙掉（user_feedback）、工作流阶段（workflow_stage）、"
            "备注（user_notes）、原因标签（feedback_tags）、验证结果（validation_outcome）或公开状态（is_public）。"
            "默认 compact=true 仅在 structuredContent 返回数据（仅读 content 的客户端请传 compact=false）。"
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
        compact: bool = True,
    ) -> CallToolResult:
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
        out = {
            "updated": True,
            "opportunity": serialize_opportunity_summary(
                cleaned, fields=MUTATION_SUMMARY_FIELDS
            ),
            "user_notes": cleaned.get("user_notes"),
            "feedback_tags": cleaned.get("feedback_tags") or [],
            "is_public": bool(cleaned.get("is_public")),
        }
        summary = (
            f"已更新机会 {oid}（feedback={cleaned.get('user_feedback')}，"
            f"stage={cleaned.get('workflow_stage')}）。"
        )
        return _build_tool_result(out, summary, compact=compact)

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
