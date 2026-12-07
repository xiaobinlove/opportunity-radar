"use client";

import React, { useEffect, useState } from "react";
import {
  AlertCircle,
  CheckCircle2,
  Cpu,
  FlaskConical,
  Loader2,
  RefreshCw,
  Save,
  Sparkles,
} from "lucide-react";
import { useToast } from "@/components/AppShell";
import {
  fetchLlmConfig,
  fetchOpenAiProxyModels,
  testLlmConnection,
  updateLlmConfig,
} from "@/lib/api";
import type {
  LlmConfigStatus,
  LlmPreset,
  LlmProviderType,
  LlmTestResult,
  OpenAiWireApiType,
  ReasoningEffortType,
} from "@/lib/types";

interface LlmSettingsPanelProps {
  initialConfig?: LlmConfigStatus | null;
  onSaved?: (cfg: LlmConfigStatus) => void;
}

const EFFORT_OPTIONS: { value: ReasoningEffortType; label: string }[] = [
  { value: "none", label: "none（关闭思考）" },
  { value: "low", label: "low（轻量思考·快稳）" },
  { value: "medium", label: "medium（均衡思考）" },
  { value: "high", label: "high（深度推理）" },
  { value: "max", label: "max（最强推理）" },
];

const MODEL_SUGGESTIONS: Record<LlmProviderType, string[]> = {
  gemini: [
    "gemini-4-hydrogen",
    "gemini-4-neon",
    "gemini-4-carbon",
    "gemini-3.8-flash",
    "gemini-3.5-flash-lite",
  ],
  openai_compatible: [
    "gpt-6.2-sol",
    "gpt-6.2-astra",
    "gpt-6.1-terra",
    "gpt-6.1-sol",
    "gpt-6-sol",
    "gpt-6-astra",
  ],
  deepseek: ["deepseek-chat", "deepseek-reasoner"],
  auto: ["gemini-4-hydrogen", "gemini-4-neon", "gpt-6.2-sol", "gpt-6.2-astra"],
};

export function LlmSettingsPanel({
  initialConfig,
  onSaved,
}: LlmSettingsPanelProps) {
  const { pushToast } = useToast();
  const [configData, setConfigData] = useState<LlmConfigStatus | null>(
    initialConfig || null
  );
  const [loading, setLoading] = useState(!initialConfig);
  const [saving, setSaving] = useState(false);

  const [provider, setProvider] = useState<LlmProviderType>("gemini");
  const [triageModel, setTriageModel] = useState("gemini-4-hydrogen");
  const [scorerModel, setScorerModel] = useState("gemini-4-neon");
  const [triageEffort, setTriageEffort] = useState<ReasoningEffortType>("low");
  const [scorerEffort, setScorerEffort] =
    useState<ReasoningEffortType>("medium");
  const [wireApi, setWireApi] = useState<OpenAiWireApiType>("responses");

  const [proxyModels, setProxyModels] = useState<string[]>([]);
  const [loadingModels, setLoadingModels] = useState(false);

  const [testingTarget, setTestingTarget] = useState<
    "triage" | "scorer" | null
  >(null);
  const [testResult, setTestResult] = useState<LlmTestResult | null>(null);

  const hydrateForm = (cfg: LlmConfigStatus) => {
    setConfigData(cfg);
    setProvider(cfg.llm_provider);
    setTriageModel(cfg.llm_triage_model);
    setScorerModel(cfg.llm_scorer_model);
    setTriageEffort(cfg.llm_triage_reasoning_effort);
    setScorerEffort(cfg.llm_scorer_reasoning_effort);
    setWireApi(cfg.openai_wire_api || "responses");
  };

  useEffect(() => {
    if (initialConfig) {
      hydrateForm(initialConfig);
      setLoading(false);
      return;
    }
    let active = true;
    fetchLlmConfig()
      .then((res) => {
        if (active) hydrateForm(res);
      })
      .catch((err) => {
        if (active) {
          pushToast(
            err instanceof Error ? err.message : "加载 AI 模型配置失败",
            "error"
          );
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [initialConfig, pushToast]);

  const applyPreset = (preset: LlmPreset) => {
    setProvider(preset.llm_provider);
    setTriageModel(preset.llm_triage_model);
    setScorerModel(preset.llm_scorer_model);
    setTriageEffort(preset.llm_triage_reasoning_effort);
    setScorerEffort(preset.llm_scorer_reasoning_effort);
    if (preset.openai_wire_api) {
      setWireApi(preset.openai_wire_api);
    }
    setTestResult(null);
  };

  const handleLoadProxyModels = async () => {
    setLoadingModels(true);
    try {
      const res = await fetchOpenAiProxyModels();
      setProxyModels(res.models);
      pushToast(`已从 OpenAI 中转站拉取 ${res.total} 个可用模型`, "success");
    } catch (err) {
      pushToast(
        err instanceof Error ? err.message : "拉取中转站模型失败",
        "error"
      );
    } finally {
      setLoadingModels(false);
    }
  };

  const handleTest = async (which: "triage" | "scorer") => {
    const model = which === "triage" ? triageModel.trim() : scorerModel.trim();
    const effort = which === "triage" ? triageEffort : scorerEffort;
    if (!model) {
      pushToast("请先填写模型名称", "error");
      return;
    }
    setTestingTarget(which);
    setTestResult(null);
    try {
      const res = await testLlmConnection({
        llm_provider: provider,
        model,
        reasoning_effort: effort,
        openai_wire_api: wireApi,
      });
      setTestResult(res);
      if (res.ok) {
        pushToast(`✅ ${res.model} 连通测试成功（${res.latency_ms}ms）`, "success");
      } else {
        pushToast(`⚠️ ${res.model} 测试失败：${res.error || "未知错误"}`, "error");
      }
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "测试请求失败", "error");
    } finally {
      setTestingTarget(null);
    }
  };

  const handleSave = async () => {
    if (!triageModel.trim() || !scorerModel.trim()) {
      pushToast("初筛模型和深评模型均不能为空", "error");
      return;
    }
    setSaving(true);
    try {
      const updated = await updateLlmConfig({
        llm_provider: provider,
        llm_triage_model: triageModel.trim(),
        llm_scorer_model: scorerModel.trim(),
        llm_triage_reasoning_effort: triageEffort,
        llm_scorer_reasoning_effort: scorerEffort,
        openai_wire_api: wireApi,
      });
      hydrateForm(updated);
      if (typeof window !== "undefined") {
        window.dispatchEvent(
          new CustomEvent("radar:llm-updated", { detail: updated })
        );
      }
      pushToast(
        `已切换 AI 引擎：${updated.llm_triage_model}（初筛）/ ${updated.llm_scorer_model}（深评）`,
        "success"
      );
      onSaved?.(updated);
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "保存模型设置失败", "error");
    } finally {
      setSaving(false);
    }
  };

  if (loading) {
    return (
      <div className="rounded-2xl bg-[#0F1623] border border-slate-800/80 p-5 flex items-center gap-2 text-xs text-slate-400">
        <Loader2 className="w-4 h-4 animate-spin text-emerald-400" />
        <span>正在读取 AI 模型引擎配置...</span>
      </div>
    );
  }

  const providerBadges = [
    {
      key: "gemini" as LlmProviderType,
      name: "Gemini 官方",
      ok: Boolean(configData?.providers?.gemini?.configured),
    },
    {
      key: "openai_compatible" as LlmProviderType,
      name: "ChatGPT 中转站",
      ok: Boolean(configData?.providers?.openai_compatible?.configured),
    },
    {
      key: "deepseek" as LlmProviderType,
      name: "DeepSeek 官方",
      ok: Boolean(configData?.providers?.deepseek?.configured),
    },
  ];

  const availableChips =
    provider === "openai_compatible" && proxyModels.length > 0
      ? proxyModels
      : MODEL_SUGGESTIONS[provider] || MODEL_SUGGESTIONS.gemini;

  return (
    <section className="rounded-2xl bg-[#0F1623] border border-slate-800/80 p-5 space-y-5">
      {/* Header */}
      <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3 pb-4 border-b border-slate-800/80">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <Cpu className="w-4 h-4 text-emerald-400" />
            <h2 className="text-base font-semibold text-white">
              AI 模型引擎切换
            </h2>
            <span className="px-2 py-0.5 rounded-full text-[11px] font-mono bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
              当前生效：{configData?.llm_triage_model} / {configData?.llm_scorer_model}
            </span>
          </div>
          <p className="text-xs text-slate-400">
            支持在 Gemini 4 与 ChatGPT 中转站（Responses API）间一键热切换，保存后即时生效并写入数据库。
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {providerBadges.map((b) => (
            <span
              key={b.key}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[11px] border ${
                b.ok
                  ? "bg-slate-900/90 border-slate-700 text-slate-200"
                  : "bg-slate-950/60 border-slate-800/80 text-slate-500"
              }`}
            >
              <span
                className={`w-1.5 h-1.5 rounded-full ${
                  b.ok ? "bg-emerald-400" : "bg-slate-600"
                }`}
              />
              {b.name}：{b.ok ? "已配置" : "未配置"}
            </span>
          ))}
        </div>
      </div>

      {/* Presets */}
      {configData?.presets && configData.presets.length > 0 && (
        <div className="space-y-2">
          <div className="text-xs font-medium text-slate-300 flex items-center gap-1.5">
            <Sparkles className="w-3.5 h-3.5 text-amber-400" />
            <span>一键方案预设</span>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-2.5">
            {configData.presets.map((preset) => {
              const isSelected =
                provider === preset.llm_provider &&
                triageModel === preset.llm_triage_model &&
                scorerModel === preset.llm_scorer_model;
              const isConfigured =
                preset.llm_provider === "gemini"
                  ? configData.providers.gemini.configured
                  : preset.llm_provider === "openai_compatible"
                  ? configData.providers.openai_compatible.configured
                  : preset.llm_provider === "deepseek"
                  ? configData.providers.deepseek.configured
                  : true;
              return (
                <button
                  key={preset.id}
                  type="button"
                  disabled={!isConfigured}
                  onClick={() => applyPreset(preset)}
                  className={`p-3 rounded-xl border text-left transition-all ${
                    isSelected
                      ? "bg-emerald-500/15 border-emerald-500/50 text-emerald-100"
                      : isConfigured
                      ? "bg-slate-950/60 border-slate-800 hover:border-slate-700 text-slate-200"
                      : "bg-slate-950/30 border-slate-800/50 text-slate-500 opacity-60 cursor-not-allowed"
                  }`}
                >
                  <div className="text-xs font-semibold">{preset.name}</div>
                  <div className="text-[11px] text-slate-400 mt-1 line-clamp-2">
                    {preset.description}
                  </div>
                </button>
              );
            })}
          </div>
        </div>
      )}

      {/* Detail Config */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4 p-4 rounded-xl bg-slate-950/60 border border-slate-800/80">
        {/* Provider & Wire API */}
        <div className="space-y-3">
          <div>
            <label className="block text-xs text-slate-400 mb-1.5">
              模型提供方（Provider）
            </label>
            <select
              value={provider}
              onChange={(e) => {
                const next = e.target.value as LlmProviderType;
                setProvider(next);
                setTestResult(null);
              }}
              className="w-full px-3 py-2 rounded-lg bg-[#0F1623] border border-slate-700 text-xs text-white focus:outline-none focus:border-emerald-500/60"
            >
              <option value="gemini">Google Gemini 官方 (gemini)</option>
              <option value="openai_compatible">
                ChatGPT 中转站 ({configData?.openai_base_url || "openai_compatible"})
              </option>
              <option value="deepseek">DeepSeek 官方 (deepseek)</option>
            </select>
          </div>

          {provider === "openai_compatible" && (
            <div className="space-y-2">
              <label className="block text-xs text-slate-400">
                中转站接口协议（Wire API）
              </label>
              <div className="grid grid-cols-2 gap-2">
                {(
                  [
                    { id: "responses", label: "Responses API" },
                    { id: "chat_completions", label: "Chat Completions" },
                  ] as { id: OpenAiWireApiType; label: string }[]
                ).map((w) => (
                  <button
                    key={w.id}
                    type="button"
                    onClick={() => setWireApi(w.id)}
                    className={`px-2.5 py-1.5 rounded-lg text-[11px] font-medium border ${
                      wireApi === w.id
                        ? "bg-cyan-500/20 border-cyan-500/50 text-cyan-200"
                        : "bg-[#0F1623] border-slate-800 text-slate-400 hover:text-slate-200"
                    }`}
                  >
                    {w.label}
                  </button>
                ))}
              </div>
              <button
                type="button"
                onClick={handleLoadProxyModels}
                disabled={loadingModels}
                className="w-full inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-lg bg-slate-900 hover:bg-slate-800 border border-slate-700 text-[11px] text-cyan-300"
              >
                <RefreshCw
                  className={`w-3 h-3 ${loadingModels ? "animate-spin" : ""}`}
                />
                <span>拉取中转站 /v1/models 实时列表</span>
              </button>
            </div>
          )}
        </div>

        {/* Triage Model */}
        <div className="space-y-3">
          <div>
            <div className="flex items-center justify-between mb-1.5">
              <label className="text-xs text-slate-400">
                阶段 1 初筛模型（Triage）
              </label>
              <button
                type="button"
                onClick={() => handleTest("triage")}
                disabled={testingTarget !== null}
                className="inline-flex items-center gap-1 text-[11px] text-cyan-300 hover:text-cyan-200 disabled:opacity-50"
              >
                {testingTarget === "triage" ? (
                  <Loader2 className="w-3 h-3 animate-spin" />
                ) : (
                  <FlaskConical className="w-3 h-3" />
                )}
                <span>测试连通</span>
              </button>
            </div>
            <input
              type="text"
              value={triageModel}
              onChange={(e) => setTriageModel(e.target.value)}
              placeholder="例如: gpt-6.2-sol 或 gemini-4-hydrogen"
              className="w-full px-3 py-2 rounded-lg bg-[#0F1623] border border-slate-700 text-xs font-mono text-white focus:outline-none focus:border-emerald-500/60"
            />
          </div>

          <div>
            <label className="block text-xs text-slate-400 mb-1.5">
              初筛思考强度
            </label>
            <select
              value={triageEffort}
              onChange={(e) =>
                setTriageEffort(e.target.value as ReasoningEffortType)
              }
              className="w-full px-3 py-2 rounded-lg bg-[#0F1623] border border-slate-700 text-xs text-slate-200 focus:outline-none focus:border-emerald-500/60"
            >
              {EFFORT_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>

          <div className="flex flex-wrap gap-1.5">
            {availableChips.slice(0, 6).map((m) => (
              <button
                key={`t-${m}`}
                type="button"
                onClick={() => setTriageModel(m)}
                className={`px-2 py-0.5 rounded text-[11px] font-mono border ${
                  triageModel === m
                    ? "bg-emerald-500/20 border-emerald-500/40 text-emerald-200"
                    : "bg-[#0F1623] border-slate-800 text-slate-400 hover:text-slate-200"
                }`}
              >
                {m}
              </button>
            ))}
          </div>
        </div>

        {/* Scorer Model */}
        <div className="space-y-3">
          <div>
            <div className="flex items-center justify-between mb-1.5">
              <label className="text-xs text-slate-400">
                阶段 2 深评 / 研报模型（Scorer）
              </label>
              <button
                type="button"
                onClick={() => handleTest("scorer")}
                disabled={testingTarget !== null}
                className="inline-flex items-center gap-1 text-[11px] text-cyan-300 hover:text-cyan-200 disabled:opacity-50"
              >
                {testingTarget === "scorer" ? (
                  <Loader2 className="w-3 h-3 animate-spin" />
                ) : (
                  <FlaskConical className="w-3 h-3" />
                )}
                <span>测试连通</span>
              </button>
            </div>
            <input
              type="text"
              value={scorerModel}
              onChange={(e) => setScorerModel(e.target.value)}
              placeholder="例如: gpt-6.2-astra / gpt-6.1-terra / gemini-4-neon"
              className="w-full px-3 py-2 rounded-lg bg-[#0F1623] border border-slate-700 text-xs font-mono text-white focus:outline-none focus:border-emerald-500/60"
            />
          </div>

          <div>
            <label className="block text-xs text-slate-400 mb-1.5">
              深评思考强度
            </label>
            <select
              value={scorerEffort}
              onChange={(e) =>
                setScorerEffort(e.target.value as ReasoningEffortType)
              }
              className="w-full px-3 py-2 rounded-lg bg-[#0F1623] border border-slate-700 text-xs text-slate-200 focus:outline-none focus:border-emerald-500/60"
            >
              {EFFORT_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>

          <div className="flex flex-wrap gap-1.5">
            {availableChips.slice(0, 6).map((m) => (
              <button
                key={`s-${m}`}
                type="button"
                onClick={() => setScorerModel(m)}
                className={`px-2 py-0.5 rounded text-[11px] font-mono border ${
                  scorerModel === m
                    ? "bg-cyan-500/20 border-cyan-500/40 text-cyan-200"
                    : "bg-[#0F1623] border-slate-800 text-slate-400 hover:text-slate-200"
                }`}
              >
                {m}
              </button>
            ))}
          </div>
        </div>
      </div>

      {/* Live Test Output */}
      {testResult && (
        <div
          className={`p-3.5 rounded-xl border text-xs flex flex-col gap-1 ${
            testResult.ok
              ? "bg-emerald-950/35 border-emerald-500/40 text-emerald-200"
              : "bg-rose-950/35 border-rose-500/40 text-rose-200"
          }`}
        >
          <div className="flex flex-wrap items-center justify-between gap-2 font-medium">
            <span className="inline-flex items-center gap-1.5">
              {testResult.ok ? (
                <CheckCircle2 className="w-4 h-4 text-emerald-400" />
              ) : (
                <AlertCircle className="w-4 h-4 text-rose-400" />
              )}
              <span>
                {testResult.model}（{testResult.wire_api}）
                {testResult.ok ? " 测试通过" : " 测试失败"}
              </span>
            </span>
            <span className="font-mono text-[11px] opacity-80">
              {testResult.latency_ms} ms · in={testResult.usage.prompt_tokens} /
              out={testResult.usage.completion_tokens} · $
              {testResult.usage.estimated_cost_usd}
            </span>
          </div>
          <div className="text-[11px] opacity-90 break-all">
            {testResult.ok ? testResult.note : testResult.error}
          </div>
        </div>
      )}

      {/* Footer */}
      <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
        <div className="text-[11px] text-slate-500">
          向量检索保持{" "}
          <span className="font-mono text-slate-300">
            {configData?.embedding_model || "gemini-embedding-001"}
          </span>
          （1536 维），切换聊天大模型不影响历史语义去重。
        </div>
        <button
          type="button"
          onClick={handleSave}
          disabled={saving}
          className="inline-flex items-center gap-2 px-4 py-2 rounded-xl bg-emerald-500 hover:bg-emerald-400 disabled:opacity-50 text-slate-950 text-xs font-semibold transition-colors shadow-lg shadow-emerald-500/15"
        >
          {saving ? (
            <Loader2 className="w-3.5 h-3.5 animate-spin" />
          ) : (
            <Save className="w-3.5 h-3.5" />
          )}
          <span>{saving ? "切换并保存中..." : "保存并立即切换"}</span>
        </button>
      </div>
    </section>
  );
}
