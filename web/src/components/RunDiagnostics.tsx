"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  Clock,
  ExternalLink,
  GitMerge,
  Loader2,
  Play,
  RotateCcw,
  ShieldAlert,
  Sparkles,
  X,
  XCircle,
} from "lucide-react";
import { fetchRunSignals, rescueSignal } from "@/lib/api";
import type {
  PipelineRun,
  RunOutcomeSummary,
  RunProgress,
  RunSignalItem,
  RunSignalsResponse,
} from "@/lib/types";

export interface DerivedDiagnosis {
  outcome: string;
  label: string;
  detail: string;
  topRejectReasons: Array<{ reason: string; count: number }>;
  durationSeconds: number | null;
}

export function inferRunDiagnosis(run: PipelineRun): DerivedDiagnosis {
  const f = run.funnel_stats_json || {};
  const collected = Number(f.collected ?? 0);
  const inserted = Number(f.inserted ?? 0);
  const pending = Number(f.pending_processed ?? inserted);
  const passed = Number(f.triage_passed ?? 0);
  const rejected = Number(f.triage_rejected ?? 0);
  const merged = Number(f.merged ?? 0) + Number(f.batch_merged ?? 0);
  const scored = Number(f.scored ?? 0);

  let durationSeconds: number | null =
    typeof f.duration_seconds === "number" ? f.duration_seconds : null;
  if (durationSeconds === null && run.started_at && run.finished_at) {
    const diff = Math.round(
      (new Date(run.finished_at).getTime() - new Date(run.started_at).getTime()) /
        1000
    );
    if (!Number.isNaN(diff) && diff >= 0) {
      durationSeconds = diff;
    }
  }

  if (f.outcome && f.outcome_label && f.outcome_detail) {
    return {
      outcome: f.outcome,
      label: f.outcome_label,
      detail: f.outcome_detail,
      topRejectReasons: f.top_reject_reasons || [],
      durationSeconds,
    };
  }

  if (run.status === "running") {
    return {
      outcome: "running",
      label: "运行中",
      detail: "后台正在执行采集与分析...",
      topRejectReasons: [],
      durationSeconds,
    };
  }
  if (run.status === "failed") {
    return {
      outcome: "failed",
      label: "运行失败",
      detail: run.error_summary || "流程执行异常中断",
      topRejectReasons: [],
      durationSeconds,
    };
  }
  if (f.budget_guard_triggered) {
    return {
      outcome: "budget_guard",
      label: "触发预算熔断",
      detail: "已达每日预算上限，自动跳过。",
      topRejectReasons: [],
      durationSeconds,
    };
  }
  if (scored > 0) {
    return {
      outcome: "new_opportunities",
      label: `发现 ${scored} 个机会`,
      detail: `采集 ${collected} 条，新增 ${inserted} 条，初筛通过 ${passed} 条，新入库 ${scored} 个机会。`,
      topRejectReasons: [],
      durationSeconds,
    };
  }
  if (merged > 0) {
    return {
      outcome: "merged_only",
      label: `归并 ${merged} 条热度`,
      detail: `新增 ${inserted} 条，初筛通过 ${passed} 条，均合并进已有相似机会。`,
      topRejectReasons: [],
      durationSeconds,
    };
  }
  if (pending > 0 && passed === 0) {
    const dup = Math.max(0, collected - inserted);
    return {
      outcome: "all_rejected",
      label: "全部初筛淘汰",
      detail: `抓到 ${collected} 条（其中 ${dup} 条已见过），新增/处理 ${pending} 条信号全部未通过初筛（${rejected} 条淘汰）。`,
      topRejectReasons: f.top_reject_reasons || [],
      durationSeconds,
    };
  }
  return {
    outcome: "no_new_signals",
    label: "无新增信号",
    detail:
      collected > 0
        ? `抓到 ${collected} 条但全部在历史运行中见过，去重后新增 0 条。`
        : "各数据源暂未返回新内容（或处于冷却期）。",
    topRejectReasons: [],
    durationSeconds,
  };
}

export function getOutcomeBadgeStyle(outcome: string): string {
  switch (outcome) {
    case "new_opportunities":
      return "bg-emerald-50 text-emerald-800 border-emerald-200";
    case "merged_only":
      return "bg-blue-50 text-blue-800 border-blue-200";
    case "all_rejected":
      return "bg-amber-50 text-amber-800 border-amber-200";
    case "no_new_signals":
    case "collected_only":
      return "bg-slate-100 text-slate-700 border-slate-200";
    case "budget_guard":
      return "bg-orange-50 text-orange-800 border-orange-200";
    case "failed":
      return "bg-rose-50 text-rose-800 border-rose-200";
    default:
      return "bg-indigo-50 text-indigo-800 border-indigo-200";
  }
}

const PROGRESS_STEPS = [
  { key: "collecting", label: "采集与去重" },
  { key: "triage", label: "阶段 1 初筛" },
  { key: "dedup", label: "语义归并" },
  { key: "scoring", label: "阶段 2 深评" },
  { key: "notifying", label: "写入台账" },
];

export function RunProgressPanel({
  progress,
}: {
  progress: RunProgress | null | undefined;
}) {
  const [elapsedSec, setElapsedSec] = useState(0);

  useEffect(() => {
    const startMs = progress?.started_at
      ? new Date(progress.started_at).getTime()
      : Date.now();
    const update = () => {
      setElapsedSec(Math.max(0, Math.floor((Date.now() - startMs) / 1000)));
    };
    update();
    const timer = setInterval(update, 1000);
    return () => clearInterval(timer);
  }, [progress?.started_at]);

  const stage = progress?.stage || "starting";
  const activeIndex = Math.max(
    0,
    PROGRESS_STEPS.findIndex((s) => s.key === stage)
  );

  return (
    <div className="rounded-2xl bg-white border border-blue-200 p-4 sm:p-5 shadow-sm space-y-4">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
        <div className="flex items-center gap-2.5">
          <div className="w-8 h-8 rounded-xl bg-blue-50 border border-blue-200 flex items-center justify-center text-blue-700">
            <Loader2 className="w-4 h-4 animate-spin" />
          </div>
          <div>
            <div className="text-sm font-semibold text-slate-900">
              {progress?.stage_label || "雷达后台执行中..."}
            </div>
            <div className="text-[13px] text-slate-600 mt-0.5">
              {progress?.current_source
                ? `当前数据源：${progress.current_source}${
                    progress.source_state === "cooldown" ? "（冷却跳过）" : ""
                  }`
                : "跑完后将自动刷新页面并生成本次结果诊断"}
            </div>
          </div>
        </div>

        <div className="flex items-center gap-3 text-[13px] font-mono">
          {typeof progress?.collected === "number" && (
            <span className="px-2.5 py-1 rounded-lg bg-[#F1F4F8] border border-slate-200 text-slate-700">
              已抓取 {progress.collected} · 新增{" "}
              <span className="text-emerald-700 font-semibold">
                {progress.inserted ?? 0}
              </span>
            </span>
          )}
          <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-blue-50 border border-blue-200 text-blue-800">
            <Clock className="w-3.5 h-3.5" />
            {elapsedSec}s
          </span>
        </div>
      </div>

      {/* Stepper */}
      <div className="grid grid-cols-5 gap-2">
        {PROGRESS_STEPS.map((step, idx) => {
          const isDone =
            stage !== "starting" && idx < activeIndex;
          const isCurrent =
            (stage === "starting" && idx === 0) || idx === activeIndex;
          return (
            <div key={step.key} className="space-y-1.5">
              <div
                className={`h-1.5 rounded-full transition-colors ${
                  isDone
                    ? "bg-emerald-600"
                    : isCurrent
                    ? "bg-blue-600"
                    : "bg-slate-200"
                }`}
              />
              <div
                className={`text-[13px] truncate ${
                  isDone
                    ? "text-emerald-700 font-medium"
                    : isCurrent
                    ? "text-blue-700 font-semibold"
                    : "text-slate-500"
                }`}
              >
                {step.label}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function RunResultCard({
  summary,
  onDismiss,
  onInspectRun,
}: {
  summary: RunOutcomeSummary;
  onDismiss: () => void;
  onInspectRun?: (runId: string) => void;
}) {
  const outcome = summary.outcome || "no_new_signals";
  const theme = (() => {
    switch (outcome) {
      case "new_opportunities":
        return {
          wrap: "bg-emerald-50 border-emerald-200",
          icon: <CheckCircle2 className="w-5 h-5 text-emerald-700" />,
          titleCls: "text-emerald-900",
        };
      case "merged_only":
        return {
          wrap: "bg-blue-50 border-blue-200",
          icon: <GitMerge className="w-5 h-5 text-blue-700" />,
          titleCls: "text-blue-900",
        };
      case "all_rejected":
        return {
          wrap: "bg-amber-50 border-amber-200",
          icon: <AlertTriangle className="w-5 h-5 text-amber-700" />,
          titleCls: "text-amber-900",
        };
      case "budget_guard":
        return {
          wrap: "bg-orange-50 border-orange-200",
          icon: <ShieldAlert className="w-5 h-5 text-orange-700" />,
          titleCls: "text-orange-900",
        };
      case "failed":
        return {
          wrap: "bg-rose-50 border-rose-200",
          icon: <XCircle className="w-5 h-5 text-rose-700" />,
          titleCls: "text-rose-900",
        };
      default:
        return {
          wrap: "bg-white border-slate-200",
          icon: <Sparkles className="w-5 h-5 text-slate-700" />,
          titleCls: "text-slate-900",
        };
    }
  })();

  const f = summary.funnel_stats || {};
  const reasons = summary.top_reject_reasons || [];

  return (
    <div className={`rounded-2xl border p-4 sm:p-5 ${theme.wrap} space-y-3`}>
      <div className="flex items-start justify-between gap-3">
        <div className="flex items-start gap-3">
          <div className="mt-0.5 shrink-0">{theme.icon}</div>
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <span className={`text-sm font-semibold ${theme.titleCls}`}>
                本次运行结论：{summary.outcome_label || "已完成"}
              </span>
              {typeof f.estimated_cost_usd === "number" && (
                <span className="px-2 py-0.5 rounded bg-white border border-slate-200 text-[13px] font-mono text-slate-700">
                  费用 ${Number(f.estimated_cost_usd).toFixed(4)}
                </span>
              )}
            </div>
            <p className="text-[13px] text-slate-700 leading-relaxed">
              {summary.outcome_detail}
            </p>
          </div>
        </div>

        <button
          type="button"
          onClick={onDismiss}
          className="p-1 rounded-lg hover:bg-slate-200/70 text-slate-500 hover:text-slate-900 shrink-0"
          title="收起结论"
        >
          <X className="w-4 h-4" />
        </button>
      </div>

      {reasons.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 pl-8">
          <span className="text-[13px] text-amber-800">主要淘汰理由：</span>
          {reasons.map((item) => (
            <span
              key={item.reason}
              className="px-2 py-0.5 rounded-md bg-white border border-amber-200 text-[13px] text-amber-900"
            >
              {item.reason} ×{item.count}
            </span>
          ))}
        </div>
      )}

      {summary.error_sources && summary.error_sources.length > 0 && (
        <div className="pl-8 text-[13px] text-rose-700">
          异常数据源：{summary.error_sources.map((e) => e.source).join("、")}
        </div>
      )}

      <div className="pl-8 flex flex-wrap items-center gap-2.5">
        {summary.run_id && onInspectRun && (
          <button
            type="button"
            onClick={() => onInspectRun(summary.run_id!)}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-white hover:bg-slate-50 border border-slate-200 text-[13px] text-blue-700 font-medium transition-colors"
          >
            查看本次分源统计与淘汰明细
          </button>
        )}
        {outcome === "new_opportunities" && (
          <Link
            href="/opportunities"
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-blue-700 hover:bg-blue-800 text-white text-[13px] font-semibold transition-colors"
          >
            去机会探索器查看
          </Link>
        )}
      </div>
    </div>
  );
}

export function RunDetailDrawer({
  run,
  onRescueSuccess,
  onTriggerPendingOnly,
  triggeringPending,
}: {
  run: PipelineRun;
  onRescueSuccess?: () => void;
  onTriggerPendingOnly?: () => void;
  triggeringPending?: boolean;
}) {
  const [data, setData] = useState<RunSignalsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [statusTab, setStatusTab] = useState<string>("all");
  const [editingRescueId, setEditingRescueId] = useState<string | null>(null);
  const [rescueNote, setRescueNote] = useState("");
  const [rescuingId, setRescuingId] = useState<string | null>(null);
  const [rescuedCountInSession, setRescuedCountInSession] = useState(0);

  const loadSignals = async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetchRunSignals(run.id);
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载运行信号明细失败");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadSignals();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [run.id]);

  const handleConfirmRescue = async (signalId: string) => {
    setRescuingId(signalId);
    try {
      const res = await rescueSignal(signalId, rescueNote.trim() || undefined);
      setData((prev) => {
        if (!prev) return prev;
        const nextItems = prev.items.map((item) =>
          item.id === signalId ? res.signal : item
        );
        return {
          ...prev,
          items: nextItems,
          counts: {
            ...prev.counts,
            rejected: Math.max(0, prev.counts.rejected - 1),
            pending: prev.counts.pending + 1,
          },
        };
      });
      setEditingRescueId(null);
      setRescueNote("");
      setRescuedCountInSession((n) => n + 1);
      onRescueSuccess?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : "捞回信号失败");
    } finally {
      setRescuingId(null);
    }
  };

  const sourceEntries = Object.entries(run.source_stats_json || {});
  const items = data?.items || [];
  const filteredItems = items.filter((item) => {
    if (statusTab === "all") return true;
    if (statusTab === "passed")
      return item.status === "scored" || item.status === "merged";
    return item.status === statusTab;
  });

  const renderSignalStatusBadge = (item: RunSignalItem) => {
    if (item.status === "pending" && item.rescued_at) {
      return (
        <span className="px-2 py-0.5 rounded text-[13px] font-medium bg-emerald-50 text-emerald-800 border border-emerald-200">
          已捞回 · 待评估
        </span>
      );
    }
    switch (item.status) {
      case "scored":
        return (
          <span className="px-2 py-0.5 rounded text-[13px] font-medium bg-emerald-50 text-emerald-800 border border-emerald-200">
            已生成机会
          </span>
        );
      case "merged":
        return (
          <span className="px-2 py-0.5 rounded text-[13px] font-medium bg-blue-50 text-blue-800 border border-blue-200">
            归并已有机会
          </span>
        );
      case "rejected":
        return (
          <span className="px-2 py-0.5 rounded text-[13px] font-medium bg-amber-50 text-amber-800 border border-amber-200">
            初筛淘汰
          </span>
        );
      case "error":
        return (
          <span className="px-2 py-0.5 rounded text-[13px] font-medium bg-rose-50 text-rose-800 border border-rose-200">
            处理异常
          </span>
        );
      default:
        return (
          <span className="px-2 py-0.5 rounded text-[13px] font-medium bg-slate-100 text-slate-700 border border-slate-200">
            待处理
          </span>
        );
    }
  };

  return (
    <div className="p-4 bg-[#FAFBFC] border-t border-slate-200 space-y-4">
      {/* 1. 分数据源表现 */}
      {sourceEntries.length > 0 && (
        <div className="space-y-2">
          <div className="text-[13px] font-semibold text-slate-700">
            分数据源执行情况
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2">
            {sourceEntries.map(([name, m]) => {
              const isCooldown = m.skipped_reason === "cooldown";
              const hasErr = Boolean(m.error);
              return (
                <div
                  key={name}
                  className={`px-3 py-2 rounded-lg border text-[13px] ${
                    hasErr
                      ? "bg-rose-50 border-rose-200"
                      : isCooldown
                      ? "bg-slate-50 border-slate-200 text-slate-500"
                      : "bg-white border-slate-200"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono text-[13px] text-slate-800 truncate">
                      {name}
                    </span>
                    {isCooldown ? (
                      <span className="text-[13px] px-1.5 py-0.5 rounded bg-slate-100 text-slate-500">
                        冷却跳过
                        {typeof m.cooldown_remaining_hours === "number"
                          ? ` (${m.cooldown_remaining_hours}h)`
                          : ""}
                      </span>
                    ) : hasErr ? (
                      <span className="text-[13px] px-1.5 py-0.5 rounded bg-rose-100 text-rose-800">
                        报错
                      </span>
                    ) : (
                      <span className="font-mono text-[13px] text-slate-500">
                        抓 {m.collected ?? 0} → 增{" "}
                        <span className="text-emerald-700 font-semibold">
                          {m.inserted ?? 0}
                        </span>
                      </span>
                    )}
                  </div>
                  {typeof m.triage_total === "number" && m.triage_total > 0 && (
                    <div className="text-[13px] text-slate-500 mt-1">
                      初筛 {m.triage_passed ?? 0}/{m.triage_total} 通过（
                      {m.pass_rate ?? 0}%）
                    </div>
                  )}
                  {hasErr && (
                    <div className="text-[13px] text-rose-700 mt-1 truncate">
                      {m.error}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* 2. 本次信号处理明细 */}
      <div className="space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[13px] font-semibold text-slate-700">
              本轮原始信号明细
            </span>
            {data?.fallback_by_time && (
              <span className="text-[13px] text-slate-500">
                （历史记录按运行时间窗关联）
              </span>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {[
              { id: "all", label: `全部 (${data?.counts.total ?? 0})` },
              {
                id: "rejected",
                label: `淘汰 (${data?.counts.rejected ?? 0})`,
              },
              {
                id: "passed",
                label: `通过/入库 (${
                  (data?.counts.scored ?? 0) + (data?.counts.merged ?? 0)
                })`,
              },
              {
                id: "pending",
                label: `待重评 (${data?.counts.pending ?? 0})`,
              },
            ].map((tab) => (
              <button
                key={tab.id}
                type="button"
                onClick={() => setStatusTab(tab.id)}
                className={`px-2.5 py-1 rounded-lg text-[13px] border transition-colors ${
                  statusTab === tab.id
                    ? "bg-blue-50 border-blue-200 text-blue-800 font-medium"
                    : "bg-white border-slate-200 text-slate-600 hover:text-slate-900"
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>
        </div>

        {rescuedCountInSession > 0 && onTriggerPendingOnly && (
          <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 rounded-lg bg-emerald-50 border border-emerald-200 text-[13px]">
            <span className="text-emerald-900">
              已捞回 {rescuedCountInSession} 条信号为待评估（同时已写入初筛正样本学习）。
            </span>
            <button
              type="button"
              onClick={onTriggerPendingOnly}
              disabled={triggeringPending}
              className="inline-flex items-center gap-1.5 px-3 py-1 rounded-lg bg-emerald-700 hover:bg-emerald-800 disabled:opacity-50 text-white font-semibold text-[13px]"
            >
              <Play className="w-3 h-3 fill-current" />
              <span>立即重评待处理信号（跳过采集）</span>
            </button>
          </div>
        )}

        {loading ? (
          <div className="py-6 text-center text-[13px] text-slate-500 flex items-center justify-center gap-2">
            <Loader2 className="w-3.5 h-3.5 animate-spin" />
            <span>正在加载信号列表...</span>
          </div>
        ) : error ? (
          <div className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-[13px] text-rose-800 flex items-center gap-2">
            <AlertCircle className="w-4 h-4 shrink-0" />
            <span>{error}</span>
          </div>
        ) : filteredItems.length === 0 ? (
          <div className="py-5 text-center text-[13px] text-slate-500 rounded-lg bg-white border border-slate-200">
            本筛选条件下暂无信号记录（可能所有采集到的 URL 均在历史运行中入库过）。
          </div>
        ) : (
          <div className="space-y-2 max-h-[420px] overflow-y-auto pr-1">
            {filteredItems.map((item) => (
              <div
                key={item.id}
                className="p-3 rounded-xl bg-white border border-slate-200 space-y-2"
              >
                <div className="flex flex-col sm:flex-row sm:items-start justify-between gap-2">
                  <div className="space-y-1 min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      {renderSignalStatusBadge(item)}
                      <span className="px-1.5 py-0.5 rounded bg-slate-100 border border-slate-200 font-mono text-[13px] text-slate-600">
                        {item.source_name}
                      </span>
                      {item.triage_signal_type && (
                        <span className="text-[13px] text-slate-500">
                          {item.triage_signal_type}
                        </span>
                      )}
                    </div>
                    <a
                      href={item.url}
                      target="_blank"
                      rel="noreferrer"
                      className="text-[13px] font-medium text-slate-900 hover:text-blue-700 inline-flex items-center gap-1 break-all"
                    >
                      <span>{item.title}</span>
                      <ExternalLink className="w-3 h-3 shrink-0 opacity-60" />
                    </a>
                  </div>

                  <div className="flex items-center gap-2 shrink-0">
                    {item.linked_opportunity_id && (
                      <Link
                        href={`/opportunities/${item.linked_opportunity_id}`}
                        className="px-2.5 py-1 rounded-lg bg-blue-50 hover:bg-blue-100 border border-blue-200 text-[13px] text-blue-800 font-medium"
                      >
                        查看机会卡片
                      </Link>
                    )}
                    {(item.status === "rejected" || item.status === "error") &&
                      editingRescueId !== item.id && (
                        <button
                          type="button"
                          onClick={() => {
                            setEditingRescueId(item.id);
                            setRescueNote("");
                          }}
                          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-amber-50 hover:bg-amber-100 border border-amber-200 text-[13px] text-amber-800 transition-colors"
                        >
                          <RotateCcw className="w-3 h-3" />
                          <span>误杀，重新评估</span>
                        </button>
                      )}
                  </div>
                </div>

                {item.triage_reject_reason && item.status === "rejected" && (
                  <div className="text-[13px] text-amber-900 bg-amber-50 border border-amber-200 rounded-lg px-2.5 py-1.5">
                    淘汰理由：{item.triage_reject_reason}
                  </div>
                )}

                {item.triage_core_evidence &&
                  (item.status === "scored" ||
                    item.status === "merged" ||
                    Boolean(item.rescued_at)) && (
                    <div className="text-[13px] text-emerald-900 bg-emerald-50 border border-emerald-200 rounded-lg px-2.5 py-1.5">
                      {item.rescued_at ? "捞回说明：" : "核心证据："}
                      {item.triage_core_evidence}
                    </div>
                  )}

                {editingRescueId === item.id && (
                  <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2 pt-1">
                    <input
                      type="text"
                      value={rescueNote}
                      onChange={(e) => setRescueNote(e.target.value)}
                      placeholder="可选：说明为什么值得评估（例如：真实 B2B 痛点，帮助 AI 学习）"
                      className="flex-1 px-2.5 py-1.5 rounded-lg bg-white border border-slate-300 text-[13px] text-slate-900 focus:outline-none focus:border-blue-600"
                    />
                    <div className="flex items-center gap-1.5">
                      <button
                        type="button"
                        onClick={() => handleConfirmRescue(item.id)}
                        disabled={rescuingId === item.id}
                        className="px-3 py-1.5 rounded-lg bg-emerald-700 hover:bg-emerald-800 disabled:opacity-50 text-white text-[13px] font-semibold"
                      >
                        {rescuingId === item.id ? "提交中..." : "确认捞回"}
                      </button>
                      <button
                        type="button"
                        onClick={() => setEditingRescueId(null)}
                        className="px-2.5 py-1.5 rounded-lg bg-slate-100 hover:bg-slate-200 text-[13px] text-slate-700"
                      >
                        取消
                      </button>
                    </div>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
