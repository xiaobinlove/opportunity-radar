"use client";

import { useEffect, useState } from "react";
import { Compass, Plus, Save, UserCheck, X } from "lucide-react";
import { useToast } from "@/components/AppShell";
import { saveFounderProfile } from "@/lib/api";
import type { FounderProfile, FounderProfileResponse } from "@/lib/types";

interface FounderProfilePanelProps {
  initialData: FounderProfileResponse | null;
  onSaved?: (updated: FounderProfileResponse) => void;
}

const DEFAULT_PROFILE: FounderProfile = {
  skills: [],
  channels_assets: [],
  weekly_hours: 15,
  target_mrr_usd: 2000,
  preferred_models: [],
  hard_exclusions: [],
  bio_notes: "",
};

type ArrayFieldKey =
  | "skills"
  | "channels_assets"
  | "preferred_models"
  | "hard_exclusions";

export function FounderProfilePanel({
  initialData,
  onSaved,
}: FounderProfilePanelProps) {
  const { pushToast } = useToast();
  const [profile, setProfile] = useState<FounderProfile>(
    initialData?.profile || DEFAULT_PROFILE
  );
  const [configured, setConfigured] = useState<boolean>(
    Boolean(initialData?.configured)
  );
  const [saving, setSaving] = useState(false);
  const [customInputs, setCustomInputs] = useState<Record<ArrayFieldKey, string>>({
    skills: "",
    channels_assets: "",
    preferred_models: "",
    hard_exclusions: "",
  });

  useEffect(() => {
    if (initialData) {
      setProfile(initialData.profile);
      setConfigured(initialData.configured);
    }
  }, [initialData]);

  const presets = initialData?.presets || {
    skills: [],
    channels_assets: [],
    preferred_models: [],
    hard_exclusions: [],
  };

  const toggleTag = (field: ArrayFieldKey, tag: string) => {
    setProfile((prev) => {
      const exists = prev[field].includes(tag);
      return {
        ...prev,
        [field]: exists
          ? prev[field].filter((item) => item !== tag)
          : [...prev[field], tag],
      };
    });
  };

  const addCustomTag = (field: ArrayFieldKey) => {
    const val = customInputs[field].trim();
    if (!val) return;
    setProfile((prev) => {
      if (prev[field].includes(val)) return prev;
      return { ...prev, [field]: [...prev[field], val] };
    });
    setCustomInputs((prev) => ({ ...prev, [field]: "" }));
  };

  const handleSave = async () => {
    setSaving(true);
    try {
      const updated = await saveFounderProfile(profile);
      setProfile(updated.profile);
      setConfigured(updated.configured);
      onSaved?.(updated);
      pushToast(
        "创始人画像已保存，下轮运行将启用双轴评分（机会质量 × 个人适配度）",
        "success"
      );
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "保存创始人画像失败", "error");
    } finally {
      setSaving(false);
    }
  };

  const renderTagSection = (
    field: ArrayFieldKey,
    title: string,
    hint: string,
    tone: "emerald" | "cyan" | "indigo" | "rose",
    placeholder: string
  ) => {
    const selected = profile[field];
    const presetList = presets[field] || [];
    const customSelected = selected.filter((t) => !presetList.includes(t));

    const activeCls =
      tone === "rose"
        ? "bg-rose-50 text-rose-800 border-rose-300 font-medium"
        : tone === "cyan"
        ? "bg-blue-50 text-blue-800 border-blue-300 font-medium"
        : tone === "indigo"
        ? "bg-indigo-50 text-indigo-800 border-indigo-300 font-medium"
        : "bg-emerald-50 text-emerald-800 border-emerald-300 font-medium";

    return (
      <div className="p-3.5 rounded-xl bg-[#F8FAFC] border border-slate-200 space-y-2.5">
        <div>
          <div className="text-[13px] font-semibold text-slate-900">{title}</div>
          <div className="text-[13px] text-slate-500 mt-0.5">{hint}</div>
        </div>
        <div className="flex flex-wrap gap-1.5">
          {presetList.map((tag) => {
            const isSelected = selected.includes(tag);
            return (
              <button
                key={tag}
                type="button"
                onClick={() => toggleTag(field, tag)}
                className={`px-2.5 py-1 rounded-lg text-[13px] border transition-colors ${
                  isSelected
                    ? activeCls
                    : "bg-white text-slate-600 border-slate-200 hover:border-slate-300 hover:text-slate-900"
                }`}
              >
                {isSelected ? "✓ " : "+ "}
                {tag}
              </button>
            );
          })}
          {customSelected.map((tag) => (
            <button
              key={tag}
              type="button"
              onClick={() => toggleTag(field, tag)}
              className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[13px] border ${activeCls}`}
            >
              <span>{tag}</span>
              <X className="w-3 h-3" />
            </button>
          ))}
        </div>
        <div className="flex gap-1.5 pt-0.5">
          <input
            type="text"
            value={customInputs[field]}
            onChange={(e) =>
              setCustomInputs((prev) => ({ ...prev, [field]: e.target.value }))
            }
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                addCustomTag(field);
              }
            }}
            placeholder={placeholder}
            className="flex-1 px-2.5 py-1.5 rounded-lg bg-white border border-slate-200 text-[13px] text-slate-900 placeholder:text-slate-400 focus:outline-none focus:border-blue-600"
          />
          <button
            type="button"
            onClick={() => addCustomTag(field)}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-white hover:bg-slate-100 border border-slate-200 text-[13px] text-slate-700"
          >
            <Plus className="w-3 h-3" /> 添加
          </button>
        </div>
      </div>
    );
  };

  return (
    <section className="rounded-2xl bg-white border border-slate-200 p-5 space-y-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <Compass className="w-4 h-4 text-indigo-700" />
            <h2 className="text-base font-semibold text-slate-900">
              创始人显式画像（硬约束 · 双轴评分基线）
            </h2>
            {configured ? (
              <span className="inline-flex items-center gap-1 text-[13px] px-2 py-0.5 rounded bg-indigo-50 text-indigo-800 border border-indigo-200">
                <UserCheck className="w-3 h-3" /> 已启用双轴评分
              </span>
            ) : (
              <span className="text-[13px] px-2 py-0.5 rounded bg-slate-100 text-slate-600 border border-slate-200">
                当前使用默认独立开发者基线
              </span>
            )}
          </div>
          <p className="text-[13px] text-slate-600">
            聚焦海外免备案 Web / AI 单点工作流工具站：填好你的技术栈、英文冷启动通道与硬排斥红线后，系统会同步输出「机会质量分」与「个人匹配度」。
          </p>
        </div>
        <button
          type="button"
          disabled={saving}
          onClick={handleSave}
          className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-indigo-700 hover:bg-indigo-800 disabled:opacity-60 text-white font-semibold text-[13px] transition-colors"
        >
          <Save className="w-3.5 h-3.5" />
          <span>{saving ? "保存中..." : "保存创始人画像"}</span>
        </button>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
        {renderTagSection(
          "skills",
          "1. 你的核心技能栈（决定 skill_fit）",
          "选择你 1–2 周能独立上线并维护的技术方向",
          "emerald",
          "输入自定义技能，回车添加..."
        )}
        {renderTagSection(
          "channels_assets",
          "2. 已有分发渠道与冷启动资产（决定 channel_fit）",
          "已有流量或推广能力会显著拉高适配度",
          "cyan",
          "输入已有渠道或受众，回车添加..."
        )}
        {renderTagSection(
          "preferred_models",
          "3. 偏好产品形态与变现方式（决定 interest_fit）",
          "你想重点聚焦的产品载体",
          "indigo",
          "输入偏好载体，回车添加..."
        )}
        {renderTagSection(
          "hard_exclusions",
          "4. 硬排斥方向（初筛拦截 + 打分严控）",
          "命中这些方向的信号会在初筛阶段拦截或强行压低适配分",
          "rose",
          "输入排斥领域或模式，回车添加..."
        )}
      </div>

      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
        <label className="p-3.5 rounded-xl bg-[#F8FAFC] border border-slate-200 space-y-1.5 block">
          <div className="text-[13px] font-semibold text-slate-800">
            每周可投入时间（小时/周）
          </div>
          <input
            type="number"
            min={1}
            max={80}
            value={profile.weekly_hours}
            onChange={(e) =>
              setProfile((p) => ({
                ...p,
                weekly_hours: Math.max(1, Math.min(80, Number(e.target.value) || 1)),
              }))
            }
            className="w-full px-3 py-1.5 rounded-lg bg-white border border-slate-200 text-[13px] tabular-nums text-slate-900 focus:outline-none focus:border-blue-600"
          />
        </label>

        <label className="p-3.5 rounded-xl bg-[#F8FAFC] border border-slate-200 space-y-1.5 block">
          <div className="text-[13px] font-semibold text-slate-800">
            目标月收入（$ MRR）
          </div>
          <input
            type="number"
            min={0}
            step={100}
            value={profile.target_mrr_usd}
            onChange={(e) =>
              setProfile((p) => ({
                ...p,
                target_mrr_usd: Math.max(0, Number(e.target.value) || 0),
              }))
            }
            className="w-full px-3 py-1.5 rounded-lg bg-white border border-slate-200 text-[13px] tabular-nums text-slate-900 focus:outline-none focus:border-blue-600"
          />
        </label>

        <label className="p-3.5 rounded-xl bg-[#F8FAFC] border border-slate-200 space-y-1.5 block">
          <div className="text-[13px] font-semibold text-slate-800">
            补充约束或行业经验（可选）
          </div>
          <input
            type="text"
            value={profile.bio_notes}
            onChange={(e) =>
              setProfile((p) => ({ ...p, bio_notes: e.target.value }))
            }
            placeholder="例如：熟悉 AI 工作流编排、英文读写无障碍、已有 Creem 收款账号"
            className="w-full px-3 py-1.5 rounded-lg bg-white border border-slate-200 text-[13px] text-slate-900 placeholder:text-slate-400 focus:outline-none focus:border-blue-600"
          />
        </label>
      </div>
    </section>
  );
}
