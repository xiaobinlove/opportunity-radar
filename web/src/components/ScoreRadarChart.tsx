import type { OpportunityScores } from "@/lib/types";

interface AxisItem {
  key: string;
  label: string;
  shortLabel: string;
  value: number;
  max: number;
}

function buildAxes(scores: OpportunityScores): AxisItem[] {
  const isMoneyPlay =
    scores.revenue_proof !== undefined ||
    scores.launch_speed_cost !== undefined;

  if (isMoneyPlay) {
    return [
      {
        key: "revenue_proof",
        label: "谁已经在赚（收入证据）",
        shortLabel: "谁在赚",
        value: Number(scores.revenue_proof || 0),
        max: 30,
      },
      {
        key: "launch_speed_cost",
        label: "启动成本与首笔收入速度",
        shortLabel: "启动速度",
        value: Number(scores.launch_speed_cost || 0),
        max: 25,
      },
      {
        key: "replicability",
        label: "可复制性（不靠大V/人脉）",
        shortLabel: "可复制性",
        value: Number(scores.replicability || 0),
        max: 20,
      },
      {
        key: "ceiling_sustainability",
        label: "天花板与可持续性",
        shortLabel: "天花板",
        value: Number(scores.ceiling_sustainability || 0),
        max: 15,
      },
      {
        key: "founder_alignment",
        label: "与你画像的匹配度",
        shortLabel: "画像匹配",
        value: Number(scores.founder_alignment || 0),
        max: 10,
      },
    ];
  }

  const isV20 =
    scores.cold_start_clarity !== undefined ||
    scores.monetization_margin !== undefined;

  if (isV20) {
    return [
      {
        key: "cold_start_clarity",
        label: "英文冷启动拿量确定性",
        shortLabel: "英文冷启动",
        value: Number(scores.cold_start_clarity || 0),
        max: 35,
      },
      {
        key: "monetization_margin",
        label: "首单付费与点数毛利",
        shortLabel: "付费毛利",
        value: Number(scores.monetization_margin || 0),
        max: 30,
      },
      {
        key: "entry_window",
        label: "新人进场窗口与切口",
        shortLabel: "进场窗口",
        value: Number(scores.entry_window || 0),
        max: 20,
      },
      {
        key: "lightweight_verifiability",
        label: "轻运维与10秒可验收",
        shortLabel: "轻运维验收",
        value: Number(scores.lightweight_verifiability || 0),
        max: 15,
      },
    ];
  }

  const isV2 =
    scores.mvp_feasibility !== undefined ||
    scores.retention_compounding !== undefined;

  if (isV2) {
    return [
      {
        key: "willingness_to_pay",
        label: "付费刚需强度",
        shortLabel: "付费刚需",
        value: Number(scores.willingness_to_pay || 0),
        max: 30,
      },
      {
        key: "mvp_feasibility",
        label: "MVP 产品化可行性",
        shortLabel: "MVP可行",
        value: Number(scores.mvp_feasibility || 0),
        max: 25,
      },
      {
        key: "competition_gap",
        label: "竞品缝隙与差异化",
        shortLabel: "竞品缝隙",
        value: Number(scores.competition_gap || 0),
        max: 20,
      },
      {
        key: "acquisition_clarity",
        label: "分发与获客清晰度",
        shortLabel: "分发获客",
        value: Number(scores.acquisition_clarity || 0),
        max: 15,
      },
      {
        key: "retention_compounding",
        label: "留存与复利潜力",
        shortLabel: "留存复利",
        value: Number(scores.retention_compounding || 0),
        max: 10,
      },
    ];
  }

  return [
    {
      key: "willingness_to_pay",
      label: "付费信号强度",
      shortLabel: "付费信号",
      value: Number(scores.willingness_to_pay || 0),
      max: 30,
    },
    {
      key: "ai_leverage",
      label: "AI 杠杆率",
      shortLabel: "AI杠杆",
      value: Number(scores.ai_leverage || 0),
      max: 25,
    },
    {
      key: "validation_speed",
      label: "验证速度",
      shortLabel: "验证速度",
      value: Number(scores.validation_speed || 0),
      max: 20,
    },
    {
      key: "competition_gap",
      label: "竞争与时间差",
      shortLabel: "竞争缝隙",
      value: Number(scores.competition_gap || 0),
      max: 15,
    },
    {
      key: "acquisition_clarity",
      label: "获客路径清晰度",
      shortLabel: "获客路径",
      value: Number(scores.acquisition_clarity || 0),
      max: 10,
    },
  ];
}

export function ScoreRadarChart({ scores }: { scores: OpportunityScores }) {
  const axes = buildAxes(scores);
  const cx = 120;
  const cy = 120;
  const maxR = 78;
  const levels = [0.2, 0.4, 0.6, 0.8, 1.0];

  const angleAt = (idx: number) => -Math.PI / 2 + (idx * 2 * Math.PI) / axes.length;

  const pointAt = (idx: number, ratio: number) => {
    const a = angleAt(idx);
    const r = maxR * ratio;
    return {
      x: cx + r * Math.cos(a),
      y: cy + r * Math.sin(a),
    };
  };

  const dataPoints = axes.map((axis, idx) => {
    const ratio = Math.max(0, Math.min(1, axis.value / axis.max));
    return pointAt(idx, ratio);
  });

  const dataPolygon = dataPoints
    .map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`)
    .join(" ");

  return (
    <div className="space-y-4">
      <div className="flex justify-center">
        <svg
          viewBox="0 0 240 240"
          className="w-56 h-56 overflow-visible"
          role="img"
          aria-label="五维机会能力雷达图"
        >
          {/* Concentric pentagon grid */}
          {levels.map((lv) => {
            const pts = axes
              .map((_, idx) => {
                const p = pointAt(idx, lv);
                return `${p.x.toFixed(1)},${p.y.toFixed(1)}`;
              })
              .join(" ");
            return (
              <polygon
                key={lv}
                points={pts}
                fill="none"
                stroke="#CBD5E1"
                strokeWidth="1"
              />
            );
          })}

          {/* Axis spokes */}
          {axes.map((axis, idx) => {
            const outer = pointAt(idx, 1);
            const labelPt = pointAt(idx, 1.24);
            return (
              <g key={axis.key}>
                <line
                  x1={cx}
                  y1={cy}
                  x2={outer.x}
                  y2={outer.y}
                  stroke="#CBD5E1"
                  strokeWidth="1"
                />
                <text
                  x={labelPt.x}
                  y={labelPt.y}
                  textAnchor="middle"
                  dominantBaseline="middle"
                  className="fill-slate-600 text-[11px] font-medium"
                >
                  {axis.shortLabel}
                </text>
              </g>
            );
          })}

          {/* Filled radar area */}
          <polygon
            points={dataPolygon}
            fill="rgba(29, 78, 216, 0.14)"
            stroke="#1D4ED8"
            strokeWidth="2"
            strokeLinejoin="round"
          />

          {/* Data vertices */}
          {dataPoints.map((p, idx) => (
            <circle
              key={axes[idx].key}
              cx={p.x}
              cy={p.y}
              r="3.5"
              fill="#1D4ED8"
              stroke="#FFFFFF"
              strokeWidth="1.5"
            />
          ))}
        </svg>
      </div>

      {/* Breakdown bars */}
      <div className="space-y-2.5">
        {axes.map((axis) => {
          const pct = Math.round((axis.value / axis.max) * 100);
          return (
            <div key={axis.key} className="space-y-1">
              <div className="flex items-center justify-between text-[13px]">
                <span className="text-slate-700">{axis.label}</span>
                <span className="font-mono tabular-nums text-slate-900 font-medium">
                  {axis.value} / {axis.max}
                </span>
              </div>
              <div className="h-1.5 rounded-full bg-slate-200 overflow-hidden">
                <div
                  className="h-full rounded-full bg-gradient-to-r from-blue-600 to-emerald-600 transition-[width] duration-200"
                  style={{ width: `${Math.min(100, Math.max(0, pct))}%` }}
                />
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
