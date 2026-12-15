"use client";

import React, { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import {
  Flame,
  LayoutGrid,
  List,
  RotateCcw,
  Search,
  SlidersHorizontal,
  Sparkles,
  Star,
  ThumbsDown,
} from "lucide-react";
import { useToast } from "@/components/AppShell";
import { FeedbackReasonModal } from "@/components/FeedbackReasonModal";
import {
  FeedbackBadge,
  isResonance,
  OpportunityKindBadge,
  PersonalFitBadge,
  QuadrantBadge,
  ResonanceBadge,
  ScoreBadge,
  WORKFLOW_STAGE_LABELS,
} from "@/components/ScoreBadge";
import { StickyPageHeader } from "@/components/StickyPageHeader";
import {
  fetchOpportunities,
  formatRelativeTime,
  patchOpportunity,
  semanticSearchOpportunities,
} from "@/lib/api";
import {
  getCurrentRelativeUrl,
  restoreListScrollAnchor,
  saveListReturnContext,
} from "@/lib/navigation";
import type {
  EvidenceTier,
  FreeCeilingVerdict,
  Opportunity,
  OpportunityKind,
  OpportunityTrack,
  UserFeedback,
  WorkflowStage,
} from "@/lib/types";

const CATEGORIES = [
  "早鸟新秀跟进",
  "起势微赛道",
  "开源/工作流转网页",
  "贵价单点剥离",
  "细分场景工具",
  "内容/目录变现",
  "AI产品化服务",
  "数字资产变现",
  "收购改造/信息差",
  "微工具/垂直SaaS",
  "浏览器/电商插件",
  "竞品差评平替",
  "开源托管封装",
  "跨市场产品化",
];

type KindFilterValue = "" | OpportunityKind | "money_plays";

const KIND_TABS: Array<{ value: KindFilterValue; label: string }> = [
  { value: "", label: "全部形态" },
  { value: "tool_product", label: "🛠️ 工具产品" },
  { value: "money_plays", label: "💰 全部赚钱思路" },
  { value: "content_site", label: "📰 内容/目录站" },
  { value: "productized_service", label: "🤖 AI产品化服务" },
  { value: "digital_asset", label: "📦 数字资产" },
  { value: "acquire_or_arbitrage", label: "♻️ 收购改造" },
];

const TRACK_TABS: Array<{ value: "" | OpportunityTrack; label: string }> = [
  { value: "", label: "全部轨道" },
  { value: "early_bird", label: "🌱 早鸟新秀" },
  { value: "rising_wave", label: "🌊 起势微赛道" },
  { value: "oss_workflow", label: "⚡ 开源/工作流转网页" },
];

const TRACK_TEXT: Record<OpportunityTrack, string> = {
  early_bird: "早鸟新秀",
  rising_wave: "起势微赛道",
  oss_workflow: "开源转网页",
};

const EVIDENCE_TEXT: Record<EvidenceTier, string> = {
  verified_web_revenue: "网页真收入",
  self_reported_revenue: "社区/X自述收入",
  app_store_revenue: "移动端畅销",
  verified_revenue: "真实收入披露",
  traffic_or_traction: "流量热度佐证",
  inferred_hypothesis: "痛点推理假说",
};

const CEILING_TEXT: Record<FreeCeilingVerdict, string> = {
  no_good_free: "暂无优质免费品",
  free_has_clear_gap: "免费品有明显短板",
  free_core_paid_layer: "免费核心+付费层成立",
  free_good_enough_kill: "免费品已够用",
};

function OpportunitiesContent() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const { pushToast } = useToast();

  const [items, setItems] = useState<Opportunity[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [highlightedId, setHighlightedId] = useState<string | null>(null);
  const [filtersExpanded, setFiltersExpanded] = useState(true);

  // Filters initialized from URL searchParams
  const [searchInput, setSearchInput] = useState(() => searchParams.get("q") || "");
  const [appliedQuery, setAppliedQuery] = useState(() => searchParams.get("q") || "");
  const [semanticMode, setSemanticMode] = useState(
    () => searchParams.get("semantic") === "1"
  );
  const [minScore, setMinScore] = useState(() => searchParams.get("min_score") || "");
  const [maxScore, setMaxScore] = useState(() => searchParams.get("max_score") || "");
  const [minFitScore, setMinFitScore] = useState(
    () => searchParams.get("min_fit_score") || ""
  );
  const [quadrant, setQuadrant] = useState(() => searchParams.get("quadrant") || "");
  const [track, setTrack] = useState<"" | OpportunityTrack>(() => {
    const raw = searchParams.get("track");
    if (raw === "early_bird" || raw === "rising_wave" || raw === "oss_workflow") {
      return raw;
    }
    return "";
  });
  const [kind, setKind] = useState<KindFilterValue>(() => {
    const raw = searchParams.get("kind");
    if (
      raw === "tool_product" ||
      raw === "money_plays" ||
      raw === "content_site" ||
      raw === "productized_service" ||
      raw === "digital_asset" ||
      raw === "acquire_or_arbitrage"
    ) {
      return raw;
    }
    return "";
  });
  const [evidenceTier, setEvidenceTier] = useState(
    () => searchParams.get("evidence_tier") || ""
  );
  const [category, setCategory] = useState(() => searchParams.get("category") || "");
  const [feedback, setFeedback] = useState(() => searchParams.get("feedback") || "");
  const [workflowStage, setWorkflowStage] = useState(
    () => searchParams.get("stage") || ""
  );
  const [resonanceOnly, setResonanceOnly] = useState(
    () => searchParams.get("resonance") === "1"
  );
  const [sortBy, setSortBy] = useState(
    () => searchParams.get("sort") || "last_seen_at"
  );
  const [viewMode, setViewMode] = useState<"cards" | "table">(() =>
    searchParams.get("view") === "table" ? "table" : "cards"
  );
  const [page, setPage] = useState(() => {
    const parsed = Number(searchParams.get("page") || "0");
    return Number.isFinite(parsed) && parsed >= 0 ? Math.floor(parsed) : 0;
  });

  const [reasonModal, setReasonModal] = useState<{
    opp: Opportunity;
    mode: "starred" | "dismissed";
  } | null>(null);
  const pageSize = 18;
  const didSyncRef = useRef(false);

  // Build canonical URL reflecting current filters
  const canonicalUrl = useMemo(() => {
    const qs = new URLSearchParams();
    if (appliedQuery.trim()) qs.set("q", appliedQuery.trim());
    if (semanticMode) qs.set("semantic", "1");
    if (minScore) qs.set("min_score", minScore);
    if (maxScore) qs.set("max_score", maxScore);
    if (minFitScore) qs.set("min_fit_score", minFitScore);
    if (quadrant) qs.set("quadrant", quadrant);
    if (track) qs.set("track", track);
    if (kind) qs.set("kind", kind);
    if (evidenceTier) qs.set("evidence_tier", evidenceTier);
    if (category) qs.set("category", category);
    if (feedback) qs.set("feedback", feedback);
    if (workflowStage) qs.set("stage", workflowStage);
    if (resonanceOnly) qs.set("resonance", "1");
    if (sortBy && sortBy !== "last_seen_at") qs.set("sort", sortBy);
    if (viewMode !== "cards") qs.set("view", viewMode);
    if (page > 0) qs.set("page", String(page));
    const str = qs.toString();
    return str ? `/opportunities?${str}` : "/opportunities";
  }, [
    appliedQuery,
    semanticMode,
    minScore,
    maxScore,
    minFitScore,
    quadrant,
    track,
    kind,
    evidenceTier,
    category,
    feedback,
    workflowStage,
    resonanceOnly,
    sortBy,
    viewMode,
    page,
  ]);

  useEffect(() => {
    if (!didSyncRef.current) {
      didSyncRef.current = true;
      return;
    }
    const current = getCurrentRelativeUrl();
    if (current !== canonicalUrl) {
      router.replace(canonicalUrl, { scroll: false });
    }
  }, [canonicalUrl, router]);

  const activeFilterCount = useMemo(() => {
    let count = 0;
    if (appliedQuery.trim()) count += 1;
    if (semanticMode) count += 1;
    if (minScore) count += 1;
    if (maxScore) count += 1;
    if (minFitScore) count += 1;
    if (quadrant) count += 1;
    if (track) count += 1;
    if (kind) count += 1;
    if (evidenceTier) count += 1;
    if (category) count += 1;
    if (feedback) count += 1;
    if (workflowStage) count += 1;
    if (resonanceOnly) count += 1;
    if (sortBy !== "last_seen_at") count += 1;
    return count;
  }, [
    appliedQuery,
    semanticMode,
    minScore,
    maxScore,
    minFitScore,
    quadrant,
    track,
    kind,
    evidenceTier,
    category,
    feedback,
    workflowStage,
    resonanceOnly,
    sortBy,
  ]);

  const resetAllFilters = () => {
    setSearchInput("");
    setAppliedQuery("");
    setSemanticMode(false);
    setMinScore("");
    setMaxScore("");
    setMinFitScore("");
    setQuadrant("");
    setTrack("");
    setKind("");
    setEvidenceTier("");
    setCategory("");
    setFeedback("");
    setWorkflowStage("");
    setResonanceOnly(false);
    setSortBy("last_seen_at");
    setPage(0);
  };

  const loadList = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      if (semanticMode && appliedQuery.trim()) {
        const res = await semanticSearchOpportunities(appliedQuery.trim(), 0.65);
        setItems(res.items);
        setTotal(res.total);
      } else {
        const res = await fetchOpportunities({
          min_score: minScore ? Number(minScore) : undefined,
          max_score: maxScore ? Number(maxScore) : undefined,
          min_fit_score: minFitScore ? Number(minFitScore) : undefined,
          quadrant: quadrant || undefined,
          track: track || undefined,
          kind: kind || undefined,
          evidence_tier: evidenceTier || undefined,
          category: category || undefined,
          feedback: feedback || undefined,
          workflow_stage: workflowStage || undefined,
          resonance_only: resonanceOnly,
          q: appliedQuery.trim() || undefined,
          sort_by: sortBy,
          limit: pageSize,
          offset: page * pageSize,
        });
        setItems(res.items);
        setTotal(res.total);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载机会列表失败");
    } finally {
      setLoading(false);
    }
  }, [
    semanticMode,
    appliedQuery,
    minScore,
    maxScore,
    minFitScore,
    quadrant,
    track,
    kind,
    evidenceTier,
    category,
    feedback,
    workflowStage,
    resonanceOnly,
    sortBy,
    page,
  ]);

  useEffect(() => {
    loadList();
  }, [loadList]);

  // Restore scroll position & highlight card after returning from detail page
  useEffect(() => {
    if (loading || items.length === 0) return;
    restoreListScrollAnchor(canonicalUrl, (anchorId) => {
      setHighlightedId(anchorId);
      window.setTimeout(() => {
        setHighlightedId((cur) => (cur === anchorId ? null : cur));
      }, 2400);
    });
  }, [loading, items.length, canonicalUrl]);

  const handleOpenDetail = (oppId: string) => {
    saveListReturnContext({
      returnUrl: canonicalUrl,
      returnLabel: "返回机会探索器",
      anchorAttr: "data-opp-id",
      anchorId: oppId,
      scrollY: typeof window !== "undefined" ? window.scrollY : 0,
    });
  };

  const handleSearchSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setPage(0);
    setAppliedQuery(searchInput);
  };

  const handleQuickPatch = async (
    id: string,
    payload: {
      user_feedback?: UserFeedback;
      workflow_stage?: WorkflowStage;
      feedback_tags?: string[];
      user_notes?: string;
    }
  ) => {
    try {
      const updated = await patchOpportunity(id, payload);
      setItems((prev) =>
        prev.map((o) => (o.id === id ? { ...updated, similarity: o.similarity } : o))
      );
      if (payload.user_feedback === "starred")
        pushToast("⭐ 已收藏（AI 将吸收该正样本特征）", "success");
      else if (payload.user_feedback === "dismissed")
        pushToast("👎 已毙掉（AI 将纳入负样本避坑校准）", "success");
      else if (payload.workflow_stage === "researching")
        pushToast("🔍 已标记为待深挖", "success");
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "操作失败", "error");
    }
  };

  const totalPages = Math.max(1, Math.ceil(total / pageSize));

  return (
    <div className="space-y-5">
      <StickyPageHeader
        title="机会探索器"
        subtitle={
          <span>
            支持多维过滤、pgvector 语义检索与一键状态流转 · 共{" "}
            <span className="tabular-nums font-semibold text-slate-900">{total}</span> 条匹配记录
          </span>
        }
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => setFiltersExpanded((v) => !v)}
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[13px] font-medium border transition-colors ${
                filtersExpanded || activeFilterCount > 0
                  ? "bg-white text-slate-800 border-slate-300 hover:border-slate-400"
                  : "bg-white text-slate-600 border-slate-200 hover:text-slate-900"
              }`}
            >
              <SlidersHorizontal className="w-3.5 h-3.5" />
              <span>{filtersExpanded ? "收起筛选" : "展开筛选"}</span>
              {activeFilterCount > 0 && (
                <span className="px-1.5 py-0.2 rounded bg-blue-50 text-blue-700 tabular-nums font-semibold">
                  {activeFilterCount}
                </span>
              )}
            </button>

            {activeFilterCount > 0 && (
              <button
                type="button"
                onClick={resetAllFilters}
                className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-[13px] font-medium bg-white border border-slate-200 text-slate-600 hover:text-slate-900 transition-colors"
                title="重置全部筛选条件"
              >
                <RotateCcw className="w-3.5 h-3.5" />
                <span>重置</span>
              </button>
            )}

            <div className="flex items-center gap-1 bg-[#F1F4F8] border border-slate-200 rounded-lg p-1">
              <button
                type="button"
                onClick={() => setViewMode("cards")}
                className={`inline-flex items-center gap-1.5 px-3 py-1 rounded-md text-[13px] font-medium transition-colors ${
                  viewMode === "cards"
                    ? "bg-white text-slate-900 shadow-sm"
                    : "text-slate-600 hover:text-slate-900"
                }`}
              >
                <LayoutGrid className="w-3.5 h-3.5" /> 卡片
              </button>
              <button
                type="button"
                onClick={() => setViewMode("table")}
                className={`inline-flex items-center gap-1.5 px-3 py-1 rounded-md text-[13px] font-medium transition-colors ${
                  viewMode === "table"
                    ? "bg-white text-slate-900 shadow-sm"
                    : "text-slate-600 hover:text-slate-900"
                }`}
              >
                <List className="w-3.5 h-3.5" /> 表格
              </button>
            </div>
          </div>
        }
      />

      {filtersExpanded && (
        <div className="space-y-3">
          {/* Dual-Tier Preset Tabs (v2.4: Money Tier >=70 vs Practice Tier 50-69) */}
          <div className="flex flex-wrap items-center gap-2">
            {[
              {
                key: "all",
                label: "全部档位",
                active: !minScore && !maxScore && !minFitScore,
                onClick: () => {
                  setMinScore("");
                  setMaxScore("");
                  setMinFitScore("");
                  setPage(0);
                },
              },
              {
                key: "money",
                label: "💰 赚钱档 (≥70分 · 适配≥50)",
                active: minScore === "70" && !maxScore && minFitScore === "50",
                onClick: () => {
                  setMinScore("70");
                  setMaxScore("");
                  setMinFitScore("50");
                  setSortBy("total_score");
                  setPage(0);
                },
              },
              {
                key: "practice",
                label: "🛠️ 练手档 (50–69分 · 适配≥55)",
                active: minScore === "50" && maxScore === "69",
                onClick: () => {
                  setMinScore("50");
                  setMaxScore("69");
                  setMinFitScore("55");
                  setSortBy("personal_fit_score");
                  setPage(0);
                },
              },
            ].map((tier) => (
              <button
                key={tier.key}
                type="button"
                onClick={tier.onClick}
                className={`px-3.5 py-1.5 rounded-xl text-[13px] font-medium border transition-colors ${
                  tier.active
                    ? "bg-indigo-50 text-indigo-800 border-indigo-300 font-semibold"
                    : "bg-white text-slate-600 border-slate-200 hover:text-slate-900 hover:border-slate-300"
                }`}
              >
                {tier.label}
              </button>
            ))}
          </div>

          {/* Opportunity Kind Tabs (v2.3) */}
          <div className="flex flex-wrap items-center gap-2">
            {KIND_TABS.map((tab) => {
              const active = kind === tab.value;
              return (
                <button
                  key={tab.value || "all-kind"}
                  type="button"
                  onClick={() => {
                    setKind(tab.value);
                    setPage(0);
                  }}
                  className={`px-3.5 py-1.5 rounded-xl text-[13px] font-medium border transition-colors ${
                    active
                      ? "bg-emerald-50 text-emerald-800 border-emerald-300 font-semibold"
                      : "bg-white text-slate-600 border-slate-200 hover:text-slate-900 hover:border-slate-300"
                  }`}
                >
                  {tab.label}
                </button>
              );
            })}
          </div>

          {/* Track Tabs */}
          <div className="flex flex-wrap items-center gap-2">
            {TRACK_TABS.map((tab) => {
              const active = track === tab.value;
              return (
                <button
                  key={tab.value || "all"}
                  type="button"
                  onClick={() => {
                    setTrack(tab.value);
                    setPage(0);
                  }}
                  className={`px-3.5 py-1.5 rounded-xl text-[13px] font-medium border transition-colors ${
                    active
                      ? "bg-blue-50 text-blue-800 border-blue-300 font-semibold"
                      : "bg-white text-slate-600 border-slate-200 hover:text-slate-900 hover:border-slate-300"
                  }`}
                >
                  {tab.label}
                </button>
              );
            })}
          </div>

          {/* Filter Bar */}
          <div className="rounded-2xl bg-white border border-slate-200 p-4 space-y-3 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
            <form onSubmit={handleSearchSubmit} className="flex flex-col sm:flex-row gap-2.5">
              <div className="relative flex-1">
                <Search className="w-4 h-4 text-slate-400 absolute left-3.5 top-1/2 -translate-y-1/2" />
                <input
                  type="text"
                  value={searchInput}
                  onChange={(e) => setSearchInput(e.target.value)}
                  placeholder={
                    semanticMode
                      ? "输入概念描述进行向量语义检索（如：youtube tutorial to pdf guide）..."
                      : "搜索标题、痛点摘要、目标人群或英文搜索词..."
                  }
                  className="w-full pl-10 pr-4 py-2 rounded-lg bg-[#F8FAFC] border border-slate-200 text-sm text-slate-900 placeholder:text-slate-400 focus:outline-none focus:border-blue-600"
                />
              </div>

              <button
                type="button"
                onClick={() => {
                  setSemanticMode((v) => !v);
                  setPage(0);
                }}
                className={`inline-flex items-center justify-center gap-1.5 px-3.5 py-2 rounded-lg text-[13px] font-medium border transition-colors ${
                  semanticMode
                    ? "bg-blue-50 text-blue-800 border-blue-300"
                    : "bg-[#F8FAFC] text-slate-700 border-slate-200 hover:border-slate-300"
                }`}
              >
                <Sparkles className="w-3.5 h-3.5" />
                {semanticMode ? "向量语义搜索：开" : "向量语义搜索"}
              </button>

              <button
                type="submit"
                className="px-4 py-2 rounded-lg bg-blue-700 hover:bg-blue-800 text-white font-semibold text-sm transition-colors"
              >
                检索
              </button>
            </form>

            {!semanticMode && (
              <div className="flex flex-wrap items-center gap-2.5 pt-1">
                <select
                  value={minScore}
                  onChange={(e) => {
                    setMinScore(e.target.value);
                    setPage(0);
                  }}
                  className="px-3 py-1.5 rounded-lg bg-[#F8FAFC] border border-slate-200 text-[13px] text-slate-800"
                >
                  <option value="">全部评分</option>
                  <option value="75">≥ 75 分（达标）</option>
                  <option value="80">≥ 80 分（高优）</option>
                  <option value="85">≥ 85 分（极高）</option>
                </select>

                <select
                  value={quadrant}
                  onChange={(e) => {
                    setQuadrant(e.target.value);
                    setPage(0);
                  }}
                  className="px-3 py-1.5 rounded-lg bg-[#F8FAFC] border border-slate-200 text-[13px] text-slate-800"
                >
                  <option value="">全部象限（双轴）</option>
                  <option value="priority">🎯 双高必做</option>
                  <option value="market_only">📈 市场好·适配弱</option>
                  <option value="niche_fit">🧩 贴合我·偏小众</option>
                  <option value="skip">⏸️ 双低观望</option>
                </select>

                <select
                  value={evidenceTier}
                  onChange={(e) => {
                    setEvidenceTier(e.target.value);
                    setPage(0);
                  }}
                  className="px-3 py-1.5 rounded-lg bg-[#F8FAFC] border border-slate-200 text-[13px] text-slate-800"
                >
                  <option value="">全部证据等级</option>
                  <option value="verified_web_revenue">🟢 网页真收入核验</option>
                  <option value="self_reported_revenue">🔵 社区/X自述收入</option>
                  <option value="app_store_revenue">🟣 移动端畅销佐证</option>
                  <option value="traffic_or_traction">🟡 流量热度佐证</option>
                  <option value="inferred_hypothesis">🟠 纯推测假设</option>
                </select>

                <select
                  value={category}
                  onChange={(e) => {
                    setCategory(e.target.value);
                    setPage(0);
                  }}
                  className="px-3 py-1.5 rounded-lg bg-[#F8FAFC] border border-slate-200 text-[13px] text-slate-800"
                >
                  <option value="">全部分类</option>
                  {CATEGORIES.map((c) => (
                    <option key={c} value={c}>
                      {c}
                    </option>
                  ))}
                </select>

                <select
                  value={feedback}
                  onChange={(e) => {
                    setFeedback(e.target.value);
                    setPage(0);
                  }}
                  className="px-3 py-1.5 rounded-lg bg-[#F8FAFC] border border-slate-200 text-[13px] text-slate-800"
                >
                  <option value="">全部反馈</option>
                  <option value="unreviewed">待评估</option>
                  <option value="starred">⭐ 已收藏</option>
                  <option value="dismissed">👎 已毙掉</option>
                  <option value="archived">已归档</option>
                </select>

                <select
                  value={workflowStage}
                  onChange={(e) => {
                    setWorkflowStage(e.target.value);
                    setPage(0);
                  }}
                  className="px-3 py-1.5 rounded-lg bg-[#F8FAFC] border border-slate-200 text-[13px] text-slate-800"
                >
                  <option value="">全部阶段</option>
                  <option value="inbox">收件箱 (inbox)</option>
                  <option value="researching">🔍 待深挖 (researching)</option>
                  <option value="validating">⚡ 验证中 (validating)</option>
                  <option value="launched">🚀 已上线 (launched)</option>
                  <option value="archived">已归档 (archived)</option>
                </select>

                <select
                  value={sortBy}
                  onChange={(e) => {
                    setSortBy(e.target.value);
                    setPage(0);
                  }}
                  className="px-3 py-1.5 rounded-lg bg-[#F8FAFC] border border-slate-200 text-[13px] text-slate-800"
                >
                  <option value="last_seen_at">按最近活跃排序</option>
                  <option value="composite_score">按综合分（机会×适配）</option>
                  <option value="personal_fit_score">按个人适配度排序</option>
                  <option value="total_score">按机会质量分排序</option>
                  <option value="mention_count">按跨源提及次数</option>
                </select>

                <button
                  type="button"
                  onClick={() => {
                    setResonanceOnly((v) => !v);
                    setPage(0);
                  }}
                  className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[13px] font-medium border transition-colors ${
                    resonanceOnly
                      ? "bg-amber-50 text-amber-800 border-amber-300"
                      : "bg-[#F8FAFC] text-slate-600 border-slate-200 hover:text-slate-900"
                  }`}
                >
                  <Flame className="w-3.5 h-3.5" />
                  仅看跨平台共振
                </button>
              </div>
            )}
          </div>
        </div>
      )}

      {error && (
        <div className="p-4 rounded-xl bg-rose-50 border border-rose-200 text-rose-800 text-sm">
          {error}
        </div>
      )}

      {/* Results */}
      {loading ? (
        <div className="py-16 text-center text-sm text-slate-500">正在加载机会库...</div>
      ) : items.length === 0 ? (
        <div className="rounded-2xl bg-white border border-slate-200 p-12 text-center space-y-3">
          <p className="text-sm text-slate-600">没有匹配当前筛选条件的机会记录。</p>
          {activeFilterCount > 0 && (
            <button
              type="button"
              onClick={resetAllFilters}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg bg-slate-100 hover:bg-slate-200 text-[13px] font-medium text-slate-800 transition-colors"
            >
              <RotateCcw className="w-3.5 h-3.5" />
              重置全部筛选条件
            </button>
          )}
        </div>
      ) : viewMode === "cards" ? (
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
          {items.map((opp) => {
            const isHighlighted = highlightedId === opp.id;
            const metaSegments = [
              opp.opportunity_track ? TRACK_TEXT[opp.opportunity_track] : null,
              opp.card_v2_json?.evidence_tier
                ? EVIDENCE_TEXT[opp.card_v2_json.evidence_tier]
                : null,
              opp.card_v2_json?.free_ceiling_verdict
                ? CEILING_TEXT[opp.card_v2_json.free_ceiling_verdict]
                : null,
              opp.category,
              WORKFLOW_STAGE_LABELS[opp.workflow_stage] || opp.workflow_stage,
              formatRelativeTime(opp.last_seen_at),
            ].filter(Boolean);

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
                    <div className="flex flex-wrap items-center gap-1.5">
                      <ScoreBadge score={opp.total_score} />
                      <PersonalFitBadge score={opp.personal_fit_score} size="sm" />
                      {opp.similarity !== undefined && (
                        <span className="text-[13px] tabular-nums px-2 py-0.5 rounded bg-blue-50 text-blue-800 border border-blue-200">
                          {(opp.similarity * 100).toFixed(0)}% 相似
                        </span>
                      )}
                    </div>
                    <div className="flex flex-wrap justify-end gap-1.5">
                      {opp.opportunity_kind && opp.opportunity_kind !== "tool_product" && (
                        <OpportunityKindBadge kind={opp.opportunity_kind} />
                      )}
                      <QuadrantBadge quadrant={opp.quadrant} />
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
                    {metaSegments.join(" · ")}
                  </div>

                  <p className="text-sm text-slate-700 line-clamp-3 leading-relaxed">
                    {opp.card_v2_json?.positioning_contrast || opp.pain_point_summary}
                  </p>

                  {opp.card_v2_json?.cold_start_pack?.search_keywords &&
                    opp.card_v2_json.cold_start_pack.search_keywords.length > 0 && (
                      <div className="flex flex-wrap gap-1.5">
                        {opp.card_v2_json.cold_start_pack.search_keywords
                          .slice(0, 3)
                          .map((kw) => (
                            <span
                              key={kw}
                              className="px-2 py-0.5 rounded bg-[#F1F4F8] text-[13px] font-mono text-slate-700 truncate max-w-[200px]"
                            >
                              {kw}
                            </span>
                          ))}
                      </div>
                    )}

                  {opp.enrichment_json?.revenue_proof?.summary && (
                    <div
                      className={`text-[13px] line-clamp-2 pl-2.5 border-l-2 leading-relaxed ${
                        opp.enrichment_json.revenue_proof.level === "verified_direct"
                          ? "text-emerald-800 border-emerald-600"
                          : opp.enrichment_json.revenue_proof.level === "pricing_plus_traffic"
                          ? "text-blue-800 border-blue-600"
                          : "text-amber-800 border-amber-600"
                      }`}
                    >
                      💰 {opp.enrichment_json.revenue_proof.summary}
                    </div>
                  )}

                  <div className="text-[13px] text-emerald-700 font-medium truncate tabular-nums">
                    变现：{opp.monetization_model}
                  </div>

                  {opp.personal_fit_reason && (
                    <div className="text-[13px] text-indigo-800 line-clamp-2 pl-2.5 border-l-2 border-indigo-500 leading-relaxed">
                      适配：{opp.personal_fit_reason}
                    </div>
                  )}
                </div>

                <div className="pt-3 border-t border-slate-200 flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5">
                    <button
                      type="button"
                      onClick={() => setReasonModal({ opp, mode: "starred" })}
                      className={`inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-[13px] border transition-colors ${
                        opp.user_feedback === "starred"
                          ? "bg-emerald-50 text-emerald-800 border-emerald-300"
                          : "bg-[#F8FAFC] text-slate-600 border-slate-200 hover:bg-slate-100 hover:text-slate-900"
                      }`}
                      title="收藏并标注理由"
                    >
                      <Star className="w-3.5 h-3.5" />
                    </button>
                    <button
                      type="button"
                      onClick={() => setReasonModal({ opp, mode: "dismissed" })}
                      className={`inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-[13px] border transition-colors ${
                        opp.user_feedback === "dismissed"
                          ? "bg-rose-50 text-rose-800 border-rose-300"
                          : "bg-[#F8FAFC] text-slate-500 border-slate-200 hover:bg-slate-100 hover:text-slate-900"
                      }`}
                      title="毙掉并标注理由"
                    >
                      <ThumbsDown className="w-3.5 h-3.5" />
                    </button>
                    <button
                      type="button"
                      onClick={() => handleQuickPatch(opp.id, { workflow_stage: "researching" })}
                      className={`px-2.5 py-1.5 rounded-lg text-[13px] border transition-colors ${
                        opp.workflow_stage === "researching"
                          ? "bg-blue-50 text-blue-800 border-blue-300 font-medium"
                          : "bg-[#F8FAFC] text-slate-700 border-slate-200 hover:bg-slate-100"
                      }`}
                    >
                      🔍 深挖
                    </button>
                  </div>
                  <Link
                    href={`/opportunities/${opp.id}`}
                    onClick={() => handleOpenDetail(opp.id)}
                    className="text-[13px] text-blue-700 hover:text-blue-900 font-semibold transition-colors"
                  >
                    查看详情 →
                  </Link>
                </div>
              </article>
            );
          })}
        </div>
      ) : (
        <div className="rounded-2xl bg-white border border-slate-200 overflow-x-auto shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
          <table className="w-full text-left text-[13px]">
            <thead>
              <tr className="border-b border-slate-200 bg-[#FAFBFC] text-slate-600">
                <th className="p-3.5 font-medium">评分</th>
                <th className="p-3.5 font-medium">机会标题与痛点</th>
                <th className="p-3.5 font-medium">分类 / 来源</th>
                <th className="p-3.5 font-medium">状态</th>
                <th className="p-3.5 font-medium">活跃</th>
                <th className="p-3.5 font-medium text-right">快捷操作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-200/80">
              {items.map((opp) => {
                const isHighlighted = highlightedId === opp.id;
                return (
                  <tr
                    key={opp.id}
                    id={`opp-${opp.id}`}
                    data-opp-id={opp.id}
                    className={`transition-colors ${
                      isHighlighted
                        ? "bg-blue-50 radar-anchor-highlight"
                        : "hover:bg-slate-50"
                    }`}
                  >
                    <td className="p-3.5 align-top space-y-1">
                      <ScoreBadge score={opp.total_score} size="sm" />
                      {opp.personal_fit_score !== null && opp.personal_fit_score !== undefined && (
                        <div>
                          <PersonalFitBadge score={opp.personal_fit_score} size="sm" />
                        </div>
                      )}
                      {opp.quadrant && (
                        <div>
                          <QuadrantBadge quadrant={opp.quadrant} />
                        </div>
                      )}
                    </td>
                    <td className="p-3.5 max-w-md">
                      <Link
                        href={`/opportunities/${opp.id}`}
                        onClick={() => handleOpenDetail(opp.id)}
                        className="font-semibold text-sm text-slate-900 hover:text-blue-700 transition-colors"
                      >
                        {opp.title}
                      </Link>
                      <p className="text-slate-600 line-clamp-2 mt-1">{opp.pain_point_summary}</p>
                    </td>
                    <td className="p-3.5 align-top text-slate-700 space-y-1">
                      <div>{opp.category}</div>
                      <div className="text-slate-500 tabular-nums">
                        {opp.source_platforms.join(", ")} (×{opp.mention_count})
                      </div>
                    </td>
                    <td className="p-3.5 align-top space-y-1">
                      <div>
                        <FeedbackBadge feedback={opp.user_feedback} />
                      </div>
                      <div className="text-slate-600">
                        {WORKFLOW_STAGE_LABELS[opp.workflow_stage] || opp.workflow_stage}
                      </div>
                    </td>
                    <td className="p-3.5 align-top text-slate-500 whitespace-nowrap tabular-nums">
                      {formatRelativeTime(opp.last_seen_at)}
                    </td>
                    <td className="p-3.5 align-top text-right whitespace-nowrap space-x-1.5">
                      <button
                        type="button"
                        onClick={() => setReasonModal({ opp, mode: "starred" })}
                        className="px-2.5 py-1 rounded bg-slate-100 hover:bg-emerald-50 text-slate-700 transition-colors"
                        title="收藏"
                      >
                        ⭐
                      </button>
                      <button
                        type="button"
                        onClick={() => setReasonModal({ opp, mode: "dismissed" })}
                        className="px-2.5 py-1 rounded bg-slate-100 hover:bg-rose-50 text-slate-700 transition-colors"
                        title="毙掉"
                      >
                        👎
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {/* Pagination */}
      {!semanticMode && total > pageSize && (
        <div className="flex items-center justify-between pt-2 text-[13px] text-slate-600">
          <span className="tabular-nums">
            第 {page + 1} / {totalPages} 页（共 {total} 条）
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={page === 0}
              onClick={() => {
                setPage((p) => Math.max(0, p - 1));
                window.scrollTo({ top: 0, behavior: "smooth" });
              }}
              className="px-3.5 py-1.5 rounded-lg bg-white border border-slate-200 disabled:opacity-40 hover:bg-slate-50 text-slate-800 transition-colors"
            >
              上一页
            </button>
            <button
              type="button"
              disabled={page + 1 >= totalPages}
              onClick={() => {
                setPage((p) => p + 1);
                window.scrollTo({ top: 0, behavior: "smooth" });
              }}
              className="px-3.5 py-1.5 rounded-lg bg-white border border-slate-200 disabled:opacity-40 hover:bg-slate-50 text-slate-800 transition-colors"
            >
              下一页
            </button>
          </div>
        </div>
      )}

      {reasonModal && (
        <FeedbackReasonModal
          mode={reasonModal.mode}
          opportunityTitle={reasonModal.opp.title}
          initialTags={reasonModal.opp.feedback_tags}
          initialNotes={reasonModal.opp.user_notes}
          onConfirm={async (tags, notes) => {
            await handleQuickPatch(reasonModal.opp.id, {
              user_feedback: reasonModal.mode,
              feedback_tags: tags,
              user_notes: notes || undefined,
            });
            setReasonModal(null);
          }}
          onSkip={async () => {
            await handleQuickPatch(reasonModal.opp.id, {
              user_feedback: reasonModal.mode,
            });
            setReasonModal(null);
          }}
          onClose={() => setReasonModal(null)}
        />
      )}
    </div>
  );
}

export default function OpportunitiesPage() {
  return (
    <Suspense
      fallback={
        <div className="py-16 text-center text-sm text-slate-400">
          正在加载机会探索器...
        </div>
      }
    >
      <OpportunitiesContent />
    </Suspense>
  );
}
