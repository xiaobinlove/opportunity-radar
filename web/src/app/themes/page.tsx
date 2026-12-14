"use client";

import React, { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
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
import { StickyPageHeader } from "@/components/StickyPageHeader";
import {
  fetchThemes,
  formatRelativeTime,
  patchTheme,
  rebuildThemes,
} from "@/lib/api";
import {
  getCurrentRelativeUrl,
  restoreListScrollAnchor,
  saveListReturnContext,
} from "@/lib/navigation";
import type { ProblemTheme, ThemeStatus } from "@/lib/types";

const THEME_STATUS_META: Record<
  ThemeStatus,
  { label: string; cls: string }
> = {
  accelerating: {
    label: "🚀 加速中",
    cls: "bg-amber-50 text-amber-800 border-amber-200",
  },
  emerging: {
    label: "🌱 新首现",
    cls: "bg-blue-50 text-blue-800 border-blue-200",
  },
  validated: {
    label: "⚡ 验证中",
    cls: "bg-emerald-50 text-emerald-800 border-emerald-200",
  },
  archived: {
    label: "已归档",
    cls: "bg-slate-100 text-slate-600 border-slate-200",
  },
};

function ThemesContent() {
  const router = useRouter();
  const searchParams = useSearchParams();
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
  const [highlightedId, setHighlightedId] = useState<string | null>(null);

  const [statusFilter, setStatusFilter] = useState(
    () => searchParams.get("status") || ""
  );
  const [watchedOnly, setWatchedOnly] = useState(
    () => searchParams.get("watched") === "1"
  );
  const [sortBy, setSortBy] = useState(
    () => searchParams.get("sort") || "theme_score"
  );
  const [searchInput, setSearchInput] = useState(
    () => searchParams.get("q") || ""
  );
  const [appliedQuery, setAppliedQuery] = useState(
    () => searchParams.get("q") || ""
  );
  const didSyncRef = useRef(false);

  const canonicalUrl = useMemo(() => {
    const qs = new URLSearchParams();
    if (statusFilter) qs.set("status", statusFilter);
    if (watchedOnly) qs.set("watched", "1");
    if (sortBy && sortBy !== "theme_score") qs.set("sort", sortBy);
    if (appliedQuery.trim()) qs.set("q", appliedQuery.trim());
    const str = qs.toString();
    return str ? `/themes?${str}` : "/themes";
  }, [statusFilter, watchedOnly, sortBy, appliedQuery]);

  useEffect(() => {
    if (!didSyncRef.current) {
      didSyncRef.current = true;
      return;
    }
    if (getCurrentRelativeUrl() !== canonicalUrl) {
      router.replace(canonicalUrl, { scroll: false });
    }
  }, [canonicalUrl, router]);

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

  useEffect(() => {
    if (loading || items.length === 0) return;
    restoreListScrollAnchor(canonicalUrl, (anchorId) => {
      setHighlightedId(anchorId);
      window.setTimeout(() => {
        setHighlightedId((cur) => (cur === anchorId ? null : cur));
      }, 2400);
    });
  }, [loading, items.length, canonicalUrl]);

  const handleOpenDetail = (themeId: string) => {
    saveListReturnContext({
      returnUrl: canonicalUrl,
      returnLabel: "返回需求主题雷达",
      anchorAttr: "data-theme-id",
      anchorId: themeId,
      scrollY: typeof window !== "undefined" ? window.scrollY : 0,
    });
  };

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
          ? "👁️ 已加入 Watchlist：后续有新证据将自动提醒"
          : "已取消关注该主题",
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
      <StickyPageHeader
        title="需求主题雷达 & Watchlist"
        titleIcon={<Layers className="w-6 h-6 text-blue-700 shrink-0" />}
        subtitle="将跨平台、跨时间的同类痛点自动聚合成市场需求主题，用客观证据密度判断升温方向"
        actions={
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={handleRebuild}
              disabled={rebuilding}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-blue-700 hover:bg-blue-800 disabled:opacity-60 text-white font-semibold text-[13px] transition-colors"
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
              className="p-2 rounded-xl bg-white hover:bg-slate-50 border border-slate-200 text-slate-700 transition-colors"
              title="刷新"
            >
              <RefreshCw className={`w-4 h-4 ${loading ? "animate-spin" : ""}`} />
            </button>
          </div>
        }
      />

      {/* KPI Strip */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <div className="rounded-2xl bg-white border border-slate-200 p-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
          <div className="text-[13px] text-slate-600">需求主题总数</div>
          <div className="text-2xl font-bold text-slate-900 mt-1 tabular-nums">
            {summary.total_themes}
          </div>
        </div>
        <div className="rounded-2xl bg-white border border-amber-200 p-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
          <div className="text-[13px] text-amber-800 flex items-center gap-1">
            <Flame className="w-3.5 h-3.5" /> 加速升温中
          </div>
          <div className="text-2xl font-bold text-amber-700 mt-1 tabular-nums">
            {summary.accelerating_count}
          </div>
        </div>
        <div className="rounded-2xl bg-white border border-indigo-200 p-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
          <div className="text-[13px] text-indigo-800 flex items-center gap-1">
            <Eye className="w-3.5 h-3.5" /> Watchlist 订阅
          </div>
          <div className="text-2xl font-bold text-indigo-700 mt-1 tabular-nums">
            {summary.watched_count}
          </div>
        </div>
        <div className="rounded-2xl bg-white border border-emerald-200 p-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
          <div className="text-[13px] text-emerald-800">⚡ 已立项验证</div>
          <div className="text-2xl font-bold text-emerald-700 mt-1 tabular-nums">
            {summary.validated_count}
          </div>
        </div>
      </div>

      {/* Filter Bar */}
      <div className="rounded-2xl bg-white border border-slate-200 p-4 space-y-3 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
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
              className="w-full pl-10 pr-4 py-2 rounded-lg bg-[#F8FAFC] border border-slate-200 text-sm text-slate-900 placeholder:text-slate-400 focus:outline-none focus:border-blue-600"
            />
          </div>
          <button
            type="submit"
            className="px-4 py-2 rounded-lg bg-blue-700 hover:bg-blue-800 text-white font-semibold text-sm transition-colors"
          >
            筛选
          </button>
        </form>

        <div className="flex flex-wrap items-center gap-2.5">
          <select
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            className="px-3 py-1.5 rounded-lg bg-[#F8FAFC] border border-slate-200 text-[13px] text-slate-800"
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
            className="px-3 py-1.5 rounded-lg bg-[#F8FAFC] border border-slate-200 text-[13px] text-slate-800"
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
            className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-[13px] font-medium border transition-colors ${
              watchedOnly
                ? "bg-indigo-50 text-indigo-800 border-indigo-300"
                : "bg-[#F8FAFC] text-slate-600 border-slate-200 hover:text-slate-900"
            }`}
          >
            <Eye className="w-3.5 h-3.5" />
            仅看 Watchlist 关注
          </button>

          <span className="text-[13px] text-slate-500 ml-auto tabular-nums">
            匹配 {total} 个主题
          </span>
        </div>
      </div>

      {error && (
        <div className="p-4 rounded-xl bg-rose-50 border border-rose-200 text-rose-800 text-sm">
          {error}
        </div>
      )}

      {/* Themes Grid */}
      {loading ? (
        <div className="py-16 text-center text-sm text-slate-500">
          正在加载需求主题...
        </div>
      ) : items.length === 0 ? (
        <div className="rounded-2xl bg-white border border-slate-200 p-12 text-center space-y-3">
          <p className="text-sm text-slate-600">
            当前暂无匹配的需求主题。新运行管道会自动聚类入库，你也可以点击右上角「从存量机会聚类归集」。
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {items.map((theme) => {
            const stMeta =
              THEME_STATUS_META[theme.status] || THEME_STATUS_META.emerging;
            const isHighlighted = highlightedId === theme.id;
            return (
              <article
                key={theme.id}
                id={`theme-${theme.id}`}
                data-theme-id={theme.id}
                className={`rounded-2xl bg-white hover:bg-[#FAFBFD] border p-5 flex flex-col justify-between gap-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)] transition-[background-color,border-color] duration-150 ease-out ${
                  isHighlighted
                    ? "border-blue-600 radar-anchor-highlight"
                    : "border-slate-200 hover:border-slate-300"
                }`}
              >
                <div className="space-y-3">
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="px-2.5 py-1 rounded-lg text-[13px] font-bold bg-emerald-50 text-emerald-800 border border-emerald-200 tabular-nums">
                        主题 {theme.theme_score}分
                      </span>
                      <span className="px-2 py-0.5 rounded-md text-[13px] font-semibold bg-blue-50 text-blue-800 border border-blue-200 tabular-nums">
                        证据 {theme.evidence_score}/100
                      </span>
                      <span
                        className={`inline-flex items-center px-2 py-0.5 rounded-md text-[13px] font-medium border ${stMeta.cls}`}
                      >
                        {stMeta.label}
                      </span>
                    </div>

                    <button
                      type="button"
                      onClick={() => handleToggleWatch(theme)}
                      className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[13px] font-medium border transition-colors shrink-0 ${
                        theme.is_watched
                          ? "bg-indigo-50 text-indigo-800 border-indigo-300"
                          : "bg-[#F8FAFC] text-slate-600 border-slate-200 hover:text-slate-900"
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
                    onClick={() => handleOpenDetail(theme.id)}
                    className="block text-base font-semibold text-slate-900 hover:text-blue-700 transition-colors leading-snug"
                  >
                    {theme.title}
                  </Link>

                  <p className="text-sm text-slate-700 line-clamp-2 leading-relaxed">
                    {theme.summary || "跨来源痛点聚类主题"}
                  </p>

                  {/* 4 Hard Evidence Metrics */}
                  <div className="grid grid-cols-4 gap-2 pt-1">
                    <div className="rounded-lg bg-[#F8FAFC] border border-slate-200 p-2 text-center">
                      <div className="text-[13px] text-slate-500">证据条数</div>
                      <div className="text-sm font-bold text-slate-900 tabular-nums mt-0.5">
                        {theme.evidence_count}
                      </div>
                    </div>
                    <div className="rounded-lg bg-[#F8FAFC] border border-slate-200 p-2 text-center">
                      <div className="text-[13px] text-slate-500">独立来源</div>
                      <div className="text-sm font-bold text-blue-700 tabular-nums mt-0.5">
                        {theme.source_platforms.length}
                      </div>
                    </div>
                    <div className="rounded-lg bg-[#F8FAFC] border border-slate-200 p-2 text-center">
                      <div className="text-[13px] text-slate-500">近7日新增</div>
                      <div className="text-sm font-bold text-amber-700 tabular-nums mt-0.5">
                        {theme.recent_7d_count}
                      </div>
                    </div>
                    <div className="rounded-lg bg-[#F8FAFC] border border-slate-200 p-2 text-center">
                      <div className="text-[13px] text-slate-500">付费证据</div>
                      <div className="text-sm font-bold text-emerald-700 tabular-nums mt-0.5">
                        {theme.paid_evidence_count}
                      </div>
                    </div>
                  </div>
                </div>

                <div className="pt-3 border-t border-slate-200 flex items-center justify-between gap-2 text-[13px]">
                  <div className="text-slate-500 truncate">
                    {[
                      theme.category,
                      theme.source_platforms.join(", "),
                      formatRelativeTime(theme.last_seen_at),
                    ]
                      .filter(Boolean)
                      .join(" · ")}
                  </div>
                  <Link
                    href={`/themes/${theme.id}`}
                    onClick={() => handleOpenDetail(theme.id)}
                    className="text-blue-700 hover:text-blue-900 font-semibold shrink-0 transition-colors"
                  >
                    证据链 ({theme.opportunity_count}) →
                  </Link>
                </div>
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
}

export default function ThemesPage() {
  return (
    <Suspense
      fallback={
        <div className="py-16 text-center text-sm text-slate-400">
          正在加载需求主题...
        </div>
      }
    >
      <ThemesContent />
    </Suspense>
  );
}
