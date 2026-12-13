from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

FOUNDER_PROFILE_PRESETS: dict[str, list[str]] = {
    "skills": [
        "AI Coding Agent 全栈开发",
        "TypeScript / Next.js",
        "Python / AI 工作流编排",
        "极简 Chrome 钩子扩展",
        "公开数据提取与多模态 API",
        "英文长尾 SEO 工具站架构",
        "Creem / LemonSqueezy 海外收款",
    ],
    "channels_assets": [
        "英文精准长尾/细分任务词 SEO 截流",
        "免费 AI/工具导航站铺量",
        "Chrome 商店免费插件钩子导流",
        "Reddit / Show HN / X 效果对比帖",
        "GitHub 开源脚本引流",
        "无露脸录屏/AI 口播短视频",
        "零受众从零冷启动",
    ],
    "preferred_models": [
        "免费体验 + $5-$19 点数包/买断 Web 工具",
        "高算力预充值 AI 点数（Credits）工具站",
        "英文细分场景刚需新工具站",
        "臃肿高价软件单点剥离",
        "爆款开源项目免部署网页版",
        "公开内容提取 + AI 二创工作流",
    ],
    "hard_exclusions": [
        "已有免费无水印且够用竞品覆盖核心功能",
        "企业核心交易/财务/订单重 SLA 脏活",
        "Shopify/电商平台重售后寄生插件",
        "ChatGPT 对话框可直接白嫖的纯文本套壳",
        "外行无法10秒肉眼验收的深奥行业（律所/医疗/税法）",
        "必须烧钱买量/人工冷邮件推销/真人露脸实拍",
        "违法盗号/恶意垃圾群发黑灰产",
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
            "\n# 创始人画像（当前未自定义，按 v2.0 海外 Web / AI 工具站独立开发者基线评估个人适配度）\n"
            "- 核心优势：有 AI 编程辅助，全栈 Web / 多步 AI 工作流 / 公开数据提取与极简 Chrome 钩子开发工作量与技术复杂度不是瓶颈\n"
            "- 首站冷启动：首站只聚焦英文精准长尾/细分任务词 SEO 截流、免费导航站铺量、Chrome 英文插件钩子导流及社区演示帖/开源引流；多语种仅作为英文首站跑通首单后的第二站放大手段，不作为首站冷启动底盘\n"
            "- 目标模式：海外免备案单点 Web 工具（Creem/LemonSqueezy 收美金），免费体验 + $5-$19 点数包/买断；高算力方向优先预充值 AI 点数（Credits）计费\n"
            "- 硬排斥：已有免费无水印且够用的工具覆盖核心功能、企业核心账务/订单重 SLA 脏活、Shopify 重售后寄生插件、ChatGPT 对话框薄套壳、外行无法 10 秒肉眼验收的深奥行业（法律/医疗/税法）\n"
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
