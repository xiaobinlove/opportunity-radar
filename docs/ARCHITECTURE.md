# 技术架构与工程设计（ARCHITECTURE）

## 1. 架构定位与设计原则

本项目定位为**单人可维护的轻量级数据管道**，采用 Python 3.11+ 单体项目配合定时调度（GitHub Actions 或轻量 VPS Cron），不做微服务拆分，重点解决三个核心问题：
1. **采集省心**：高反爬站点直接外包给 Apify / Firecrawl，不自建代理池与反爬对抗系统。
2. **成本可控**：通过“轻量初筛 + 向量去重”拦截 85% 以上噪音，将强模型调用压到每天 30–50 条，整体月成本控制在 $8–$25。
3. **高信噪比**：引入跨平台语义去重与“多源共振”加权，把单点吐槽升级为趋势信号。

## 2. 端到端数据流

```text
[采集调度器] (Tier A API/RSS · Tier B Firecrawl · Tier C Apify)
      │
      ▼  URL 规范化 + SHA-256 硬去重 -> 写入 raw_signals (status=pending)
[阶段 1：初筛去噪] (轻量模型 asyncio 并发 + 动态注入 blacklist_rules)
      │
      ├─ pass=false -> 更新 raw_signals (status=rejected)
      │
      ▼  pass=true (提取 core_evidence)
[向量语义去重] (Embedding -> Supabase pgvector 检索近 14 天余弦相似度 >= 0.88)
      │
      ├─ 命中已有机会 -> 原机会 mention_count + 1，追加 evidence_urls，跳过阶段 2
      │
      ▼  全新机会
[阶段 2：深度评分] (强模型 5 维打分 + Pydantic 强校验 -> 写入 opportunities)
      │
      ▼  筛选当日新增或共振升级且 total_score >= 75 的 Top 3-5
[分发与反馈] (飞书 / Telegram 日报卡片 -> 人工标记有效或补充屏蔽词)
```

## 3. 核心模块设计

### 3.1 分级采集层（`collectors/`）

所有采集器必须继承 `BaseCollector` 并输出统一的 `RawSignal` 模型，屏蔽不同平台的字段差异：

```python
from datetime import datetime
from pydantic import BaseModel, HttpUrl

class RawSignal(BaseModel):
    source_platform: str        # 如 reddit / upwork / github / indiehackers
    source_name: str            # 对应 sources.yaml 中的唯一名称
    url: HttpUrl                # 规范化后的原始链接
    title: str                  # 标题或摘要
    raw_content: str            # 清洗后的纯文本/Markdown 正文（建议截断至 4000 字符）
    author: str | None = None
    engagement_meta: dict = {}  # 点赞、评论数、预算金额、Star 数等原始指标
    published_at: datetime | None = None
```

按站点反爬难度分为三层：
- **Tier A（免 Key 公开接口 / 直抓）**：Reddit（Arctic Shift 公开检索接口，无需旧版 OAuth Key；如需评论区/实时点赞可切至 Apify）、GitHub Trending。零成本、稳定。
- **Tier B（网页正文提取）**：Firecrawl / Jina Reader。专门处理文章型站点（IndieHackers、Starter Story、垂直目录站），直接输出干净 Markdown。
- **Tier C（托管爬虫服务）**：Apify Actors。专门处理强风控站点（Upwork、G2、Shopify 插件差评、Etsy、小红书、X），按量付费。

### 3.2 三层去重与“多源共振”机制（`pipeline/dedup.py`）

1. **第一层：URL 规范化与哈希硬去重**
   - 去除 `utm_*`、`ref`、`fbclid` 等追踪参数和末尾斜杠，计算 SHA-256 作为 `url_hash`。
   - 写入 `raw_signals` 表时使用 `ON CONFLICT (url_hash) DO NOTHING`。
2. **第二层：向量语义去重**
   - 仅对通过阶段 1 的信号，使用 `core_evidence`（而非整篇冗长原文）生成 `1536` 维 Embedding（如 `text-embedding-3-small` 或兼容维度）。
   - 调用 Supabase RPC 函数 `match_similar_opportunities`，在过去 14 天入库的 `opportunities` 中检索余弦相似度 `>= 0.88` 的记录。
3. **第三层：热度聚合与共振预警**
   - 若命中已有机会：不调用阶段 2 强模型，直接将当前 URL 写入旧机会的 `evidence_urls` 数组，并将 `mention_count` 加 1、更新 `last_seen_at`。
   - 当 `mention_count >= 3` 且涉及 2 个以上不同平台时，推送卡片自动标记为 **“🔥 跨平台共振”**，优先置顶展示。

### 3.3 容错、限流与熔断策略

- **单源隔离**：`main.py` 遍历采集器时独立捕获异常并记录错误日志，单个数据源超时或反爬报错**不得中断**其他数据源及当日日报推送。
- **指数退避重试**：所有外部 API（采集器、LLM、Supabase）统一使用 `tenacity` 重试 3 次（间隔 2s / 4s / 8s）。
- **JSON 强校验**：阶段 1 与阶段 2 均开启模型原生的 Structured Outputs / JSON Mode，并用 `Pydantic` 做字段类型与分数范围校验（如 `total_score` 必须等于 5 个子分之和，防止大模型算术幻觉）。
- **费用熔断**：单次运行硬编码 `MAX_DEEP_SCORE_PER_RUN = 50`，若某天出现异常流量爆发，按原始互动量或来源优先级截断，防止 API 账单失控。

## 4. 定时调度与部署方案

推荐使用 **GitHub Actions**（零服务器成本）：
- Cron 表达式：`30 23 * * *`（UTC 23:30 = 北京时间次日早 07:30）。
- 所有 API Key 存入 GitHub Repository Secrets。
- 运行结束后，若 `main.py` 退出码非 0，通过飞书/Telegram 发送告警通知（或由 GitHub Actions 默认邮件告警）。

## 5. 月度运行成本估算（日均 500 条原始信号）

| 项目 | 日均消耗估算 | 月度预估费用 |
| :--- | :--- | :--- |
| 阶段 1 初筛（轻量模型） | 500 条 × ~800 tokens | $0.5 – $2.0 |
| Embedding 向量化 | 60 条 × ~200 tokens | < $0.2 |
| 阶段 2 深评（强推理模型） | 40 条 × ~2000 tokens | $2.5 – $6.0 |
| Apify / Firecrawl 采集 | 每日定点抓取外包/差评 | $5.0 – $15.0（含免费额度） |
| Supabase + GitHub Actions | 免费版额度内 | $0 |
| **合计** | — | **$8 – $25 / 月** |
