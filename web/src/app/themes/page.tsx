"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  Eye,
  EyeOff,
  Flame,
  Layers,
  Loader2,
  RefreshCw,
  Search,
  Sparkles,
} from "lucide-react";
import { useToast } from "@/components/AppShell";
import {
  fetchThemes,
  formatRelativeTime,
  patchTheme,
  rebuildThemes,
} from "@/lib/api";
import type { ProblemTheme, ThemeStatus } from "@/lib/types";

const THEME_STATUS_META: Record<
  ThemeStatus,
  { label: string; cls: string }
> = {
  accelerating: {
    label: "🚀 加速中",
    cls: "bg-amber-500/15 text-amber-300 border-amber-500/40",
  },
  emerging: {
    label: "🌱 新首现",
    cls: "bg-cyan-500/15 text-cyan-300 border-cyan-500/40",
  },
  validated: {
    label: "⚡ 验证中",
    cls: "bg-emerald-500/15 text-emerald-300 border-emerald-500/40",
  },
  archived: {
    label: "已归档",
    cls: "bg-slate-800 text-slate-400 border-slate-700",
  },
};

export default function ThemesPage() {
  const { pushToast } = useToast();
  const [items, setItems] = useState<ProblemTheme[]>([]);
  const [total, setTotal] = useState(0);
  const [summary, setSummary] = useState({
    total_themes: 0,
    accelerating_count: 0,
    watched_count: 0,
    validated_count: 0,
  });
  const [loading, setLoading] = useState(true);
  const [rebuilding, setRebuilding] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [statusFilter, setStatusFilter] = useState("");
  const [watchedOnly, setWatchedOnly] = useState(false);
  const [sortBy, setSortBy] = useState("theme_score");
  const [searchInput, setSearchInput] = useState("");
  const [appliedQuery, setAppliedQuery] = useState("");

  const loadThemes = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetchThemes({
        status: statusFilter || undefined,
        watched_only: watchedOnly,
        sort_by: sortBy,
        q: appliedQuery.trim() || undefined,
        limit: 40,
      });
      setItems(res.items);
      setTotal(res.total);
      setSummary(res.summary);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载需求主题失败");
    } finally {
      setLoading(false);
    }
  }, [statusFilter, watchedOnly, sortBy, appliedQuery]);

  useEffect(() => {
    loadThemes();
  }, [loadThemes]);

  const handleToggleWatch = async (theme: ProblemTheme) => {
    try {
      const updated = await patchTheme(theme.id, {
        is_watched: !theme.is_watched,
      });
      setItems((prev) =>
        prev.map((t) => (t.id === theme.id ? updated : t))
      );
      setSummary((prev) => ({
        ...prev,
        watched_count: Math.max(
          0,
          prev.watched_count + (updated.is_watched ? 1 : -1)
        ),
      }));
      pushToast(
        updated.is_watched
          ? `👁️ 已加入 Watchlist：后续有新证据将自动提醒`
          : `已取消关注该主题`,
        "success"
      );
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "更新关注状态失败", "error");
    }
  };

  const handleRebuild = async () => {
    setRebuilding(true);
    try {
      const res = await rebuildThemes(90);
      pushToast(
        `聚类完成：处理 ${res.processed} 条存量机会，新建 ${res.themes_created} 个主题，合并更新 ${res.themes_updated} 个主题`,
        "success"
      );
      await loadThemes();
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "主题聚类失败", "error");
    } finally {
      setRebuilding(false);
    }
  };

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-white flex items-center gap-2">
            <Layers className="w-6 h-6 text-emerald-400" />
            需求主题雷达 & Watchlist
          </h1>
          <p className="text-sm text-slate-400 mt-1">
            将跨平台、跨时间的同类痛点自动聚合成「市场需求主题」，用客观证据密度判断哪些方向正在加速升温
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={handleRebuild}
            disabled={rebuilding}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-cyan-500 hover:bg-cyan-400 disabled:opacity-60 text-slate-950 font-semibold text-xs transition-colors"
          >
            {rebuilding ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            ) : (
              <Sparkles className="w-3.5 h-3.5" />
            )}
            <span>{rebuilding ? "归集中..." : "从存量机会聚类归集"}</span>
          </button>
          <button
            type="button"
            onClick={loadThemes}
            disabled={loading}
            className="p-2 rounded-xl bg-[#0F1623] hover:bg-slate-800 border border-slate-800 text-slate-300"
            title="刷新"
          >
            <RefreshCw className={`w-4 h-4 ${loading ? "animate-spin" : ""}`} />
          </button>
        </div>
      </div>

      {/* KPI Strip */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <div className="rounded-2xl bg-[#0F1623] border border-slate-800/80 p-4">
          <div className="text-xs text-slate-400">需求主题总数</div>
          <div className="text-2xl font-bold text-white mt-1 tabular-nums">
            {summary.total_themes}
          </div>
        </div>
        <div className="rounded-2xl bg-[#0F1623] border border-amber-500/25 p-4">
          <div className="text-xs text-amber-300/90 flex items-center gap-1">
            <Flame className="w-3.5 h-3.5" /> 加速升温中
          </div>
          <div className="text-2xl font-bold text-amber-300 mt-1 tabular-nums">
            {summary.accelerating_count}
          </div>
        </div>
        <div className="rounded-2xl bg-[#0F1623] border border-indigo-500/25 p-4">
          <div className="text-xs text-indigo-300/90 flex items-center gap-1">
            <Eye className="w-3.5 h-3.5" /> Watchlist 订阅
          </div>
          <div className="text-2xl font-bold text-indigo-300 mt-1 tabular-nums">
            {summary.watched_count}
          </div>
        </div>
        <div className="rounded-2xl bg-[#0F1623] border border-emerald-500/25 p-4">
          <div className="text-xs text-emerald-300/90">⚡ 已立项验证</div>
          <div className="text-2xl font-bold text-emerald-300 mt-1 tabular-nums">
            {summary.validated_count}
          </div>
        </div>
      </div>

      {/* Filter Bar */}
      <div className="rounded-2xl bg-[#0F1623] border border-slate-800/80 p-4 space-y-3">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            setAppliedQuery(searchInput);
          }}
          className="flex flex-col sm:flex-row gap-2.5"
        >
          <div className="relative flex-1">
            <Search className="w-4 h-4 text-slate-400 absolute left-3.5 top-1/2 -translate-y-1/2" />
            <input
              type="text"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder="搜索主题名称、痛点综述、平台或关注备注..."
              className="w-full pl-10 pr-4 py-2 rounded-lg bg-[#090D16] border border-slate-800 text-sm text-slate-100 placeholder:text-slate-500 focus:outline-none focus:border-emerald-500/60"
            />
          </div>
          <button
            type="submit"
            className="px-4 py-2 rounded-lg bg-emerald-500 hover:bg-emerald-400 text-slate-950 font-semibold text-sm transition-colors"
          >
            筛选
          </button>
        </form>

        <div className="flex flex-wrap items-center gap-2.5">
          <select
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            className="px-3 py-1.5 rounded-lg bg-[#090D16] border border-slate-800 text-xs text-slate-200"
          >
            <option value="">全部状态</option>
            <option value="accelerating">🚀 加速中</option>
            <option value="emerging">🌱 新首现</option>
            <option value="validated">⚡ 验证中</option>
            <option value="archived">已归档</option>
          </select>

          <select
            value={sortBy}
            onChange={(e) => setSortBy(e.target.value)}
            className="px-3 py-1.5 rounded-lg bg-[#090D16] border border-slate-800 text-xs text-slate-200"
          >
            <option value="theme_score">按主题综合分</option>
            <option value="evidence_score">按客观证据分</option>
            <option value="recent_7d_count">按近 7 日增速</option>
            <option value="evidence_count">按累计证据数</option>
            <option value="last_seen_at">按最近活跃时间</option>
          </select>

          <button
            type="button"
            onClick={() => setWatchedOnly((v) => !v)}
            className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border transition-colors ${
              watchedOnly
                ? "bg-indigo-500/20 text-indigo-200 border-indigo-500/45"
                : "bg-[#090D16] text-slate-400 border-slate-800 hover:text-slate-200"
            }`}
          >
            <Eye className="w-3.5 h-3.5" />
            仅看 Watchlist 关注
          </button>

          <span className="text-xs text-slate-500 ml-auto">
            匹配 {total} 个主题
          </span>
        </div>
      </div>

      {error && (
        <div className="p-4 rounded-xl bg-rose-500/10 border border-rose-500/30 text-rose-200 text-sm">
          {error}
        </div>
      )}

      {/* Themes Grid */}
      {loading ? (
        <div className="py-16 text-center text-sm text-slate-400">
          正在加载需求主题...
        </div>
      ) : items.length === 0 ? (
        <div className="rounded-2xl bg-[#0F1623] border border-slate-800/80 p-12 text-center space-y-3">
          <p className="text-sm text-slate-400">
            当前暂无匹配的需求主题。新运行管道会自动聚类入库，你也可以点击右上角「从存量机会聚类归集」。
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {items.map((theme) => {
            const stMeta =
              THEME_STATUS_META[theme.status] || THEME_STATUS_META.emerging;
            return (
              <div
                key={theme.id}
                className="rounded-2xl bg-[#0F1623] hover:bg-[#131C2E] border border-slate-800/80 hover:border-slate-700 p-5 flex flex-col justify-between gap-4 transition-all"
              >
                <div className="space-y-3">
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="px-2.5 py-1 rounded-lg text-xs font-bold bg-emerald-500/15 text-emerald-300 border border-emerald-500/40 tabular-nums">
                        主题 {theme.theme_score}分
                      </span>
                      <span className="px-2 py-0.5 rounded-md text-xs font-semibold bg-cyan-500/15 text-cyan-300 border border-cyan-500/35 tabular-nums">
                        证据 {theme.evidence_score}/100
                      </span>
                      <span
                        className={`inline-flex items-center px-2 py-0.5 rounded-md text-xs font-medium border ${stMeta.cls}`}
                      >
                        {stMeta.label}
                      </span>
                    </div>

                    <button
                      type="button"
                      onClick={() => handleToggleWatch(theme)}
                      className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-xs font-medium border transition-colors shrink-0 ${
                        theme.is_watched
                          ? "bg-indigo-500/20 text-indigo-200 border-indigo-400/50"
                          : "bg-slate-900 text-slate-400 border-slate-700 hover:text-slate-200"
                      }`}
                    >
                      {theme.is_watched ? (
                        <>
                          <Eye className="w-3.5 h-3.5" /> 已关注
                        </>
                      ) : (
                        <>
                          <EyeOff className="w-3.5 h-3.5" /> 关注
                        </>
                      )}
                    </button>
                  </div>

                  <Link
                    href={`/themes/${theme.id}`}
                    className="block text-base font-semibold text-white hover:text-emerald-300 transition-colors leading-snug"
                  >
                    {theme.title}
                  </Link>

                  <p className="text-xs text-slate-300 line-clamp-2 leading-relaxed">
                    {theme.summary || "跨来源痛点聚类主题"}
                  </p>

                  {/* 4 Hard Evidence Metrics */}
                  <div className="grid grid-cols-4 gap-2 pt-1">
                    <div className="rounded-lg bg-[#090D16] border border-slate-800/80 p-2 text-center">
                      <div className="text-[10px] text-slate-500">证据条数</div>
                      <div className="text-sm font-bold text-slate-100 tabular-nums">
                        {theme.evidence_count}
                      </div>
                    </div>
                    <div className="rounded-lg bg-[#090D16] border border-slate-800/80 p-2 text-center">
                      <div className="text-[10px] text-slate-500">独立来源</div>
                      <div className="text-sm font-bold text-cyan-300 tabular-nums">
                        {theme.source_platforms.length}
                      </div>
                    </div>
                    <div className="rounded-lg bg-[#090D16] border border-slate-800/80 p-2 text-center">
                      <div className="text-[10px] text-slate-500">近7日新增</div>
                      <div className="text-sm font-bold text-amber-300 tabular-nums">
                        {theme.recent_7d_count}
                      </div>
                    </div>
                    <div className="rounded-lg bg-[#090D16] border border-slate-800/80 p-2 text-center">
                      <div className="text-[10px] text-slate-500">付费证据</div>
                      <div className="text-sm font-bold text-emerald-300 tabular-nums">
                        {theme.paid_evidence_count}
                      </div>
                    </div>
                  </div>
                </div>

                <div className="pt-3 border-t border-slate-800/80 flex items-center justify-between gap-2 text-xs">
                  <div className="flex flex-wrap items-center gap-1.5 text-slate-400">
                    <span className="px-2 py-0.5 rounded bg-slate-800 text-slate-300 text-[11px]">
                      {theme.category}
                    </span>
                    {theme.source_platforms.map((p) => (
                      <span
                        key={p}
                        className="px-1.5 py-0.5 rounded bg-[#090D16] border border-slate-800 text-[11px] font-mono text-cyan-300"
                      >
                        {p}
                      </span>
                    ))}
                    <span>· {formatRelativeTime(theme.last_seen_at)}</span>
                  </div>
                  <Link
                    href={`/themes/${theme.id}`}
                    className="text-cyan-400 hover:text-cyan-300 font-medium shrink-0"
                  >
                    证据链 ({theme.opportunity_count}) →
                  </Link>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
