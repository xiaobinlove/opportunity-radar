from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from config.founder_profile import format_founder_profile_for_triage
from config.settings import Settings
from db.repository import BaseRepository
from pipeline.llm_client import LLMClient

logger = logging.getLogger(__name__)

TRIAGE_SYSTEM_PROMPT_TEMPLATE = """# Role
你是一名冷酷、反炒作的商业信号初筛员。你的唯一任务是从原始网络帖子或软件评价中，识别是否包含适合个人或 1–2 人团队切入的 **「微工具 / 垂直小 SaaS / 浏览器与电商插件」** 真实商业机会信号。

# 放行标准（必须至少满足以下 1 条，且有具体上下文支撑）
1. **明确软件/插件付费痛点**：用户正在主动寻找某类微工具/插件/垂直 SaaS，或对现有付费软件的价格、臃肿度表达不满并提出明确替代需求。
2. **具体竞品差评矿山**：应用商店（Shopify App Store / Chrome Web Store / G2）或社区评论中，真实付费用户吐槽具体缺失功能、BUG 长期不修或突然涨价。
3. **已验证小产品案例**：包含具体 MRR、付费用户数、清晰切入场景的微型 SaaS / 插件复盘案例（非空洞鸡汤）。
4. **可产品化封装的高热开源工具**：Star 飙升但部署使用门槛高的开源项目，或反复出现高预算定制需求（可抽取出标准微工具）。

# 一票否决（命中任意一条直接判 pass: false）
- 纯行业新闻、大厂融资/发布会通稿、泛科技评测与 AI 情绪吹水贴。
- 低单价纯人力外包单（如数据录入、人工剪辑、平面美工代做）或无软件载体的纯卖资料包/卖课引流贴。
- 泛泛而谈的许愿（如“希望能有个 AI 帮我自动赚钱”），没有任何具体场景、人群或工具边界。
- 命中用户自定义屏蔽主题：{user_blacklist}
{preference_profile_section}
# Output Format
仅输出合法 JSON，不要包含任何 Markdown 标记或额外解释：
{{
  "pass": true,
  "signal_type": "付费痛点" | "竞品差评" | "产品化案例" | "开源生态红利" | "噪音",
  "reject_reason": "若 pass 为 false，用 15 字以内说明淘汰原因；若为 true 填 null",
  "core_evidence": "若 pass 为 true，摘录原文中最能证明存在产品化赚钱机会的 1 句原话或核心事实；若为 false 填 null"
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
    signal_type: Literal["付费痛点", "竞品差评", "产品化案例", "开源生态红利", "噪音"]
    reject_reason: str | None = None
    core_evidence: str | None = None


class TriagedSignal(BaseModel):
    raw_signal: dict[str, Any]
    triage: TriageResult


def format_triage_preference_profile(
    profile: dict[str, Any] | None,
    rescued_signals: list[dict[str, Any]] | None = None,
) -> str:
    sections: list[str] = []
    if profile:
        summary = str(profile.get("summary_md") or "").strip()
        if summary:
            sections.append(
                "\n# 用户历史沉淀的个人选品偏好（请结合以上放行标准严格把关）\n"
                f"{summary}\n"
            )
    if rescued_signals:
        lines = [
            "\n# 人工从误杀中捞回的正样本（以下被初筛误拒的信号用户认为有价值，遇到同类请予以放行）"
        ]
        for idx, item in enumerate(rescued_signals[:5], start=1):
            title = str(item.get("title") or "").strip()[:100]
            platform = str(item.get("source_platform") or "").strip()
            note = str(item.get("rescue_note") or item.get("triage_core_evidence") or "").strip()
            prev_reason = str(item.get("triage_reject_reason") or "").strip()
            extra = []
            if prev_reason:
                extra.append(f"原拒因：{prev_reason}")
            if note:
                extra.append(f"人工说明：{note}")
            lines.append(
                f"{idx}. [{platform}] {title}" + (f"（{'；'.join(extra)}）" if extra else "")
            )
        sections.append("\n".join(lines) + "\n")
    return "".join(sections)


async def triage_single_signal(
    signal: dict[str, Any],
    blacklist_text: str,
    llm_client: LLMClient,
    settings: Settings,
    preference_profile_text: str = "",
) -> TriageResult:
    system_prompt = TRIAGE_SYSTEM_PROMPT_TEMPLATE.format(
        user_blacklist=blacklist_text,
        preference_profile_section=preference_profile_text,
    )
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
    *,
    progress_callback: Callable[[int, int, int], None] | None = None,
) -> tuple[list[TriagedSignal], int, int]:
    """
    阶段 1：并发初筛去噪。
    返回 (通过初筛的信号列表, 淘汰数, 异常数)。
    """
    if not signals:
        return [], 0, 0

    blacklist = repository.get_active_blacklist()
    blacklist_text = "、".join(blacklist) if blacklist else "无"
    try:
        pref_profile = repository.get_preference_profile("default")
    except Exception:
        pref_profile = None
    try:
        rescued_samples = repository.list_rescued_signals(limit=5)
    except Exception:
        rescued_samples = []
    try:
        founder_setting = repository.get_app_setting("founder_profile")
        founder_profile_data = (
            founder_setting.get("value_json") if isinstance(founder_setting, dict) else None
        )
    except Exception:
        founder_profile_data = None
    founder_text = format_founder_profile_for_triage(founder_profile_data)
    pref_text = format_triage_preference_profile(
        pref_profile, rescued_signals=rescued_samples
    ) + founder_text
    if pref_text:
        logger.info("阶段 1 初筛已注入个人选品偏好、创始人硬约束与人工捞回正样本。")
    semaphore = asyncio.Semaphore(max(1, settings.triage_concurrency))

    passed_items: list[TriagedSignal] = []
    rejected_count = 0
    error_count = 0
    done_count = 0
    valid_signal_types = {"付费痛点", "竞品差评", "产品化案例", "开源生态红利"}

    def _emit_progress() -> None:
        if progress_callback:
            try:
                progress_callback(done_count, len(signals), len(passed_items))
            except Exception:
                pass

    async def _worker(sig: dict[str, Any]) -> None:
        nonlocal rejected_count, error_count, done_count
        # 若该信号由人工明确「误杀捞回」，直接尊重人工判断放行至阶段 2
        if sig.get("rescued_at"):
            meta = sig.get("engagement_meta") if isinstance(sig.get("engagement_meta"), dict) else {}
            prev_type = str(sig.get("triage_signal_type") or "")
            eff_type = prev_type if prev_type in valid_signal_types else "付费痛点"
            evidence = (
                str(meta.get("rescue_note") or "").strip()
                or str(sig.get("triage_core_evidence") or "").strip()
                or str(sig.get("title") or "").strip()[:120]
            )
            passed_items.append(
                TriagedSignal(
                    raw_signal=sig,
                    triage=TriageResult(
                        **{
                            "pass": True,
                            "signal_type": eff_type,
                            "reject_reason": None,
                            "core_evidence": evidence,
                        }
                    ),
                )
            )
            done_count += 1
            _emit_progress()
            return

        async with semaphore:
            try:
                result = await triage_single_signal(
                    sig, blacklist_text, llm_client, settings, preference_profile_text=pref_text
                )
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
            finally:
                done_count += 1
                _emit_progress()

    await asyncio.gather(*(_worker(sig) for sig in signals))
    logger.info(
        "阶段 1 初筛完成：输入 %d 条 -> 通过 %d 条，淘汰 %d 条，异常 %d 条",
        len(signals),
        len(passed_items),
        rejected_count,
        error_count,
    )
    return passed_items, rejected_count, error_count
