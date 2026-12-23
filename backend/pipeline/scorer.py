from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from config.founder_profile import format_founder_profile_for_scorer
from config.settings import Settings
from db.repository import BaseRepository
from pipeline.dedup import DedupCandidate
from pipeline.enricher import (
    DATAFORSEO_LOW_BALANCE_WARN_USD,
    DATAFORSEO_MIN_BALANCE_USD,
    build_failed_enrichment_payload,
    enrich_candidate_signal,
    extract_candidate_keywords,
    fetch_dataforseo_balance,
    fetch_dataforseo_search_volumes_detailed,
    format_enrichment_for_scorer,
    format_structured_signal_meta,
    has_relevant_probed_strong_free,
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
2. **五条红线绝不手软（命中则强制确定性封顶）**：
   - 企业核心账务/订单重 SLA、Shopify 重售后插件；
   - **ChatGPT / Claude 免费层可完成 80% 的薄套壳**（如卖 AI 批量生成纯文案/纯提示词且无确定性解析/画布壁垒）：`ai_zero_click_risk` 必须判 `chatgpt_replaceable`（总分封顶 ≤ 58）；
   - **零点击纯信息意图 / AdSense-only 站**（用户搜索即被 Google AI Overview 或摘要直接解答，只能靠低价展示广告糊口，或平台原生闭环可替代）：`ai_zero_click_risk` 必须判 `zero_click_or_adsense_only`（总分封顶 ≤ 49）；
   - 外行无法 10 秒肉眼验收的法律/医疗/税法方向；
   - 必须烧钱买量、陌生外联或真人实拍冷启动（注：仅靠个人大 V IP 露脸才能赚的也压低可复制性）；
   - **免费对面三问前置检查（评分前置步骤，必填 `card_v2.free_counterpart_check`，证据写入评分理由）**：
     打分前必须先基于上方外部检索事实与自身行业知识，逐一回答三个问题：
     1. **官方原生免费**（`official_native_free`）：目标平台/官方是否已内置同形态免费功能？（例：eBay 内置免费 AI description generator、KDP 官方免费 Cover Studio / Cover Creator / Cover Calculator、Google 官方免费工具）
     2. **同形态免费工具**（`same_form_free_tool`）：是否存在免费且**交付形态相同**的工具？（例：mrkeyword.io 免费粘贴 GSC CSV 本地分析蚕食不注册、BookPros / kdptoolsbox 免费同形态封面修复器）**只查「形态相同」**，免费核心+付费层（批量/去水印/API/持续监控）不算同形态；若存在，必须明确核查其是否不限量或额度足够日常使用（`same_form_free_unlimited_or_sufficient`）。
     3. **免费生成器层**（`generic_free_generator_covered`）：该能力是否已被通用免费工具覆盖？（例：照片生文案、AI 写标题、ListingGenie 等）
     - 检索不到也必须显式写出「未发现免费对面（已查 X 个来源）」，不许留空或默认没有。
     - **四条硬性反规避铁律（严禁钻空子）**：
       1. **锚定核心单点任务，严禁临时脑补增值工作流躲避封顶**：必须按当前机会/信号的核心交付形态判定 `official_native_free` 与 `same_form_free_tool`，严禁为了规避免费对面而把单点工具强行脑补升级成「多站周期历史+代理商客户报告」或「双平台批量校对导出」来填 `false`。
       2. **官方原生免费判定口径**：只要目标平台官方已内置免费功能覆盖核心任务（如 eBay 官方内置免费 AI 描述 / Magic AI Lister、Amazon KDP 官方免费 Cover Creator / Cover Studio / Cover Calculator、Google Search Console 官方报表），即使你设想了跨平台/批量增强版，核心单点仍必须判 `official_native_free: true`。
       3. **禁止以「未实测具体额度」规避 `same_form_free_unlimited_or_sufficient`**：只要检出 ≥1 个宣称免费/免注册/在线可用的同形态免费工具（如 gscdump、RankPortfolio、mrkeyword、Prolisto、BookPros 等），且页面/摘要未见明确严苛限额或重水印，默认判 `same_form_free_unlimited_or_sufficient: true`。
       4. **`free_core_paid_layer` 严格准入条件**：只有当「付费切口层（批量/去水印/API/持续监控等）」本身是该机会核心卖点、**且**已有可核查的同类付费竞品价格时，才允许判 `free_core_paid_layer` 并放行不封顶；**严禁在 `paid_layer_cheapest_competitor_price` 填「待核/暂无/未知」却仍判 `free_core_paid_layer`**。
     - **提示词只负责诚实产出免费对面证据与判断字段，最终分数封顶由系统代码层硬性执行**（官方原生免费同形态 → 封顶 45；同形态免费工具不限量或额度足够日常使用 → 封顶 50；免费核心+付费层且已有同类收费 → 不封顶）。
   - **免费竞品天花板四级判定（仅针对 `tool_product` 徽章展示，与上方三问保持一致）**：
     - `no_good_free`：无像样免费竞品；
     - `free_has_clear_gap`：免费竞品有明显硬伤（重水印/极低额度/必须登录/体验极差）；
     - `free_core_paid_layer`：免费核心功能已够用，但批量处理/去水印/API/持续监控/专业导出付费层已有同类收费（**不封顶**，但必须在 `paid_layer_wedge`、`paid_layer_cheapest_competitor_price` 及 `monetization_model` / `risks_and_traps` 中写清付费切口层和该层最便宜竞品价格）；
     - `free_good_enough_kill`：对面官方原生免费同形态，或同形态免费工具不限量/额度足够日常使用（由代码层硬封顶 45/50）。
3. **竞品收入证据分级严禁造假与打包误读（必填 `card_v2.revenue_evidence_audit`，决定单维与总分上限）**：
   - 引用竞品收入作付费证据时**必须标注来源与口径**，严格按可信度降序分级：
     `stripe_trustmrr_verified_subscription`（Stripe/TrustMRR 核验的订阅收入）> `self_reported_mrr`（自述 MRR）> `asking_price_or_arr_inferred`（成交价/ARR 推算）。
   - **打包收入防误读红线**：收入来自打包产品（多功能订阅、多 Agent 套装、AI 整书生成、教练/咨询混合收款，例如 Qadence 的 15 Agent 打包+咨询、kdpbook.io 的 AI 整书生成）时，**不得**直接作为单点切口的付费证据！必须设 `is_bundled_revenue: true`、`source_caliber: "bundled_or_mixed_unproven"`，并降级标注「打包收入，切口付费未证」。
   - 必须在 `what_it_proves`、`what_it_does_not_prove` 及评分理由中写清：**这笔收入到底证明了什么、没证明什么**。
   - `evidence_tier` 档位上限：
     - `verified_web_revenue`（🟢 网页端真实收入核验 · 盈利上限 **30 分**）：TrustMRR 支付 API 网页流水（MRR/30天营收）、Microns/Flippa 网页挂牌真实 ARR/月利润（若仅成交价/ARR 推算，代码层自动压至 ≤24 分；若属打包收入，代码层强制降级并压至 ≤22 分）。
     - `self_reported_revenue`（🔵 社区/X 自述收入 · 盈利上限 **26 分**）：Reddit 收入板块、HN 收入大帖、X `#buildinpublic` 开发者自述具体营收/月利润/首批付费客户（若 Enricher 交叉核验到官网定价页或 CrUX 自然流量，可打 22–26 分；未核验到则控制在 ≤ 22 分）。
     - `app_store_revenue`（🟣 移动端畅销榜佐证 · 默认盈利上限 **24 分** / 总分上限 **78 分**）：Apple App Store 畅销榜仅证明移动端品类有人付钱，迁移到 Web 存在获客与场景折损；**除非 Enricher 已实测核验存在网页端付费竞品，否则盈利维度严禁超过 24 分**。
     - `traffic_or_traction`（🟡 流量/热度/竞品付费墙佐证 · 盈利上限 **24 分** / 总分上限 **82 分**）：Uneed/Microlaunch/PH 新品、Enricher 实测竞品定价页有付费墙 + CrUX 流量、Google 搜索联想词、插件差评量、GitHub Star 增速等，但无直接收入披露。**严禁把 PH 票数、GitHub Stars 或 CrUX 排名当作收入验证**。
     - `inferred_hypothesis`（🟠 纯推测假设 · 盈利上限 **18 分** / 总分上限 **74 分**）：既无收入披露、也无明确付费竞品或外部流量佐证。
   - **DataForSEO 真实搜索量硬锚点**：若上方外部事实包含 DataForSEO 美国月搜索量，冷启动分必须锚定真实月量；若所有核心词均为 null/0，系统将强制把 `cold_start_clarity` 封顶 ≤ 18/35。
4. **创始人硬门自检（`card_v2.founder_gate`，必须诚实逐项核查，禁止因总分高就顺手给高 `personal_fit_score`）**：
   - `mvp_within_1_week`：单人借助 AI 编程 1 周内能否做出可收款 MVP？
   - `zero_cash_acquisition`：能否靠英文长尾 SEO / 导航站 / Chrome 免费钩子 / 社区演示零现金冷启动？（若依赖 B2B 销售外联、大 V IP、或客户靠烧广告买量则填 `false`）
   - `lightweight_ops`：是否即用即走低运维？（若涉及重数据抓取反爬维护、重卫星/实时数据管线、持续重客服、或平台风控封号风险则填 `false`）
   - `creem_friendly`：是否符合 Creem / LemonSqueezy 海外免备案收款合规与低退款要求？（涉及灰产/版权高风险/高争议订阅填 `false`）
   - `violated_rules`：列出命中的具体硬排斥项名称（无则填 `[]`）。凡命中硬排斥，系统将确定性压低 `personal_fit_score` ≤ 48 并禁止推送！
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
    "free_ceiling_verdict": "no_good_free" | "free_has_clear_gap" | "free_core_paid_layer" | "free_good_enough_kill",
    "free_counterpart_check": {{
      "official_native_free": false,
      "official_native_evidence": "目标平台/官方是否已内置同形态免费功能及证据（没有则写未发现）",
      "same_form_free_tool": false,
      "same_form_free_unlimited_or_sufficient": false,
      "same_form_free_evidence": "同形态免费工具名/URL与额度情况（免费核心+付费层不算同形态）",
      "generic_free_generator_covered": false,
      "generic_free_generator_evidence": "通用免费生成器层覆盖情况及工具名",
      "paid_layer_wedge": "若为免费核心+付费层，必填付费切口层（如批量/去水印/API/持续监控），否则留空",
      "paid_layer_cheapest_competitor_price": "若为免费核心+付费层，必填该付费层最便宜竞品价格（如 $9/月），否则留空",
      "checked_sources_count": 0,
      "checked_sources": [],
      "summary": "免费对面综合结论（检索不到时必须显式写：未发现免费对面（已查 X 个来源））"
    }},
    "revenue_evidence_audit": {{
      "source_caliber": "stripe_trustmrr_verified_subscription" | "self_reported_mrr" | "asking_price_or_arr_inferred" | "bundled_or_mixed_unproven" | "none",
      "is_bundled_revenue": false,
      "bundled_warning": "若为打包/混合收入，填 '打包收入，切口付费未证：...'，否则留空",
      "what_it_proves": "这笔竞品收入到底证明了什么",
      "what_it_does_not_prove": "这笔竞品收入没证明什么（如单点切口付费、留存、独立获客等）"
    }},
    "ai_zero_click_risk": "low" | "chatgpt_replaceable" | "zero_click_or_adsense_only",
    "founder_gate": {{
      "mvp_within_1_week": true,
      "zero_cash_acquisition": true,
      "lightweight_ops": true,
      "creem_friendly": true,
      "violated_rules": []
    }},
    "practice_readiness": {{
      "one_week_mvp": "1 句话说明 1 周内最小可上线形态",
      "paywall_design": "1 句话说明最合理的付费墙/点数包卡点（如 $9 买断 / 50 credits）",
      "zero_cash_channel": "1 句话说明零现金首波获客路径（具体词/社区/导航站）"
    }},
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


class FounderGateCheck(BaseModel):
    mvp_within_1_week: bool = True
    zero_cash_acquisition: bool = True
    lightweight_ops: bool = True
    creem_friendly: bool = True
    violated_rules: list[str] = Field(default_factory=list)


class PracticeReadinessV2(BaseModel):
    one_week_mvp: str = ""
    paywall_design: str = ""
    zero_cash_channel: str = ""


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


class FreeCounterpartCheck(BaseModel):
    official_native_free: bool = False
    official_native_evidence: str = ""
    same_form_free_tool: bool = False
    same_form_free_unlimited_or_sufficient: bool = False
    same_form_free_evidence: str = ""
    generic_free_generator_covered: bool = False
    generic_free_generator_evidence: str = ""
    paid_layer_wedge: str = ""
    paid_layer_cheapest_competitor_price: str = ""
    checked_sources_count: int = 0
    checked_sources: list[str] = Field(default_factory=list)
    summary: str = ""


RevenueSourceCaliberType = Literal[
    "stripe_trustmrr_verified_subscription",
    "self_reported_mrr",
    "asking_price_or_arr_inferred",
    "bundled_or_mixed_unproven",
    "none",
]


class RevenueEvidenceAudit(BaseModel):
    source_caliber: RevenueSourceCaliberType = "none"
    is_bundled_revenue: bool = False
    bundled_warning: str = ""
    what_it_proves: str = ""
    what_it_does_not_prove: str = ""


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
        "no_good_free",
        "free_has_clear_gap",
        "free_core_paid_layer",
        "free_good_enough_kill",
    ] = "free_has_clear_gap"
    free_counterpart_check: FreeCounterpartCheck | None = None
    revenue_evidence_audit: RevenueEvidenceAudit | None = None
    ai_zero_click_risk: Literal[
        "low",
        "chatgpt_replaceable",
        "zero_click_or_adsense_only",
    ] = "low"
    search_volume_verdict: Literal[
        "verified_high",
        "verified_mid",
        "verified_low",
        "unverified_null",
        "unverified_degraded",
        "disabled",
    ] = "disabled"
    enrichment_status: Literal["ok", "degraded", "failed"] = "ok"
    founder_gate: FounderGateCheck | None = None
    practice_readiness: PracticeReadinessV2 | None = None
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


def _evidence_total_cap_for_tier(evidence_tier: str, *, has_web_paid_competitor: bool = False) -> int:
    """总分证据天花板（防止纯推测靠其余维度刷到 88 分）。"""
    if evidence_tier in ("verified_web_revenue", "verified_revenue", "self_reported_revenue"):
        return 100
    if evidence_tier == "traffic_or_traction":
        return 82
    if evidence_tier == "app_store_revenue":
        return 84 if has_web_paid_competitor else 78
    return 74


_VERIFIED_PRICE_RE = re.compile(
    r"(?:[\$€£¥]\s*\d+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?\s*(?:usd|eur|gbp|/\s*(?:mo|month|yr|year|月|年)))",
    re.IGNORECASE,
)
_UNVERIFIED_PRICE_MARKERS: tuple[str, ...] = (
    "待核",
    "待验证",
    "未知",
    "暂无",
    "未核实",
    "tbd",
    "n/a",
    "unknown",
)


def _has_verified_paid_layer_price(price_text: str) -> bool:
    """检查付费切口层最便宜竞品价格是否为明确数字+货币/计价单位，而非占位词。"""
    text = (price_text or "").strip()
    if not text:
        return False
    low = text.lower()
    if any(m in low for m in _UNVERIFIED_PRICE_MARKERS):
        return False
    return bool(_VERIFIED_PRICE_RE.search(text))


def evaluate_free_counterpart_cap(
    free_check: FreeCounterpartCheck | dict[str, Any] | None,
    free_ceiling_verdict: str | None = None,
    *,
    has_probed_strong_free: bool = False,
    opportunity_kind: str = "tool_product",
) -> tuple[int | None, str | None]:
    """
    代码层硬约束：免费对面封顶规则（全品类适用，单点真值）。
    - 官方原生免费同形态 → 封顶 45（official_native_free_cap_45）
    - 同形态免费工具存在且不限量/额度足够日常使用 → 封顶 50（same_form_free_tool_cap_50）
    - 反规避兜底（仅 tool_product）：Enricher 实测命中相关的强免费无限制竞品页时，除非是带明确竞品价的 free_core_paid_layer，否则同样封顶 50
    - 免费核心+付费层且已有同类收费 → 不封顶（返回 None, None）
    """
    if isinstance(free_check, dict):
        official_native = bool(free_check.get("official_native_free"))
        same_form = bool(free_check.get("same_form_free_tool"))
        same_form_sufficient = bool(free_check.get("same_form_free_unlimited_or_sufficient"))
        paid_layer_price = str(free_check.get("paid_layer_cheapest_competitor_price") or "")
    elif free_check is not None:
        official_native = bool(free_check.official_native_free)
        same_form = bool(free_check.same_form_free_tool)
        same_form_sufficient = bool(free_check.same_form_free_unlimited_or_sufficient)
        paid_layer_price = str(free_check.paid_layer_cheapest_competitor_price or "")
    else:
        official_native = False
        same_form = False
        same_form_sufficient = False
        paid_layer_price = ""

    if official_native:
        return 45, "official_native_free_cap_45"
    if same_form and same_form_sufficient:
        return 50, "same_form_free_tool_cap_50"
    if free_ceiling_verdict == "free_good_enough_kill":
        return 50, "same_form_free_tool_cap_50"
    if has_probed_strong_free and (opportunity_kind or "tool_product") == "tool_product":
        if free_ceiling_verdict != "free_core_paid_layer" or not _has_verified_paid_layer_price(paid_layer_price):
            return 50, "same_form_free_tool_cap_50"
    return None, None


def _append_reason_if_missing(existing: str, fragment: str, marker: str | None = None) -> str:
    clean_frag = (fragment or "").strip()
    if not clean_frag:
        return existing
    check_token = (marker or clean_frag).strip()
    if check_token and check_token in (existing or ""):
        return existing
    base = (existing or "").strip()
    if not base:
        return clean_frag
    return f"{base}；{clean_frag}"


def _apply_deterministic_card_caps(
    card: "OpportunityCard",
    *,
    has_web_paid_competitor: bool = False,
    has_probed_strong_free: bool = False,
    search_volume_verdict: str | None = None,
    enrichment_status: str | None = None,
    checked_sources_count: int | None = None,
    checked_sources: list[str] | None = None,
) -> None:
    """集中执行所有确定性评分封顶与创始人硬门护栏（Validator 与 Enricher 二次核验共用，遵循 fail-closed 原则）。"""
    # 0. 在任何单维或总分修改前先锁定原始总分（幂等，二次调用绝不覆盖）
    if card.raw_total_score is None:
        card.raw_total_score = card.scores.computed_total

    free_cap: int | None = None
    free_cap_reason: str | None = None

    if card.card_v2 is not None:
        if search_volume_verdict in (
            "verified_high",
            "verified_mid",
            "verified_low",
            "unverified_null",
            "unverified_degraded",
            "disabled",
        ):
            card.card_v2.search_volume_verdict = search_volume_verdict  # type: ignore[assignment]
        if enrichment_status in ("ok", "degraded", "failed"):
            card.card_v2.enrichment_status = enrichment_status  # type: ignore[assignment]

        # 0.1 补齐免费对面检索来源数与未发现显式声明
        fcc = card.card_v2.free_counterpart_check
        if fcc is not None:
            if checked_sources_count is not None and fcc.checked_sources_count <= 0:
                fcc.checked_sources_count = max(0, int(checked_sources_count))
            if checked_sources and not fcc.checked_sources:
                fcc.checked_sources = [str(s) for s in checked_sources if str(s).strip()]
            if (
                not fcc.official_native_free
                and not fcc.same_form_free_tool
                and not fcc.generic_free_generator_covered
                and "未发现免费对面" not in (fcc.summary or "")
            ):
                declared = f"未发现免费对面（已查 {max(0, int(fcc.checked_sources_count))} 个来源）"
                fcc.summary = f"{declared}。{fcc.summary}".strip("。") if fcc.summary else declared

        # 0.2 竞品收入证据分级与打包收入降级（Stripe/TrustMRR 30 > 自述 MRR 26 > 成交价/ARR 推算 24；打包 <= 22）
        rea = card.card_v2.revenue_evidence_audit
        bundled_cap: int | None = None
        if rea is not None:
            if rea.is_bundled_revenue or rea.source_caliber == "bundled_or_mixed_unproven":
                rea.is_bundled_revenue = True
                if rea.source_caliber not in ("bundled_or_mixed_unproven",):
                    rea.source_caliber = "bundled_or_mixed_unproven"
                if card.card_v2.evidence_tier in ("verified_web_revenue", "verified_revenue"):
                    card.card_v2.evidence_tier = "traffic_or_traction"
                if "打包收入，切口付费未证" not in (rea.bundled_warning or ""):
                    rea.bundled_warning = (
                        f"打包收入，切口付费未证：{rea.bundled_warning}".rstrip("：")
                    )
                if "打包收入，切口付费未证" not in (card.card_v2.evidence_tier_note or ""):
                    card.card_v2.evidence_tier_note = _append_reason_if_missing(
                        card.card_v2.evidence_tier_note,
                        rea.bundled_warning,
                        marker="打包收入，切口付费未证",
                    )
                bundled_cap = 22
            elif rea.source_caliber == "asking_price_or_arr_inferred":
                bundled_cap = 24
            elif rea.source_caliber == "self_reported_mrr":
                bundled_cap = 26

        # 1. DataForSEO 真实搜索量冷启动封顶（fail-closed：余额不足/接口异常时 unverified_degraded 同样封顶 <=18）
        sv_verdict = card.card_v2.search_volume_verdict
        if card.scores.is_v2 and card.scores.cold_start_clarity is not None:
            if sv_verdict in ("unverified_null", "unverified_degraded") or card.card_v2.enrichment_status == "failed":
                card.scores.cold_start_clarity = min(card.scores.cold_start_clarity, 18)
            elif sv_verdict == "verified_low":
                card.scores.cold_start_clarity = min(card.scores.cold_start_clarity, 24)

        # 2. 免费对面代码层硬封顶评估（优先级：官方原生45 > 同形态免费50 > 实测强免费反规避50 > 免费核心+付费层不封顶）
        free_cap, free_cap_reason = evaluate_free_counterpart_cap(
            fcc,
            card.card_v2.free_ceiling_verdict,
            has_probed_strong_free=has_probed_strong_free,
            opportunity_kind=str(card.opportunity_kind or "tool_product"),
        )
        if free_cap is not None:
            card.card_v2.free_ceiling_verdict = "free_good_enough_kill"

        # 3. 证据等级单维封顶 + 免费对面单维压制（移除旧 v2.4 对 free_core_paid_layer 的 22 分封顶）
        cap = _evidence_cap_for_tier(
            card.card_v2.evidence_tier, has_web_paid_competitor=has_web_paid_competitor
        )
        if bundled_cap is not None:
            cap = min(cap, bundled_cap)
        if card.scores.is_v2 and card.scores.monetization_margin is not None:
            card.scores.monetization_margin = min(card.scores.monetization_margin, cap)
            if free_cap is not None:
                card.scores.monetization_margin = min(card.scores.monetization_margin, 10)
        elif card.scores.is_money_play and card.scores.revenue_proof is not None:
            card.scores.revenue_proof = min(card.scores.revenue_proof, cap)
            if free_cap is not None:
                card.scores.revenue_proof = min(card.scores.revenue_proof, 10)

        # 4. ChatGPT-80% 替代单维压制
        if card.card_v2.ai_zero_click_risk == "chatgpt_replaceable":
            if card.scores.is_v2 and card.scores.monetization_margin is not None:
                card.scores.monetization_margin = min(card.scores.monetization_margin, 12)
            elif card.scores.is_money_play and card.scores.revenue_proof is not None:
                card.scores.revenue_proof = min(card.scores.revenue_proof, 12)

        # 4.1 确保免费对面证据、付费切口层与打包收入警告进入评分理由（risks_and_traps）
        if fcc is not None:
            if fcc.summary:
                card.risks_and_traps = _append_reason_if_missing(
                    card.risks_and_traps,
                    f"免费对面核查：{fcc.summary}",
                    marker=fcc.summary[:24],
                )
            if card.card_v2.free_ceiling_verdict == "free_core_paid_layer" and (
                fcc.paid_layer_wedge or fcc.paid_layer_cheapest_competitor_price
            ):
                layer_note = (
                    f"付费切口层：{fcc.paid_layer_wedge or '待明确'}"
                    f"（最便宜竞品：{fcc.paid_layer_cheapest_competitor_price or '待核验'}）"
                )
                card.risks_and_traps = _append_reason_if_missing(
                    card.risks_and_traps,
                    layer_note,
                    marker="付费切口层：",
                )
        if rea is not None and rea.is_bundled_revenue and rea.bundled_warning:
            card.risks_and_traps = _append_reason_if_missing(
                card.risks_and_traps,
                rea.bundled_warning,
                marker="打包收入，切口付费未证",
            )

    card.total_score = card.scores.computed_total
    active_caps: list[tuple[int, str]] = []

    if card.card_v2 is not None:
        # 5. 总分证据天花板（防止纯推测刷到 88）
        total_ev_cap = _evidence_total_cap_for_tier(
            card.card_v2.evidence_tier, has_web_paid_competitor=has_web_paid_competitor
        )
        if total_ev_cap < 100:
            active_caps.append((total_ev_cap, f"evidence_tier_cap_{total_ev_cap}"))

        # 6. 免费对面总分硬封顶（全品类：官方原生 45 / 同形态免费 50；免费核心+付费层不封顶）
        if free_cap is not None and free_cap_reason:
            active_caps.append((free_cap, free_cap_reason))

        # 7. 零点击 / AdSense-only / ChatGPT 替代总分硬封顶
        if card.card_v2.ai_zero_click_risk == "zero_click_or_adsense_only":
            active_caps.append((49, "zero_click_or_adsense_only_cap_49"))
        elif card.card_v2.ai_zero_click_risk == "chatgpt_replaceable":
            active_caps.append((58, "chatgpt_replaceable_cap_58"))

        # 8. Enrichment 失败 fail-closed 保守封顶：严禁缺失外部核验的裸分项混入 ≥70 赚钱档
        if card.card_v2.enrichment_status == "failed":
            active_caps.append((69, "enrichment_failed_cap_69"))

    if active_caps:
        # 取最紧封顶；同等上限时免费对面封顶优先作为主因
        priority_map = {
            "official_native_free_cap_45": 0,
            "same_form_free_tool_cap_50": 1,
        }
        tightest_cap, tightest_reason = min(
            active_caps, key=lambda item: (item[0], priority_map.get(item[1], 10))
        )
        card.total_score = min(card.total_score, tightest_cap)
        if card.raw_total_score is not None and card.total_score < card.raw_total_score:
            if card.raw_total_score > tightest_cap:
                card.score_cap_reason = tightest_reason
            else:
                card.score_cap_reason = "dimension_cap"
        else:
            card.score_cap_reason = None
    elif card.raw_total_score is not None and card.total_score < card.raw_total_score:
        card.score_cap_reason = "dimension_cap"
    else:
        card.score_cap_reason = None

    if card.personal_fit_breakdown is not None:
        card.personal_fit_score = card.personal_fit_breakdown.computed_total

    # 9. 创始人硬门确定性压制（打破 LLM 高分顺手给高 fit 的光环效应）
    if card.card_v2 is not None and card.card_v2.founder_gate is not None and card.personal_fit_score is not None:
        fg = card.card_v2.founder_gate
        hard_violations = len([r for r in fg.violated_rules if str(r).strip()])
        if not fg.zero_cash_acquisition:
            hard_violations += 1
        if not fg.lightweight_ops:
            hard_violations += 1
        if not fg.creem_friendly:
            hard_violations += 1
        if hard_violations >= 2:
            card.personal_fit_score = min(card.personal_fit_score, 35)
        elif hard_violations == 1:
            card.personal_fit_score = min(card.personal_fit_score, 48)
        elif not fg.mvp_within_1_week:
            card.personal_fit_score = min(card.personal_fit_score, 62)

    if card.personal_fit_score is not None:
        card.quadrant = compute_quadrant(card.total_score, card.personal_fit_score)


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
    raw_total_score: int | None = Field(default=None, ge=0, le=100)
    score_cap_reason: str | None = None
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
        """强制执行免费竞品四级门、证据等级总分封顶、零点击/AI替代与创始人硬门护栏，回算总分、象限与三栏轨道。"""
        _apply_deterministic_card_caps(self)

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


_VERIFIED_WEB_PLATFORMS: frozenset[str] = frozenset({"trustmrr", "microns", "flippa"})
_SELF_REPORTED_WEB_PLATFORMS: frozenset[str] = frozenset(
    {"x_buildinpublic", "reddit_income", "hackernews_revenue"}
)
_WEB_REVENUE_PLATFORMS: frozenset[str] = _VERIFIED_WEB_PLATFORMS | _SELF_REPORTED_WEB_PLATFORMS
_APP_STORE_PLATFORMS: frozenset[str] = frozenset({"appstore_grossing"})


def _classify_slot_bucket(candidate: DedupCandidate) -> str:
    sig = candidate.triaged.raw_signal
    platform = str(sig.get("source_platform") or "").strip().lower()
    meta = sig.get("engagement_meta") if isinstance(sig.get("engagement_meta"), dict) else {}
    subtype = str(meta.get("evidence_subtype") or "").strip().lower()
    ev_level = str(meta.get("evidence_level") or "").strip().lower()

    if platform in _APP_STORE_PLATFORMS or subtype == "app_store_revenue":
        return "app_store"
    if platform in _SELF_REPORTED_WEB_PLATFORMS or subtype == "self_reported_revenue" or ev_level == "self_reported_revenue":
        return "self_reported_web"
    if (
        platform in _VERIFIED_WEB_PLATFORMS
        or subtype == "verified_web_revenue"
        or (ev_level == "verified_revenue" and meta.get("grossing_rank") is None)
    ):
        return "verified_web"
    return "community_oss"


def _engagement_priority(candidate: DedupCandidate) -> float:
    """组内优先级排序：网页端真收入 > 自述收入 > App 畅销榜（移除 rank_bonus 防止挤掉网页源）> 社区/开源热度。"""
    sig = candidate.triaged.raw_signal
    meta = sig.get("engagement_meta") if isinstance(sig.get("engagement_meta"), dict) else {}
    bucket = _classify_slot_bucket(candidate)

    if bucket in ("verified_web", "self_reported_web"):
        is_verified_web = bucket == "verified_web"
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


def _candidate_source_key(candidate: DedupCandidate) -> str:
    sig = candidate.triaged.raw_signal
    return str(sig.get("source_name") or sig.get("source_platform") or "unknown").strip().lower()


def select_candidates_by_quota(
    candidates: list[DedupCandidate], max_slots: int
) -> list[DedupCandidate]:
    """
    v2.4 深评名额分轨配额 + 单源上限（以 15 个名额为例）：
    - 网页真收入（verified_web：TrustMRR/Microns/Flippa）：保底 5 个，且单源硬上限 ≤ 4（≤27%，杜绝 TrustMRR 吃光配额）
    - 社区/X 自述收入（self_reported_web：Reddit收入/HN收入/X）：独立保底 ≥ 3 个，不再被 TrustMRR 挤死
    - 练手/痛点/开源轨（community_oss：Reddit痛点/GitHub/Chrome差评/Uneed等）：保底 ≥ 6 个（40%）
    - App Store 畅销榜（app_store）：硬上限 ≤ 2 个
    """
    if max_slots <= 0 or len(candidates) <= max_slots:
        return list(candidates)

    buckets: dict[str, list[DedupCandidate]] = {
        "verified_web": [],
        "self_reported_web": [],
        "community_oss": [],
        "app_store": [],
    }
    for cand in candidates:
        buckets[_classify_slot_bucket(cand)].append(cand)
    for key in buckets:
        buckets[key].sort(key=_engagement_priority, reverse=True)

    # 15 -> verified_web=5 (单源<=4), self_reported=3, community_oss=6 (40%), app_cap=1..2
    max_per_source = max(2, int(max_slots * 0.30))
    comm_target = max(1, round(max_slots * 0.40))
    self_rep_target = max(1, round(max_slots * 0.20)) if max_slots >= 5 else 1
    app_cap = min(2, max(1, max_slots // 7)) if max_slots >= 5 else (1 if max_slots >= 3 else 0)
    verified_target = max(1, max_slots - comm_target - self_rep_target - app_cap)

    selected: list[DedupCandidate] = []
    used_ids: set[int] = set()
    source_counts: dict[str, int] = {}

    def _can_take(cand: DedupCandidate, *, enforce_source_cap: bool = True) -> bool:
        if id(cand) in used_ids or len(selected) >= max_slots:
            return False
        if enforce_source_cap:
            skey = _candidate_source_key(cand)
            if source_counts.get(skey, 0) >= max_per_source:
                return False
        return True

    def _add(cand: DedupCandidate) -> None:
        used_ids.add(id(cand))
        selected.append(cand)
        skey = _candidate_source_key(cand)
        source_counts[skey] = source_counts.get(skey, 0) + 1

    def _take_round_robin(bucket_name: str, count: int, *, enforce_source_cap: bool = True) -> None:
        """桶内按来源轮询取样，避免单一高 MRR 源占满整个桶。"""
        by_source: dict[str, list[DedupCandidate]] = {}
        for c in buckets[bucket_name]:
            if id(c) in used_ids:
                continue
            skey = _candidate_source_key(c)
            by_source.setdefault(skey, []).append(c)
        source_order = list(by_source.keys())
        taken = 0
        while taken < count and len(selected) < max_slots and source_order:
            progressed = False
            next_order: list[str] = []
            for skey in source_order:
                if taken >= count or len(selected) >= max_slots:
                    break
                queue = by_source[skey]
                picked_one = False
                while queue:
                    cand = queue.pop(0)
                    if _can_take(cand, enforce_source_cap=enforce_source_cap):
                        _add(cand)
                        taken += 1
                        progressed = True
                        picked_one = True
                        break
                if queue and picked_one:
                    next_order.append(skey)
            if not progressed:
                break
            source_order = next_order

    # 第一轮：按四轨保底配额 + 单源上限分配
    _take_round_robin("verified_web", verified_target, enforce_source_cap=True)
    _take_round_robin("self_reported_web", self_rep_target, enforce_source_cap=True)
    _take_round_robin("community_oss", comm_target, enforce_source_cap=True)
    _take_round_robin("app_store", app_cap, enforce_source_cap=True)

    # 第二轮：若有桶未填满，先在遵守单源上限的前提下顺延补满非 App 候选
    if len(selected) < max_slots:
        for bname in ("self_reported_web", "community_oss", "verified_web"):
            _take_round_robin(bname, max_slots - len(selected), enforce_source_cap=True)

    # 第三轮：若非 App 候选仍不足，放宽单源上限补满非 App 候选（仍优先于突破 App 上限）
    if len(selected) < max_slots:
        remaining_non_app = [
            c
            for c in (
                *buckets["self_reported_web"],
                *buckets["community_oss"],
                *buckets["verified_web"],
            )
            if id(c) not in used_ids
        ]
        remaining_non_app.sort(key=_engagement_priority, reverse=True)
        for c in remaining_non_app:
            if len(selected) >= max_slots:
                break
            _add(c)

    # 第四轮兜底：仅当非 App 候选全部耗尽仍有空位时，才允许 App Store 补位
    if len(selected) < max_slots:
        for c in buckets["app_store"]:
            if len(selected) >= max_slots:
                break
            if id(c) not in used_ids:
                _add(c)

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
    title_embeddings_out: dict[str, list[float]] | None = None,
    enable_enrichment: bool | None = None,
    enrichment_cost_out: list[float] | None = None,
    enrichment_telemetry_out: dict[str, Any] | None = None,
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
    enrich_limit = max(0, int(settings.enrichment_max_candidates))
    if should_enrich and enrich_limit > 0:
        # 保障默认 15 条深评 100% 覆盖，不再因旧默认值 12 出现尾项裸分
        enrich_limit = max(enrich_limit, len(candidates))

    # v2.4.1: DataForSEO 免费余额预检 + 整批 1 次批量查量 + fail-closed 护栏（余额见底/失败绝不静默放行无锚点打分）
    dataforseo_active = bool(
        should_enrich and settings.enable_dataforseo and settings.has_dataforseo
    )
    df_volume_lookup: dict[str, dict[str, Any]] | None = None
    df_error_reason: str | None = None
    df_error_detail: str | None = None
    enrichment_failed_count = 0

    if dataforseo_active:
        # 1. 先调免费 /v3/appendix/user_data（$0）检查余额护栏
        bal_info = await fetch_dataforseo_balance(
            login=settings.dataforseo_login,
            password=settings.dataforseo_password,
        )
        bal_usd = bal_info.get("balance_usd")
        if enrichment_telemetry_out is not None:
            if bal_usd is not None:
                enrichment_telemetry_out["dataforseo_balance_usd"] = bal_usd
                enrichment_telemetry_out["dataforseo_estimated_runs_left"] = bal_info.get(
                    "estimated_runs_left"
                )
            enrichment_telemetry_out["dataforseo_balance_status"] = bal_info.get(
                "balance_status"
            )
            if bal_usd is not None and bal_usd < DATAFORSEO_LOW_BALANCE_WARN_USD:
                enrichment_telemetry_out["dataforseo_low_balance"] = True

        if bal_usd is not None and bal_usd < DATAFORSEO_MIN_BALANCE_USD:
            df_error_reason = "insufficient_balance"
            df_error_detail = (
                f"DataForSEO 余额不足（当前 ${bal_usd:.2f} < 单轮最低需求 ${DATAFORSEO_MIN_BALANCE_USD:.2f}），已触发 fail-closed 保守封顶"
            )
            logger.warning(df_error_detail)
        else:
            batch_keywords: list[str] = []
            for idx, cand in enumerate(candidates):
                if idx >= enrich_limit:
                    break
                batch_keywords.extend(
                    extract_candidate_keywords(
                        cand.triaged.raw_signal,
                        str(cand.triaged.triage.core_evidence or ""),
                        triage_keywords=list(cand.triaged.triage.search_keywords or []),
                        max_keywords=3,
                    )
                )
            if batch_keywords:
                df_res = await fetch_dataforseo_search_volumes_detailed(
                    batch_keywords,
                    login=settings.dataforseo_login,
                    password=settings.dataforseo_password,
                    location_code=settings.dataforseo_location_code,
                    language_code=settings.dataforseo_language_code,
                )
                df_cost = float(df_res.get("cost_usd") or 0.0)
                if enrichment_cost_out is not None and df_cost > 0:
                    enrichment_cost_out.append(df_cost)
                    if enrichment_telemetry_out is not None and bal_usd is not None:
                        after_bal = round(max(0.0, bal_usd - df_cost), 4)
                        enrichment_telemetry_out["dataforseo_balance_usd"] = after_bal
                        enrichment_telemetry_out["dataforseo_low_balance"] = (
                            after_bal < DATAFORSEO_LOW_BALANCE_WARN_USD
                        )
                if df_res.get("ok"):
                    df_volume_lookup = dict(df_res.get("results") or {})
                else:
                    # 关键护栏：保持 dataforseo_active=True，传入 df_error_reason，强制 fail-closed（cold_start <= 18）并显式告警
                    df_error_reason = str(df_res.get("error_reason") or "api_error")
                    df_error_detail = str(df_res.get("error_detail") or "DataForSEO 查量失败")

        if df_error_reason and enrichment_telemetry_out is not None:
            enrichment_telemetry_out["dataforseo_error"] = df_error_reason
            enrichment_telemetry_out["dataforseo_error_detail"] = df_error_detail

    semaphore = asyncio.Semaphore(max(1, settings.scorer_concurrency))
    created_opportunities: list[dict[str, Any]] = []
    error_count = 0

    async def _worker(idx: int, cand: DedupCandidate) -> None:
        nonlocal error_count, enrichment_failed_count
        sig = cand.triaged.raw_signal
        async with semaphore:
            try:
                enrichment_data: dict[str, Any] | None = None
                if should_enrich and idx < enrich_limit:
                    try:
                        enrichment_data = await enrich_candidate_signal(
                            sig,
                            str(cand.triaged.triage.core_evidence or ""),
                            serper_api_key=settings.serper_api_key,
                            enable_crux=settings.enable_crux_lookup,
                            crux_cache_dir=settings.crux_cache_dir,
                            triage_keywords=list(cand.triaged.triage.search_keywords or []),
                            search_volume_lookup=df_volume_lookup,
                            dataforseo_enabled=dataforseo_active,
                            dataforseo_error=df_error_reason,
                            dataforseo_error_detail=df_error_detail,
                        )
                    except Exception as exc:
                        enrichment_failed_count += 1
                        logger.warning(
                            "Pre-score Enrichment 异常失败（fail-visible 标记并触发保守封顶，signal_id=%s）: %s",
                            sig.get("id"),
                            exc,
                        )
                        enrichment_data = build_failed_enrichment_payload(
                            sig,
                            str(exc),
                            triage_keywords=list(cand.triaged.triage.search_keywords or []),
                            dataforseo_enabled=dataforseo_active,
                            dataforseo_error=df_error_reason,
                            dataforseo_error_detail=df_error_detail,
                        )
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
                # 二次确定性校验：结合 Enricher 实测的 App Store 网页付费竞品 + DataForSEO 搜索量冷启动封顶 + 总分证据天花板
                if card.card_v2 is not None:
                    rev_proof = (
                        enrichment_data.get("revenue_proof")
                        if isinstance(enrichment_data, dict)
                        else None
                    )
                    has_web_paid_comp = bool(
                        isinstance(rev_proof, dict) and rev_proof.get("has_web_paid_competitor")
                    )
                    sv_data = (
                        enrichment_data.get("search_volume")
                        if isinstance(enrichment_data, dict)
                        else None
                    )
                    sv_provider = str(sv_data.get("provider") or "") if isinstance(sv_data, dict) else ""
                    sv_verdict = (
                        str(sv_data.get("verdict") or "disabled")
                        if isinstance(sv_data, dict) and sv_provider in ("dataforseo", "dataforseo_error")
                        else None
                    )
                    enrich_status = (
                        str(enrichment_data.get("enrichment_status") or "ok")
                        if isinstance(enrichment_data, dict)
                        else None
                    )
                    fcs_data = (
                        enrichment_data.get("free_counterpart_search")
                        if isinstance(enrichment_data, dict)
                        else None
                    )
                    checked_cnt = (
                        int(fcs_data.get("checked_sources_count") or 0)
                        if isinstance(fcs_data, dict)
                        else None
                    )
                    checked_srcs = (
                        list(fcs_data.get("checked_sources") or [])
                        if isinstance(fcs_data, dict)
                        else None
                    )
                    platform_low = str(sig.get("source_platform") or "").strip().lower()
                    if platform_low == "appstore_grossing" and card.card_v2.evidence_tier in (
                        "verified_web_revenue",
                        "verified_revenue",
                    ):
                        card.card_v2.evidence_tier = "app_store_revenue"
                    has_probed_strong_free = has_relevant_probed_strong_free(
                        enrichment_data,
                        opportunity_kind=str(card.opportunity_kind or "tool_product"),
                    )
                    _apply_deterministic_card_caps(
                        card,
                        has_web_paid_competitor=has_web_paid_comp,
                        has_probed_strong_free=has_probed_strong_free,
                        search_volume_verdict=sv_verdict,
                        enrichment_status=enrich_status,
                        checked_sources_count=checked_cnt,
                        checked_sources=checked_srcs,
                    )

                now_iso = datetime.now(timezone.utc).isoformat()
                evidence_urls, platforms, mention_count = _collect_merged_metadata(cand, now_iso)
                core_evidence = cand.triaged.triage.core_evidence or sig.get("title", "")

                opp_title_emb: list[float] | None = None
                if isinstance(llm_client, LLMClient) or hasattr(llm_client, "embed"):
                    anchor_parts = [
                        p
                        for p in (
                            (card.title or "").strip(),
                            (card.pain_point_summary or "").strip(),
                        )
                        if p
                    ]
                    if anchor_parts:
                        try:
                            opp_title_emb = await llm_client.embed("\n".join(anchor_parts))
                        except Exception as emb_exc:
                            logger.debug("生成机会 title_embedding 失败（忽略继续）: %s", emb_exc)

                opp_payload: dict[str, Any] = {
                    "title": card.title,
                    "opportunity_kind": card.opportunity_kind,
                    "category": card.category,
                    "opportunity_track": card.opportunity_track,
                    "card_v2_json": card.card_v2.model_dump() if card.card_v2 else None,
                    "total_score": card.total_score,
                    "raw_total_score": (
                        card.raw_total_score
                        if card.raw_total_score is not None
                        else card.total_score
                    ),
                    "score_cap_reason": card.score_cap_reason,
                    "free_counterpart_checked_at": now_iso,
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
                    "title_embedding": opp_title_emb,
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
                if title_embeddings_out is not None and saved.get("id") and opp_title_emb:
                    title_embeddings_out[str(saved["id"])] = list(opp_title_emb)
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
    if enrichment_telemetry_out is not None:
        enrichment_telemetry_out["enrichment_failed_count"] = enrichment_failed_count
    logger.info(
        "阶段 2 深度评分完成：输入 %d 条 -> 新入库机会 %d 条，异常 %d 条，核验失败降级 %d 条",
        len(candidates),
        len(created_opportunities),
        error_count,
        enrichment_failed_count,
    )
    return created_opportunities, error_count
