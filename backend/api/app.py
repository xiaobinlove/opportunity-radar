from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware
from starlette.routing import Route

from agents.deep_dive import DeepDiveAgent
from agents.expander import SourceExpanderAgent, apply_proposal_to_source_config
from agents.learner import (
    DISMISS_REASON_TAGS,
    STAR_REASON_TAGS,
    PreferenceLearner,
)
from agents.publisher import ContentPublisher
from api.deps import get_app_settings, get_repository, get_scheduler, verify_api_token
from api.mcp_server import create_mcp_server
from api.opportunity_service import (
    create_or_merge_opportunity,
    semantic_search_opportunities_service,
)
from api.scheduler import PipelineRunner, RadarScheduler
from api.schemas import (
    BlacklistCreateRequest,
    DigestGenerateRequest,
    DigestPatchRequest,
    DigestTelegramPublishRequest,
    EnrichmentConfigUpdateRequest,
    FounderProfileUpdateRequest,
    LlmConfigUpdateRequest,
    LlmTestRequest,
    ManualRunRequest,
    OpportunityCreateRequest,
    OpportunityPatchRequest,
    PreferenceProfileUpdateRequest,
    ProposalGenerateRequest,
    ProposalResolveRequest,
    SchedulerConfigUpdateRequest,
    SignalAuditRequest,
    SignalRescueRequest,
    SourceToggleRequest,
    ThemePatchRequest,
    ThemeRebuildRequest,
)
from pipeline.evolution import (
    compute_north_star_metrics,
    compute_source_health_and_roi,
)
from pipeline.themes import (
    build_theme_anchor_text,
    build_theme_evidence_timeline,
    compute_theme_metrics,
    rebuild_themes_from_history,
)
from config.founder_profile import (
    FOUNDER_PROFILE_PRESETS,
    is_founder_profile_configured,
    normalize_founder_profile,
)
from config.settings import (
    Settings,
    apply_runtime_enrichment_settings,
    apply_runtime_llm_settings,
    get_app_version,
    get_settings,
    load_sources_config,
)
from db.repository import BaseRepository, create_repository
from pipeline.enricher import fetch_dataforseo_balance
from pipeline.llm_client import LLMClient, normalize_openai_base_url

logger = logging.getLogger("opportunity_radar.api")


def _aggregate_sources_with_runs(
    sources: list[dict[str, Any]],
    runs: list[dict[str, Any]],
    quality_metrics: dict[str, dict[str, Any]] | None = None,
    role_fallback: dict[str, str] | None = None,
    health_roi_map: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """把 sources_config 与近 N 次 pipeline_runs 的分源统计合并，生成数据源健康视图。"""
    agg: dict[str, dict[str, Any]] = {}
    for run in runs:
        src_stats = run.get("source_stats_json") or {}
        if not isinstance(src_stats, dict):
            continue
        for src_name, info in src_stats.items():
            if not isinstance(info, dict):
                continue
            bucket = agg.setdefault(
                src_name,
                {
                    "runs_count": 0,
                    "collected_7d": 0,
                    "inserted_7d": 0,
                    "triage_total_7d": 0,
                    "triage_passed_7d": 0,
                },
            )
            bucket["runs_count"] += 1
            bucket["collected_7d"] += int(info.get("collected") or 0)
            bucket["inserted_7d"] += int(info.get("inserted") or 0)
            bucket["triage_total_7d"] += int(info.get("triage_total") or 0)
            bucket["triage_passed_7d"] += int(info.get("triage_passed") or 0)

    enriched: list[dict[str, Any]] = []
    for src in sources:
        name = str(src.get("source_name") or "")
        metrics = agg.get(
            name,
            {
                "runs_count": 0,
                "collected_7d": 0,
                "inserted_7d": 0,
                "triage_total_7d": 0,
                "triage_passed_7d": 0,
            },
        )
        t_total = metrics["triage_total_7d"]
        t_passed = metrics["triage_passed_7d"]
        avg_pass_rate = round((t_passed / t_total) * 100, 1) if t_total > 0 else 0.0
        platform = str(src.get("source_platform") or "")
        quality = (quality_metrics or {}).get(
            platform,
            {
                "total_opps": 0,
                "starred_count": 0,
                "dismissed_count": 0,
                "reviewed_count": 0,
                "star_rate": 0.0,
                "false_positive_rate": 0.0,
            },
        )
        source_role = str(
            src.get("source_role")
            or (role_fallback or {}).get(name)
            or "demand"
        )
        hr_info = (health_roi_map or {}).get(name) or {}
        enriched.append(
            {
                **src,
                "source_role": source_role,
                "metrics": {
                    **metrics,
                    "avg_pass_rate": avg_pass_rate,
                },
                "quality": quality,
                "health": hr_info.get("health"),
                "roi": hr_info.get("roi"),
            }
        )
    return enriched


def _build_llm_status_payload(cfg: Settings) -> dict[str, Any]:
    """构建脱敏后的 LLM 引擎配置、凭证就绪状态与一键切换方案（绝不返回 API Key）。"""
    return {
        "llm_provider": cfg.llm_provider,
        "llm_triage_model": cfg.llm_triage_model,
        "llm_scorer_model": cfg.llm_scorer_model,
        "llm_triage_reasoning_effort": cfg.llm_triage_reasoning_effort,
        "llm_scorer_reasoning_effort": cfg.llm_scorer_reasoning_effort,
        "embedding_model": cfg.embedding_model,
        "openai_wire_api": cfg.openai_wire_api,
        "openai_base_url": cfg.openai_base_url,
        "providers": {
            "gemini": {
                "configured": bool(cfg.gemini_api_key.strip()),
                "label": "Google Gemini 官方",
            },
            "openai_compatible": {
                "configured": bool(cfg.openai_api_key.strip()),
                "base_url": cfg.openai_base_url,
                "wire_api": cfg.openai_wire_api,
                "label": "OpenAI / ChatGPT 中转站",
            },
            "deepseek": {
                "configured": bool(cfg.deepseek_api_key.strip()),
                "base_url": cfg.deepseek_base_url,
                "label": "DeepSeek 官方",
            },
        },
        "presets": [
            {
                "id": "gemini4",
                "name": "Gemini 4 主力（Hydrogen + Neon）",
                "description": "Google 官方 SDK 直连：Hydrogen(LOW) 快筛 + Neon(MEDIUM) 深评",
                "llm_provider": "gemini",
                "llm_triage_model": "gemini-4-hydrogen",
                "llm_scorer_model": "gemini-4-neon",
                "llm_triage_reasoning_effort": "low",
                "llm_scorer_reasoning_effort": "medium",
                "openai_wire_api": cfg.openai_wire_api,
            },
            {
                "id": "openai_gpt62_sol",
                "name": "ChatGPT 中转站（gpt-6.2-sol + gpt-6.2-sol）",
                "description": "中转站 Responses API：gpt-6.2-sol 初筛与深评，实测稳定全通",
                "llm_provider": "openai_compatible",
                "llm_triage_model": "gpt-6.2-sol",
                "llm_scorer_model": "gpt-6.2-sol",
                "llm_triage_reasoning_effort": "low",
                "llm_scorer_reasoning_effort": "medium",
                "openai_wire_api": "responses",
            },
            {
                "id": "deepseek",
                "name": "DeepSeek 官方（极省预算）",
                "description": "deepseek-chat 初筛 + deepseek-reasoner 深评",
                "llm_provider": "deepseek",
                "llm_triage_model": "deepseek-chat",
                "llm_scorer_model": "deepseek-reasoner",
                "llm_triage_reasoning_effort": "none",
                "llm_scorer_reasoning_effort": "high",
                "openai_wire_api": cfg.openai_wire_api,
            },
        ],
    }


def create_app(
    *,
    settings: Settings | None = None,
    repository: BaseRepository | None = None,
    enable_scheduler: bool | None = None,
    pipeline_runner: PipelineRunner | None = None,
    deep_dive_runner: Callable[[str], Awaitable[dict[str, Any]]] | None = None,
    publisher_factory: Callable[[Settings, BaseRepository], Any] | None = None,
    mcp_llm_client_factory: Callable[[Settings], LLMClient] | None = None,
    mcp_notifier_factory: Callable[[Settings], Any] | None = None,
) -> FastAPI:
    resolved_settings = settings or get_settings()
    should_start_scheduler = True if enable_scheduler is None else enable_scheduler
    app_version = get_app_version()
    mcp_state_holder: dict[str, Any] = {
        "settings": resolved_settings,
        "repository": repository,
    }

    def _get_mcp_state() -> tuple[Settings, BaseRepository]:
        repo_inst = mcp_state_holder.get("repository")
        if repo_inst is None:
            raise RuntimeError("Repository is not initialized yet")
        return mcp_state_holder["settings"], repo_inst

    mcp_server, mcp_asgi_app = create_mcp_server(
        _get_mcp_state,
        version=app_version,
        llm_client_factory=mcp_llm_client_factory,
        notifier_factory=mcp_notifier_factory,
    )

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        owns_repo = repository is None
        repo = repository or create_repository(resolved_settings, dry_run=False)
        apply_runtime_llm_settings(resolved_settings, repo)
        apply_runtime_enrichment_settings(resolved_settings, repo)
        app_instance.state.settings = resolved_settings
        app_instance.state.repository = repo
        app_instance.state.owns_repository = owns_repo
        app_instance.state.deep_dive_tasks = set()
        app_instance.state.mcp_server = mcp_server
        mcp_state_holder["settings"] = resolved_settings
        mcp_state_holder["repository"] = repo

        try:
            cfg = load_sources_config()
            repo.sync_sources_config(cfg.sources)
        except Exception as exc:
            logger.warning("初始化同步 sources_config 失败（忽略继续）: %s", exc)

        async def _default_weekly_digest_runner() -> dict[str, Any]:
            from pipeline.notifier import Notifier

            try:
                await PreferenceLearner(resolved_settings, repo).distill_profile()
            except Exception as exc:
                logger.info("周报前自动提炼偏好画像跳过: %s", exc)

            publisher = (
                publisher_factory(resolved_settings, repo)
                if publisher_factory is not None
                else ContentPublisher(resolved_settings, repo)
            )
            edition = await publisher.generate_digest(days=7)
            await Notifier(resolved_settings).send_digest_ready_notice(edition)
            return edition

        scheduler = RadarScheduler(
            resolved_settings,
            pipeline_runner=pipeline_runner,
            weekly_digest_runner=_default_weekly_digest_runner,
        )
        try:
            saved_sched = repo.get_app_setting("scheduler")
            if saved_sched and isinstance(saved_sched.get("value_json"), dict):
                cfg_val = saved_sched["value_json"]
                scheduler.update_config(
                    enabled=cfg_val.get("enabled"),
                    cron=cfg_val.get("cron"),
                    timezone=cfg_val.get("timezone"),
                    weekly_digest_enabled=cfg_val.get("weekly_digest_enabled"),
                    weekly_digest_cron=cfg_val.get("weekly_digest_cron"),
                )
                logger.info("已从数据库加载自定义定时调度配置。")
        except Exception as exc:
            logger.warning("加载数据库调度配置失败，沿用环境变量默认配置: %s", exc)
        app_instance.state.scheduler = scheduler
        if should_start_scheduler:
            scheduler.start()

        try:
            async with mcp_server.session_manager.run():
                yield
        finally:
            scheduler.shutdown()
            if owns_repo:
                close_fn = getattr(repo, "close", None)
                if callable(close_fn):
                    close_fn()

    application = FastAPI(
        title="Opportunity Radar API",
        version=app_version,
        description="微工具 / 垂直小 SaaS / 插件商业机会雷达后端服务",
        lifespan=lifespan,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origin_list or ["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # 挂载外部 Agent MCP Streamable HTTP 端点（兼容 /mcp 与 /mcp/，避免 307 重定向）
    application.routes.append(Route("/mcp", endpoint=mcp_asgi_app))
    application.routes.append(Route("/mcp/", endpoint=mcp_asgi_app))

    @application.get("/health")
    def health_check(
        repo: BaseRepository = Depends(get_repository),
        scheduler: RadarScheduler = Depends(get_scheduler),
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        return {
            "status": "ok",
            "version": application.version,
            "repository_type": type(repo).__name__,
            "scheduler": scheduler.status(),
            "llm": {
                "provider": cfg.llm_provider,
                "triage_model": cfg.llm_triage_model,
                "scorer_model": cfg.llm_scorer_model,
            },
            "mcp": {
                "enabled": bool(cfg.mcp_api_token.strip()),
                "path": "/mcp",
            },
        }

    @application.get("/api/dashboard", dependencies=[Depends(verify_api_token)])
    def get_dashboard(
        days: int = Query(default=7, ge=1, le=90),
        repo: BaseRepository = Depends(get_repository),
        scheduler: RadarScheduler = Depends(get_scheduler),
    ) -> dict[str, Any]:
        summary = repo.get_dashboard_summary(days=days)
        summary["scheduler"] = scheduler.status()
        return summary

    @application.get("/api/opportunities", dependencies=[Depends(verify_api_token)])
    def list_opportunities(
        min_score: int | None = Query(default=None, ge=0, le=100),
        max_score: int | None = Query(default=None, ge=0, le=100),
        min_fit_score: int | None = Query(default=None, ge=0, le=100),
        quadrant: str | None = Query(default=None),
        track: str | None = Query(default=None),
        kind: str | None = Query(default=None),
        evidence_tier: str | None = Query(default=None),
        category: str | None = Query(default=None),
        platform: str | None = Query(default=None),
        feedback: str | None = Query(default=None),
        workflow_stage: str | None = Query(default=None),
        resonance_only: bool = Query(default=False),
        include_unscored: bool = Query(default=True),
        q: str | None = Query(default=None),
        sort_by: str = Query(default="last_seen_at"),
        limit: int = Query(default=20, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        items, total = repo.list_opportunities(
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
            limit=limit,
            offset=offset,
        )
        return {
            "items": items,
            "total": total,
            "limit": limit,
            "offset": offset,
            "has_more": (offset + len(items)) < total,
        }

    @application.post(
        "/api/opportunities",
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(verify_api_token)],
    )
    async def create_opportunity_endpoint(
        payload: OpportunityCreateRequest,
        repo: BaseRepository = Depends(get_repository),
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        llm = mcp_llm_client_factory(cfg) if mcp_llm_client_factory is not None else None
        notifier = mcp_notifier_factory(cfg) if mcp_notifier_factory is not None else None
        return await create_or_merge_opportunity(
            payload,
            repository=repo,
            settings=cfg,
            llm_client=llm,
            notifier=notifier,
        )

    @application.get(
        "/api/opportunities/semantic-search",
        dependencies=[Depends(verify_api_token)],
    )
    async def semantic_search_opportunities(
        q: str = Query(min_length=1, max_length=300),
        threshold: float = Query(default=0.65, ge=0.1, le=0.99),
        lookback_days: int = Query(default=30, ge=1, le=365),
        limit: int = Query(default=10, ge=1, le=30),
        repo: BaseRepository = Depends(get_repository),
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        llm = mcp_llm_client_factory(cfg) if mcp_llm_client_factory is not None else LLMClient(cfg)
        return await semantic_search_opportunities_service(
            query=q,
            repository=repo,
            settings=cfg,
            llm_client=llm,
            threshold=threshold,
            lookback_days=lookback_days,
            limit=limit,
            compact_summary=False,
        )

    @application.get(
        "/api/opportunities/{opportunity_id}",
        dependencies=[Depends(verify_api_token)],
    )
    def get_opportunity_detail(
        opportunity_id: str,
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        opp = repo.get_opportunity_by_id(opportunity_id)
        if not opp:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Opportunity not found",
            )
        linked_signals = repo.get_linked_raw_signals(opportunity_id)
        latest_report = repo.get_latest_opportunity_report(opportunity_id)
        theme = (
            repo.get_problem_theme_by_id(str(opp["theme_id"]))
            if opp.get("theme_id")
            else None
        )
        return {
            **opp,
            "linked_signals": linked_signals,
            "latest_report": latest_report,
            "theme": theme,
        }

    @application.get(
        "/api/opportunities/{opportunity_id}/reports",
        dependencies=[Depends(verify_api_token)],
    )
    def list_opportunity_reports(
        opportunity_id: str,
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        opp = repo.get_opportunity_by_id(opportunity_id)
        if not opp:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Opportunity not found",
            )
        items = repo.list_opportunity_reports(opportunity_id)
        return {
            "opportunity_id": opportunity_id,
            "deep_dive_status": opp.get("deep_dive_status") or "none",
            "items": items,
        }

    @application.post(
        "/api/opportunities/{opportunity_id}/deep-dive",
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[Depends(verify_api_token)],
    )
    async def trigger_opportunity_deep_dive(
        opportunity_id: str,
        repo: BaseRepository = Depends(get_repository),
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        opp = repo.get_opportunity_by_id(opportunity_id)
        if not opp:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Opportunity not found",
            )
        if opp.get("deep_dive_status") in ("queued", "running"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Deep dive is already queued or running",
            )

        repo.update_opportunity_deep_dive_status(opportunity_id, "queued")

        async def _run_job() -> None:
            try:
                if deep_dive_runner is not None:
                    await deep_dive_runner(opportunity_id)
                else:
                    agent = DeepDiveAgent(cfg, repo)
                    await agent.run(opportunity_id, notify_telegram=True)
            except Exception as exc:
                logger.exception("API 触发 Deep Dive 失败 (opp=%s): %s", opportunity_id, exc)

        task = asyncio.create_task(_run_job())
        application.state.deep_dive_tasks.add(task)
        task.add_done_callback(application.state.deep_dive_tasks.discard)

        return {
            "accepted": True,
            "opportunity_id": opportunity_id,
            "deep_dive_status": "queued",
        }

    @application.patch(
        "/api/opportunities/{opportunity_id}",
        dependencies=[Depends(verify_api_token)],
    )
    def patch_opportunity(
        opportunity_id: str,
        payload: OpportunityPatchRequest,
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        updated = repo.update_opportunity_details(
            opportunity_id,
            user_feedback=payload.user_feedback,
            workflow_stage=payload.workflow_stage,
            user_notes=payload.user_notes,
            is_public=payload.is_public,
            feedback_tags=payload.feedback_tags,
            validation_outcome=payload.validation_outcome,
        )
        if not updated:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Opportunity not found",
            )
        return updated

    @application.get("/api/sources", dependencies=[Depends(verify_api_token)])
    def list_sources(
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        role_fallback: dict[str, str] = {}
        try:
            cfg = load_sources_config()
            role_fallback = {s.name: s.role for s in cfg.sources}
        except Exception:
            cfg = None

        sources = repo.list_sources_status()
        if not sources and cfg is not None:
            try:
                repo.sync_sources_config(cfg.sources)
                sources = repo.list_sources_status()
            except Exception as exc:
                logger.warning("读取并同步 sources_config 失败: %s", exc)
        runs = repo.list_pipeline_runs(limit=14)
        quality_metrics = repo.get_source_quality_metrics()
        all_opps, _ = repo.list_opportunities(limit=300, offset=0)
        health_roi_map = compute_source_health_and_roi(sources, runs, all_opps)
        return {
            "items": _aggregate_sources_with_runs(
                sources,
                runs,
                quality_metrics,
                role_fallback=role_fallback,
                health_roi_map=health_roi_map,
            )
        }

    @application.get("/api/supply-signals", dependencies=[Depends(verify_api_token)])
    def list_supply_signals(
        limit: int = Query(default=30, ge=1, le=100),
        source_name: str | None = Query(default=None),
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        items = repo.list_supply_signals(limit=limit, source_name=source_name)
        return {"items": items, "total": len(items)}

    @application.get("/api/themes", dependencies=[Depends(verify_api_token)])
    def list_themes(
        status_filter: str | None = Query(default=None, alias="status"),
        watched_only: bool = Query(default=False),
        category: str | None = Query(default=None),
        q: str | None = Query(default=None),
        sort_by: str = Query(default="theme_score"),
        limit: int = Query(default=30, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        items, total = repo.list_problem_themes(
            status=status_filter,
            watched_only=watched_only,
            category=category,
            query=q,
            sort_by=sort_by,
            limit=limit,
            offset=offset,
        )
        all_themes, all_total = repo.list_problem_themes(limit=500, offset=0)
        summary = {
            "total_themes": all_total,
            "accelerating_count": sum(
                1 for t in all_themes if t.get("status") == "accelerating"
            ),
            "watched_count": sum(1 for t in all_themes if bool(t.get("is_watched"))),
            "validated_count": sum(
                1 for t in all_themes if t.get("status") == "validated"
            ),
        }
        return {
            "items": items,
            "total": total,
            "limit": limit,
            "offset": offset,
            "summary": summary,
        }

    @application.post("/api/themes/rebuild", dependencies=[Depends(verify_api_token)])
    def rebuild_themes(
        payload: ThemeRebuildRequest | None = None,
        repo: BaseRepository = Depends(get_repository),
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        days = payload.days if payload else 90
        return rebuild_themes_from_history(repo, cfg, days=days)

    @application.get("/api/themes/{theme_id}", dependencies=[Depends(verify_api_token)])
    def get_theme_detail(
        theme_id: str,
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        theme = repo.get_problem_theme_by_id(theme_id)
        if not theme:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Problem theme not found",
            )
        opps = repo.list_opportunities_by_theme(theme_id, limit=100)
        metrics = compute_theme_metrics(
            opps, current_status=str(theme.get("status") or "emerging")
        )
        timeline = build_theme_evidence_timeline(opps)
        return {
            **theme,
            "evidence_breakdown": metrics["evidence_breakdown"],
            "opportunities": opps,
            "evidence_timeline": timeline,
        }

    @application.patch("/api/themes/{theme_id}", dependencies=[Depends(verify_api_token)])
    async def patch_theme(
        theme_id: str,
        payload: ThemePatchRequest,
        repo: BaseRepository = Depends(get_repository),
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        updates = payload.model_dump(exclude_none=True)
        if "title" in updates or "summary" in updates:
            existing = repo.get_problem_theme_by_id(theme_id)
            if not existing:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Problem theme not found",
                )
            anchor_text = build_theme_anchor_text(
                str(updates.get("title") if "title" in updates else existing.get("title") or ""),
                str(updates.get("summary") if "summary" in updates else existing.get("summary") or ""),
            )
            if anchor_text:
                try:
                    llm = (
                        mcp_llm_client_factory(cfg)
                        if mcp_llm_client_factory is not None
                        else LLMClient(cfg)
                    )
                    updates["title_embedding"] = await llm.embed(anchor_text)
                except Exception as exc:
                    logger.debug("更新主题 %s title_embedding 失败（忽略继续）: %s", theme_id, exc)
        updated = repo.update_problem_theme(theme_id, updates)
        if not updated:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Problem theme not found",
            )
        return updated

    @application.get("/api/metrics/north-star", dependencies=[Depends(verify_api_token)])
    def get_north_star_metrics(
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        opps, _ = repo.list_opportunities(limit=300, offset=0)
        themes, _ = repo.list_problem_themes(limit=300, offset=0)
        runs = repo.list_pipeline_runs(limit=30)
        sources = repo.list_sources_status()
        audit_stats = repo.get_audit_stats(days=30)
        source_hr = compute_source_health_and_roi(sources, runs, opps)
        return compute_north_star_metrics(opps, themes, audit_stats, source_hr)

    @application.get("/api/audit/rejected-sample", dependencies=[Depends(verify_api_token)])
    def get_rejected_audit_sample(
        days: int = Query(default=14, ge=1, le=90),
        limit: int = Query(default=12, ge=1, le=50),
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        items = repo.sample_rejected_signals_for_audit(days=days, limit=limit)
        stats = repo.get_audit_stats(days=30)
        return {"items": items, "stats": stats}

    @application.post("/api/audit/signals/{signal_id}", dependencies=[Depends(verify_api_token)])
    def submit_signal_audit(
        signal_id: str,
        payload: SignalAuditRequest,
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        updated = repo.record_signal_audit_verdict(
            signal_id, payload.verdict, note=payload.note
        )
        if not updated:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Signal not found",
            )
        stats = repo.get_audit_stats(days=30)
        return {"signal": updated, "stats": stats}

    @application.get("/api/source-proposals", dependencies=[Depends(verify_api_token)])
    def list_source_proposals(
        status_filter: str | None = Query(default=None, alias="status"),
        limit: int = Query(default=30, ge=1, le=100),
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        items = repo.list_source_proposals(status=status_filter, limit=limit)
        return {"items": items, "total": len(items)}

    @application.post("/api/source-proposals/generate", dependencies=[Depends(verify_api_token)])
    async def generate_source_proposals(
        payload: ProposalGenerateRequest | None = None,
        repo: BaseRepository = Depends(get_repository),
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        agent = SourceExpanderAgent(cfg, repo)
        created = await agent.generate_proposals(
            include_dynamic_discovery=(
                payload.include_dynamic_discovery if payload else True
            )
        )
        return {"items": created, "created_count": len(created)}

    @application.post(
        "/api/source-proposals/{proposal_id}/resolve",
        dependencies=[Depends(verify_api_token)],
    )
    def resolve_source_proposal(
        proposal_id: str,
        payload: ProposalResolveRequest,
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        proposals = repo.list_source_proposals(limit=200)
        target = next((p for p in proposals if str(p.get("id")) == proposal_id), None)
        if not target:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Source proposal not found",
            )
        if payload.action == "reject":
            updated = repo.update_source_proposal_status(proposal_id, "rejected")
            return {"proposal": updated, "updated_source": None}

        sources = repo.list_sources_status()
        src_row = next(
            (s for s in sources if s.get("source_name") == target.get("target_source_name")),
            None,
        )
        if not src_row:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Target source {target.get('target_source_name')} not found",
            )
        merged_cfg = apply_proposal_to_source_config(target, src_row.get("config_json"))
        updated_source = repo.update_source_config(
            str(src_row["source_name"]), config_json=merged_cfg
        )
        updated_prop = repo.update_source_proposal_status(proposal_id, "approved")
        return {"proposal": updated_prop, "updated_source": updated_source}

    @application.patch(
        "/api/sources/{source_name}",
        dependencies=[Depends(verify_api_token)],
    )
    def toggle_source(
        source_name: str,
        payload: SourceToggleRequest,
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        updated = repo.update_source_config(
            source_name,
            enabled=payload.enabled,
            config_json=payload.config_json,
        )
        if not updated:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Source not found",
            )
        return updated

    @application.get("/api/runs", dependencies=[Depends(verify_api_token)])
    def list_runs(
        limit: int = Query(default=20, ge=1, le=100),
        repo: BaseRepository = Depends(get_repository),
        scheduler: RadarScheduler = Depends(get_scheduler),
    ) -> dict[str, Any]:
        return {
            "items": repo.list_pipeline_runs(limit=limit),
            "scheduler": scheduler.status(),
        }

    @application.get("/api/runs/{run_id}/signals", dependencies=[Depends(verify_api_token)])
    def list_run_signals(
        run_id: str,
        status_filter: str | None = Query(default=None, alias="status"),
        limit: int = Query(default=200, ge=1, le=500),
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        run_row = repo.get_pipeline_run(run_id)
        if not run_row:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Pipeline run not found",
            )
        result = repo.list_run_signals(
            run_id, status_filter=status_filter, limit=limit
        )
        return {
            "run": run_row,
            "items": result["items"],
            "counts": result["counts"],
            "fallback_by_time": result["fallback_by_time"],
        }

    @application.post(
        "/api/signals/{signal_id}/rescue",
        dependencies=[Depends(verify_api_token)],
    )
    def rescue_signal(
        signal_id: str,
        payload: SignalRescueRequest | None = None,
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        updated = repo.rescue_raw_signal(
            signal_id, note=(payload.note if payload else None)
        )
        if not updated:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Signal not found",
            )
        return {
            "signal": updated,
            "message": "已从淘汰列表捞回并重置为待评估，同时纳入初筛正样本学习",
        }

    @application.post(
        "/api/runs/trigger",
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[Depends(verify_api_token)],
    )
    async def trigger_manual_run(
        payload: ManualRunRequest,
        scheduler: RadarScheduler = Depends(get_scheduler),
    ) -> dict[str, Any]:
        started = scheduler.trigger_run(
            sources=payload.sources,
            skip_collect=payload.skip_collect,
            no_push=payload.no_push,
            dry_run=payload.dry_run,
            max_pending=payload.max_pending,
        )
        if not started:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A pipeline run is already in progress",
            )
        return {
            "accepted": True,
            "message": "Pipeline run started in background",
            "scheduler": scheduler.status(),
        }

    @application.get("/api/scheduler", dependencies=[Depends(verify_api_token)])
    def get_scheduler_config(
        scheduler: RadarScheduler = Depends(get_scheduler),
    ) -> dict[str, Any]:
        return scheduler.status()

    @application.patch("/api/scheduler", dependencies=[Depends(verify_api_token)])
    def update_scheduler_config(
        payload: SchedulerConfigUpdateRequest,
        repo: BaseRepository = Depends(get_repository),
        scheduler: RadarScheduler = Depends(get_scheduler),
    ) -> dict[str, Any]:
        try:
            updated = scheduler.update_config(
                enabled=payload.enabled,
                cron=payload.cron,
                timezone=payload.timezone,
                weekly_digest_enabled=payload.weekly_digest_enabled,
                weekly_digest_cron=payload.weekly_digest_cron,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc
        repo.upsert_app_setting("scheduler", scheduler.export_config())
        return updated

    async def _build_enrichment_status_payload(
        cfg: Settings, *, include_balance: bool = False
    ) -> dict[str, Any]:
        login = cfg.dataforseo_login.strip()
        masked_login = (
            f"{login[:4]}***{login[-3:]}" if len(login) >= 8 else ("***" if login else "")
        )
        bal_info: dict[str, Any] = {
            "balance_usd": None,
            "estimated_runs_left": None,
            "balance_status": "unconfigured" if not cfg.has_dataforseo else "unknown",
            "error": None,
        }
        if include_balance and cfg.has_dataforseo:
            bal_info = await fetch_dataforseo_balance(
                login=cfg.dataforseo_login,
                password=cfg.dataforseo_password,
                timeout=4.0,
            )
        return {
            "enable_dataforseo": bool(cfg.enable_dataforseo),
            "dataforseo_configured": cfg.has_dataforseo,
            "dataforseo_login_masked": masked_login,
            "dataforseo_location_code": int(cfg.dataforseo_location_code),
            "dataforseo_language_code": str(cfg.dataforseo_language_code),
            "dataforseo_balance_usd": bal_info.get("balance_usd"),
            "dataforseo_estimated_runs_left": bal_info.get("estimated_runs_left"),
            "dataforseo_balance_status": bal_info.get("balance_status", "unknown"),
            "dataforseo_balance_error": bal_info.get("error"),
            "enable_pre_score_enrichment": bool(cfg.enable_pre_score_enrichment),
            "enrichment_max_candidates": int(cfg.enrichment_max_candidates),
            "serper_configured": bool(cfg.serper_api_key.strip()),
            "crux_enabled": bool(cfg.enable_crux_lookup),
        }

    @application.get("/api/enrichment", dependencies=[Depends(verify_api_token)])
    async def get_enrichment_config(
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        return await _build_enrichment_status_payload(cfg, include_balance=True)

    @application.patch("/api/enrichment", dependencies=[Depends(verify_api_token)])
    async def update_enrichment_config(
        payload: EnrichmentConfigUpdateRequest,
        repo: BaseRepository = Depends(get_repository),
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        if payload.enable_dataforseo is True and not cfg.has_dataforseo:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="未配置 DATAFORSEO_LOGIN / DATAFORSEO_PASSWORD，无法开启 DataForSEO 查量",
            )
        if payload.enable_dataforseo is not None:
            cfg.enable_dataforseo = bool(payload.enable_dataforseo)
        if payload.dataforseo_location_code is not None:
            cfg.dataforseo_location_code = int(payload.dataforseo_location_code)
        if payload.dataforseo_language_code is not None:
            cfg.dataforseo_language_code = payload.dataforseo_language_code.strip().lower()

        repo.upsert_app_setting(
            "enrichment",
            {
                "enable_dataforseo": cfg.enable_dataforseo,
                "dataforseo_location_code": cfg.dataforseo_location_code,
                "dataforseo_language_code": cfg.dataforseo_language_code,
            },
        )
        return await _build_enrichment_status_payload(cfg, include_balance=True)

    @application.get("/api/llm", dependencies=[Depends(verify_api_token)])
    def get_llm_config(
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        return _build_llm_status_payload(cfg)

    @application.patch("/api/llm", dependencies=[Depends(verify_api_token)])
    def update_llm_config(
        payload: LlmConfigUpdateRequest,
        repo: BaseRepository = Depends(get_repository),
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        target_provider = (
            payload.llm_provider if payload.llm_provider is not None else cfg.llm_provider
        ).strip().lower()
        if target_provider == "gemini" and not cfg.gemini_api_key.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="未配置 GEMINI_API_KEY，无法切换到 Gemini 引擎",
            )
        if target_provider == "openai_compatible" and not cfg.openai_api_key.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="未配置 OPENAI_API_KEY，无法切换到 ChatGPT 中转站",
            )
        if target_provider == "deepseek" and not cfg.deepseek_api_key.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="未配置 DEEPSEEK_API_KEY，无法切换到 DeepSeek",
            )

        cfg.llm_provider = target_provider
        if payload.llm_triage_model is not None:
            cfg.llm_triage_model = payload.llm_triage_model.strip()
        if payload.llm_scorer_model is not None:
            cfg.llm_scorer_model = payload.llm_scorer_model.strip()
        if payload.llm_triage_reasoning_effort is not None:
            cfg.llm_triage_reasoning_effort = payload.llm_triage_reasoning_effort
        if payload.llm_scorer_reasoning_effort is not None:
            cfg.llm_scorer_reasoning_effort = payload.llm_scorer_reasoning_effort
        if payload.openai_wire_api is not None:
            cfg.openai_wire_api = payload.openai_wire_api

        repo.upsert_app_setting(
            "llm",
            {
                "llm_provider": cfg.llm_provider,
                "llm_triage_model": cfg.llm_triage_model,
                "llm_scorer_model": cfg.llm_scorer_model,
                "llm_triage_reasoning_effort": cfg.llm_triage_reasoning_effort,
                "llm_scorer_reasoning_effort": cfg.llm_scorer_reasoning_effort,
                "openai_wire_api": cfg.openai_wire_api,
            },
        )
        return _build_llm_status_payload(cfg)

    @application.get("/api/llm/openai-models", dependencies=[Depends(verify_api_token)])
    async def list_openai_proxy_models(
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        if not cfg.openai_api_key.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="未配置 OPENAI_API_KEY",
            )
        base = normalize_openai_base_url(cfg.openai_base_url) or "https://api.openai.com/v1"
        headers = {
            "Authorization": f"Bearer {cfg.openai_api_key.strip()}",
            **cfg.openai_extra_headers_dict,
        }
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(f"{base}/models", headers=headers)
                resp.raise_for_status()
                body = resp.json()
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"拉取中转站模型列表失败: {exc}",
            ) from exc

        models = [
            str(m.get("id"))
            for m in (body.get("data") or [])
            if isinstance(m, dict) and m.get("id")
        ]
        return {
            "base_url": base,
            "models": models,
            "total": len(models),
        }

    @application.post("/api/llm/test", dependencies=[Depends(verify_api_token)])
    async def test_llm_connection(
        payload: LlmTestRequest,
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        provider = (payload.llm_provider or cfg.llm_provider).strip().lower()
        model = (payload.model or cfg.llm_triage_model).strip()
        effort = payload.reasoning_effort or cfg.llm_triage_reasoning_effort
        wire_api = payload.openai_wire_api or cfg.openai_wire_api

        test_cfg = cfg.model_copy(
            update={
                "llm_provider": provider,
                "openai_wire_api": wire_api,
            }
        )
        llm = LLMClient(test_cfg)
        t0 = time.perf_counter()
        try:
            out = await llm.chat_json(
                model=model,
                system_prompt='Return strictly JSON: {"ok": true, "note": "一句话中文连通测试"}',
                user_prompt="Evaluate briefly: Shopify merchants complain Klaviyo billing spikes.",
                temperature=0.1,
                reasoning_effort=effort,
            )
            return {
                "ok": True,
                "latency_ms": round((time.perf_counter() - t0) * 1000),
                "provider": provider,
                "model": model,
                "wire_api": wire_api if provider == "openai_compatible" else "native",
                "usage": llm.usage_stats,
                "note": str(out.get("note") or out)[:180],
                "error": None,
            }
        except Exception as exc:
            return {
                "ok": False,
                "latency_ms": round((time.perf_counter() - t0) * 1000),
                "provider": provider,
                "model": model,
                "wire_api": wire_api if provider == "openai_compatible" else "native",
                "usage": llm.usage_stats,
                "note": None,
                "error": str(exc)[:300],
            }

    @application.get("/api/blacklist", dependencies=[Depends(verify_api_token)])
    def get_blacklist(
        include_inactive: bool = Query(default=False),
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        items = repo.list_blacklist_rules(include_inactive=include_inactive)
        return {"items": items, "total": len(items)}

    @application.post(
        "/api/blacklist",
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(verify_api_token)],
    )
    def create_blacklist_rule(
        payload: BlacklistCreateRequest,
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        clean_kw = payload.keyword.strip()
        if not clean_kw:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Keyword cannot be blank",
            )
        return repo.add_blacklist_rule(clean_kw, reason=payload.reason)

    @application.delete(
        "/api/blacklist/{keyword:path}",
        dependencies=[Depends(verify_api_token)],
    )
    def remove_blacklist_rule(
        keyword: str,
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        deleted = repo.delete_blacklist_rule(keyword)
        if not deleted:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Blacklist keyword not found",
            )
        return {"deleted": True, "keyword": keyword.strip()}

    @application.get("/api/negative-samples", dependencies=[Depends(verify_api_token)])
    def get_negative_samples(
        repo: BaseRepository = Depends(get_repository),
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        items = repo.get_recent_negative_samples(
            min_score=cfg.min_push_score,
            lookback_days=cfg.negative_sample_days,
            limit=cfg.negative_sample_limit,
        )
        return {"items": items, "total": len(items)}

    @application.get("/api/founder-profile", dependencies=[Depends(verify_api_token)])
    def get_founder_profile(
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        saved = repo.get_app_setting("founder_profile")
        raw_val = saved.get("value_json") if isinstance(saved, dict) else None
        normalized = normalize_founder_profile(raw_val)
        return {
            "profile": normalized,
            "configured": is_founder_profile_configured(normalized),
            "updated_at": saved.get("updated_at") if isinstance(saved, dict) else None,
            "presets": FOUNDER_PROFILE_PRESETS,
        }

    @application.put("/api/founder-profile", dependencies=[Depends(verify_api_token)])
    def update_founder_profile(
        payload: FounderProfileUpdateRequest,
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        normalized = normalize_founder_profile(payload.model_dump())
        saved = repo.upsert_app_setting("founder_profile", normalized)
        return {
            "profile": normalized,
            "configured": is_founder_profile_configured(normalized),
            "updated_at": saved.get("updated_at") if isinstance(saved, dict) else None,
            "presets": FOUNDER_PROFILE_PRESETS,
        }

    @application.get("/api/preferences", dependencies=[Depends(verify_api_token)])
    def get_preferences(
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        profile = repo.get_preference_profile("default")
        starred_samples = repo.list_feedback_samples(feedback="starred", limit=20)
        dismissed_samples = repo.list_feedback_samples(feedback="dismissed", limit=20)
        return {
            "profile": profile,
            "starred_samples": starred_samples,
            "dismissed_samples": dismissed_samples,
            "reason_presets": {
                "starred": STAR_REASON_TAGS,
                "dismissed": DISMISS_REASON_TAGS,
            },
        }

    @application.put("/api/preferences", dependencies=[Depends(verify_api_token)])
    def update_preferences(
        payload: PreferenceProfileUpdateRequest,
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        existing = repo.get_preference_profile("default") or {}
        return repo.upsert_preference_profile(
            {
                "summary_md": payload.summary_md,
                "preferred_patterns": payload.preferred_patterns,
                "rejected_patterns": payload.rejected_patterns,
                "suggested_blacklist": payload.suggested_blacklist,
                "sample_counts": existing.get("sample_counts") or {},
            },
            profile_key="default",
        )

    @application.post("/api/preferences/distill", dependencies=[Depends(verify_api_token)])
    async def distill_preferences(
        repo: BaseRepository = Depends(get_repository),
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        learner = PreferenceLearner(cfg, repo)
        try:
            return await learner.distill_profile()
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc

    def _build_publisher(cfg: Settings, repo: BaseRepository) -> Any:
        if publisher_factory is not None:
            return publisher_factory(cfg, repo)
        return ContentPublisher(cfg, repo)

    def _sanitize_public_edition(edition: dict[str, Any]) -> dict[str, Any]:
        drafts = edition.get("drafts_json") or {}
        return {
            "id": edition.get("id"),
            "edition_key": edition.get("edition_key"),
            "title": edition.get("title"),
            "subtitle": edition.get("subtitle", ""),
            "period_days": edition.get("period_days", 7),
            "clusters_json": list(edition.get("clusters_json") or []),
            "drafts_json": {
                "newsletter_md": str(drafts.get("newsletter_md") or ""),
            },
            "is_public": bool(edition.get("is_public")),
            "created_at": edition.get("created_at"),
            "updated_at": edition.get("updated_at"),
        }

    @application.get("/api/digests", dependencies=[Depends(verify_api_token)])
    def list_digests(
        limit: int = Query(default=20, ge=1, le=50),
        repo: BaseRepository = Depends(get_repository),
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        items = repo.list_digest_editions(limit=limit, public_only=False)
        return {
            "items": items,
            "total": len(items),
            "has_telegram_channel": cfg.has_telegram_channel,
        }

    @application.get("/api/digests/{edition_id}", dependencies=[Depends(verify_api_token)])
    def get_digest_detail(
        edition_id: str,
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        edition = repo.get_digest_edition_by_id(edition_id)
        if not edition:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Digest edition not found",
            )
        return edition

    @application.post(
        "/api/digests/generate",
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(verify_api_token)],
    )
    async def generate_digest_edition(
        payload: DigestGenerateRequest,
        repo: BaseRepository = Depends(get_repository),
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        publisher = _build_publisher(cfg, repo)
        try:
            edition = await publisher.generate_digest(
                days=payload.days,
                opportunity_ids=payload.opportunity_ids,
                edition_key=payload.edition_key,
                topic=payload.topic,
                max_opportunities=payload.max_opportunities,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
        return edition

    @application.patch("/api/digests/{edition_id}", dependencies=[Depends(verify_api_token)])
    def patch_digest_edition(
        edition_id: str,
        payload: DigestPatchRequest,
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        updates = payload.model_dump(exclude_none=True)
        if not updates:
            existing = repo.get_digest_edition_by_id(edition_id)
            if not existing:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Digest edition not found",
                )
            return existing
        updated = repo.update_digest_edition(edition_id, updates)
        if not updated:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Digest edition not found",
            )
        return updated

    @application.post(
        "/api/digests/{edition_id}/publish/telegram",
        dependencies=[Depends(verify_api_token)],
    )
    async def publish_digest_to_telegram(
        edition_id: str,
        payload: DigestTelegramPublishRequest | None = None,
        repo: BaseRepository = Depends(get_repository),
        cfg: Settings = Depends(get_app_settings),
    ) -> dict[str, Any]:
        existing = repo.get_digest_edition_by_id(edition_id)
        if not existing:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Digest edition not found",
            )
        publisher = _build_publisher(cfg, repo)
        try:
            return await publisher.publish_to_telegram_channel(
                edition_id,
                custom_html=payload.custom_html if payload else None,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc

    @application.get("/api/public/digest")
    def get_public_digest(
        edition_id: str | None = Query(default=None),
        limit: int = Query(default=20, ge=1, le=50),
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        """无需鉴权的公开周报与精选商机墙接口，严格返回脱敏字段。"""
        public_editions = repo.list_digest_editions(limit=20, public_only=True)
        sanitized_editions = [_sanitize_public_edition(ed) for ed in public_editions]

        active_edition: dict[str, Any] | None = None
        if edition_id:
            matched = next(
                (ed for ed in sanitized_editions if str(ed.get("id")) == edition_id),
                None,
            )
            if not matched:
                raw_ed = repo.get_digest_edition_by_id(edition_id)
                if raw_ed and bool(raw_ed.get("is_public")):
                    matched = _sanitize_public_edition(raw_ed)
                else:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail="Public digest edition not found",
                    )
            active_edition = matched
        elif sanitized_editions:
            active_edition = sanitized_editions[0]

        public_opportunities = repo.list_public_opportunities(limit=limit)
        return {
            "active_edition": active_edition,
            "editions": sanitized_editions,
            "opportunities": public_opportunities,
            "total_opportunities": len(public_opportunities),
        }

    return application


app = create_app()
