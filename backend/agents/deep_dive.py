from __future__ import annotations

import logging
from typing import Any, Literal

from pydantic import BaseModel, Field

from agents.researcher import WebEvidence, WebResearcher
from config.settings import Settings
from db.repository import BaseRepository
from pipeline.llm_client import LLMClient
from pipeline.notifier import Notifier

logger = logging.getLogger("opportunity_radar.deep_dive")

QUERY_PLANNER_PROMPT = """# Role
你是一名商业竞品情报研究员。请根据给定的微工具/SaaS/插件机会，设计用于真实联网搜索现有竞品、定价页和商店评价的检索关键词。

# 要求
- 输出 2–3 条高精准检索词，优先英文（覆盖 Shopify App Store / Chrome Web Store / SaaS 定价与替代品）。
- 仅输出合法 JSON：
{
  "queries": ["query 1", "query 2", "query 3"]
}"""

DEEP_DIVE_SYSTEM_PROMPT = """# Role
你是一位精通微工具、垂直小 SaaS 与浏览器/电商插件的资深独立产品顾问。你需要结合【原始商机信号】与【真实联网检索证据】，输出一份可以直接指导 7 天立项落地的《Deep Dive 深度研报与冷启动执行包》。

# 反幻觉铁律（极其重要）
1. 所有竞品名称、URL、定价数据**必须严格来自下方提供的【联网检索证据】或【原始信号上下文】**。
2. 如果检索证据中没有某个竞品的直接 URL 或明确价格，必须在对应字段明确写 `"待验证"`，**严禁凭借记忆编造不存在的域名或精确价格**。
3. `mvp_blueprint_md` 与 `gtm_assets` 必须高度可复制、具体到插件形态/技术栈/页面结构、双语 Landing Page 文案与真实可发帖的社区草稿，禁止空洞套话。

# Output Format
严格输出以下 JSON 结构（所有分析说明使用简体中文，英文文案字段除外）：
{
  "verdict": "强烈建议验证" | "谨慎试水" | "建议放弃",
  "executive_summary": "3 句话给出核心立项判断、最大差异化筹码与主要卡点",
  "competitors": [
    {
      "name": "竞品名称",
      "url": "来自证据的真实 URL 或 '待验证'",
      "pricing": "定价模式与价格（如无证据写 '待验证'）",
      "core_features": "核心功能概述",
      "key_weaknesses": "用户差评或明显短板",
      "differentiation_angle": "我们切入的具体差异化角度"
    }
  ],
  "positioning_md": "Markdown：差异化定位（砍掉什么重功能、只做哪 1 个痛点、建议定价锚点与收支测算）",
  "mvp_blueprint_md": "Markdown：载体选型（Chrome MV3 / Shopify App / Web 微工具）、核心页面与 API 清单、Day 1–Day 7 拆解里程碑",
  "gtm_assets": {
    "landing_page_zh": {
      "headline": "中文首屏主标题",
      "subheadline": "中文副标题（直击痛点与 ROI）",
      "bullet_points": ["卖点1", "卖点2", "卖点3"],
      "cta": "行动号召按钮文案"
    },
    "landing_page_en": {
      "headline": "English hero headline",
      "subheadline": "English subheadline focusing on pain point and ROI",
      "bullet_points": ["Benefit 1", "Benefit 2", "Benefit 3"],
      "cta": "CTA button copy"
    },
    "community_posts": [
      {
        "channel": "Reddit r/shopify / IndieHackers / X 等具体渠道",
        "title": "无硬广、高共鸣的调研或冷启动标题",
        "body": "可直接发布的完整帖子正文草稿"
      }
    ],
    "seo_keywords": ["长尾词1", "长尾词2", "长尾词3"]
  }
}"""


class QueryPlanOutput(BaseModel):
    queries: list[str] = Field(default_factory=list)


class CompetitorItem(BaseModel):
    name: str
    url: str = "待验证"
    pricing: str = "待验证"
    core_features: str = ""
    key_weaknesses: str = ""
    differentiation_angle: str = ""


class LandingPageCopy(BaseModel):
    headline: str
    subheadline: str
    bullet_points: list[str] = Field(default_factory=list)
    cta: str = "立即免费试用"


class CommunityPostDraft(BaseModel):
    channel: str
    title: str
    body: str


class GtmAssets(BaseModel):
    landing_page_zh: LandingPageCopy
    landing_page_en: LandingPageCopy
    community_posts: list[CommunityPostDraft] = Field(default_factory=list)
    seo_keywords: list[str] = Field(default_factory=list)


class DeepDiveOutput(BaseModel):
    verdict: Literal["强烈建议验证", "谨慎试水", "建议放弃"]
    executive_summary: str
    competitors: list[CompetitorItem] = Field(default_factory=list)
    positioning_md: str
    mvp_blueprint_md: str
    gtm_assets: GtmAssets


class DeepDiveAgent:
    """4 步联网深挖 Agent：检索词规划 → 强制联网检索 → 竞品与 MVP 研报综合 → 落库与通知。"""

    def __init__(
        self,
        settings: Settings,
        repository: BaseRepository,
        llm_client: LLMClient | None = None,
        researcher: WebResearcher | None = None,
        notifier: Notifier | None = None,
    ) -> None:
        self.settings = settings
        self.repository = repository
        self.llm_client = llm_client or LLMClient(settings)
        self.researcher = researcher or WebResearcher(settings)
        self.notifier = notifier or Notifier(settings)

    async def plan_queries(self, opp: dict[str, Any]) -> list[str]:
        max_q = max(1, self.settings.deep_dive_max_queries)
        user_prompt = (
            f"机会标题：{opp.get('title', '')}\n"
            f"分类：{opp.get('category', '')}\n"
            f"目标人群：{opp.get('target_audience', '')}\n"
            f"核心痛点：{opp.get('pain_point_summary', '')}\n"
            f"标签：{', '.join(opp.get('tags') or [])}"
        )
        try:
            raw = await self.llm_client.chat_json(
                model=self.settings.llm_triage_model,
                system_prompt=QUERY_PLANNER_PROMPT,
                user_prompt=user_prompt,
                temperature=0.2,
                reasoning_effort=self.settings.llm_triage_reasoning_effort,
            )
            parsed = QueryPlanOutput.model_validate(raw)
            clean = [q.strip() for q in parsed.queries if q and q.strip()][:max_q]
            if clean:
                return clean
        except Exception as exc:
            logger.warning("LLM 生成深挖检索词失败，回退启发式检索词: %s", exc)

        title = str(opp.get("title") or "").strip()
        tags = " ".join(str(t) for t in (opp.get("tags") or [])[:3])
        return [
            f"{title} alternative pricing",
            f"{tags} plugin software reviews".strip(),
        ][:max_q]

    async def synthesize_report(
        self,
        opp: dict[str, Any],
        linked_signals: list[dict[str, Any]],
        evidences: list[WebEvidence],
    ) -> DeepDiveOutput:
        signal_lines = [
            f"- [{s.get('source_platform')}] {s.get('title')} ({s.get('url')})\n  摘要：{s.get('triage_core_evidence') or ''}"
            for s in linked_signals[:5]
        ]
        evidence_lines = [
            (
                f"[{idx}] 标题：{ev.title}\n"
                f"URL：{ev.url}\n"
                f"检索词：{ev.query}\n"
                f"正文摘要：{ev.content or ev.snippet}"
            )
            for idx, ev in enumerate(evidences, start=1)
        ]

        user_prompt = (
            "## 一、原始商机卡片\n"
            f"- 标题：{opp.get('title', '')}\n"
            f"- 分类：{opp.get('category', '')} | 评分：{opp.get('total_score', 0)}/100\n"
            f"- 目标人群：{opp.get('target_audience', '')}\n"
            f"- 核心痛点：{opp.get('pain_point_summary', '')}\n"
            f"- 核心证据：{opp.get('core_evidence', '')}\n"
            f"- 初步变现假设：{opp.get('monetization_model', '')}\n"
            f"- 初步 MVP 建议：{opp.get('mvp_action', '')}\n\n"
            "## 二、关联原始采集信号\n"
            + ("\n".join(signal_lines) if signal_lines else "（暂无关联原始信号）")
            + "\n\n## 三、真实联网检索证据（以下 URL 与数据为真实抓取结果）\n"
            + ("\n\n".join(evidence_lines) if evidence_lines else "（本次未能抓到外部网页，请严格将未知竞品链接与价格标为 '待验证'）")
        )

        raw_json = await self.llm_client.chat_json(
            model=self.settings.llm_scorer_model,
            system_prompt=DEEP_DIVE_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            temperature=0.3,
            reasoning_effort=self.settings.llm_scorer_reasoning_effort,
        )
        return DeepDiveOutput.model_validate(raw_json)

    async def run(
        self, opportunity_id: str, notify_telegram: bool = True
    ) -> dict[str, Any]:
        opp = self.repository.get_opportunity_by_id(opportunity_id)
        if not opp:
            raise ValueError(f"Opportunity not found: {opportunity_id}")

        self.repository.update_opportunity_deep_dive_status(opportunity_id, "running")
        if opp.get("workflow_stage") == "inbox":
            self.repository.update_opportunity_workflow_stage(opportunity_id, "researching")

        try:
            queries = await self.plan_queries(opp)
            evidences = await self.researcher.research_queries(
                queries, max_total_sources=self.settings.deep_dive_max_sources
            )
            linked_signals = self.repository.get_linked_raw_signals(opportunity_id, limit=5)
            report_output = await self.synthesize_report(opp, linked_signals, evidences)

            estimated_cost = round(0.05 + 0.03 * len(evidences), 4)
            citations = [
                {
                    "title": ev.title,
                    "url": ev.url,
                    "query": ev.query,
                    "provider": ev.provider,
                }
                for ev in evidences
            ]
            saved_report = self.repository.create_opportunity_report(
                {
                    "opportunity_id": opportunity_id,
                    "verdict": report_output.verdict,
                    "executive_summary": report_output.executive_summary,
                    "competitors_json": [c.model_dump() for c in report_output.competitors],
                    "positioning_md": report_output.positioning_md,
                    "mvp_blueprint_md": report_output.mvp_blueprint_md,
                    "gtm_assets_json": report_output.gtm_assets.model_dump(),
                    "citations_json": citations,
                    "estimated_cost_usd": estimated_cost,
                }
            )
            self.repository.update_opportunity_deep_dive_status(opportunity_id, "done")
            logger.info(
                "Deep Dive 完成: opp=%s, version=v%s, verdict=%s, citations=%d",
                opportunity_id,
                saved_report.get("version"),
                saved_report.get("verdict"),
                len(citations),
            )

            if notify_telegram and self.settings.has_telegram:
                try:
                    await self.notifier.send_deep_dive_report_summary(opp, saved_report)
                except Exception as exc:
                    logger.warning("推送 Telegram 深挖摘要失败（不影响研报入库）: %s", exc)

            return saved_report
        except Exception as exc:
            logger.exception("Deep Dive 执行失败 (opp=%s): %s", opportunity_id, exc)
            try:
                self.repository.update_opportunity_deep_dive_status(opportunity_id, "failed")
            except Exception:
                logger.warning("回写 deep_dive_status='failed' 失败")
            raise
