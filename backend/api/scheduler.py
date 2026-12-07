from __future__ import annotations

import argparse
import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from config.settings import Settings
from main import run_pipeline

logger = logging.getLogger("opportunity_radar.scheduler")

PipelineRunner = Callable[[argparse.Namespace], Awaitable[dict[str, Any]]]
WeeklyDigestRunner = Callable[[], Awaitable[dict[str, Any]]]


def _validate_cron_and_timezone(cron_expr: str, tz_name: str) -> CronTrigger:
    clean_tz = (tz_name or "").strip()
    if not clean_tz:
        raise ValueError("时区不能为空")
    try:
        ZoneInfo(clean_tz)
    except (ZoneInfoNotFoundError, Exception) as exc:
        raise ValueError(f"无效时区 '{tz_name}': {exc}") from exc

    clean_cron = " ".join((cron_expr or "").strip().split())
    parts = clean_cron.split(" ")
    if len(parts) != 5:
        raise ValueError(
            f"无效 Cron 表达式 '{cron_expr}'：需要标准的 5 段表达式（分 时 日 月 周）"
        )
    try:
        return CronTrigger.from_crontab(clean_cron, timezone=clean_tz)
    except Exception as exc:
        raise ValueError(f"无效 Cron 表达式 '{cron_expr}': {exc}") from exc


class RadarScheduler:
    """APScheduler 定时调度器与手动异步触发封装（带并发防重入锁与运行时热更新）。"""

    def __init__(
        self,
        settings: Settings,
        pipeline_runner: PipelineRunner | None = None,
        weekly_digest_runner: WeeklyDigestRunner | None = None,
    ) -> None:
        self.settings = settings
        self.pipeline_runner = pipeline_runner or run_pipeline
        self.weekly_digest_runner = weekly_digest_runner
        self.enabled: bool = bool(settings.scheduler_enabled)
        self.cron: str = settings.scheduler_cron
        self.timezone: str = settings.scheduler_timezone
        self.weekly_digest_enabled: bool = bool(settings.weekly_digest_enabled)
        self.weekly_digest_cron: str = settings.weekly_digest_cron
        self._scheduler = AsyncIOScheduler(timezone=self.timezone)
        self._lock = asyncio.Lock()
        self._is_running = False
        self._started = False
        self._last_trigger_at: str | None = None
        self._last_finished_at: str | None = None
        self._last_error: str | None = None
        self._progress: dict[str, Any] | None = None
        self._last_run_id: str | None = None
        self._last_run_summary: dict[str, Any] | None = None
        self._last_weekly_digest_at: str | None = None
        self._last_weekly_digest_error: str | None = None
        self._active_task: asyncio.Task[Any] | None = None

    def _sync_jobs(self) -> None:
        """按当前内存配置即时同步 APScheduler 注册任务。"""
        if not self._started:
            return

        if self.enabled:
            daily_trigger = _validate_cron_and_timezone(self.cron, self.timezone)
            self._scheduler.add_job(
                self._scheduled_job,
                trigger=daily_trigger,
                id="daily_radar_job",
                replace_existing=True,
            )
        elif self._scheduler.get_job("daily_radar_job") is not None:
            self._scheduler.remove_job("daily_radar_job")

        if self.weekly_digest_enabled and self.weekly_digest_runner is not None:
            weekly_trigger = _validate_cron_and_timezone(
                self.weekly_digest_cron, self.timezone
            )
            self._scheduler.add_job(
                self._weekly_digest_job,
                trigger=weekly_trigger,
                id="weekly_digest_job",
                replace_existing=True,
            )
        elif self._scheduler.get_job("weekly_digest_job") is not None:
            self._scheduler.remove_job("weekly_digest_job")

    def start(self) -> None:
        if self._started:
            return
        self._scheduler.start()
        self._started = True
        self._sync_jobs()
        logger.info(
            "定时调度器已就绪：auto_enabled=%s('%s'), weekly_digest=%s('%s') (%s)",
            self.enabled,
            self.cron,
            self.weekly_digest_enabled and self.weekly_digest_runner is not None,
            self.weekly_digest_cron,
            self.timezone,
        )

    def update_config(
        self,
        *,
        enabled: bool | None = None,
        cron: str | None = None,
        timezone: str | None = None,
        weekly_digest_enabled: bool | None = None,
        weekly_digest_cron: str | None = None,
    ) -> dict[str, Any]:
        next_enabled = self.enabled if enabled is None else bool(enabled)
        next_cron = (
            self.cron if cron is None else " ".join(cron.strip().split())
        )
        next_tz = self.timezone if timezone is None else timezone.strip()
        next_weekly_enabled = (
            self.weekly_digest_enabled
            if weekly_digest_enabled is None
            else bool(weekly_digest_enabled)
        )
        next_weekly_cron = (
            self.weekly_digest_cron
            if weekly_digest_cron is None
            else " ".join(weekly_digest_cron.strip().split())
        )

        # 原子校验后再落盘到运行态，避免半途失败污染旧配置
        _validate_cron_and_timezone(next_cron, next_tz)
        _validate_cron_and_timezone(next_weekly_cron, next_tz)

        self.enabled = next_enabled
        self.cron = next_cron
        self.timezone = next_tz
        self.weekly_digest_enabled = next_weekly_enabled
        self.weekly_digest_cron = next_weekly_cron
        self._sync_jobs()
        logger.info(
            "定时调度配置已更新：auto_enabled=%s('%s'), weekly_digest=%s('%s') (%s)",
            self.enabled,
            self.cron,
            self.weekly_digest_enabled,
            self.weekly_digest_cron,
            self.timezone,
        )
        return self.status()

    def export_config(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "cron": self.cron,
            "timezone": self.timezone,
            "weekly_digest_enabled": self.weekly_digest_enabled,
            "weekly_digest_cron": self.weekly_digest_cron,
        }

    def shutdown(self) -> None:
        if self._started and self._scheduler.running:
            self._scheduler.shutdown(wait=False)
            self._started = False
            logger.info("定时调度器已停止。")

    async def _scheduled_job(self) -> None:
        logger.info("触发每日定时管道任务...")
        await self._execute_pipeline(
            argparse.Namespace(
                dry_run=False,
                only_collect=False,
                skip_collect=False,
                no_push=False,
                sources="",
                max_pending=200,
            )
        )

    async def _weekly_digest_job(self) -> None:
        if self.weekly_digest_runner is None:
            return
        logger.info("触发每周商机周报草稿定时生成...")
        self._last_weekly_digest_error = None
        try:
            await self.weekly_digest_runner()
            self._last_weekly_digest_at = datetime.now(timezone.utc).isoformat()
        except Exception as exc:
            self._last_weekly_digest_error = str(exc)
            logger.exception("每周周报定时生成异常: %s", exc)

    def _runner_accepts_progress(self) -> bool:
        try:
            sig = inspect.signature(self.pipeline_runner)
            if "progress_callback" in sig.parameters:
                return True
            return any(
                p.kind == inspect.Parameter.VAR_KEYWORD
                for p in sig.parameters.values()
            )
        except Exception:
            return False

    def _on_pipeline_progress(self, payload: dict[str, Any]) -> None:
        current = dict(self._progress or {})
        current.update(payload)
        current["updated_at"] = datetime.now(timezone.utc).isoformat()
        self._progress = current

    async def _execute_pipeline(self, ns: argparse.Namespace) -> None:
        async with self._lock:
            self._is_running = True
            now_iso = datetime.now(timezone.utc).isoformat()
            self._last_trigger_at = self._last_trigger_at or now_iso
            self._last_error = None
            self._progress = {
                "stage": "starting",
                "stage_label": "正在准备数据源与 AI 模型...",
                "started_at": now_iso,
                "updated_at": now_iso,
                "collected": 0,
                "inserted": 0,
            }
            try:
                if self._runner_accepts_progress():
                    result = await self.pipeline_runner(
                        ns, progress_callback=self._on_pipeline_progress
                    )
                else:
                    result = await self.pipeline_runner(ns)
                finished_iso = datetime.now(timezone.utc).isoformat()
                if isinstance(result, dict):
                    run_id = result.get("run_id")
                    if run_id:
                        self._last_run_id = str(run_id)
                    self._last_run_summary = {
                        "run_id": run_id,
                        "status": "completed",
                        "outcome": result.get("outcome"),
                        "outcome_label": result.get("outcome_label"),
                        "outcome_detail": result.get("outcome_detail"),
                        "top_reject_reasons": result.get("top_reject_reasons") or [],
                        "error_sources": result.get("error_sources") or [],
                        "duration_seconds": result.get("duration_seconds"),
                        "funnel_stats": result,
                        "finished_at": finished_iso,
                    }
            except Exception as exc:
                self._last_error = str(exc)
                finished_iso = datetime.now(timezone.utc).isoformat()
                self._last_run_summary = {
                    "run_id": None,
                    "status": "failed",
                    "outcome": "failed",
                    "outcome_label": "运行失败",
                    "outcome_detail": f"流程异常：{str(exc)[:180]}",
                    "top_reject_reasons": [],
                    "error_sources": [],
                    "duration_seconds": None,
                    "funnel_stats": None,
                    "finished_at": finished_iso,
                }
                logger.exception("后台管道任务运行异常: %s", exc)
            finally:
                self._is_running = False
                self._progress = None
                self._last_finished_at = datetime.now(timezone.utc).isoformat()

    def trigger_run(
        self,
        *,
        sources: list[str] | None = None,
        skip_collect: bool = False,
        no_push: bool = False,
        dry_run: bool = False,
        max_pending: int = 200,
    ) -> bool:
        if self._is_running or self._lock.locked():
            return False

        self._is_running = True
        now_iso = datetime.now(timezone.utc).isoformat()
        self._last_trigger_at = now_iso
        self._last_error = None
        self._progress = {
            "stage": "starting",
            "stage_label": "已加入执行队列，正在启动...",
            "started_at": now_iso,
            "updated_at": now_iso,
            "collected": 0,
            "inserted": 0,
        }
        ns = argparse.Namespace(
            dry_run=dry_run,
            only_collect=False,
            skip_collect=skip_collect,
            no_push=no_push,
            sources=",".join(s.strip() for s in (sources or []) if s.strip()),
            max_pending=max_pending,
        )
        self._active_task = asyncio.create_task(self._execute_pipeline(ns))
        return True

    def status(self) -> dict[str, Any]:
        next_run_time: str | None = None
        next_weekly_digest_time: str | None = None
        if self._started:
            job = self._scheduler.get_job("daily_radar_job")
            if job and job.next_run_time:
                next_run_time = job.next_run_time.isoformat()
            weekly_job = self._scheduler.get_job("weekly_digest_job")
            if weekly_job and weekly_job.next_run_time:
                next_weekly_digest_time = weekly_job.next_run_time.isoformat()

        return {
            "enabled": self.enabled,
            "started": self._started,
            "cron": self.cron,
            "timezone": self.timezone,
            "is_running": self._is_running,
            "next_run_time": next_run_time,
            "last_trigger_at": self._last_trigger_at,
            "last_finished_at": self._last_finished_at,
            "last_error": self._last_error,
            "progress": self._progress,
            "last_run_id": self._last_run_id,
            "last_run_summary": self._last_run_summary,
            "weekly_digest_enabled": self.weekly_digest_enabled,
            "weekly_digest_cron": self.weekly_digest_cron,
            "next_weekly_digest_time": next_weekly_digest_time,
            "last_weekly_digest_at": self._last_weekly_digest_at,
            "last_weekly_digest_error": self._last_weekly_digest_error,
        }
