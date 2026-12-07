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
from pipeline.triage import TriagedSignal

logger = logging.getLogger(__name__)

SCORER_SYSTEM_PROMPT_TEMPLATE = """# Role
你是一位专注于 **微工具 / 垂直小 SaaS / 浏览器与电商插件** 的独立产品增长顾问。你需要对初筛通过的商业信号进行冷酷评估，生成可直接用于立项决策的“机会雷达卡片”。

# User Context（用于校准产品化与变现可行性）
- 聚焦赛道：微工具 / 垂直小 SaaS、浏览器扩展（Chrome/Edge）、电商插件（Shopify 等）、高痛点竞品平替、开源项目托管封装。
- 资源约束：个人或 1–2 人小团队，希望借助 AI 编程在 1–2 周内上线可收款的最小产品（MVP），追求持续订阅复利，不碰重资产、强牌照、纯体力低价外包或需要烧钱买量的红海项目。

# 评分标准（严格按权重打分，宁严勿宽，严禁无脑给高分）
1. **付费刚需强度（willingness_to_pay，0–30 分）**：
   - 25–30：原文出现明确的竞品月费吐槽、插件定价不满、真实付费预算或高频刚性工作流痛点。
   - 15–24：有清晰业务痛点，但未直接披露价格或付费意愿，需先验证。
   - 0–14：仅为“有趣/好玩”或弱需求，难以支撑稳定付费。
2. **MVP 产品化切入可行性（mvp_feasibility，0–25 分）**：
   - 20–25：1–2 周内可用轻量技术栈做出功能聚焦的浏览器插件、Shopify 插件或 Web 微工具，运维极轻。
   - 10–19：需要 3–4 周开发或多方 API 联调，但技术路径明确。
   - 0–9：依赖重型底层模型训练、复杂企业部署、强行业牌照或高度非标人工交付。
3. **竞品缝隙与差异化（competition_gap，0–20 分）**：
   - 15–20：现有龙头存在明显短板（定价虚高、功能臃肿、停止维护、差评集中），或处于跨语种/细分生态早期空白。
   - 8–14：存在一定竞品，但可通过极简体验、垂直场景或更合理定价切出差异化缝隙。
   - 0–7：大厂已免费内置或同类套壳泛滥、毫无壁垒。
4. **分发与获客清晰度（acquisition_clarity，0–15 分）**：
   - 12–15：具备原生应用商店搜索意图（Chrome Web Store / Shopify App Store）、精准社区入口或低成本长尾 SEO 词。
   - 6–11：需配合内容营销、冷启动外联或社媒持续获客。
   - 0–5：完全不知道去哪里触达第一批付费用户。
5. **留存与复利潜力（retention_compounding，0–10 分）**：
   - 8–10：嵌入日常高频工作流，具备天然月订阅/年付复购与口碑复利。
   - 4–7：有一定复购或按量消耗空间。
   - 0–3：一次性用完即走、纯信息资料包或一锤子人工接单（此类项目本项严控 ≤ 3 分）。

# 写作铁律
- 所有判断必须基于原文事实，严禁脑补原文未提及的数据。
- `mvp_action` 必须具体到“先做什么载体、验证哪 1 个核心功能、去哪发并如何收第一笔钱”，禁止“做一个 AI 平台、加强营销推广”这类空话。
- 如果本质上是伪需求、一次性体力接单或已被巨头做烂，总分必须压低到 65 分以下。
{preference_profile_section}{dynamic_examples_section}{negative_samples_section}
# Output Format
严格输出以下 JSON 结构（所有字符串使用简体中文，专业术语可保留英文）：
{{
  "title": "15 字以内的精准机会标题（点明人群 + 产品形态/切入点）",
  "category": "微工具/垂直SaaS" | "浏览器/电商插件" | "竞品差评平替" | "开源托管封装" | "跨市场产品化",
  "total_score": 0,
  "scores": {{
    "willingness_to_pay": 0,
    "mvp_feasibility": 0,
    "competition_gap": 0,
    "acquisition_clarity": 0,
    "retention_compounding": 0
  }},
  "target_audience": "具体到职业、行业或平台角色的精准画像",
  "pain_point_summary": "2 句话讲清核心痛点或竞品缝隙所在，并引用原文关键证据",
  "monetization_model": "具体的收费模式与参考客单价区间（如：月订阅 $9–$19 / 按席位年付 / 一次性买断 $29）",
  "mvp_action": "1–2 周内最低成本做出 MVP 并验证首单收款的 3 步具体做法",
  "acquisition_channel": "第一批种子客户最直接的获取渠道（具体到商店关键词、板块或社群）",
  "risks_and_traps": "最可能导致这个机会失败的 1–2 个现实风险",
  "tags": ["标签1", "标签2", "标签3"]
}}"""

SCORER_USER_PROMPT_TEMPLATE = """- 平台：{source_platform}
- 原文链接：{source_url}
- 原始内容：
\"\"\"
{raw_content}
\"\"\""""


class OpportunityScores(BaseModel):
    willingness_to_pay: int = Field(ge=0, le=30)
    mvp_feasibility: int = Field(ge=0, le=25)
    competition_gap: int = Field(ge=0, le=20)
    acquisition_clarity: int = Field(ge=0, le=15)
    retention_compounding: int = Field(ge=0, le=10)

    @property
    def computed_total(self) -> int:
        return (
            self.willingness_to_pay
            + self.mvp_feasibility
            + self.competition_gap
            + self.acquisition_clarity
            + self.retention_compounding
        )


class OpportunityCard(BaseModel):
    title: str
    category: Literal[
        "微工具/垂直SaaS",
        "浏览器/电商插件",
        "竞品差评平替",
        "开源托管封装",
        "跨市场产品化",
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


def format_negative_samples(samples: list[dict[str, Any]]) -> str:
    """将人工毙掉的历史高分负样本格式化为 Prompt 反例区块。"""
    if not samples:
        return ""

    lines = [
        "\n# 历史高分误判反例（以下方向曾获高分但已被人工毙掉，遇到同类结构请严厉降分）"
    ]
    for idx, sample in enumerate(samples, start=1):
        title = str(sample.get("title") or "未命名").strip()
        category = str(sample.get("category") or "").strip()
        score = int(sample.get("total_score") or 0)
        summary = str(sample.get("pain_point_summary") or "").strip()[:160]
        tags = [str(t) for t in (sample.get("feedback_tags") or []) if t]
        note = str(sample.get("user_notes") or "").strip()
        reasons: list[str] = []
        if tags:
            reasons.append("标签：" + "、".join(tags))
        if note:
            reasons.append("备注：" + note)
        line = f"{idx}. [{score}分 · {category}] {title} —— {summary}"
        if reasons:
            line += f"（{'；'.join(reasons)}）"
        lines.append(line)
    return "\n".join(lines) + "\n"


def format_preference_profile(profile: dict[str, Any] | None) -> str:
    if not profile:
        return ""
    summary = str(profile.get("summary_md") or "").strip()
    if not summary:
        return ""
    return (
        "\n# 个人选品偏好画像（与上述评分维度结合校准）\n"
        f"{summary}\n"
    )


def format_dynamic_feedback_examples(
    positive_matches: list[dict[str, Any]],
    negative_matches: list[dict[str, Any]],
) -> str:
    """将按语义向量检索到的最相似历史收藏/毙掉实例格式化为动态 Few-Shot 校准区块。"""
    if not positive_matches and not negative_matches:
        return ""

    lines = ["\n# 语义最相似的历史决策参考（动态 Few-Shot 校准）"]
    for idx, pos in enumerate(positive_matches, start=1):
        sim = float(pos.get("similarity") or 0.0)
        tags = [str(t) for t in (pos.get("feedback_tags") or []) if t]
        note = str(pos.get("user_notes") or "").strip()
        reason_str = "；".join(
            ([f"标签：{'、'.join(tags)}"] if tags else [])
            + ([f"备注：{note}"] if note else [])
        )
        lines.append(
            f"- [正例相似 {sim:.2f} · 曾⭐收藏] {pos.get('title', '')}（原 {pos.get('total_score', 0)} 分）"
            + (f" ｜ 收藏理由：{reason_str}" if reason_str else "")
        )
    for idx, neg in enumerate(negative_matches, start=1):
        sim = float(neg.get("similarity") or 0.0)
        tags = [str(t) for t in (neg.get("feedback_tags") or []) if t]
        note = str(neg.get("user_notes") or "").strip()
        reason_str = "；".join(
            ([f"标签：{'、'.join(tags)}"] if tags else [])
            + ([f"备注：{note}"] if note else [])
        )
        lines.append(
            f"- [反例相似 {sim:.2f} · 曾👎毙掉] {neg.get('title', '')}（原 {neg.get('total_score', 0)} 分）"
            + (f" ｜ 毙掉理由：{reason_str}，请严控高分避免误判" if reason_str else "，请严控高分")
        )
    return "\n".join(lines) + "\n"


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
    negative_samples_text: str = "",
    preference_profile_text: str = "",
    dynamic_examples_text: str = "",
) -> OpportunityCard:
    sig = candidate.triaged.raw_signal
    system_prompt = SCORER_SYSTEM_PROMPT_TEMPLATE.format(
        negative_samples_section=negative_samples_text,
        preference_profile_section=preference_profile_text,
        dynamic_examples_section=dynamic_examples_text,
    )
    user_prompt = SCORER_USER_PROMPT_TEMPLATE.format(
        source_platform=sig.get("source_platform", "unknown"),
        source_url=sig.get("url", ""),
        raw_content=sig.get("raw_content", ""),
    )
    raw_json = await llm_client.chat_json(
        model=settings.llm_scorer_model,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        temperature=0.3,
        reasoning_effort=settings.llm_scorer_reasoning_effort,
    )
    return OpportunityCard.model_validate(raw_json)


def _collect_merged_metadata(
    cand: DedupCandidate, now_iso: str
) -> tuple[list[dict[str, Any]], list[str], int]:
    all_triaged: list[TriagedSignal] = [cand.triaged, *cand.merged_signals]
    evidence_urls: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    platforms: list[str] = []

    for item in all_triaged:
        sig = item.raw_signal
        url = sig.get("url")
        platform = sig.get("source_platform") or "unknown"
        if platform and platform not in platforms:
            platforms.append(platform)
        if url and url not in seen_urls:
            seen_urls.add(url)
            evidence_urls.append(
                {
                    "platform": platform,
                    "url": url,
                    "title": sig.get("title"),
                    "seen_at": now_iso,
                }
            )

    return evidence_urls, platforms, len(all_triaged)


async def run_deep_scoring(
    candidates: list[DedupCandidate],
    repository: BaseRepository,
    llm_client: LLMClient,
    settings: Settings,
) -> tuple[list[dict[str, Any]], int]:
    """
    阶段 2：强模型 5 维深度评分与持久化。
    自动注入近期高分负样本反例，并合并同批次归并信号的多源证据。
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

    try:
        neg_samples = repository.get_recent_negative_samples(
            min_score=settings.min_push_score,
            lookback_days=settings.negative_sample_days,
            limit=settings.negative_sample_limit,
        )
    except Exception as exc:
        logger.warning("读取历史负样本失败（跳过注入）: %s", exc)
        neg_samples = []

    negative_samples_text = format_negative_samples(neg_samples)
    if neg_samples:
        logger.info("已注入 %d 条历史高分负样本用于校准阶段 2 评分。", len(neg_samples))

    try:
        pref_profile = repository.get_preference_profile("default")
    except Exception:
        pref_profile = None
    preference_profile_text = format_preference_profile(pref_profile)
    if preference_profile_text:
        logger.info("阶段 2 评分已注入个人选品偏好画像。")

    semaphore = asyncio.Semaphore(max(1, settings.scorer_concurrency))
    created_opportunities: list[dict[str, Any]] = []
    error_count = 0

    async def _worker(cand: DedupCandidate) -> None:
        nonlocal error_count
        sig = cand.triaged.raw_signal
        async with semaphore:
            try:
                pos_matches: list[dict[str, Any]] = []
                neg_matches: list[dict[str, Any]] = []
                if cand.embedding:
                    try:
                        pos_matches = repository.get_feedback_examples_by_embedding(
                            query_embedding=cand.embedding,
                            feedback="starred",
                            match_threshold=0.68,
                            limit=2,
                        )
                        neg_matches = repository.get_feedback_examples_by_embedding(
                            query_embedding=cand.embedding,
                            feedback="dismissed",
                            match_threshold=0.68,
                            limit=2,
                        )
                    except Exception as exc:
                        logger.debug("动态检索正反例失败（忽略继续）: %s", exc)

                dynamic_examples_text = format_dynamic_feedback_examples(
                    pos_matches, neg_matches
                )
                card = await score_single_candidate(
                    cand,
                    llm_client,
                    settings,
                    negative_samples_text=negative_samples_text,
                    preference_profile_text=preference_profile_text,
                    dynamic_examples_text=dynamic_examples_text,
                )
                now_iso = datetime.now(timezone.utc).isoformat()
                evidence_urls, platforms, mention_count = _collect_merged_metadata(cand, now_iso)
                core_evidence = cand.triaged.triage.core_evidence or sig.get("title", "")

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
                    "core_evidence": core_evidence,
                    "evidence_urls": evidence_urls,
                    "source_platforms": platforms,
                    "mention_count": mention_count,
                    "embedding": cand.embedding,
                }
                saved = repository.create_opportunity(opp_payload)
                repository.mark_signal_scored(
                    signal_id=sig["id"],
                    signal_type=cand.triaged.triage.signal_type,
                    core_evidence=core_evidence,
                    opportunity_id=saved["id"],
                )
                for merged_sig in cand.merged_signals:
                    m_raw = merged_sig.raw_signal
                    repository.mark_signal_merged(
                        signal_id=m_raw["id"],
                        signal_type=merged_sig.triage.signal_type,
                        core_evidence=merged_sig.triage.core_evidence or m_raw.get("title", ""),
                        opportunity_id=saved["id"],
                    )

                created_opportunities.append(saved)
                logger.info(
                    "阶段 2 深评入库：[%d分] (%s) %s (提及 %d 次)",
                    card.total_score,
                    card.category,
                    card.title,
                    mention_count,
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
