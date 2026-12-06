"use client";

import { useState } from "react";
import {
  Check,
  Copy,
  ExternalLink,
  FileText,
  Globe,
  Layers,
  Loader2,
  Megaphone,
  Search,
  Sparkles,
} from "lucide-react";
import { useToast } from "@/components/AppShell";
import { formatRelativeTime } from "@/lib/api";
import type { LandingPageCopy, OpportunityReport } from "@/lib/types";

type TabKey = "competitors" | "blueprint" | "gtm" | "citations";

export function DeepDiveReportPanel({
  reports,
  deepDiveStatus,
  onTrigger,
  triggering,
}: {
  reports: OpportunityReport[];
  deepDiveStatus: string;
  onTrigger: () => void;
  triggering: boolean;
}) {
  const { pushToast } = useToast();
  const [selectedIdx, setSelectedIdx] = useState(0);
  const [activeTab, setActiveTab] = useState<TabKey>("competitors");
  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  const isRunning = triggering || deepDiveStatus === "queued" || deepDiveStatus === "running";
  const current = reports[selectedIdx] || reports[0] || null;

  const copyText = async (key: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedKey(key);
      pushToast("已复制到剪贴板", "success");
      setTimeout(() => setCopiedKey(null), 1800);
    } catch {
      pushToast("复制失败，请手动选中复制", "error");
    }
  };

  if (!current) {
    return (
      <div className="rounded-2xl bg-gradient-to-br from-[#0F1623] to-[#111B2E] border border-slate-800/90 p-6 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div className="space-y-1.5">
          <div className="inline-flex items-center gap-1.5 text-xs font-semibold text-cyan-300">
            <Sparkles className="w-4 h-4" />
            Deep Dive 联网深挖 Agent
          </div>
          <h3 className="text-base font-semibold text-white">
            尚未生成深度竞品研报与 7 天 MVP 落地包
          </h3>
          <p className="text-xs text-slate-400 max-w-2xl leading-relaxed">
            点击右侧按钮，Agent 将自动联网扫描真实竞品定价与差评、提炼差异化定位、输出 7 天开发蓝图及中英双语冷启动文案（预计耗时 60–90 秒）。
          </p>
        </div>

        <button
          onClick={onTrigger}
          disabled={isRunning}
          className="shrink-0 inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-xl bg-cyan-500 hover:bg-cyan-400 disabled:opacity-60 text-slate-950 font-semibold text-xs transition-colors shadow-lg shadow-cyan-500/15"
        >
          {isRunning ? (
            <>
              <Loader2 className="w-4 h-4 animate-spin" />
              正在联网深挖...
            </>
          ) : (
            <>
              <Search className="w-4 h-4" />
              立即一键深挖
            </>
          )}
        </button>
      </div>
    );
  }

  const verdictCls =
    current.verdict === "强烈建议验证"
      ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/40"
      : current.verdict === "建议放弃"
      ? "bg-rose-500/15 text-rose-300 border-rose-500/40"
      : "bg-amber-500/15 text-amber-300 border-amber-500/40";

  const gtm = current.gtm_assets_json || {};
  const seoKeywords = gtm.seo_keywords || [];

  return (
    <section className="rounded-2xl bg-[#0F1623] border border-cyan-500/25 overflow-hidden">
      {/* Header */}
      <div className="p-5 border-b border-slate-800/80 bg-[#121A2B] space-y-4">
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2.5">
            <span className="inline-flex items-center gap-1.5 text-sm font-semibold text-white">
              <FileText className="w-4 h-4 text-cyan-400" />
              Deep Dive 深度研报
            </span>
            <span className={`px-2.5 py-0.5 rounded-md text-xs font-semibold border ${verdictCls}`}>
              {current.verdict}
            </span>
            {reports.length > 1 ? (
              <select
                value={selectedIdx}
                onChange={(e) => setSelectedIdx(Number(e.target.value))}
                className="px-2 py-0.5 rounded bg-[#090D16] border border-slate-700 text-xs text-slate-200 font-mono"
              >
                {reports.map((r, i) => (
                  <option key={r.id} value={i}>
                    v{r.version} ({formatRelativeTime(r.created_at)})
                  </option>
                ))}
              </select>
            ) : (
              <span className="text-xs font-mono text-slate-400">
                v{current.version} · {formatRelativeTime(current.created_at)}
              </span>
            )}
          </div>

          <div className="flex items-center gap-3 text-xs text-slate-400">
            <span>
              联网引用 <strong className="text-slate-200">{current.citations_json.length}</strong> 条
            </span>
            <span className="font-mono">
              费用 ${Number(current.estimated_cost_usd || 0).toFixed(2)}
            </span>
            <button
              onClick={onTrigger}
              disabled={isRunning}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-cyan-500/15 hover:bg-cyan-500/25 border border-cyan-500/40 text-cyan-300 font-medium disabled:opacity-50 transition-colors"
            >
              {isRunning ? (
                <>
                  <Loader2 className="w-3.5 h-3.5 animate-spin" /> 深挖中...
                </>
              ) : (
                <>
                  <Sparkles className="w-3.5 h-3.5" /> 重新深挖
                </>
              )}
            </button>
          </div>
        </div>

        <p className="text-sm text-slate-200 leading-relaxed bg-[#090D16]/70 border border-slate-800 rounded-xl p-3.5">
          {current.executive_summary}
        </p>

        {/* Tabs */}
        <div className="flex flex-wrap gap-2">
          <TabButton
            active={activeTab === "competitors"}
            onClick={() => setActiveTab("competitors")}
            icon={<Globe className="w-3.5 h-3.5" />}
            label={`竞品矩阵 (${current.competitors_json.length})`}
          />
          <TabButton
            active={activeTab === "blueprint"}
            onClick={() => setActiveTab("blueprint")}
            icon={<Layers className="w-3.5 h-3.5" />}
            label="定位与 7 天 MVP 蓝图"
          />
          <TabButton
            active={activeTab === "gtm"}
            onClick={() => setActiveTab("gtm")}
            icon={<Megaphone className="w-3.5 h-3.5" />}
            label="冷启动执行包 (可一键复制)"
          />
          <TabButton
            active={activeTab === "citations"}
            onClick={() => setActiveTab("citations")}
            icon={<ExternalLink className="w-3.5 h-3.5" />}
            label={`联网证据引用 (${current.citations_json.length})`}
          />
        </div>
      </div>

      {/* Body */}
      <div className="p-5">
        {activeTab === "competitors" && (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {current.competitors_json.length === 0 ? (
              <div className="text-sm text-slate-400">本次未提取到结构化竞品列表。</div>
            ) : (
              current.competitors_json.map((comp, idx) => {
                const isVerifiedUrl = comp.url && comp.url.startsWith("http");
                return (
                  <div
                    key={`${comp.name}-${idx}`}
                    className="rounded-xl bg-[#090D16] border border-slate-800 p-4 space-y-2.5"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <div className="text-sm font-semibold text-white">{comp.name}</div>
                        <div className="text-xs text-emerald-300 font-mono mt-0.5">
                          定价：{comp.pricing || "待验证"}
                        </div>
                      </div>
                      {isVerifiedUrl ? (
                        <a
                          href={comp.url}
                          target="_blank"
                          rel="noreferrer"
                          className="inline-flex items-center gap-1 px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-[11px] text-cyan-300 shrink-0"
                        >
                          官网 <ExternalLink className="w-3 h-3" />
                        </a>
                      ) : (
                        <span className="px-2 py-0.5 rounded bg-amber-500/10 border border-amber-500/30 text-[11px] text-amber-300 shrink-0">
                          URL 待验证
                        </span>
                      )}
                    </div>
                    <div className="text-xs text-slate-300">
                      <span className="text-slate-500">核心功能：</span>
                      {comp.core_features || "—"}
                    </div>
                    <div className="text-xs text-rose-300/90">
                      <span className="text-slate-500">短板/差评：</span>
                      {comp.key_weaknesses || "—"}
                    </div>
                    <div className="text-xs text-cyan-300 pt-1.5 border-t border-slate-800/80">
                      <span className="text-slate-500">我方切入点：</span>
                      {comp.differentiation_angle || "—"}
                    </div>
                  </div>
                );
              })
            )}
          </div>
        )}

        {activeTab === "blueprint" && (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
            <div className="rounded-xl bg-[#090D16] border border-slate-800 p-4 space-y-2">
              <div className="text-xs font-semibold text-emerald-400">
                差异化定位与商业测算
              </div>
              <div className="text-xs text-slate-200 whitespace-pre-wrap leading-relaxed">
                {current.positioning_md}
              </div>
            </div>
            <div className="rounded-xl bg-[#090D16] border border-slate-800 p-4 space-y-2">
              <div className="text-xs font-semibold text-cyan-400">
                7 天 MVP 技术选型与里程碑
              </div>
              <div className="text-xs text-slate-200 whitespace-pre-wrap leading-relaxed">
                {current.mvp_blueprint_md}
              </div>
            </div>
          </div>
        )}

        {activeTab === "gtm" && (
          <div className="space-y-6">
            {/* Landing Pages */}
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
              {gtm.landing_page_zh && (
                <LandingCopyCard
                  title="中文落地页首屏文案"
                  copy={gtm.landing_page_zh}
                  copyKey="lp_zh"
                  copiedKey={copiedKey}
                  onCopy={copyText}
                />
              )}
              {gtm.landing_page_en && (
                <LandingCopyCard
                  title="English Hero Copy"
                  copy={gtm.landing_page_en}
                  copyKey="lp_en"
                  copiedKey={copiedKey}
                  onCopy={copyText}
                />
              )}
            </div>

            {/* Community Posts */}
            {gtm.community_posts && gtm.community_posts.length > 0 && (
              <div className="space-y-3">
                <div className="text-xs font-semibold text-slate-300">
                  社区冷启动 / 需求调研贴草稿
                </div>
                <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
                  {gtm.community_posts.map((post, idx) => {
                    const key = `post_${idx}`;
                    const fullPost = `${post.title}\n\n${post.body}`;
                    return (
                      <div
                        key={key}
                        className="rounded-xl bg-[#090D16] border border-slate-800 p-4 flex flex-col justify-between gap-3"
                      >
                        <div className="space-y-2">
                          <div className="flex items-center justify-between gap-2">
                            <span className="px-2 py-0.5 rounded bg-slate-800 text-[11px] text-cyan-300 font-medium">
                              {post.channel}
                            </span>
                            <CopyButton
                              copied={copiedKey === key}
                              onClick={() => copyText(key, fullPost)}
                            />
                          </div>
                          <div className="text-xs font-semibold text-white">
                            {post.title}
                          </div>
                          <p className="text-xs text-slate-300 whitespace-pre-wrap leading-relaxed">
                            {post.body}
                          </p>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}

            {/* SEO Keywords */}
            {seoKeywords.length > 0 && (
              <div className="rounded-xl bg-[#090D16] border border-slate-800 p-4 space-y-2.5">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold text-slate-300">
                    高意图商店 / SEO 长尾词（{seoKeywords.length} 个）
                  </span>
                  <CopyButton
                    copied={copiedKey === "seo"}
                    onClick={() => copyText("seo", seoKeywords.join("\n"))}
                  />
                </div>
                <div className="flex flex-wrap gap-2">
                  {seoKeywords.map((kw) => (
                    <span
                      key={kw}
                      className="px-2.5 py-1 rounded-md bg-slate-800/90 text-xs text-slate-200 font-mono"
                    >
                      {kw}
                    </span>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}

        {activeTab === "citations" && (
          <div className="space-y-2.5">
            {current.citations_json.length === 0 ? (
              <div className="text-xs text-slate-400">本次深挖未返回外部网页引用。</div>
            ) : (
              current.citations_json.map((c, idx) => (
                <a
                  key={`${c.url}-${idx}`}
                  href={c.url}
                  target="_blank"
                  rel="noreferrer"
                  className="flex items-center justify-between gap-3 p-3 rounded-xl bg-[#090D16] hover:bg-slate-900 border border-slate-800 transition-colors"
                >
                  <div className="min-w-0 space-y-1">
                    <div className="text-xs font-medium text-slate-100 truncate">
                      {c.title}
                    </div>
                    <div className="text-[11px] text-slate-400 truncate">
                      检索词：{c.query} · {c.url}
                    </div>
                  </div>
                  <ExternalLink className="w-3.5 h-3.5 text-cyan-400 shrink-0" />
                </a>
              ))
            )}
          </div>
        )}
      </div>
    </section>
  );
}

function TabButton({
  active,
  onClick,
  icon,
  label,
}: {
  active: boolean;
  onClick: () => void;
  icon: React.ReactNode;
  label: string;
}) {
  return (
    <button
      onClick={onClick}
      className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border transition-colors ${
        active
          ? "bg-cyan-500/20 text-cyan-200 border-cyan-500/40"
          : "bg-[#090D16] text-slate-400 border-slate-800 hover:text-slate-200"
      }`}
    >
      {icon}
      {label}
    </button>
  );
}

function CopyButton({
  copied,
  onClick,
}: {
  copied: boolean;
  onClick: () => void;
}) {
  return (
    <button
      onClick={onClick}
      className="inline-flex items-center gap-1 px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-[11px] text-slate-200 transition-colors"
    >
      {copied ? (
        <>
          <Check className="w-3 h-3 text-emerald-400" /> 已复制
        </>
      ) : (
        <>
          <Copy className="w-3 h-3" /> 复制
        </>
      )}
    </button>
  );
}

function LandingCopyCard({
  title,
  copy,
  copyKey,
  copiedKey,
  onCopy,
}: {
  title: string;
  copy: LandingPageCopy;
  copyKey: string;
  copiedKey: string | null;
  onCopy: (key: string, text: string) => void;
}) {
  const formatted = [
    copy.headline,
    copy.subheadline,
    ...(copy.bullet_points || []).map((b) => `- ${b}`),
    `CTA: ${copy.cta}`,
  ].join("\n");

  return (
    <div className="rounded-xl bg-[#090D16] border border-slate-800 p-4 space-y-2.5">
      <div className="flex items-center justify-between">
        <span className="text-xs font-semibold text-emerald-400">{title}</span>
        <CopyButton copied={copiedKey === copyKey} onClick={() => onCopy(copyKey, formatted)} />
      </div>
      <div className="text-sm font-bold text-white">{copy.headline}</div>
      <div className="text-xs text-slate-300">{copy.subheadline}</div>
      {copy.bullet_points && copy.bullet_points.length > 0 && (
        <ul className="space-y-1 text-xs text-slate-300 list-disc list-inside pt-1">
          {copy.bullet_points.map((b, i) => (
            <li key={i}>{b}</li>
          ))}
        </ul>
      )}
      <div className="pt-1">
        <span className="inline-flex px-3 py-1 rounded-lg bg-emerald-500/20 text-emerald-300 border border-emerald-500/40 text-xs font-semibold">
          {copy.cta}
        </span>
      </div>
    </div>
  );
}
