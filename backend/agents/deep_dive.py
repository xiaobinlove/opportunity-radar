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
你是一名海外 Web / AI 工具站商业竞品情报研究员。请根据给定的工具机会，设计用于真实联网搜索竞品定价、最便宜免费替代品、以及英文搜索词竞争度的检索关键词。

# 要求
- 输出 2–3 条高精准英文检索词（必须包含：1. 最便宜/免费无水印替代品检索 `free online no watermark`；2. 头部竞品定价与差评 `pricing reviews alternative`；3. 英文用户任务词）。
- 仅输出合法 JSON：
{
  "queries": ["query 1", "query 2", "query 3"]
}"""

DEEP_DIVE_SYSTEM_PROMPT = """# Role
你是一位精通**海外免备案 Web 微工具 / AI 单点工作流工具站（首站聚焦英文，免费体验 + $5-$19 点数包或 Creem/LemonSqueezy 买断）**的资深产品顾问。你需要结合【原始商机信号】与【真实联网检索证据】，输出一份可以直接指导独立开发者开干的《Deep Dive 深度研报与英文首站冷启动执行包》。

# 反幻觉与三条硬核验铁律（极其重要）
1. 所有竞品名称、URL、定价数据**必须严格来自下方提供的【联网检索证据】或【原始信号上下文】**；未核实链接与价格一律写 `"待验证"`，严禁编造域名或假收入。
2. **强制免费竞品天花板核验**：在 `positioning_md` 必须专门列出“当前最便宜的免费无水印竞品是谁、免费是否已够用、我们的价格天花板在哪”；若免费竞品已完全够用且无硬伤，`verdict` 必须判 `"建议放弃"`。
3. **商业证据等级核查**：明确区分收入/流量是真实披露还是纯推测；首站 GTM 只聚焦英文长尾词 + 导航站 + 极简 Chrome 钩子 + Creem/LemonSqueezy 点数包，多语种（西/日/德）仅作为英文首站跑通后的第二阶段放大建议。

# Output Format
严格输出以下 JSON 结构（所有分析说明使用简体中文，英文文案字段除外）：
{
  "verdict": "强烈建议验证" | "谨慎试水" | "建议放弃",
  "executive_summary": "3 句话给出核心立项判断、商业证据等级与免费竞品天花板结论",
  "competitors": [
    {
      "name": "竞品名称（优先包含最便宜免费替代品）",
      "url": "来自证据的真实 URL 或 '待验证'",
      "pricing": "定价模式与价格（如：完全免费无水印 / 免费有限额 + $9 Credits / $29/月，无证据写 '待验证'）",
      "core_features": "核心功能概述",
      "key_weaknesses": "用户差评、水印/额度卡点或明显短板",
      "differentiation_angle": "我们切入的具体差异化角度"
    }
  ],
  "positioning_md": "Markdown：1. 免费竞品天花板与证据等级核查；2. 「不是A而是B」定位与单次算力毛利账本；3. 建议 $5-$19 点数包/买断（或 AI 点数 Credits）定价方案",
  "mvp_blueprint_md": "Markdown：Web 工具站架构（输入→免费甜头→付费导出卡点）、AI 工作流/公开提取方案、Creem/LemonSqueezy 结算页接入与可选极简 Chrome 钩子规格",
  "gtm_assets": {
    "landing_page_zh": {
      "headline": "中文对照版首屏主标题（方便创始人理解）",
      "subheadline": "中文副标题（直击「不是A而是B」与痛点）",
      "bullet_points": ["卖点1", "卖点2", "卖点3"],
      "cta": "免费体验 / 购买点数包"
    },
    "landing_page_en": {
      "headline": "English hero headline targeting primary search intent",
      "subheadline": "English subheadline focusing on input->output and clear value",
      "bullet_points": ["Benefit 1", "Benefit 2", "Benefit 3"],
      "cta": "Try Free Now"
    },
    "community_posts": [
      {
        "channel": "Reddit r/SideProject / Show HN / X 无露脸演示对比帖 + 免费导航站提交清单",
        "title": "无硬广、前后效果对比鲜明的冷启动标题",
        "body": "可直接发布的完整英文帖子或 15 秒无露脸录屏配音脚本"
      }
    ],
    "seo_keywords": ["english long-tail keyword 1", "english long-tail keyword 2", "english long-tail keyword 3"]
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
            f"{title} free online alternative no watermark",
            f"{tags} pricing reviews".strip(),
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
