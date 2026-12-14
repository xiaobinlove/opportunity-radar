"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import {
  ArrowUpRight,
  Calendar,
  Layers,
  Loader2,
  Radar,
  Sparkles,
  TrendingUp,
} from "lucide-react";
import { fetchPublicDigest, formatRelativeTime } from "@/lib/api";
import type { PublicDigestResponse } from "@/lib/types";
import { formatAppVersion } from "@/lib/version";

function NewsletterPreview({ markdown }: { markdown: string }) {
  if (!markdown.trim()) {
    return (
      <p className="text-sm text-slate-400">本期暂未附带长文周刊正文。</p>
    );
  }
  const lines = markdown.split("\n");
  return (
    <div className="space-y-3 text-slate-300 text-sm leading-7">
      {lines.map((rawLine, idx) => {
        const line = rawLine.trimEnd();
        if (!line.trim()) {
          return <div key={idx} className="h-1" />;
        }
        if (line.startsWith("# ")) {
          return (
            <h3 key={idx} className="text-xl font-bold text-white pt-2">
              {line.slice(2)}
            </h3>
          );
        }
        if (line.startsWith("## ")) {
          return (
            <h4
              key={idx}
              className="text-base font-semibold text-emerald-300 pt-3 border-t border-slate-800/80"
            >
              {line.slice(3)}
            </h4>
          );
        }
        if (line.startsWith("### ")) {
          return (
            <h5 key={idx} className="text-sm font-semibold text-white pt-1">
              {line.slice(4)}
            </h5>
          );
        }
        if (line.startsWith("> ")) {
          return (
            <blockquote
              key={idx}
              className="pl-3.5 border-l-2 border-emerald-500/60 text-slate-300 italic"
            >
              {line.slice(2)}
            </blockquote>
          );
        }
        if (line.startsWith("- ") || line.startsWith("  - ")) {
          const clean = line.replace(/^\s*-\s*/, "");
          return (
            <div key={idx} className="flex items-start gap-2 pl-2">
              <span className="mt-2.5 w-1.5 h-1.5 rounded-full bg-emerald-400 shrink-0" />
              <span>{clean.replace(/\*\*/g, "")}</span>
            </div>
          );
        }
        return <p key={idx}>{line.replace(/\*\*/g, "")}</p>;
      })}
    </div>
  );
}

export default function PublicDigestPage() {
  const [data, setData] = useState<PublicDigestResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadDigest = useCallback(async (editionId?: string) => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetchPublicDigest(editionId);
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载公开情报墙失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const params =
      typeof window !== "undefined"
        ? new URLSearchParams(window.location.search)
        : null;
    const initialId = params?.get("edition_id") || undefined;
    void loadDigest(initialId);
  }, [loadDigest]);

  const activeEdition = data?.active_edition || null;
  const editions = data?.editions || [];
  const opportunities = data?.opportunities || [];

  return (
    <div className="min-h-screen flex flex-col">
      {/* Clean Public Header */}
      <header className="border-b border-slate-800/80 bg-[#090E18]/90 backdrop-blur sticky top-0 z-20">
        <div className="max-w-6xl mx-auto px-4 sm:px-6 h-16 flex items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="w-9 h-9 rounded-xl bg-emerald-500/15 border border-emerald-500/30 flex items-center justify-center text-emerald-400">
              <Radar className="w-5 h-5" />
            </div>
            <div>
              <div className="text-[15px] font-bold tracking-tight text-white">
                Opportunity Radar Weekly
              </div>
              <div className="text-[13px] text-slate-400">
                微工具 · 垂直小 SaaS 情报周刊 · {formatAppVersion()}
              </div>
            </div>
          </div>

          <div className="flex items-center gap-3">
            {editions.length > 1 && (
              <select
                value={activeEdition?.id || ""}
                onChange={(e) => void loadDigest(e.target.value)}
                className="px-3 py-1.5 rounded-xl bg-[#0D1424] border border-slate-700/80 text-xs text-slate-200 focus:outline-none focus:border-emerald-500"
              >
                {editions.map((ed) => (
                  <option key={ed.id} value={ed.id}>
                    {ed.edition_key} · {ed.title}
                  </option>
                ))}
              </select>
            )}
            <Link
              href="/studio"
              className="inline-flex items-center gap-1 text-xs text-slate-400 hover:text-emerald-300 transition-colors"
            >
              <span>工坊</span>
              <ArrowUpRight className="w-3.5 h-3.5" />
            </Link>
          </div>
        </div>
      </header>

      <main className="flex-1 max-w-6xl w-full mx-auto px-4 sm:px-6 py-10 space-y-10">
        {loading ? (
          <div className="py-24 flex items-center justify-center gap-2 text-slate-400">
            <Loader2 className="w-5 h-5 animate-spin text-emerald-400" />
            <span>正在加载最新一期公开商业情报...</span>
          </div>
        ) : error ? (
          <div className="rounded-2xl bg-rose-950/30 border border-rose-500/30 p-8 text-center text-rose-200 text-sm">
            {error}
          </div>
        ) : (
          <>
            {/* Hero Section */}
            {activeEdition ? (
              <section className="rounded-3xl bg-gradient-to-br from-[#0E172A] via-[#0B1220] to-[#08151C] border border-emerald-500/25 p-7 sm:p-10 space-y-5 shadow-2xl">
                <div className="flex flex-wrap items-center gap-2.5 text-xs">
                  <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-emerald-500/15 border border-emerald-500/30 text-emerald-300 font-mono font-semibold">
                    <Sparkles className="w-3.5 h-3.5" />
                    {activeEdition.edition_key}
                  </span>
                  <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-slate-800/80 text-slate-300">
                    <Calendar className="w-3.5 h-3.5" />
                    近 {activeEdition.period_days} 天窗口 · 更新于{" "}
                    {formatRelativeTime(activeEdition.updated_at)}
                  </span>
                </div>

                <div className="space-y-2.5 max-w-3xl">
                  <h1 className="text-2xl sm:text-4xl font-bold tracking-tight text-white leading-snug">
                    {activeEdition.title}
                  </h1>
                  {activeEdition.subtitle && (
                    <p className="text-sm sm:text-base text-slate-300 leading-relaxed">
                      {activeEdition.subtitle}
                    </p>
                  )}
                </div>
              </section>
            ) : (
              <section className="rounded-3xl bg-[#0C1322] border border-slate-800 p-8 sm:p-10 text-center space-y-3">
                <h1 className="text-xl sm:text-2xl font-bold text-white">
                  Opportunity Radar 公开商机情报展示墙
                </h1>
                <p className="text-sm text-slate-400 max-w-xl mx-auto">
                  暂未公开发布周报期刊；管理员可在内部「情报出版工坊」生成周报并手动开启公开展示。
                </p>
              </section>
            )}

            {/* Trend Clusters */}
            {activeEdition && activeEdition.clusters_json?.length > 0 && (
              <section className="space-y-4">
                <div className="flex items-center gap-2">
                  <TrendingUp className="w-5 h-5 text-emerald-400" />
                  <h2 className="text-lg font-bold text-white">
                    本期核心趋势聚类
                  </h2>
                </div>
                <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                  {activeEdition.clusters_json.map((cl) => (
                    <div
                      key={cl.cluster_index}
                      className="rounded-2xl bg-[#0C1322] border border-slate-800/90 p-5 space-y-2.5"
                    >
                      <div className="flex items-center justify-between text-xs">
                        <span className="px-2.5 py-0.5 rounded-full bg-slate-800 text-slate-300">
                          #{cl.cluster_index} {cl.category}
                        </span>
                        <span className="font-mono text-emerald-400 font-semibold">
                          均分 {cl.avg_score}/100
                        </span>
                      </div>
                      <h3 className="text-base font-semibold text-white">
                        {cl.theme}
                      </h3>
                      <p className="text-xs text-slate-400 leading-relaxed">
                        {cl.summary}
                      </p>
                    </div>
                  ))}
                </div>
              </section>
            )}

            {/* Newsletter Longform */}
            {activeEdition?.drafts_json?.newsletter_md && (
              <section className="rounded-2xl bg-[#0C1322] border border-slate-800/90 p-6 sm:p-8 space-y-4">
                <div className="flex items-center gap-2 border-b border-slate-800 pb-3">
                  <Layers className="w-5 h-5 text-cyan-400" />
                  <h2 className="text-lg font-bold text-white">
                    周刊深度解读与执行笔记
                  </h2>
                </div>
                <NewsletterPreview
                  markdown={activeEdition.drafts_json.newsletter_md}
                />
              </section>
            )}

            {/* Public Opportunities Wall */}
            <section className="space-y-4">
              <div className="flex items-center justify-between">
                <h2 className="text-lg font-bold text-white">
                  精选公开商机雷达墙 ({opportunities.length})
                </h2>
                <span className="text-xs text-slate-500">
                  仅展示经审核脱敏后的可公开高潜线索
                </span>
              </div>

              {opportunities.length === 0 ? (
                <div className="rounded-2xl bg-[#0C1322] border border-slate-800/80 p-8 text-center text-sm text-slate-400">
                  暂无已勾选公开展示的商机卡片。
                </div>
              ) : (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  {opportunities.map((opp) => (
                    <article
                      key={opp.id}
                      className="rounded-2xl bg-[#0C1322] border border-slate-800/90 hover:border-emerald-500/40 transition-colors p-5 flex flex-col justify-between gap-4"
                    >
                      <div className="space-y-2.5">
                        <div className="flex items-start justify-between gap-3">
                          <span className="px-2.5 py-0.5 rounded-full bg-slate-800 text-slate-300 text-xs">
                            {opp.category}
                          </span>
                          <span className="px-2.5 py-0.5 rounded-full bg-emerald-500/15 border border-emerald-500/30 text-emerald-300 font-mono text-xs font-bold">
                            {opp.total_score} / 100
                          </span>
                        </div>
                        <h3 className="text-base font-semibold text-white">
                          {opp.title}
                        </h3>
                        <p className="text-xs text-slate-400 leading-relaxed">
                          {opp.pain_point_summary}
                        </p>
                      </div>

                      <div className="pt-3 border-t border-slate-800/70 space-y-1.5 text-xs">
                        <div className="text-slate-300">
                          <span className="text-slate-500">目标人群：</span>
                          {opp.target_audience}
                        </div>
                        <div className="text-slate-300">
                          <span className="text-slate-500">变现思路：</span>
                          {opp.monetization_model}
                        </div>
                        <div className="text-emerald-300/90">
                          <span className="text-slate-500">MVP 切入：</span>
                          {opp.mvp_action}
                        </div>
                        <div className="flex flex-wrap items-center gap-1.5 pt-1">
                          {(opp.source_platforms || []).map((plat) => (
                            <span
                              key={plat}
                              className="px-2 py-0.5 rounded bg-[#070B12] border border-slate-800 text-[10px] text-slate-400"
                            >
                              {plat}
                            </span>
                          ))}
                        </div>
                      </div>
                    </article>
                  ))}
                </div>
              )}
            </section>
          </>
        )}
      </main>
    </div>
  );
}
