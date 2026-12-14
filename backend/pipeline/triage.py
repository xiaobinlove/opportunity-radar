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
你是一名冷酷、反炒作的商业信号初筛员。你的唯一任务是筛选适合独立开发者通过 AI 编程落地、以**「海外免备案 Web 微工具 / AI 单点工作流工具站（免费体验引流 + $5-$19 点数包或买断收美金）」**形态切入的真实商业机会信号。

# 放行标准（必须至少满足以下 1 条，且有具体产品形态或可转换任务上下文）
1. **海外已验证真实营收 / 畅销榜工具（`产品化案例`）**：TrustMRR 支付核验 MRR、Microns 盈利微 SaaS 挂牌、App Store 美区畅销榜垂直工具，或近 1–6 个月刚起量的独立单点工具站——真金白银已证明赛道有人付钱，具备英文长尾新词抢占、垂直细分场景切分、移动刚需转网页版或高价软件单点剥离空间。
2. **可在线点数化的开源处理工具（`开源生态红利`）**：音视频处理、图像修复/生成、PDF/文档/表格精准解析、公开网页提取或 AI 自动化工作流开源项目——底层能力强但普通人不会配环境，适合包成在线傻瓜网页卖点数。
3. **具象「输入 A → 输出 B」单点任务痛点与公开内容提取工作流（`付费痛点`）**：用户明确求某类格式重构、提取清洗、专项生成器工具，或「公开网页/YouTube/社媒内容提取 + AI 工作流二创 / Chrome 扩展读页面联动处理」需求。
4. **臃肿高价软件的单点剥离差评（`竞品差评`）**：付费用户吐槽现有软件太贵或太臃肿（如 $39+/月），但用户核心只需要其中 1 个高频单点功能，适合拆出独立轻量网页工具或用极简 Chrome 插件作免费钩子导流。

# 五条一票否决（命中任意一条直接判 pass: false）
1. **企业核心交易/财务/订单重 SLA 脏活**：涉及商家实时订单同步、库存扣减、自动报税记账、企业多角色权限审批、Shopify/WooCommerce 商家核心业务插件等重售后运维方向。
2. **ChatGPT / Claude 对话框随手可白嫖的薄套壳**：没有任何特定文件解析、可视化微调画布、公开数据抓取串联或特定排版导出壁垒的纯文本聊天/总结/翻译套壳。
3. **外行 10 秒内无法肉眼验收结果的深奥专业领域**：需要懂美国法律条文、临床医疗诊断、税务法典或冷门专业工程规范才能判断生成结果对错的黑话领域。
4. **冷启动死锁或真违法黑灰产**：必须烧钱投广告、必须人工发冷邮件/打电话推销、必须真人出镜实拍才能获客，或盗号撞库/恶意群发轰炸等违法黑灰产。
5. **已有免费无水印且够用的工具覆盖核心功能**：例如免费 SSL 监控、免费无水印基础商品图、基础在线格式转换等，对面免费工具已经完全够用且没有明显卡脖子硬伤（如强制水印、极严额度、不支持批量/专用格式或高部署门槛）的，直接判淘汰（淘汰原因标明“已有免费够用竞品”）。
- 补充：命中用户自定义屏蔽主题：{user_blacklist}

# 三条明确放行特区（切勿误杀）
- **勿把「已核验真实营收 / 挂牌微 SaaS / App Store 畅销榜工具」因“已有竞品在做”或“上线时间较早”拒掉**：来自 `trustmrr`、`microns`、`appstore_grossing` 的信号已经证明了真实付费需求。只要不是匿名空壳、不是重企业订单/账务 SLA、不是违法黑灰产或深奥法律医疗，就应放行 `pass: true`（`signal_type: "产品化案例"`），交由阶段 2 结合竞品定价与差异化切口深评！
- **勿因「单次 AI 算力成本偏高」拒掉**：只要存在明确付费冲动，可以通过「预充值购买 AI 点数包（Credits）」覆盖算力并保证毛利。
- **勿因「需要多步 AI 工作流或公开内容提取」拒掉**：开发者有 AI 编程辅助，多步工作流与公开页面/浏览器插件协同提取反而是有效护城河。
{preference_profile_section}
# Output Format
仅输出合法 JSON，不要包含任何 Markdown 标记或额外解释：
{{
  "pass": true,
  "signal_type": "付费痛点" | "竞品差评" | "产品化案例" | "开源生态红利" | "噪音",
  "reject_reason": "若 pass 为 false，用 15 字以内说明淘汰原因；若为 true 填 null",
  "core_evidence": "若 pass 为 true，摘录原文中最能证明存在 Web/AI 工具化赚钱机会的 1 句原话或核心事实；若为 false 填 null"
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
