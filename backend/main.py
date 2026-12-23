from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
import logging
import sys
import time
from typing import Any

from collectors import build_collector
from config.settings import (
    Settings,
    SourceConfig,
    apply_runtime_enrichment_settings,
    apply_runtime_llm_settings,
    get_settings,
    load_sources_config,
)
from db.repository import BaseRepository, _parse_datetime, create_repository
from pipeline.dedup import run_semantic_dedup
from pipeline.llm_client import LLMClient
from pipeline.notifier import Notifier
from pipeline.reranker import rerank_candidates_for_push, select_practice_candidates
from pipeline.scorer import run_deep_scoring
from pipeline.themes import build_theme_anchor_text, sync_themes_for_opportunities
from pipeline.triage import run_triage

logger = logging.getLogger("opportunity_radar")


def configure_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def _is_source_in_cooldown(
    src: SourceConfig,
    db_row: dict[str, Any] | None,
    *,
    now: datetime | None = None,
) -> tuple[bool, float]:
    """检查数据源是否仍在动态/静态冷却期内，返回 (是否跳过, 剩余小时数)。"""
    adaptive = src.params.get("_adaptive") if isinstance(src.params.get("_adaptive"), dict) else {}
    raw_interval = (
        adaptive.get("current_interval_hours")
        if src.params.get("adaptive_cooldown") and adaptive.get("current_interval_hours") is not None
        else src.params.get("min_interval_hours")
    )
    if raw_interval is None or not db_row:
        return False, 0.0
    try:
        interval_hours = float(raw_interval)
    except (TypeError, ValueError):
        return False, 0.0
    if interval_hours <= 0:
        return False, 0.0

    last_run_at = _parse_datetime(db_row.get("last_run_at"))
    if last_run_at is None:
        return False, 0.0

    ref_now = now or datetime.now(timezone.utc)
    elapsed_hours = (ref_now - last_run_at).total_seconds() / 3600.0
    if elapsed_hours < interval_hours:
        return True, round(interval_hours - elapsed_hours, 1)
    return False, 0.0


def compute_adaptive_source_update(
    src: SourceConfig,
    *,
    collected: int,
    inserted: int,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """根据单源本次采集效果计算新的动态冷却时长与有状态轮换游标。"""
    params = dict(src.params)
    adaptive_enabled = bool(params.get("adaptive_cooldown"))
    try:
        batch_size = int(params.get("rotation_batch_size") or 0)
    except (TypeError, ValueError):
        batch_size = 0
    try:
        max_page_depth = int(params.get("max_page_depth") or 0)
    except (TypeError, ValueError):
        max_page_depth = 0
    sort_modes = params.get("sort_modes") if isinstance(params.get("sort_modes"), list) else []
    has_deep_cursor = max_page_depth > 1 or len(sort_modes) > 1

    if not adaptive_enabled and batch_size <= 0 and not has_deep_cursor:
        return None

    ref_now = now or datetime.now(timezone.utc)
    prev_adaptive = dict(params.get("_adaptive") or {}) if isinstance(params.get("_adaptive"), dict) else {}
    new_adaptive = dict(prev_adaptive)

    # 1. 有状态游标推进（支持 Apify 标的池轮换 + TrustMRR/X 多页/多关键词/多排序深翻）
    actor_input = params.get("actor_input") if isinstance(params.get("actor_input"), dict) else {}
    total_targets = 0
    for key in ("appSlugs", "startUrls", "searchTerms", "twitterHandles"):
        val = actor_input.get(key) if key in actor_input else params.get(key)
        if isinstance(val, list) and len(val) > 0:
            total_targets = len(val)
            break
    if total_targets == 0 and isinstance(params.get("search_queries"), list) and params["search_queries"]:
        total_targets = len(params["search_queries"])

    if total_targets > batch_size > 0:
        try:
            prev_cursor = int(prev_adaptive.get("rotation_cursor") or 0)
        except (TypeError, ValueError):
            prev_cursor = 0
        new_adaptive["rotation_cursor"] = (prev_cursor + batch_size) % total_targets
        new_adaptive["total_targets"] = total_targets

    if has_deep_cursor:
        cats = params.get("categories") if isinstance(params.get("categories"), list) else []
        try:
            cat_step = max(1, int(params.get("max_categories_per_run") or 3))
        except (TypeError, ValueError):
            cat_step = 3
        try:
            prev_cat = int(prev_adaptive.get("category_cursor") or 0)
        except (TypeError, ValueError):
            prev_cat = 0
        try:
            prev_page = max(1, int(prev_adaptive.get("page_cursor") or 1))
        except (TypeError, ValueError):
            prev_page = 1
        try:
            prev_sort = int(prev_adaptive.get("sort_cursor") or 0)
        except (TypeError, ValueError):
            prev_sort = 0

        if cats:
            next_cat = prev_cat + cat_step
            if next_cat >= len(cats):
                next_cat = next_cat % len(cats)
                # 跑完一轮全部类目后，推进分页深度；翻完 max_page_depth 后切换排序模式
                next_page = prev_page + 1
                if max_page_depth > 1 and next_page > max_page_depth:
                    next_page = 1
                    next_sort = (prev_sort + 1) % max(1, len(sort_modes)) if sort_modes else prev_sort
                else:
                    next_sort = prev_sort
            else:
                next_page = prev_page
                next_sort = prev_sort
            new_adaptive["category_cursor"] = next_cat
            new_adaptive["page_cursor"] = next_page
            if sort_modes:
                new_adaptive["sort_cursor"] = next_sort
        else:
            next_page = prev_page + 1
            if max_page_depth > 1 and next_page > max_page_depth:
                next_page = 1
                next_sort = (prev_sort + 1) % max(1, len(sort_modes)) if sort_modes else prev_sort
            else:
                next_sort = prev_sort
            new_adaptive["page_cursor"] = next_page
            if sort_modes:
                new_adaptive["sort_cursor"] = next_sort

    # 2. 自适应冷却退避 / 活跃回弹
    if adaptive_enabled:
        try:
            base = max(1.0, float(params.get("min_interval_hours") or 24.0))
        except (TypeError, ValueError):
            base = 24.0
        try:
            cap = max(base, float(params.get("max_interval_hours") or 168.0))
        except (TypeError, ValueError):
            cap = 168.0
        try:
            threshold = max(1, int(params.get("active_insert_threshold") or 3))
        except (TypeError, ValueError):
            threshold = 3
        try:
            cur_interval = float(prev_adaptive.get("current_interval_hours") or base)
        except (TypeError, ValueError):
            cur_interval = base
        try:
            empty_runs = int(prev_adaptive.get("consecutive_empty_runs") or 0)
        except (TypeError, ValueError):
            empty_runs = 0

        if inserted >= threshold:
            empty_runs = 0
            next_interval = base
            adjustment = "reset_active"
        elif inserted > 0:
            empty_runs = 0
            next_interval = max(base, round(cur_interval * 0.75, 1))
            adjustment = "gentle_recover"
        else:
            empty_runs += 1
            next_interval = min(cap, round(max(cur_interval, base) * 2.0, 1))
            adjustment = "backoff_empty"

        new_adaptive.update(
            {
                "current_interval_hours": next_interval,
                "consecutive_empty_runs": empty_runs,
                "last_adjustment": adjustment,
                "next_eligible_at": (ref_now + timedelta(hours=next_interval)).isoformat(),
            }
        )

    new_adaptive["last_collected"] = int(collected)
    new_adaptive["last_inserted"] = int(inserted)
    new_adaptive["updated_at"] = ref_now.isoformat()
    params["_adaptive"] = new_adaptive
    return params


def _estimate_collector_cost(src: SourceConfig, collected_count: int) -> float:
    ctype = src.collector.lower()
    if ctype == "apify":
        return round(0.008 + 0.0005 * max(0, collected_count), 4)
    if ctype == "firecrawl":
        return round(0.01 + 0.002 * max(0, collected_count), 4)
    return 0.0


def _compute_today_spend_usd(repository: BaseRepository) -> float:
    try:
        runs = repository.list_pipeline_runs(limit=30)
    except Exception:
        return 0.0
    today_date = datetime.now(timezone.utc).date()
    total = 0.0
    for run in runs:
        started = _parse_datetime(run.get("started_at"))
        if started and started.astimezone(timezone.utc).date() == today_date:
            total += float(run.get("estimated_cost_usd") or 0.0)
    return round(total, 4)


def _apply_db_source_overrides(
    all_sources: list[SourceConfig],
    db_rows: list[dict[str, Any]],
    selected_names: set[str] | None,
) -> list[SourceConfig]:
    """结合数据库中的 enabled 与 config_json 覆盖项决定本次实际启用的源配置。"""
    db_map = {str(r.get("source_name")): r for r in db_rows if r.get("source_name")}
    resolved: list[SourceConfig] = []
    for src in all_sources:
        db_row = db_map.get(src.name)
        effective_enabled = (
            bool(db_row.get("enabled"))
            if db_row and db_row.get("enabled") is not None
            else src.enabled
        )
        effective_params = dict(src.params)
        if db_row and isinstance(db_row.get("config_json"), dict) and db_row["config_json"]:
            effective_params = dict(db_row["config_json"])

        updated_src = src.model_copy(
            update={"enabled": effective_enabled, "params": effective_params}
        )
        if selected_names is not None:
            if updated_src.name in selected_names:
                resolved.append(updated_src)
        elif updated_src.enabled:
            resolved.append(updated_src)
    return resolved


async def run_collectors(
    enabled_sources: list[SourceConfig],
    global_config: Any,
    settings: Settings,
    repository: BaseRepository,
    *,
    db_sources_map: dict[str, dict[str, Any]] | None = None,
    respect_cooldown: bool = True,
    run_id: str | None = None,
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[int, int, dict[str, dict[str, Any]]]:
    """单源隔离执行采集器并写入 raw_signals（URL 硬去重），返回分源统计。"""
    total_collected = 0
    total_inserted = 0
    source_stats: dict[str, dict[str, Any]] = {}
    total_sources = len(enabled_sources)

    def _emit(idx: int, src_name: str, state: str = "running") -> None:
        if progress_callback:
            try:
                progress_callback(
                    {
                        "stage": "collecting",
                        "stage_label": f"正在采集数据源 ({idx}/{total_sources})",
                        "current_source": src_name,
                        "source_index": idx,
                        "source_total": total_sources,
                        "source_state": state,
                        "collected": total_collected,
                        "inserted": total_inserted,
                    }
                )
            except Exception:
                pass

    for idx, src in enumerate(enabled_sources, start=1):
        _emit(idx, src.name, "running")
        if respect_cooldown and db_sources_map is not None:
            in_cd, remain_h = _is_source_in_cooldown(src, db_sources_map.get(src.name))
            if in_cd:
                logger.info("数据源 %s 仍在冷却期（剩余 %.1fh），本次跳过抓取代替空跑。", src.name, remain_h)
                source_stats[src.name] = {
                    "platform": src.platform,
                    "role": src.role,
                    "collected": 0,
                    "inserted": 0,
                    "skipped_reason": "cooldown",
                    "cooldown_remaining_hours": remain_h,
                    "error": None,
                }
                _emit(idx, src.name, "cooldown")
                continue
        try:
            collector = build_collector(
                src,
                global_config,
                settings,
                existing_hash_lookup=repository.get_existing_url_hashes,
            )
            logger.info("开始采集数据源: %s (%s / %s)", src.name, src.platform, src.collector)
            raw_signals = await collector.collect()
            db_rows = [sig.to_db_dict(global_config.max_content_chars) for sig in raw_signals]
            inserted = repository.insert_raw_signals(
                db_rows, run_id=run_id, source_role=src.role
            )
            repository.update_source_run_status(src.name, error=None)

            collected_cnt = len(raw_signals)
            inserted_cnt = len(inserted)
            total_collected += collected_cnt
            total_inserted += inserted_cnt
            stat_entry: dict[str, Any] = {
                "platform": src.platform,
                "role": src.role,
                "collected": collected_cnt,
                "inserted": inserted_cnt,
                "error": None,
            }
            if src.role == "supply":
                stat_entry["skipped_funnel"] = "supply_reference"
            updated_params = compute_adaptive_source_update(
                src, collected=collected_cnt, inserted=inserted_cnt
            )
            if updated_params is not None:
                try:
                    repository.update_source_config(src.name, config_json=updated_params)
                    adaptive_meta = updated_params.get("_adaptive") or {}
                    if "current_interval_hours" in adaptive_meta:
                        stat_entry["adaptive_interval_hours"] = adaptive_meta["current_interval_hours"]
                    if "rotation_cursor" in adaptive_meta:
                        stat_entry["rotation_cursor"] = adaptive_meta["rotation_cursor"]
                except Exception as exc:
                    logger.warning("持久化数据源 %s 自适应状态失败: %s", src.name, exc)

            source_stats[src.name] = stat_entry
            _emit(idx, src.name, "done")
            logger.info(
                "数据源 %s 完成：抓到 %d 条，URL 硬去重后新增 %d 条",
                src.name,
                collected_cnt,
                inserted_cnt,
            )
        except Exception as exc:
            logger.exception("数据源 %s 采集失败（已隔离，继续后续源）: %s", src.name, exc)
            source_stats[src.name] = {
                "platform": src.platform,
                "role": src.role,
                "collected": 0,
                "inserted": 0,
                "error": str(exc)[:300],
            }
            _emit(idx, src.name, "error")
            try:
                repository.update_source_run_status(src.name, error=str(exc))
            except Exception:
                logger.warning("回写数据源 %s 错误状态失败", src.name)

    return total_collected, total_inserted, source_stats


def compute_source_triage_stats(
    pending_signals: list[dict[str, Any]],
    triaged_list: list[Any],
    existing_source_stats: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """按数据源名称汇总初筛总数、通过数与通过率（低于 3% 发出信噪比预警）。"""
    merged_stats: dict[str, dict[str, Any]] = {
        name: dict(info) for name, info in (existing_source_stats or {}).items()
    }
    totals: dict[str, int] = {}
    passed: dict[str, int] = {}

    for sig in pending_signals:
        src_name = str(sig.get("source_name") or "unknown")
        totals[src_name] = totals.get(src_name, 0) + 1
        if src_name not in merged_stats:
            merged_stats[src_name] = {
                "platform": sig.get("source_platform", "unknown"),
                "collected": 0,
                "inserted": 0,
                "error": None,
            }

    for item in triaged_list:
        raw_sig = getattr(item, "raw_signal", None) or {}
        src_name = str(raw_sig.get("source_name") or "unknown")
        passed[src_name] = passed.get(src_name, 0) + 1

    for src_name, total_cnt in totals.items():
        passed_cnt = passed.get(src_name, 0)
        rejected_cnt = max(0, total_cnt - passed_cnt)
        pass_rate = round((passed_cnt / total_cnt) * 100, 1) if total_cnt > 0 else 0.0
        merged_stats[src_name].update(
            {
                "triage_total": total_cnt,
                "triage_passed": passed_cnt,
                "triage_rejected": rejected_cnt,
                "pass_rate": pass_rate,
            }
        )
        if total_cnt >= 10 and pass_rate < 3.0:
            logger.warning(
                "数据源 %s 初筛通过率过低 (%.1f%%, %d/%d)，建议收窄关键词或考虑下线。",
                src_name,
                pass_rate,
                passed_cnt,
                total_cnt,
            )

    return merged_stats


def _collect_top_reject_reasons(
    repository: BaseRepository,
    run_id: str | None,
    limit: int = 3,
) -> list[dict[str, Any]]:
    if not run_id:
        return []
    try:
        res = repository.list_run_signals(run_id, status_filter="rejected", limit=200)
        counter: Counter[str] = Counter()
        for item in res.get("items") or []:
            reason = str(item.get("triage_reject_reason") or "").strip()
            if reason:
                counter[reason] += 1
        return [
            {"reason": reason, "count": count}
            for reason, count in counter.most_common(limit)
        ]
    except Exception:
        return []


def _build_outcome_diagnosis(
    stats: dict[str, Any],
    source_stats: dict[str, dict[str, Any]],
    *,
    duration_seconds: int,
    top_reject_reasons: list[dict[str, Any]],
    only_collect: bool = False,
    error_summary: str | None = None,
) -> dict[str, Any]:
    collected = int(stats.get("collected") or 0)
    inserted = int(stats.get("inserted") or 0)
    pending = int(stats.get("pending_processed") or 0)
    triage_passed = int(stats.get("triage_passed") or 0)
    triage_rejected = int(stats.get("triage_rejected") or 0)
    triage_errors = int(stats.get("triage_errors") or 0)
    triage_error_sample = str(stats.get("triage_error_sample") or "").strip()
    merged_total = int(stats.get("merged") or 0) + int(stats.get("batch_merged") or 0)
    scored = int(stats.get("scored") or 0)
    pushed = int(stats.get("pushed") or 0)
    error_sources = [
        {"source": name, "error": str(info.get("error"))}
        for name, info in source_stats.items()
        if info.get("error")
    ]
    cooldown_sources = [
        name
        for name, info in source_stats.items()
        if info.get("skipped_reason") == "cooldown"
    ]

    if error_summary:
        outcome = "failed"
        label = "运行失败"
        detail = f"用时 {duration_seconds}s · 流程异常中断：{error_summary[:140]}"
    elif stats.get("budget_guard_triggered"):
        outcome = "budget_guard"
        label = "触发预算熔断"
        detail = "今日累计 AI/采集花费已达到每日预算上限，已自动跳过执行。"
    elif only_collect:
        outcome = "collected_only"
        label = f"采集完成（新增 {inserted} 条）"
        detail = f"用时 {duration_seconds}s · 共抓到 {collected} 条，去重后新增 {inserted} 条待处理信号。"
    elif scored > 0:
        outcome = "new_opportunities"
        label = f"发现 {scored} 个新机会"
        extra_merge = f"，另归并 {merged_total} 条至已有机会" if merged_total > 0 else ""
        extra_push = f"，已推送 {pushed} 条" if pushed > 0 else ""
        detail = f"用时 {duration_seconds}s · 抓到 {collected} 条，新增 {inserted} 条，初筛通过 {triage_passed} 条，成功生成 {scored} 个新机会{extra_merge}{extra_push}。"
    elif merged_total > 0:
        outcome = "merged_only"
        label = f"归并 {merged_total} 条热度"
        detail = f"用时 {duration_seconds}s · 新增 {inserted} 条，{triage_passed} 条通过初筛并全部合并进已有相似机会（热度 +1）。"
    elif pending > 0 and triage_passed == 0 and triage_errors > 0 and triage_rejected == 0:
        outcome = "failed"
        label = f"AI 初筛调用异常 ({triage_errors} 条报错)"
        err_hint = f"：{triage_error_sample[:140]}" if triage_error_sample else ""
        detail = (
            f"用时 {duration_seconds}s · 模型接口异常导致初筛失败（{triage_errors} 条报错、未正常淘汰）"
            f"{err_hint}。请检查 /sources 中的大模型连通性或切换引擎后重跑。"
        )
    elif pending > 0 and triage_passed == 0:
        outcome = "all_rejected"
        label = "全部初筛淘汰"
        dup_cnt = max(0, collected - inserted)
        prefix = f"抓到 {collected} 条（其中 {dup_cnt} 条已见过），" if collected > 0 else ""
        err_suffix = f"（另 {triage_errors} 条模型调用异常）" if triage_errors > 0 else ""
        detail = f"用时 {duration_seconds}s · {prefix}本轮处理 {pending} 条信号，全部 {triage_rejected} 条未通过初筛{err_suffix}。"
    else:
        outcome = "no_new_signals"
        label = "无新增信号"
        if collected > 0:
            detail = f"用时 {duration_seconds}s · 抓到 {collected} 条但全部在历史运行中见过，去重后新增 0 条。"
        elif cooldown_sources:
            detail = f"用时 {duration_seconds}s · 本轮未抓到新内容（{len(cooldown_sources)} 个数据源处于冷却期）。"
        else:
            detail = f"用时 {duration_seconds}s · 各数据源暂未返回新内容。"

    return {
        "duration_seconds": duration_seconds,
        "outcome": outcome,
        "outcome_label": label,
        "outcome_detail": detail,
        "top_reject_reasons": top_reject_reasons,
        "error_sources": error_sources,
    }


async def run_pipeline(
    args: argparse.Namespace,
    *,
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    started_mono = time.monotonic()
    settings = get_settings()
    configure_logging(settings.log_level)

    def _emit_progress(payload: dict[str, Any]) -> None:
        if progress_callback:
            try:
                progress_callback(payload)
            except Exception:
                pass

    sources_cfg = load_sources_config()
    repository = create_repository(settings, dry_run=args.dry_run)
    apply_runtime_llm_settings(settings, repository)
    apply_runtime_enrichment_settings(settings, repository)
    notifier = Notifier(settings)

    selected_names = {s.strip() for s in args.sources.split(",") if s.strip()} if args.sources else None

    try:
        repository.sync_sources_config(sources_cfg.sources)
    except Exception as exc:
        logger.warning("同步 sources_config 失败（不影响主流程）: %s", exc)

    try:
        db_sources_rows = repository.list_sources_status()
    except Exception:
        db_sources_rows = []
    db_sources_map = {str(r.get("source_name")): r for r in db_sources_rows if r.get("source_name")}
    enabled_sources = _apply_db_source_overrides(
        sources_cfg.sources, db_sources_rows, selected_names
    )

    run_id: str | None = None
    try:
        run_record = repository.create_pipeline_run()
        run_id = run_record.get("id")
    except Exception as exc:
        logger.warning("创建 pipeline_runs 台账失败（可能尚未执行 002 迁移，不影响主流程）: %s", exc)

    stats: dict[str, Any] = {
        "collected": 0,
        "inserted": 0,
        "pending_processed": 0,
        "triage_passed": 0,
        "triage_rejected": 0,
        "triage_errors": 0,
        "merged": 0,
        "batch_merged": 0,
        "scored": 0,
        "pushed": 0,
        "themes_created": 0,
        "themes_updated": 0,
        "theme_alerts": 0,
        "estimated_cost_usd": 0.0,
        "budget_guard_triggered": False,
    }
    theme_alerts: list[dict[str, Any]] = []
    source_stats: dict[str, dict[str, Any]] = {}
    collect_cost_usd = 0.0
    llm_cost_usd = 0.0
    enrichment_cost_usd = 0.0

    def _elapsed_sec() -> int:
        return max(0, int(round(time.monotonic() - started_mono)))

    try:
        # 0. 每日预算熔断校验
        if not args.dry_run and settings.daily_budget_usd > 0:
            today_spend = _compute_today_spend_usd(repository)
            if today_spend >= settings.daily_budget_usd:
                stats["budget_guard_triggered"] = True
                msg = (
                    f"今日累计花费已达 ${today_spend:.4f} >= 上限 ${settings.daily_budget_usd:.2f}，"
                    "自动触发熔断，跳过本次付费采集与 AI 分析。"
                )
                logger.warning(msg)
                await notifier.send_alert("触发每日预算熔断保护", msg)
                stats.update(
                    _build_outcome_diagnosis(
                        stats,
                        source_stats,
                        duration_seconds=_elapsed_sec(),
                        top_reject_reasons=[],
                    )
                )
                if run_id:
                    stats["run_id"] = run_id
                    try:
                        repository.finish_pipeline_run(
                            run_id=run_id,
                            status="completed",
                            source_stats=source_stats,
                            funnel_stats=stats,
                            estimated_cost_usd=0.0,
                        )
                    except Exception as exc:
                        logger.warning("回写预算熔断台账失败: %s", exc)
                return stats

        # 1. 分级采集与 URL 硬去重
        if not args.skip_collect:
            collected, inserted, source_stats = await run_collectors(
                enabled_sources,
                sources_cfg.global_config,
                settings,
                repository,
                db_sources_map=db_sources_map,
                respect_cooldown=(selected_names is None),
                run_id=run_id,
                progress_callback=_emit_progress,
            )
            stats["collected"] = collected
            stats["inserted"] = inserted
            for src in enabled_sources:
                s_info = source_stats.get(src.name) or {}
                if not s_info.get("skipped_reason") and not s_info.get("error"):
                    collect_cost_usd += _estimate_collector_cost(
                        src, int(s_info.get("collected") or 0)
                    )

        if args.only_collect:
            stats["estimated_cost_usd"] = round(collect_cost_usd, 4)
            stats.update(
                _build_outcome_diagnosis(
                    stats,
                    source_stats,
                    duration_seconds=_elapsed_sec(),
                    top_reject_reasons=[],
                    only_collect=True,
                )
            )
            if run_id:
                stats["run_id"] = run_id
            logger.info("已指定 --only-collect，采集阶段结束。统计: %s", stats)
            if run_id:
                try:
                    repository.finish_pipeline_run(
                        run_id=run_id,
                        status="completed",
                        source_stats=source_stats,
                        funnel_stats=stats,
                        estimated_cost_usd=stats["estimated_cost_usd"],
                    )
                except Exception as exc:
                    logger.warning("回写 pipeline_runs 台账失败: %s", exc)
            return stats

        # 2. 读取待处理信号并运行两段式 AI 漏斗
        pending_signals = repository.get_pending_raw_signals(limit=args.max_pending)
        stats["pending_processed"] = len(pending_signals)
        if run_id and pending_signals:
            try:
                repository.attach_signals_to_run(
                    [str(s.get("id")) for s in pending_signals if s.get("id")],
                    run_id,
                )
            except Exception as exc:
                logger.warning("关联 pending 信号到 run_id=%s 失败: %s", run_id, exc)

        llm_client: LLMClient | None = None
        if pending_signals:
            llm_client = LLMClient(settings)
            _emit_progress(
                {
                    "stage": "triage",
                    "stage_label": f"阶段 1 AI 初筛中 (0/{len(pending_signals)})",
                    "collected": stats["collected"],
                    "inserted": stats["inserted"],
                    "pending_total": len(pending_signals),
                    "triage_done": 0,
                    "triage_passed": 0,
                }
            )

            # 阶段 1：轻量模型初筛
            def _on_triage_progress(done: int, total: int, passed: int) -> None:
                _emit_progress(
                    {
                        "stage": "triage",
                        "stage_label": f"阶段 1 AI 初筛中 ({done}/{total})",
                        "collected": stats["collected"],
                        "inserted": stats["inserted"],
                        "pending_total": total,
                        "triage_done": done,
                        "triage_passed": passed,
                    }
                )

            triage_error_samples: list[str] = []
            triaged_list, rejected_count, triage_err_count = await run_triage(
                pending_signals,
                repository,
                llm_client,
                settings,
                progress_callback=_on_triage_progress,
                error_samples_out=triage_error_samples,
            )
            stats["triage_passed"] = len(triaged_list)
            stats["triage_rejected"] = rejected_count
            stats["triage_errors"] = triage_err_count
            if triage_error_samples:
                stats["triage_error_sample"] = triage_error_samples[0]
            source_stats = compute_source_triage_stats(
                pending_signals, triaged_list, source_stats
            )

            # 阶段 2 前置：跨日 + 同批次向量语义去重与共振归并
            if triaged_list:
                _emit_progress(
                    {
                        "stage": "dedup",
                        "stage_label": f"向量语义去重中 ({len(triaged_list)} 条)",
                        "collected": stats["collected"],
                        "inserted": stats["inserted"],
                        "pending_total": len(pending_signals),
                        "triage_done": len(pending_signals),
                        "triage_passed": len(triaged_list),
                    }
                )
            merged_opp_ids: list[str] = []
            novel_candidates, db_merged_count, batch_merged_count, _ = await run_semantic_dedup(
                triaged_list,
                repository,
                llm_client,
                settings,
                on_merged_opportunity=merged_opp_ids.append,
            )
            stats["merged"] = db_merged_count
            stats["batch_merged"] = batch_merged_count

            # 阶段 2：强模型 5 维深度评分（含负样本反例注入）
            if novel_candidates:
                _emit_progress(
                    {
                        "stage": "scoring",
                        "stage_label": f"阶段 2 深度评分与建卡中 ({len(novel_candidates)} 个候选)",
                        "collected": stats["collected"],
                        "inserted": stats["inserted"],
                        "pending_total": len(pending_signals),
                        "triage_done": len(pending_signals),
                        "triage_passed": len(triaged_list),
                    }
                )
            opp_embeddings: dict[str, list[float]] = {}
            opp_title_embeddings: dict[str, list[float]] = {}
            enrichment_costs: list[float] = []
            enrichment_telemetry: dict[str, Any] = {}
            created_opps, _ = await run_deep_scoring(
                novel_candidates,
                repository,
                llm_client,
                settings,
                embeddings_out=opp_embeddings,
                title_embeddings_out=opp_title_embeddings,
                enrichment_cost_out=enrichment_costs,
                enrichment_telemetry_out=enrichment_telemetry,
            )
            stats["scored"] = len(created_opps)
            enrichment_cost_usd = round(sum(enrichment_costs), 4)
            llm_cost_usd = float(llm_client.usage_stats.get("estimated_cost_usd") or 0.0)
            if enrichment_telemetry:
                stats["enrichment_failed_count"] = int(
                    enrichment_telemetry.get("enrichment_failed_count") or 0
                )
                if enrichment_telemetry.get("dataforseo_balance_usd") is not None:
                    stats["dataforseo_balance_usd"] = enrichment_telemetry["dataforseo_balance_usd"]
                if enrichment_telemetry.get("dataforseo_error"):
                    stats["dataforseo_error"] = enrichment_telemetry["dataforseo_error"]
                    stats["dataforseo_error_detail"] = enrichment_telemetry.get(
                        "dataforseo_error_detail", ""
                    )
                    if not args.dry_run:
                        await notifier.send_alert(
                            "DataForSEO 查量降级（已启用 fail-closed 封顶）",
                            f"原因：{enrichment_telemetry.get('dataforseo_error_detail') or enrichment_telemetry['dataforseo_error']}。"
                            "本轮所有工具候选已保守封顶 cold_start_clarity ≤ 18/35，请尽快充值或在 /sources 页面手动关闭 DataForSEO 开关。",
                        )
                elif enrichment_telemetry.get("dataforseo_low_balance") and not args.dry_run:
                    bal_val = enrichment_telemetry.get("dataforseo_balance_usd")
                    runs_left = int((float(bal_val or 0.0)) // 0.09)
                    await notifier.send_alert(
                        "DataForSEO 余额低预警",
                        f"当前 DataForSEO 剩余余额约 ${float(bal_val or 0.0):.2f}（按 $0.09/轮 预计仅剩约 {runs_left} 轮）。"
                        "余额耗尽后系统会自动触发 fail-closed 保守封顶（冷启动 ≤ 18/35），请提前充值或按需在 /sources 关闭开关。",
                    )

            # 阶段 2.5：需求主题聚类挂载与加速/首现提醒计算（复用入库时生成的 title+summary 统一向量载体）
            if created_opps or merged_opp_ids:
                try:
                    for opp in created_opps:
                        oid = str(opp.get("id") or "")
                        if not oid or oid in opp_title_embeddings or oid not in opp_embeddings:
                            continue
                        anchor_text = build_theme_anchor_text(
                            str(opp.get("title") or ""),
                            str(opp.get("pain_point_summary") or ""),
                        )
                        try:
                            if anchor_text and llm_client is not None:
                                opp_title_embeddings[oid] = await llm_client.embed(anchor_text)
                        except Exception as emb_exc:
                            logger.debug("生成机会 %s 主题锚定向量失败，回退主向量: %s", oid, emb_exc)
                            opp_title_embeddings[oid] = list(opp_embeddings[oid])

                    theme_res = sync_themes_for_opportunities(
                        created_opps,
                        merged_opp_ids,
                        opp_embeddings,
                        repository,
                        settings,
                        title_embeddings_by_opp_id=opp_title_embeddings,
                    )
                    stats["themes_created"] = int(theme_res.get("themes_created") or 0)
                    stats["themes_updated"] = int(theme_res.get("themes_updated") or 0)
                    theme_alerts = list(theme_res.get("alerts") or [])
                    stats["theme_alerts"] = len(theme_alerts)
                except Exception as exc:
                    logger.warning("需求主题聚类挂载异常（不影响主流程）: %s", exc)
        else:
            logger.info("当前没有待处理的 pending 信号，跳过 AI 漏斗。")

        # 3. 筛选每日 Top N 并推送
        if not args.no_push:
            _emit_progress(
                {
                    "stage": "notifying",
                    "stage_label": "检查推送与写入运行台账",
                    "collected": stats["collected"],
                    "inserted": stats["inserted"],
                    "triage_passed": stats["triage_passed"],
                    "scored": stats["scored"],
                }
            )
            push_pool = repository.get_opportunities_to_push(
                min_score=settings.min_push_score,
                min_fit_score=settings.min_push_personal_fit,
                limit=max(settings.max_push_items * 2, 10),
            )
            rerank_llm = llm_client
            if rerank_llm is None and settings.enable_push_rerank and (
                settings.gemini_api_key or settings.openai_api_key or settings.deepseek_api_key
            ):
                rerank_llm = LLMClient(settings)
            opps_to_push = await rerank_candidates_for_push(
                push_pool,
                rerank_llm,
                settings,
                limit=settings.max_push_items,
            )
            pushed_money_ids = {str(o["id"]) for o in opps_to_push if o.get("id")}

            # v2.4 双档呈报：独立提取练手档（50–69 分 Top 3，硬门 personal_fit >= 55）
            practice_to_push: list[dict[str, Any]] = []
            if settings.max_practice_items > 0 and settings.min_practice_score < settings.min_push_score:
                practice_pool = repository.get_opportunities_to_push(
                    min_score=settings.min_practice_score,
                    max_score=settings.min_push_score - 1,
                    min_fit_score=max(55, settings.min_push_personal_fit),
                    limit=max(settings.max_practice_items * 4, 12),
                )
                practice_to_push = select_practice_candidates(
                    practice_pool,
                    limit=settings.max_practice_items,
                    min_fit_score=max(55, settings.min_push_personal_fit),
                    exclude_ids=pushed_money_ids,
                )

            all_pushed = [*opps_to_push, *practice_to_push]
            if not args.dry_run:
                for pushed_opp in all_pushed:
                    if pushed_opp.get("rerank_reason") or pushed_opp.get("is_exploration"):
                        try:
                            repository.update_opportunity_push_meta(
                                str(pushed_opp["id"]),
                                rerank_reason=pushed_opp.get("rerank_reason"),
                                is_exploration=bool(pushed_opp.get("is_exploration", False)),
                            )
                        except Exception:
                            pass
            channels = await notifier.send_daily_digest(
                opps_to_push,
                run_stats=stats,
                dry_run=args.dry_run,
                practice_opportunities=practice_to_push,
            )
            if all_pushed and not args.dry_run and any(c in ("feishu", "telegram") for c in channels):
                repository.mark_opportunities_pushed([opp["id"] for opp in all_pushed])
                for opp_id, msg_id in notifier.last_telegram_message_ids.items():
                    try:
                        repository.set_opportunity_telegram_message_id(opp_id, msg_id)
                    except Exception as exc:
                        logger.warning("回写机会 %s telegram_message_id 失败: %s", opp_id, exc)
            stats["pushed"] = len(all_pushed)
            stats["pushed_money"] = len(opps_to_push)
            stats["pushed_practice"] = len(practice_to_push)
            if theme_alerts:
                try:
                    t_channels = await notifier.send_theme_alerts(
                        theme_alerts, dry_run=args.dry_run
                    )
                    if not args.dry_run and any(
                        c in ("feishu", "telegram") for c in t_channels
                    ):
                        for alert in theme_alerts:
                            t_id = (alert.get("theme") or {}).get("id")
                            if t_id:
                                repository.mark_theme_alerted(
                                    str(t_id), str(alert.get("alert_type") or "first_seen")
                                )
                except Exception as exc:
                    logger.warning("发送需求主题趋势提醒失败（忽略继续）: %s", exc)

        total_cost_usd = round(collect_cost_usd + llm_cost_usd + enrichment_cost_usd, 4)
        stats["estimated_cost_usd"] = total_cost_usd

        top_reject_reasons = (
            _collect_top_reject_reasons(repository, run_id, limit=3)
            if stats["triage_rejected"] > 0
            else []
        )
        stats.update(
            _build_outcome_diagnosis(
                stats,
                source_stats,
                duration_seconds=_elapsed_sec(),
                top_reject_reasons=top_reject_reasons,
            )
        )
        if run_id:
            stats["run_id"] = run_id
            try:
                repository.finish_pipeline_run(
                    run_id=run_id,
                    status="completed",
                    source_stats=source_stats,
                    funnel_stats=stats,
                    estimated_cost_usd=total_cost_usd,
                )
            except Exception as exc:
                logger.warning("回写 pipeline_runs 台账失败: %s", exc)

        logger.info("Opportunity Radar 本次运行完成。统计: %s", stats)
        return stats
    except Exception as exc:
        stats.update(
            _build_outcome_diagnosis(
                stats,
                source_stats,
                duration_seconds=_elapsed_sec(),
                top_reject_reasons=[],
                error_summary=str(exc),
            )
        )
        if run_id:
            stats["run_id"] = run_id
            try:
                repository.finish_pipeline_run(
                    run_id=run_id,
                    status="failed",
                    source_stats=source_stats,
                    funnel_stats=stats,
                    error_summary=str(exc),
                )
            except Exception:
                logger.warning("异常退出时回写 pipeline_runs 台账失败")
        raise
    finally:
        close_fn = getattr(repository, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                logger.warning("关闭数据库连接池失败")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Opportunity Radar 商业机会深度采集与打分管道")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="本地试运行模式：使用内存仓库并把日报打印到控制台，不写库也不发外部推送",
    )
    parser.add_argument(
        "--only-collect",
        action="store_true",
        help="仅执行数据采集与硬去重，不调用 LLM 和推送",
    )
    parser.add_argument(
        "--skip-collect",
        action="store_true",
        help="跳过采集，仅处理库中现有的 pending 信号并推送",
    )
    parser.add_argument(
        "--no-push",
        action="store_true",
        help="执行采集和打分，但不发送每日推送",
    )
    parser.add_argument(
        "--sources",
        type=str,
        default="",
        help="仅运行指定数据源名称（逗号分隔），例如: reddit_pain_points,github_trending_ai_tools",
    )
    parser.add_argument(
        "--max-pending",
        type=int,
        default=200,
        help="单次最多处理的 pending 信号条数（默认 200）",
    )
    return parser.parse_args(argv)


def main() -> int:
    args = parse_args()
    try:
        asyncio.run(run_pipeline(args))
        return 0
    except Exception as exc:
        logger.exception("Opportunity Radar 主流程运行失败: %s", exc)
        if not args.dry_run:
            try:
                settings = get_settings()
                asyncio.run(Notifier(settings).send_alert("主流程运行异常退出", str(exc)))
            except Exception:
                pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
