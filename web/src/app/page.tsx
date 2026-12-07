"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  ArrowRight,
  Clock,
  DollarSign,
  Flame,
  Play,
  RefreshCw,
  Settings2,
  Sparkles,
  Star,
  ThumbsDown,
  TrendingUp,
  X,
} from "lucide-react";
import { useToast } from "@/components/AppShell";
import { SchedulerSettingsPanel } from "@/components/SchedulerSettingsPanel";
import {
  FeedbackBadge,
  isResonance,
  ResonanceBadge,
  ScoreBadge,
  WorkflowStageBadge,
} from "@/components/ScoreBadge";
import {
  ApiError,
  fetchDashboard,
  fetchOpportunities,
  formatRelativeTime,
  patchOpportunity,
  triggerManualRun,
} from "@/lib/api";
import { formatCronHuman } from "@/lib/cron";
import type { DashboardSummary, Opportunity, UserFeedback } from "@/lib/types";

export default function DashboardPage() {
  const { pushToast } = useToast();
  const [summary, setSummary] = useState<DashboardSummary | null>(null);
  const [topOpps, setTopOpps] = useState<Opportunity[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [dryRunTrigger, setDryRunTrigger] = useState(false);
  const [triggering, setTriggering] = useState(false);
  const [scheduleModalOpen, setScheduleModalOpen] = useState(false);

  const loadData = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [dash, opps] = await Promise.all([
        fetchDashboard(7),
        fetchOpportunities({ min_score: 75, sort_by: "total_score", limit: 6 }),
      ]);
      setSummary(dash);
      setTopOpps(opps.items);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载雷达数据失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadData();
  }, [loadData]);

  const handleTrigger = async () => {
    setTriggering(true);
    try {
      await triggerManualRun({ dry_run: dryRunTrigger });
      pushToast(
        dryRunTrigger
          ? "已启动 Dry-run 试运行采集任务（不写库）"
          : "已触发后台雷达采集与评分任务",
        "success"
      );
      await loadData();
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        pushToast("已有采集任务正在后台运行中，请稍候", "info");
      } else {
        pushToast(err instanceof Error ? err.message : "触发任务失败", "error");
      }
    } finally {
      setTriggering(false);
    }
  };

  const handleQuickFeedback = async (oppId: string, feedback: UserFeedback) => {
    try {
      const updated = await patchOpportunity(oppId, { user_feedback: feedback });
      setTopOpps((prev) => prev.map((o) => (o.id === oppId ? updated : o)));
      pushToast(feedback === "starred" ? "⭐ 已收藏机会" : "👎 已毙掉（纳入负样本校准）", "success");
      fetchDashboard(7).then(setSummary).catch(() => {});
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "更新失败", "error");
    }
  };

  const categories = Object.entries(summary?.category_distribution || {}).sort(
    (a, b) => b[1] - a[1]
  );
  const maxCategoryCount = categories.length > 0 ? Math.max(...categories.map((c) => c[1])) : 1;

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-white">雷达总览</h1>
          <p className="text-sm text-slate-400 mt-1">
            聚焦微工具 / 垂直小 SaaS / 浏览器与电商插件的高信噪比商业信号面板
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          {summary?.scheduler && (
            <button
              type="button"
              onClick={() => setScheduleModalOpen(true)}
              className="px-3 py-1.5 rounded-lg bg-[#0F1623] hover:bg-slate-800/80 border border-slate-800 hover:border-cyan-500/40 text-xs text-slate-300 flex items-center gap-2 transition-colors"
              title="点击开启/关闭自动触发或调整定时周期"
            >
              <Clock
                className={`w-3.5 h-3.5 ${
                  summary.scheduler.enabled ? "text-cyan-400" : "text-slate-500"
                }`}
              />
              {summary.scheduler.enabled ? (
                <span>
                  自动：
                  <span className="text-slate-100 font-medium">
                    {formatCronHuman(summary.scheduler.cron)}
                  </span>
                  {summary.scheduler.next_run_time && (
                    <span className="font-mono text-cyan-300 ml-1.5">
                      · {formatRelativeTime(summary.scheduler.next_run_time)}
                    </span>
                  )}
                </span>
              ) : (
                <span className="text-slate-400">自动触发已关闭</span>
              )}
              <Settings2 className="w-3.5 h-3.5 text-slate-400 ml-0.5" />
            </button>
          )}

          <label className="inline-flex items-center gap-1.5 text-xs text-slate-300 cursor-pointer select-none px-2.5 py-1.5 rounded-lg bg-[#0F1623] border border-slate-800">
            <input
              type="checkbox"
              checked={dryRunTrigger}
              onChange={(e) => setDryRunTrigger(e.target.checked)}
              className="rounded border-slate-600 bg-slate-900 text-emerald-500 focus:ring-0"
            />
            <span>Dry-run</span>
          </label>

          <button
            onClick={handleTrigger}
            disabled={triggering || summary?.scheduler?.is_running}
            className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-emerald-500 hover:bg-emerald-400 disabled:opacity-50 disabled:cursor-not-allowed text-slate-950 font-semibold text-sm transition-colors shadow-lg shadow-emerald-500/15"
          >
            <Play className="w-4 h-4 fill-current" />
            <span>{summary?.scheduler?.is_running ? "采集中..." : "立即执行雷达采集"}</span>
          </button>

          <button
            onClick={loadData}
            disabled={loading}
            className="p-2 rounded-lg bg-[#0F1623] hover:bg-slate-800 border border-slate-800 text-slate-300 transition-colors"
            title="刷新"
          >
            <RefreshCw className={`w-4 h-4 ${loading ? "animate-spin" : ""}`} />
          </button>
        </div>
      </div>

      {error && (
        <div className="p-4 rounded-xl bg-rose-500/10 border border-rose-500/30 text-rose-200 text-sm">
          {error}
        </div>
      )}

      {/* KPI Cards */}
      <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-4">
        <KpiCard
          label="累计机会库"
          value={summary?.total_opportunities ?? 0}
          sub={`24h 新增 ${summary?.today_new_count ?? 0}`}
          icon={<Sparkles className="w-4 h-4 text-cyan-400" />}
        />
        <KpiCard
          label="高分机会 (≥75)"
          value={summary?.high_score_count ?? 0}
          sub="具备商业切入信号"
          icon={<TrendingUp className="w-4 h-4 text-emerald-400" />}
        />
        <KpiCard
          label="跨平台共振"
          value={summary?.resonance_count ?? 0}
          sub="≥3次且≥2平台"
          icon={<Flame className="w-4 h-4 text-amber-400" />}
        />
        <KpiCard
          label="人工收藏率"
          value={`${summary?.star_rate ?? 0}%`}
          sub={`目标 ≥35% · 已藏 ${summary?.starred_count ?? 0}`}
          highlight={(summary?.star_rate ?? 0) >= 35}
          icon={<Star className="w-4 h-4 text-emerald-400" />}
        />
        <KpiCard
          label="待深挖队列"
          value={summary?.researching_count ?? 0}
          sub="researching 阶段"
          icon={<Clock className="w-4 h-4 text-indigo-400" />}
        />
        <KpiCard
          label="7日估算成本"
          value={`$${(summary?.estimated_cost_7d_usd ?? 0).toFixed(2)}`}
          sub={`近7日运行 ${summary?.recent_runs.length ?? 0} 次`}
          icon={<DollarSign className="w-4 h-4 text-slate-300" />}
        />
      </div>

      {/* Category & Pipeline Runs */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
        <div className="lg:col-span-5 rounded-2xl bg-[#0F1623] border border-slate-800/80 p-5">
          <div className="flex items-center justify-between mb-4">
            <h2 className="text-sm font-semibold text-white">赛道分类分布</h2>
            <span className="text-xs text-slate-400">按机会入库量</span>
          </div>
          {categories.length === 0 ? (
            <div className="py-10 text-center text-sm text-slate-500">暂无分类数据</div>
          ) : (
            <div className="space-y-3.5">
              {categories.map(([cat, count]) => {
                const widthPct = Math.max(6, Math.round((count / maxCategoryCount) * 100));
                return (
                  <div key={cat} className="space-y-1.5">
                    <div className="flex items-center justify-between text-xs">
                      <span className="text-slate-200 font-medium">{cat}</span>
                      <span className="font-mono tabular-nums text-slate-400">{count} 条</span>
                    </div>
                    <div className="h-2 rounded-full bg-slate-800/90 overflow-hidden">
                      <div
                        className="h-full rounded-full bg-gradient-to-r from-emerald-500 to-cyan-400"
                        style={{ width: `${widthPct}%` }}
                      />
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        <div className="lg:col-span-7 rounded-2xl bg-[#0F1623] border border-slate-800/80 p-5">
          <div className="flex items-center justify-between mb-4">
            <h2 className="text-sm font-semibold text-white">近期管道运行台账</h2>
            <Link
              href="/sources"
              className="text-xs text-cyan-400 hover:text-cyan-300 inline-flex items-center gap-1"
            >
              查看数据源健康 <ArrowRight className="w-3.5 h-3.5" />
            </Link>
          </div>
          {!summary?.recent_runs?.length ? (
            <div className="py-10 text-center text-sm text-slate-500">
              尚无运行台账记录，点击右上角即可触发首次采集。
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead>
                  <tr className="border-b border-slate-800 text-slate-400">
                    <th className="pb-2.5 font-medium">时间</th>
                    <th className="pb-2.5 font-medium">状态</th>
                    <th className="pb-2.5 font-medium">漏斗转化（采集 → 初筛 → 入库）</th>
                    <th className="pb-2.5 font-medium text-right">估算费用</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/60">
                  {summary.recent_runs.slice(0, 6).map((run) => {
                    const f = run.funnel_stats_json || {};
                    return (
                      <tr key={run.id} className="hover:bg-slate-800/25">
                        <td className="py-2.5 text-slate-300 whitespace-nowrap">
                          {formatRelativeTime(run.started_at)}
                        </td>
                        <td className="py-2.5">
                          <span
                            className={`inline-flex px-2 py-0.5 rounded text-[11px] font-medium border ${
                              run.status === "completed"
                                ? "bg-emerald-500/10 text-emerald-300 border-emerald-500/30"
                                : run.status === "failed"
                                ? "bg-rose-500/10 text-rose-300 border-rose-500/30"
                                : "bg-amber-500/10 text-amber-300 border-amber-500/30"
                            }`}
                          >
                            {run.status}
                          </span>
                        </td>
                        <td className="py-2.5 font-mono tabular-nums text-slate-300">
                          {f.collected ?? 0} → {f.triage_passed ?? 0} →{" "}
                          <span className="text-emerald-300 font-semibold">{f.scored ?? 0}</span>
                        </td>
                        <td className="py-2.5 text-right font-mono tabular-nums text-slate-400">
                          ${Number(run.estimated_cost_usd || 0).toFixed(3)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>

      {/* Top High-Score Opportunities */}
      <div className="space-y-4">
        <div className="flex items-center justify-between">
          <h2 className="text-base font-semibold text-white">高分机会精选（≥75分）</h2>
          <Link
            href="/opportunities"
            className="text-xs text-emerald-400 hover:text-emerald-300 inline-flex items-center gap-1 font-medium"
          >
            进入全部机会探索器 <ArrowRight className="w-3.5 h-3.5" />
          </Link>
        </div>

        {topOpps.length === 0 ? (
          <div className="rounded-2xl bg-[#0F1623] border border-slate-800/80 p-10 text-center text-sm text-slate-400">
            暂无 ≥75 分的高分机会。你可以点击右上角运行采集，或前往{" "}
            <Link href="/opportunities" className="text-cyan-400 underline">
              机会探索器
            </Link>{" "}
            查看全量入库机会。
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
            {topOpps.map((opp) => (
              <div
                key={opp.id}
                className="rounded-2xl bg-[#0F1623] hover:bg-[#131C2E] border border-slate-800/80 hover:border-slate-700 p-5 flex flex-col justify-between gap-4 transition-all"
              >
                <div className="space-y-3">
                  <div className="flex items-start justify-between gap-2">
                    <ScoreBadge score={opp.total_score} />
                    <div className="flex flex-wrap items-center justify-end gap-1.5">
                      {isResonance(opp.mention_count, opp.source_platforms) && (
                        <ResonanceBadge />
                      )}
                      <FeedbackBadge feedback={opp.user_feedback} />
                    </div>
                  </div>

                  <Link
                    href={`/opportunities/${opp.id}`}
                    className="block text-base font-semibold text-white hover:text-emerald-300 transition-colors leading-snug"
                  >
                    {opp.title}
                  </Link>

                  <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-slate-400">
                    <span className="px-2 py-0.5 rounded bg-slate-800 text-slate-300">
                      {opp.category}
                    </span>
                    <WorkflowStageBadge stage={opp.workflow_stage} />
                    <span>· {opp.source_platforms.join(", ")}</span>
                  </div>

                  <p className="text-xs text-slate-300 line-clamp-3 leading-relaxed">
                    {opp.pain_point_summary}
                  </p>
                </div>

                <div className="pt-3 border-t border-slate-800/80 flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5">
                    <button
                      onClick={() => handleQuickFeedback(opp.id, "starred")}
                      className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-xs font-medium border transition-colors ${
                        opp.user_feedback === "starred"
                          ? "bg-emerald-500/20 text-emerald-300 border-emerald-500/40"
                          : "bg-slate-800/80 hover:bg-slate-800 text-slate-300 border-slate-700"
                      }`}
                    >
                      <Star className="w-3.5 h-3.5" />
                      收藏
                    </button>
                    <button
                      onClick={() => handleQuickFeedback(opp.id, "dismissed")}
                      className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-xs font-medium border transition-colors ${
                        opp.user_feedback === "dismissed"
                          ? "bg-rose-500/20 text-rose-300 border-rose-500/40"
                          : "bg-slate-800/80 hover:bg-slate-800 text-slate-400 border-slate-700"
                      }`}
                    >
                      <ThumbsDown className="w-3.5 h-3.5" />
                      毙掉
                    </button>
                  </div>

                  <Link
                    href={`/opportunities/${opp.id}`}
                    className="text-xs text-cyan-400 hover:text-cyan-300 inline-flex items-center gap-1"
                  >
                    详情 <ArrowRight className="w-3 h-3" />
                  </Link>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {scheduleModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/75 backdrop-blur-sm p-4"
          onClick={() => setScheduleModalOpen(false)}
        >
          <div
            className="w-full max-w-2xl rounded-2xl bg-[#0F1623] border border-slate-700/80 shadow-2xl p-5 max-h-[90vh] overflow-y-auto"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between mb-3">
              <span className="text-xs text-slate-400">
                快捷配置自动触发开关与定时周期
              </span>
              <button
                type="button"
                onClick={() => setScheduleModalOpen(false)}
                className="p-1.5 rounded-lg text-slate-400 hover:text-white hover:bg-slate-800"
                title="关闭"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <SchedulerSettingsPanel
              compact
              initialStatus={summary?.scheduler || null}
              onSaved={(updated) => {
                setSummary((prev) =>
                  prev ? { ...prev, scheduler: updated } : prev
                );
                setScheduleModalOpen(false);
              }}
            />
          </div>
        </div>
      )}
    </div>
  );
}

function KpiCard({
  label,
  value,
  sub,
  icon,
  highlight = false,
}: {
  label: string;
  value: string | number;
  sub: string;
  icon: React.ReactNode;
  highlight?: boolean;
}) {
  return (
    <div
      className={`rounded-2xl bg-[#0F1623] border p-4 space-y-2 ${
        highlight ? "border-emerald-500/40" : "border-slate-800/80"
      }`}
    >
      <div className="flex items-center justify-between text-xs text-slate-400">
        <span>{label}</span>
        {icon}
      </div>
      <div className="text-2xl font-bold text-white tabular-nums tracking-tight">
        {value}
      </div>
      <div className="text-[11px] text-slate-400 truncate">{sub}</div>
    </div>
  );
}
