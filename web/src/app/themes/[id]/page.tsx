"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import {
  ArrowLeft,
  ExternalLink,
  Eye,
  EyeOff,
  Save,
} from "lucide-react";
import { useToast } from "@/components/AppShell";
import {
  PersonalFitBadge,
  QuadrantBadge,
  ScoreBadge,
} from "@/components/ScoreBadge";
import { StickyPageHeader } from "@/components/StickyPageHeader";
import { fetchThemeDetail, formatRelativeTime, patchTheme } from "@/lib/api";
import {
  readListReturnContext,
  restoreListScrollAnchor,
  saveListReturnContext,
} from "@/lib/navigation";
import type { ProblemThemeDetail, ThemeStatus } from "@/lib/types";

const STATUS_STEPS: Array<{ value: ThemeStatus; label: string }> = [
  { value: "emerging", label: "🌱 新首现" },
  { value: "accelerating", label: "🚀 加速中" },
  { value: "validated", label: "⚡ 验证中" },
  { value: "archived", label: "已归档" },
];

export default function ThemeDetailPage() {
  const params = useParams<{ id: string }>();
  const themeId = params?.id;
  const { pushToast } = useToast();

  const [theme, setTheme] = useState<ProblemThemeDetail | null>(null);
  const [titleDraft, setTitleDraft] = useState("");
  const [notesDraft, setNotesDraft] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [highlightedOppId, setHighlightedOppId] = useState<string | null>(null);
  const [backNav, setBackNav] = useState<{ href: string; label: string }>({
    href: "/themes",
    label: "返回需求主题雷达",
  });

  useEffect(() => {
    const ctx = readListReturnContext(["/themes"]);
    if (ctx) {
      setBackNav({ href: ctx.returnUrl, label: ctx.returnLabel });
    }
  }, []);

  const loadDetail = useCallback(async () => {
    if (!themeId) return;
    setLoading(true);
    setError(null);
    try {
      const data = await fetchThemeDetail(themeId);
      setTheme(data);
      setTitleDraft(data.title);
      setNotesDraft(data.watch_notes || "");
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载主题详情失败");
    } finally {
      setLoading(false);
    }
  }, [themeId]);

  useEffect(() => {
    loadDetail();
  }, [loadDetail]);

  useEffect(() => {
    if (loading || !theme || theme.opportunities.length === 0) return;
    restoreListScrollAnchor(`/themes/${theme.id}`, (anchorId) => {
      setHighlightedOppId(anchorId);
      window.setTimeout(() => {
        setHighlightedOppId((cur) => (cur === anchorId ? null : cur));
      }, 2400);
    });
  }, [loading, theme]);

  const handleOpenOpportunity = (oppId: string) => {
    if (!theme) return;
    saveListReturnContext({
      returnUrl: `/themes/${theme.id}`,
      returnLabel: "返回需求主题详情",
      anchorAttr: "data-opp-id",
      anchorId: oppId,
      scrollY: typeof window !== "undefined" ? window.scrollY : 0,
    });
  };

  const handlePatch = async (payload: {
    title?: string;
    status?: ThemeStatus;
    is_watched?: boolean;
    watch_notes?: string;
  }) => {
    if (!theme) return;
    setSaving(true);
    try {
      const updated = await patchTheme(theme.id, payload);
      setTheme((prev) => (prev ? { ...prev, ...updated } : null));
      if (payload.is_watched !== undefined) {
        pushToast(
          updated.is_watched
            ? "👁️ 已加入 Watchlist：后续收到新证据将自动提醒"
            : "已移出 Watchlist",
          "success"
        );
      } else if (payload.status) {
        pushToast("主题状态已更新", "success");
      } else {
        pushToast("主题信息已保存", "success");
      }
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "保存失败", "error");
    } finally {
      setSaving(false);
    }
  };

  if (loading) {
    return (
      <div className="py-20 text-center text-sm text-slate-500">
        正在加载主题详情...
      </div>
    );
  }

  if (error || !theme) {
    return (
      <div className="space-y-4 pt-6">
        <Link
          href={backNav.href}
          className="inline-flex items-center gap-1.5 text-sm text-slate-600 hover:text-slate-900 transition-colors"
        >
          <ArrowLeft className="w-4 h-4" /> {backNav.label}
        </Link>
        <div className="p-6 rounded-2xl bg-rose-50 border border-rose-200 text-rose-800 text-sm">
          {error || "未找到该需求主题"}
        </div>
      </div>
    );
  }

  const eb = theme.evidence_breakdown || {
    volume_score: 0,
    diversity_score: 0,
    velocity_score: 0,
    paid_density_score: 0,
  };

  return (
    <div className="space-y-6">
      <StickyPageHeader
        backLink={{ href: backNav.href, label: backNav.label }}
        title={theme.title}
        subtitle={
          <div className="text-[13px] text-slate-500 flex flex-wrap gap-x-3 gap-y-1 tabular-nums">
            <span>首次发现：{formatRelativeTime(theme.first_seen_at)}</span>
            <span>最近活跃：{formatRelativeTime(theme.last_seen_at)}</span>
            <span>
              累计证据 {theme.evidence_count} 条 · 独立平台{" "}
              {theme.source_platforms.length} 个 · 关联机会{" "}
              {theme.opportunity_count} 张
            </span>
          </div>
        }
        actions={
          <button
            type="button"
            disabled={saving}
            onClick={() => handlePatch({ is_watched: !theme.is_watched })}
            className={`inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-[13px] font-semibold border transition-colors ${
              theme.is_watched
                ? "bg-indigo-700 text-white border-indigo-700"
                : "bg-white text-slate-800 border-slate-200 hover:border-indigo-400"
            }`}
          >
            {theme.is_watched ? (
              <>
                <Eye className="w-4 h-4" /> Watchlist 已订阅
              </>
            ) : (
              <>
                <EyeOff className="w-4 h-4" /> 加入 Watchlist 订阅
              </>
            )}
          </button>
        }
      />

      <div className="space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <span className="px-3 py-1 rounded-xl text-sm font-bold bg-emerald-50 text-emerald-800 border border-emerald-200 tabular-nums">
            主题综合 {theme.theme_score}分
          </span>
          <span className="px-2.5 py-1 rounded-lg text-[13px] font-semibold bg-blue-50 text-blue-800 border border-blue-200 tabular-nums">
            客观证据 {theme.evidence_score}/100
          </span>
          <span className="px-2.5 py-1 rounded-lg text-[13px] bg-slate-100 text-slate-700 border border-slate-200">
            {theme.category}
          </span>
        </div>

        {/* Status Stepper */}
        <div className="rounded-xl bg-white border border-slate-200 p-3 flex flex-wrap items-center gap-2 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
          <span className="text-[13px] text-slate-500 mr-1">主题阶段：</span>
          {STATUS_STEPS.map((st) => {
            const active = theme.status === st.value;
            return (
              <button
                key={st.value}
                type="button"
                onClick={() => handlePatch({ status: st.value })}
                className={`px-3 py-1.5 rounded-lg text-[13px] font-medium border transition-colors ${
                  active
                    ? "bg-blue-700 text-white border-blue-700 font-semibold"
                    : "bg-[#F8FAFC] text-slate-600 border-slate-200 hover:text-slate-900"
                }`}
              >
                {st.label}
              </button>
            );
          })}
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
        {/* Left: Objective Evidence Breakdown + Member Opportunities */}
        <div className="lg:col-span-7 space-y-5">
          <div className="rounded-2xl bg-white border border-slate-200 p-5 space-y-3.5 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
            <h2 className="text-sm font-semibold text-slate-900">
              客观证据评分构成（Evidence Score = {theme.evidence_score}/100）
            </h2>
            {[
              {
                label: `证据总量（${theme.evidence_count} 条）`,
                val: eb.volume_score,
                max: 30,
              },
              {
                label: `独立来源多样性（${theme.source_platforms.length} 个平台）`,
                val: eb.diversity_score,
                max: 25,
              },
              {
                label: `近 7 日增速（${theme.recent_7d_count} 条）`,
                val: eb.velocity_score,
                max: 20,
              },
              {
                label: `明确付费证据密度（${theme.paid_evidence_count} 组）`,
                val: eb.paid_density_score,
                max: 25,
              },
            ].map((item) => (
              <div key={item.label} className="space-y-1">
                <div className="flex items-center justify-between text-[13px]">
                  <span className="text-slate-700">{item.label}</span>
                  <span className="font-mono tabular-nums text-blue-700 font-medium">
                    {item.val} / {item.max}
                  </span>
                </div>
                <div className="h-1.5 rounded-full bg-slate-200 overflow-hidden">
                  <div
                    className="h-full rounded-full bg-gradient-to-r from-blue-600 to-emerald-600"
                    style={{
                      width: `${Math.min(
                        100,
                        Math.round((item.val / item.max) * 100)
                      )}%`,
                    }}
                  />
                </div>
              </div>
            ))}
          </div>

          <div className="rounded-2xl bg-white border border-slate-200 p-5 space-y-3 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
            <h2 className="text-sm font-semibold text-slate-900">
              主题旗下关联机会卡（{theme.opportunities.length} 张）
            </h2>
            <div className="space-y-2.5">
              {theme.opportunities.map((opp) => {
                const isHighlighted = highlightedOppId === opp.id;
                return (
                  <Link
                    key={opp.id}
                    id={`opp-${opp.id}`}
                    data-opp-id={opp.id}
                    href={`/opportunities/${opp.id}`}
                    onClick={() => handleOpenOpportunity(opp.id)}
                    className={`block p-3.5 rounded-xl bg-[#F8FAFC] hover:bg-slate-100 border transition-colors space-y-1.5 ${
                      isHighlighted
                        ? "border-blue-600 radar-anchor-highlight"
                        : "border-slate-200 hover:border-slate-300"
                    }`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <ScoreBadge score={opp.total_score} size="sm" />
                        <PersonalFitBadge score={opp.personal_fit_score} size="sm" />
                        <QuadrantBadge quadrant={opp.quadrant} />
                      </div>
                      <span className="text-[13px] text-slate-500 tabular-nums">
                        {opp.source_platforms.join(", ")} · {formatRelativeTime(opp.last_seen_at)}
                      </span>
                    </div>
                    <div className="text-sm font-semibold text-slate-900">
                      {opp.title}
                    </div>
                    <p className="text-[13px] text-slate-600 line-clamp-2">
                      {opp.pain_point_summary}
                    </p>
                  </Link>
                );
              })}
            </div>
          </div>
        </div>

        {/* Right: Watchlist Notes + Unified Evidence Timeline */}
        <div className="lg:col-span-5 space-y-5">
          <div className="rounded-2xl bg-white border border-indigo-200 p-5 space-y-3 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
            <h2 className="text-sm font-semibold text-slate-900">
              主题命名与 Watchlist 观察笔记
            </h2>
            <input
              type="text"
              value={titleDraft}
              onChange={(e) => setTitleDraft(e.target.value)}
              className="w-full px-3 py-2 rounded-lg bg-[#F8FAFC] border border-slate-200 text-[13px] text-slate-900 focus:outline-none focus:border-indigo-600"
              placeholder="主题名称"
            />
            <textarea
              rows={4}
              value={notesDraft}
              onChange={(e) => setNotesDraft(e.target.value)}
              placeholder="记录为什么关注该主题、当前等待什么触发条件（如等再多 2 个独立来源证据）..."
              className="w-full px-3 py-2 rounded-lg bg-[#F8FAFC] border border-slate-200 text-[13px] text-slate-900 placeholder:text-slate-400 focus:outline-none focus:border-indigo-600"
            />
            <button
              type="button"
              disabled={saving || !titleDraft.trim()}
              onClick={() =>
                handlePatch({
                  title: titleDraft.trim(),
                  watch_notes: notesDraft,
                })
              }
              className="w-full inline-flex items-center justify-center gap-1.5 py-2.5 rounded-lg bg-indigo-700 hover:bg-indigo-800 disabled:opacity-50 text-white font-semibold text-[13px] transition-colors"
            >
              <Save className="w-3.5 h-3.5" />
              {saving ? "保存中..." : "保存主题名称与笔记"}
            </button>
          </div>

          <div className="rounded-2xl bg-white border border-slate-200 p-5 space-y-3 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
            <h2 className="text-sm font-semibold text-slate-900">
              跨平台原始证据时间线（{theme.evidence_timeline.length} 条）
            </h2>
            <div className="space-y-2 max-h-[540px] overflow-y-auto pr-1">
              {theme.evidence_timeline.map((ev, idx) => (
                <a
                  key={`${ev.url}-${idx}`}
                  href={ev.url}
                  target="_blank"
                  rel="noreferrer"
                  className="block p-3 rounded-xl bg-[#F8FAFC] hover:bg-slate-100 border border-slate-200 hover:border-blue-300 transition-colors space-y-1"
                >
                  <div className="flex items-center justify-between gap-2 text-[13px]">
                    <span className="px-2 py-0.5 rounded bg-white border border-slate-200 text-blue-700 font-mono">
                      {ev.platform}
                    </span>
                    <span className="text-slate-500 inline-flex items-center gap-1 tabular-nums">
                      {formatRelativeTime(ev.seen_at)}
                      <ExternalLink className="w-3 h-3" />
                    </span>
                  </div>
                  <div className="text-[13px] text-slate-800 line-clamp-2">
                    {ev.title}
                  </div>
                </a>
              ))}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
