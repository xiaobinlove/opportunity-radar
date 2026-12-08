from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from typing import Any

from db.repository import _parse_datetime


def _estimate_source_run_cost(collector_type: str, collected: int) -> float:
    ctype = (collector_type or "").lower()
    if ctype == "apify":
        return 0.008 + 0.0005 * max(0, collected)
    if ctype == "firecrawl":
        return 0.01 + 0.002 * max(0, collected)
    return 0.0


def compute_source_health_and_roi(
    sources: list[dict[str, Any]],
    runs: list[dict[str, Any]],
    opportunities: list[dict[str, Any]],
    *,
    seed: int | None = None,
) -> dict[str, dict[str, Any]]:
    """
    计算每个数据源的：
    1. 采集健康度（连续空抓天数/次数、解析/网络报错率）
    2. 经济 ROI（stars_per_dollar）
    3. Thompson Sampling Bandit 预算分配建议（boost / keep / trim）
    """
    rng = random.Random(seed)
    ordered_runs = sorted(
        runs,
        key=lambda r: str(r.get("started_at") or ""),
        reverse=True,
    )

    # 按平台汇总人工评价正负样本
    plat_feedback: dict[str, dict[str, int]] = {}
    for opp in opportunities:
        fb = opp.get("user_feedback")
        if fb not in ("starred", "dismissed"):
            continue
        for plat in opp.get("source_platforms") or []:
            p = str(plat).strip()
            if not p:
                continue
            bucket = plat_feedback.setdefault(p, {"starred": 0, "dismissed": 0})
            bucket[fb] += 1

    results: dict[str, dict[str, Any]] = {}
    for src in sources:
        name = str(src.get("source_name") or "")
        platform = str(src.get("source_platform") or "")
        ctype = str(src.get("collector_type") or "")
        if not name:
            continue

        total_obs = 0
        error_runs = 0
        consecutive_zero = 0
        zero_streak_broken = False
        cost_30d = 0.0

        for run in ordered_runs:
            src_stats = run.get("source_stats_json") or {}
            if not isinstance(src_stats, dict) or name not in src_stats:
                continue
            info = src_stats[name]
            if not isinstance(info, dict):
                continue
            if info.get("skipped_reason") == "cooldown":
                continue

            total_obs += 1
            collected = int(info.get("collected") or 0)
            has_err = bool(info.get("error"))
            if has_err:
                error_runs += 1
            if not has_err:
                cost_30d += _estimate_source_run_cost(ctype, collected)

            if not zero_streak_broken:
                if collected == 0 or has_err:
                    consecutive_zero += 1
                else:
                    zero_streak_broken = True

        error_rate = round((error_runs / total_obs) * 100, 1) if total_obs > 0 else 0.0
        if (total_obs >= 3 and consecutive_zero >= 3) or (total_obs >= 2 and error_rate >= 50.0):
            health_status = "broken"
            health_note = (
                f"连续 {consecutive_zero} 次空抓或报错率 {error_rate}%，请检查接口/Actor"
            )
        elif consecutive_zero == 2 or error_rate >= 25.0:
            health_status = "warning"
            health_note = f"近期波动（空抓 {consecutive_zero} 次 · 报错 {error_rate}%）"
        else:
            health_status = "healthy"
            health_note = "采集正常"

        fb_counts = plat_feedback.get(platform, {"starred": 0, "dismissed": 0})
        starred = fb_counts["starred"]
        dismissed = fb_counts["dismissed"]
        alpha = 1 + starred
        beta = 1 + dismissed
        bandit_mean = round(alpha / (alpha + beta), 3)
        bandit_sample = round(rng.betavariate(alpha, beta), 3)

        is_free_tier = ctype == "api_rss"
        eff_cost = round(cost_30d, 4)
        denom = 0.05 if eff_cost < 0.05 else eff_cost
        stars_per_dollar = round(starred / denom, 1)

        if starred >= 2 and bandit_mean >= 0.6:
            budget_rec = "boost"
        elif dismissed >= 3 and bandit_mean < 0.35:
            budget_rec = "trim"
        else:
            budget_rec = "keep"

        results[name] = {
            "health": {
                "health_status": health_status,
                "health_note": health_note,
                "consecutive_zero_runs": consecutive_zero,
                "error_rate": error_rate,
                "observed_runs": total_obs,
            },
            "roi": {
                "is_free_tier": is_free_tier,
                "cost_30d_usd": eff_cost,
                "starred_count": starred,
                "dismissed_count": dismissed,
                "stars_per_dollar": stars_per_dollar,
                "bandit_alpha": alpha,
                "bandit_beta": beta,
                "bandit_mean": bandit_mean,
                "bandit_sample": bandit_sample,
                "budget_recommendation": budget_rec,
            },
        }
    return results


def compute_north_star_metrics(
    opportunities: list[dict[str, Any]],
    themes: list[dict[str, Any]],
    audit_stats: dict[str, Any],
    source_health_roi: dict[str, dict[str, Any]],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """计算北极星产品指标：Precision@5、每周可立项主题数、盲审漏报率、下游行动验证数。"""
    ref_now = now or datetime.now(timezone.utc)
    cutoff_7d = ref_now - timedelta(days=7)

    # 1. Precision@5：近期已推送且已复核的机会中收藏占比
    pushed_reviewed = [
        o
        for o in opportunities
        if o.get("pushed_at") and o.get("user_feedback") in ("starred", "dismissed")
    ]
    pushed_reviewed.sort(key=lambda o: str(o.get("pushed_at") or ""), reverse=True)
    recent_sample = pushed_reviewed[:25]
    if recent_sample:
        starred_cnt = sum(1 for o in recent_sample if o.get("user_feedback") == "starred")
        precision_at_5 = round((starred_cnt / len(recent_sample)) * 100, 1)
    else:
        all_reviewed = [
            o for o in opportunities if o.get("user_feedback") in ("starred", "dismissed")
        ]
        starred_cnt = sum(1 for o in all_reviewed if o.get("user_feedback") == "starred")
        precision_at_5 = (
            round((starred_cnt / len(all_reviewed)) * 100, 1) if all_reviewed else 0.0
        )

    # 2. 每周可立项主题数（近7天活跃且处于 accelerating / validated）
    weekly_actionable_themes = 0
    for t in themes:
        if t.get("status") not in ("accelerating", "validated"):
            continue
        dt = _parse_datetime(t.get("last_seen_at") or t.get("first_seen_at"))
        if dt is None or dt >= cutoff_7d:
            weekly_actionable_themes += 1

    # 3. 下游真实验证推进数
    validated_action_count = sum(
        1
        for o in opportunities
        if o.get("workflow_stage") in ("validating", "launched")
        or (o.get("validation_outcome") not in (None, "", "none"))
    )

    # 4. 源 ROI Top 列表
    roi_ranking = [
        {
            "source_name": name,
            **info["roi"],
            "health_status": info["health"]["health_status"],
        }
        for name, info in source_health_roi.items()
    ]
    roi_ranking.sort(
        key=lambda x: (x["bandit_mean"], x["stars_per_dollar"]), reverse=True
    )

    return {
        "precision_at_5": precision_at_5,
        "precision_sample_size": len(recent_sample) or len(
            [o for o in opportunities if o.get("user_feedback") in ("starred", "dismissed")]
        ),
        "weekly_actionable_themes": weekly_actionable_themes,
        "validated_action_count": validated_action_count,
        "false_negative_rate": float(audit_stats.get("false_negative_rate") or 0.0),
        "audited_total": int(audit_stats.get("audited_total") or 0),
        "false_negative_count": int(audit_stats.get("false_negative_count") or 0),
        "true_negative_count": int(audit_stats.get("true_negative_count") or 0),
        "broken_sources_count": sum(
            1
            for info in source_health_roi.values()
            if info["health"]["health_status"] == "broken"
        ),
        "source_roi_top": roi_ranking[:6],
    }
