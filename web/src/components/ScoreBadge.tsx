import type {
  EvidenceTier,
  FreeCeilingVerdict,
  OpportunityQuadrant,
  OpportunityTrack,
  UserFeedback,
  WorkflowStage,
} from "@/lib/types";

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

export function PersonalFitBadge({
  score,
  size = "md",
}: {
  score: number | null | undefined;
  size?: "sm" | "md" | "lg";
}) {
  if (score === null || score === undefined) return null;
  const colorCls =
    score >= 80
      ? "bg-indigo-500/20 text-indigo-200 border-indigo-400/50"
      : score >= 70
      ? "bg-violet-500/15 text-violet-300 border-violet-500/40"
      : "bg-slate-800/80 text-slate-400 border-slate-700";

  const sizeCls =
    size === "lg"
      ? "px-3 py-1.5 text-sm font-bold rounded-xl"
      : size === "sm"
      ? "px-2 py-0.5 text-xs font-semibold rounded-md"
      : "px-2.5 py-1 text-xs font-semibold rounded-lg";

  return (
    <span
      className={`inline-flex items-center border tabular-nums ${colorCls} ${sizeCls}`}
      title="个人匹配度评分（基于创始人技能栈、渠道、时间与硬排斥）"
    >
      适配 {score}分
    </span>
  );
}

const QUADRANT_META: Record<OpportunityQuadrant, { label: string; cls: string }> = {
  priority: {
    label: "🎯 双高必做",
    cls: "bg-emerald-500/15 text-emerald-300 border-emerald-500/40",
  },
  market_only: {
    label: "📈 市场好·适配弱",
    cls: "bg-amber-500/15 text-amber-300 border-amber-500/35",
  },
  niche_fit: {
    label: "🧩 贴合我·偏小众",
    cls: "bg-indigo-500/15 text-indigo-300 border-indigo-500/35",
  },
  skip: {
    label: "⏸️ 双低观望",
    cls: "bg-slate-800 text-slate-400 border-slate-700",
  },
};

export function QuadrantBadge({
  quadrant,
}: {
  quadrant: OpportunityQuadrant | null | undefined;
}) {
  if (!quadrant) return null;
  const meta = QUADRANT_META[quadrant];
  if (!meta) return null;
  return (
    <span
      className={`inline-flex items-center px-2 py-0.5 rounded-md text-xs font-medium border ${meta.cls}`}
    >
      {meta.label}
    </span>
  );
}

const TRACK_META: Record<OpportunityTrack, { label: string; cls: string }> = {
  early_bird: {
    label: "🌱 早鸟新秀",
    cls: "bg-emerald-500/15 text-emerald-300 border-emerald-500/35",
  },
  rising_wave: {
    label: "🌊 起势微赛道",
    cls: "bg-cyan-500/15 text-cyan-300 border-cyan-500/35",
  },
  oss_workflow: {
    label: "⚡ 开源/工作流转网页",
    cls: "bg-violet-500/15 text-violet-300 border-violet-500/35",
  },
};

export function TrackBadge({
  track,
}: {
  track: OpportunityTrack | null | undefined;
}) {
  if (!track) return null;
  const meta = TRACK_META[track];
  if (!meta) return null;
  return (
    <span
      className={`inline-flex items-center px-2 py-0.5 rounded-md text-xs font-medium border ${meta.cls}`}
    >
      {meta.label}
    </span>
  );
}

const EVIDENCE_TIER_META: Record<EvidenceTier, { label: string; cls: string }> = {
  verified_revenue: {
    label: "🟢 真实收入披露",
    cls: "bg-emerald-500/15 text-emerald-300 border-emerald-500/35",
  },
  traffic_or_traction: {
    label: "🟡 流量热度佐证",
    cls: "bg-amber-500/15 text-amber-300 border-amber-500/35",
  },
  inferred_hypothesis: {
    label: "🟠 纯推测假设",
    cls: "bg-orange-500/15 text-orange-300 border-orange-500/35",
  },
};

export function EvidenceTierBadge({
  tier,
}: {
  tier: EvidenceTier | null | undefined;
}) {
  if (!tier) return null;
  const meta = EVIDENCE_TIER_META[tier];
  if (!meta) return null;
  return (
    <span
      className={`inline-flex items-center px-2 py-0.5 rounded-md text-xs font-medium border ${meta.cls}`}
      title="商业证据可信度等级"
    >
      {meta.label}
    </span>
  );
}

const FREE_CEILING_META: Record<FreeCeilingVerdict, { label: string; cls: string }> = {
  no_good_free: {
    label: "✅ 无像样免费竞品",
    cls: "bg-emerald-500/15 text-emerald-300 border-emerald-500/35",
  },
  free_has_clear_gap: {
    label: "⚠️ 免费版有硬伤",
    cls: "bg-amber-500/15 text-amber-300 border-amber-500/35",
  },
  free_good_enough_kill: {
    label: "🛑 免费竞品已够用",
    cls: "bg-rose-500/15 text-rose-300 border-rose-500/40",
  },
};

export function FreeCeilingBadge({
  verdict,
}: {
  verdict: FreeCeilingVerdict | null | undefined;
}) {
  if (!verdict) return null;
  const meta = FREE_CEILING_META[verdict];
  if (!meta) return null;
  return (
    <span
      className={`inline-flex items-center px-2 py-0.5 rounded-md text-xs font-medium border ${meta.cls}`}
      title="免费且够用竞品天花板核查结果"
    >
      {meta.label}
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
