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
    "gpt-6.1-sol",
    "gpt-6.1-terra",
    "gpt-6-sol",
    "gpt-6-astra",
    "gpt-5.6-sol",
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
      <div className="rounded-2xl bg-white border border-slate-200 p-5 flex items-center gap-2 text-[13px] text-slate-600">
        <Loader2 className="w-4 h-4 animate-spin text-blue-700" />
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

  const baseModels =
    provider === "openai_compatible" && proxyModels.length > 0
      ? proxyModels
      : MODEL_SUGGESTIONS[provider] || MODEL_SUGGESTIONS.gemini;

  const triageOptions = baseModels.includes(triageModel)
    ? baseModels
    : [triageModel, ...baseModels].filter(Boolean);
  const scorerOptions = baseModels.includes(scorerModel)
    ? baseModels
    : [scorerModel, ...baseModels].filter(Boolean);

  const handleProviderChange = (next: LlmProviderType) => {
    setProvider(next);
    setTestResult(null);
    if (next === "gemini") {
      setTriageModel("gemini-4-hydrogen");
      setScorerModel("gemini-4-neon");
      setTriageEffort("low");
      setScorerEffort("medium");
    } else if (next === "openai_compatible") {
      setTriageModel("gpt-6.2-sol");
      setScorerModel("gpt-6.2-sol");
      setTriageEffort("low");
      setScorerEffort("medium");
      setWireApi("responses");
    } else if (next === "deepseek") {
      setTriageModel("deepseek-chat");
      setScorerModel("deepseek-reasoner");
      setTriageEffort("none");
      setScorerEffort("high");
    }
  };

  return (
    <section className="rounded-2xl bg-white border border-slate-200 p-5 space-y-5 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
      {/* Header */}
      <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3 pb-4 border-b border-slate-200">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <Cpu className="w-4 h-4 text-blue-700" />
            <h2 className="text-base font-semibold text-slate-900">
              AI 模型引擎切换
            </h2>
            <span className="px-2.5 py-0.5 rounded-full text-[13px] font-mono bg-emerald-50 text-emerald-800 border border-emerald-200">
              当前生效：{configData?.llm_triage_model} / {configData?.llm_scorer_model}
            </span>
          </div>
          <p className="text-[13px] text-slate-600">
            支持在 Gemini 4 与 ChatGPT 中转站（Responses API）间一键热切换，保存后即时生效并写入数据库。
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {providerBadges.map((b) => (
            <span
              key={b.key}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[13px] border ${
                b.ok
                  ? "bg-slate-50 border-slate-200 text-slate-800"
                  : "bg-slate-50/50 border-slate-200 text-slate-400"
              }`}
            >
              <span
                className={`w-1.5 h-1.5 rounded-full ${
                  b.ok ? "bg-emerald-600" : "bg-slate-300"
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
          <div className="text-[13px] font-medium text-slate-700 flex items-center gap-1.5">
            <Sparkles className="w-3.5 h-3.5 text-amber-600" />
            <span>一键方案预设</span>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-2.5">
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
                  className={`p-3 rounded-xl border text-left transition-colors ${
                    isSelected
                      ? "bg-blue-50 border-blue-300 text-blue-950"
                      : isConfigured
                      ? "bg-[#F8FAFC] border-slate-200 hover:border-slate-300 text-slate-800"
                      : "bg-slate-50 border-slate-200 text-slate-400 opacity-60 cursor-not-allowed"
                  }`}
                >
                  <div className="text-[13px] font-semibold">{preset.name}</div>
                  <div className="text-[13px] text-slate-500 mt-1 line-clamp-2">
                    {preset.description}
                  </div>
                </button>
              );
            })}
          </div>
        </div>
      )}

      {/* Detail Config */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4 p-4 rounded-xl bg-[#F8FAFC] border border-slate-200">
        {/* Provider & Wire API */}
        <div className="space-y-3">
          <div>
            <label className="block text-[13px] text-slate-600 mb-1.5">
              模型提供方（Provider）
            </label>
            <select
              value={provider}
              onChange={(e) =>
                handleProviderChange(e.target.value as LlmProviderType)
              }
              className="w-full px-3 py-2 rounded-lg bg-white border border-slate-200 text-[13px] text-slate-900 focus:outline-none focus:border-blue-600"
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
              <label className="block text-[13px] text-slate-600">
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
                    className={`px-2.5 py-1.5 rounded-lg text-[13px] font-medium border transition-colors ${
                      wireApi === w.id
                        ? "bg-blue-50 border-blue-300 text-blue-800"
                        : "bg-white border-slate-200 text-slate-600 hover:text-slate-900"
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
                className="w-full inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-lg bg-white hover:bg-slate-100 border border-slate-200 text-[13px] text-blue-700 font-medium transition-colors"
              >
                <RefreshCw
                  className={`w-3.5 h-3.5 ${loadingModels ? "animate-spin" : ""}`}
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
              <label className="text-[13px] text-slate-600">
                阶段 1 初筛模型（Triage）
              </label>
              <button
                type="button"
                onClick={() => handleTest("triage")}
                disabled={testingTarget !== null}
                className="inline-flex items-center gap-1 text-[13px] text-blue-700 hover:text-blue-900 font-medium disabled:opacity-50"
              >
                {testingTarget === "triage" ? (
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                ) : (
                  <FlaskConical className="w-3.5 h-3.5" />
                )}
                <span>测试连通</span>
              </button>
            </div>
            <select
              value={triageModel}
              onChange={(e) => setTriageModel(e.target.value)}
              className="w-full px-3 py-2 rounded-lg bg-white border border-slate-200 text-[13px] font-mono text-slate-900 focus:outline-none focus:border-blue-600"
            >
              {triageOptions.map((m) => (
                <option key={`t-${m}`} value={m}>
                  {m}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="block text-[13px] text-slate-600 mb-1.5">
              初筛思考强度
            </label>
            <select
              value={triageEffort}
              onChange={(e) =>
                setTriageEffort(e.target.value as ReasoningEffortType)
              }
              className="w-full px-3 py-2 rounded-lg bg-white border border-slate-200 text-[13px] text-slate-800 focus:outline-none focus:border-blue-600"
            >
              {EFFORT_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>
        </div>

        {/* Scorer Model */}
        <div className="space-y-3">
          <div>
            <div className="flex items-center justify-between mb-1.5">
              <label className="text-[13px] text-slate-600">
                阶段 2 深评 / 研报模型（Scorer）
              </label>
              <button
                type="button"
                onClick={() => handleTest("scorer")}
                disabled={testingTarget !== null}
                className="inline-flex items-center gap-1 text-[13px] text-blue-700 hover:text-blue-900 font-medium disabled:opacity-50"
              >
                {testingTarget === "scorer" ? (
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                ) : (
                  <FlaskConical className="w-3.5 h-3.5" />
                )}
                <span>测试连通</span>
              </button>
            </div>
            <select
              value={scorerModel}
              onChange={(e) => setScorerModel(e.target.value)}
              className="w-full px-3 py-2 rounded-lg bg-white border border-slate-200 text-[13px] font-mono text-slate-900 focus:outline-none focus:border-blue-600"
            >
              {scorerOptions.map((m) => (
                <option key={`s-${m}`} value={m}>
                  {m}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="block text-[13px] text-slate-600 mb-1.5">
              深评思考强度
            </label>
            <select
              value={scorerEffort}
              onChange={(e) =>
                setScorerEffort(e.target.value as ReasoningEffortType)
              }
              className="w-full px-3 py-2 rounded-lg bg-white border border-slate-200 text-[13px] text-slate-800 focus:outline-none focus:border-blue-600"
            >
              {EFFORT_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>
        </div>
      </div>

      {/* Live Test Output */}
      {testResult && (
        <div
          className={`p-3.5 rounded-xl border text-[13px] flex flex-col gap-1 ${
            testResult.ok
              ? "bg-emerald-50 border-emerald-200 text-emerald-900"
              : "bg-rose-50 border-rose-200 text-rose-900"
          }`}
        >
          <div className="flex flex-wrap items-center justify-between gap-2 font-medium">
            <span className="inline-flex items-center gap-1.5">
              {testResult.ok ? (
                <CheckCircle2 className="w-4 h-4 text-emerald-700" />
              ) : (
                <AlertCircle className="w-4 h-4 text-rose-700" />
              )}
              <span>
                {testResult.model}（{testResult.wire_api}）
                {testResult.ok ? " 测试通过" : " 测试失败"}
              </span>
            </span>
            <span className="font-mono text-[13px] tabular-nums opacity-85">
              {testResult.latency_ms} ms · in={testResult.usage.prompt_tokens} /
              out={testResult.usage.completion_tokens} · $
              {testResult.usage.estimated_cost_usd}
            </span>
          </div>
          <div className="text-[13px] opacity-90 break-all">
            {testResult.ok ? testResult.note : testResult.error}
          </div>
        </div>
      )}

      {/* Footer */}
      <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
        <div className="text-[13px] text-slate-500">
          向量检索保持{" "}
          <span className="font-mono text-slate-800 font-medium">
            {configData?.embedding_model || "gemini-embedding-001"}
          </span>
          （1536 维），切换聊天大模型不影响历史语义去重。
        </div>
        <button
          type="button"
          onClick={handleSave}
          disabled={saving}
          className="inline-flex items-center gap-2 px-4 py-2 rounded-xl bg-blue-700 hover:bg-blue-800 disabled:opacity-50 text-white text-[13px] font-semibold transition-colors shadow-sm"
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
