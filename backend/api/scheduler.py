from __future__ import annotations

import argparse
import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from config.settings import Settings
from main import run_pipeline

logger = logging.getLogger("opportunity_radar.scheduler")

PipelineRunner = Callable[[argparse.Namespace], Awaitable[dict[str, Any]]]
WeeklyDigestRunner = Callable[[], Awaitable[dict[str, Any]]]


class RadarScheduler:
    """APScheduler 定时调度器与手动异步触发封装（带并发防重入锁）。"""

    def __init__(
        self,
        settings: Settings,
        pipeline_runner: PipelineRunner | None = None,
        weekly_digest_runner: WeeklyDigestRunner | None = None,
    ) -> None:
        self.settings = settings
        self.pipeline_runner = pipeline_runner or run_pipeline
        self.weekly_digest_runner = weekly_digest_runner
        self._scheduler = AsyncIOScheduler(timezone=settings.scheduler_timezone)
        self._lock = asyncio.Lock()
        self._is_running = False
        self._started = False
        self._last_trigger_at: str | None = None
        self._last_finished_at: str | None = None
        self._last_error: str | None = None
        self._last_weekly_digest_at: str | None = None
        self._last_weekly_digest_error: str | None = None
        self._active_task: asyncio.Task[Any] | None = None

    def start(self) -> None:
        if self._started or not self.settings.scheduler_enabled:
            return
        trigger = CronTrigger.from_crontab(
            self.settings.scheduler_cron,
            timezone=self.settings.scheduler_timezone,
        )
        self._scheduler.add_job(
            self._scheduled_job,
            trigger=trigger,
            id="daily_radar_job",
            replace_existing=True,
        )
        if self.settings.weekly_digest_enabled and self.weekly_digest_runner is not None:
            weekly_trigger = CronTrigger.from_crontab(
                self.settings.weekly_digest_cron,
                timezone=self.settings.scheduler_timezone,
            )
            self._scheduler.add_job(
                self._weekly_digest_job,
                trigger=weekly_trigger,
                id="weekly_digest_job",
                replace_existing=True,
            )
        self._scheduler.start()
        self._started = True
        logger.info(
            "定时调度器已启动：daily='%s', weekly_digest=%s('%s') (%s)",
            self.settings.scheduler_cron,
            self.settings.weekly_digest_enabled and self.weekly_digest_runner is not None,
            self.settings.weekly_digest_cron,
            self.settings.scheduler_timezone,
        )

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
            "enabled": self.settings.scheduler_enabled,
            "started": self._started,
            "cron": self.settings.scheduler_cron,
            "timezone": self.settings.scheduler_timezone,
            "is_running": self._is_running,
            "next_run_time": next_run_time,
            "last_trigger_at": self._last_trigger_at,
            "last_finished_at": self._last_finished_at,
            "last_error": self._last_error,
            "weekly_digest_enabled": self.settings.weekly_digest_enabled,
            "weekly_digest_cron": self.settings.weekly_digest_cron,
            "next_weekly_digest_time": next_weekly_digest_time,
            "last_weekly_digest_at": self._last_weekly_digest_at,
            "last_weekly_digest_error": self._last_weekly_digest_error,
        }
