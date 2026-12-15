"use client";

import React, { useEffect, useState } from "react";
import {
  BarChart3,
  CheckCircle2,
  Globe,
  Loader2,
  SearchCheck,
  ShieldAlert,
} from "lucide-react";
import { useToast } from "@/components/AppShell";
import { fetchEnrichmentConfig, updateEnrichmentConfig } from "@/lib/api";
import type { EnrichmentConfigStatus } from "@/lib/types";

interface EnrichmentSettingsPanelProps {
  initialConfig?: EnrichmentConfigStatus | null;
  onSaved?: (cfg: EnrichmentConfigStatus) => void;
}

export function EnrichmentSettingsPanel({
  initialConfig,
  onSaved,
}: EnrichmentSettingsPanelProps) {
  const { pushToast } = useToast();
  const [config, setConfig] = useState<EnrichmentConfigStatus | null>(
    initialConfig || null
  );
  const [loading, setLoading] = useState(!initialConfig);
  const [toggling, setToggling] = useState(false);

  useEffect(() => {
    if (initialConfig) {
      setConfig(initialConfig);
      setLoading(false);
    }
  }, [initialConfig]);

  useEffect(() => {
    if (initialConfig) return;
    fetchEnrichmentConfig()
      .then((res) => setConfig(res))
      .catch(() => null)
      .finally(() => setLoading(false));
  }, [initialConfig]);

  const handleToggleDataForSeo = async () => {
    if (!config || toggling) return;
    const nextVal = !config.enable_dataforseo;
    setToggling(true);
    try {
      const updated = await updateEnrichmentConfig({ enable_dataforseo: nextVal });
      setConfig(updated);
      onSaved?.(updated);
      pushToast(
        updated.enable_dataforseo
          ? "已开启 DataForSEO 真实月搜索量校验（每轮合并 1 次批量查量）"
          : "已关闭 DataForSEO 查量（降级为免费 Serper + Autocomplete + CrUX）",
        "success"
      );
    } catch (err) {
      pushToast(
        err instanceof Error ? err.message : "切换 DataForSEO 开关失败",
        "error"
      );
    } finally {
      setToggling(false);
    }
  };

  if (loading) {
    return (
      <section className="rounded-2xl bg-white border border-slate-200 p-5 shadow-[0_1px_2px_rgba(15,23,42,0.04)] flex items-center gap-2 text-sm text-slate-500">
        <Loader2 className="w-4 h-4 animate-spin" />
        <span>正在加载外部事实查量配置...</span>
      </section>
    );
  }

  if (!config) return null;

  return (
    <section className="rounded-2xl bg-white border border-slate-200 p-5 space-y-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)]">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <BarChart3 className="w-4 h-4 text-blue-600" />
            <h2 className="text-base font-semibold text-slate-900">
              外部事实核验与真实搜索量（DataForSEO）
            </h2>
            <span
              className={`px-2 py-0.5 rounded-full text-xs font-medium border ${
                config.enable_dataforseo
                  ? "bg-emerald-50 text-emerald-700 border-emerald-200"
                  : "bg-slate-100 text-slate-600 border-slate-200"
              }`}
            >
              {config.enable_dataforseo ? "已开启" : "已关闭"}
            </span>
            {config.dataforseo_configured &&
              typeof config.dataforseo_balance_usd === "number" && (
                <span
                  className={`px-2 py-0.5 rounded-full text-xs font-medium border tabular-nums ${
                    config.dataforseo_balance_status === "exhausted"
                      ? "bg-rose-50 text-rose-700 border-rose-200"
                      : config.dataforseo_balance_status === "low"
                      ? "bg-amber-50 text-amber-800 border-amber-200"
                      : "bg-blue-50 text-blue-700 border-blue-200"
                  }`}
                >
                  余额 ${config.dataforseo_balance_usd.toFixed(2)} · 约剩{" "}
                  {config.dataforseo_estimated_runs_left ?? 0} 轮
                </span>
              )}
          </div>
          <p className="text-[13px] text-slate-500">
            开启后，阶段 2 深评前会把整批候选的英文任务词合并为{" "}
            <span className="font-medium text-slate-700">1 次批量请求</span>
            查询美国 Google 月搜索量与 CPC（约 $0.09/轮）；若核心词全无量（null/0）或余额耗尽/接口异常，系统启用{" "}
            <span className="font-medium text-slate-700">fail-closed 保守封顶</span>
            （冷启动 ≤18/35），绝不悄悄退回无锚点脑补打分。
          </p>
        </div>

        <button
          type="button"
          disabled={toggling || (!config.dataforseo_configured && !config.enable_dataforseo)}
          onClick={handleToggleDataForSeo}
          className={`inline-flex items-center gap-2 px-4 py-2 rounded-xl text-[13px] font-semibold border transition-colors ${
            config.enable_dataforseo
              ? "bg-emerald-600 hover:bg-emerald-700 text-white border-emerald-600"
              : config.dataforseo_configured
              ? "bg-white hover:bg-slate-50 text-slate-800 border-slate-300"
              : "bg-slate-100 text-slate-400 border-slate-200 cursor-not-allowed"
          }`}
        >
          {toggling ? (
            <Loader2 className="w-4 h-4 animate-spin" />
          ) : (
            <span
              className={`w-2.5 h-2.5 rounded-full ${
                config.enable_dataforseo ? "bg-emerald-200" : "bg-slate-300"
              }`}
            />
          )}
          <span>
            {config.enable_dataforseo ? "关闭 DataForSEO 查量" : "开启 DataForSEO 查量"}
          </span>
        </button>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 text-[13px]">
        <div className="p-3 rounded-xl bg-[#F8FAFC] border border-slate-200 flex items-start gap-2.5">
          {config.dataforseo_configured ? (
            <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0 mt-0.5" />
          ) : (
            <ShieldAlert className="w-4 h-4 text-amber-600 shrink-0 mt-0.5" />
          )}
          <div className="space-y-0.5">
            <div className="font-medium text-slate-800">DataForSEO 凭证与余额</div>
            <div className="text-xs text-slate-500">
              {config.dataforseo_configured
                ? `已配置 (${config.dataforseo_login_masked}) · 区域 ${config.dataforseo_location_code}/${config.dataforseo_language_code}` +
                  (typeof config.dataforseo_balance_usd === "number"
                    ? ` · 余额 $${config.dataforseo_balance_usd.toFixed(2)}`
                    : "")
                : "未配置 DATAFORSEO_LOGIN / PASSWORD"}
            </div>
          </div>
        </div>

        <div className="p-3 rounded-xl bg-[#F8FAFC] border border-slate-200 flex items-start gap-2.5">
          <SearchCheck className="w-4 h-4 text-blue-600 shrink-0 mt-0.5" />
          <div className="space-y-0.5">
            <div className="font-medium text-slate-800">全量深评覆盖</div>
            <div className="text-xs text-slate-500">
              深评前事实核验上限 {config.enrichment_max_candidates} 条（自动 100% 覆盖当批候选，含 Top 2 免费竞品真页面探测）
            </div>
          </div>
        </div>

        <div className="p-3 rounded-xl bg-[#F8FAFC] border border-slate-200 flex items-start gap-2.5">
          <Globe className="w-4 h-4 text-indigo-600 shrink-0 mt-0.5" />
          <div className="space-y-0.5">
            <div className="font-medium text-slate-800">配套免费核验通道</div>
            <div className="text-xs text-slate-500">
              Serper SERP：{config.serper_configured ? "已启用" : "降级 DDG"} · CrUX 流量：
              {config.crux_enabled ? "已启用" : "已关闭"}
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
