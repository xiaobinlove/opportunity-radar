"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  Ban,
  CheckCircle2,
  Plus,
  RefreshCw,
  Save,
  Settings2,
  ShieldAlert,
  Trash2,
} from "lucide-react";
import { useToast } from "@/components/AppShell";
import {
  addBlacklistRule,
  deleteBlacklistRule,
  fetchBlacklist,
  fetchNegativeSamples,
  fetchSources,
  formatRelativeTime,
  toggleSource,
  updateSourceConfig,
} from "@/lib/api";
import type { BlacklistRule, NegativeSample, SourceHealth } from "@/lib/types";

export default function SourcesAndCalibrationPage() {
  const { pushToast } = useToast();
  const [sources, setSources] = useState<SourceHealth[]>([]);
  const [blacklist, setBlacklist] = useState<BlacklistRule[]>([]);
  const [negSamples, setNegSamples] = useState<NegativeSample[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [newKeyword, setNewKeyword] = useState("");
  const [newReason, setNewReason] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const [editingSource, setEditingSource] = useState<string | null>(null);
  const [configDraftText, setConfigDraftText] = useState("");
  const [savingConfig, setSavingConfig] = useState(false);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [srcRes, blRes, negRes] = await Promise.all([
        fetchSources(),
        fetchBlacklist(false),
        fetchNegativeSamples(),
      ]);
      setSources(srcRes.items);
      setBlacklist(blRes.items);
      setNegSamples(negRes.items);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载源健康与调优数据失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  const handleToggleSource = async (src: SourceHealth) => {
    try {
      const updated = await toggleSource(src.source_name, !src.enabled);
      setSources((prev) =>
        prev.map((s) =>
          s.source_name === src.source_name ? { ...s, enabled: updated.enabled } : s
        )
      );
      pushToast(
        `${src.source_name} 已${updated.enabled ? "启用" : "停用"}`,
        "success"
      );
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "切换状态失败", "error");
    }
  };

  const openConfigEditor = (src: SourceHealth) => {
    if (editingSource === src.source_name) {
      setEditingSource(null);
      return;
    }
    setEditingSource(src.source_name);
    setConfigDraftText(JSON.stringify(src.config_json || {}, null, 2));
  };

  const handleSaveSourceConfig = async (sourceName: string) => {
    let parsed: unknown;
    try {
      parsed = JSON.parse(configDraftText);
    } catch {
      pushToast("JSON 格式有误，请检查逗号与引号", "error");
      return;
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      pushToast("数据源参数必须是合法的 JSON 对象", "error");
      return;
    }
    setSavingConfig(true);
    try {
      const updated = await updateSourceConfig(sourceName, {
        config_json: parsed as Record<string, unknown>,
      });
      setSources((prev) =>
        prev.map((s) =>
          s.source_name === sourceName
            ? { ...s, config_json: updated.config_json }
            : s
        )
      );
      setEditingSource(null);
      pushToast(`${sourceName} 参数已保存，下次采集立即生效`, "success");
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "保存参数失败", "error");
    } finally {
      setSavingConfig(false);
    }
  };

  const handleAddBlacklist = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newKeyword.trim()) return;
    setSubmitting(true);
    try {
      await addBlacklistRule(newKeyword.trim(), newReason.trim() || undefined);
      setNewKeyword("");
      setNewReason("");
      pushToast("屏蔽词已生效，将在下次阶段 1 初筛自动拦截", "success");
      const blRes = await fetchBlacklist(false);
      setBlacklist(blRes.items);
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "添加屏蔽词失败", "error");
    } finally {
      setSubmitting(false);
    }
  };

  const handleDeleteBlacklist = async (kw: string) => {
    try {
      await deleteBlacklistRule(kw);
      setBlacklist((prev) => prev.filter((item) => item.keyword !== kw));
      pushToast(`已停用屏蔽词：${kw}`, "info");
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "删除失败", "error");
    }
  };

  return (
    <div className="space-y-8">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-white">
            数据源健康与调优台
          </h1>
          <p className="text-sm text-slate-400 mt-1">
            监控各源初筛通过率（低于 3% 自动标红预警），实时维护黑名单与高分负样本反例池
          </p>
        </div>
        <button
          onClick={loadAll}
          disabled={loading}
          className="p-2 rounded-lg bg-[#0F1623] hover:bg-slate-800 border border-slate-800 text-slate-300"
          title="刷新"
        >
          <RefreshCw className={`w-4 h-4 ${loading ? "animate-spin" : ""}`} />
        </button>
      </div>

      {error && (
        <div className="p-4 rounded-xl bg-rose-500/10 border border-rose-500/30 text-rose-200 text-sm">
          {error}
        </div>
      )}

      {/* 1. Sources Health Matrix */}
      <section className="rounded-2xl bg-[#0F1623] border border-slate-800/80 p-5 space-y-4">
        <div className="flex items-center justify-between">
          <h2 className="text-base font-semibold text-white">数据源健康矩阵</h2>
          <span className="text-xs text-slate-400">基于近 14 次运行台账聚合</span>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="border-b border-slate-800 text-slate-400">
                <th className="pb-3 font-medium">数据源名称</th>
                <th className="pb-3 font-medium">平台 / Tier</th>
                <th className="pb-3 font-medium">7日抓取 / 新增</th>
                <th className="pb-3 font-medium">初筛通过率</th>
                <th className="pb-3 font-medium">最近运行</th>
                <th className="pb-3 font-medium text-right">操作与开关</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/60">
              {sources.map((src) => {
                const m = src.metrics;
                const lowQuality = m.triage_total_7d >= 10 && m.avg_pass_rate < 3.0;
                const isEditing = editingSource === src.source_name;
                const cfgObj = (src.config_json || {}) as Record<string, unknown>;
                const adaptive = (cfgObj._adaptive || null) as {
                  current_interval_hours?: number;
                  consecutive_empty_runs?: number;
                  rotation_cursor?: number;
                  total_targets?: number;
                  next_eligible_at?: string;
                } | null;
                const staticInterval =
                  typeof cfgObj.min_interval_hours === "number"
                    ? cfgObj.min_interval_hours
                    : null;
                const activeInterval =
                  adaptive?.current_interval_hours ?? staticInterval;
                const emptyRuns = adaptive?.consecutive_empty_runs || 0;
                return (
                  <React.Fragment key={src.source_name}>
                    <tr className="hover:bg-slate-800/25">
                      <td className="py-3.5 pr-4">
                        <div className="font-mono font-semibold text-slate-100">
                          {src.source_name}
                        </div>
                        {src.last_error && (
                          <div className="text-[11px] text-rose-400 mt-0.5 max-w-xs truncate">
                            {src.last_error}
                          </div>
                        )}
                      </td>
                      <td className="py-3.5 pr-4 text-slate-300">
                        <div>{src.source_platform}</div>
                        <div className="text-[11px] text-slate-500">{src.collector_type}</div>
                      </td>
                      <td className="py-3.5 pr-4 font-mono tabular-nums text-slate-200">
                        {m.collected_7d} /{" "}
                        <span className="text-cyan-300">{m.inserted_7d}</span>
                      </td>
                      <td className="py-3.5 pr-4 min-w-[160px]">
                        <div className="flex items-center gap-2">
                          <div className="flex-1 h-1.5 rounded-full bg-slate-800 overflow-hidden">
                            <div
                              className={`h-full rounded-full ${
                                lowQuality
                                  ? "bg-rose-500"
                                  : "bg-gradient-to-r from-cyan-500 to-emerald-400"
                              }`}
                              style={{
                                width: `${Math.min(100, Math.max(4, m.avg_pass_rate))}%`,
                              }}
                            />
                          </div>
                          <span
                            className={`font-mono tabular-nums ${
                              lowQuality ? "text-rose-400 font-semibold" : "text-slate-300"
                            }`}
                          >
                            {m.avg_pass_rate}%
                          </span>
                        </div>
                        <div className="text-[11px] text-slate-500 mt-0.5">
                          {m.triage_passed_7d} / {m.triage_total_7d} 条通过
                          {lowQuality && (
                            <span className="ml-1.5 text-rose-400 inline-flex items-center gap-0.5">
                              <AlertTriangle className="w-3 h-3" /> 低信噪比预警
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="py-3.5 pr-4 text-slate-400 whitespace-nowrap">
                        <div>{formatRelativeTime(src.last_run_at)}</div>
                        {(activeInterval !== null || adaptive?.total_targets) && (
                          <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[10px]">
                            {activeInterval !== null && (
                              <span
                                className={`px-1.5 py-0.5 rounded border ${
                                  emptyRuns > 0
                                    ? "bg-amber-500/10 border-amber-500/30 text-amber-300"
                                    : "bg-slate-800/80 border-slate-700 text-slate-300"
                                }`}
                                title={
                                  adaptive?.next_eligible_at
                                    ? `下次可抓取: ${adaptive.next_eligible_at}`
                                    : undefined
                                }
                              >
                                {emptyRuns > 0
                                  ? `空跑×${emptyRuns} → 退避 ${activeInterval}h`
                                  : `冷却 ${activeInterval}h`}
                              </span>
                            )}
                            {typeof adaptive?.rotation_cursor === "number" &&
                              typeof adaptive?.total_targets === "number" &&
                              adaptive.total_targets > 0 && (
                                <span className="px-1.5 py-0.5 rounded bg-cyan-500/10 border border-cyan-500/30 text-cyan-300 font-mono">
                                  游标 {adaptive.rotation_cursor}/{adaptive.total_targets}
                                </span>
                              )}
                          </div>
                        )}
                      </td>
                      <td className="py-3.5 text-right whitespace-nowrap">
                        <div className="inline-flex items-center gap-2">
                          <button
                            type="button"
                            onClick={() => openConfigEditor(src)}
                            className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-xs border transition-colors ${
                              isEditing
                                ? "bg-cyan-500/20 text-cyan-200 border-cyan-500/40"
                                : "bg-slate-900 text-slate-300 border-slate-700 hover:border-slate-500"
                            }`}
                          >
                            <Settings2 className="w-3 h-3" />
                            <span>参数</span>
                          </button>
                          <button
                            onClick={() => handleToggleSource(src)}
                            className={`px-3 py-1 rounded-full text-xs font-medium border transition-colors ${
                              src.enabled
                                ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/40 hover:bg-emerald-500/25"
                                : "bg-slate-800 text-slate-400 border-slate-700 hover:text-slate-200"
                            }`}
                          >
                            {src.enabled ? "已启用" : "已停用"}
                          </button>
                        </div>
                      </td>
                    </tr>
                    {isEditing && (
                      <tr className="bg-[#090D16]/80">
                        <td colSpan={6} className="p-4">
                          <div className="space-y-2.5">
                            <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
                              <span>
                                编辑 <code className="text-emerald-300">{src.source_name}</code> 运行参数（常用字段：<code>min_interval_hours</code> 冷却小时数、<code>rotation_batch_size</code> 每批轮换数量、<code>subreddits</code> / <code>appSlugs</code>）
                              </span>
                              <div className="flex items-center gap-2">
                                <button
                                  type="button"
                                  onClick={() => setEditingSource(null)}
                                  className="px-2.5 py-1 rounded-lg bg-slate-800 text-slate-300 hover:bg-slate-700"
                                >
                                  取消
                                </button>
                                <button
                                  type="button"
                                  disabled={savingConfig}
                                  onClick={() => handleSaveSourceConfig(src.source_name)}
                                  className="inline-flex items-center gap-1 px-3 py-1 rounded-lg bg-emerald-500 hover:bg-emerald-400 text-slate-950 font-semibold"
                                >
                                  <Save className="w-3 h-3" />
                                  <span>{savingConfig ? "保存中..." : "保存参数"}</span>
                                </button>
                              </div>
                            </div>
                            <textarea
                              rows={8}
                              value={configDraftText}
                              onChange={(e) => setConfigDraftText(e.target.value)}
                              className="w-full p-3 rounded-xl bg-[#070B12] border border-slate-700/80 font-mono text-xs text-slate-200 focus:outline-none focus:border-emerald-500"
                            />
                          </div>
                        </td>
                      </tr>
                    )}
                  </React.Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>

      {/* 2. Blacklist & Negative Samples */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
        {/* Blacklist Management */}
        <section className="lg:col-span-6 rounded-2xl bg-[#0F1623] border border-slate-800/80 p-5 space-y-4">
          <div className="flex items-center gap-2">
            <Ban className="w-4 h-4 text-rose-400" />
            <h2 className="text-base font-semibold text-white">
              动态黑名单（{blacklist.length} 条生效）
            </h2>
          </div>

          <form onSubmit={handleAddBlacklist} className="flex flex-col sm:flex-row gap-2">
            <input
              type="text"
              value={newKeyword}
              onChange={(e) => setNewKeyword(e.target.value)}
              placeholder="新增屏蔽主题（如：纯人工代做）"
              className="flex-1 px-3 py-2 rounded-lg bg-[#090D16] border border-slate-800 text-xs text-slate-100 placeholder:text-slate-500 focus:outline-none focus:border-emerald-500/50"
            />
            <input
              type="text"
              value={newReason}
              onChange={(e) => setNewReason(e.target.value)}
              placeholder="原因备注（可选）"
              className="sm:w-40 px-3 py-2 rounded-lg bg-[#090D16] border border-slate-800 text-xs text-slate-100 placeholder:text-slate-500 focus:outline-none focus:border-emerald-500/50"
            />
            <button
              type="submit"
              disabled={submitting || !newKeyword.trim()}
              className="inline-flex items-center justify-center gap-1 px-3.5 py-2 rounded-lg bg-emerald-500 hover:bg-emerald-400 disabled:opacity-50 text-slate-950 font-semibold text-xs"
            >
              <Plus className="w-3.5 h-3.5" /> 添加
            </button>
          </form>

          <div className="space-y-2 max-h-96 overflow-y-auto pr-1">
            {blacklist.map((rule) => (
              <div
                key={rule.keyword}
                className="flex items-center justify-between gap-3 p-3 rounded-xl bg-[#090D16] border border-slate-800"
              >
                <div className="min-w-0">
                  <div className="text-xs font-semibold text-slate-100 truncate">
                    {rule.keyword}
                  </div>
                  {rule.reason && (
                    <div className="text-[11px] text-slate-400 mt-0.5 truncate">
                      {rule.reason}
                    </div>
                  )}
                </div>
                <button
                  onClick={() => handleDeleteBlacklist(rule.keyword)}
                  className="p-1.5 rounded-lg text-slate-500 hover:text-rose-400 hover:bg-rose-500/10 transition-colors shrink-0"
                  title="停用该屏蔽词"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>
            ))}
          </div>
        </section>

        {/* Negative Samples Pool */}
        <section className="lg:col-span-6 rounded-2xl bg-[#0F1623] border border-slate-800/80 p-5 space-y-4">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <ShieldAlert className="w-4 h-4 text-amber-400" />
              <h2 className="text-base font-semibold text-white">
                高分负样本反例池（{negSamples.length} 条）
              </h2>
            </div>
            <span className="inline-flex items-center gap-1 text-[11px] text-emerald-400">
              <CheckCircle2 className="w-3.5 h-3.5" /> 自动注入阶段 2 Prompt
            </span>
          </div>

          <p className="text-xs text-slate-400 leading-relaxed">
            凡是系统打出 ≥75 分但被你在 Telegram 或工作台点击「👎 毙掉」的机会，都会自动进入此池，压制大模型对同类伪需求的盲目高分。
          </p>

          {negSamples.length === 0 ? (
            <div className="py-10 text-center text-xs text-slate-500 border border-dashed border-slate-800 rounded-xl">
              当前暂无高分负样本（当你毙掉高分误判卡片后会自动出现在这里）
            </div>
          ) : (
            <div className="space-y-2.5">
              {negSamples.map((ns) => (
                <Link
                  key={ns.id}
                  href={`/opportunities/${ns.id}`}
                  className="block p-3 rounded-xl bg-[#090D16] hover:bg-slate-900 border border-slate-800 transition-colors space-y-1"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-semibold text-slate-100 truncate">
                      {ns.title}
                    </span>
                    <span className="text-[11px] font-mono px-2 py-0.5 rounded bg-rose-500/15 text-rose-300 border border-rose-500/30 shrink-0">
                      {ns.total_score}分 · 已毙掉
                    </span>
                  </div>
                  <div className="text-[11px] text-slate-400 line-clamp-2">
                    {ns.pain_point_summary}
                  </div>
                  {ns.user_notes && (
                    <div className="text-[11px] text-amber-300">
                      备注：{ns.user_notes}
                    </div>
                  )}
                </Link>
              ))}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
