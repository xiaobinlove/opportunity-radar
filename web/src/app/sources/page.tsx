"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  Ban,
  BrainCircuit,
  Check,
  ExternalLink,
  Layers,
  Loader2,
  Plus,
  RefreshCw,
  Save,
  SearchCheck,
  Settings2,
  ShieldAlert,
  Sparkles,
  Star,
  Trash2,
  Wand2,
  X,
} from "lucide-react";
import { useToast } from "@/components/AppShell";
import { EnrichmentSettingsPanel } from "@/components/EnrichmentSettingsPanel";
import { FounderProfilePanel } from "@/components/FounderProfilePanel";
import { LlmSettingsPanel } from "@/components/LlmSettingsPanel";
import { SchedulerSettingsPanel } from "@/components/SchedulerSettingsPanel";
import { StickyPageHeader } from "@/components/StickyPageHeader";
import {
  addBlacklistRule,
  deleteBlacklistRule,
  distillPreferenceProfile,
  fetchBlacklist,
  fetchEnrichmentConfig,
  fetchFounderProfile,
  fetchLlmConfig,
  fetchNegativeSamples,
  fetchPreferences,
  fetchRejectedAuditSample,
  fetchScheduler,
  fetchSourceProposals,
  fetchSources,
  fetchSupplySignals,
  formatRelativeTime,
  generateSourceProposals,
  resolveSourceProposal,
  savePreferenceProfile,
  submitSignalAudit,
  toggleSource,
  updateSourceConfig,
} from "@/lib/api";
import type {
  AuditStats,
  BlacklistRule,
  EnrichmentConfigStatus,
  FounderProfileResponse,
  LlmConfigStatus,
  NegativeSample,
  PreferenceProfile,
  RejectedAuditItem,
  SchedulerStatus,
  SourceHealth,
  SourceProposal,
  SupplySignalItem,
} from "@/lib/types";

export default function SourcesAndCalibrationPage() {
  const { pushToast } = useToast();
  const [sources, setSources] = useState<SourceHealth[]>([]);
  const [blacklist, setBlacklist] = useState<BlacklistRule[]>([]);
  const [negSamples, setNegSamples] = useState<NegativeSample[]>([]);
  const [starredSamples, setStarredSamples] = useState<NegativeSample[]>([]);
  const [dismissedSamples, setDismissedSamples] = useState<NegativeSample[]>([]);
  const [sampleTab, setSampleTab] = useState<"dismissed" | "starred">("dismissed");

  const [prefProfile, setPrefProfile] = useState<PreferenceProfile | null>(null);
  const [prefSummaryDraft, setPrefSummaryDraft] = useState("");
  const [distillingPref, setDistillingPref] = useState(false);
  const [savingPref, setSavingPref] = useState(false);

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [newKeyword, setNewKeyword] = useState("");
  const [newReason, setNewReason] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const [editingSource, setEditingSource] = useState<string | null>(null);
  const [configDraftText, setConfigDraftText] = useState("");
  const [savingConfig, setSavingConfig] = useState(false);
  const [schedulerStatus, setSchedulerStatus] = useState<SchedulerStatus | null>(null);
  const [llmConfig, setLlmConfig] = useState<LlmConfigStatus | null>(null);
  const [enrichmentConfig, setEnrichmentConfig] = useState<EnrichmentConfigStatus | null>(null);
  const [founderProfile, setFounderProfile] = useState<FounderProfileResponse | null>(null);
  const [supplySignals, setSupplySignals] = useState<SupplySignalItem[]>([]);
  const [proposals, setProposals] = useState<SourceProposal[]>([]);
  const [generatingProposals, setGeneratingProposals] = useState(false);
  const [auditItems, setAuditItems] = useState<RejectedAuditItem[]>([]);
  const [auditStats, setAuditStats] = useState<AuditStats | null>(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [
        srcRes,
        blRes,
        negRes,
        prefRes,
        schedRes,
        llmRes,
        enrichRes,
        founderRes,
        supplyRes,
        propRes,
        auditRes,
      ] = await Promise.all([
        fetchSources(),
        fetchBlacklist(false),
        fetchNegativeSamples(),
        fetchPreferences().catch(() => null),
        fetchScheduler().catch(() => null),
        fetchLlmConfig().catch(() => null),
        fetchEnrichmentConfig().catch(() => null),
        fetchFounderProfile().catch(() => null),
        fetchSupplySignals(18).catch(() => null),
        fetchSourceProposals("pending").catch(() => null),
        fetchRejectedAuditSample(8).catch(() => null),
      ]);
      setSources(srcRes.items);
      setBlacklist(blRes.items);
      setNegSamples(negRes.items);
      if (schedRes) {
        setSchedulerStatus(schedRes);
      }
      if (llmRes) {
        setLlmConfig(llmRes);
      }
      if (enrichRes) {
        setEnrichmentConfig(enrichRes);
      }
      if (founderRes) {
        setFounderProfile(founderRes);
      }
      if (supplyRes) {
        setSupplySignals(supplyRes.items || []);
      }
      if (propRes) {
        setProposals(propRes.items || []);
      }
      if (auditRes) {
        setAuditItems(auditRes.items || []);
        setAuditStats(auditRes.stats || null);
      }
      if (prefRes) {
        setPrefProfile(prefRes.profile);
        setPrefSummaryDraft(prefRes.profile?.summary_md || "");
        setStarredSamples(prefRes.starred_samples || []);
        setDismissedSamples(prefRes.dismissed_samples || []);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载源健康与调优数据失败");
    } finally {
      setLoading(false);
    }
  }, []);

  const handleGenerateProposals = async () => {
    setGeneratingProposals(true);
    try {
      const res = await generateSourceProposals(true);
      setProposals((prev) => [...res.items, ...prev]);
      pushToast(`扩源 Agent 已生成 ${res.created_count} 条新提案`, "success");
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "生成扩源提案失败", "error");
    } finally {
      setGeneratingProposals(false);
    }
  };

  const handleResolveProposal = async (
    proposalId: string,
    action: "approve" | "reject"
  ) => {
    try {
      await resolveSourceProposal(proposalId, action);
      setProposals((prev) => prev.filter((p) => p.id !== proposalId));
      if (action === "approve") {
        pushToast("已采纳并自动写入目标数据源配置", "success");
        await loadAll();
      } else {
        pushToast("已忽略该扩源提案", "info");
      }
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "处理提案失败", "error");
    }
  };

  const handleAuditSignal = async (
    signalId: string,
    verdict: "true_negative" | "false_negative"
  ) => {
    try {
      const res = await submitSignalAudit(signalId, verdict);
      setAuditItems((prev) =>
        prev.map((item) =>
          item.id === signalId ? { ...item, audit_verdict: verdict } : item
        )
      );
      setAuditStats(res.stats);
      pushToast(
        verdict === "false_negative"
          ? "已标记为误杀并自动捞回待重评队列"
          : "已确认淘汰无误",
        "success"
      );
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "提交盲审失败", "error");
    }
  };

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

  const handleDistillPreference = async () => {
    setDistillingPref(true);
    try {
      const profile = await distillPreferenceProfile();
      setPrefProfile(profile);
      setPrefSummaryDraft(profile.summary_md || "");
      pushToast("✨ 已根据最新收藏/毙掉理由提炼并注入偏好画像", "success");
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "提炼偏好画像失败", "error");
    } finally {
      setDistillingPref(false);
    }
  };

  const handleSavePreference = async () => {
    if (!prefSummaryDraft.trim()) {
      pushToast("偏好画像正文不能为空", "error");
      return;
    }
    setSavingPref(true);
    try {
      const updated = await savePreferenceProfile({
        summary_md: prefSummaryDraft.trim(),
        preferred_patterns: prefProfile?.preferred_patterns || [],
        rejected_patterns: prefProfile?.rejected_patterns || [],
        suggested_blacklist: prefProfile?.suggested_blacklist || [],
      });
      setPrefProfile(updated);
      pushToast("偏好画像已更新，下次初筛与评分将立即遵循新规则", "success");
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "保存偏好画像失败", "error");
    } finally {
      setSavingPref(false);
    }
  };

  const handleQuickAddBlacklist = async (keyword: string) => {
    try {
      await addBlacklistRule(keyword, "来自 AI 偏好画像自动建议");
      pushToast(`已将「${keyword}」加入黑名单`, "success");
      const blRes = await fetchBlacklist(false);
      setBlacklist(blRes.items);
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "加入黑名单失败", "error");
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
      <StickyPageHeader
        title="数据源健康与调优台"
        subtitle="监控各源初筛通过率（低于 3% 自动标红预警），实时维护黑名单与高分负样本反例池"
        actions={
          <button
            type="button"
            onClick={loadAll}
            disabled={loading}
            className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg bg-white hover:bg-slate-50 border border-slate-200 text-[13px] text-slate-700 transition-colors"
            title="刷新"
          >
            <RefreshCw className={`w-4 h-4 ${loading ? "animate-spin" : ""}`} />
            <span>刷新</span>
          </button>
        }
      />

      {error && (
        <div className="p-4 rounded-xl bg-rose-50 border border-rose-200 text-rose-800 text-sm">
          {error}
        </div>
      )}

      {/* 0. Auto Trigger & Schedule Settings */}
      <SchedulerSettingsPanel
        initialStatus={schedulerStatus}
        onSaved={(updated) => setSchedulerStatus(updated)}
      />

      {/* 0.5 AI Model & Proxy Switcher */}
      <LlmSettingsPanel
        initialConfig={llmConfig}
        onSaved={(updated) => setLlmConfig(updated)}
      />

      {/* 0.6 DataForSEO & Pre-score Enrichment Switch */}
      <EnrichmentSettingsPanel
        initialConfig={enrichmentConfig}
        onSaved={(updated) => setEnrichmentConfig(updated)}
      />

      {/* 1. Sources Health Matrix */}
      <section className="rounded-2xl bg-white border border-slate-200 p-5 space-y-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
        <div className="flex items-center justify-between">
          <h2 className="text-base font-semibold text-slate-900">数据源健康矩阵</h2>
          <span className="text-[13px] text-slate-500">基于近 14 次运行台账聚合</span>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left text-[13px]">
            <thead>
              <tr className="border-b border-slate-200 bg-[#FAFBFC] text-slate-600">
                <th className="py-3 px-2 font-medium">数据源名称</th>
                <th className="py-3 px-2 font-medium">平台 / Tier</th>
                <th className="py-3 px-2 font-medium">7日抓取 / 新增</th>
                <th className="py-3 px-2 font-medium">初筛通过率</th>
                <th className="py-3 px-2 font-medium">收藏率 / 误报率</th>
                <th className="py-3 px-2 font-medium">最近运行</th>
                <th className="py-3 px-2 font-medium text-right">操作与开关</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-200/80">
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
                    <tr className="hover:bg-slate-50">
                      <td className="py-3.5 pr-4 pl-2">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-mono font-semibold text-slate-900">
                            {src.source_name}
                          </span>
                          <span
                            className={`text-[12px] px-1.5 py-0.5 rounded border ${
                              src.source_role === "supply"
                                ? "bg-amber-50 text-amber-800 border-amber-200"
                                : src.source_role === "validation"
                                ? "bg-indigo-50 text-indigo-800 border-indigo-200"
                                : "bg-emerald-50 text-emerald-800 border-emerald-200"
                            }`}
                          >
                            {src.source_role === "supply"
                              ? "供给侧 · 参考库"
                              : src.source_role === "validation"
                              ? "验证侧"
                              : "需求侧"}
                          </span>
                          {src.health && (
                            <span
                              className={`text-[12px] px-1.5 py-0.5 rounded border ${
                                src.health.health_status === "broken"
                                  ? "bg-rose-50 text-rose-800 border-rose-200"
                                  : src.health.health_status === "warning"
                                  ? "bg-amber-50 text-amber-800 border-amber-200"
                                  : "bg-slate-100 text-slate-600 border-slate-200"
                              }`}
                              title={src.health.health_note}
                            >
                              {src.health.health_status === "broken"
                                ? "🚨 采集异常"
                                : src.health.health_status === "warning"
                                ? "⚠️ 波动"
                                : "● 正常"}
                            </span>
                          )}
                        </div>
                        {src.last_error && (
                          <div className="text-[12px] text-rose-700 mt-0.5 max-w-xs truncate">
                            {src.last_error}
                          </div>
                        )}
                      </td>
                      <td className="py-3.5 pr-4 text-slate-700">
                        <div>{src.source_platform}</div>
                        <div className="text-[12px] text-slate-500">{src.collector_type}</div>
                      </td>
                      <td className="py-3.5 pr-4 font-mono tabular-nums text-slate-800">
                        {m.collected_7d} /{" "}
                        <span className="text-blue-700 font-semibold">{m.inserted_7d}</span>
                      </td>
                      <td className="py-3.5 pr-4 min-w-[160px]">
                        <div className="flex items-center gap-2">
                          <div className="flex-1 h-1.5 rounded-full bg-slate-200 overflow-hidden">
                            <div
                              className={`h-full rounded-full ${
                                lowQuality
                                  ? "bg-rose-600"
                                  : "bg-gradient-to-r from-blue-600 to-emerald-600"
                              }`}
                              style={{
                                width: `${Math.min(100, Math.max(4, m.avg_pass_rate))}%`,
                              }}
                            />
                          </div>
                          <span
                            className={`font-mono tabular-nums ${
                              lowQuality ? "text-rose-700 font-semibold" : "text-slate-700"
                            }`}
                          >
                            {m.avg_pass_rate}%
                          </span>
                        </div>
                        <div className="text-[12px] text-slate-500 mt-0.5">
                          {m.triage_passed_7d} / {m.triage_total_7d} 条通过
                          {lowQuality && (
                            <span className="ml-1.5 text-rose-700 inline-flex items-center gap-0.5">
                              <AlertTriangle className="w-3 h-3" /> 低信噪比预警
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="py-3.5 pr-4 text-slate-600">
                        {src.quality && src.quality.total_opps > 0 ? (
                          <div className="space-y-0.5">
                            <div className="font-mono text-[13px] text-slate-800">
                              <span className="text-emerald-700 font-medium">
                                {src.quality.star_rate}%
                              </span>
                              {" / "}
                              <span
                                className={
                                  src.quality.false_positive_rate >= 50
                                    ? "text-rose-700 font-medium"
                                    : "text-slate-500"
                                }
                              >
                                {src.quality.false_positive_rate}%
                              </span>
                            </div>
                            <div className="text-[12px] text-slate-500">
                              ⭐{src.quality.starred_count} / 👎{src.quality.dismissed_count}（共 {src.quality.total_opps}）
                            </div>
                            {src.roi && (
                              <div className="text-[12px] flex flex-wrap items-center gap-1 pt-0.5">
                                <span className="font-mono text-blue-700">
                                  ROI {src.roi.stars_per_dollar}★/$
                                </span>
                                <span
                                  className={`px-1 rounded ${
                                    src.roi.budget_recommendation === "boost"
                                      ? "bg-emerald-50 text-emerald-800"
                                      : src.roi.budget_recommendation === "trim"
                                      ? "bg-rose-50 text-rose-800"
                                      : "bg-slate-100 text-slate-600"
                                  }`}
                                >
                                  {src.roi.budget_recommendation === "boost"
                                    ? "Bandit 提权"
                                    : src.roi.budget_recommendation === "trim"
                                    ? "建议收窄"
                                    : "维持"}
                                </span>
                              </div>
                            )}
                          </div>
                        ) : (
                          <span className="text-slate-400 text-[12px]">暂无评价</span>
                        )}
                      </td>
                      <td className="py-3.5 pr-4 text-slate-600 whitespace-nowrap">
                        <div>{formatRelativeTime(src.last_run_at)}</div>
                        {(activeInterval !== null || adaptive?.total_targets) && (
                          <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[12px]">
                            {activeInterval !== null && (
                              <span
                                className={`px-1.5 py-0.5 rounded border ${
                                  emptyRuns > 0
                                    ? "bg-amber-50 border-amber-200 text-amber-800"
                                    : "bg-slate-100 border-slate-200 text-slate-700"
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
                                <span className="px-1.5 py-0.5 rounded bg-blue-50 border border-blue-200 text-blue-800 font-mono">
                                  游标 {adaptive.rotation_cursor}/{adaptive.total_targets}
                                </span>
                              )}
                          </div>
                        )}
                      </td>
                      <td className="py-3.5 pr-2 text-right whitespace-nowrap">
                        <div className="inline-flex items-center gap-2">
                          <button
                            type="button"
                            onClick={() => openConfigEditor(src)}
                            className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-[13px] border transition-colors ${
                              isEditing
                                ? "bg-blue-50 text-blue-800 border-blue-300"
                                : "bg-white text-slate-700 border-slate-200 hover:border-slate-300"
                            }`}
                          >
                            <Settings2 className="w-3 h-3" />
                            <span>参数</span>
                          </button>
                          <button
                            onClick={() => handleToggleSource(src)}
                            className={`px-3 py-1 rounded-full text-[13px] font-medium border transition-colors ${
                              src.enabled
                                ? "bg-emerald-50 text-emerald-800 border-emerald-200 hover:bg-emerald-100"
                                : "bg-slate-100 text-slate-600 border-slate-200 hover:text-slate-900"
                            }`}
                          >
                            {src.enabled ? "已启用" : "已停用"}
                          </button>
                        </div>
                      </td>
                    </tr>
                    {isEditing && (
                      <tr className="bg-[#F8FAFC]">
                        <td colSpan={7} className="p-4">
                          <div className="space-y-2.5">
                            <div className="flex flex-wrap items-center justify-between gap-2 text-[13px] text-slate-600">
                              <span>
                                编辑 <code className="text-blue-700 font-semibold">{src.source_name}</code> 运行参数（常用字段：<code>min_interval_hours</code> 冷却小时数、<code>rotation_batch_size</code> 每批轮换数量、<code>subreddits</code> / <code>appSlugs</code>）
                              </span>
                              <div className="flex items-center gap-2">
                                <button
                                  type="button"
                                  onClick={() => setEditingSource(null)}
                                  className="px-2.5 py-1 rounded-lg bg-white border border-slate-200 text-slate-700 hover:bg-slate-100"
                                >
                                  取消
                                </button>
                                <button
                                  type="button"
                                  disabled={savingConfig}
                                  onClick={() => handleSaveSourceConfig(src.source_name)}
                                  className="inline-flex items-center gap-1 px-3 py-1 rounded-lg bg-blue-700 hover:bg-blue-800 text-white font-semibold"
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
                              className="w-full p-3 rounded-xl bg-white border border-slate-200 font-mono text-[13px] text-slate-900 focus:outline-none focus:border-blue-600"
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

      {/* 1.2 Founder Profile (Hard Constraints + Dual-Axis Fit) */}
      <FounderProfilePanel
        initialData={founderProfile}
        onSaved={(updated) => setFounderProfile(updated)}
      />

      {/* 1.5 AI Preference Profile (Taste Memory) */}
      <section className="rounded-2xl bg-white border border-emerald-200 p-5 space-y-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="space-y-1">
            <div className="flex items-center gap-2">
              <BrainCircuit className="w-4 h-4 text-emerald-700" />
              <h2 className="text-base font-semibold text-slate-900">
                AI 选品偏好画像（自进化记忆）
              </h2>
              <span className="text-[13px] px-2 py-0.5 rounded bg-emerald-50 text-emerald-800 border border-emerald-200">
                自动注入阶段 1 初筛 + 阶段 2 打分
              </span>
            </div>
            <p className="text-[13px] text-slate-600">
              系统会结合你标注过理由的 ⭐ 收藏与 👎 毙掉样本自动提炼偏好规则（支持随时手动微调），并在每次打分前通过向量检索匹配最相似的历史正反例。
            </p>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={distillingPref}
              onClick={handleDistillPreference}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-blue-50 hover:bg-blue-100 border border-blue-200 disabled:opacity-60 text-blue-800 font-semibold text-[13px]"
            >
              {distillingPref ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <Sparkles className="w-3.5 h-3.5" />
              )}
              <span>{distillingPref ? "提炼中..." : "一键从反馈提炼"}</span>
            </button>
            <button
              type="button"
              disabled={savingPref}
              onClick={handleSavePreference}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-blue-700 hover:bg-blue-800 disabled:opacity-60 text-white font-semibold text-[13px]"
            >
              <Save className="w-3.5 h-3.5" />
              <span>{savingPref ? "保存中..." : "保存画像"}</span>
            </button>
          </div>
        </div>

        <textarea
          rows={4}
          value={prefSummaryDraft}
          onChange={(e) => setPrefSummaryDraft(e.target.value)}
          placeholder="点击右上角「一键从反馈提炼」，或直接在此输入你的个人选品原则（例如：偏好 Shopify/Chrome 轻插件、直接省钱防损痛点；排斥重资产企业部署与纯人工外包）"
          className="w-full p-3 rounded-xl bg-[#F8FAFC] border border-slate-200 text-[13px] text-slate-900 leading-relaxed focus:outline-none focus:border-blue-600"
        />

        {prefProfile && (
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-[13px]">
            <div className="p-3 rounded-xl bg-[#F8FAFC] border border-slate-200 space-y-1.5">
              <div className="font-semibold text-emerald-700">✅ 偏好特征模式</div>
              {prefProfile.preferred_patterns?.length ? (
                <ul className="space-y-1 text-slate-700">
                  {prefProfile.preferred_patterns.map((p, i) => (
                    <li key={i}>• {p}</li>
                  ))}
                </ul>
              ) : (
                <div className="text-slate-500">暂无记录</div>
              )}
            </div>
            <div className="p-3 rounded-xl bg-[#F8FAFC] border border-slate-200 space-y-1.5">
              <div className="font-semibold text-rose-700">⛔ 排斥特征模式</div>
              {prefProfile.rejected_patterns?.length ? (
                <ul className="space-y-1 text-slate-700">
                  {prefProfile.rejected_patterns.map((p, i) => (
                    <li key={i}>• {p}</li>
                  ))}
                </ul>
              ) : (
                <div className="text-slate-500">暂无记录</div>
              )}
            </div>
            <div className="p-3 rounded-xl bg-[#F8FAFC] border border-slate-200 space-y-2">
              <div className="font-semibold text-amber-800">🚫 建议补充屏蔽词</div>
              {prefProfile.suggested_blacklist?.length ? (
                <div className="flex flex-wrap gap-1.5">
                  {prefProfile.suggested_blacklist.map((kw) => (
                    <button
                      key={kw}
                      type="button"
                      onClick={() => handleQuickAddBlacklist(kw)}
                      className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-amber-50 hover:bg-amber-100 border border-amber-200 text-[13px] text-amber-900"
                      title="点击一键加入动态黑名单"
                    >
                      <Plus className="w-3 h-3" />
                      <span>{kw}</span>
                    </button>
                  ))}
                </div>
              ) : (
                <div className="text-slate-500">暂无新屏蔽词建议</div>
              )}
            </div>
          </div>
        )}
      </section>

      {/* 1.8 Supply Side Reference Stream */}
      <section className="rounded-2xl bg-white border border-amber-200 p-5 space-y-3 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Layers className="w-4 h-4 text-amber-700" />
            <h2 className="text-base font-semibold text-slate-900">
              供给侧新品参考流（Supply Signals）
            </h2>
            <span className="text-[13px] px-2 py-0.5 rounded bg-amber-50 text-amber-800 border border-amber-200">
              隔离 AI 漏斗 · 零评分成本
            </span>
          </div>
          <span className="text-[13px] text-slate-500">
            来自 Product Hunt 等供给侧渠道，仅作竞品/风向参考
          </span>
        </div>
        {supplySignals.length === 0 ? (
          <div className="py-8 text-center text-[13px] text-slate-500 border border-dashed border-slate-200 rounded-xl">
            暂无供给侧参考记录（下次运行采集含 <code className="text-slate-700">role: supply</code> 的源后将自动沉淀于此）
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-2.5 max-h-80 overflow-y-auto pr-1">
            {supplySignals.map((sig) => (
              <a
                key={sig.id}
                href={sig.url}
                target="_blank"
                rel="noreferrer"
                className="p-3 rounded-xl bg-[#F8FAFC] hover:bg-slate-100 border border-slate-200 hover:border-amber-300 transition-colors space-y-1.5"
              >
                <div className="flex items-center justify-between gap-2 text-[13px] text-slate-500">
                  <span className="px-1.5 py-0.5 rounded bg-white border border-slate-200 text-amber-800 font-mono">
                    {sig.source_platform}
                  </span>
                  <span className="inline-flex items-center gap-1 tabular-nums">
                    {formatRelativeTime(sig.fetched_at)}
                    <ExternalLink className="w-3 h-3" />
                  </span>
                </div>
                <div className="text-[13px] font-semibold text-slate-900 line-clamp-1">
                  {sig.title}
                </div>
                <div className="text-[13px] text-slate-600 line-clamp-2">
                  {sig.raw_content}
                </div>
              </a>
            ))}
          </div>
        )}
      </section>

      {/* 2. Blacklist & Negative Samples */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
        {/* Blacklist Management */}
        <section className="lg:col-span-6 rounded-2xl bg-white border border-slate-200 p-5 space-y-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
          <div className="flex items-center gap-2">
            <Ban className="w-4 h-4 text-rose-700" />
            <h2 className="text-base font-semibold text-slate-900">
              动态黑名单（{blacklist.length} 条生效）
            </h2>
          </div>

          <form onSubmit={handleAddBlacklist} className="flex flex-col sm:flex-row gap-2">
            <input
              type="text"
              value={newKeyword}
              onChange={(e) => setNewKeyword(e.target.value)}
              placeholder="新增屏蔽主题（如：纯人工代做）"
              className="flex-1 px-3 py-2 rounded-lg bg-[#F8FAFC] border border-slate-200 text-[13px] text-slate-900 placeholder:text-slate-400 focus:outline-none focus:border-blue-600"
            />
            <input
              type="text"
              value={newReason}
              onChange={(e) => setNewReason(e.target.value)}
              placeholder="原因备注（可选）"
              className="sm:w-40 px-3 py-2 rounded-lg bg-[#F8FAFC] border border-slate-200 text-[13px] text-slate-900 placeholder:text-slate-400 focus:outline-none focus:border-blue-600"
            />
            <button
              type="submit"
              disabled={submitting || !newKeyword.trim()}
              className="inline-flex items-center justify-center gap-1 px-3.5 py-2 rounded-lg bg-blue-700 hover:bg-blue-800 disabled:opacity-50 text-white font-semibold text-[13px]"
            >
              <Plus className="w-3.5 h-3.5" /> 添加
            </button>
          </form>

          <div className="space-y-2 max-h-96 overflow-y-auto pr-1">
            {blacklist.map((rule) => (
              <div
                key={rule.keyword}
                className="flex items-center justify-between gap-3 p-3 rounded-xl bg-[#F8FAFC] border border-slate-200"
              >
                <div className="min-w-0">
                  <div className="text-[13px] font-semibold text-slate-900 truncate">
                    {rule.keyword}
                  </div>
                  {rule.reason && (
                    <div className="text-[13px] text-slate-500 mt-0.5 truncate">
                      {rule.reason}
                    </div>
                  )}
                </div>
                <button
                  onClick={() => handleDeleteBlacklist(rule.keyword)}
                  className="p-1.5 rounded-lg text-slate-400 hover:text-rose-700 hover:bg-rose-50 transition-colors shrink-0"
                  title="停用该屏蔽词"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>
            ))}
          </div>
        </section>

        {/* Feedback Samples Calibration Pool */}
        <section className="lg:col-span-6 rounded-2xl bg-white border border-slate-200 p-5 space-y-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <ShieldAlert className="w-4 h-4 text-amber-700" />
              <h2 className="text-base font-semibold text-slate-900">
                正反样本校准池
              </h2>
            </div>
            <div className="flex items-center gap-1 bg-[#F1F4F8] p-1 rounded-lg border border-slate-200 text-[13px]">
              <button
                type="button"
                onClick={() => setSampleTab("dismissed")}
                className={`px-2.5 py-1 rounded-md transition-colors ${
                  sampleTab === "dismissed"
                    ? "bg-rose-50 text-rose-800 border border-rose-200 font-medium"
                    : "text-slate-600 hover:text-slate-900"
                }`}
              >
                👎 毙掉反例 ({dismissedSamples.length || negSamples.length})
              </button>
              <button
                type="button"
                onClick={() => setSampleTab("starred")}
                className={`px-2.5 py-1 rounded-md inline-flex items-center gap-1 transition-colors ${
                  sampleTab === "starred"
                    ? "bg-emerald-50 text-emerald-800 border border-emerald-200 font-medium"
                    : "text-slate-600 hover:text-slate-900"
                }`}
              >
                <Star className="w-3 h-3" /> 收藏正例 ({starredSamples.length})
              </button>
            </div>
          </div>

          <p className="text-[13px] text-slate-600 leading-relaxed">
            系统会优先通过向量相似度检索出与新机会最接近的 Top 2 正例与 Top 2 反例（连同理由标签与备注）动态注入阶段 2 打分。
          </p>

          {(() => {
            const activeList =
              sampleTab === "starred"
                ? starredSamples
                : dismissedSamples.length > 0
                ? dismissedSamples
                : negSamples;
            if (activeList.length === 0) {
              return (
                <div className="py-10 text-center text-[13px] text-slate-500 border border-dashed border-slate-200 rounded-xl">
                  {sampleTab === "starred"
                    ? "暂无收藏正例（点击 ⭐ 收藏并选填理由后会自动出现在这里）"
                    : "当前暂无毙掉反例（当你毙掉卡片并选填理由后会自动出现在这里）"}
                </div>
              );
            }
            return (
              <div className="space-y-2.5 max-h-96 overflow-y-auto pr-1">
                {activeList.map((ns) => (
                  <Link
                    key={ns.id}
                    href={`/opportunities/${ns.id}`}
                    className="block p-3 rounded-xl bg-[#F8FAFC] hover:bg-slate-100 border border-slate-200 transition-colors space-y-1.5"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[13px] font-semibold text-slate-900 truncate">
                        {ns.title}
                      </span>
                      <span
                        className={`text-[13px] font-mono px-2 py-0.5 rounded border shrink-0 tabular-nums ${
                          sampleTab === "starred"
                            ? "bg-emerald-50 text-emerald-800 border-emerald-200"
                            : "bg-rose-50 text-rose-800 border-rose-200"
                        }`}
                      >
                        {ns.total_score}分 · {sampleTab === "starred" ? "已收藏" : "已毙掉"}
                      </span>
                    </div>
                    <div className="text-[13px] text-slate-600 line-clamp-2">
                      {ns.pain_point_summary}
                    </div>
                    {ns.feedback_tags && ns.feedback_tags.length > 0 && (
                      <div className="flex flex-wrap gap-1 pt-0.5">
                        {ns.feedback_tags.map((tag) => (
                          <span
                            key={tag}
                            className="px-1.5 py-0.5 rounded bg-amber-50 border border-amber-200 text-[12px] text-amber-800"
                          >
                            {tag}
                          </span>
                        ))}
                      </div>
                    )}
                    {ns.user_notes && (
                      <div className="text-[13px] text-amber-800">
                        备注：{ns.user_notes}
                      </div>
                    )}
                  </Link>
                ))}
              </div>
            );
          })()}
        </section>
      </div>

      {/* 3. Source Expander Proposals & Rejected Signal Blind Audit (v1.8) */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
        {/* Source Expander Agent Proposals */}
        <section className="lg:col-span-6 rounded-2xl bg-white border border-blue-200 p-5 space-y-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Wand2 className="w-4 h-4 text-blue-700" />
              <h2 className="text-base font-semibold text-slate-900">
                扩源 Agent 提案箱（{proposals.length} 条待审）
              </h2>
            </div>
            <button
              type="button"
              disabled={generatingProposals}
              onClick={handleGenerateProposals}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-blue-700 hover:bg-blue-800 disabled:opacity-60 text-white font-semibold text-[13px]"
            >
              {generatingProposals ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <Sparkles className="w-3.5 h-3.5" />
              )}
              <span>{generatingProposals ? "分析生成中..." : "生成扩源提案"}</span>
            </button>
          </div>
          <p className="text-[13px] text-slate-600">
            结合你近期 ⭐ 收藏与加速主题，外加 WordPress 官方低分高装机插件动态扫描，自动推荐新板块、新关键词与目标插件；点击「采纳」自动写入数据源配置。
          </p>
          {proposals.length === 0 ? (
            <div className="py-8 text-center text-[13px] text-slate-500 border border-dashed border-slate-200 rounded-xl">
              当前没有待审批的扩源提案，点击右上角「生成扩源提案」即可触发一次扫描。
            </div>
          ) : (
            <div className="space-y-2.5 max-h-80 overflow-y-auto pr-1">
              {proposals.map((prop) => (
                <div
                  key={prop.id}
                  className="p-3 rounded-xl bg-[#F8FAFC] border border-slate-200 flex items-start justify-between gap-3"
                >
                  <div className="space-y-1 min-w-0">
                    <div className="flex flex-wrap items-center gap-1.5 text-[13px]">
                      <span className="px-1.5 py-0.5 rounded bg-white border border-slate-200 text-blue-700 font-mono">
                        {prop.target_source_name}
                      </span>
                      <span className="px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-800 border border-indigo-200">
                        {prop.proposal_type}
                      </span>
                      <span className="font-semibold text-emerald-700 font-mono">
                        {prop.proposed_value}
                      </span>
                    </div>
                    <div className="text-[13px] text-slate-600">
                      {prop.rationale}
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5 shrink-0">
                    <button
                      type="button"
                      onClick={() => handleResolveProposal(prop.id, "approve")}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-emerald-50 hover:bg-emerald-100 text-emerald-800 border border-emerald-200 text-[13px]"
                      title="采纳并合并写入数据源配置"
                    >
                      <Check className="w-3.5 h-3.5" /> 采纳
                    </button>
                    <button
                      type="button"
                      onClick={() => handleResolveProposal(prop.id, "reject")}
                      className="p-1.5 rounded-lg bg-white border border-slate-200 hover:bg-rose-50 text-slate-500 hover:text-rose-700"
                      title="忽略"
                    >
                      <X className="w-3.5 h-3.5" />
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>

        {/* Rejected Signals Blind Audit */}
        <section
          id="audit"
          className="lg:col-span-6 rounded-2xl bg-white border border-amber-200 p-5 space-y-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)]"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <SearchCheck className="w-4 h-4 text-amber-700" />
              <h2 className="text-base font-semibold text-slate-900">
                淘汰信号盲审抽检（召回评估）
              </h2>
            </div>
            {auditStats && (
              <span className="text-[13px] px-2.5 py-1 rounded-lg bg-amber-50 text-amber-800 border border-amber-200 tabular-nums">
                漏报率 {auditStats.false_negative_rate}%（已审 {auditStats.audited_total} 条 · 误杀 {auditStats.false_negative_count}）
              </span>
            )}
          </div>
          <p className="text-[13px] text-slate-600">
            随机抽检近期被阶段 1 初筛淘汰的信号。若发现有价值商机被误杀，点「误杀捞回」会自动送回重评并刷新系统漏报率指标。
          </p>
          {auditItems.length === 0 ? (
            <div className="py-8 text-center text-[13px] text-slate-500 border border-dashed border-slate-200 rounded-xl">
              近期暂无待盲审的淘汰信号。
            </div>
          ) : (
            <div className="space-y-2.5 max-h-80 overflow-y-auto pr-1">
              {auditItems.map((item) => (
                <div
                  key={item.id}
                  className="p-3 rounded-xl bg-[#F8FAFC] border border-slate-200 space-y-2"
                >
                  <div className="flex items-center justify-between gap-2 text-[13px]">
                    <div className="flex items-center gap-1.5">
                      <span className="px-1.5 py-0.5 rounded bg-white border border-slate-200 text-slate-700 font-mono">
                        {item.source_platform}
                      </span>
                      {item.triage_reject_reason && (
                        <span className="text-rose-700">
                          拒因：{item.triage_reject_reason}
                        </span>
                      )}
                    </div>
                    <a
                      href={item.url}
                      target="_blank"
                      rel="noreferrer"
                      className="text-blue-700 hover:underline inline-flex items-center gap-0.5"
                    >
                      原文 <ExternalLink className="w-3 h-3" />
                    </a>
                  </div>
                  <div className="text-[13px] font-semibold text-slate-900 line-clamp-1">
                    {item.title}
                  </div>
                  <div className="text-[13px] text-slate-600 line-clamp-2">
                    {item.content_preview}
                  </div>
                  <div className="flex items-center justify-end gap-2 pt-1">
                    <button
                      type="button"
                      onClick={() => handleAuditSignal(item.id, "true_negative")}
                      className={`px-2.5 py-1 rounded-lg text-[13px] border ${
                        item.audit_verdict === "true_negative"
                          ? "bg-slate-800 text-white border-slate-800"
                          : "bg-white text-slate-700 border-slate-200 hover:bg-slate-100"
                      }`}
                    >
                      确认淘汰
                    </button>
                    <button
                      type="button"
                      onClick={() => handleAuditSignal(item.id, "false_negative")}
                      className={`px-2.5 py-1 rounded-lg text-[13px] border ${
                        item.audit_verdict === "false_negative"
                          ? "bg-amber-600 text-white border-amber-700"
                          : "bg-amber-50 text-amber-800 border-amber-200 hover:bg-amber-100"
                      }`}
                    >
                      误杀捞回
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
