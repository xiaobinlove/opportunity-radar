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
      <p className="text-sm text-slate-500">本期暂未附带长文周刊正文。</p>
    );
  }
  const lines = markdown.split("\n");
  return (
    <div className="space-y-3 text-slate-700 text-sm leading-7">
      {lines.map((rawLine, idx) => {
        const line = rawLine.trimEnd();
        if (!line.trim()) {
          return <div key={idx} className="h-1" />;
        }
        if (line.startsWith("# ")) {
          return (
            <h3 key={idx} className="text-xl font-bold text-slate-900 pt-2">
              {line.slice(2)}
            </h3>
          );
        }
        if (line.startsWith("## ")) {
          return (
            <h4
              key={idx}
              className="text-base font-semibold text-blue-800 pt-3 border-t border-slate-200"
            >
              {line.slice(3)}
            </h4>
          );
        }
        if (line.startsWith("### ")) {
          return (
            <h5 key={idx} className="text-sm font-semibold text-slate-900 pt-1">
              {line.slice(4)}
            </h5>
          );
        }
        if (line.startsWith("> ")) {
          return (
            <blockquote
              key={idx}
              className="pl-3.5 border-l-2 border-blue-600 text-slate-700 italic"
            >
              {line.slice(2)}
            </blockquote>
          );
        }
        if (line.startsWith("- ") || line.startsWith("  - ")) {
          const clean = line.replace(/^\s*-\s*/, "");
          return (
            <div key={idx} className="flex items-start gap-2 pl-2">
              <span className="mt-2.5 w-1.5 h-1.5 rounded-full bg-blue-600 shrink-0" />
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
    <div className="min-h-screen flex flex-col bg-[#F5F6F8] text-slate-900">
      {/* Clean Public Header */}
      <header className="border-b border-slate-200 bg-white/92 backdrop-blur-md sticky top-0 z-20">
        <div className="max-w-6xl mx-auto px-4 sm:px-6 h-16 flex items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="w-9 h-9 rounded-xl bg-blue-700 text-white flex items-center justify-center shadow-sm">
              <Radar className="w-5 h-5" />
            </div>
            <div>
              <div className="text-[15px] font-bold tracking-tight text-slate-900">
                Opportunity Radar Weekly
              </div>
              <div className="text-[13px] text-slate-500">
                微工具 · 垂直小 SaaS 情报周刊 · {formatAppVersion()}
              </div>
            </div>
          </div>

          <div className="flex items-center gap-3">
            {editions.length > 1 && (
              <select
                value={activeEdition?.id || ""}
                onChange={(e) => void loadDigest(e.target.value)}
                className="px-3 py-1.5 rounded-xl bg-slate-50 border border-slate-200 text-[13px] text-slate-800 focus:outline-none focus:border-blue-600"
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
              className="inline-flex items-center gap-1 text-[13px] font-medium text-slate-600 hover:text-blue-700 transition-colors"
            >
              <span>工坊</span>
              <ArrowUpRight className="w-3.5 h-3.5" />
            </Link>
          </div>
        </div>
      </header>

      <main className="flex-1 max-w-6xl w-full mx-auto px-4 sm:px-6 py-10 space-y-10">
        {loading ? (
          <div className="py-24 flex items-center justify-center gap-2 text-slate-500">
            <Loader2 className="w-5 h-5 animate-spin text-blue-700" />
            <span>正在加载最新一期公开商业情报...</span>
          </div>
        ) : error ? (
          <div className="rounded-2xl bg-rose-50 border border-rose-200 p-8 text-center text-rose-800 text-sm">
            {error}
          </div>
        ) : (
          <>
            {/* Editorial Opening */}
            {activeEdition ? (
              <section className="rounded-3xl bg-white border border-slate-200 p-7 sm:p-10 space-y-5 shadow-sm">
                <div className="flex flex-wrap items-center gap-2.5 text-[13px]">
                  <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-blue-50 border border-blue-200 text-blue-800 font-mono font-semibold">
                    <Sparkles className="w-3.5 h-3.5" />
                    {activeEdition.edition_key}
                  </span>
                  <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-slate-100 text-slate-600">
                    <Calendar className="w-3.5 h-3.5" />
                    近 {activeEdition.period_days} 天窗口 · 更新于{" "}
                    {formatRelativeTime(activeEdition.updated_at)}
                  </span>
                </div>

                <div className="space-y-2.5 max-w-3xl">
                  <h1 className="text-2xl sm:text-4xl font-bold tracking-tight text-slate-900 leading-snug">
                    {activeEdition.title}
                  </h1>
                  {activeEdition.subtitle && (
                    <p className="text-sm sm:text-base text-slate-600 leading-relaxed">
                      {activeEdition.subtitle}
                    </p>
                  )}
                </div>
              </section>
            ) : (
              <section className="rounded-3xl bg-white border border-slate-200 p-8 sm:p-10 text-center space-y-3 shadow-sm">
                <h1 className="text-xl sm:text-2xl font-bold text-slate-900">
                  Opportunity Radar 公开商机情报展示墙
                </h1>
                <p className="text-sm text-slate-600 max-w-xl mx-auto">
                  暂未公开发布周报期刊；管理员可在内部「情报出版工坊」生成周报并手动开启公开展示。
                </p>
              </section>
            )}

            {/* Trend Clusters */}
            {activeEdition && activeEdition.clusters_json?.length > 0 && (
              <section className="space-y-4">
                <div className="flex items-center gap-2">
                  <TrendingUp className="w-5 h-5 text-blue-700" />
                  <h2 className="text-lg font-bold text-slate-900">
                    本期核心趋势聚类
                  </h2>
                </div>
                <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                  {activeEdition.clusters_json.map((cl) => (
                    <div
                      key={cl.cluster_index}
                      className="rounded-2xl bg-white border border-slate-200 p-5 space-y-2.5 shadow-[0_1px_2px_rgba(15,23,42,0.04)]"
                    >
                      <div className="flex items-center justify-between text-[13px]">
                        <span className="px-2.5 py-0.5 rounded-full bg-slate-100 text-slate-700 font-medium">
                          #{cl.cluster_index} {cl.category}
                        </span>
                        <span className="font-mono text-emerald-700 font-semibold tabular-nums">
                          均分 {cl.avg_score}/100
                        </span>
                      </div>
                      <h3 className="text-base font-semibold text-slate-900">
                        {cl.theme}
                      </h3>
                      <p className="text-[13px] text-slate-600 leading-relaxed">
                        {cl.summary}
                      </p>
                    </div>
                  ))}
                </div>
              </section>
            )}

            {/* Newsletter Longform */}
            {activeEdition?.drafts_json?.newsletter_md && (
              <section className="rounded-2xl bg-white border border-slate-200 p-6 sm:p-8 space-y-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
                <div className="flex items-center gap-2 border-b border-slate-200 pb-3">
                  <Layers className="w-5 h-5 text-blue-700" />
                  <h2 className="text-lg font-bold text-slate-900">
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
                <h2 className="text-lg font-bold text-slate-900">
                  精选公开商机雷达墙 ({opportunities.length})
                </h2>
                <span className="text-[13px] text-slate-500">
                  仅展示经审核脱敏后的可公开高潜线索
                </span>
              </div>

              {opportunities.length === 0 ? (
                <div className="rounded-2xl bg-white border border-slate-200 p-8 text-center text-sm text-slate-500">
                  暂无已勾选公开展示的商机卡片。
                </div>
              ) : (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  {opportunities.map((opp) => (
                    <article
                      key={opp.id}
                      className="rounded-2xl bg-white border border-slate-200 hover:border-blue-300 transition-colors p-5 flex flex-col justify-between gap-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)]"
                    >
                      <div className="space-y-2.5">
                        <div className="flex items-start justify-between gap-3">
                          <span className="px-2.5 py-0.5 rounded-full bg-slate-100 text-slate-700 text-[13px] font-medium">
                            {opp.category}
                          </span>
                          <span className="px-2.5 py-0.5 rounded-full bg-emerald-50 border border-emerald-200 text-emerald-800 font-mono text-[13px] font-bold tabular-nums">
                            {opp.total_score} / 100
                          </span>
                        </div>
                        <h3 className="text-base font-semibold text-slate-900">
                          {opp.title}
                        </h3>
                        <p className="text-[13px] text-slate-600 leading-relaxed">
                          {opp.pain_point_summary}
                        </p>
                      </div>

                      <div className="pt-3 border-t border-slate-200 space-y-1.5 text-[13px]">
                        <div className="text-slate-700">
                          <span className="text-slate-500">目标人群：</span>
                          {opp.target_audience}
                        </div>
                        <div className="text-slate-700">
                          <span className="text-slate-500">变现思路：</span>
                          {opp.monetization_model}
                        </div>
                        <div className="text-emerald-700 font-medium">
                          <span className="text-slate-500 font-normal">MVP 切入：</span>
                          {opp.mvp_action}
                        </div>
                        <div className="text-[13px] text-slate-500 pt-1">
                          {(opp.source_platforms || []).join(" · ")}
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
