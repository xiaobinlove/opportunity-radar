import type {
  EvidenceTier,
  FreeCeilingVerdict,
  OpportunityKind,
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
      ? "bg-emerald-50 text-emerald-800 border-emerald-200"
      : score >= 75
      ? "bg-blue-50 text-blue-800 border-blue-200"
      : "bg-slate-100 text-slate-700 border-slate-200";

  const sizeCls =
    size === "lg"
      ? "px-3.5 py-1.5 text-lg font-bold rounded-xl"
      : size === "sm"
      ? "px-2 py-0.5 text-[13px] font-semibold rounded-md"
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
      ? "bg-indigo-50 text-indigo-800 border-indigo-200"
      : score >= 70
      ? "bg-violet-50 text-violet-800 border-violet-200"
      : "bg-slate-100 text-slate-600 border-slate-200";

  const sizeCls =
    size === "lg"
      ? "px-3 py-1.5 text-sm font-bold rounded-xl"
      : size === "sm"
      ? "px-2 py-0.5 text-[13px] font-semibold rounded-md"
      : "px-2.5 py-1 text-[13px] font-semibold rounded-lg";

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
    cls: "bg-emerald-50 text-emerald-800 border-emerald-200",
  },
  market_only: {
    label: "📈 市场好·适配弱",
    cls: "bg-amber-50 text-amber-800 border-amber-200",
  },
  niche_fit: {
    label: "🧩 贴合我·偏小众",
    cls: "bg-indigo-50 text-indigo-800 border-indigo-200",
  },
  skip: {
    label: "⏸️ 双低观望",
    cls: "bg-slate-100 text-slate-600 border-slate-200",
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
      className={`inline-flex items-center px-2 py-0.5 rounded-md text-[13px] font-medium border ${meta.cls}`}
    >
      {meta.label}
    </span>
  );
}

const TRACK_META: Record<OpportunityTrack, { label: string; cls: string }> = {
  early_bird: {
    label: "🌱 早鸟新秀",
    cls: "bg-emerald-50 text-emerald-800 border-emerald-200",
  },
  rising_wave: {
    label: "🌊 起势微赛道",
    cls: "bg-blue-50 text-blue-800 border-blue-200",
  },
  oss_workflow: {
    label: "⚡ 开源/工作流转网页",
    cls: "bg-indigo-50 text-indigo-800 border-indigo-200",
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
      className={`inline-flex items-center px-2 py-0.5 rounded-md text-[13px] font-medium border ${meta.cls}`}
    >
      {meta.label}
    </span>
  );
}

const KIND_META: Record<OpportunityKind, { label: string; cls: string }> = {
  tool_product: {
    label: "🛠️ 工具产品",
    cls: "bg-blue-50 text-blue-800 border-blue-200",
  },
  content_site: {
    label: "📰 内容/目录站",
    cls: "bg-amber-50 text-amber-800 border-amber-200",
  },
  productized_service: {
    label: "🤖 AI产品化服务",
    cls: "bg-violet-50 text-violet-800 border-violet-200",
  },
  digital_asset: {
    label: "📦 数字资产",
    cls: "bg-teal-50 text-teal-800 border-teal-200",
  },
  acquire_or_arbitrage: {
    label: "♻️ 收购改造/信息差",
    cls: "bg-emerald-50 text-emerald-800 border-emerald-200",
  },
};

export function OpportunityKindBadge({
  kind,
}: {
  kind: OpportunityKind | null | undefined;
}) {
  if (!kind) return null;
  const meta = KIND_META[kind];
  if (!meta) return null;
  return (
    <span
      className={`inline-flex items-center px-2 py-0.5 rounded-md text-[13px] font-medium border ${meta.cls}`}
      title="机会商业形态"
    >
      {meta.label}
    </span>
  );
}

const EVIDENCE_TIER_META: Record<EvidenceTier, { label: string; cls: string }> = {
  verified_web_revenue: {
    label: "🟢 网页真收入核验",
    cls: "bg-emerald-50 text-emerald-800 border-emerald-200",
  },
  self_reported_revenue: {
    label: "🔵 社区/X自述收入",
    cls: "bg-sky-50 text-sky-800 border-sky-200",
  },
  app_store_revenue: {
    label: "🟣 移动端畅销佐证",
    cls: "bg-purple-50 text-purple-800 border-purple-200",
  },
  verified_revenue: {
    label: "🟢 真实收入披露",
    cls: "bg-emerald-50 text-emerald-800 border-emerald-200",
  },
  traffic_or_traction: {
    label: "🟡 流量热度佐证",
    cls: "bg-amber-50 text-amber-800 border-amber-200",
  },
  inferred_hypothesis: {
    label: "🟠 纯推测假设",
    cls: "bg-orange-50 text-orange-800 border-orange-200",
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
      className={`inline-flex items-center px-2 py-0.5 rounded-md text-[13px] font-medium border ${meta.cls}`}
      title="商业证据可信度等级"
    >
      {meta.label}
    </span>
  );
}

const FREE_CEILING_META: Record<FreeCeilingVerdict, { label: string; cls: string }> = {
  no_good_free: {
    label: "✅ 无像样免费竞品",
    cls: "bg-emerald-50 text-emerald-800 border-emerald-200",
  },
  free_has_clear_gap: {
    label: "⚠️ 免费版有硬伤",
    cls: "bg-amber-50 text-amber-800 border-amber-200",
  },
  free_core_paid_layer: {
    label: "🟡 免费核心+付费层成立",
    cls: "bg-yellow-50 text-yellow-800 border-yellow-200",
  },
  free_good_enough_kill: {
    label: "🛑 免费竞品已够用",
    cls: "bg-rose-50 text-rose-800 border-rose-200",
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
      className={`inline-flex items-center px-2 py-0.5 rounded-md text-[13px] font-medium border ${meta.cls}`}
      title="免费且够用竞品天花板核查结果"
    >
      {meta.label}
    </span>
  );
}

export function ResonanceBadge() {
  return (
    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[13px] font-medium bg-amber-50 text-amber-800 border border-amber-200">
      🔥 跨平台共振
    </span>
  );
}

const FEEDBACK_META: Record<UserFeedback, { label: string; cls: string }> = {
  unreviewed: {
    label: "待评估",
    cls: "bg-slate-100 text-slate-700 border-slate-200",
  },
  starred: {
    label: "⭐ 已收藏",
    cls: "bg-emerald-50 text-emerald-800 border-emerald-200",
  },
  archived: {
    label: "已归档",
    cls: "bg-indigo-50 text-indigo-800 border-indigo-200",
  },
  dismissed: {
    label: "👎 已毙掉",
    cls: "bg-rose-50 text-rose-800 border-rose-200",
  },
};

export function FeedbackBadge({ feedback }: { feedback: UserFeedback }) {
  const meta = FEEDBACK_META[feedback] || FEEDBACK_META.unreviewed;
  return (
    <span className={`inline-flex items-center px-2 py-0.5 rounded-md text-[13px] font-medium border ${meta.cls}`}>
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
      ? "bg-blue-50 text-blue-800 border-blue-200"
      : stage === "validating"
      ? "bg-amber-50 text-amber-800 border-amber-200"
      : stage === "launched"
      ? "bg-emerald-50 text-emerald-800 border-emerald-200"
      : "bg-slate-100 text-slate-600 border-slate-200";

  return (
    <span className={`inline-flex items-center px-2 py-0.5 rounded-md text-[13px] font-medium border ${cls}`}>
      {WORKFLOW_STAGE_LABELS[stage] || stage}
    </span>
  );
}
