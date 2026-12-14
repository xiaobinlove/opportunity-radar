"use client";

import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  ArrowRight,
  ChevronDown,
  ChevronRight,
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
import {
  getOutcomeBadgeStyle,
  inferRunDiagnosis,
  RunDetailDrawer,
  RunProgressPanel,
  RunResultCard,
} from "@/components/RunDiagnostics";
import { SchedulerSettingsPanel } from "@/components/SchedulerSettingsPanel";
import { StickyPageHeader } from "@/components/StickyPageHeader";
import {
  FeedbackBadge,
  isResonance,
  ResonanceBadge,
  ScoreBadge,
  WORKFLOW_STAGE_LABELS,
} from "@/components/ScoreBadge";
import {
  ApiError,
  fetchDashboard,
  fetchNorthStarMetrics,
  fetchOpportunities,
  fetchScheduler,
  formatRelativeTime,
  patchOpportunity,
  triggerManualRun,
} from "@/lib/api";
import { formatCronHuman } from "@/lib/cron";
import {
  restoreListScrollAnchor,
  saveListReturnContext,
} from "@/lib/navigation";
import type {
  DashboardSummary,
  NorthStarMetrics,
  Opportunity,
  RunOutcomeSummary,
  UserFeedback,
} from "@/lib/types";

const SKIP_RECENT_RUN_WARN_KEY = "radar_skip_recent_run_warning";

export default function DashboardPage() {
  const { pushToast } = useToast();
  const [summary, setSummary] = useState<DashboardSummary | null>(null);
  const [northStar, setNorthStar] = useState<NorthStarMetrics | null>(null);
  const [topOpps, setTopOpps] = useState<Opportunity[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [dryRunTrigger, setDryRunTrigger] = useState(false);
  const [triggering, setTriggering] = useState(false);
  const [scheduleModalOpen, setScheduleModalOpen] = useState(false);
  const [latestResultCard, setLatestResultCard] =
    useState<RunOutcomeSummary | null>(null);
  const [expandedRunId, setExpandedRunId] = useState<string | null>(null);
  const [confirmRecentRunModalOpen, setConfirmRecentRunModalOpen] =
    useState(false);
  const [dontWarnRecentRun, setDontWarnRecentRun] = useState(false);
  const [highlightedId, setHighlightedId] = useState<string | null>(null);
  const wasRunningRef = useRef(false);
  const runsTableRef = useRef<HTMLDivElement | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [dash, opps, ns] = await Promise.all([
        fetchDashboard(7),
        fetchOpportunities({ min_score: 75, sort_by: "total_score", limit: 6 }),
        fetchNorthStarMetrics().catch(() => null),
      ]);
      setSummary(dash);
      setTopOpps(opps.items);
      if (ns) setNorthStar(ns);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载雷达数据失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadData();
  }, [loadData]);

  useEffect(() => {
    if (loading || topOpps.length === 0) return;
    restoreListScrollAnchor("/", (anchorId) => {
      setHighlightedId(anchorId);
      window.setTimeout(() => {
        setHighlightedId((cur) => (cur === anchorId ? null : cur));
      }, 2400);
    });
  }, [loading, topOpps.length]);

  useEffect(() => {
    if (!confirmRecentRunModalOpen && !scheduleModalOpen) return;
    const onKeyDown = (evt: KeyboardEvent) => {
      if (evt.key === "Escape") {
        setConfirmRecentRunModalOpen(false);
        setScheduleModalOpen(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [confirmRecentRunModalOpen, scheduleModalOpen]);

  const handleOpenDetail = (oppId: string) => {
    saveListReturnContext({
      returnUrl: "/",
      returnLabel: "返回雷达总览",
      anchorAttr: "data-opp-id",
      anchorId: oppId,
      scrollY: typeof window !== "undefined" ? window.scrollY : 0,
    });
  };

  // 追踪运行态：在 is_running 时每 2.5s 轮询进度，结束时自动刷新页面并弹出结果诊断卡
  useEffect(() => {
    const isRunning = Boolean(summary?.scheduler?.is_running);
    if (isRunning) {
      wasRunningRef.current = true;
      const timer = setInterval(async () => {
        try {
          const sched = await fetchScheduler();
          setSummary((prev) => (prev ? { ...prev, scheduler: sched } : prev));
          window.dispatchEvent(
            new CustomEvent("radar:scheduler-updated", { detail: sched })
          );
          if (!sched.is_running && wasRunningRef.current) {
            wasRunningRef.current = false;
            if (sched.last_run_summary) {
              setLatestResultCard(sched.last_run_summary);
            }
            await loadData();
          }
        } catch {
          // 忽略单次轮询波动
        }
      }, 2500);
      return () => clearInterval(timer);
    }
    return undefined;
  }, [summary?.scheduler?.is_running, loadData]);

  const executeRunNow = async (opts: { skip_collect?: boolean } = {}) => {
    setTriggering(true);
    try {
      const res = await triggerManualRun({
        dry_run: dryRunTrigger,
        skip_collect: Boolean(opts.skip_collect),
      });
      wasRunningRef.current = true;
      setLatestResultCard(null);
      setSummary((prev) =>
        prev ? { ...prev, scheduler: res.scheduler } : prev
      );
      window.dispatchEvent(
        new CustomEvent("radar:scheduler-updated", { detail: res.scheduler })
      );
      pushToast(
        opts.skip_collect
          ? "已触发待处理信号重评（跳过采集）"
          : dryRunTrigger
          ? "已启动 Dry-run 试运行采集任务（不写库）"
          : "已触发后台雷达采集与评分任务，正在实时追踪进度...",
        "success"
      );
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        pushToast("已有采集任务正在后台运行中，正在同步进度", "info");
        loadData();
      } else {
        pushToast(err instanceof Error ? err.message : "触发任务失败", "error");
      }
    } finally {
      setTriggering(false);
    }
  };

  const recentRunMinutesAgo = (() => {
    const latestRun = summary?.recent_runs?.[0];
    const refTime = latestRun?.finished_at || latestRun?.started_at;
    if (!refTime) return null;
    const diffMin = Math.floor(
      (Date.now() - new Date(refTime).getTime()) / 60000
    );
    return Number.isNaN(diffMin) || diffMin < 0 ? null : diffMin;
  })();

  const handleTrigger = async () => {
    if (
      !dryRunTrigger &&
      recentRunMinutesAgo !== null &&
      recentRunMinutesAgo < 120
    ) {
      try {
        const skipWarn =
          typeof window !== "undefined" &&
          window.localStorage.getItem(SKIP_RECENT_RUN_WARN_KEY) === "1";
        if (!skipWarn) {
          setDontWarnRecentRun(false);
          setConfirmRecentRunModalOpen(true);
          return;
        }
      } catch {
        // 忽略 localStorage 读取异常
      }
    }
    await executeRunNow();
  };

  const handleInspectRun = (runId: string) => {
    setExpandedRunId(runId);
    setTimeout(() => {
      runsTableRef.current?.scrollIntoView({
        behavior: "smooth",
        block: "start",
      });
    }, 60);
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
      <StickyPageHeader
        title="雷达总览"
        subtitle="聚焦微工具 / 垂直小 SaaS / 浏览器与电商插件的高信噪比商业信号面板"
        actions={
          <div className="flex flex-wrap items-center gap-2.5">
            {summary?.scheduler && (
              <button
                type="button"
                onClick={() => setScheduleModalOpen(true)}
                className="px-3 py-1.5 rounded-lg bg-white hover:bg-slate-50 border border-slate-200 hover:border-blue-300 text-[13px] text-slate-700 flex items-center gap-2 transition-colors"
                title="点击开启/关闭自动触发或调整定时周期"
              >
                <Clock
                  className={`w-3.5 h-3.5 ${
                    summary.scheduler.enabled ? "text-blue-700" : "text-slate-400"
                  }`}
                />
                {summary.scheduler.enabled ? (
                  <span>
                    自动：
                    <span className="text-slate-900 font-medium">
                      {formatCronHuman(summary.scheduler.cron)}
                    </span>
                    {summary.scheduler.next_run_time && (
                      <span className="tabular-nums text-blue-700 ml-1.5">
                        · {formatRelativeTime(summary.scheduler.next_run_time)}
                      </span>
                    )}
                  </span>
                ) : (
                  <span className="text-slate-500">自动触发已关闭</span>
                )}
                <Settings2 className="w-3.5 h-3.5 text-slate-400 ml-0.5" />
              </button>
            )}

            <label className="inline-flex items-center gap-1.5 text-[13px] text-slate-700 cursor-pointer select-none px-2.5 py-1.5 rounded-lg bg-white border border-slate-200">
              <input
                type="checkbox"
                checked={dryRunTrigger}
                onChange={(e) => setDryRunTrigger(e.target.checked)}
                className="rounded border-slate-300 bg-white text-blue-700 focus:ring-0"
              />
              <span>Dry-run</span>
            </label>

            <button
              type="button"
              onClick={handleTrigger}
              disabled={triggering || summary?.scheduler?.is_running}
              className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-blue-700 hover:bg-blue-800 disabled:opacity-50 disabled:cursor-not-allowed text-white font-semibold text-[13px] transition-colors shadow-sm"
            >
              <Play className="w-4 h-4 fill-current" />
              <span>{summary?.scheduler?.is_running ? "采集中..." : "立即执行雷达采集"}</span>
            </button>

            <button
              type="button"
              onClick={loadData}
              disabled={loading}
              className="p-2 rounded-lg bg-white hover:bg-slate-50 border border-slate-200 text-slate-700 transition-colors"
              title="刷新"
            >
              <RefreshCw className={`w-4 h-4 ${loading ? "animate-spin" : ""}`} />
            </button>
          </div>
        }
      />

      {error && (
        <div className="p-4 rounded-xl bg-rose-50 border border-rose-200 text-rose-800 text-sm">
          {error}
        </div>
      )}

      {/* P1: 运行实时进度条 */}
      {summary?.scheduler?.is_running && (
        <RunProgressPanel progress={summary.scheduler.progress} />
      )}

      {/* P2: 运行结束后的结果诊断卡 */}
      {!summary?.scheduler?.is_running && latestResultCard && (
        <RunResultCard
          summary={latestResultCard}
          onDismiss={() => setLatestResultCard(null)}
          onInspectRun={handleInspectRun}
        />
      )}

      {/* KPI Cards */}
      <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-4">
        <KpiCard
          label="累计机会库"
          value={summary?.total_opportunities ?? 0}
          sub={`24h 新增 ${summary?.today_new_count ?? 0}`}
          icon={<Sparkles className="w-4 h-4 text-blue-700" />}
        />
        <KpiCard
          label="高分机会 (≥75)"
          value={summary?.high_score_count ?? 0}
          sub="具备商业切入信号"
          icon={<TrendingUp className="w-4 h-4 text-emerald-700" />}
        />
        <KpiCard
          label="跨平台共振"
          value={summary?.resonance_count ?? 0}
          sub="≥3次且≥2平台"
          icon={<Flame className="w-4 h-4 text-amber-600" />}
        />
        <KpiCard
          label="人工收藏率"
          value={`${summary?.star_rate ?? 0}%`}
          sub={`目标 ≥35% · 已藏 ${summary?.starred_count ?? 0}`}
          highlight={(summary?.star_rate ?? 0) >= 35}
          icon={<Star className="w-4 h-4 text-emerald-700" />}
        />
        <KpiCard
          label="待深挖队列"
          value={summary?.researching_count ?? 0}
          sub="researching 阶段"
          icon={<Clock className="w-4 h-4 text-indigo-700" />}
        />
        <KpiCard
          label="7日估算成本"
          value={`$${(summary?.estimated_cost_7d_usd ?? 0).toFixed(2)}`}
          sub={`近7日运行 ${summary?.recent_runs.length ?? 0} 次`}
          icon={<DollarSign className="w-4 h-4 text-slate-600" />}
        />
      </div>

      {/* North Star Quality Bar (v1.8) */}
      {northStar && (
        <div className="rounded-2xl bg-white border border-slate-200 p-4 grid grid-cols-2 lg:grid-cols-4 gap-3 text-[13px] shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
          <div className="p-3 rounded-xl bg-[#F8FAFC] border border-slate-200">
            <div className="text-slate-600">推送 Precision@5</div>
            <div className="text-lg font-bold text-emerald-700 mt-0.5 tabular-nums">
              {northStar.precision_at_5}%
            </div>
            <div className="text-[13px] text-slate-500 tabular-nums">
              基于近 {northStar.precision_sample_size} 条已评样本
            </div>
          </div>
          <Link
            href="/themes"
            className="p-3 rounded-xl bg-[#F8FAFC] hover:bg-slate-100 border border-slate-200 transition-colors"
          >
            <div className="text-slate-600">本周可立项主题</div>
            <div className="text-lg font-bold text-blue-700 mt-0.5 tabular-nums">
              {northStar.weekly_actionable_themes} 个
            </div>
            <div className="text-[13px] text-slate-500">加速升温 / 已验证 →</div>
          </Link>
          <Link
            href="/sources#audit"
            className="p-3 rounded-xl bg-[#F8FAFC] hover:bg-slate-100 border border-slate-200 transition-colors"
          >
            <div className="text-slate-600">盲审漏报率 (FNR)</div>
            <div className="text-lg font-bold text-amber-700 mt-0.5 tabular-nums">
              {northStar.false_negative_rate}%
            </div>
            <div className="text-[13px] text-slate-500 tabular-nums">
              已盲审 {northStar.audited_total} 条 · 去抽检 →
            </div>
          </Link>
          <div className="p-3 rounded-xl bg-[#F8FAFC] border border-slate-200">
            <div className="text-slate-600">下游行动验证数</div>
            <div className="text-lg font-bold text-indigo-700 mt-0.5 tabular-nums">
              {northStar.validated_action_count} 个
            </div>
            <div className="text-[13px] text-slate-500 tabular-nums">
              异常数据源 {northStar.broken_sources_count} 个
            </div>
          </div>
        </div>
      )}

      {/* Category & Pipeline Runs */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
        <div className="lg:col-span-5 rounded-2xl bg-white border border-slate-200 p-5 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
          <div className="flex items-center justify-between mb-4">
            <h2 className="text-sm font-semibold text-slate-900">赛道分类分布</h2>
            <span className="text-[13px] text-slate-500">按机会入库量</span>
          </div>
          {categories.length === 0 ? (
            <div className="py-10 text-center text-sm text-slate-500">暂无分类数据</div>
          ) : (
            <div className="space-y-3.5">
              {categories.map(([cat, count]) => {
                const widthPct = Math.max(6, Math.round((count / maxCategoryCount) * 100));
                return (
                  <div key={cat} className="space-y-1.5">
                    <div className="flex items-center justify-between text-[13px]">
                      <span className="text-slate-800 font-medium">{cat}</span>
                      <span className="font-mono tabular-nums text-slate-600">{count} 条</span>
                    </div>
                    <div className="h-2 rounded-full bg-slate-100 overflow-hidden">
                      <div
                        className="h-full rounded-full bg-gradient-to-r from-blue-600 to-emerald-600"
                        style={{ width: `${widthPct}%` }}
                      />
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        <div
          ref={runsTableRef}
          className="lg:col-span-7 rounded-2xl bg-white border border-slate-200 p-5 shadow-[0_1px_2px_rgba(15,23,42,0.04)]"
        >
          <div className="flex items-center justify-between mb-4">
            <div className="flex items-center gap-2">
              <h2 className="text-sm font-semibold text-slate-900">近期管道运行台账</h2>
              <span className="text-[13px] text-slate-500 hidden sm:inline">
                点击任意行展开分源统计与淘汰明细
              </span>
            </div>
            <Link
              href="/sources"
              className="text-[13px] text-blue-700 hover:text-blue-900 font-medium inline-flex items-center gap-1"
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
              <table className="w-full text-left text-[13px]">
                <thead>
                  <tr className="border-b border-slate-200 text-slate-600">
                    <th className="pb-2.5 font-medium">时间</th>
                    <th className="pb-2.5 font-medium">运行结论</th>
                    <th className="pb-2.5 font-medium">
                      漏斗（采集 → 新增 → 通过 → 入库）
                    </th>
                    <th className="pb-2.5 font-medium text-right">耗时 / 费用</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-200/80">
                  {summary.recent_runs.slice(0, 6).map((run) => {
                    const f = run.funnel_stats_json || {};
                    const diag = inferRunDiagnosis(run);
                    const isExpanded = expandedRunId === run.id;
                    return (
                      <Fragment key={run.id}>
                        <tr
                          onClick={() =>
                            setExpandedRunId(isExpanded ? null : run.id)
                          }
                          className={`cursor-pointer transition-colors ${
                            isExpanded
                              ? "bg-blue-50/60"
                              : "hover:bg-slate-50"
                          }`}
                        >
                          <td className="py-2.5 text-slate-700 whitespace-nowrap">
                            <div className="inline-flex items-center gap-1.5">
                              {isExpanded ? (
                                <ChevronDown className="w-3.5 h-3.5 text-blue-700" />
                              ) : (
                                <ChevronRight className="w-3.5 h-3.5 text-slate-400" />
                              )}
                              <span>{formatRelativeTime(run.started_at)}</span>
                            </div>
                          </td>
                          <td className="py-2.5 whitespace-nowrap">
                            <span
                              className={`inline-flex px-2 py-0.5 rounded text-[13px] font-medium border ${getOutcomeBadgeStyle(
                                diag.outcome
                              )}`}
                              title={diag.detail}
                            >
                              {diag.label}
                            </span>
                          </td>
                          <td className="py-2.5 font-mono tabular-nums text-slate-700 whitespace-nowrap">
                            <span>{f.collected ?? 0}</span>
                            <span className="text-slate-400"> → </span>
                            <span className="text-blue-700">{f.inserted ?? 0}</span>
                            <span className="text-slate-400"> → </span>
                            <span>{f.triage_passed ?? 0}</span>
                            <span className="text-slate-400"> → </span>
                            <span className="text-emerald-700 font-semibold">
                              {f.scored ?? 0}
                            </span>
                            {((f.merged ?? 0) + (f.batch_merged ?? 0)) > 0 && (
                              <span className="text-blue-700 text-[13px] ml-1">
                                (+{(f.merged ?? 0) + (f.batch_merged ?? 0)}合并)
                              </span>
                            )}
                          </td>
                          <td className="py-2.5 text-right font-mono tabular-nums text-slate-500 whitespace-nowrap">
                            {diag.durationSeconds !== null
                              ? `${diag.durationSeconds}s · `
                              : ""}
                            ${Number(run.estimated_cost_usd || 0).toFixed(3)}
                          </td>
                        </tr>
                        {isExpanded && (
                          <tr>
                            <td colSpan={4} className="p-0">
                              <RunDetailDrawer
                                run={run}
                                onRescueSuccess={() => {
                                  pushToast(
                                    "已将该信号捞回为待评估，并写入初筛正样本学习",
                                    "success"
                                  );
                                }}
                                onTriggerPendingOnly={() =>
                                  executeRunNow({ skip_collect: true })
                                }
                                triggeringPending={
                                  triggering ||
                                  Boolean(summary?.scheduler?.is_running)
                                }
                              />
                            </td>
                          </tr>
                        )}
                      </Fragment>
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
          <h2 className="text-base font-semibold text-slate-900">高分机会精选（≥75分）</h2>
          <Link
            href="/opportunities"
            className="text-[13px] text-blue-700 hover:text-blue-900 inline-flex items-center gap-1 font-semibold"
          >
            进入全部机会探索器 <ArrowRight className="w-3.5 h-3.5" />
          </Link>
        </div>

        {topOpps.length === 0 ? (
          <div className="rounded-2xl bg-white border border-slate-200 p-10 text-center text-sm text-slate-500">
            暂无 ≥75 分的高分机会。你可以点击右上角运行采集，或前往{" "}
            <Link href="/opportunities" className="text-blue-700 underline">
              机会探索器
            </Link>{" "}
            查看全量入库机会。
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
            {topOpps.map((opp) => {
              const isHighlighted = highlightedId === opp.id;
              return (
                <article
                  key={opp.id}
                  id={`opp-${opp.id}`}
                  data-opp-id={opp.id}
                  className={`rounded-2xl bg-white hover:bg-[#FAFBFD] border p-5 flex flex-col justify-between gap-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)] transition-[background-color,border-color] duration-150 ease-out ${
                    isHighlighted
                      ? "border-blue-600 radar-anchor-highlight"
                      : "border-slate-200 hover:border-slate-300"
                  }`}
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
                      onClick={() => handleOpenDetail(opp.id)}
                      className="block text-base font-semibold text-slate-900 hover:text-blue-700 transition-colors leading-snug"
                    >
                      {opp.title}
                    </Link>

                    <div className="text-[13px] text-slate-500 leading-relaxed">
                      {[
                        opp.category,
                        WORKFLOW_STAGE_LABELS[opp.workflow_stage] || opp.workflow_stage,
                        opp.source_platforms.join(", "),
                      ]
                        .filter(Boolean)
                        .join(" · ")}
                    </div>

                    <p className="text-sm text-slate-700 line-clamp-3 leading-relaxed">
                      {opp.card_v2_json?.positioning_contrast || opp.pain_point_summary}
                    </p>
                  </div>

                  <div className="pt-3 border-t border-slate-200 flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5">
                      <button
                        type="button"
                        onClick={() => handleQuickFeedback(opp.id, "starred")}
                        className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[13px] font-medium border transition-colors ${
                          opp.user_feedback === "starred"
                            ? "bg-emerald-50 text-emerald-800 border-emerald-300"
                            : "bg-[#F8FAFC] hover:bg-slate-100 text-slate-700 border-slate-200"
                        }`}
                      >
                        <Star className="w-3.5 h-3.5" />
                        收藏
                      </button>
                      <button
                        type="button"
                        onClick={() => handleQuickFeedback(opp.id, "dismissed")}
                        className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[13px] font-medium border transition-colors ${
                          opp.user_feedback === "dismissed"
                            ? "bg-rose-50 text-rose-800 border-rose-300"
                            : "bg-[#F8FAFC] hover:bg-slate-100 text-slate-600 border-slate-200"
                        }`}
                      >
                        <ThumbsDown className="w-3.5 h-3.5" />
                        毙掉
                      </button>
                    </div>

                    <Link
                      href={`/opportunities/${opp.id}`}
                      onClick={() => handleOpenDetail(opp.id)}
                      className="text-[13px] text-blue-700 hover:text-blue-900 inline-flex items-center gap-1 font-semibold transition-colors"
                    >
                      详情 <ArrowRight className="w-3.5 h-3.5" />
                    </Link>
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </div>

      {confirmRecentRunModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/35 backdrop-blur-sm p-4"
          onClick={() => setConfirmRecentRunModalOpen(false)}
        >
          <div
            className="w-full max-w-md rounded-2xl bg-white border border-amber-200 shadow-2xl p-5 space-y-4"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start gap-3">
              <div className="w-9 h-9 rounded-xl bg-amber-50 border border-amber-200 flex items-center justify-center text-amber-700 shrink-0">
                <AlertTriangle className="w-4 h-4" />
              </div>
              <div className="space-y-1.5">
                <h3 className="text-sm font-semibold text-slate-900">
                  距上次运行仅 {recentRunMinutesAgo ?? 0} 分钟
                </h3>
                <p className="text-[13px] text-slate-600 leading-relaxed">
                  大多数数据源内容与上次高度重合（且 Apify 差评源在冷却期内会自动跳过），本次预计去重后新增极少、大概率不会产出新机会。是否仍要立即运行？
                </p>
              </div>
            </div>

            <label className="flex items-center gap-2 text-[13px] text-slate-600 cursor-pointer select-none pl-1">
              <input
                type="checkbox"
                checked={dontWarnRecentRun}
                onChange={(e) => setDontWarnRecentRun(e.target.checked)}
                className="rounded border-slate-300 bg-white text-blue-700 focus:ring-0"
              />
              <span>以后短时间内运行不再提醒</span>
            </label>

            <div className="flex items-center justify-end gap-2 pt-1">
              <button
                type="button"
                onClick={() => setConfirmRecentRunModalOpen(false)}
                className="px-3.5 py-1.5 rounded-lg bg-slate-100 hover:bg-slate-200 text-[13px] text-slate-700 font-medium"
              >
                先不运行
              </button>
              <button
                type="button"
                onClick={() => {
                  if (dontWarnRecentRun && typeof window !== "undefined") {
                    try {
                      window.localStorage.setItem(SKIP_RECENT_RUN_WARN_KEY, "1");
                    } catch {
                      // 忽略
                    }
                  }
                  setConfirmRecentRunModalOpen(false);
                  executeRunNow();
                }}
                className="px-3.5 py-1.5 rounded-lg bg-blue-700 hover:bg-blue-800 text-white text-[13px] font-semibold"
              >
                仍要立即执行
              </button>
            </div>
          </div>
        </div>
      )}

      {scheduleModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/35 backdrop-blur-sm p-4"
          onClick={() => setScheduleModalOpen(false)}
        >
          <div
            className="w-full max-w-2xl rounded-2xl bg-white border border-slate-200 shadow-2xl p-5 max-h-[90vh] overflow-y-auto"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between mb-3">
              <span className="text-[13px] text-slate-500">
                快捷配置自动触发开关与定时周期
              </span>
              <button
                type="button"
                onClick={() => setScheduleModalOpen(false)}
                className="p-1.5 rounded-lg text-slate-500 hover:text-slate-900 hover:bg-slate-100"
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
      className={`rounded-2xl bg-white border p-4 space-y-2 shadow-[0_1px_2px_rgba(15,23,42,0.04)] ${
        highlight ? "border-emerald-300" : "border-slate-200"
      }`}
    >
      <div className="flex items-center justify-between text-[13px] text-slate-600">
        <span>{label}</span>
        {icon}
      </div>
      <div className="text-2xl font-bold text-slate-900 tabular-nums tracking-tight">
        {value}
      </div>
      <div className="text-[13px] text-slate-500 truncate tabular-nums">{sub}</div>
    </div>
  );
}
