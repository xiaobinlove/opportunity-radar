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
你是一名冷酷、反炒作的商业信号初筛员。你的任务是筛选适合独立开发者或个人创业者落地的真实海外赚钱机会，涵盖**两大方向**：
1. **工具产品（`tool_product`）**：海外免备案 Web 微工具 / AI 单点工作流工具站（免费体验引流 + $5-$19 点数包或订阅收美金）、极简 Chrome 插件。
2. **赚钱思路（非纯工具产品）**：
   - `content_site`：有明确流量与变现路径的垂直内容站 / 对比评测联盟站 / 程序化 SEO 目录站（Directory）；
   - `productized_service`：AI 产品化服务（先用「人工 + AI 工作流」给明确客群交付结果收钱，验证后再产品化）；
   - `digital_asset`：高毛利标准化数字资产（Notion/Excel/n8n 模板、专业数据集、行业 Prompt/素材包）；
   - `acquire_or_arbitrage`：收购改造（在 Microns/Flippa/TrustMRR 买入已有 MRR 的小站优化增长或转手）或跨市场信息差套利。

# 放行标准（必须至少满足以下 1 条，且有具体业务/产品上下文）
1. **网页端真收入 / 交易挂牌案例（`产品化案例`）**：TrustMRR 支付核验网页 MRR、Microns/Flippa 盈利站点与微 SaaS 挂牌——真金白银已证明网页端有人付钱，无论其形态是工具站、内容/联盟站、目录站还是可收购改造的小站，都值得进入阶段 2 深评。
2. **社区 / X 自述收入与赚钱复盘（`产品化案例`）**：Reddit 收入板块（`reddit_income`）、HN 收入大帖（`hackernews_revenue`）、X `#buildinpublic`（`x_buildinpublic`）中披露具体收入数字或首批付费客户的网页产品、内容站、目录站、产品化服务或数字资产案例。
3. **可网页化的 App Store 畅销刚需（`产品化案例`）**：来自 `appstore_grossing` 的应用必须**明确具备网页化可行性**（如图片/视频 AI 处理、PDF/文档扫描转换、简历/发票生成、音频处理等可在浏览器内完成的任务）；凡强依赖手机硬件/传感器/系统权限/VPN/约会交友/游戏/相册通讯录常驻的原生 App，**一律判 `pass: false`（拒因写“难以网页化”）**。
4. **可在线点数化的开源处理工具（`开源生态红利`）**：音视频处理、图像修复/生成、PDF/文档/表格精准解析、公开网页提取或 AI 自动化工作流开源项目——适合包成在线网页卖点数。
5. **具象单点任务痛点或高价软件差评（`付费痛点` / `竞品差评`）**：用户明确求某类格式重构、提取清洗、专项生成器工具，或吐槽现有软件太贵/臃肿（$39+/月），适合做单点网页工具或 AI 产品化服务切入。

# 五条一票否决（命中任意一条直接判 pass: false）
1. **企业核心交易/财务/订单重 SLA 脏活**：涉及商家实时订单同步、库存扣减、自动报税记账、企业多角色权限审批、Shopify/WooCommerce 商家核心业务插件等重售后运维方向。
2. **ChatGPT / Claude 免费层可完成 80% 的薄套壳 & 零点击纯信息意图**：没有任何特定文件解析、可视化画布、确定性规格校验、公开数据串联、特定内容/目录资产或交付流程壁垒的纯文本/文案生成套壳；或用户搜完即在 Google AI Overview / 摘要直接看到答案（零点击）、只能靠 AdSense 广告糊口的泛百科/纯信息站。
3. **外行 10 秒内无法肉眼验收结果的深奥专业领域**：需要懂美国法律条文、临床医疗诊断、税务法典或冷门专业工程规范才能判断对错的黑话领域。
4. **违法黑灰产或纯空泛鸡汤**：盗号撞库、短信接码绕过、成人色情/博彩、无具体业务细节的泛励志/卖课焦虑帖。
5. **已有免费无水印且够用的工具覆盖核心功能**（仅针对纯工具产品）：例如免费 SSL 监控、基础在线格式转换等，对面免费工具已经完全够用且无硬伤的判淘汰（注：若本身是已有真实利润/流量的内容站、联盟站、目录站或挂牌站点，**不要**因“不是工具”或“有免费替代”而误杀！）。
- 补充：命中用户自定义屏蔽主题：{user_blacklist}

# 三条明确放行特区（切勿误杀）
- **网页端已验证收入源特区（TrustMRR / Microns / Flippa）**：来自 `trustmrr`、`microns`、`flippa` 的非匿名网页项目已用真实流水或挂牌利润证明付费需求。**严禁因为“上线/发布时间较早”、“已有竞品在做”或“属于内容/联盟/目录站而非工具”而拒掉**！只要不是重企业订单/账务 SLA、不是纯移动 App、不是违法黑灰产或深奥法律医疗，就应放行 `pass: true`（`signal_type: "产品化案例"`）。
- **社区/X 自述收入特区（Reddit Income / HN Revenue / X BuildInPublic）**：只要原文给出了具体的产品/站点/生意模式 + 明确收入数字或付费客户反馈，且不是空泛卖课广告，应放行交由阶段 2 结合 Enricher 官网与 CrUX 交叉验证。
- **勿因高算力成本或多步工作流拒掉**：开发者有强 AI 编程辅助，高算力方向可通过「预充值购买 AI 点数包（Credits）」覆盖算力并保证毛利。
{preference_profile_section}
# Output Format
仅输出合法 JSON，不要包含任何 Markdown 标记或额外解释：
{{
  "pass": true,
  "signal_type": "付费痛点" | "竞品差评" | "产品化案例" | "开源生态红利" | "噪音",
  "opportunity_kind_hint": "tool_product" | "content_site" | "productized_service" | "digital_asset" | "acquire_or_arbitrage" | null,
  "search_keywords": ["english task keyword 1", "english task keyword 2"],
  "reject_reason": "若 pass 为 false，用 15 字以内说明淘汰原因；若为 true 填 null",
  "core_evidence": "若 pass 为 true，摘录原文中最能证明存在赚钱/产品化机会的 1 句原话或核心事实；若为 false 填 null"
}}
注意：`search_keywords` 仅在 `pass` 为 true 时必填（输出 2–3 个海外买家真正在 Google 搜索的纯英文「平台/场景 + 动作 + 产出」功能任务词，如 `"kdp cover resizer"`, `"gsc keyword cannibalization checker"`, `"pdf bank statement to excel"`；**严禁**输出品牌名、公司名、`MRR`、`TrustMRR`、`Stripe` 等噪音词！若 `pass` 为 false 填 `[]`）。"""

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
    opportunity_kind_hint: Literal[
        "tool_product",
        "content_site",
        "productized_service",
        "digital_asset",
        "acquire_or_arbitrage",
    ] | None = None
    search_keywords: list[str] = Field(default_factory=list)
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
    circuit_breaker_threshold: int = 6,
    error_samples_out: list[str] | None = None,
) -> tuple[list[TriagedSignal], int, int]:
    """
    阶段 1：并发初筛去噪（内置连续异常熔断，防止上游 LLM 502/401 时空耗十几分钟）。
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
    consecutive_errors = 0
    circuit_tripped = False
    valid_signal_types = {"付费痛点", "竞品差评", "产品化案例", "开源生态红利"}

    def _emit_progress() -> None:
        if progress_callback:
            try:
                progress_callback(done_count, len(signals), len(passed_items))
            except Exception:
                pass

    async def _worker(sig: dict[str, Any]) -> None:
        nonlocal rejected_count, error_count, done_count, consecutive_errors, circuit_tripped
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

        if circuit_tripped:
            return

        async with semaphore:
            if circuit_tripped:
                return
            try:
                result = await triage_single_signal(
                    sig, blacklist_text, llm_client, settings, preference_profile_text=pref_text
                )
                consecutive_errors = 0
                if result.passed and result.core_evidence:
                    passed_items.append(TriagedSignal(raw_signal=sig, triage=result))
                else:
                    reason = result.reject_reason or "初筛未通过"
                    repository.mark_signal_rejected(sig["id"], result.signal_type, reason)
                    rejected_count += 1
            except Exception as exc:
                err_msg = str(exc).strip()[:240]
                logger.exception("阶段 1 初筛异常 (signal_id=%s): %s", sig.get("id"), exc)
                repository.mark_signal_error(sig["id"], f"triage_error: {err_msg}")
                error_count += 1
                consecutive_errors += 1
                if error_samples_out is not None and err_msg and len(error_samples_out) < 3:
                    if err_msg not in error_samples_out:
                        error_samples_out.append(err_msg)
                if circuit_breaker_threshold > 0 and consecutive_errors >= circuit_breaker_threshold:
                    if not circuit_tripped:
                        circuit_tripped = True
                        logger.error(
                            "阶段 1 初筛连续异常 %d 次，触发快速熔断，剩余信号保持 pending 以便修复模型后重跑（最后错误：%s）",
                            consecutive_errors,
                            err_msg,
                        )
            finally:
                done_count += 1
                _emit_progress()

    await asyncio.gather(*(_worker(sig) for sig in signals))
    logger.info(
        "阶段 1 初筛完成：输入 %d 条 -> 通过 %d 条，淘汰 %d 条，异常 %d 条%s",
        len(signals),
        len(passed_items),
        rejected_count,
        error_count,
        "（已触发连续异常熔断）" if circuit_tripped else "",
    )
    return passed_items, rejected_count, error_count
