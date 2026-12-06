import type { UserFeedback, WorkflowStage } from "@/lib/types";

export function isResonance(mentionCount: number, platforms: string[]): boolean {
  return (mentionCount || 1) >= 3 && new Set(platforms || []).size >= 2;
}

export function ScoreBadge({
  score,
  size = "md",
}: {
  score: number;
  size?: "sm" | "md" | "lg";
}) {
  const colorCls =
    score >= 85
      ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/40 shadow-[0_0_16px_rgba(16,185,129,0.18)]"
      : score >= 75
      ? "bg-cyan-500/15 text-cyan-300 border-cyan-500/40"
      : "bg-slate-700/40 text-slate-300 border-slate-600/50";

  const sizeCls =
    size === "lg"
      ? "px-3.5 py-1.5 text-lg font-bold rounded-xl"
      : size === "sm"
      ? "px-2 py-0.5 text-xs font-semibold rounded-md"
      : "px-2.5 py-1 text-sm font-bold rounded-lg";

  return (
    <span className={`inline-flex items-center border tabular-nums ${colorCls} ${sizeCls}`}>
      {score}分
    </span>
  );
}

export function ResonanceBadge() {
  return (
    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-xs font-medium bg-amber-500/15 text-amber-300 border border-amber-500/35">
      🔥 跨平台共振
    </span>
  );
}

const FEEDBACK_META: Record<UserFeedback, { label: string; cls: string }> = {
  unreviewed: {
    label: "待评估",
    cls: "bg-slate-800 text-slate-300 border-slate-700",
  },
  starred: {
    label: "⭐ 已收藏",
    cls: "bg-emerald-500/15 text-emerald-300 border-emerald-500/35",
  },
  archived: {
    label: "已归档",
    cls: "bg-indigo-500/15 text-indigo-300 border-indigo-500/35",
  },
  dismissed: {
    label: "👎 已毙掉",
    cls: "bg-rose-500/15 text-rose-300 border-rose-500/35",
  },
};

export function FeedbackBadge({ feedback }: { feedback: UserFeedback }) {
  const meta = FEEDBACK_META[feedback] || FEEDBACK_META.unreviewed;
  return (
    <span className={`inline-flex items-center px-2 py-0.5 rounded-md text-xs font-medium border ${meta.cls}`}>
      {meta.label}
    </span>
  );
}

export const WORKFLOW_STAGE_LABELS: Record<WorkflowStage, string> = {
  inbox: "收件箱",
  researching: "🔍 待深挖",
  validating: "⚡ 验证中",
  launched: "🚀 已上线",
  archived: "已归档",
};

export function WorkflowStageBadge({ stage }: { stage: WorkflowStage }) {
  const cls =
    stage === "researching"
      ? "bg-cyan-500/15 text-cyan-300 border-cyan-500/35"
      : stage === "validating"
      ? "bg-amber-500/15 text-amber-300 border-amber-500/35"
      : stage === "launched"
      ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/35"
      : "bg-slate-800/90 text-slate-400 border-slate-700";

  return (
    <span className={`inline-flex items-center px-2 py-0.5 rounded-md text-xs font-medium border ${cls}`}>
      {WORKFLOW_STAGE_LABELS[stage] || stage}
    </span>
  );
}
