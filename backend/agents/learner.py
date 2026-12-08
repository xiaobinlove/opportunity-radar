from __future__ import annotations

import logging
from collections import Counter
from typing import Any

from pydantic import BaseModel, Field

from config.settings import Settings
from db.repository import BaseRepository
from pipeline.llm_client import LLMClient

logger = logging.getLogger("opportunity_radar.learner")

STAR_REASON_TAGS: list[str] = [
    "付费痛点极强",
    "竞品又贵又烂",
    "1周可出MVP",
    "获客路径明确",
    "擅长该赛道",
]

DISMISS_REASON_TAGS: list[str] = [
    "红海/大厂已做",
    "伪需求/难收钱",
    "开发太重/强牌照",
    "纯外包非产品",
    "不感兴趣赛道",
]

VALIDATION_OUTCOME_WEIGHTS: dict[str, tuple[int, str]] = {
    "first_revenue": (5, "🚀 已获首单"),
    "paid_intent": (4, "💰 已有付费意向"),
    "interview_positive": (3, "💬 访谈正向"),
    "landing_page": (2, "🧪 已发落地页"),
    "none": (1, ""),
}


def compute_sample_weight(sample: dict[str, Any]) -> tuple[int, str]:
    """根据下游验证动作深度给出正样本权重（首单 5x > 付费意向 4x > 访谈 3x > 落地页 2x > 仅收藏 1x）。"""
    outcome = str(sample.get("validation_outcome") or "none")
    w, label = VALIDATION_OUTCOME_WEIGHTS.get(outcome, (1, ""))
    stage = str(sample.get("workflow_stage") or "inbox")
    if stage == "launched" and w < 5:
        return 5, "🚀 已上线"
    if stage == "validating" and w < 3:
        return 3, "⚡ 验证中"
    if stage == "researching" and w < 2:
        return 2, "🔍 已深挖"
    return w, label

LEARNER_SYSTEM_PROMPT = """# Role
你是一位商业机会雷达的偏好校准师。你需要分析产品创始人近期【⭐ 收藏】与【👎 毙掉】的商机样本及标注理由，提炼一份精炼、可直接注入 AI 筛选 Prompt 的《个人选品偏好画像》。

# 要求
1. `summary_md` 控制在 280 字以内，必须具体指出：偏好什么载体/定价/痛点特征，明确排斥什么伪需求或重资产方向，禁止空洞套话。
2. `preferred_patterns` 输出 3–5 条精炼正向特征短句。
3. `rejected_patterns` 输出 3–5 条精炼排斥特征短句。
4. `suggested_blacklist` 仅当反复出现同类型噪音词时建议 1–4 个短屏蔽词；没有则输出空列表 `[]`。

# Output Format
严格输出以下合法 JSON：
{
  "summary_md": "精炼 Markdown 偏好规则（不超过 280 字）",
  "preferred_patterns": ["偏好特征1", "偏好特征2"],
  "rejected_patterns": ["排斥特征1", "排斥特征2"],
  "suggested_blacklist": ["可选建议屏蔽词"]
}"""


class PreferenceProfileOutput(BaseModel):
    summary_md: str = Field(min_length=1)
    preferred_patterns: list[str] = Field(default_factory=list)
    rejected_patterns: list[str] = Field(default_factory=list)
    suggested_blacklist: list[str] = Field(default_factory=list)


class PreferenceLearner:
    """从用户的收藏/毙掉理由中提炼全局选品偏好画像，持续反哺 Triage 与 Scorer。"""

    def __init__(
        self,
        settings: Settings,
        repository: BaseRepository,
        *,
        llm_client: LLMClient | None = None,
    ) -> None:
        self.settings = settings
        self.repository = repository
        self.llm_client = llm_client or LLMClient(settings)

    @staticmethod
    def _format_sample_lines(samples: list[dict[str, Any]], label: str) -> str:
        if not samples:
            return f"（暂无 {label} 样本）"
        ordered = sorted(
            samples,
            key=lambda s: (compute_sample_weight(s)[0], int(s.get("total_score") or 0)),
            reverse=True,
        )
        lines: list[str] = []
        for idx, s in enumerate(ordered, start=1):
            tags = [str(t) for t in (s.get("feedback_tags") or []) if t]
            note = str(s.get("user_notes") or "").strip()
            weight, weight_label = compute_sample_weight(s)
            weight_tag = f" · 权重{weight}x" + (f" {weight_label}" if weight_label else "") if weight > 1 else ""
            reason_parts = []
            if tags:
                reason_parts.append("标签=" + "、".join(tags))
            if note:
                reason_parts.append("备注=" + note)
            reason_str = f" ｜ 理由：{'；'.join(reason_parts)}" if reason_parts else ""
            lines.append(
                f"{idx}. [{s.get('total_score', 0)}分 · {s.get('category', '')}{weight_tag}] "
                f"{s.get('title', '')} —— {str(s.get('pain_point_summary') or '')[:140]}{reason_str}"
            )
        return "\n".join(lines)

    def _build_fallback_profile(
        self,
        starred: list[dict[str, Any]],
        dismissed: list[dict[str, Any]],
    ) -> PreferenceProfileOutput:
        star_tags = Counter(
            str(t) for s in starred for t in (s.get("feedback_tags") or []) if t
        )
        star_cats = Counter(str(s.get("category") or "") for s in starred if s.get("category"))
        drop_tags = Counter(
            str(t) for s in dismissed for t in (s.get("feedback_tags") or []) if t
        )
        drop_cats = Counter(str(s.get("category") or "") for s in dismissed if s.get("category"))

        preferred_patterns: list[str] = []
        if star_cats:
            preferred_patterns.append(
                "高频收藏赛道：" + "、".join(k for k, _ in star_cats.most_common(3))
            )
        if star_tags:
            preferred_patterns.append(
                "核心看重信号：" + "、".join(k for k, _ in star_tags.most_common(3))
            )
        for s in starred[:2]:
            note = str(s.get("user_notes") or "").strip()
            if note:
                preferred_patterns.append(f"正向线索：{s.get('title', '')}（{note[:60]}）")
        if not preferred_patterns and starred:
            preferred_patterns.append(f"已收藏 {len(starred)} 条高潜微工具方向，优先关注痛点明确且可快速上线的插件")

        rejected_patterns: list[str] = []
        if drop_tags:
            rejected_patterns.append(
                "常见淘汰原因：" + "、".join(k for k, _ in drop_tags.most_common(3))
            )
        if drop_cats:
            rejected_patterns.append(
                "谨慎控制赛道：" + "、".join(k for k, _ in drop_cats.most_common(2))
            )
        for s in dismissed[:2]:
            note = str(s.get("user_notes") or "").strip()
            if note:
                rejected_patterns.append(f"反例避坑：{s.get('title', '')}（{note[:60]}）")
        if not rejected_patterns and dismissed:
            rejected_patterns.append(f"已淘汰 {len(dismissed)} 条高分低质/不匹配方向，避免重复推荐")

        lines = [
            f"基于近期 {len(starred)} 条收藏与 {len(dismissed)} 条毙掉反馈提炼：",
            "- **偏好方向**：" + ("；".join(preferred_patterns) if preferred_patterns else "待积累更多正样本"),
            "- **排斥方向**：" + ("；".join(rejected_patterns) if rejected_patterns else "待积累更多负样本"),
        ]
        return PreferenceProfileOutput(
            summary_md="\n".join(lines),
            preferred_patterns=preferred_patterns,
            rejected_patterns=rejected_patterns,
            suggested_blacklist=[],
        )

    async def distill_profile(self, *, limit_per_side: int = 20) -> dict[str, Any]:
        """汇总收藏与毙掉理由并提炼写入 preference_profiles 表。"""
        starred = self.repository.list_feedback_samples(
            feedback="starred", limit=limit_per_side
        )
        dismissed = self.repository.list_feedback_samples(
            feedback="dismissed", limit=limit_per_side
        )
        if not starred and not dismissed:
            raise ValueError("暂无收藏或毙掉反馈样本，请先标记几条机会后再提炼偏好画像。")

        has_llm_key = bool(
            self.settings.openai_api_key
            or self.settings.deepseek_api_key
            or self.settings.gemini_api_key
        )
        output: PreferenceProfileOutput
        if has_llm_key:
            try:
                user_prompt = (
                    f"## 一、用户 ⭐ 收藏的正向样本（{len(starred)} 条）\n"
                    + self._format_sample_lines(starred, "收藏")
                    + f"\n\n## 二、用户 👎 毙掉的负向样本（{len(dismissed)} 条）\n"
                    + self._format_sample_lines(dismissed, "毙掉")
                )
                raw_json = await self.llm_client.chat_json(
                    model=self.settings.llm_scorer_model,
                    system_prompt=LEARNER_SYSTEM_PROMPT,
                    user_prompt=user_prompt,
                    temperature=0.2,
                    reasoning_effort=self.settings.llm_scorer_reasoning_effort,
                )
                output = PreferenceProfileOutput.model_validate(raw_json)
            except Exception as exc:
                logger.warning("LLM 提炼偏好画像失败，降级使用统计模板: %s", exc)
                output = self._build_fallback_profile(starred, dismissed)
        else:
            output = self._build_fallback_profile(starred, dismissed)

        return self.repository.upsert_preference_profile(
            {
                "summary_md": output.summary_md,
                "preferred_patterns": output.preferred_patterns,
                "rejected_patterns": output.rejected_patterns,
                "suggested_blacklist": output.suggested_blacklist,
                "sample_counts": {
                    "starred": len(starred),
                    "dismissed": len(dismissed),
                },
            },
            profile_key="default",
        )
