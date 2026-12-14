"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  Flame,
  LayoutGrid,
  List,
  Search,
  Sparkles,
  Star,
  ThumbsDown,
} from "lucide-react";
import { useToast } from "@/components/AppShell";
import { FeedbackReasonModal } from "@/components/FeedbackReasonModal";
import {
  EvidenceTierBadge,
  FeedbackBadge,
  FreeCeilingBadge,
  isResonance,
  PersonalFitBadge,
  QuadrantBadge,
  ResonanceBadge,
  ScoreBadge,
  TrackBadge,
  WorkflowStageBadge,
} from "@/components/ScoreBadge";
import {
  fetchOpportunities,
  formatRelativeTime,
  patchOpportunity,
  semanticSearchOpportunities,
} from "@/lib/api";
import type {
  Opportunity,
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
  // 历史兼容分类
  "微工具/垂直SaaS",
  "浏览器/电商插件",
  "竞品差评平替",
  "开源托管封装",
  "跨市场产品化",
];

const TRACK_TABS: Array<{ value: "" | OpportunityTrack; label: string }> = [
  { value: "", label: "全部轨道" },
  { value: "early_bird", label: "🌱 早鸟新秀" },
  { value: "rising_wave", label: "🌊 起势微赛道" },
  { value: "oss_workflow", label: "⚡ 开源/工作流转网页" },
];

export default function OpportunitiesPage() {
  const { pushToast } = useToast();
  const [items, setItems] = useState<Opportunity[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Filters
  const [searchInput, setSearchInput] = useState("");
  const [appliedQuery, setAppliedQuery] = useState("");
  const [semanticMode, setSemanticMode] = useState(false);
  const [minScore, setMinScore] = useState<string>("");
  const [quadrant, setQuadrant] = useState<string>("");
  const [track, setTrack] = useState<"" | OpportunityTrack>("");
  const [category, setCategory] = useState<string>("");
  const [feedback, setFeedback] = useState<string>("");
  const [workflowStage, setWorkflowStage] = useState<string>("");
  const [resonanceOnly, setResonanceOnly] = useState(false);
  const [sortBy, setSortBy] = useState("last_seen_at");
  const [viewMode, setViewMode] = useState<"cards" | "table">("cards");
  const [page, setPage] = useState(0);
  const [reasonModal, setReasonModal] = useState<{
    opp: Opportunity;
    mode: "starred" | "dismissed";
  } | null>(null);
  const pageSize = 18;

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
          quadrant: quadrant || undefined,
          track: track || undefined,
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
    quadrant,
    track,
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
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-white">机会探索器</h1>
          <p className="text-sm text-slate-400 mt-1">
            支持多维过滤、pgvector 语义检索与一键状态流转（共{" "}
            <span className="font-mono text-slate-200">{total}</span> 条匹配记录）
          </p>
        </div>

        <div className="flex items-center gap-2 bg-[#0F1623] border border-slate-800 rounded-lg p-1 self-start">
          <button
            onClick={() => setViewMode("cards")}
            className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium transition-colors ${
              viewMode === "cards"
                ? "bg-slate-800 text-white"
                : "text-slate-400 hover:text-slate-200"
            }`}
          >
            <LayoutGrid className="w-3.5 h-3.5" /> 卡片
          </button>
          <button
            onClick={() => setViewMode("table")}
            className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium transition-colors ${
              viewMode === "table"
                ? "bg-slate-800 text-white"
                : "text-slate-400 hover:text-slate-200"
            }`}
          >
            <List className="w-3.5 h-3.5" /> 表格
          </button>
        </div>
      </div>

      {/* Track Tabs (Stringers 3-shelf style) */}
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
              className={`px-3.5 py-1.5 rounded-xl text-xs font-medium border transition-colors ${
                active
                  ? "bg-emerald-500/20 text-emerald-200 border-emerald-500/45"
                  : "bg-[#0F1623] text-slate-400 border-slate-800 hover:text-slate-200 hover:border-slate-700"
              }`}
            >
              {tab.label}
            </button>
          );
        })}
      </div>

      {/* Filter Bar */}
      <div className="rounded-2xl bg-[#0F1623] border border-slate-800/80 p-4 space-y-3">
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
              className="w-full pl-10 pr-4 py-2 rounded-lg bg-[#090D16] border border-slate-800 text-sm text-slate-100 placeholder:text-slate-500 focus:outline-none focus:border-emerald-500/60"
            />
          </div>

          <button
            type="button"
            onClick={() => {
              setSemanticMode((v) => !v);
              setPage(0);
            }}
            className={`inline-flex items-center justify-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-medium border transition-colors ${
              semanticMode
                ? "bg-cyan-500/15 text-cyan-300 border-cyan-500/40"
                : "bg-[#090D16] text-slate-300 border-slate-800 hover:border-slate-700"
            }`}
          >
            <Sparkles className="w-3.5 h-3.5" />
            {semanticMode ? "向量语义搜索：开" : "向量语义搜索"}
          </button>

          <button
            type="submit"
            className="px-4 py-2 rounded-lg bg-emerald-500 hover:bg-emerald-400 text-slate-950 font-semibold text-sm transition-colors"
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
              className="px-3 py-1.5 rounded-lg bg-[#090D16] border border-slate-800 text-xs text-slate-200"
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
              className="px-3 py-1.5 rounded-lg bg-[#090D16] border border-slate-800 text-xs text-slate-200"
            >
              <option value="">全部象限（双轴）</option>
              <option value="priority">🎯 双高必做</option>
              <option value="market_only">📈 市场好·适配弱</option>
              <option value="niche_fit">🧩 贴合我·偏小众</option>
              <option value="skip">⏸️ 双低观望</option>
            </select>

            <select
              value={category}
              onChange={(e) => {
                setCategory(e.target.value);
                setPage(0);
              }}
              className="px-3 py-1.5 rounded-lg bg-[#090D16] border border-slate-800 text-xs text-slate-200"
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
              className="px-3 py-1.5 rounded-lg bg-[#090D16] border border-slate-800 text-xs text-slate-200"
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
              className="px-3 py-1.5 rounded-lg bg-[#090D16] border border-slate-800 text-xs text-slate-200"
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
              className="px-3 py-1.5 rounded-lg bg-[#090D16] border border-slate-800 text-xs text-slate-200"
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
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border transition-colors ${
                resonanceOnly
                  ? "bg-amber-500/15 text-amber-300 border-amber-500/40"
                  : "bg-[#090D16] text-slate-400 border-slate-800 hover:text-slate-200"
              }`}
            >
              <Flame className="w-3.5 h-3.5" />
              仅看跨平台共振
            </button>
          </div>
        )}
      </div>

      {error && (
        <div className="p-4 rounded-xl bg-rose-500/10 border border-rose-500/30 text-rose-200 text-sm">
          {error}
        </div>
      )}

      {/* Results */}
      {loading ? (
        <div className="py-16 text-center text-sm text-slate-400">正在加载机会库...</div>
      ) : items.length === 0 ? (
        <div className="rounded-2xl bg-[#0F1623] border border-slate-800/80 p-12 text-center text-sm text-slate-400">
          没有匹配当前筛选条件的机会记录。
        </div>
      ) : viewMode === "cards" ? (
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
          {items.map((opp) => (
            <div
              key={opp.id}
              className="rounded-2xl bg-[#0F1623] hover:bg-[#131C2E] border border-slate-800/80 hover:border-slate-700 p-5 flex flex-col justify-between gap-4 transition-all"
            >
              <div className="space-y-2.5">
                <div className="flex items-start justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <ScoreBadge score={opp.total_score} />
                    <PersonalFitBadge score={opp.personal_fit_score} size="sm" />
                    {opp.similarity !== undefined && (
                      <span className="text-[11px] font-mono px-2 py-0.5 rounded bg-cyan-500/15 text-cyan-300 border border-cyan-500/30">
                        {(opp.similarity * 100).toFixed(0)}% 相似
                      </span>
                    )}
                  </div>
                  <div className="flex flex-wrap justify-end gap-1">
                    <QuadrantBadge quadrant={opp.quadrant} />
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
                  <TrackBadge track={opp.opportunity_track} />
                  {opp.card_v2_json?.evidence_tier && (
                    <EvidenceTierBadge tier={opp.card_v2_json.evidence_tier} />
                  )}
                  {opp.card_v2_json?.free_ceiling_verdict && (
                    <FreeCeilingBadge verdict={opp.card_v2_json.free_ceiling_verdict} />
                  )}
                  <span className="px-2 py-0.5 rounded bg-slate-800 text-slate-300">
                    {opp.category}
                  </span>
                  <WorkflowStageBadge stage={opp.workflow_stage} />
                  <span>· {formatRelativeTime(opp.last_seen_at)}</span>
                </div>

                <p className="text-xs text-slate-300 line-clamp-3 leading-relaxed">
                  {opp.card_v2_json?.positioning_contrast || opp.pain_point_summary}
                </p>

                {opp.card_v2_json?.cold_start_pack?.search_keywords &&
                  opp.card_v2_json.cold_start_pack.search_keywords.length > 0 && (
                    <div className="flex flex-wrap gap-1">
                      {opp.card_v2_json.cold_start_pack.search_keywords
                        .slice(0, 3)
                        .map((kw) => (
                          <span
                            key={kw}
                            className="px-1.5 py-0.5 rounded bg-cyan-500/10 border border-cyan-500/25 text-[10px] font-mono text-cyan-200 truncate max-w-[180px]"
                          >
                            {kw}
                          </span>
                        ))}
                    </div>
                  )}

                {opp.enrichment_json?.revenue_proof?.summary && (
                  <div
                    className={
                      opp.enrichment_json.revenue_proof.level === "verified_direct"
                        ? "text-[11px] text-emerald-200 line-clamp-2 bg-emerald-500/10 border border-emerald-500/30 rounded-lg px-2.5 py-1.5"
                        : opp.enrichment_json.revenue_proof.level === "pricing_plus_traffic"
                        ? "text-[11px] text-cyan-200 line-clamp-2 bg-cyan-500/10 border border-cyan-500/25 rounded-lg px-2.5 py-1.5"
                        : "text-[11px] text-amber-200/90 line-clamp-2 bg-amber-500/5 border border-amber-500/20 rounded-lg px-2.5 py-1.5"
                    }
                  >
                    💰 {opp.enrichment_json.revenue_proof.summary}
                  </div>
                )}
                <div className="text-xs text-emerald-300/90 truncate">
                  变现：{opp.monetization_model}
                </div>
                {opp.personal_fit_reason && (
                  <div className="text-[11px] text-indigo-300/90 line-clamp-2 bg-indigo-500/5 border border-indigo-500/20 rounded-lg px-2.5 py-1.5">
                    适配：{opp.personal_fit_reason}
                  </div>
                )}
              </div>

              <div className="pt-3 border-t border-slate-800/80 flex items-center justify-between gap-1.5">
                <div className="flex items-center gap-1.5">
                  <button
                    onClick={() => setReasonModal({ opp, mode: "starred" })}
                    className={`px-2 py-1 rounded-md text-xs border ${
                      opp.user_feedback === "starred"
                        ? "bg-emerald-500/20 text-emerald-300 border-emerald-500/40"
                        : "bg-slate-800/80 text-slate-300 border-slate-700 hover:bg-slate-800"
                    }`}
                    title="收藏并标注理由"
                  >
                    <Star className="w-3.5 h-3.5" />
                  </button>
                  <button
                    onClick={() => setReasonModal({ opp, mode: "dismissed" })}
                    className={`px-2 py-1 rounded-md text-xs border ${
                      opp.user_feedback === "dismissed"
                        ? "bg-rose-500/20 text-rose-300 border-rose-500/40"
                        : "bg-slate-800/80 text-slate-400 border-slate-700 hover:bg-slate-800"
                    }`}
                    title="毙掉并标注理由"
                  >
                    <ThumbsDown className="w-3.5 h-3.5" />
                  </button>
                  <button
                    onClick={() => handleQuickPatch(opp.id, { workflow_stage: "researching" })}
                    className={`px-2 py-1 rounded-md text-xs border ${
                      opp.workflow_stage === "researching"
                        ? "bg-cyan-500/20 text-cyan-300 border-cyan-500/40"
                        : "bg-slate-800/80 text-slate-300 border-slate-700 hover:bg-slate-800"
                    }`}
                  >
                    🔍 深挖
                  </button>
                </div>
                <Link
                  href={`/opportunities/${opp.id}`}
                  className="text-xs text-cyan-400 hover:text-cyan-300 font-medium"
                >
                  查看详情 →
                </Link>
              </div>
            </div>
          ))}
        </div>
      ) : (
        <div className="rounded-2xl bg-[#0F1623] border border-slate-800/80 overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="border-b border-slate-800 text-slate-400">
                <th className="p-3.5 font-medium">评分</th>
                <th className="p-3.5 font-medium">机会标题与痛点</th>
                <th className="p-3.5 font-medium">分类 / 来源</th>
                <th className="p-3.5 font-medium">状态</th>
                <th className="p-3.5 font-medium">活跃</th>
                <th className="p-3.5 font-medium text-right">快捷操作</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/60">
              {items.map((opp) => (
                <tr key={opp.id} className="hover:bg-slate-800/30">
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
                      className="font-semibold text-sm text-white hover:text-emerald-300"
                    >
                      {opp.title}
                    </Link>
                    <p className="text-slate-400 line-clamp-2 mt-1">{opp.pain_point_summary}</p>
                  </td>
                  <td className="p-3.5 align-top text-slate-300 space-y-1">
                    <div>{opp.category}</div>
                    <div className="text-slate-400">
                      {opp.source_platforms.join(", ")} (×{opp.mention_count})
                    </div>
                  </td>
                  <td className="p-3.5 align-top space-y-1">
                    <div>
                      <FeedbackBadge feedback={opp.user_feedback} />
                    </div>
                    <div>
                      <WorkflowStageBadge stage={opp.workflow_stage} />
                    </div>
                  </td>
                  <td className="p-3.5 align-top text-slate-400 whitespace-nowrap">
                    {formatRelativeTime(opp.last_seen_at)}
                  </td>
                  <td className="p-3.5 align-top text-right whitespace-nowrap space-x-1.5">
                    <button
                      onClick={() => setReasonModal({ opp, mode: "starred" })}
                      className="px-2 py-1 rounded bg-slate-800 hover:bg-emerald-500/20 text-slate-200"
                    >
                      ⭐
                    </button>
                    <button
                      onClick={() => setReasonModal({ opp, mode: "dismissed" })}
                      className="px-2 py-1 rounded bg-slate-800 hover:bg-rose-500/20 text-slate-200"
                    >
                      👎
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Pagination */}
      {!semanticMode && total > pageSize && (
        <div className="flex items-center justify-between pt-2 text-xs text-slate-400">
          <span>
            第 {page + 1} / {totalPages} 页（共 {total} 条）
          </span>
          <div className="flex items-center gap-2">
            <button
              disabled={page === 0}
              onClick={() => setPage((p) => Math.max(0, p - 1))}
              className="px-3 py-1.5 rounded-lg bg-[#0F1623] border border-slate-800 disabled:opacity-40 hover:bg-slate-800 text-slate-200"
            >
              上一页
            </button>
            <button
              disabled={page + 1 >= totalPages}
              onClick={() => setPage((p) => p + 1)}
              className="px-3 py-1.5 rounded-lg bg-[#0F1623] border border-slate-800 disabled:opacity-40 hover:bg-slate-800 text-slate-200"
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
