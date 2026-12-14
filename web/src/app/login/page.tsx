"use client";

import React, { useState } from "react";
import Link from "next/link";
import { ArrowRight, Globe, Loader2, Lock, Radar } from "lucide-react";
import { formatAppVersion } from "@/lib/version";

function sanitizeNextPath(raw: string | null): string {
  if (!raw || !raw.startsWith("/") || raw.startsWith("//")) {
    return "/";
  }
  return raw;
}

export default function LoginPage() {
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!password.trim()) {
      setError("请输入管理台访问密码");
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const res = await fetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password }),
      });
      const data = (await res.json().catch(() => ({}))) as { detail?: string };
      if (!res.ok) {
        setError(data.detail || "登录失败，请检查密码");
        return;
      }
      const params =
        typeof window !== "undefined"
          ? new URLSearchParams(window.location.search)
          : null;
      const nextPath = sanitizeNextPath(params?.get("next") || null);
      window.location.href = nextPath;
    } catch {
      setError("网络请求异常，请稍后重试");
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen bg-[#F5F6F8] text-slate-900 flex items-center justify-center p-4">
      <div className="w-full max-w-md space-y-6">
        <div className="text-center space-y-3">
          <div className="w-14 h-14 mx-auto rounded-2xl bg-blue-700 text-white flex items-center justify-center shadow-lg shadow-blue-700/15">
            <Radar className="w-7 h-7" />
          </div>
          <div>
            <h1 className="text-2xl font-bold tracking-tight text-slate-900">
              Opportunity Radar
            </h1>
            <p className="text-[13px] text-slate-600 mt-1">
              微工具与垂直 SaaS 商业情报指挥中心 · {formatAppVersion()}
            </p>
          </div>
        </div>

        <form
          onSubmit={handleSubmit}
          className="rounded-2xl bg-white border border-slate-200 p-6 sm:p-7 space-y-5 shadow-xl shadow-slate-900/5"
        >
          <div className="space-y-1.5">
            <label
              htmlFor="admin-password"
              className="flex items-center gap-1.5 text-[13px] font-medium text-slate-700"
            >
              <Lock className="w-3.5 h-3.5 text-blue-700" />
              <span>管理台访问密码</span>
            </label>
            <input
              id="admin-password"
              type="password"
              autoFocus
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="请输入 .env 中配置的 ADMIN_PASSWORD"
              className="w-full px-3.5 py-2.5 rounded-xl bg-slate-50 border border-slate-200 text-sm text-slate-900 placeholder:text-slate-400 focus:outline-none focus:border-blue-600"
            />
          </div>

          {error && (
            <div className="rounded-xl bg-rose-50 border border-rose-200 px-3.5 py-2.5 text-[13px] text-rose-800">
              {error}
            </div>
          )}

          <button
            type="submit"
            disabled={loading}
            className="w-full inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-xl bg-blue-700 hover:bg-blue-800 disabled:opacity-60 text-white font-semibold text-sm transition-colors"
          >
            {loading ? (
              <Loader2 className="w-4 h-4 animate-spin" />
            ) : (
              <ArrowRight className="w-4 h-4" />
            )}
            <span>{loading ? "校验中..." : "进入管理台"}</span>
          </button>
        </form>

        <div className="text-center">
          <Link
            href="/digest"
            className="inline-flex items-center gap-1.5 text-[13px] text-slate-600 hover:text-blue-700 transition-colors"
          >
            <Globe className="w-3.5 h-3.5" />
            <span>直接浏览公开商机情报展示墙 (/digest)</span>
          </Link>
        </div>
      </div>
    </div>
  );
}
