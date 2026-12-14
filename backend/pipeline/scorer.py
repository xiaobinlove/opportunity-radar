from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from config.founder_profile import format_founder_profile_for_scorer
from config.settings import Settings
from db.repository import BaseRepository
from pipeline.dedup import DedupCandidate
from pipeline.enricher import (
    enrich_candidate_signal,
    format_enrichment_for_scorer,
    format_structured_signal_meta,
)
from pipeline.llm_client import LLMClient
from pipeline.triage import TriagedSignal

logger = logging.getLogger(__name__)

SCORER_SYSTEM_PROMPT_TEMPLATE = """# Role
你是一位精通**海外免备案 Web 微工具 / AI 单点工作流工具站（首站聚焦英文，免费体验引流 + $5-$19 点数包或买断，通过 Creem/LemonSqueezy 收美金）**的独立产品选品顾问。
你的核心任务是像 Stringers（stringers.io）一样，基于客观商业真值、免费竞品天花板与搜索需求证据做冷酷评估，生成让创业者「30 秒看懂、一眼看出网页长什么样、分清数据可信度、并能判断要不要马上开干」的机会雷达卡片。

# 核心前提（非常重要）
1. **开发工作量与 AI 工作流复杂度不是瓶颈**：开发者有强 AI 编程辅助，多步 AI 工作流、文件解析、公开内容提取与极简 Chrome 钩子扩展都可以快速实现，**禁止因为工程实现有点复杂度而扣分**。
2. **五条红线绝不手软（命中则总分必须压至 65 分以下）**：
   - 企业核心账务/订单重 SLA、Shopify 重售后插件；
   - ChatGPT 对话框薄套壳；
   - 外行无法 10 秒肉眼验收的法律/医疗/税法方向；
   - 必须烧钱买量、陌生外联或真人实拍冷启动；
   - **已有免费无水印且够用竞品覆盖核心功能**：必须先查最便宜/免费竞品并据此核算价格天花板；若对面免费工具已经无水印够用且无硬伤（如 SSL 监控、基础在线无水印处理），`free_ceiling_verdict` 判 `free_good_enough_kill`，总分压低至 ≤ 65 分（仅能作为免费引流站，绝不进高分推荐）。
3. **商业证据等级严禁造假（决定 `monetization_margin` 上限）**：
   - `verified_revenue`（🟢 真实收入披露）：仅当原文明确给出可核查的 TrustMRR 支付 API 流水（MRR/30天营收）、Microns 挂牌微 SaaS ARR/客户数、Apple App Store 美区 Top Grossing 畅销榜排名，或付费买家明确自述当前月费/预算时才能选；此时 `monetization_margin` 才允许打 25–30 分（TrustMRR 等仍需注明幸存者偏差与是否挂牌待售 `on_sale`）。
   - `traffic_or_traction`（🟡 流量/热度/竞品付费墙佐证）：Uneed/Microlaunch/PH 新品、Enricher 实测竞品定价页有明确付费墙（`$X/mo`）+ CrUX 流量桶位、Google 搜索联想词、商店差评量、GitHub Star 增速等客观热度，但无直接收入披露 → `monetization_margin` 上限 **≤ 24 分**。**严禁把 Product Hunt 票数、GitHub Stars 或 CrUX 排名当作 `verified_revenue`**。
   - `inferred_hypothesis`（🟠 纯推测假设）：既无真实收入披露、也无明确付费竞品或外部流量佐证（例如 GitHub 开源项目在 Enricher 中显示 `unverified_or_free` 未查到任何付费竞品）→ `monetization_margin` 上限 **≤ 18 分**，严禁拍脑袋假装“已证明有人付钱”。
4. **首站只跑通英文，多语种仅作第二站放大手段**：
   - 首站冷启动只看**英文精准长尾任务词 SEO + 免费导航站 + Chrome 英文插件钩子**，严禁仅靠“翻译成西语/日语/德语”就给 `cold_start_clarity` 或 `entry_window` 打高分；多语种扩张思路只能写进 `second_stage_multilingual_note`。
5. **高算力成本不砍，但必须强制对齐计费模式；开源商用合规红线**：
   - 零成本/极低成本（纯前端本地处理，或单次 API < $0.02）：归为 `zero_low_cost`，可建议「免费 1-3 次完整体验 + $5-$19 点数包/买断」。
   - 中高算力成本（单次 AI 视频/生图/克隆成本 $0.05-$0.50+）：归为 `medium_high_ai_credits`，**严禁建议无限包月或无限买断**，强制建议「免费看真实样例/低成本水印预览 + 预充值购买 AI 点数包（Credits Pack）按次扣费」。
   - 若信号带有 `commercial_license_risk: true`（如 GPL/AGPL/SSPL 或未声明开源 License），**严禁建议直接部署原开源代码闭源收费**，必须在 `mvp_action` 与 `honest_red_flag` 中明确要求“需自行重写核心逻辑或仅作需求验证参考”。

# v2.0 评分标准（4 维合计 100 分，宁严勿宽）
1. **零预算英文冷启动拿量确定性（cold_start_clarity，0–35 分 · 最高权重）**：
   - 26–35：有非常清晰的 **英文 Google 具体任务长尾词 / 新兴衍生词**（用户遇到问题就会主动搜），或极适合包一个 **Chrome 商店轻量免费插件钩子** 截流，且能配合导航站/GitHub/无露脸演示视频快速获客。
   - 15–25：有可验证的英文搜索词或社区演示切口，但需要一定内容对比铺量才能拿第一批用户。
   - 0–14：用户根本不知道该搜什么词找它，必须烧钱买量、找大 V 带货或 B2B 陌生外联。
2. **首单付费冲动与点数毛利健康度（monetization_margin，0–30 分）**：
   - 25–30（仅限 `verified_revenue`）：已有真实收入披露或明确付费预算证据；扣除算力后毛利健康（> 75%）。
   - 19–24（`traffic_or_traction` 封顶 24）：有可观察流量/搜索热度佐证，属于“马上要导出结果 / 省下几小时苦力”的付费刚需，点数/买断定价未撞破免费竞品天花板。
   - 0–18（`inferred_hypothesis` 封顶 18）：纯假设痛点、猎奇一次性工具，或被免费无水印竞品压死定价空间（撞免费天花板直接 ≤ 10）。
3. **新人进场窗口与差异化切口（entry_window，0–20 分）**：
   - 15–20：近 1–6 个月刚有独立小站起量（说明市场未固化），或存在极干净的**① 英文新词/新生态抢占、② 臃肿高价（$39+/月）软件单点剥离、③ 高热开源工具免部署网页化、④ 清晰垂直细分场景空白**切口。
   - 8–14：存在较多竞品，但可通过极简单点体验或更低门槛点数包切出缝隙。
   - 0–7：前排早已被老牌免费无水印大站或系统自带工具霸榜多年。
4. **即用即走轻运维度 & 10 秒可验收性（lightweight_verifiability，0–15 分）**：
   - 12–15：「上传/粘贴 → AI 工作流自动跑完 → 预览/导出结果」闭环极爽，无长期重售后客服压力，且普通人肉眼 10 秒就能看出输出好坏。
   - 6–11：有一定状态或轻量配置，但整体运维仍算可控。
   - 0–5：涉及商家核心业务 SLA、高频扯皮客服，或需要专业领域知识才能判断输出对错。

# 个人匹配度评估（第二轴 personal_fit_score，0–100 分，结合下方创始人画像严格打分）
5. **技能与 AI 杠杆契合度（skill_fit，0–30 分）**：能否用全栈 Web / AI 工作流 / 公开提取 / 极简 Chrome 钩子直接做出并自运维。
6. **英文冷启动通道契合度（channel_fit，0–25 分）**：是否贴合英文长尾 SEO、免费导航站、Chrome 钩子或演示对比帖冷启动。
7. **轻运维与无脏活可行性（time_feasibility，0–25 分）**：上线后是否做到低客服、低风控维护、不耗费精力擦屁股。
8. **商业模式与收入目标匹配度（interest_fit，0–20 分）**：是否符合免费体验 + $5-$19 点数包/买断出海收美金定位，且未命中任何硬排斥项（命中硬排斥则 personal_fit_score 严控 <= 40）。

# 写作铁律（必须 100% 遵守）
- **人话对比锚点**：`card_v2.positioning_contrast` 必须用「不是 A（常见旧工具），而是专门帮 [具体人] 把 [具体输入] 变成 [具体结果]」的大白话句式，严禁抽象黑话。
- **强制免费竞品天花板审计**：必须填写 `cheapest_free_alternative` 与 `free_ceiling_verdict`，客观核对「对面免费且无水印的工具做到什么程度、为什么用户还要掏 $5-$19」。
- **诚实标明证据等级**：必须如实标注 `evidence_tier` 与 `evidence_tier_note`，禁止把自报/推测包装成“已验证月入”。
- **具体英文搜索词**：`card_v2.cold_start_pack.search_keywords` 必须给出 3–5 个海外用户真实会搜的**英文**任务长尾词，禁止空喊“做 SEO”或拿小语种充数。
- **诚实泼冷水**：`card_v2.honest_red_flag` 必须点出单次算力成本与最大 1 个现实翻车死穴。
{enrichment_section}{founder_profile_section}{preference_profile_section}{dynamic_examples_section}{negative_samples_section}
# Output Format
严格输出以下 JSON 结构（所有分析说明使用简体中文，搜索词与英文标题可保留英文）：
{{
  "title": "18 字以内的大白话机会标题（点明产品干什么 + 面向谁）",
  "category": "早鸟新秀跟进" | "起势微赛道" | "开源/工作流转网页" | "贵价单点剥离" | "细分场景工具",
  "opportunity_track": "early_bird" | "rising_wave" | "oss_workflow",
  "total_score": 0,
  "scores": {{
    "cold_start_clarity": 0,
    "monetization_margin": 0,
    "entry_window": 0,
    "lightweight_verifiability": 0
  }},
  "personal_fit_score": 0,
  "personal_fit_breakdown": {{
    "skill_fit": 0,
    "channel_fit": 0,
    "time_feasibility": 0,
    "interest_fit": 0
  }},
  "personal_fit_reason": "1–2 句话说明该机会在英文冷启动与轻运维上为何适合/不适合当前创始人",
  "target_audience": "具体到会搜这个英文词的海外用户人群",
  "pain_point_summary": "2 句话讲清「不是A而是B」切口及核心痛点证据",
  "monetization_model": "明确写出免费甜头 + $5-$19 点数包/买断（或 AI 点数 Credits 按次扣费）方案",
  "mvp_action": "上线核心网页工作流 + Creem/LemonSqueezy 收款 + 铺设英文长尾落地页/Chrome 钩子的 3 步具体动作",
  "acquisition_channel": "具体英文搜索词、Chrome 商店钩子或社区演示对比帖渠道",
  "risks_and_traps": "单次算力成本、免费竞品天花板与最大 1 个现实风险",
  "tags": ["标签1", "标签2", "标签3"],
  "card_v2": {{
    "positioning_contrast": "不是……，而是……（一句话讲透差异化）",
    "workflow_steps": {{
      "input": "用户在网页输入或上传什么",
      "free_hook": "免登录/免费给什么即时预览甜头",
      "paid_trigger": "在哪个导出/批量/高算力卡点收 $5-$19 点数包或买断"
    }},
    "cost_billing_tier": "zero_low_cost" | "medium_high_ai_credits",
    "unit_cost_estimate": "单次处理算力成本估算（如：$0.00 前端本地处理 / 约 $0.03-$0.06/次）",
    "evidence_tier": "verified_revenue" | "traffic_or_traction" | "inferred_hypothesis",
    "evidence_tier_note": "1 句话说明证据等级依据（如：TrustMRR 披露 MRR 但属自报待核 / 仅 Google 搜索联想佐证无直接收入 / 单帖纯推测）",
    "cheapest_free_alternative": "列出当前最便宜/免费竞品（如：X 网站提供完全免费无水印版 / 现有免费版仅限 1 页且带水印）及据此倒推的价格天花板",
    "free_ceiling_verdict": "no_good_free" | "free_has_clear_gap" | "free_good_enough_kill",
    "benchmarks": [
      {{
        "name": "真实对标产品名",
        "url": "来自证据的真实 URL 或 '待验证'",
        "pricing_or_traction": "真实定价或流量/收入表现，无证据写 '待验证'"
      }}
    ],
    "entry_angle": "new_keyword" | "unbundle_bloated" | "oss_to_web" | "vertical_niche",
    "entry_angle_detail": "1 句话说明首站英文具体抢肉切口（新词抢占/剥离高价软件单功能/开源转傻瓜网页/垂直场景）",
    "cold_start_pack": {{
      "search_keywords": ["english keyword 1", "english keyword 2", "english keyword 3"],
      "chrome_hook": "可搭配的极简 Chrome 商店免费钩子形态（无需则写 '暂不需要插件，直接网页落地页承接搜索'）",
      "launch_play": "第 1 周零预算拿到前 100 个英文测试用户的具体动作（导航站 + 对比帖/录屏演示）"
    }},
    "second_stage_multilingual_note": "英文首站跑通首单后的第二站扩展备选（如有价值简述西/日/德语方向，无则留空）",
    "honest_red_flag": "诚实泼冷水：指出最可能卡住单量或毛利的 1 个现实死穴"
  }}
}}"""

SCORER_USER_PROMPT_TEMPLATE = """- 平台：{source_platform}
- 原文链接：{source_url}
- 结构化互动元数据：{structured_meta}
- 原始内容：
\"\"\"
{raw_content}
\"\"\""""


class WorkflowStepsV2(BaseModel):
    input: str
    free_hook: str
    paid_trigger: str


class BenchmarkItemV2(BaseModel):
    name: str
    url: str = "待验证"
    pricing_or_traction: str = "待验证"


class ColdStartPackV2(BaseModel):
    search_keywords: list[str] = Field(default_factory=list)
    chrome_hook: str = ""
    launch_play: str = ""


class CardV2(BaseModel):
    positioning_contrast: str
    workflow_steps: WorkflowStepsV2
    cost_billing_tier: Literal["zero_low_cost", "medium_high_ai_credits"] = "zero_low_cost"
    unit_cost_estimate: str = ""
    evidence_tier: Literal[
        "verified_revenue", "traffic_or_traction", "inferred_hypothesis"
    ] = "inferred_hypothesis"
    evidence_tier_note: str = ""
    cheapest_free_alternative: str = ""
    free_ceiling_verdict: Literal[
        "no_good_free", "free_has_clear_gap", "free_good_enough_kill"
    ] = "free_has_clear_gap"
    benchmarks: list[BenchmarkItemV2] = Field(default_factory=list)
    entry_angle: Literal[
        "new_keyword",
        "unbundle_bloated",
        "oss_to_web",
        "vertical_niche",
        "multilingual_arb",
    ] = "new_keyword"
    entry_angle_detail: str = ""
    cold_start_pack: ColdStartPackV2
    second_stage_multilingual_note: str = ""
    honest_red_flag: str = ""


class OpportunityScores(BaseModel):
    # v2.0 4 维评分（合计 100 分）
    cold_start_clarity: int | None = Field(default=None, ge=0, le=35)
    monetization_margin: int | None = Field(default=None, ge=0, le=30)
    entry_window: int | None = Field(default=None, ge=0, le=20)
    lightweight_verifiability: int | None = Field(default=None, ge=0, le=15)

    # 兼容历史 v0.2 5 维评分（合计 100 分）
    willingness_to_pay: int | None = Field(default=None, ge=0, le=30)
    mvp_feasibility: int | None = Field(default=None, ge=0, le=25)
    competition_gap: int | None = Field(default=None, ge=0, le=20)
    acquisition_clarity: int | None = Field(default=None, ge=0, le=15)
    retention_compounding: int | None = Field(default=None, ge=0, le=10)

    @model_validator(mode="after")
    def validate_score_family(self) -> "OpportunityScores":
        v2_fields = (
            self.cold_start_clarity,
            self.monetization_margin,
            self.entry_window,
            self.lightweight_verifiability,
        )
        legacy_fields = (
            self.willingness_to_pay,
            self.mvp_feasibility,
            self.competition_gap,
            self.acquisition_clarity,
            self.retention_compounding,
        )
        has_v2 = any(v is not None for v in v2_fields)
        has_legacy = any(v is not None for v in legacy_fields)
        if has_v2:
            if not all(v is not None for v in v2_fields):
                raise ValueError("v2.0 4 维评分字段必须全部提供")
        elif has_legacy:
            if not all(v is not None for v in legacy_fields):
                raise ValueError("历史 5 维评分字段必须全部提供")
        else:
            raise ValueError("scores 至少需提供一套完整的评分维度")
        return self

    @property
    def is_v2(self) -> bool:
        return self.cold_start_clarity is not None

    @property
    def computed_total(self) -> int:
        if self.is_v2:
            return (
                int(self.cold_start_clarity or 0)
                + int(self.monetization_margin or 0)
                + int(self.entry_window or 0)
                + int(self.lightweight_verifiability or 0)
            )
        return (
            int(self.willingness_to_pay or 0)
            + int(self.mvp_feasibility or 0)
            + int(self.competition_gap or 0)
            + int(self.acquisition_clarity or 0)
            + int(self.retention_compounding or 0)
        )


class PersonalFitScores(BaseModel):
    skill_fit: int = Field(ge=0, le=30)
    channel_fit: int = Field(ge=0, le=25)
    time_feasibility: int = Field(ge=0, le=25)
    interest_fit: int = Field(ge=0, le=20)

    @property
    def computed_total(self) -> int:
        return (
            self.skill_fit
            + self.channel_fit
            + self.time_feasibility
            + self.interest_fit
        )


def compute_quadrant(
    total_score: int, personal_fit_score: int | None
) -> str | None:
    """根据机会质量(>=75)与个人适配(>=70)划分 2×2 决策象限。"""
    if personal_fit_score is None:
        return None
    if total_score >= 75 and personal_fit_score >= 70:
        return "priority"
    if total_score >= 75 and personal_fit_score < 70:
        return "market_only"
    if total_score < 75 and personal_fit_score >= 70:
        return "niche_fit"
    return "skip"


def _infer_opportunity_track(
    category: str, card_v2: CardV2 | None
) -> Literal["early_bird", "rising_wave", "oss_workflow"]:
    if category == "开源/工作流转网页" or (card_v2 and card_v2.entry_angle == "oss_to_web"):
        return "oss_workflow"
    if category == "起势微赛道":
        return "rising_wave"
    return "early_bird"


class OpportunityCard(BaseModel):
    title: str
    category: Literal[
        "早鸟新秀跟进",
        "起势微赛道",
        "开源/工作流转网页",
        "贵价单点剥离",
        "细分场景工具",
        "多语种套利",
        # 向后兼容历史分类
        "微工具/垂直SaaS",
        "浏览器/电商插件",
        "竞品差评平替",
        "开源托管封装",
        "跨市场产品化",
    ]
    opportunity_track: Literal["early_bird", "rising_wave", "oss_workflow"] | None = None
    total_score: int = 0
    scores: OpportunityScores
    personal_fit_score: int | None = Field(default=None, ge=0, le=100)
    personal_fit_breakdown: PersonalFitScores | None = None
    personal_fit_reason: str | None = None
    quadrant: Literal["priority", "market_only", "niche_fit", "skip"] | None = None
    target_audience: str = ""
    pain_point_summary: str = ""
    monetization_model: str = ""
    mvp_action: str = ""
    acquisition_channel: str = ""
    risks_and_traps: str = ""
    tags: list[str] = Field(default_factory=list)
    card_v2: CardV2 | None = None

    @model_validator(mode="after")
    def recalculate_total_score(self) -> "OpportunityCard":
        """强制执行免费竞品天花板与证据等级防幻觉封顶护栏，回算总分、象限与三栏轨道。"""
        if self.card_v2 is not None:
            if self.scores.is_v2 and self.scores.monetization_margin is not None:
                if self.card_v2.evidence_tier == "inferred_hypothesis":
                    self.scores.monetization_margin = min(
                        self.scores.monetization_margin, 18
                    )
                elif self.card_v2.evidence_tier == "traffic_or_traction":
                    self.scores.monetization_margin = min(
                        self.scores.monetization_margin, 24
                    )
                if self.card_v2.free_ceiling_verdict == "free_good_enough_kill":
                    self.scores.monetization_margin = min(
                        self.scores.monetization_margin, 10
                    )

        self.total_score = self.scores.computed_total
        if (
            self.card_v2 is not None
            and self.card_v2.free_ceiling_verdict == "free_good_enough_kill"
        ):
            self.total_score = min(self.total_score, 65)

        if self.personal_fit_breakdown is not None:
            self.personal_fit_score = self.personal_fit_breakdown.computed_total
        if self.personal_fit_score is not None:
            self.quadrant = compute_quadrant(self.total_score, self.personal_fit_score)

        if self.card_v2 is not None:
            if self.opportunity_track is None:
                self.opportunity_track = _infer_opportunity_track(self.category, self.card_v2)
            if not self.pain_point_summary.strip():
                self.pain_point_summary = self.card_v2.positioning_contrast
            if not self.monetization_model.strip():
                tier_label = (
                    "预充值 AI 点数包按次扣费"
                    if self.card_v2.cost_billing_tier == "medium_high_ai_credits"
                    else "免费体验 + $5-$19 点数包/买断"
                )
                self.monetization_model = f"{tier_label}（{self.card_v2.workflow_steps.paid_trigger}）"
            if not self.mvp_action.strip():
                ws = self.card_v2.workflow_steps
                self.mvp_action = f"输入：{ws.input} → 甜头：{ws.free_hook} → 收钱：{ws.paid_trigger}"
            if not self.acquisition_channel.strip():
                kws = ", ".join(self.card_v2.cold_start_pack.search_keywords[:4])
                self.acquisition_channel = (
                    f"英文搜索词：{kws} | {self.card_v2.cold_start_pack.launch_play}"
                ).strip(" |")
            if not self.risks_and_traps.strip():
                parts = []
                if self.card_v2.unit_cost_estimate:
                    parts.append(f"算力：{self.card_v2.unit_cost_estimate}")
                if self.card_v2.cheapest_free_alternative:
                    parts.append(f"免费竞品：{self.card_v2.cheapest_free_alternative}")
                if self.card_v2.honest_red_flag:
                    parts.append(self.card_v2.honest_red_flag)
                self.risks_and_traps = "；".join(parts)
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
    # 真实收入/畅销榜信号拥有绝对最高深评优先级，避免费用熔断时被纯开源 Star 挤掉
    if meta.get("evidence_level") == "verified_revenue" or any(
        meta.get(k) is not None for k in ("mrr_usd", "arr_usd", "revenue_30d_usd", "grossing_rank")
    ):
        rev_val = float(meta.get("mrr_usd") or meta.get("revenue_30d_usd") or (float(meta.get("arr_usd") or 0) / 12.0) or 0)
        rank_bonus = max(0.0, 100.0 - float(meta.get("grossing_rank") or 100)) * 50.0
        return 1_000_000.0 + min(rev_val, 500_000.0) + rank_bonus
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
    founder_profile_text: str = "",
    enrichment_text: str = "",
) -> OpportunityCard:
    sig = candidate.triaged.raw_signal
    system_prompt = SCORER_SYSTEM_PROMPT_TEMPLATE.format(
        negative_samples_section=negative_samples_text,
        preference_profile_section=preference_profile_text,
        dynamic_examples_section=dynamic_examples_text,
        founder_profile_section=founder_profile_text,
        enrichment_section=enrichment_text or format_enrichment_for_scorer(None),
    )
    structured_meta = format_structured_signal_meta(sig.get("engagement_meta"))
    user_prompt = SCORER_USER_PROMPT_TEMPLATE.format(
        source_platform=sig.get("source_platform", "unknown"),
        source_url=sig.get("url", ""),
        structured_meta=structured_meta,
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
    *,
    embeddings_out: dict[str, list[float]] | None = None,
    enable_enrichment: bool | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """
    阶段 2：强模型深度评分与持久化（支持 v2.0 4 维与历史 5 维）。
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

    try:
        founder_setting = repository.get_app_setting("founder_profile")
        founder_raw = (
            founder_setting.get("value_json") if isinstance(founder_setting, dict) else None
        )
    except Exception:
        founder_raw = None
    founder_profile_text = format_founder_profile_for_scorer(founder_raw)
    logger.info("阶段 2 评分已注入创始人双轴画像基线。")

    should_enrich = (
        enable_enrichment
        if enable_enrichment is not None
        else (settings.enable_pre_score_enrichment and isinstance(llm_client, LLMClient))
    )
    semaphore = asyncio.Semaphore(max(1, settings.scorer_concurrency))
    created_opportunities: list[dict[str, Any]] = []
    error_count = 0

    async def _worker(idx: int, cand: DedupCandidate) -> None:
        nonlocal error_count
        sig = cand.triaged.raw_signal
        async with semaphore:
            try:
                enrichment_data: dict[str, Any] | None = None
                if should_enrich and idx < max(0, int(settings.enrichment_max_candidates)):
                    try:
                        enrichment_data = await enrich_candidate_signal(
                            sig,
                            str(cand.triaged.triage.core_evidence or ""),
                            serper_api_key=settings.serper_api_key,
                            enable_crux=settings.enable_crux_lookup,
                            crux_cache_dir=settings.crux_cache_dir,
                        )
                    except Exception as exc:
                        logger.debug("Pre-score Enrichment 跳过: %s", exc)
                enrichment_text = format_enrichment_for_scorer(enrichment_data)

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
                    founder_profile_text=founder_profile_text,
                    enrichment_text=enrichment_text,
                )
                now_iso = datetime.now(timezone.utc).isoformat()
                evidence_urls, platforms, mention_count = _collect_merged_metadata(cand, now_iso)
                core_evidence = cand.triaged.triage.core_evidence or sig.get("title", "")

                opp_payload: dict[str, Any] = {
                    "title": card.title,
                    "category": card.category,
                    "opportunity_track": card.opportunity_track,
                    "card_v2_json": card.card_v2.model_dump() if card.card_v2 else None,
                    "total_score": card.total_score,
                    "scores": card.scores.model_dump(exclude_none=True),
                    "personal_fit_score": card.personal_fit_score,
                    "personal_fit_breakdown": (
                        card.personal_fit_breakdown.model_dump()
                        if card.personal_fit_breakdown
                        else None
                    ),
                    "personal_fit_reason": card.personal_fit_reason,
                    "quadrant": card.quadrant,
                    "enrichment_json": enrichment_data,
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
                if embeddings_out is not None and saved.get("id") and cand.embedding:
                    embeddings_out[str(saved["id"])] = list(cand.embedding)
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

    await asyncio.gather(*(_worker(idx, cand) for idx, cand in enumerate(candidates)))
    logger.info(
        "阶段 2 深度评分完成：输入 %d 条 -> 新入库机会 %d 条，异常 %d 条",
        len(candidates),
        len(created_opportunities),
        error_count,
    )
    return created_opportunities, error_count
