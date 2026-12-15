"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import {
  ArrowLeft,
  ExternalLink,
  Globe,
  Layers,
  Loader2,
  Lock,
  Save,
  Search,
  Star,
  ThumbsDown,
} from "lucide-react";
import { useToast } from "@/components/AppShell";
import { DeepDiveReportPanel } from "@/components/DeepDiveReportPanel";
import { FeedbackReasonModal } from "@/components/FeedbackReasonModal";
import {
  EvidenceTierBadge,
  FeedbackBadge,
  FreeCeilingBadge,
  isResonance,
  OpportunityKindBadge,
  PersonalFitBadge,
  QuadrantBadge,
  ResonanceBadge,
  ScoreBadge,
  TrackBadge,
  WORKFLOW_STAGE_LABELS,
} from "@/components/ScoreBadge";
import { ScoreRadarChart } from "@/components/ScoreRadarChart";
import { StickyPageHeader } from "@/components/StickyPageHeader";
import {
  ApiError,
  fetchOpportunityDetail,
  fetchOpportunityReports,
  formatRelativeTime,
  patchOpportunity,
  triggerDeepDive,
} from "@/lib/api";
import { readListReturnContext } from "@/lib/navigation";
import type {
  OpportunityDetail,
  OpportunityReport,
  UserFeedback,
  ValidationOutcome,
  WorkflowStage,
} from "@/lib/types";

const STAGE_ORDER: WorkflowStage[] = [
  "inbox",
  "researching",
  "validating",
  "launched",
  "archived",
];

const VALIDATION_OUTCOME_OPTIONS: Array<{
  value: ValidationOutcome;
  label: string;
}> = [
  { value: "none", label: "尚未验证" },
  { value: "landing_page", label: "🧪 已发落地页 (2x)" },
  { value: "interview_positive", label: "💬 访谈正向 (3x)" },
  { value: "paid_intent", label: "💰 已有付费意向 (4x)" },
  { value: "first_revenue", label: "🚀 已获首单收款 (5x)" },
];

export default function OpportunityDetailPage() {
  const params = useParams<{ id: string }>();
  const oppId = params?.id;
  const { pushToast } = useToast();

  const [opp, setOpp] = useState<OpportunityDetail | null>(null);
  const [reports, setReports] = useState<OpportunityReport[]>([]);
  const [notes, setNotes] = useState("");
  const [loading, setLoading] = useState(true);
  const [savingNotes, setSavingNotes] = useState(false);
  const [triggeringDive, setTriggeringDive] = useState(false);
  const [reasonModalMode, setReasonModalMode] = useState<"starred" | "dismissed" | null>(
    null
  );
  const [error, setError] = useState<string | null>(null);
  const [backNav, setBackNav] = useState<{ href: string; label: string }>({
    href: "/opportunities",
    label: "返回机会探索器",
  });

  useEffect(() => {
    const ctx = readListReturnContext(["/opportunities", "/themes", "/"]);
    if (ctx) {
      setBackNav({ href: ctx.returnUrl, label: ctx.returnLabel });
    }
  }, []);

  const loadDetail = useCallback(async () => {
    if (!oppId) return;
    setLoading(true);
    setError(null);
    try {
      const [detail, reportsRes] = await Promise.all([
        fetchOpportunityDetail(oppId),
        fetchOpportunityReports(oppId),
      ]);
      setOpp(detail);
      setReports(reportsRes.items);
      setNotes(detail.user_notes || "");
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载机会详情失败");
    } finally {
      setLoading(false);
    }
  }, [oppId]);

  useEffect(() => {
    loadDetail();
  }, [loadDetail]);

  useEffect(() => {
    if (!oppId || !opp) return;
    if (opp.deep_dive_status !== "queued" && opp.deep_dive_status !== "running") {
      return;
    }
    const timer = setInterval(async () => {
      try {
        const res = await fetchOpportunityReports(oppId);
        setOpp((prev) =>
          prev ? { ...prev, deep_dive_status: res.deep_dive_status } : null
        );
        if (res.deep_dive_status === "done") {
          setReports(res.items);
          pushToast("📄 Deep Dive 深度研报已生成！", "success");
        } else if (res.deep_dive_status === "failed") {
          pushToast("Deep Dive 深挖失败，请检查后端日志或重试", "error");
        }
      } catch {
        // ignore transient poll error
      }
    }, 4000);
    return () => clearInterval(timer);
  }, [oppId, opp?.deep_dive_status, pushToast]);

  const handleTriggerDeepDive = async () => {
    if (!opp) return;
    setTriggeringDive(true);
    try {
      await triggerDeepDive(opp.id);
      setOpp((prev) =>
        prev ? { ...prev, deep_dive_status: "queued" } : null
      );
      pushToast("🔍 已启动 Deep Dive 联网深挖，正在扫描竞品与生成方案...", "success");
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        pushToast("该机会正在深挖中，请稍候", "info");
      } else {
        pushToast(err instanceof Error ? err.message : "启动深挖失败", "error");
      }
    } finally {
      setTriggeringDive(false);
    }
  };

  const handlePatch = async (payload: {
    user_feedback?: UserFeedback;
    workflow_stage?: WorkflowStage;
    user_notes?: string;
    is_public?: boolean;
    feedback_tags?: string[];
    validation_outcome?: ValidationOutcome;
  }) => {
    if (!opp) return;
    try {
      const updated = await patchOpportunity(opp.id, payload);
      setOpp((prev) => (prev ? { ...prev, ...updated } : null));
      if (payload.user_notes !== undefined) {
        setNotes(payload.user_notes);
      }
      if (payload.user_feedback === "starred")
        pushToast("⭐ 已收藏，AI 将据此强化同类机会识别", "success");
      else if (payload.user_feedback === "dismissed")
        pushToast("👎 已毙掉，已纳入动态负样本校准", "success");
      else if (payload.validation_outcome)
        pushToast("已记录下游验证结果（偏好学习器将按行动深度加权）", "success");
      else if (payload.workflow_stage)
        pushToast(`工作流阶段已切换为：${WORKFLOW_STAGE_LABELS[payload.workflow_stage]}`, "success");
      else if (payload.is_public !== undefined)
        pushToast(payload.is_public ? "已标记为可对外公开案例" : "已设为仅内部私有", "info");
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "保存失败", "error");
    }
  };

  const handleSaveNotes = async () => {
    if (!opp) return;
    setSavingNotes(true);
    try {
      const updated = await patchOpportunity(opp.id, { user_notes: notes });
      setOpp((prev) => (prev ? { ...prev, ...updated } : null));
      pushToast("个人研判笔记已保存", "success");
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "保存笔记失败", "error");
    } finally {
      setSavingNotes(false);
    }
  };

  if (loading) {
    return <div className="py-20 text-center text-sm text-slate-500">加载机会详情中...</div>;
  }

  if (error || !opp) {
    return (
      <div className="space-y-4 pt-6">
        <Link
          href={backNav.href}
          className="inline-flex items-center gap-1.5 text-sm text-slate-600 hover:text-slate-900 transition-colors"
        >
          <ArrowLeft className="w-4 h-4" /> {backNav.label}
        </Link>
        <div className="p-6 rounded-2xl bg-rose-50 border border-rose-200 text-rose-800 text-sm">
          {error || "未找到该机会记录"}
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <StickyPageHeader
        backLink={{ href: backNav.href, label: backNav.label }}
        title={opp.title}
        subtitle={
          <div className="text-[13px] text-slate-500 flex flex-wrap gap-x-3 gap-y-1 tabular-nums">
            <span>首次发现：{formatRelativeTime(opp.first_seen_at)}</span>
            <span>最近活跃：{formatRelativeTime(opp.last_seen_at)}</span>
            <span>
              覆盖平台：{opp.source_platforms.join(", ")}（提及 {opp.mention_count} 次）
            </span>
          </div>
        }
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={handleTriggerDeepDive}
              disabled={
                triggeringDive ||
                opp.deep_dive_status === "queued" ||
                opp.deep_dive_status === "running"
              }
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-[13px] font-semibold bg-blue-700 hover:bg-blue-800 disabled:opacity-60 text-white transition-colors"
            >
              {triggeringDive ||
              opp.deep_dive_status === "queued" ||
              opp.deep_dive_status === "running" ? (
                <>
                  <Loader2 className="w-4 h-4 animate-spin" />
                  深挖中...
                </>
              ) : (
                <>
                  <Search className="w-4 h-4" />
                  {reports.length > 0 ? "重新深挖" : "一键深挖"}
                </>
              )}
            </button>
            <button
              type="button"
              onClick={() => setReasonModalMode("starred")}
              className={`inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-[13px] font-semibold border transition-colors ${
                opp.user_feedback === "starred"
                  ? "bg-emerald-50 text-emerald-800 border-emerald-300"
                  : "bg-white hover:bg-slate-50 text-slate-800 border-slate-200"
              }`}
            >
              <Star className="w-4 h-4" />
              {opp.user_feedback === "starred" ? "已收藏" : "收藏机会"}
            </button>
            <button
              type="button"
              onClick={() => setReasonModalMode("dismissed")}
              className={`inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-[13px] font-semibold border transition-colors ${
                opp.user_feedback === "dismissed"
                  ? "bg-rose-50 text-rose-800 border-rose-300"
                  : "bg-white hover:bg-slate-50 text-slate-700 border-slate-200"
              }`}
            >
              <ThumbsDown className="w-4 h-4" />
              {opp.user_feedback === "dismissed" ? "已毙掉" : "毙掉"}
            </button>
            <button
              type="button"
              onClick={() => handlePatch({ is_public: !opp.is_public })}
              className={`inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-[13px] font-medium border transition-colors ${
                opp.is_public
                  ? "bg-blue-50 text-blue-800 border-blue-200"
                  : "bg-white hover:bg-slate-50 text-slate-600 border-slate-200"
              }`}
            >
              {opp.is_public ? <Globe className="w-4 h-4" /> : <Lock className="w-4 h-4" />}
              {opp.is_public ? "公开情报：是" : "仅内部私有"}
            </button>
          </div>
        }
      />

      {/* Classification & Signals Bar */}
      <div className="flex flex-col gap-4">
        <div className="flex flex-wrap items-center gap-2">
          <ScoreBadge score={opp.total_score} size="lg" />
          <PersonalFitBadge score={opp.personal_fit_score} size="lg" />
          <OpportunityKindBadge kind={opp.opportunity_kind} />
          <TrackBadge track={opp.opportunity_track} />
          {opp.card_v2_json?.evidence_tier && (
            <EvidenceTierBadge tier={opp.card_v2_json.evidence_tier} />
          )}
          {opp.card_v2_json?.free_ceiling_verdict && (
            <FreeCeilingBadge verdict={opp.card_v2_json.free_ceiling_verdict} />
          )}
          <QuadrantBadge quadrant={opp.quadrant} />
          {opp.is_exploration && (
            <span className="px-2.5 py-1 rounded-lg text-[13px] font-medium bg-blue-50 text-blue-800 border border-blue-200">
              🧭 探索位
            </span>
          )}
          <span className="px-2.5 py-1 rounded-lg text-[13px] font-medium bg-slate-100 text-slate-800 border border-slate-200">
            {opp.category}
          </span>
          {isResonance(opp.mention_count, opp.source_platforms) && <ResonanceBadge />}
          <FeedbackBadge feedback={opp.user_feedback} />
          {(opp.feedback_tags || []).map((tag) => (
            <span
              key={tag}
              className="px-2.5 py-0.5 rounded-md text-[13px] bg-amber-50 text-amber-800 border border-amber-200"
            >
              {tag}
            </span>
          ))}
        </div>

        {/* Theme Link Bar (v1.6) */}
        {opp.theme && (
          <div className="rounded-xl bg-indigo-50 border border-indigo-200 px-4 py-3 flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-center gap-2 text-[13px]">
              <Layers className="w-4 h-4 text-indigo-700 shrink-0" />
              <span className="text-indigo-800 font-medium">所属需求主题：</span>
              <Link
                href={`/themes/${opp.theme.id}`}
                className="font-semibold text-slate-900 hover:text-indigo-700 underline underline-offset-2"
              >
                {opp.theme.title}
              </Link>
              <span className="px-2 py-0.5 rounded bg-white text-indigo-800 border border-indigo-200 text-[13px] tabular-nums">
                证据 {opp.theme.evidence_count} 条 · {opp.theme.source_platforms.length} 平台 · 主题分 {opp.theme.theme_score}
              </span>
            </div>
            <Link
              href={`/themes/${opp.theme.id}`}
              className="text-[13px] font-medium text-indigo-700 hover:text-indigo-900"
            >
              查看主题证据链 →
            </Link>
          </div>
        )}

        {/* Workflow Stepper & Action Validation Funnel */}
        <div className="rounded-xl bg-white border border-slate-200 p-3 flex flex-wrap items-center justify-between gap-3 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[13px] text-slate-500 mr-1">跟进阶段：</span>
            {STAGE_ORDER.map((stage) => {
              const active = opp.workflow_stage === stage;
              return (
                <button
                  key={stage}
                  onClick={() => handlePatch({ workflow_stage: stage })}
                  className={`px-3 py-1.5 rounded-lg text-[13px] font-medium border transition-colors ${
                    active
                      ? "bg-blue-700 text-white border-blue-700 font-semibold"
                      : "bg-[#F8FAFC] text-slate-600 border-slate-200 hover:text-slate-900 hover:border-slate-300"
                  }`}
                >
                  {WORKFLOW_STAGE_LABELS[stage]}
                </button>
              );
            })}
          </div>
          <div className="flex items-center gap-2">
            <span className="text-[13px] text-slate-500">行动结果：</span>
            <select
              value={opp.validation_outcome || "none"}
              onChange={(e) =>
                handlePatch({
                  validation_outcome: e.target.value as ValidationOutcome,
                })
              }
              className="px-2.5 py-1.5 rounded-lg bg-[#F8FAFC] border border-slate-200 text-[13px] text-emerald-800 font-medium"
            >
              {VALIDATION_OUTCOME_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>
        </div>

        {/* Deep Dive Report Panel */}
        <DeepDiveReportPanel
          reports={reports}
          deepDiveStatus={opp.deep_dive_status}
          onTrigger={handleTriggerDeepDive}
          triggering={triggeringDive}
        />
      </div>

      {/* Main Grid */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
        {/* Left: Business Breakdown */}
        <div className="lg:col-span-7 space-y-5">
          {opp.core_evidence && (
            <div className="rounded-2xl bg-emerald-50 border border-emerald-200 p-4">
              <div className="text-[13px] font-semibold text-emerald-800 mb-1.5">
                原文核心付费证据
              </div>
              <p className="text-sm text-emerald-950 leading-relaxed">
                “{opp.core_evidence}”
              </p>
            </div>
          )}

          {opp.card_v2_json ? (
            <div className="rounded-2xl bg-white border border-slate-200 p-5 space-y-5 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
              <div className="flex flex-wrap items-center justify-between gap-2 pb-3 border-b border-slate-200">
                <h2 className="text-sm font-semibold text-slate-900">
                  {opp.opportunity_kind && opp.opportunity_kind !== "tool_product"
                    ? "v2.4 赚钱思路拆解卡（30 秒看懂钱怎么赚）"
                    : "v2.4 实战选品决策卡（30 秒看懂可干否）"}
                </h2>
                <span className="px-2.5 py-0.5 rounded-md text-[13px] font-medium bg-emerald-50 text-emerald-800 border border-emerald-200">
                  {opp.opportunity_kind && opp.opportunity_kind !== "tool_product"
                    ? "💰 赚钱思路评估模式"
                    : opp.card_v2_json.cost_billing_tier === "medium_high_ai_credits"
                    ? "🪙 预充值 AI 点数包按次扣费"
                    : "⚡ 免费体验 + $5-$19 点数包/买断"}
                </span>
              </div>

              <div className="space-y-1.5">
                <div className="text-[13px] font-semibold text-emerald-700">
                  1. 一句话人话定位（不是 A，而是 B）
                </div>
                <p className="text-sm text-slate-900 leading-relaxed bg-emerald-50/70 border border-emerald-200 rounded-xl p-3">
                  {opp.card_v2_json.positioning_contrast}
                </p>
              </div>

              {opp.opportunity_kind &&
              opp.opportunity_kind !== "tool_product" &&
              opp.card_v2_json.money_play?.how_money_flows ? (
                <div className="space-y-2.5">
                  <div className="text-[13px] font-medium text-slate-600">
                    2. 赚钱闭环 5 要素
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 text-[13px]">
                    <div className="p-3 rounded-xl bg-emerald-50/60 border border-emerald-200 space-y-1">
                      <div className="text-emerald-800 font-semibold">钱怎么来</div>
                      <div className="text-slate-800 leading-relaxed">
                        {opp.card_v2_json.money_play.how_money_flows}
                      </div>
                    </div>
                    <div className="p-3 rounded-xl bg-blue-50/60 border border-blue-200 space-y-1">
                      <div className="text-blue-800 font-semibold">谁已经在赚（收入证据）</div>
                      <div className="text-slate-800 leading-relaxed">
                        {opp.card_v2_json.money_play.who_is_earning}
                      </div>
                    </div>
                    <div className="p-3 rounded-xl bg-[#F8FAFC] border border-slate-200 space-y-1">
                      <div className="text-slate-700 font-semibold">第一周动作</div>
                      <div className="text-slate-800 leading-relaxed">
                        {opp.card_v2_json.money_play.first_week_action}
                      </div>
                    </div>
                    <div className="p-3 rounded-xl bg-amber-50/60 border border-amber-200 space-y-1">
                      <div className="text-amber-900 font-semibold">收入天花板</div>
                      <div className="text-slate-800 leading-relaxed">
                        {opp.card_v2_json.money_play.revenue_ceiling}
                      </div>
                    </div>
                  </div>
                  {opp.card_v2_json.money_play.biggest_risk && (
                    <div className="p-3 rounded-xl bg-rose-50 border border-rose-200 text-[13px] text-rose-900 leading-relaxed">
                      <span className="font-semibold text-rose-800">最大风险：</span>
                      {opp.card_v2_json.money_play.biggest_risk}
                    </div>
                  )}
                </div>
              ) : (
                <div className="space-y-2">
                  <div className="text-[13px] font-medium text-slate-600">
                    2. 网页 3 步画面与收钱卡点
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5 text-[13px]">
                    <div className="p-3 rounded-xl bg-[#F8FAFC] border border-slate-200 space-y-1">
                      <div className="text-slate-600 font-semibold">输入 Input</div>
                      <div className="text-slate-800 leading-relaxed">
                        {opp.card_v2_json.workflow_steps.input}
                      </div>
                    </div>
                    <div className="p-3 rounded-xl bg-blue-50/60 border border-blue-200 space-y-1">
                      <div className="text-blue-800 font-semibold">免费甜头 Hook</div>
                      <div className="text-slate-800 leading-relaxed">
                        {opp.card_v2_json.workflow_steps.free_hook}
                      </div>
                    </div>
                    <div className="p-3 rounded-xl bg-emerald-50/60 border border-emerald-200 space-y-1">
                      <div className="text-emerald-800 font-semibold">收钱卡点 Trigger</div>
                      <div className="text-slate-800 leading-relaxed">
                        {opp.card_v2_json.workflow_steps.paid_trigger}
                      </div>
                    </div>
                  </div>
                </div>
              )}

              <div className="space-y-2.5">
                <div className="text-[13px] font-medium text-slate-600">
                  3. 商业证据等级、免费竞品天花板 &amp; 抢肉切口
                </div>
                <div className="p-3.5 rounded-xl bg-[#F8FAFC] border border-slate-200 space-y-2 text-[13px]">
                  <div className="flex flex-wrap items-center gap-2">
                    <EvidenceTierBadge tier={opp.card_v2_json.evidence_tier} />
                    <span className="text-slate-700">
                      {opp.card_v2_json.evidence_tier_note || "待补充证据说明"}
                    </span>
                  </div>
                  <div className="flex flex-wrap items-start gap-2 pt-1.5 border-t border-slate-200">
                    <FreeCeilingBadge verdict={opp.card_v2_json.free_ceiling_verdict} />
                    {opp.card_v2_json.ai_zero_click_risk &&
                      opp.card_v2_json.ai_zero_click_risk !== "low" && (
                        <span className="inline-flex items-center px-2 py-0.5 rounded-md text-xs font-medium border bg-rose-50 text-rose-800 border-rose-200">
                          {opp.card_v2_json.ai_zero_click_risk === "zero_click_or_adsense_only"
                            ? "🛑 零点击 / AdSense-only 封顶 ≤49"
                            : "⚠️ ChatGPT 80% 可替代 封顶 ≤58"}
                        </span>
                      )}
                    <span className="text-slate-800 leading-relaxed">
                      {opp.card_v2_json.cheapest_free_alternative || "待核查最便宜免费竞品"}
                    </span>
                  </div>
                  {opp.card_v2_json.founder_gate && (
                    <div className="pt-1.5 border-t border-slate-200 space-y-1.5">
                      <div className="text-slate-500">创始人硬门自检：</div>
                      <div className="flex flex-wrap gap-1.5 text-xs">
                        {[
                          {
                            ok: opp.card_v2_json.founder_gate.mvp_within_1_week,
                            label: "1周可上线",
                          },
                          {
                            ok: opp.card_v2_json.founder_gate.zero_cash_acquisition,
                            label: "零现金获客",
                          },
                          {
                            ok: opp.card_v2_json.founder_gate.lightweight_ops,
                            label: "轻运维无脏活",
                          },
                          {
                            ok: opp.card_v2_json.founder_gate.creem_friendly,
                            label: "Creem收款友好",
                          },
                        ].map((g) => (
                          <span
                            key={g.label}
                            className={`px-2 py-0.5 rounded border font-medium ${
                              g.ok
                                ? "bg-emerald-50 text-emerald-800 border-emerald-200"
                                : "bg-rose-50 text-rose-800 border-rose-200"
                            }`}
                          >
                            {g.ok ? "✅" : "❌"} {g.label}
                          </span>
                        ))}
                      </div>
                      {opp.card_v2_json.founder_gate.violated_rules &&
                        opp.card_v2_json.founder_gate.violated_rules.length > 0 && (
                          <div className="text-xs text-rose-700">
                            命中硬排斥：{opp.card_v2_json.founder_gate.violated_rules.join("；")}
                          </div>
                        )}
                    </div>
                  )}
                  {(opp.enrichment_json?.enrichment_status === "failed" ||
                    opp.card_v2_json.enrichment_status === "failed") && (
                    <div className="pt-1.5 border-t border-slate-200">
                      <div className="p-2.5 rounded-lg bg-rose-50 border border-rose-200 text-xs text-rose-800">
                        ⚠️ 外部事实核验异常失败（
                        {opp.enrichment_json?.enrichment_error || "网络或检索错误"}
                        ），已触发 fail-closed 保守封顶（冷启动 ≤18/35，总分 ≤69，不进入赚钱档）。
                      </div>
                    </div>
                  )}
                  {opp.enrichment_json?.search_volume?.provider === "dataforseo_error" && (
                    <div className="pt-1.5 border-t border-slate-200">
                      <div className="p-2.5 rounded-lg bg-amber-50 border border-amber-200 text-xs text-amber-900">
                        ⚠️ DataForSEO 真实搜索量核验降级（
                        {opp.enrichment_json.search_volume.error_reason === "insufficient_balance"
                          ? "账户余额不足"
                          : opp.enrichment_json.search_volume.error_reason || "接口异常"}
                        ），已触发 fail-closed 护栏将冷启动分封顶 ≤18/35。
                      </div>
                    </div>
                  )}
                  {opp.enrichment_json?.search_volume?.provider === "dataforseo" && (
                    <div className="pt-1.5 border-t border-slate-200 space-y-1.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-slate-500">DataForSEO 美国月搜索量：</span>
                        {opp.enrichment_json.search_volume.any_volume_found ? (
                          <span className="px-2 py-0.5 rounded bg-emerald-50 text-emerald-800 border border-emerald-200 text-xs font-medium">
                            峰值{" "}
                            {(
                              opp.enrichment_json.search_volume.max_monthly_volume || 0
                            ).toLocaleString()}
                            /月
                          </span>
                        ) : (
                          <span className="px-2 py-0.5 rounded bg-amber-50 text-amber-800 border border-amber-200 text-xs font-medium">
                            ⚠️ 核心词全无量（冷启动封顶 ≤18/35）
                          </span>
                        )}
                      </div>
                      {opp.enrichment_json.search_volume.items &&
                        opp.enrichment_json.search_volume.items.length > 0 && (
                          <div className="flex flex-wrap gap-1.5">
                            {opp.enrichment_json.search_volume.items.map((sv) => (
                              <span
                                key={sv.keyword}
                                className="px-2 py-0.5 rounded bg-white border border-slate-200 text-xs text-slate-700 font-mono"
                              >
                                {sv.keyword}:{" "}
                                {typeof sv.search_volume === "number"
                                  ? `${sv.search_volume.toLocaleString()}/mo`
                                  : "null"}
                                {typeof sv.cpc === "number" ? ` · $${sv.cpc.toFixed(2)}` : ""}
                              </span>
                            ))}
                          </div>
                        )}
                    </div>
                  )}
                  {opp.card_v2_json.practice_readiness &&
                    (opp.card_v2_json.practice_readiness.one_week_mvp ||
                      opp.card_v2_json.practice_readiness.paywall_design) && (
                      <div className="pt-1.5 border-t border-slate-200 space-y-1 text-xs text-slate-700">
                        <div className="text-slate-500 font-medium">🛠️ 练手三核查：</div>
                        {opp.card_v2_json.practice_readiness.one_week_mvp && (
                          <div>• 一周上线：{opp.card_v2_json.practice_readiness.one_week_mvp}</div>
                        )}
                        {opp.card_v2_json.practice_readiness.paywall_design && (
                          <div>• 付费墙：{opp.card_v2_json.practice_readiness.paywall_design}</div>
                        )}
                        {opp.card_v2_json.practice_readiness.zero_cash_channel && (
                          <div>• 零现金获客：{opp.card_v2_json.practice_readiness.zero_cash_channel}</div>
                        )}
                      </div>
                    )}
                  <div className="pt-1.5 border-t border-slate-200 text-slate-700">
                    <span className="text-slate-500">切口：</span>
                    {opp.card_v2_json.entry_angle_detail}
                  </div>
                  {opp.card_v2_json.benchmarks && opp.card_v2_json.benchmarks.length > 0 && (
                    <div className="pt-1.5 border-t border-slate-200 space-y-1">
                      <div className="text-slate-500">对标活样本：</div>
                      {opp.card_v2_json.benchmarks.map((bm, i) => (
                        <div key={`${bm.name}-${i}`} className="flex flex-wrap items-center justify-between gap-2 text-slate-800">
                          {bm.url && bm.url.startsWith("http") ? (
                            <a
                              href={bm.url}
                              target="_blank"
                              rel="noreferrer"
                              className="text-blue-700 hover:underline inline-flex items-center gap-1 font-medium"
                            >
                              {bm.name} <ExternalLink className="w-3 h-3" />
                            </a>
                          ) : (
                            <span>{bm.name}</span>
                          )}
                          <span className="text-slate-600">{bm.pricing_or_traction}</span>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </div>

              <div className="space-y-2">
                <div className="text-[13px] font-medium text-slate-600">
                  4. 首站英文冷启动直接开干包
                </div>
                <div className="p-3.5 rounded-xl bg-[#F8FAFC] border border-slate-200 space-y-2.5 text-[13px]">
                  {opp.card_v2_json.cold_start_pack.search_keywords?.length > 0 && (
                    <div className="space-y-1">
                      <div className="text-slate-500">英文长尾截流词：</div>
                      <div className="flex flex-wrap gap-1.5">
                        {opp.card_v2_json.cold_start_pack.search_keywords.map((kw) => (
                          <span
                            key={kw}
                            className="px-2 py-0.5 rounded bg-blue-50 border border-blue-200 font-mono text-blue-800"
                          >
                            {kw}
                          </span>
                        ))}
                      </div>
                    </div>
                  )}
                  {opp.card_v2_json.cold_start_pack.chrome_hook && (
                    <div className="text-slate-700">
                      <span className="text-slate-500">Chrome 钩子：</span>
                      {opp.card_v2_json.cold_start_pack.chrome_hook}
                    </div>
                  )}
                  <div className="text-slate-800 leading-relaxed">
                    <span className="text-slate-500">首周测款动作：</span>
                    {opp.card_v2_json.cold_start_pack.launch_play}
                  </div>
                  {opp.card_v2_json.second_stage_multilingual_note && (
                    <div className="text-[13px] text-slate-500 pt-1.5 border-t border-slate-200">
                      二阶段多语种放大备选（跑通英文首单后再做）：
                      {opp.card_v2_json.second_stage_multilingual_note}
                    </div>
                  )}
                </div>
              </div>

              <div className="space-y-1.5">
                <div className="text-[13px] font-semibold text-rose-700">
                  5. 单次算力账本与诚实泼冷水
                </div>
                <div className="p-3 rounded-xl bg-rose-50 border border-rose-200 text-[13px] text-rose-900 leading-relaxed space-y-1">
                  {opp.card_v2_json.unit_cost_estimate && (
                    <div>
                      <span className="text-rose-800 font-semibold">算力成本：</span>
                      {opp.card_v2_json.unit_cost_estimate}
                    </div>
                  )}
                  <div>{opp.card_v2_json.honest_red_flag}</div>
                </div>
              </div>

              {opp.tags && opp.tags.length > 0 && (
                <div className="pt-2 border-t border-slate-200 flex flex-wrap gap-2">
                  {opp.tags.map((tag) => (
                    <span
                      key={tag}
                      className="px-2.5 py-1 rounded-md bg-slate-100 text-[13px] text-slate-700"
                    >
                      #{tag}
                    </span>
                  ))}
                </div>
              )}
            </div>
          ) : (
            <div className="rounded-2xl bg-white border border-slate-200 p-5 space-y-5 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
              <DetailSection label="目标用户画像" content={opp.target_audience} />
              <DetailSection label="核心痛点与缝隙" content={opp.pain_point_summary} />
              <DetailSection label="变现模式与定价区间" content={opp.monetization_model} accent="emerald" />
              <DetailSection label="1–2 周 MVP 验证行动" content={opp.mvp_action} />
              <DetailSection label="冷启动获客渠道" content={opp.acquisition_channel} />
              <DetailSection label="主要风险与暗坑" content={opp.risks_and_traps} accent="rose" />

              {opp.tags && opp.tags.length > 0 && (
                <div className="pt-2 border-t border-slate-200 flex flex-wrap gap-2">
                  {opp.tags.map((tag) => (
                    <span
                      key={tag}
                      className="px-2.5 py-1 rounded-md bg-slate-100 text-[13px] text-slate-700"
                    >
                      #{tag}
                    </span>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Pre-score External Enrichment Facts (v1.7) */}
          {opp.enrichment_json && opp.enrichment_json.verified && (
            <div className="rounded-2xl bg-white border border-blue-200 p-5 space-y-3 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
              <div className="flex items-center justify-between gap-2">
                <h2 className="text-sm font-semibold text-slate-900">
                  打分前外部事实验证（Pre-score Enrichment）
                </h2>
                {opp.enrichment_json.query && (
                  <span className="text-[13px] font-mono text-blue-800 px-2 py-0.5 rounded bg-blue-50 border border-blue-200">
                    {opp.enrichment_json.query}
                  </span>
                )}
              </div>
              {opp.enrichment_json.revenue_proof && (
                <div
                  className={
                    opp.enrichment_json.revenue_proof.level === "verified_direct"
                      ? "rounded-xl bg-emerald-50 border border-emerald-200 px-3.5 py-2.5 text-[13px] text-emerald-900 space-y-1"
                      : opp.enrichment_json.revenue_proof.level === "pricing_plus_traffic"
                      ? "rounded-xl bg-blue-50 border border-blue-200 px-3.5 py-2.5 text-[13px] text-blue-900 space-y-1"
                      : "rounded-xl bg-amber-50 border border-amber-200 px-3.5 py-2.5 text-[13px] text-amber-900 space-y-1"
                  }
                >
                  <div className="font-semibold flex items-center justify-between gap-2">
                    <span>💰 竞品收入与付费墙核验</span>
                    <span className="text-[13px] font-mono opacity-80">
                      {opp.enrichment_json.revenue_proof.level}
                    </span>
                  </div>
                  <div className="leading-relaxed">
                    {opp.enrichment_json.revenue_proof.summary}
                  </div>
                </div>
              )}
              {opp.enrichment_json.competitor_pricing &&
                opp.enrichment_json.competitor_pricing.length > 0 && (
                  <div className="space-y-1.5">
                    <div className="text-[13px] text-slate-600">竞品定价页实测</div>
                    <div className="space-y-1.5">
                      {opp.enrichment_json.competitor_pricing.map((cp) => (
                        <div
                          key={cp.domain}
                          className="rounded-lg bg-[#F8FAFC] border border-slate-200 px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-[13px]"
                        >
                          <a
                            href={cp.pricing_url || `https://${cp.domain}`}
                            target="_blank"
                            rel="noreferrer"
                            className="font-mono text-blue-700 hover:underline"
                          >
                            {cp.domain}
                          </a>
                          <div className="flex flex-wrap items-center gap-1.5">
                            {cp.prices && cp.prices.length > 0 ? (
                              cp.prices.map((price) => (
                                <span
                                  key={price}
                                  className="px-1.5 py-0.5 rounded bg-emerald-50 border border-emerald-200 text-emerald-800 font-mono text-[13px]"
                                >
                                  {price}
                                </span>
                              ))
                            ) : (
                              <span className="text-[13px] text-slate-500">
                                {cp.has_paid_tier ? "检测到付费墙" : "未见公开标价"}
                              </span>
                            )}
                            {cp.crux_bucket && (
                              <span className="px-1.5 py-0.5 rounded bg-slate-100 text-slate-700 text-[13px]">
                                {cp.crux_bucket}
                              </span>
                            )}
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              {opp.enrichment_json.crux_traffic && (
                <div className="rounded-xl bg-[#F8FAFC] border border-emerald-200 px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-[13px]">
                  <div className="flex items-center gap-2">
                    <span className="text-slate-600">Google CrUX 流量核验</span>
                    <span className="font-mono text-blue-700">
                      {opp.enrichment_json.crux_traffic.domain}
                    </span>
                  </div>
                  <span
                    className={
                      opp.enrichment_json.crux_traffic.in_crux
                        ? "px-2 py-0.5 rounded bg-emerald-50 border border-emerald-200 text-emerald-800 font-medium"
                        : "px-2 py-0.5 rounded bg-slate-100 border border-slate-200 text-slate-700"
                    }
                  >
                    {opp.enrichment_json.crux_traffic.in_crux &&
                    opp.enrichment_json.crux_traffic.rank
                      ? `第 ${opp.enrichment_json.crux_traffic.rank.toLocaleString()} 桶位 · ${opp.enrichment_json.crux_traffic.bucket_label}`
                      : opp.enrichment_json.crux_traffic.bucket_label}
                  </span>
                </div>
              )}
              {opp.enrichment_json.autocomplete_suggestions &&
                opp.enrichment_json.autocomplete_suggestions.length > 0 && (
                  <div className="space-y-1">
                    <div className="text-[13px] text-slate-600">Google 搜索联想意图</div>
                    <div className="flex flex-wrap gap-1.5">
                      {opp.enrichment_json.autocomplete_suggestions.map((s) => (
                        <span
                          key={s}
                          className="px-2 py-0.5 rounded bg-[#F8FAFC] border border-slate-200 text-[13px] text-slate-700"
                        >
                          {s}
                        </span>
                      ))}
                    </div>
                  </div>
                )}
              {opp.enrichment_json.github_repos &&
                opp.enrichment_json.github_repos.length > 0 && (
                  <div className="space-y-1">
                    <div className="text-[13px] text-slate-600">GitHub 已有开源方案</div>
                    <div className="space-y-1">
                      {opp.enrichment_json.github_repos.map((r) => (
                        <a
                          key={r.url}
                          href={r.url}
                          target="_blank"
                          rel="noreferrer"
                          className="flex items-center justify-between text-[13px] text-blue-700 hover:underline"
                        >
                          <span>{r.name}</span>
                          <span className="font-mono text-amber-700">{r.stars}★</span>
                        </a>
                      ))}
                    </div>
                  </div>
                )}
              {opp.enrichment_json.market_competitors &&
                opp.enrichment_json.market_competitors.length > 0 && (
                  <div className="space-y-1">
                    <div className="text-[13px] text-slate-600">市场现有竞品线索</div>
                    <div className="space-y-1">
                      {opp.enrichment_json.market_competitors.map((c) => (
                        <a
                          key={c.url}
                          href={c.url}
                          target="_blank"
                          rel="noreferrer"
                          className="block text-[13px] text-emerald-700 hover:underline truncate"
                        >
                          {c.title}
                        </a>
                      ))}
                    </div>
                  </div>
                )}
              {opp.enrichment_json.free_alternatives &&
                opp.enrichment_json.free_alternatives.length > 0 && (
                  <div className="space-y-1">
                    <div className="text-[13px] text-amber-800">
                      最便宜 / 免费无水印竞品线索（价格天花板参考）
                    </div>
                    <div className="space-y-1">
                      {opp.enrichment_json.free_alternatives.map((c) => (
                        <a
                          key={c.url}
                          href={c.url}
                          target="_blank"
                          rel="noreferrer"
                          className="block text-[13px] text-amber-700 hover:underline truncate"
                        >
                          {c.title}
                        </a>
                      ))}
                    </div>
                  </div>
                )}
            </div>
          )}

          {/* Evidence & Linked Signals */}
          <div className="rounded-2xl bg-white border border-slate-200 p-5 space-y-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
            <h2 className="text-sm font-semibold text-slate-900">
              多源共振溯源时间线（{opp.evidence_urls.length} 条）
            </h2>
            <div className="space-y-2.5">
              {opp.evidence_urls.map((ev, idx) => (
                <a
                  key={`${ev.url}-${idx}`}
                  href={ev.url}
                  target="_blank"
                  rel="noreferrer"
                  className="block p-3 rounded-xl bg-[#F8FAFC] hover:bg-slate-100 border border-slate-200 hover:border-slate-300 transition-colors"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[13px] font-mono px-2 py-0.5 rounded bg-white border border-slate-200 text-blue-700">
                      {ev.platform || "source"}
                    </span>
                    <span className="text-[13px] text-slate-500 flex items-center gap-1 tabular-nums">
                      {formatRelativeTime(ev.seen_at)}
                      <ExternalLink className="w-3 h-3" />
                    </span>
                  </div>
                  <div className="text-[13px] text-slate-800 mt-1.5 line-clamp-2">
                    {ev.title || ev.url}
                  </div>
                </a>
              ))}
            </div>

            {opp.linked_signals && opp.linked_signals.length > 0 && (
              <div className="pt-3 border-t border-slate-200 space-y-2">
                <div className="text-[13px] font-medium text-slate-600">
                  关联原始入库信号（{opp.linked_signals.length}）
                </div>
                {opp.linked_signals.map((sig) => (
                  <div
                    key={sig.id}
                    className="p-2.5 rounded-lg bg-[#F8FAFC] border border-slate-200 text-[13px] space-y-1"
                  >
                    <div className="flex items-center justify-between text-slate-500">
                      <span>
                        {sig.source_name} · {sig.triage_signal_type || "已入库"}
                      </span>
                      <span className="tabular-nums">{formatRelativeTime(sig.fetched_at)}</span>
                    </div>
                    <a
                      href={sig.url}
                      target="_blank"
                      rel="noreferrer"
                      className="text-blue-700 hover:underline block truncate"
                    >
                      {sig.title}
                    </a>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>

        {/* Right: Radar Chart & Notes */}
        <div className="lg:col-span-5 space-y-5">
          <div className="rounded-2xl bg-white border border-slate-200 p-5 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
            <h2 className="text-sm font-semibold text-slate-900 mb-3">
              {opp.scores.cold_start_clarity !== undefined ? "四维实战评分雷达图" : "五维评分雷达图"}
            </h2>
            <ScoreRadarChart scores={opp.scores} />
          </div>

          <div className="rounded-2xl bg-white border border-indigo-200 p-5 space-y-3 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
            <div className="flex items-center justify-between gap-2">
              <h2 className="text-sm font-semibold text-slate-900">个人匹配度拆解（第二轴）</h2>
              <div className="flex items-center gap-1.5">
                <PersonalFitBadge score={opp.personal_fit_score} size="sm" />
                <QuadrantBadge quadrant={opp.quadrant} />
              </div>
            </div>
            {opp.personal_fit_breakdown ? (
              <div className="space-y-2.5">
                {[
                  { label: "技能与技术栈契合度", val: opp.personal_fit_breakdown.skill_fit, max: 30 },
                  { label: "渠道与冷启动契合度", val: opp.personal_fit_breakdown.channel_fit, max: 25 },
                  { label: "时间预算可行性", val: opp.personal_fit_breakdown.time_feasibility, max: 25 },
                  { label: "兴趣与目标 MRR 匹配", val: opp.personal_fit_breakdown.interest_fit, max: 20 },
                ].map((dim) => (
                  <div key={dim.label} className="space-y-1">
                    <div className="flex items-center justify-between text-[13px]">
                      <span className="text-slate-700">{dim.label}</span>
                      <span className="font-mono tabular-nums text-indigo-700 font-medium">
                        {dim.val} / {dim.max}
                      </span>
                    </div>
                    <div className="h-1.5 rounded-full bg-slate-200 overflow-hidden">
                      <div
                        className="h-full rounded-full bg-gradient-to-r from-indigo-600 to-blue-600"
                        style={{ width: `${Math.min(100, Math.round((dim.val / dim.max) * 100))}%` }}
                      />
                    </div>
                  </div>
                ))}
                {opp.personal_fit_reason && (
                  <p className="text-[13px] text-indigo-900 bg-indigo-50 border border-indigo-200 rounded-xl p-3 leading-relaxed">
                    {opp.personal_fit_reason}
                  </p>
                )}
              </div>
            ) : (
              <div className="text-[13px] text-slate-500 leading-relaxed space-y-2">
                <p>该机会产生于双轴评分启用前，暂无个人匹配度数据。</p>
                <Link
                  href="/sources"
                  className="inline-block text-indigo-700 hover:text-indigo-900 underline"
                >
                  前往「数据源与校准」配置你的创始人画像 →
                </Link>
              </div>
            )}
          </div>

          <div className="rounded-2xl bg-white border border-slate-200 p-5 space-y-3 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-semibold text-slate-900">个人研判与验证笔记</h2>
              <span className="text-[13px] text-slate-500">支持 Markdown</span>
            </div>
            <textarea
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              rows={8}
              placeholder="记录你的调研判断、竞品定价对比、为什么做或为什么毙掉..."
              className="w-full rounded-xl bg-[#F8FAFC] border border-slate-200 p-3 text-[13px] text-slate-900 placeholder:text-slate-400 focus:outline-none focus:border-blue-600 leading-relaxed"
            />
            <button
              onClick={handleSaveNotes}
              disabled={savingNotes}
              className="w-full inline-flex items-center justify-center gap-2 py-2.5 rounded-lg bg-blue-700 hover:bg-blue-800 disabled:opacity-50 text-white font-semibold text-[13px] transition-colors"
            >
              <Save className="w-4 h-4" />
              {savingNotes ? "保存中..." : "保存研判笔记"}
            </button>
          </div>
        </div>
      </div>

      {reasonModalMode && (
        <FeedbackReasonModal
          mode={reasonModalMode}
          opportunityTitle={opp.title}
          initialTags={opp.feedback_tags}
          initialNotes={notes}
          onConfirm={async (tags, customNotes) => {
            await handlePatch({
              user_feedback: reasonModalMode,
              feedback_tags: tags,
              user_notes: customNotes || undefined,
            });
            setReasonModalMode(null);
          }}
          onSkip={async () => {
            await handlePatch({ user_feedback: reasonModalMode });
            setReasonModalMode(null);
          }}
          onClose={() => setReasonModalMode(null)}
        />
      )}
    </div>
  );
}

function DetailSection({
  label,
  content,
  accent,
}: {
  label: string;
  content: string;
  accent?: "emerald" | "rose";
}) {
  const textCls =
    accent === "emerald"
      ? "text-emerald-800"
      : accent === "rose"
      ? "text-rose-800"
      : "text-slate-800";
  return (
    <div className="space-y-1">
      <div className="text-[13px] font-medium text-slate-500">{label}</div>
      <div className={`text-sm leading-relaxed whitespace-pre-wrap ${textCls}`}>
        {content || "—"}
      </div>
    </div>
  );
}
