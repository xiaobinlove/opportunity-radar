from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from config.settings import Settings
from db.repository import BaseRepository
from pipeline.dedup import DedupCandidate
from pipeline.llm_client import LLMClient

logger = logging.getLogger(__name__)

SCORER_SYSTEM_PROMPT = """# Role
你是一位精通独立开发、AI 商业化交付与跨市场信息差套利的实战型增长顾问。你需要对初筛通过的商业信号进行冷酷评估，生成可直接用于决策的“机会雷达卡片”。

# User Context（用于校准落地可行性）
- 关注方向：不限于 SaaS，同等重视 AI 降维交付服务（Agency）、虚拟数字商品/模板、跨语言信息差搬运、开源项目托管封装。
- 资源约束：个人或 1–2 人小团队，希望在 1–2 周内以极低成本验证第一笔收款，不碰重资产、强牌照或需要烧钱买量的红海项目。

# 评分标准（严格按权重打分，宁严勿宽，严禁无脑给高分）
1. **付费信号强度（0–30 分）**：
   - 25–30：原文出现具体报价、预算、竞品订阅费吐槽或高频外包单。
   - 15–24：有明确刚需痛点，但未直接提及金额，需进一步验证付费意愿。
   - 0–14：仅为“有趣/好玩”或弱需求，难以让用户掏钱。
2. **AI 杠杆率（0–25 分）**：
   - 20–25：用现有大模型/工作流/生图视频工具可将交付成本降低 80% 以上，或一人即可批量交付。
   - 10–19：AI 可提效 30%–50%，但仍需较多人工沟通或非标开发。
   - 0–9：AI 几乎帮不上忙，纯拼体力或传统资源。
3. **验证速度（0–20 分）**：
   - 16–20：无需写复杂代码，1 周内可通过接单、落地页预售、模板上架或发帖测试出真实转化。
   - 8–15：需 2–4 周开发 MVP。
   - 0–7：研发周期长、合规门槛高或冷启动极慢。
4. **竞争与时间差（0–15 分）**：
   - 12–15：处于细分冷门利基、跨语种空白期或新生态早期窗口。
   - 6–11：有一定竞品，但现有产品体验差/定价虚高，存在切入缝隙。
   - 0–5：已被大厂覆盖或同类套壳泛滥。
5. **获客路径清晰度（0–10 分）**：
   - 8–10：能精准定位客户聚集地（具体平台/关键词/社群），可零成本冷启动。
   - 4–7：需要持续做内容或 SEO 积累流量。
   - 0–3：完全不知道去哪找第一批付费客户。

# 写作铁律
- 所有判断必须基于原文事实，严禁脑补原文未提及的数据。
- `mvp_action` 必须具体到“先做什么、去哪发、怎么收第一笔钱”，禁止使用“做一个 AI 平台、加强营销推广”这类空话。
- 如果机会本质上是伪需求或已被巨头做烂，总分必须压低到 65 分以下。

# Output Format
严格输出以下 JSON 结构（所有字符串使用简体中文，专业术语可保留英文）：
{
  "title": "15 字以内的精准机会标题（点明人群 + 痛点/玩法）",
  "category": "付费痛点-微工具/SaaS" | "AI服务/工作流交付" | "虚拟商品/模板" | "跨市场信息差" | "开源封装/生态红利",
  "total_score": 0,
  "scores": {
    "willingness_to_pay": 0,
    "ai_leverage": 0,
    "validation_speed": 0,
    "competition_gap": 0,
    "acquisition_clarity": 0
  },
  "target_audience": "具体到职业、行业或平台角色的精准画像",
  "pain_point_summary": "2 句话讲清核心痛点或信息差所在，并引用原文关键证据",
  "monetization_model": "具体的收费模式与参考客单价区间（如：单次交付 299 元 / 月订阅 19 美元 / 模板卖 9.9 美元）",
  "mvp_action": "7 天内最低成本验证收款的 3 步具体做法",
  "acquisition_channel": "第一批种子客户最直接的获取渠道（具体到平台、板块或关键词）",
  "risks_and_traps": "最可能导致这个机会失败的 1–2 个现实风险",
  "tags": ["标签1", "标签2", "标签3"]
}"""

SCORER_USER_PROMPT_TEMPLATE = """- 平台：{source_platform}
- 原文链接：{source_url}
- 原始内容：
\"\"\"
{raw_content}
\"\"\""""


class OpportunityScores(BaseModel):
    willingness_to_pay: int = Field(ge=0, le=30)
    ai_leverage: int = Field(ge=0, le=25)
    validation_speed: int = Field(ge=0, le=20)
    competition_gap: int = Field(ge=0, le=15)
    acquisition_clarity: int = Field(ge=0, le=10)

    @property
    def computed_total(self) -> int:
        return (
            self.willingness_to_pay
            + self.ai_leverage
            + self.validation_speed
            + self.competition_gap
            + self.acquisition_clarity
        )


class OpportunityCard(BaseModel):
    title: str
    category: Literal[
        "付费痛点-微工具/SaaS",
        "AI服务/工作流交付",
        "虚拟商品/模板",
        "跨市场信息差",
        "开源封装/生态红利",
    ]
    total_score: int = 0
    scores: OpportunityScores
    target_audience: str
    pain_point_summary: str
    monetization_model: str
    mvp_action: str
    acquisition_channel: str
    risks_and_traps: str
    tags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def recalculate_total_score(self) -> "OpportunityCard":
        """强制以 5 维子分之和覆盖 total_score，防止大模型算术幻觉。"""
        self.total_score = self.scores.computed_total
        return self


def _engagement_priority(candidate: DedupCandidate) -> float:
    meta = candidate.triaged.raw_signal.get("engagement_meta") or {}
    return float(
        meta.get("stars_today")
        or meta.get("upvotes")
        or meta.get("likes")
        or meta.get("budget")
        or 0
    )


async def score_single_candidate(
    candidate: DedupCandidate,
    llm_client: LLMClient,
    settings: Settings,
) -> OpportunityCard:
    sig = candidate.triaged.raw_signal
    user_prompt = SCORER_USER_PROMPT_TEMPLATE.format(
        source_platform=sig.get("source_platform", "unknown"),
        source_url=sig.get("url", ""),
        raw_content=sig.get("raw_content", ""),
    )
    raw_json = await llm_client.chat_json(
        model=settings.llm_scorer_model,
        system_prompt=SCORER_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        temperature=0.3,
        reasoning_effort=settings.llm_scorer_reasoning_effort,
    )
    return OpportunityCard.model_validate(raw_json)


async def run_deep_scoring(
    candidates: list[DedupCandidate],
    repository: BaseRepository,
    llm_client: LLMClient,
    settings: Settings,
) -> tuple[list[dict[str, Any]], int]:
    """
    阶段 2：强模型 5 维深度评分与持久化。
    硬编码执行 MAX_DEEP_SCORE_PER_RUN 费用熔断截断。
    返回 (新入库的机会记录列表, 异常条数)。
    """
    if not candidates:
        return [], 0

    if len(candidates) > settings.max_deep_score_per_run:
        logger.warning(
            "触发费用熔断：待深评信号 %d 条超过上限 %d，按互动优先级截断。",
            len(candidates),
            settings.max_deep_score_per_run,
        )
        candidates = sorted(candidates, key=_engagement_priority, reverse=True)[
            : settings.max_deep_score_per_run
        ]

    semaphore = asyncio.Semaphore(max(1, settings.scorer_concurrency))
    created_opportunities: list[dict[str, Any]] = []
    error_count = 0

    async def _worker(cand: DedupCandidate) -> None:
        nonlocal error_count
        sig = cand.triaged.raw_signal
        async with semaphore:
            try:
                card = await score_single_candidate(cand, llm_client, settings)
                now_iso = datetime.now(timezone.utc).isoformat()
                evidence_url_item = {
                    "platform": sig.get("source_platform"),
                    "url": sig.get("url"),
                    "title": sig.get("title"),
                    "seen_at": now_iso,
                }
                opp_payload: dict[str, Any] = {
                    "title": card.title,
                    "category": card.category,
                    "total_score": card.total_score,
                    "scores": card.scores.model_dump(),
                    "target_audience": card.target_audience,
                    "pain_point_summary": card.pain_point_summary,
                    "monetization_model": card.monetization_model,
                    "mvp_action": card.mvp_action,
                    "acquisition_channel": card.acquisition_channel,
                    "risks_and_traps": card.risks_and_traps,
                    "tags": card.tags,
                    "core_evidence": cand.triaged.triage.core_evidence or sig.get("title", ""),
                    "evidence_urls": [evidence_url_item],
                    "source_platforms": [sig.get("source_platform", "unknown")],
                    "mention_count": 1,
                    "embedding": cand.embedding,
                }
                saved = repository.create_opportunity(opp_payload)
                repository.mark_signal_scored(
                    signal_id=sig["id"],
                    signal_type=cand.triaged.triage.signal_type,
                    core_evidence=opp_payload["core_evidence"],
                    opportunity_id=saved["id"],
                )
                created_opportunities.append(saved)
                logger.info(
                    "阶段 2 深评入库：[%d分] (%s) %s",
                    card.total_score,
                    card.category,
                    card.title,
                )
            except Exception as exc:
                logger.exception("阶段 2 深度评分异常 (signal_id=%s): %s", sig.get("id"), exc)
                repository.mark_signal_error(sig["id"], f"scorer_error: {exc}")
                error_count += 1

    await asyncio.gather(*(_worker(cand) for cand in candidates))
    logger.info(
        "阶段 2 深度评分完成：输入 %d 条 -> 新入库机会 %d 条，异常 %d 条",
        len(candidates),
        len(created_opportunities),
        error_count,
    )
    return created_opportunities, error_count
