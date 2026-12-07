"use client";

import React, { useEffect, useMemo, useState } from "react";
import {
  CalendarClock,
  CheckCircle2,
  Clock,
  Loader2,
  PauseCircle,
  PlayCircle,
  Save,
  Sparkles,
} from "lucide-react";
import { useToast } from "@/components/AppShell";
import {
  fetchScheduler,
  formatRelativeTime,
  updateSchedulerConfig,
} from "@/lib/api";
import {
  buildCronFromPreset,
  formatCronHuman,
  INTERVAL_HOURS_OPTIONS,
  parseCronToPreset,
  type ScheduleMode,
  TIMEZONE_OPTIONS,
  WEEKDAY_OPTIONS,
} from "@/lib/cron";
import type { SchedulerStatus } from "@/lib/types";

interface SchedulerSettingsPanelProps {
  initialStatus?: SchedulerStatus | null;
  onSaved?: (status: SchedulerStatus) => void;
  compact?: boolean;
}

export function SchedulerSettingsPanel({
  initialStatus,
  onSaved,
  compact = false,
}: SchedulerSettingsPanelProps) {
  const { pushToast } = useToast();
  const [statusData, setStatusData] = useState<SchedulerStatus | null>(
    initialStatus || null
  );
  const [loading, setLoading] = useState(!initialStatus);
  const [saving, setSaving] = useState(false);

  // 自动采集配置状态
  const [enabled, setEnabled] = useState(true);
  const [mode, setMode] = useState<ScheduleMode>("daily");
  const [intervalHours, setIntervalHours] = useState(6);
  const [timeHHMM, setTimeHHMM] = useState("07:30");
  const [weekdays, setWeekdays] = useState<number[]>([1, 3, 5]);
  const [rawCron, setRawCron] = useState("30 7 * * *");
  const [timezone, setTimezone] = useState("Asia/Shanghai");

  // 每周周报草稿配置状态
  const [weeklyEnabled, setWeeklyEnabled] = useState(true);
  const [weeklyWeekday, setWeeklyWeekday] = useState(0); // 默认周日
  const [weeklyTime, setWeeklyTime] = useState("20:00");
  const [weeklyRawCron, setWeeklyRawCron] = useState("0 20 * * 0");
  const [weeklyCustomMode, setWeeklyCustomMode] = useState(false);

  const hydrateForm = (st: SchedulerStatus) => {
    setStatusData(st);
    setEnabled(Boolean(st.enabled));
    setTimezone(st.timezone || "Asia/Shanghai");

    const parsed = parseCronToPreset(st.cron || "30 7 * * *");
    setMode(parsed.mode);
    setIntervalHours(parsed.intervalHours);
    setTimeHHMM(parsed.timeHHMM);
    setWeekdays(parsed.weekdays);
    setRawCron(parsed.rawCron);

    setWeeklyEnabled(st.weekly_digest_enabled ?? true);
    const wCron = st.weekly_digest_cron || "0 20 * * 0";
    setWeeklyRawCron(wCron);
    const parsedWeekly = parseCronToPreset(wCron);
    if (parsedWeekly.mode === "weekly" && parsedWeekly.weekdays.length === 1) {
      setWeeklyCustomMode(false);
      setWeeklyWeekday(parsedWeekly.weekdays[0]);
      setWeeklyTime(parsedWeekly.timeHHMM);
    } else {
      setWeeklyCustomMode(true);
    }
  };

  useEffect(() => {
    if (initialStatus) {
      hydrateForm(initialStatus);
      setLoading(false);
      return;
    }
    let active = true;
    fetchScheduler()
      .then((res) => {
        if (active) hydrateForm(res);
      })
      .catch((err) => {
        if (active) {
          pushToast(
            err instanceof Error ? err.message : "读取定时调度设置失败",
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
  }, [initialStatus, pushToast]);

  const effectiveCron = useMemo(
    () =>
      buildCronFromPreset({
        mode,
        intervalHours,
        timeHHMM,
        weekdays,
        rawCron,
      }),
    [mode, intervalHours, timeHHMM, weekdays, rawCron]
  );

  const effectiveWeeklyCron = useMemo(() => {
    if (weeklyCustomMode) {
      return weeklyRawCron.trim().replace(/\s+/g, " ");
    }
    return buildCronFromPreset({
      mode: "weekly",
      intervalHours: 6,
      timeHHMM: weeklyTime,
      weekdays: [weeklyWeekday],
      rawCron: weeklyRawCron,
    });
  }, [weeklyCustomMode, weeklyRawCron, weeklyTime, weeklyWeekday]);

  const toggleWeekday = (day: number) => {
    setWeekdays((prev) => {
      if (prev.includes(day)) {
        return prev.length > 1 ? prev.filter((d) => d !== day) : prev;
      }
      return [...prev, day];
    });
  };

  const handleSave = async () => {
    const cronParts = effectiveCron.split(/\s+/).filter(Boolean);
    if (cronParts.length !== 5) {
      pushToast("自动采集 Cron 必须是标准 5 段表达式（例如 30 7 * * *）", "error");
      return;
    }
    const weeklyParts = effectiveWeeklyCron.split(/\s+/).filter(Boolean);
    if (weeklyParts.length !== 5) {
      pushToast("周报 Cron 必须是标准 5 段表达式（例如 0 20 * * 0）", "error");
      return;
    }

    setSaving(true);
    try {
      const updated = await updateSchedulerConfig({
        enabled,
        cron: effectiveCron,
        timezone,
        weekly_digest_enabled: weeklyEnabled,
        weekly_digest_cron: effectiveWeeklyCron,
      });
      hydrateForm(updated);
      if (typeof window !== "undefined") {
        window.dispatchEvent(
          new CustomEvent("radar:scheduler-updated", { detail: updated })
        );
      }
      if (!updated.enabled) {
        pushToast("已关闭自动定时采集（仅保留手动触发）", "info");
      } else {
        const nextText = updated.next_run_time
          ? `，下次运行：${formatRelativeTime(updated.next_run_time)}`
          : "";
        pushToast(
          `自动触发已更新为「${formatCronHuman(updated.cron)}」${nextText}`,
          "success"
        );
      }
      onSaved?.(updated);
    } catch (err) {
      pushToast(err instanceof Error ? err.message : "保存触发设置失败", "error");
    } finally {
      setSaving(false);
    }
  };

  if (loading) {
    return (
      <div className="rounded-2xl bg-[#0F1623] border border-slate-800/80 p-5 flex items-center gap-2 text-xs text-slate-400">
        <Loader2 className="w-4 h-4 animate-spin text-cyan-400" />
        <span>正在读取自动调度配置...</span>
      </div>
    );
  }

  return (
    <section
      className={
        compact
          ? "space-y-4"
          : "rounded-2xl bg-[#0F1623] border border-slate-800/80 p-5 space-y-5"
      }
    >
      {/* Header & Main Switch */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-4 border-b border-slate-800/80">
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <CalendarClock className="w-4 h-4 text-cyan-400" />
            <h2 className="text-base font-semibold text-white">
              定时自动触发设置
            </h2>
            {enabled ? (
              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-medium bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
                <PlayCircle className="w-3 h-3" />
                自动触发已开启
              </span>
            ) : (
              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-medium bg-slate-800 text-slate-400 border border-slate-700">
                <PauseCircle className="w-3 h-3" />
                已关闭（仅手动运行）
              </span>
            )}
          </div>
          <p className="text-xs text-slate-400">
            {enabled
              ? `当前规则：${formatCronHuman(effectiveCron)}（${timezone}）${
                  statusData?.next_run_time
                    ? ` · 下次自动运行：${formatRelativeTime(statusData.next_run_time)}`
                    : ""
                }`
              : "已暂停后台自动抓数与 LLM 分析，需采集时可在首页点击「立即执行雷达采集」"}
          </p>
        </div>

        <label className="inline-flex items-center gap-2.5 cursor-pointer select-none shrink-0">
          <span className="text-xs font-medium text-slate-300">
            {enabled ? "开启自动触发" : "关闭自动触发"}
          </span>
          <button
            type="button"
            role="switch"
            aria-checked={enabled}
            onClick={() => setEnabled((v) => !v)}
            className={`relative inline-flex h-6 w-11 items-center rounded-full transition-colors border ${
              enabled
                ? "bg-emerald-500/80 border-emerald-400/50"
                : "bg-slate-800 border-slate-700"
            }`}
          >
            <span
              className={`inline-block h-4 w-4 transform rounded-full bg-white shadow transition-transform ${
                enabled ? "translate-x-6" : "translate-x-1"
              }`}
            />
          </button>
        </label>
      </div>

      {/* Pipeline Schedule Config */}
      <div
        className={`space-y-4 transition-opacity ${
          enabled ? "opacity-100" : "opacity-50 pointer-events-none"
        }`}
      >
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="inline-flex rounded-xl bg-slate-950/70 p-1 border border-slate-800">
            {(
              [
                { id: "interval", label: "按小时间隔" },
                { id: "daily", label: "每天定时" },
                { id: "weekly", label: "每周指定日" },
                { id: "custom", label: "自定义 Cron" },
              ] as { id: ScheduleMode; label: string }[]
            ).map((tab) => (
              <button
                key={tab.id}
                type="button"
                onClick={() => {
                  setMode(tab.id);
                  if (tab.id === "custom") {
                    setRawCron(effectiveCron);
                  }
                }}
                className={`px-3 py-1.5 rounded-lg text-xs font-medium transition-colors ${
                  mode === tab.id
                    ? "bg-cyan-500/20 text-cyan-200 border border-cyan-500/30"
                    : "text-slate-400 hover:text-slate-200 border border-transparent"
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>

          <div className="flex items-center gap-2">
            <span className="text-xs text-slate-400">时区</span>
            <select
              value={timezone}
              onChange={(e) => setTimezone(e.target.value)}
              className="px-2.5 py-1.5 rounded-lg bg-slate-950 border border-slate-800 text-xs text-slate-200 focus:outline-none focus:border-cyan-500/60"
            >
              {TIMEZONE_OPTIONS.map((tz) => (
                <option key={tz.value} value={tz.value}>
                  {tz.label}
                </option>
              ))}
              {!TIMEZONE_OPTIONS.some((t) => t.value === timezone) && (
                <option value={timezone}>{timezone}</option>
              )}
            </select>
          </div>
        </div>

        {/* Mode Content */}
        {mode === "interval" && (
          <div className="grid grid-cols-2 sm:grid-cols-5 gap-2.5">
            {INTERVAL_HOURS_OPTIONS.map((opt) => {
              const active = intervalHours === opt.hours;
              return (
                <button
                  key={opt.hours}
                  type="button"
                  onClick={() => setIntervalHours(opt.hours)}
                  className={`p-3 rounded-xl border text-left transition-all ${
                    active
                      ? "bg-cyan-500/15 border-cyan-500/50 text-cyan-100"
                      : "bg-slate-950/60 border-slate-800/80 text-slate-300 hover:border-slate-700"
                  }`}
                >
                  <div className="text-xs font-semibold">{opt.label}</div>
                  <div className="text-[11px] text-slate-400 mt-0.5">
                    {opt.desc}
                  </div>
                </button>
              );
            })}
          </div>
        )}

        {mode === "daily" && (
          <div className="flex flex-wrap items-center gap-4 p-3.5 rounded-xl bg-slate-950/60 border border-slate-800/80">
            <div className="flex items-center gap-2 text-xs text-slate-300">
              <Clock className="w-4 h-4 text-cyan-400" />
              <span>每天触发时间：</span>
            </div>
            <input
              type="time"
              value={timeHHMM}
              onChange={(e) => setTimeHHMM(e.target.value || "07:30")}
              className="px-3 py-1.5 rounded-lg bg-[#0F1623] border border-slate-700 text-sm font-mono text-white focus:outline-none focus:border-cyan-500/60"
            />
            <div className="flex flex-wrap gap-1.5">
              {["07:30", "09:00", "13:00", "20:00"].map((preset) => (
                <button
                  key={preset}
                  type="button"
                  onClick={() => setTimeHHMM(preset)}
                  className={`px-2 py-1 rounded text-[11px] font-mono border ${
                    timeHHMM === preset
                      ? "bg-cyan-500/20 border-cyan-500/40 text-cyan-200"
                      : "bg-slate-900 border-slate-800 text-slate-400 hover:text-slate-200"
                  }`}
                >
                  {preset}
                </button>
              ))}
            </div>
          </div>
        )}

        {mode === "weekly" && (
          <div className="space-y-3 p-3.5 rounded-xl bg-slate-950/60 border border-slate-800/80">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs text-slate-400 mr-1">执行日（多选）：</span>
              {WEEKDAY_OPTIONS.map((d) => {
                const selected = weekdays.includes(d.value);
                return (
                  <button
                    key={d.value}
                    type="button"
                    onClick={() => toggleWeekday(d.value)}
                    className={`px-2.5 py-1 rounded-lg text-xs font-medium border transition-colors ${
                      selected
                        ? "bg-cyan-500/20 border-cyan-500/50 text-cyan-200"
                        : "bg-slate-900 border-slate-800 text-slate-400 hover:text-slate-200"
                    }`}
                  >
                    {d.label}
                  </button>
                );
              })}
            </div>
            <div className="flex items-center gap-3">
              <span className="text-xs text-slate-400">触发时间：</span>
              <input
                type="time"
                value={timeHHMM}
                onChange={(e) => setTimeHHMM(e.target.value || "08:00")}
                className="px-3 py-1.5 rounded-lg bg-[#0F1623] border border-slate-700 text-sm font-mono text-white focus:outline-none focus:border-cyan-500/60"
              />
            </div>
          </div>
        )}

        {mode === "custom" && (
          <div className="space-y-2 p-3.5 rounded-xl bg-slate-950/60 border border-slate-800/80">
            <label className="block text-xs text-slate-400">
              标准 5 段 Crontab 表达式（分 时 日 月 周）
            </label>
            <input
              type="text"
              value={rawCron}
              onChange={(e) => setRawCron(e.target.value)}
              placeholder="例如: 30 7 * * * 或 0 */6 * * *"
              className="w-full px-3 py-2 rounded-lg bg-[#0F1623] border border-slate-700 text-sm font-mono text-cyan-200 focus:outline-none focus:border-cyan-500/60"
            />
          </div>
        )}

        {/* Preview bar */}
        <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 rounded-lg bg-slate-950/40 border border-slate-800/60 text-xs">
          <span className="text-slate-400">
            预览计划：
            <span className="text-slate-100 font-medium ml-1">
              {formatCronHuman(effectiveCron)}
            </span>
          </span>
          <span className="font-mono text-[11px] text-cyan-300/90">
            cron: {effectiveCron}
          </span>
        </div>
      </div>

      {/* Weekly Digest Sub-Setting */}
      <div className="pt-3 border-t border-slate-800/80 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div className="space-y-1">
          <div className="flex items-center gap-2 text-xs font-medium text-slate-200">
            <Sparkles className="w-3.5 h-3.5 text-amber-400" />
            <span>每周周报草稿自动生成</span>
            {statusData?.next_weekly_digest_time && weeklyEnabled && (
              <span className="text-[11px] text-slate-400 font-normal">
                · 下次：{formatRelativeTime(statusData.next_weekly_digest_time)}
              </span>
            )}
          </div>
          {weeklyEnabled && !weeklyCustomMode && (
            <div className="flex flex-wrap items-center gap-2 pt-1">
              <select
                value={weeklyWeekday}
                onChange={(e) => setWeeklyWeekday(Number(e.target.value))}
                className="px-2 py-1 rounded bg-slate-950 border border-slate-800 text-xs text-slate-200"
              >
                {WEEKDAY_OPTIONS.map((d) => (
                  <option key={d.value} value={d.value}>
                    每{d.label}
                  </option>
                ))}
              </select>
              <input
                type="time"
                value={weeklyTime}
                onChange={(e) => setWeeklyTime(e.target.value || "20:00")}
                className="px-2 py-1 rounded bg-slate-950 border border-slate-800 text-xs font-mono text-slate-200"
              />
              <span className="text-[11px] font-mono text-slate-500">
                ({effectiveWeeklyCron})
              </span>
            </div>
          )}
          {weeklyEnabled && weeklyCustomMode && (
            <div className="flex items-center gap-2 pt-1">
              <input
                type="text"
                value={weeklyRawCron}
                onChange={(e) => setWeeklyRawCron(e.target.value)}
                className="px-2 py-1 rounded bg-slate-950 border border-slate-800 text-xs font-mono text-slate-200"
              />
            </div>
          )}
        </div>

        <label className="inline-flex items-center gap-2 cursor-pointer select-none shrink-0">
          <span className="text-xs text-slate-400">
            {weeklyEnabled ? "开启" : "关闭"}
          </span>
          <button
            type="button"
            role="switch"
            aria-checked={weeklyEnabled}
            onClick={() => setWeeklyEnabled((v) => !v)}
            className={`relative inline-flex h-5 w-9 items-center rounded-full transition-colors border ${
              weeklyEnabled
                ? "bg-amber-500/80 border-amber-400/50"
                : "bg-slate-800 border-slate-700"
            }`}
          >
            <span
              className={`inline-block h-3.5 w-3.5 transform rounded-full bg-white shadow transition-transform ${
                weeklyEnabled ? "translate-x-4" : "translate-x-1"
              }`}
            />
          </button>
        </label>
      </div>

      {/* Save footer */}
      <div className="flex flex-wrap items-center justify-between gap-3 pt-2">
        <div className="text-[11px] text-slate-500 flex items-center gap-1.5">
          <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500/80" />
          <span>保存后立即热更新调度器并写入数据库（重启不丢失）</span>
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
          <span>{saving ? "保存并生效中..." : "保存触发设置"}</span>
        </button>
      </div>
    </section>
  );
}
