from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware

from agents.deep_dive import DeepDiveAgent
from agents.learner import (
    DISMISS_REASON_TAGS,
    STAR_REASON_TAGS,
    PreferenceLearner,
)
from agents.publisher import ContentPublisher
from api.deps import get_app_settings, get_repository, get_scheduler, verify_api_token
from api.scheduler import PipelineRunner, RadarScheduler
from api.schemas import (
    BlacklistCreateRequest,
    DigestGenerateRequest,
    DigestPatchRequest,
    DigestTelegramPublishRequest,
    ManualRunRequest,
    OpportunityPatchRequest,
    PreferenceProfileUpdateRequest,
    SchedulerConfigUpdateRequest,
    SourceToggleRequest,
)
from config.settings import Settings, get_settings, load_sources_config
from db.repository import BaseRepository, create_repository
from pipeline.llm_client import LLMClient

logger = logging.getLogger("opportunity_radar.api")


def _aggregate_sources_with_runs(
    sources: list[dict[str, Any]],
    runs: list[dict[str, Any]],
    quality_metrics: dict[str, dict[str, Any]] | None = None,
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
        enriched.append(
            {
                **src,
                "metrics": {
                    **metrics,
                    "avg_pass_rate": avg_pass_rate,
                },
                "quality": quality,
            }
        )
    return enriched


def create_app(
    *,
    settings: Settings | None = None,
    repository: BaseRepository | None = None,
    enable_scheduler: bool | None = None,
    pipeline_runner: PipelineRunner | None = None,
    deep_dive_runner: Callable[[str], Awaitable[dict[str, Any]]] | None = None,
    publisher_factory: Callable[[Settings, BaseRepository], Any] | None = None,
) -> FastAPI:
    resolved_settings = settings or get_settings()
    should_start_scheduler = True if enable_scheduler is None else enable_scheduler

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        owns_repo = repository is None
        repo = repository or create_repository(resolved_settings, dry_run=False)
        app_instance.state.settings = resolved_settings
        app_instance.state.repository = repo
        app_instance.state.owns_repository = owns_repo
        app_instance.state.deep_dive_tasks = set()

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
            yield
        finally:
            scheduler.shutdown()
            if owns_repo:
                close_fn = getattr(repo, "close", None)
                if callable(close_fn):
                    close_fn()

    application = FastAPI(
        title="Opportunity Radar API",
        version="0.3.0",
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

    @application.get("/health")
    def health_check(
        repo: BaseRepository = Depends(get_repository),
        scheduler: RadarScheduler = Depends(get_scheduler),
    ) -> dict[str, Any]:
        return {
            "status": "ok",
            "repository_type": type(repo).__name__,
            "scheduler": scheduler.status(),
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
        category: str | None = Query(default=None),
        platform: str | None = Query(default=None),
        feedback: str | None = Query(default=None),
        workflow_stage: str | None = Query(default=None),
        resonance_only: bool = Query(default=False),
        q: str | None = Query(default=None),
        sort_by: str = Query(default="last_seen_at"),
        limit: int = Query(default=20, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
        repo: BaseRepository = Depends(get_repository),
    ) -> dict[str, Any]:
        items, total = repo.list_opportunities(
            min_score=min_score,
            category=category,
            platform=platform,
            feedback=feedback,
            workflow_stage=workflow_stage,
            resonance_only=resonance_only,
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
        }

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
        llm = LLMClient(cfg)
        embedding = await llm.embed(q.strip())
        matches = repo.match_similar_opportunities(
            query_embedding=embedding,
            match_threshold=threshold,
            lookback_days=lookback_days,
            match_count=limit,
        )
        results: list[dict[str, Any]] = []
        for m in matches:
            opp = repo.get_opportunity_by_id(str(m["id"]))
            if opp:
                results.append({**opp, "similarity": float(m.get("similarity") or 0.0)})
        return {"query": q, "items": results, "total": len(results)}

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
        return {
            **opp,
            "linked_signals": linked_signals,
            "latest_report": latest_report,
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
        sources = repo.list_sources_status()
        if not sources:
            try:
                cfg = load_sources_config()
                repo.sync_sources_config(cfg.sources)
                sources = repo.list_sources_status()
            except Exception as exc:
                logger.warning("读取并同步 sources_config 失败: %s", exc)
        runs = repo.list_pipeline_runs(limit=14)
        quality_metrics = repo.get_source_quality_metrics()
        return {"items": _aggregate_sources_with_runs(sources, runs, quality_metrics)}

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
