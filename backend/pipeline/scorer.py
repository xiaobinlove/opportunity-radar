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
你是一位精通**海外独立网页变现与轻资产赚钱机会**（优先做英文站点：Web 微工具 / AI 单点工作流工具站，同时覆盖内容/SEO/目录站、AI 产品化服务、数字资产与小站收购改造/信息差）的冷酷选品与商业模式顾问。
你的核心任务是基于客观商业真值、免费竞品天花板与需求证据做冷酷评估，生成让创业者「30 秒看懂、分清数据可信度、判断要不要马上开干」的机会雷达卡片。

# 第一步：先判定 `opportunity_kind`（机会形态，5 选 1）
1. `tool_product`（工具产品）：独立 Web 微工具 / AI 单点工作流站 / 极简 Chrome 钩子扩展（免费体验 + $5-$19 点数包或订阅收美金）。
2. `content_site`（内容 / SEO / 目录站）：垂直评测对比站、联盟变现站（Affiliate）、程序化 SEO 目录站（Directory）、细分流量工具聚合站。
3. `productized_service`（AI 产品化服务）：先用「人工 + AI 工作流」给明确客群交付可量化结果收钱，验证付费后再决定是否做成 SaaS。
4. `digital_asset`（数字资产）：Notion/Excel/n8n/工作流模板、垂直数据集、行业素材包/Prompt 包等一次制作多次售卖的低售后资产。
5. `acquire_or_arbitrage`（收购改造 / 信息差）：在 Microns/Flippa/TrustMRR 买入已有 MRR 的小站通过 SEO/定价优化增收转手，或成熟的跨市场/跨平台信息差复刻。

# 核心前提（非常重要）
1. **开发工作量与 AI 工作流复杂度不是瓶颈**：开发者有强 AI 编程辅助，多步 AI 工作流、文件解析、公开内容提取与极简 Chrome 钩子扩展都可以快速实现，**禁止因为工程实现有点复杂度而扣分**。
2. **五条红线绝不手软（命中则总分必须压至 65 分以下）**：
   - 企业核心账务/订单重 SLA、Shopify 重售后插件；
   - ChatGPT 对话框薄套壳；
   - 外行无法 10 秒肉眼验收的法律/医疗/税法方向；
   - 必须烧钱买量、陌生外联或真人实拍冷启动（注：仅靠个人大 V IP 露脸才能赚的也压低可复制性）；
   - **已有免费无水印且够用竞品覆盖核心功能（仅针对 `tool_product`）**：若对面免费工具已经无水印够用且无硬伤，`free_ceiling_verdict` 判 `free_good_enough_kill`，总分压低至 ≤ 65 分。
3. **商业证据等级严禁造假（决定 `monetization_margin` 或 `revenue_proof` 上限）**：
   - `verified_web_revenue`（🟢 网页端真实收入核验 · 上限 **30 分**）：TrustMRR 支付 API 网页流水（MRR/30天营收）、Microns/Flippa 网页挂牌真实 ARR/月利润。
   - `self_reported_revenue`（🔵 社区/X 自述收入 · 上限 **26 分**）：Reddit 收入板块、HN 收入大帖、X `#buildinpublic` 开发者自述具体营收/月利润/首批付费客户（若 Enricher 交叉核验到官网定价页或 CrUX 自然流量，可打 22–26 分；未核验到则控制在 ≤ 22 分）。
   - `app_store_revenue`（🟣 移动端畅销榜佐证 · 默认上限 **24 分**）：Apple App Store 畅销榜仅证明移动端品类有人付钱，迁移到 Web 存在获客与场景折损；**除非 Enricher 已实测核验存在网页端付费竞品，否则盈利维度严禁超过 24 分**。
   - `traffic_or_traction`（🟡 流量/热度/竞品付费墙佐证 · 上限 **24 分**）：Uneed/Microlaunch/PH 新品、Enricher 实测竞品定价页有付费墙 + CrUX 流量、Google 搜索联想词、插件差评量、GitHub Star 增速等，但无直接收入披露。**严禁把 PH 票数、GitHub Stars 或 CrUX 排名当作收入验证**。
   - `inferred_hypothesis`（🟠 纯推测假设 · 上限 **18 分**）：既无收入披露、也无明确付费竞品或外部流量佐证。
4. **首站只跑通英文，多语种仅作第二站放大手段**：
   - 首站冷启动只看**英文精准长尾任务词 SEO + 免费导航站 + Chrome 英文插件钩子 + 精准社区演示**，多语种扩张思路只能写进 `second_stage_multilingual_note`。
5. **高算力成本强制对齐计费模式；开源商用合规红线**：
   - 中高算力成本（单次 $0.05+）：归为 `medium_high_ai_credits`，严禁建议无限包月，强制建议预充值 AI 点数包按次扣费。
   - 若信号带有 `commercial_license_risk: true`（GPL/AGPL/SSPL 等），严禁建议直接部署原开源代码闭源收费，必须在 `mvp_action` 与 `honest_red_flag` 中明确要求重写核心逻辑或仅作需求验证。

# 双评分卡标准（合计 100 分，宁严勿宽 — 根据 `opportunity_kind` 二选一！）

## 评分卡 A：当 `opportunity_kind == "tool_product"` 时使用（4 维合计 100 分）
1. **零预算英文冷启动拿量确定性（cold_start_clarity，0–35 分）**：
   - 26–35：有清晰英文 Google 任务长尾词或 Chrome 免费插件钩子截流，可配合导航站/GitHub/无露脸演示快速获客。
   - 15–25：有可验证英文搜索词或社区切口，需一定内容对比铺量。
   - 0–14：用户不知道搜什么词，必须烧钱买量或陌生外联。
2. **首单付费冲动与点数毛利健康度（monetization_margin，0–30 分）**：严格遵守上方证据等级封顶（`verified_web_revenue` ≤30 / `self_reported_revenue` ≤26 / `app_store_revenue` 默认≤24 / `traffic_or_traction` ≤24 / `inferred_hypothesis` ≤18；撞免费天花板 ≤10）。
3. **新人进场窗口与差异化切口（entry_window，0–20 分）**：近 1–6 个月有独立小站起量，或具备新词抢占/贵价软件单点剥离/开源免部署网页化/垂直细分空白切口。
4. **即用即走轻运维度 & 10 秒可验收性（lightweight_verifiability，0–15 分）**：上传/粘贴 → 自动产出 → 导出闭环爽、低客服、普通人 10 秒肉眼可验收。

## 评分卡 B：当 `opportunity_kind != "tool_product"`（赚钱思路）时使用（5 维合计 100 分）
1. **谁已经在赚（revenue_proof，0–30 分）**：客观收入证据强度，严格遵守上方证据等级封顶（`verified_web_revenue` ≤30 / `self_reported_revenue` ≤26 / `app_store_revenue` ≤24 / `traffic_or_traction` ≤24 / `inferred_hypothesis` ≤18）。
2. **启动成本与首笔收入速度（launch_speed_cost，0–25 分）**：
   - 20–25：几乎零资金投入（或小额可控预算），1–2 周内就能上线并测试第一笔真实变现/佣金/首单。
   - 12–19：需要 2–6 周内容/流程/小额收购铺垫，但启动门槛清晰可控。
   - 0–11：启动资金过高、周期过长（>3 个月才见一分钱）或强重资产。
3. **可复制性（replicability，0–20 分）**：
   - 15–20：完全不依赖个人大 V 粉丝、不靠露脸出镜、不靠圈子人脉，靠 SOP / SEO / AI 自动化 / 公开市场交易即可复制。
   - 8–14：需要一定选品审美或垂直运营耐心，但无硬性个人 IP 门槛。
   - 0–7：严重依赖创始人已有数万粉丝、行业内部关系或个人背书。
4. **天花板与可持续性（ceiling_sustainability，0–15 分）**：
   - 11–15：需求长期存在、可横向复制多站点/多客群、抗单一平台算法变更能力较好，月收入天花板可观（$1k–$10k+/月）。
   - 6–10：有一定平台/SEO 算法波动风险，但回本周期短、可矩阵化分散。
   - 0–5：极易被单一平台封号或一次性短期风口。
5. **与你画像的匹配（founder_alignment，0–10 分）**：结合下方创始人技能栈（AI 编程/自动化/英文 SEO/独立站）评估借力程度与轻运维匹配度。

# 个人匹配度评估（第二轴 personal_fit_score，0–100 分，结合下方创始人画像严格打分）
- **技能与 AI 杠杆契合度（skill_fit，0–30 分）**
- **英文冷启动/变现通道契合度（channel_fit，0–25 分）**
- **轻运维与无脏活可行性（time_feasibility，0–25 分）**
- **商业模式与收入目标匹配度（interest_fit，0–20 分）**（命中硬排斥则 personal_fit_score 严控 <= 40）

# 写作铁律（必须 100% 遵守）
- **人话对比锚点**：`card_v2.positioning_contrast` 必须用大白话一句话讲透差异化或赚钱切口，严禁抽象黑话。
- **双形态字段完整**：
  - 若 `opportunity_kind == "tool_product"`：`scores` 必须填评分卡 A 的 4 个字段（`cold_start_clarity` / `monetization_margin` / `entry_window` / `lightweight_verifiability`），认真填写 `workflow_steps`、`cold_start_pack` 与 `cheapest_free_alternative`；`money_play` 可填 null。
  - 若 `opportunity_kind != "tool_product"`（赚钱思路）：`scores` 必须填评分卡 B 的 5 个字段（`revenue_proof` / `launch_speed_cost` / `replicability` / `ceiling_sustainability` / `founder_alignment`），**必须完整填写 `card_v2.money_play`**（钱怎么来、谁在做含收入证据、第一周动作、收入天花板、最大风险）。
- **诚实标明证据等级**：必须如实标注 `evidence_tier` 与 `evidence_tier_note`。
- **具体英文搜索词**：`card_v2.cold_start_pack.search_keywords` 尽量给出 3–5 个海外真实会搜的英文词。
- **诚实泼冷水**：`card_v2.honest_red_flag` 必须点出最大 1 个现实翻车死穴。
{enrichment_section}{founder_profile_section}{preference_profile_section}{dynamic_examples_section}{negative_samples_section}
# Output Format
严格输出以下 JSON 结构（所有分析说明使用简体中文，搜索词与英文标题可保留英文）：
{{
  "title": "18 字以内的大白话机会标题（点明做什么/怎么赚 + 面向谁）",
  "opportunity_kind": "tool_product" | "content_site" | "productized_service" | "digital_asset" | "acquire_or_arbitrage",
  "category": "早鸟新秀跟进" | "起势微赛道" | "开源/工作流转网页" | "贵价单点剥离" | "细分场景工具" | "内容/目录变现" | "AI产品化服务" | "数字资产变现" | "收购改造/信息差",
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
  "personal_fit_reason": "1–2 句话说明该机会为何适合/不适合当前创始人",
  "target_audience": "具体到海外买单/搜索人群",
  "pain_point_summary": "2 句话讲清核心切口与痛点/商业逻辑证据",
  "monetization_model": "明确写出钱怎么赚、客单价或佣金/点数/买断结构",
  "mvp_action": "第 1 周可落地的 3 步具体动作",
  "acquisition_channel": "具体英文搜索词、平台流量入口或低成本获客路径",
  "risks_and_traps": "成本结构与最大 1 个现实翻车死穴",
  "tags": ["标签1", "标签2", "标签3"],
  "card_v2": {{
    "positioning_contrast": "不是……，而是……（一句话大白话讲透）",
    "workflow_steps": {{
      "input": "用户输入或上传什么（非工具类可简述核心素材/交付输入）",
      "free_hook": "免登录/免费给什么即时甜头（非工具类可写免费钩子/内容入口）",
      "paid_trigger": "在哪个节点收钱（点数包/联盟佣金/广告/服务费/模板售卖）"
    }},
    "money_play": {{
      "how_money_flows": "钱怎么来：流量/客户从哪来、在哪个环节完成转化收钱（非 tool_product 必填，tool_product 可填 null）",
      "who_is_earning": "谁已经在赚：列出具体站名/案例与可核查收入/利润证据",
      "first_week_action": "第一周动作：7 天内验证这个赚钱思路的最小具体动作",
      "revenue_ceiling": "收入天花板：现实月收入区间与放大方式（单站 vs 矩阵）",
      "biggest_risk": "最大风险：平台算法/获客/交付/收购踩坑死穴"
    }},
    "cost_billing_tier": "zero_low_cost" | "medium_high_ai_credits",
    "unit_cost_estimate": "单次/月度启动与算力成本估算",
    "evidence_tier": "verified_web_revenue" | "self_reported_revenue" | "app_store_revenue" | "traffic_or_traction" | "inferred_hypothesis",
    "evidence_tier_note": "1 句话说明证据等级依据",
    "cheapest_free_alternative": "列出当前最便宜/免费竞品（内容/服务/收购类可写主要替代方式与差异化空间）",
    "free_ceiling_verdict": "no_good_free" | "free_has_clear_gap" | "free_good_enough_kill",
    "benchmarks": [
      {{
        "name": "真实对标产品或站点名",
        "url": "来自证据的真实 URL 或 '待验证'",
        "pricing_or_traction": "真实收入/利润/定价或流量表现，无证据写 '待验证'"
      }}
    ],
    "entry_angle": "new_keyword" | "unbundle_bloated" | "oss_to_web" | "vertical_niche" | "content_affiliate" | "ai_service_first" | "acquire_optimize",
    "entry_angle_detail": "1 句话说明具体切口",
    "cold_start_pack": {{
      "search_keywords": ["english keyword 1", "english keyword 2", "english keyword 3"],
      "chrome_hook": "可搭配的极简 Chrome 商店免费钩子形态（无需则写 '暂不需要插件，直接网页/内容承接'）",
      "launch_play": "第 1 周零预算或极低成本拿到首批用户/验证首单的具体动作"
    }},
    "second_stage_multilingual_note": "跑通英文首单后的二阶段放大备选（无则留空）",
    "honest_red_flag": "诚实泼冷水：指出最可能卡住收入或毛利的 1 个现实死穴"
  }}
}}
注意：当 `opportunity_kind != "tool_product"` 时，`scores` 对象必须改用评分卡 B 的 5 个键：`revenue_proof` (0-30), `launch_speed_cost` (0-25), `replicability` (0-20), `ceiling_sustainability` (0-15), `founder_alignment` (0-10)！"""

SCORER_USER_PROMPT_TEMPLATE = """- 平台：{source_platform}
- 原文链接：{source_url}
- 结构化互动元数据：{structured_meta}
- 原始内容：
\"\"\"
{raw_content}
\"\"\""""


class WorkflowStepsV2(BaseModel):
    input: str = ""
    free_hook: str = ""
    paid_trigger: str = ""


class MoneyPlayV2(BaseModel):
    how_money_flows: str = ""
    who_is_earning: str = ""
    first_week_action: str = ""
    revenue_ceiling: str = ""
    biggest_risk: str = ""


class BenchmarkItemV2(BaseModel):
    name: str
    url: str = "待验证"
    pricing_or_traction: str = "待验证"


class ColdStartPackV2(BaseModel):
    search_keywords: list[str] = Field(default_factory=list)
    chrome_hook: str = ""
    launch_play: str = ""


OpportunityKindType = Literal[
    "tool_product",
    "content_site",
    "productized_service",
    "digital_asset",
    "acquire_or_arbitrage",
]

EvidenceTierType = Literal[
    "verified_web_revenue",
    "self_reported_revenue",
    "app_store_revenue",
    "verified_revenue",
    "traffic_or_traction",
    "inferred_hypothesis",
]


class CardV2(BaseModel):
    positioning_contrast: str
    workflow_steps: WorkflowStepsV2 = Field(default_factory=WorkflowStepsV2)
    money_play: MoneyPlayV2 | None = None
    cost_billing_tier: Literal["zero_low_cost", "medium_high_ai_credits"] = "zero_low_cost"
    unit_cost_estimate: str = ""
    evidence_tier: EvidenceTierType = "inferred_hypothesis"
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
        "content_affiliate",
        "ai_service_first",
        "acquire_optimize",
    ] = "new_keyword"
    entry_angle_detail: str = ""
    cold_start_pack: ColdStartPackV2 = Field(default_factory=ColdStartPackV2)
    second_stage_multilingual_note: str = ""
    honest_red_flag: str = ""


class OpportunityScores(BaseModel):
    # v2.0 工具产品 4 维评分（合计 100 分）
    cold_start_clarity: int | None = Field(default=None, ge=0, le=35)
    monetization_margin: int | None = Field(default=None, ge=0, le=30)
    entry_window: int | None = Field(default=None, ge=0, le=20)
    lightweight_verifiability: int | None = Field(default=None, ge=0, le=15)

    # v2.3 赚钱思路 5 维评分（合计 100 分）
    revenue_proof: int | None = Field(default=None, ge=0, le=30)
    launch_speed_cost: int | None = Field(default=None, ge=0, le=25)
    replicability: int | None = Field(default=None, ge=0, le=20)
    ceiling_sustainability: int | None = Field(default=None, ge=0, le=15)
    founder_alignment: int | None = Field(default=None, ge=0, le=10)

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
        money_fields = (
            self.revenue_proof,
            self.launch_speed_cost,
            self.replicability,
            self.ceiling_sustainability,
            self.founder_alignment,
        )
        legacy_fields = (
            self.willingness_to_pay,
            self.mvp_feasibility,
            self.competition_gap,
            self.acquisition_clarity,
            self.retention_compounding,
        )
        has_v2 = any(v is not None for v in v2_fields)
        has_money = any(v is not None for v in money_fields)
        has_legacy = any(v is not None for v in legacy_fields)
        if has_money:
            if not all(v is not None for v in money_fields):
                raise ValueError("v2.3 赚钱思路 5 维评分字段必须全部提供")
        elif has_v2:
            if not all(v is not None for v in v2_fields):
                raise ValueError("v2.0 4 维评分字段必须全部提供")
        elif has_legacy:
            if not all(v is not None for v in legacy_fields):
                raise ValueError("历史 5 维评分字段必须全部提供")
        else:
            raise ValueError("scores 至少需提供一套完整的评分维度")
        return self

    @property
    def is_money_play(self) -> bool:
        return self.revenue_proof is not None

    @property
    def is_v2(self) -> bool:
        return self.cold_start_clarity is not None

    @property
    def computed_total(self) -> int:
        if self.is_money_play:
            return (
                int(self.revenue_proof or 0)
                + int(self.launch_speed_cost or 0)
                + int(self.replicability or 0)
                + int(self.ceiling_sustainability or 0)
                + int(self.founder_alignment or 0)
            )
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


def _evidence_cap_for_tier(evidence_tier: str, *, has_web_paid_competitor: bool = False) -> int:
    if evidence_tier in ("verified_web_revenue", "verified_revenue"):
        return 30
    if evidence_tier == "self_reported_revenue":
        return 26
    if evidence_tier == "app_store_revenue":
        return 28 if has_web_paid_competitor else 24
    if evidence_tier == "traffic_or_traction":
        return 24
    return 18


class OpportunityCard(BaseModel):
    title: str
    opportunity_kind: OpportunityKindType = "tool_product"
    category: Literal[
        "早鸟新秀跟进",
        "起势微赛道",
        "开源/工作流转网页",
        "贵价单点剥离",
        "细分场景工具",
        "内容/目录变现",
        "AI产品化服务",
        "数字资产变现",
        "收购改造/信息差",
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
            cap = _evidence_cap_for_tier(self.card_v2.evidence_tier)
            if self.scores.is_v2 and self.scores.monetization_margin is not None:
                self.scores.monetization_margin = min(self.scores.monetization_margin, cap)
                if self.card_v2.free_ceiling_verdict == "free_good_enough_kill":
                    self.scores.monetization_margin = min(self.scores.monetization_margin, 10)
            elif self.scores.is_money_play and self.scores.revenue_proof is not None:
                self.scores.revenue_proof = min(self.scores.revenue_proof, cap)

        self.total_score = self.scores.computed_total
        if (
            self.opportunity_kind == "tool_product"
            and self.card_v2 is not None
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
                if self.card_v2.money_play and self.card_v2.money_play.how_money_flows:
                    self.monetization_model = self.card_v2.money_play.how_money_flows
                else:
                    tier_label = (
                        "预充值 AI 点数包按次扣费"
                        if self.card_v2.cost_billing_tier == "medium_high_ai_credits"
                        else "免费体验 + $5-$19 点数包/买断"
                    )
                    self.monetization_model = f"{tier_label}（{self.card_v2.workflow_steps.paid_trigger}）"
            if not self.mvp_action.strip():
                if self.card_v2.money_play and self.card_v2.money_play.first_week_action:
                    self.mvp_action = self.card_v2.money_play.first_week_action
                else:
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
                if self.card_v2.money_play and self.card_v2.money_play.biggest_risk:
                    parts.append(self.card_v2.money_play.biggest_risk)
                elif self.card_v2.honest_red_flag:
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


_WEB_REVENUE_PLATFORMS: frozenset[str] = frozenset(
    {"trustmrr", "microns", "flippa", "x_buildinpublic", "reddit_income", "hackernews_revenue"}
)
_APP_STORE_PLATFORMS: frozenset[str] = frozenset({"appstore_grossing"})


def _classify_slot_bucket(candidate: DedupCandidate) -> str:
    sig = candidate.triaged.raw_signal
    platform = str(sig.get("source_platform") or "").strip().lower()
    meta = sig.get("engagement_meta") if isinstance(sig.get("engagement_meta"), dict) else {}
    subtype = str(meta.get("evidence_subtype") or "").strip().lower()
    ev_level = str(meta.get("evidence_level") or "").strip().lower()

    if platform in _APP_STORE_PLATFORMS or subtype == "app_store_revenue":
        return "app_store"
    if (
        platform in _WEB_REVENUE_PLATFORMS
        or subtype in ("verified_web_revenue", "self_reported_revenue")
        or ev_level == "self_reported_revenue"
        or (ev_level == "verified_revenue" and meta.get("grossing_rank") is None)
    ):
        return "web_revenue"
    return "community_oss"


def _engagement_priority(candidate: DedupCandidate) -> float:
    """组内优先级排序：网页端真收入 > 自述收入 > App 畅销榜（移除 rank_bonus 防止挤掉网页源）> 社区/开源热度。"""
    sig = candidate.triaged.raw_signal
    meta = sig.get("engagement_meta") if isinstance(sig.get("engagement_meta"), dict) else {}
    bucket = _classify_slot_bucket(candidate)

    if bucket == "web_revenue":
        subtype = str(meta.get("evidence_subtype") or "").strip().lower()
        ev_level = str(meta.get("evidence_level") or "").strip().lower()
        is_verified_web = subtype == "verified_web_revenue" or (
            ev_level == "verified_revenue" and subtype != "self_reported_revenue"
        )
        rev_val = float(
            meta.get("mrr_usd")
            or meta.get("monthly_profit_usd")
            or meta.get("revenue_30d_usd")
            or (float(meta.get("arr_usd") or 0) / 12.0)
            or 0
        )
        likes_val = float(meta.get("likes") or meta.get("score_snapshot") or meta.get("points") or 0)
        base = 2_000_000.0 if is_verified_web else 1_200_000.0
        return base + min(rev_val, 500_000.0) + min(likes_val * 5.0, 50_000.0)

    if bucket == "app_store":
        # 不再给畅销榜加 (100-rank)*50 导致反超 TrustMRR/Microns；仅作桶内排序用
        rank = float(meta.get("grossing_rank") or 100)
        rating_cnt = float(meta.get("rating_count") or 0)
        return 500_000.0 + max(0.0, 100.0 - rank) + min(rating_cnt / 1000.0, 100.0)

    return float(
        meta.get("stars_today")
        or meta.get("upvotes")
        or meta.get("likes")
        or meta.get("score_snapshot")
        or meta.get("points")
        or meta.get("budget")
        or 0
    )


def select_candidates_by_quota(
    candidates: list[DedupCandidate], max_slots: int
) -> list[DedupCandidate]:
    """v2.3 深评名额按来源配额制分配（以 15 个名额为例：网页收入 ≥7 / App 畅销 ≤2 / 社区与开源 ≥4 / 其余探索补位）。"""
    if max_slots <= 0 or len(candidates) <= max_slots:
        return list(candidates)

    buckets: dict[str, list[DedupCandidate]] = {
        "web_revenue": [],
        "app_store": [],
        "community_oss": [],
    }
    for cand in candidates:
        buckets[_classify_slot_bucket(cand)].append(cand)
    for key in buckets:
        buckets[key].sort(key=_engagement_priority, reverse=True)

    # 按比例计算配额：15 -> web>=7, app<=2, community>=4, 剩余2个探索/顺延
    web_target = max(1, round(max_slots * 0.47))
    app_cap = min(2, max(1, max_slots // 7)) if max_slots >= 5 else (1 if max_slots >= 3 else 0)
    comm_target = max(1, round(max_slots * 0.27))

    selected: list[DedupCandidate] = []
    used_ids: set[int] = set()

    def _take(bucket_name: str, count: int) -> None:
        taken = 0
        for c in buckets[bucket_name]:
            if taken >= count or len(selected) >= max_slots:
                break
            cid = id(c)
            if cid in used_ids:
                continue
            used_ids.add(cid)
            selected.append(c)
            taken += 1

    # 第一轮：保障网页收入主力 + 社区/开源基本盘 + App Store 硬上限
    _take("web_revenue", web_target)
    _take("community_oss", comm_target)
    _take("app_store", app_cap)

    # 第二轮：剩余名额（含探索位）优先从网页收入与社区/开源顺延补满（不突破 App Store 硬上限）
    remaining_non_app = [
        c
        for c in (*buckets["web_revenue"], *buckets["community_oss"])
        if id(c) not in used_ids
    ]
    remaining_non_app.sort(key=_engagement_priority, reverse=True)
    for c in remaining_non_app:
        if len(selected) >= max_slots:
            break
        used_ids.add(id(c))
        selected.append(c)

    # 第三轮兜底：仅当非 App 候选全部耗尽仍有空位时，才允许 App Store 补位
    if len(selected) < max_slots:
        for c in buckets["app_store"]:
            if len(selected) >= max_slots:
                break
            if id(c) not in used_ids:
                used_ids.add(id(c))
                selected.append(c)

    return selected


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
            "触发深评名额配额截断：待深评信号 %d 条超过上限 %d，按来源配额制分配（网页收入优先、App 畅销严控上限）。",
            len(candidates),
            settings.max_deep_score_per_run,
        )
        candidates = select_candidates_by_quota(candidates, settings.max_deep_score_per_run)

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
                # 二次确定性校验：App Store 信号仅当 Enricher 确认存在网页端付费竞品时才放开 24 分封顶
                if card.card_v2 is not None:
                    rev_proof = (
                        enrichment_data.get("revenue_proof")
                        if isinstance(enrichment_data, dict)
                        else None
                    )
                    has_web_paid_comp = bool(
                        isinstance(rev_proof, dict) and rev_proof.get("has_web_paid_competitor")
                    )
                    platform_low = str(sig.get("source_platform") or "").strip().lower()
                    if platform_low == "appstore_grossing" and card.card_v2.evidence_tier in (
                        "verified_web_revenue",
                        "verified_revenue",
                    ):
                        card.card_v2.evidence_tier = "app_store_revenue"
                    if card.card_v2.evidence_tier == "app_store_revenue":
                        cap = _evidence_cap_for_tier(
                            "app_store_revenue", has_web_paid_competitor=has_web_paid_comp
                        )
                        if card.scores.is_v2 and card.scores.monetization_margin is not None:
                            card.scores.monetization_margin = min(card.scores.monetization_margin, cap)
                        elif card.scores.is_money_play and card.scores.revenue_proof is not None:
                            card.scores.revenue_proof = min(card.scores.revenue_proof, cap)
                        card.total_score = card.scores.computed_total
                        if card.personal_fit_score is not None:
                            card.quadrant = compute_quadrant(card.total_score, card.personal_fit_score)

                now_iso = datetime.now(timezone.utc).isoformat()
                evidence_urls, platforms, mention_count = _collect_merged_metadata(cand, now_iso)
                core_evidence = cand.triaged.triage.core_evidence or sig.get("title", "")

                opp_payload: dict[str, Any] = {
                    "title": card.title,
                    "opportunity_kind": card.opportunity_kind,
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
