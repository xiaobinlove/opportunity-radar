"use client";

import React, { createContext, useCallback, useContext, useEffect, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  Compass,
  Database,
  ExternalLink,
  Globe,
  Layers,
  LogOut,
  Newspaper,
  Radar,
  SlidersHorizontal,
} from "lucide-react";
import { fetchHealth, fetchScheduler } from "@/lib/api";
import { formatCronHuman } from "@/lib/cron";
import { clearPendingRestores } from "@/lib/navigation";
import type { HealthResponse, LlmConfigStatus, SchedulerStatus } from "@/lib/types";
import { APP_GIT_SHA, formatAppVersion } from "@/lib/version";

type ToastTone = "info" | "success" | "error";

interface ToastItem {
  id: number;
  message: string;
  tone: ToastTone;
}

interface ToastContextValue {
  pushToast: (message: string, tone?: ToastTone) => void;
}

const ToastContext = createContext<ToastContextValue>({
  pushToast: () => {},
});

export function useToast() {
  return useContext(ToastContext);
}

const NAV_ITEMS = [
  { href: "/", label: "雷达总览", icon: Activity },
  { href: "/opportunities", label: "机会探索器", icon: Compass },
  { href: "/themes", label: "需求主题", icon: Layers },
  { href: "/studio", label: "情报出版工坊", icon: Newspaper },
  { href: "/sources", label: "源健康与调优", icon: SlidersHorizontal },
  { href: "/digest", label: "公开展示墙", icon: Globe },
];

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const isPublicShowcase =
    pathname.startsWith("/digest") || pathname.startsWith("/login");
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthError, setHealthError] = useState(false);
  const [authEnabled, setAuthEnabled] = useState(false);
  const [toasts, setToasts] = useState<ToastItem[]>([]);

  const pushToast = useCallback((message: string, tone: ToastTone = "info") => {
    const id = Date.now() + Math.floor(Math.random() * 1000);
    setToasts((prev) => [...prev, { id, message, tone }]);
    setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, 3600);
  }, []);

  useEffect(() => {
    if (isPublicShowcase) return;
    let active = true;
    fetchHealth()
      .then((res) => {
        if (active) {
          setHealth(res);
          setHealthError(false);
        }
      })
      .catch(() => {
        if (active) setHealthError(true);
      });
    fetch("/api/auth/status", { cache: "no-store" })
      .then((r) => (r.ok ? r.json() : null))
      .then((data: { auth_enabled?: boolean } | null) => {
        if (active && data?.auth_enabled) {
          setAuthEnabled(true);
        }
      })
      .catch(() => {});

    const onSchedulerUpdated = (evt: Event) => {
      const customEvt = evt as CustomEvent<SchedulerStatus>;
      if (customEvt.detail) {
        setHealth((prev) =>
          prev ? { ...prev, scheduler: customEvt.detail } : prev
        );
      }
    };
    const onLlmUpdated = (evt: Event) => {
      const customEvt = evt as CustomEvent<LlmConfigStatus>;
      if (customEvt.detail) {
        setHealth((prev) =>
          prev
            ? {
                ...prev,
                llm: {
                  provider: customEvt.detail.llm_provider,
                  triage_model: customEvt.detail.llm_triage_model,
                  scorer_model: customEvt.detail.llm_scorer_model,
                },
              }
            : prev
        );
      }
    };
    window.addEventListener("radar:scheduler-updated", onSchedulerUpdated);
    window.addEventListener("radar:llm-updated", onLlmUpdated);
    return () => {
      active = false;
      window.removeEventListener("radar:scheduler-updated", onSchedulerUpdated);
      window.removeEventListener("radar:llm-updated", onLlmUpdated);
    };
  }, [isPublicShowcase]);

  useEffect(() => {
    if (isPublicShowcase || !health?.scheduler?.is_running) return;
    const timer = setInterval(() => {
      fetchScheduler()
        .then((sched) => {
          setHealth((prev) => (prev ? { ...prev, scheduler: sched } : prev));
          window.dispatchEvent(
            new CustomEvent("radar:scheduler-updated", { detail: sched })
          );
        })
        .catch(() => {});
    }, 4000);
    return () => clearInterval(timer);
  }, [isPublicShowcase, health?.scheduler?.is_running]);

  const handleLogout = async () => {
    try {
      await fetch("/api/auth/logout", { method: "POST" });
    } finally {
      window.location.href = "/login";
    }
  };

  const displayVersion = formatAppVersion(health?.version);

  if (isPublicShowcase) {
    return (
      <ToastContext.Provider value={{ pushToast }}>
        <div className="min-h-screen bg-[#F5F6F8] text-slate-900">
          {children}
        </div>
      </ToastContext.Provider>
    );
  }

  return (
    <ToastContext.Provider value={{ pushToast }}>
      <div className="min-h-screen bg-[#F5F6F8] text-slate-900 flex flex-col lg:flex-row">
        {/* Sidebar */}
        <aside className="w-full lg:w-64 lg:sticky lg:top-0 lg:h-screen lg:overflow-y-auto bg-[#FAFBFC] border-b lg:border-b-0 lg:border-r border-slate-200 flex flex-col justify-between shrink-0">
          <div>
            <div className="px-5 py-4 lg:py-5 border-b border-slate-200 flex items-center justify-between gap-3">
              <Link href="/" className="flex items-center gap-3 group min-w-0">
                <div className="w-9 h-9 rounded-xl bg-blue-700 text-white flex items-center justify-center shadow-sm shrink-0">
                  <Radar className="w-5 h-5" />
                </div>
                <div className="min-w-0">
                  <div className="text-[15px] font-bold tracking-tight text-slate-900 group-hover:text-blue-700 transition-colors truncate">
                    Opportunity Radar
                  </div>
                  <div className="text-[13px] text-slate-500 truncate">
                    微工具 · SaaS 情报台
                  </div>
                </div>
              </Link>
              <span
                className="lg:hidden text-[13px] tabular-nums text-slate-500 font-medium shrink-0"
                title={APP_GIT_SHA ? `Commit ${APP_GIT_SHA}` : undefined}
              >
                {displayVersion}
              </span>
            </div>

            <nav className="p-3 flex lg:flex-col gap-1 overflow-x-auto">
              {NAV_ITEMS.map((item) => {
                const Icon = item.icon;
                const isActive =
                  item.href === "/"
                    ? pathname === "/"
                    : pathname.startsWith(item.href);
                return (
                  <Link
                    key={item.href}
                    href={item.href}
                    onClick={() => clearPendingRestores()}
                    className={`flex items-center gap-2.5 px-3.5 py-2.5 rounded-lg text-sm font-medium transition-colors whitespace-nowrap ${
                      isActive
                        ? "bg-blue-50 text-blue-800 border border-blue-200 font-semibold"
                        : "text-slate-600 hover:text-slate-900 hover:bg-slate-100/90 border border-transparent"
                    }`}
                  >
                    <Icon
                      className={`w-4 h-4 shrink-0 ${
                        isActive ? "text-blue-700" : "text-slate-500"
                      }`}
                    />
                    <span>{item.label}</span>
                  </Link>
                );
              })}
              <a
                href="/api/backend/docs"
                target="_blank"
                rel="noreferrer"
                className="flex items-center justify-between gap-2 px-3.5 py-2.5 rounded-lg text-sm font-medium text-slate-600 hover:text-slate-900 hover:bg-slate-100/90 transition-colors whitespace-nowrap"
              >
                <span className="flex items-center gap-2.5">
                  <Database className="w-4 h-4 shrink-0 text-slate-500" />
                  <span>API 文档</span>
                </span>
                <ExternalLink className="w-3.5 h-3.5 opacity-60" />
              </a>
            </nav>
          </div>

          <div className="hidden lg:block p-4 border-t border-slate-200 space-y-2.5 text-[13px]">
            <div className="flex items-center justify-between">
              <span className="text-slate-500">后端 API</span>
              {healthError ? (
                <span className="inline-flex items-center gap-1.5 text-rose-700 font-medium">
                  <span className="w-2 h-2 rounded-full bg-rose-600" />
                  未连接
                </span>
              ) : health ? (
                <span className="inline-flex items-center gap-1.5 text-emerald-700 font-medium">
                  <span className="w-2 h-2 rounded-full bg-emerald-600" />
                  在线
                </span>
              ) : (
                <span className="text-slate-500">检测中...</span>
              )}
            </div>
            {health && (
              <>
                <div className="flex items-center justify-between text-slate-500">
                  <span>存储底座</span>
                  <span className="font-mono text-[13px] text-slate-800 font-medium">
                    {health.repository_type.replace("Repository", "")}
                  </span>
                </div>
                <div className="flex items-center justify-between text-slate-500">
                  <span>定时调度</span>
                  <Link
                    href="/sources"
                    className={`font-medium hover:underline ${
                      health.scheduler.is_running
                        ? "text-amber-700"
                        : health.scheduler.enabled
                        ? "text-blue-700"
                        : "text-slate-500"
                    }`}
                  >
                    {health.scheduler.is_running
                      ? "采集中..."
                      : health.scheduler.enabled
                      ? formatCronHuman(health.scheduler.cron)
                      : "已关闭"}
                  </Link>
                </div>
                {health.llm && (
                  <div className="flex items-center justify-between text-slate-500">
                    <span>AI 引擎</span>
                    <Link
                      href="/sources"
                      className="font-mono text-[13px] text-emerald-700 font-medium hover:underline truncate max-w-[130px]"
                      title={`${health.llm.triage_model} / ${health.llm.scorer_model}`}
                    >
                      {health.llm.scorer_model}
                    </Link>
                  </div>
                )}
              </>
            )}
            <div className="flex items-center justify-between text-slate-500 pt-1.5 border-t border-slate-200">
              <span>系统版本</span>
              <span
                className="tabular-nums text-slate-800 font-medium"
                title={APP_GIT_SHA ? `Build ${APP_GIT_SHA}` : undefined}
              >
                {displayVersion}
                {APP_GIT_SHA ? ` (${APP_GIT_SHA})` : ""}
              </span>
            </div>
            {authEnabled && (
              <button
                type="button"
                onClick={handleLogout}
                className="w-full mt-2 flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-lg bg-white hover:bg-slate-100 border border-slate-200 text-slate-700 hover:text-slate-900 transition-colors font-medium"
              >
                <LogOut className="w-3.5 h-3.5" />
                <span>退出登录</span>
              </button>
            )}
          </div>
        </aside>

        {/* Main Content */}
        <main className="flex-1 min-w-0">
          <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 pb-10">
            {children}
          </div>
        </main>
      </div>

      {/* Toast Stack */}
      {toasts.length > 0 && (
        <div className="fixed bottom-5 right-5 z-50 flex flex-col gap-2 max-w-sm">
          {toasts.map((t) => {
            const toneCls =
              t.tone === "success"
                ? "bg-emerald-50 border-emerald-300 text-emerald-900"
                : t.tone === "error"
                ? "bg-rose-50 border-rose-300 text-rose-900"
                : "bg-white border-slate-200 text-slate-900";
            return (
              <div
                key={t.id}
                className={`px-4 py-2.5 rounded-xl border shadow-lg text-sm font-medium ${toneCls}`}
              >
                {t.message}
              </div>
            );
          })}
        </div>
      )}
    </ToastContext.Provider>
  );
}
