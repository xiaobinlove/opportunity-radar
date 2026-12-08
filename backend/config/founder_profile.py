from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

FOUNDER_PROFILE_PRESETS: dict[str, list[str]] = {
    "skills": [
        "TypeScript / Next.js",
        "Python / FastAPI",
        "Chrome 浏览器扩展",
        "Shopify App / Remix",
        "AI / LLM 工作流",
        "WordPress 插件 / PHP",
        "自动化脚本 (n8n/Make)",
        "数据分析与爬虫",
    ],
    "channels_assets": [
        "海外独立开发社区 (X/Reddit/PH)",
        "SEO / 英文内容博客",
        "Chrome / Shopify 商店流量",
        "中文技术/AI 公众号或小红书",
        "私域社群 / Newsletter",
        "B2B 冷启动外联能力",
        "零受众从零冷启动",
    ],
    "preferred_models": [
        "微工具 / 单点效率插件",
        "垂直行业小 SaaS (月订阅)",
        "竞品差评平替",
        "开源项目托管封装",
        "API / 自动化集成工具",
        "一次性买断小工具",
    ],
    "hard_exclusions": [
        "重资产 / 线下履约",
        "强牌照监管 (金融/医疗/法律执业)",
        "纯体力低价外包",
        "重运营双边市场 / 社交平台",
        "需自研训练底层大模型",
        "纯 C 端免费娱乐工具",
        "高频人工客服重交付",
    ],
}


class FounderProfile(BaseModel):
    """创始人硬约束画像：用于定义技能栈、已有渠道、时间预算与硬排斥项。"""

    skills: list[str] = Field(default_factory=list)
    channels_assets: list[str] = Field(default_factory=list)
    weekly_hours: int = Field(default=15, ge=1, le=80)
    target_mrr_usd: int = Field(default=2000, ge=0, le=1000000)
    preferred_models: list[str] = Field(default_factory=list)
    hard_exclusions: list[str] = Field(default_factory=list)
    bio_notes: str = Field(default="", max_length=1000)


def normalize_founder_profile(raw: dict[str, Any] | None) -> dict[str, Any]:
    """标准化创始人画像字典（缺失字段自动填充默认值）。"""
    if not isinstance(raw, dict):
        return FounderProfile().model_dump()
    clean_payload = {
        "skills": [str(x).strip() for x in (raw.get("skills") or []) if str(x).strip()],
        "channels_assets": [
            str(x).strip() for x in (raw.get("channels_assets") or []) if str(x).strip()
        ],
        "weekly_hours": raw.get("weekly_hours", 15),
        "target_mrr_usd": raw.get("target_mrr_usd", 2000),
        "preferred_models": [
            str(x).strip() for x in (raw.get("preferred_models") or []) if str(x).strip()
        ],
        "hard_exclusions": [
            str(x).strip() for x in (raw.get("hard_exclusions") or []) if str(x).strip()
        ],
        "bio_notes": str(raw.get("bio_notes") or "").strip(),
    }
    return FounderProfile.model_validate(clean_payload).model_dump()


def is_founder_profile_configured(profile: dict[str, Any] | None) -> bool:
    """判断用户是否填写了至少一项技能、渠道、偏好、排斥或说明。"""
    if not isinstance(profile, dict):
        return False
    return bool(
        profile.get("skills")
        or profile.get("channels_assets")
        or profile.get("preferred_models")
        or profile.get("hard_exclusions")
        or str(profile.get("bio_notes") or "").strip()
    )


def format_founder_profile_for_triage(profile: dict[str, Any] | None) -> str:
    """生成注入阶段 1 初筛 Prompt 的创始人硬排斥与偏好片段。"""
    if not is_founder_profile_configured(profile):
        return ""
    norm = normalize_founder_profile(profile)
    lines: list[str] = []
    if norm["hard_exclusions"]:
        lines.append(
            "- 创始人明确硬排斥方向（若信号核心落入以下方向请判 pass: false）："
            + "、".join(norm["hard_exclusions"])
        )
    if norm["preferred_models"]:
        lines.append(
            "- 创始人优先关注产品形态：" + "、".join(norm["preferred_models"])
        )
    if norm["skills"]:
        lines.append("- 创始人核心技能栈：" + "、".join(norm["skills"]))
    if not lines:
        return ""
    return "\n# 创始人硬约束条件（初筛把关）\n" + "\n".join(lines) + "\n"


def format_founder_profile_for_scorer(profile: dict[str, Any] | None) -> str:
    """生成注入阶段 2 Scorer 的创始人画像片段；未配置时返回默认独立开发者基线。"""
    if not is_founder_profile_configured(profile):
        return (
            "\n# 创始人画像（当前未自定义，按默认 1 人独立全栈开发者基线评估个人适配度）\n"
            "- 默认技能栈：全栈 Web / 浏览器扩展 / 轻量 SaaS / AI 工作流集成\n"
            "- 默认时间预算：每周约 15 小时业余或兼职推进，追求 1–2 周上线 MVP\n"
            "- 默认偏好：低运维成本的微工具与订阅产品，排斥重资产、强牌照与重人工交付\n"
        )

    norm = normalize_founder_profile(profile)
    lines = ["\n# 创始人显式画像（用于客观评估第二轴 personal_fit_score）"]
    if norm["skills"]:
        lines.append(f"- 核心技能栈：{', '.join(norm['skills'])}")
    if norm["channels_assets"]:
        lines.append(f"- 已有分发渠道与资产：{', '.join(norm['channels_assets'])}")
    lines.append(
        f"- 每周可投入时间：{norm['weekly_hours']} 小时/周 | 目标月收入：${norm['target_mrr_usd']} MRR"
    )
    if norm["preferred_models"]:
        lines.append(f"- 偏好产品形态：{', '.join(norm['preferred_models'])}")
    if norm["hard_exclusions"]:
        lines.append(
            f"- 绝对排斥（命中任意项则 personal_fit_score 严控 <= 40 分）：{', '.join(norm['hard_exclusions'])}"
        )
    if norm["bio_notes"]:
        lines.append(f"- 补充说明：{norm['bio_notes']}")
    return "\n".join(lines) + "\n"
