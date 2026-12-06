"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  Check,
  Copy,
  ExternalLink,
  Eye,
  EyeOff,
  Loader2,
  Newspaper,
  Save,
  Send,
  Sparkles,
  Star,
  TrendingUp,
} from "lucide-react";
import { useToast } from "@/components/AppShell";
import {
  fetchDigests,
  fetchOpportunities,
  formatRelativeTime,
  generateDigest,
  patchDigest,
  publishDigestTelegram,
} from "@/lib/api";
import type { DigestDrafts, DigestEdition, Opportunity } from "@/lib/types";

type ChannelKey = keyof DigestDrafts;

const CHANNEL_TABS: { key: ChannelKey; label: string; hint: string }[] = [
  {
    key: "telegram_html",
    label: "Telegram 频道 (HTML)",
    hint: "仅支持 <b> / <i> / <code> / <a> 标签，用于推送至 TELEGRAM_CHANNEL_ID",
  },
  {
    key: "xiaohongshu_md",
    label: "小红书图文",
    hint: "高共鸣痛点引入 + Top 3 趋势微工具拆解 + 话题标签",
  },
  {
    key: "wechat_md",
    label: "微信公众号",
    hint: "结构化商业深度长文初稿，可直接导入排版工具",
  },
  {
    key: "newsletter_md",
    label: "知识星球 / 邮件周刊",
    hint: "面向付费会员与公开周刊展示墙的完整研判版本",
  },
];

export default function ContentStudioPage() {
  const { pushToast } = useToast();

  const [editions, setEditions] = useState<DigestEdition[]>([]);
  const [hasTelegramChannel, setHasTelegramChannel] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [candidates, setCandidates] = useState<Opportunity[]>([]);
  const [pickedOppIds, setPickedOppIds] = useState<string[]>([]);

  const [days, setDays] = useState(7);
  const [topic, setTopic] = useState("");
  const [loading, setLoading] = useState(true);
  const [generating, setGenerating] = useState(false);
  const [saving, setSaving] = useState(false);
  const [publishingTg, setPublishingTg] = useState(false);
  const [confirmTgOpen, setConfirmTgOpen] = useState(false);

  const [activeTab, setActiveTab] = useState<ChannelKey>("telegram_html");
  const [copiedKey, setCopiedKey] = useState<ChannelKey | null>(null);

  const [editTitle, setEditTitle] = useState("");
  const [editSubtitle, setEditSubtitle] = useState("");
  const [editDrafts, setEditDrafts] = useState<DigestDrafts>({
    telegram_html: "",
    xiaohongshu_md: "",
    wechat_md: "",
    newsletter_md: "",
  });

  const activeEdition = useMemo(
    () => editions.find((e) => e.id === selectedId) || editions[0] || null,
    [editions, selectedId]
  );

  const syncEditorFromEdition = useCallback((ed: DigestEdition | null) => {
    if (!ed) return;
    setEditTitle(ed.title || "");
    setEditSubtitle(ed.subtitle || "");
    setEditDrafts({
      telegram_html: ed.drafts_json?.telegram_html || "",
      xiaohongshu_md: ed.drafts_json?.xiaohongshu_md || "",
      wechat_md: ed.drafts_json?.wechat_md || "",
      newsletter_md: ed.drafts_json?.newsletter_md || "",
    });
    setConfirmTgOpen(false);
  }, []);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [digestsRes, oppsRes] = await Promise.all([
        fetchDigests(20),
        fetchOpportunities({ limit: 30, sort_by: "total_score" }),
      ]);
      setEditions(digestsRes.items);
      setHasTelegramChannel(digestsRes.has_telegram_channel);
      setCandidates(oppsRes.items);
      if (digestsRes.items.length > 0) {
        const first = digestsRes.items[0];
        setSelectedId((prev) =>
          prev && digestsRes.items.some((i) => i.id === prev) ? prev : first.id
        );
      }
    } catch (err) {
      pushToast(
        err instanceof Error ? err.message : "加载出版工坊数据失败",
        "error"
      );
    } finally {
      setLoading(false);
    }
  }, [pushToast]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  useEffect(() => {
    if (activeEdition) {
      syncEditorFromEdition(activeEdition);
    }
  }, [activeEdition, syncEditorFromEdition]);

  const toggleOppSelection = (id: string) => {
    setPickedOppIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
    );
  };

  const selectStarredOpps = () => {
    const starred = candidates
      .filter((o) => o.user_feedback === "starred")
      .map((o) => o.id);
    if (starred.length === 0) {
      pushToast("当前列表中暂无星标商机，已为您留空以自动按高分精选", "info");
      setPickedOppIds([]);
      return;
    }
    setPickedOppIds(starred);
    pushToast(`已选中 ${starred.length} 条星标商机`, "success");
  };

  const handleGenerate = async () => {
    setGenerating(true);
    try {
      const created = await generateDigest({
        days,
        topic: topic.trim() || undefined,
        opportunity_ids: pickedOppIds.length > 0 ? pickedOppIds : undefined,
        max_opportunities: 12,
      });
      setEditions((prev) => [created, ...prev]);
      setSelectedId(created.id);
      syncEditorFromEdition(created);
      pushToast(`已生成周报草稿「${created.edition_key}」（默认未公开）`, "success");
    } catch (err) {
      pushToast(
        err instanceof Error ? err.message : "生成周报草稿失败",
        "error"
      );
    } finally {
      setGenerating(false);
    }
  };

  const handleSave = async () => {
    if (!activeEdition) return;
    setSaving(true);
    try {
      const updated = await patchDigest(activeEdition.id, {
        title: editTitle.trim() || activeEdition.title,
        subtitle: editSubtitle.trim(),
        drafts_json: editDrafts,
      });
      setEditions((prev) => prev.map((e) => (e.id === updated.id ? updated : e)));
      pushToast("草稿与标题修改已保存", "success");
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "保存失败", "error");
    } finally {
      setSaving(false);
    }
  };

  const handleTogglePublic = async () => {
    if (!activeEdition) return;
    const nextPublic = !activeEdition.is_public;
    try {
      const updated = await patchDigest(activeEdition.id, {
        is_public: nextPublic,
      });
      setEditions((prev) => prev.map((e) => (e.id === updated.id ? updated : e)));
      pushToast(
        nextPublic
          ? "已设为公开展示，外部读者可在 /digest 页面阅读本期周报"
          : "已撤回公开展示，转为仅内部草稿",
        "success"
      );
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "切换公开状态失败", "error");
    }
  };

  const handleCopyChannel = async () => {
    const text = editDrafts[activeTab] || "";
    try {
      await navigator.clipboard.writeText(text);
      setCopiedKey(activeTab);
      pushToast("已复制到剪贴板", "success");
      setTimeout(() => setCopiedKey(null), 1800);
    } catch {
      pushToast("复制失败，请手动全选复制", "error");
    }
  };

  const handlePublishTelegram = async () => {
    if (!activeEdition) return;
    setPublishingTg(true);
    try {
      const res = await publishDigestTelegram(
        activeEdition.id,
        editDrafts.telegram_html
      );
      setEditions((prev) =>
        prev.map((e) => (e.id === res.edition.id ? res.edition : e))
      );
      setConfirmTgOpen(false);
      pushToast(
        `已成功发布到 Telegram 频道 (message_id: ${res.delivery.message_id || "ok"})`,
        "success"
      );
    } catch (err) {
      pushToast(
        err instanceof Error ? err.message : "Telegram 频道发布失败",
        "error"
      );
    } finally {
      setPublishingTg(false);
    }
  };

  const activeTabMeta =
    CHANNEL_TABS.find((t) => t.key === activeTab) || CHANNEL_TABS[0];

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <div className="flex items-center gap-2.5">
            <Newspaper className="w-6 h-6 text-emerald-400" />
            <h1 className="text-2xl font-bold tracking-tight text-white">
              情报出版工坊 (Content Studio)
            </h1>
          </div>
          <p className="text-sm text-slate-400 mt-1">
            基于向量语义聚类提炼本周 Top 3 商业趋势，一键生成 4 渠道草稿并在人工审核后发布。
          </p>
        </div>

        <Link
          href="/digest"
          target="_blank"
          className="inline-flex items-center gap-2 px-3.5 py-2 rounded-xl bg-slate-900 border border-slate-700/80 text-xs font-medium text-slate-200 hover:border-emerald-500/40 hover:text-emerald-300 transition-colors self-start"
        >
          <ExternalLink className="w-3.5 h-3.5" />
          <span>预览公开展示墙 (/digest)</span>
        </Link>
      </div>

      {/* Generator Card */}
      <section className="rounded-2xl bg-[#0D1424] border border-slate-800/90 p-5 space-y-4">
        <div className="flex flex-col lg:flex-row lg:items-end gap-4">
          <div className="w-full lg:w-44">
            <label className="block text-xs font-medium text-slate-400 mb-1.5">
              样本回溯窗口
            </label>
            <select
              value={days}
              onChange={(e) => setDays(Number(e.target.value))}
              className="w-full px-3 py-2 rounded-xl bg-[#090D16] border border-slate-700/80 text-sm text-slate-100 focus:outline-none focus:border-emerald-500"
            >
              <option value={7}>最近 7 天（周刊）</option>
              <option value={14}>最近 14 天（双周）</option>
              <option value={30}>最近 30 天（月度精选）</option>
            </select>
          </div>

          <div className="flex-1">
            <label className="block text-xs font-medium text-slate-400 mb-1.5">
              选题焦点（可选）
            </label>
            <input
              type="text"
              value={topic}
              onChange={(e) => setTopic(e.target.value)}
              placeholder="例如：Shopify 合规自动化 / Chrome AI 办公插件 / 独立开发者小微工具"
              className="w-full px-3.5 py-2 rounded-xl bg-[#090D16] border border-slate-700/80 text-sm text-slate-100 placeholder:text-slate-600 focus:outline-none focus:border-emerald-500"
            />
          </div>

          <div className="flex items-center gap-2.5">
            <button
              type="button"
              onClick={selectStarredOpps}
              className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-amber-500/10 border border-amber-500/30 text-xs font-medium text-amber-300 hover:bg-amber-500/20 transition-colors"
            >
              <Star className="w-3.5 h-3.5" />
              <span>选中星标</span>
            </button>

            <button
              type="button"
              onClick={handleGenerate}
              disabled={generating}
              className="inline-flex items-center gap-2 px-4 py-2 rounded-xl bg-emerald-500 hover:bg-emerald-400 disabled:opacity-60 text-slate-950 font-semibold text-sm transition-colors"
            >
              {generating ? (
                <Loader2 className="w-4 h-4 animate-spin" />
              ) : (
                <Sparkles className="w-4 h-4" />
              )}
              <span>{generating ? "聚类与撰写中..." : "生成本周情报周刊"}</span>
            </button>
          </div>
        </div>

        {/* Optional Candidate Picker */}
        {candidates.length > 0 && (
          <div className="pt-2 border-t border-slate-800/70">
            <div className="flex items-center justify-between text-xs text-slate-400 mb-2">
              <span>
                自选入刊商机（已选 {pickedOppIds.length} 条；留空则自动精选近 {days} 天高分与星标样本）
              </span>
              {pickedOppIds.length > 0 && (
                <button
                  type="button"
                  onClick={() => setPickedOppIds([])}
                  className="text-slate-400 hover:text-slate-200 underline"
                >
                  清空自选
                </button>
              )}
            </div>
            <div className="flex flex-wrap gap-2 max-h-28 overflow-y-auto pr-1">
              {candidates.slice(0, 18).map((opp) => {
                const picked = pickedOppIds.includes(opp.id);
                return (
                  <button
                    key={opp.id}
                    type="button"
                    onClick={() => toggleOppSelection(opp.id)}
                    className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-xs border transition-colors ${
                      picked
                        ? "bg-emerald-500/20 border-emerald-500/50 text-emerald-200"
                        : "bg-[#090D16] border-slate-800 text-slate-400 hover:border-slate-600 hover:text-slate-200"
                    }`}
                  >
                    <span className="font-mono text-[11px] text-emerald-400">
                      {opp.total_score}
                    </span>
                    <span className="max-w-[200px] truncate">{opp.title}</span>
                    {opp.user_feedback === "starred" && (
                      <Star className="w-3 h-3 text-amber-400 fill-amber-400" />
                    )}
                  </button>
                );
              })}
            </div>
          </div>
        )}
      </section>

      {loading ? (
        <div className="rounded-2xl bg-[#0D1424] border border-slate-800/80 p-12 flex items-center justify-center text-slate-400 gap-2">
          <Loader2 className="w-5 h-5 animate-spin text-emerald-400" />
          <span>加载周报出版物...</span>
        </div>
      ) : editions.length === 0 ? (
        <div className="rounded-2xl bg-[#0D1424] border border-slate-800/80 p-12 text-center space-y-2">
          <p className="text-slate-300 font-medium">尚未生成任何周报期数</p>
          <p className="text-xs text-slate-500">
            点击上方「生成本周情报周刊」，系统将自动对近 7 天商机做向量聚类并生成 4 渠道草稿。
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
          {/* History List */}
          <aside className="lg:col-span-3 space-y-2.5">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400 px-1">
              历史期数 ({editions.length})
            </h2>
            <div className="space-y-2 max-h-[680px] overflow-y-auto pr-1">
              {editions.map((ed) => {
                const isSelected = activeEdition?.id === ed.id;
                return (
                  <button
                    key={ed.id}
                    type="button"
                    onClick={() => setSelectedId(ed.id)}
                    className={`w-full text-left p-3.5 rounded-xl border transition-all ${
                      isSelected
                        ? "bg-emerald-500/10 border-emerald-500/40"
                        : "bg-[#0D1424] border-slate-800/80 hover:border-slate-700"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-xs font-semibold text-emerald-400">
                        {ed.edition_key}
                      </span>
                      <div className="flex items-center gap-1.5">
                        {ed.is_public ? (
                          <span className="px-1.5 py-0.5 rounded bg-cyan-500/15 text-cyan-300 text-[10px] border border-cyan-500/30">
                            公开中
                          </span>
                        ) : (
                          <span className="px-1.5 py-0.5 rounded bg-slate-800 text-slate-400 text-[10px]">
                            草稿
                          </span>
                        )}
                        {ed.published_telegram_at && (
                          <span className="px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-300 text-[10px]">
                            TG已发
                          </span>
                        )}
                      </div>
                    </div>
                    <div className="text-sm font-medium text-slate-100 mt-1.5 line-clamp-2">
                      {ed.title}
                    </div>
                    <div className="text-[11px] text-slate-500 mt-1.5">
                      {formatRelativeTime(ed.created_at)} ·{" "}
                      {ed.opportunity_ids?.length || 0} 条商机
                    </div>
                  </button>
                );
              })}
            </div>
          </aside>

          {/* Active Edition Editor */}
          {activeEdition && (
            <div className="lg:col-span-9 space-y-5">
              {/* Top Meta & Visibility Control */}
              <div className="rounded-2xl bg-[#0D1424] border border-slate-800/80 p-5 space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-slate-800/80">
                  <div className="flex items-center gap-2.5 text-xs text-slate-400">
                    <span className="px-2 py-0.5 rounded-md bg-emerald-500/15 text-emerald-300 font-mono font-medium">
                      {activeEdition.edition_key}
                    </span>
                    <span>回溯 {activeEdition.period_days} 天</span>
                    <span>·</span>
                    <span>入选 {activeEdition.opportunity_ids?.length || 0} 条机会</span>
                    {activeEdition.published_telegram_at && (
                      <>
                        <span>·</span>
                        <span className="text-emerald-300">
                          TG 频道已发布 ({formatRelativeTime(activeEdition.published_telegram_at)})
                        </span>
                      </>
                    )}
                  </div>

                  <div className="flex items-center gap-2.5">
                    <button
                      type="button"
                      onClick={handleTogglePublic}
                      className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-medium border transition-colors ${
                        activeEdition.is_public
                          ? "bg-cyan-500/15 border-cyan-500/40 text-cyan-200 hover:bg-cyan-500/25"
                          : "bg-slate-900 border-slate-700 text-slate-300 hover:border-slate-500"
                      }`}
                    >
                      {activeEdition.is_public ? (
                        <>
                          <Eye className="w-3.5 h-3.5" />
                          <span>公开页展示中（点击撤回）</span>
                        </>
                      ) : (
                        <>
                          <EyeOff className="w-3.5 h-3.5" />
                          <span>设为公开页展示</span>
                        </>
                      )}
                    </button>

                    <button
                      type="button"
                      onClick={handleSave}
                      disabled={saving}
                      className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-xl bg-emerald-500 hover:bg-emerald-400 disabled:opacity-60 text-slate-950 text-xs font-semibold transition-colors"
                    >
                      {saving ? (
                        <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      ) : (
                        <Save className="w-3.5 h-3.5" />
                      )}
                      <span>保存修改</span>
                    </button>
                  </div>
                </div>

                <div className="grid grid-cols-1 gap-3">
                  <div>
                    <label className="block text-xs text-slate-400 mb-1">
                      周报主标题
                    </label>
                    <input
                      type="text"
                      value={editTitle}
                      onChange={(e) => setEditTitle(e.target.value)}
                      className="w-full px-3.5 py-2 rounded-xl bg-[#090D16] border border-slate-800 text-sm font-medium text-white focus:outline-none focus:border-emerald-500"
                    />
                  </div>
                  <div>
                    <label className="block text-xs text-slate-400 mb-1">
                      导语 / 副标题
                    </label>
                    <input
                      type="text"
                      value={editSubtitle}
                      onChange={(e) => setEditSubtitle(e.target.value)}
                      className="w-full px-3.5 py-2 rounded-xl bg-[#090D16] border border-slate-800 text-sm text-slate-200 focus:outline-none focus:border-emerald-500"
                    />
                  </div>
                </div>
              </div>

              {/* Top 3 Trend Clusters */}
              <div className="space-y-2.5">
                <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-400 px-1">
                  <TrendingUp className="w-4 h-4 text-emerald-400" />
                  <span>Top {activeEdition.clusters_json?.length || 0} 向量语义趋势聚类</span>
                </div>
                <div className="grid grid-cols-1 md:grid-cols-3 gap-3.5">
                  {(activeEdition.clusters_json || []).map((cl) => (
                    <div
                      key={cl.cluster_index}
                      className="rounded-xl bg-[#0D1424] border border-slate-800/80 p-4 space-y-2"
                    >
                      <div className="flex items-center justify-between text-xs">
                        <span className="px-2 py-0.5 rounded bg-slate-800 text-slate-300">
                          #{cl.cluster_index} {cl.category}
                        </span>
                        <span className="font-mono text-emerald-400 font-semibold">
                          均分 {cl.avg_score}
                        </span>
                      </div>
                      <h3 className="text-sm font-semibold text-white">
                        {cl.theme}
                      </h3>
                      <p className="text-xs text-slate-400 leading-relaxed">
                        {cl.summary}
                      </p>
                      {cl.opportunity_titles?.length > 0 && (
                        <div className="pt-1 flex flex-wrap gap-1">
                          {cl.opportunity_titles.slice(0, 3).map((t, i) => (
                            <span
                              key={i}
                              className="px-1.5 py-0.5 rounded bg-[#090D16] border border-slate-800 text-[10px] text-slate-400 truncate max-w-full"
                            >
                              {t}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              </div>

              {/* 4-Channel Draft Tabs */}
              <div className="rounded-2xl bg-[#0D1424] border border-slate-800/80 overflow-hidden">
                <div className="flex flex-wrap border-b border-slate-800/80 bg-[#0A101D] px-3 pt-2.5 gap-1">
                  {CHANNEL_TABS.map((tab) => {
                    const active = activeTab === tab.key;
                    return (
                      <button
                        key={tab.key}
                        type="button"
                        onClick={() => setActiveTab(tab.key)}
                        className={`px-3.5 py-2 text-xs font-medium rounded-t-xl border-b-2 transition-colors ${
                          active
                            ? "border-emerald-400 text-emerald-300 bg-[#0D1424]"
                            : "border-transparent text-slate-400 hover:text-slate-200"
                        }`}
                      >
                        {tab.label}
                      </button>
                    );
                  })}
                </div>

                <div className="p-4 space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-400">
                    <span>{activeTabMeta.hint}</span>
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-[11px] text-slate-500">
                        {(editDrafts[activeTab] || "").length} 字符
                      </span>
                      <button
                        type="button"
                        onClick={handleCopyChannel}
                        className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 transition-colors"
                      >
                        {copiedKey === activeTab ? (
                          <Check className="w-3.5 h-3.5 text-emerald-400" />
                        ) : (
                          <Copy className="w-3.5 h-3.5" />
                        )}
                        <span>{copiedKey === activeTab ? "已复制" : "复制文案"}</span>
                      </button>
                    </div>
                  </div>

                  <textarea
                    rows={14}
                    value={editDrafts[activeTab] || ""}
                    onChange={(e) =>
                      setEditDrafts((prev) => ({
                        ...prev,
                        [activeTab]: e.target.value,
                      }))
                    }
                    className="w-full p-3.5 rounded-xl bg-[#090D16] border border-slate-800 text-sm text-slate-200 font-mono leading-relaxed focus:outline-none focus:border-emerald-500"
                  />

                  {activeTab === "telegram_html" && (
                    <div className="pt-2 border-t border-slate-800/80 space-y-3">
                      <div className="flex flex-wrap items-center justify-between gap-3">
                        <div className="text-xs text-slate-400">
                          {hasTelegramChannel ? (
                            <span className="text-emerald-400">
                              已配置对外频道环境变量 TELEGRAM_CHANNEL_ID（需人工确认后才会发送）
                            </span>
                          ) : (
                            <span className="text-amber-300">
                              尚未配置 TELEGRAM_CHANNEL_ID，请先在 .env 中设置频道 ID 后再发布
                            </span>
                          )}
                        </div>

                        <button
                          type="button"
                          disabled={!hasTelegramChannel || publishingTg}
                          onClick={() => setConfirmTgOpen((v) => !v)}
                          className="inline-flex items-center gap-2 px-4 py-2 rounded-xl bg-sky-500 hover:bg-sky-400 disabled:opacity-40 text-slate-950 font-semibold text-xs transition-colors"
                        >
                          <Send className="w-3.5 h-3.5" />
                          <span>推送到 Telegram 频道</span>
                        </button>
                      </div>

                      {confirmTgOpen && (
                        <div className="rounded-xl bg-sky-950/30 border border-sky-500/40 p-3.5 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                          <div className="text-xs text-sky-100 space-y-0.5">
                            <p className="font-semibold">
                              确认要将当前草稿发送至公开 / 付费 Telegram 频道吗？
                            </p>
                            <p className="text-sky-300/80">
                              发送后频道内订阅用户将立即收到通知，消息无法从用户通知栏撤回。
                            </p>
                          </div>
                          <div className="flex items-center gap-2 shrink-0">
                            <button
                              type="button"
                              onClick={() => setConfirmTgOpen(false)}
                              className="px-3 py-1.5 rounded-lg bg-slate-800 text-xs text-slate-300 hover:bg-slate-700"
                            >
                              取消
                            </button>
                            <button
                              type="button"
                              disabled={publishingTg}
                              onClick={handlePublishTelegram}
                              className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg bg-sky-500 hover:bg-sky-400 text-slate-950 font-semibold text-xs"
                            >
                              {publishingTg && (
                                <Loader2 className="w-3.5 h-3.5 animate-spin" />
                              )}
                              <span>确认发布</span>
                            </button>
                          </div>
                        </div>
                      )}
                    </div>
                  )}
                </div>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
