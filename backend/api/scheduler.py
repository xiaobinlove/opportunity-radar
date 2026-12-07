from __future__ import annotations

import argparse
import asyncio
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

    async def _execute_pipeline(self, ns: argparse.Namespace) -> None:
        async with self._lock:
            self._is_running = True
            self._last_trigger_at = self._last_trigger_at or datetime.now(timezone.utc).isoformat()
            self._last_error = None
            try:
                await self.pipeline_runner(ns)
            except Exception as exc:
                self._last_error = str(exc)
                logger.exception("后台管道任务运行异常: %s", exc)
            finally:
                self._is_running = False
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
        self._last_trigger_at = datetime.now(timezone.utc).isoformat()
        self._last_error = None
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
            "weekly_digest_enabled": self.weekly_digest_enabled,
            "weekly_digest_cron": self.weekly_digest_cron,
            "next_weekly_digest_time": next_weekly_digest_time,
            "last_weekly_digest_at": self._last_weekly_digest_at,
            "last_weekly_digest_error": self._last_weekly_digest_error,
        }
