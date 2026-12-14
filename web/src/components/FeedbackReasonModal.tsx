"use client";

import React, { useEffect, useState } from "react";
import { Loader2, Star, ThumbsDown, X } from "lucide-react";

export const STAR_REASON_PRESETS = [
  "付费痛点极强",
  "竞品又贵又烂",
  "1周可出MVP",
  "获客路径明确",
  "擅长该赛道",
];

export const DISMISS_REASON_PRESETS = [
  "红海/大厂已做",
  "伪需求/难收钱",
  "开发太重/强牌照",
  "纯外包非产品",
  "不感兴趣赛道",
];

interface FeedbackReasonModalProps {
  mode: "starred" | "dismissed";
  opportunityTitle: string;
  initialTags?: string[];
  initialNotes?: string | null;
  onConfirm: (tags: string[], notes: string) => Promise<void>;
  onSkip: () => Promise<void>;
  onClose: () => void;
}

export function FeedbackReasonModal({
  mode,
  opportunityTitle,
  initialTags,
  initialNotes,
  onConfirm,
  onSkip,
  onClose,
}: FeedbackReasonModalProps) {
  const presets = mode === "starred" ? STAR_REASON_PRESETS : DISMISS_REASON_PRESETS;
  const [selectedTags, setSelectedTags] = useState<string[]>(
    () => (initialTags || []).filter((t) => Boolean(t))
  );
  const [notes, setNotes] = useState(initialNotes || "");
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    const onKeyDown = (evt: KeyboardEvent) => {
      if (evt.key === "Escape" && !submitting) {
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose, submitting]);

  const toggleTag = (tag: string) => {
    setSelectedTags((prev) =>
      prev.includes(tag) ? prev.filter((t) => t !== tag) : [...prev, tag]
    );
  };

  const handleConfirm = async (e: React.FormEvent) => {
    e.preventDefault();
    setSubmitting(true);
    try {
      await onConfirm(selectedTags, notes.trim());
    } finally {
      setSubmitting(false);
    }
  };

  const handleSkip = async () => {
    setSubmitting(true);
    try {
      await onSkip();
    } finally {
      setSubmitting(false);
    }
  };

  const isStar = mode === "starred";

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm p-4">
      <div className="w-full max-w-lg rounded-2xl bg-[#0D1424] border border-slate-700/90 shadow-2xl overflow-hidden">
        <div className="px-5 py-4 border-b border-slate-800 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            {isStar ? (
              <Star className="w-4 h-4 text-emerald-400 fill-emerald-400" />
            ) : (
              <ThumbsDown className="w-4 h-4 text-rose-400" />
            )}
            <h3 className="text-sm font-bold text-white">
              {isStar ? "收藏理由（让 AI 学会你的偏好）" : "毙掉理由（帮助 AI 避坑降分）"}
            </h3>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-1 rounded-lg text-slate-400 hover:text-white hover:bg-slate-800"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <form onSubmit={handleConfirm} className="p-5 space-y-4">
          <div className="text-xs text-slate-400 line-clamp-2">
            目标机会：<span className="text-slate-200 font-medium">{opportunityTitle}</span>
          </div>

          <div className="space-y-2">
            <div className="text-xs font-medium text-slate-300">
              快捷原因标签（可多选，点击即选）
            </div>
            <div className="flex flex-wrap gap-2">
              {presets.map((tag) => {
                const active = selectedTags.includes(tag);
                return (
                  <button
                    key={tag}
                    type="button"
                    onClick={() => toggleTag(tag)}
                    className={`px-3 py-1.5 rounded-full text-xs border transition-colors ${
                      active
                        ? isStar
                          ? "bg-emerald-500/20 border-emerald-500/50 text-emerald-200 font-medium"
                          : "bg-rose-500/20 border-rose-500/50 text-rose-200 font-medium"
                        : "bg-[#070B12] border-slate-800 text-slate-400 hover:border-slate-600 hover:text-slate-200"
                    }`}
                  >
                    {tag}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="space-y-1.5">
            <label className="block text-xs font-medium text-slate-300">
              一句话补充原因（可选，AI 将在相似机会中直接参考）
            </label>
            <textarea
              rows={3}
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              placeholder={
                isStar
                  ? "例如：这个痛点直接关系到商家月费亏损，做 Chrome 轻插件 3 天就能验证"
                  : "例如：Shopify 官方刚内置类似功能，纯套壳很难收到月费"
              }
              className="w-full p-3 rounded-xl bg-[#070B12] border border-slate-800 text-xs text-slate-200 placeholder:text-slate-600 focus:outline-none focus:border-emerald-500"
            />
          </div>

          <div className="pt-2 flex flex-wrap items-center justify-end gap-2">
            <button
              type="button"
              disabled={submitting}
              onClick={handleSkip}
              className="px-3.5 py-2 rounded-xl bg-slate-800 hover:bg-slate-700 text-xs text-slate-300 transition-colors"
            >
              跳过理由直接{isStar ? "收藏" : "毙掉"}
            </button>
            <button
              type="submit"
              disabled={submitting}
              className={`inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-semibold transition-colors ${
                isStar
                  ? "bg-emerald-500 hover:bg-emerald-400 text-slate-950"
                  : "bg-rose-500 hover:bg-rose-400 text-white"
              }`}
            >
              {submitting && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
              <span>保存{isStar ? "收藏" : "毙掉"}与理由</span>
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
