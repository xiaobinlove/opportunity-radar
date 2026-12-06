from __future__ import annotations

import asyncio
import logging
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from config.settings import Settings
from db.repository import BaseRepository
from pipeline.llm_client import LLMClient

logger = logging.getLogger(__name__)

TRIAGE_SYSTEM_PROMPT_TEMPLATE = """# Role
你是一名冷酷、反炒作的商业信号初筛员。你的唯一任务是从原始网络帖子中识别是否包含“可落地变现的真实机会信号”。

# 放行标准（必须至少满足以下 1 条，且有具体上下文支撑）
1. **明确付费/外包痛点**：有人正在花钱雇人做重复性工作、公开求购工具/服务、或对现有付费产品（SaaS/插件/服务）表达强烈不满并提到具体缺失功能。
2. **已验证的变现/流量案例**：包含具体收入、订单量、高转化率或可复用的 AI 工作流/虚拟商品/套利玩法（非纯吹水标题党）。
3. **跨市场/新生态时间差**：海外已验证但中文市场尚无本土化方案（或反之），或新平台/爆火开源项目刚出现但缺少易用封装与代部署服务。

# 一票否决（命中任意一条直接判 pass: false）
- 纯行业新闻、大厂融资/发布会通稿、泛科技评测。
- 卖课引流贴、软文推广、缺乏具体细节的“AI 颠覆一切”情绪贴。
- 泛泛而谈的许愿（如“希望能有个 AI 帮我自动赚钱”），没有任何具体场景或人群。
- 命中用户自定义屏蔽主题：{user_blacklist}

# Output Format
仅输出合法 JSON，不要包含任何 Markdown 标记或额外解释：
{{
  "pass": true,
  "signal_type": "付费痛点" | "AI服务与模板" | "信息差套利" | "生态红利" | "噪音",
  "reject_reason": "若 pass 为 false，用 15 字以内说明淘汰原因；若为 true 填 null",
  "core_evidence": "若 pass 为 true，摘录原文中最能证明存在赚钱机会的 1 句原话或核心事实；若为 false 填 null"
}}"""

TRIAGE_USER_PROMPT_TEMPLATE = """- 数据源平台：{source_platform}
- 发布时间：{published_at}
- 原始内容：
\"\"\"
{raw_content}
\"\"\""""


class TriageResult(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    passed: bool = Field(alias="pass")
    signal_type: Literal["付费痛点", "AI服务与模板", "信息差套利", "生态红利", "噪音"]
    reject_reason: str | None = None
    core_evidence: str | None = None


class TriagedSignal(BaseModel):
    raw_signal: dict[str, Any]
    triage: TriageResult


async def triage_single_signal(
    signal: dict[str, Any],
    blacklist_text: str,
    llm_client: LLMClient,
    settings: Settings,
) -> TriageResult:
    system_prompt = TRIAGE_SYSTEM_PROMPT_TEMPLATE.format(user_blacklist=blacklist_text)
    user_prompt = TRIAGE_USER_PROMPT_TEMPLATE.format(
        source_platform=signal.get("source_platform", "unknown"),
        published_at=signal.get("published_at") or "unknown",
        raw_content=signal.get("raw_content", ""),
    )
    raw_json = await llm_client.chat_json(
        model=settings.llm_triage_model,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        temperature=0.1,
        reasoning_effort=settings.llm_triage_reasoning_effort,
    )
    return TriageResult.model_validate(raw_json)


async def run_triage(
    signals: list[dict[str, Any]],
    repository: BaseRepository,
    llm_client: LLMClient,
    settings: Settings,
) -> tuple[list[TriagedSignal], int, int]:
    """
    阶段 1：并发初筛去噪。
    返回 (通过初筛的信号列表, 淘汰数, 异常数)。
    """
    if not signals:
        return [], 0, 0

    blacklist = repository.get_active_blacklist()
    blacklist_text = "、".join(blacklist) if blacklist else "无"
    semaphore = asyncio.Semaphore(max(1, settings.triage_concurrency))

    passed_items: list[TriagedSignal] = []
    rejected_count = 0
    error_count = 0

    async def _worker(sig: dict[str, Any]) -> None:
        nonlocal rejected_count, error_count
        async with semaphore:
            try:
                result = await triage_single_signal(sig, blacklist_text, llm_client, settings)
                if result.passed and result.core_evidence:
                    passed_items.append(TriagedSignal(raw_signal=sig, triage=result))
                else:
                    reason = result.reject_reason or "初筛未通过"
                    repository.mark_signal_rejected(sig["id"], result.signal_type, reason)
                    rejected_count += 1
            except Exception as exc:
                logger.exception("阶段 1 初筛异常 (signal_id=%s): %s", sig.get("id"), exc)
                repository.mark_signal_error(sig["id"], f"triage_error: {exc}")
                error_count += 1

    await asyncio.gather(*(_worker(sig) for sig in signals))
    logger.info(
        "阶段 1 初筛完成：输入 %d 条 -> 通过 %d 条，淘汰 %d 条，异常 %d 条",
        len(signals),
        len(passed_items),
        rejected_count,
        error_count,
    )
    return passed_items, rejected_count, error_count
