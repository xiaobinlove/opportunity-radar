# 技术架构与工程设计（ARCHITECTURE）

## 1. 架构定位与演进原则

本项目采用渐进式单体演进路线，不做早期微服务过度拆分：
- **v0.1 现状（已跑通）**：Python 3.11+ 单体管道脚本，支持 CLI 手动触发与 GitHub Actions 定时运行，内置 `InMemoryRepository` 试运行与 `SupabaseRepository` 持久化。
- **v0.2–v1.0 演进（VPS 常驻化）**：面向自有 VPS 上的 **Docker Compose 常驻架构**（`postgres` + `api` + `web` + `caddy`），打通 Telegram 交互反馈、Web 机会工作台、Deep Dive 深挖 Agent 与半产品化情报出版。

核心设计解决三个问题：
1. **采集省心**：高反爬站点外包给 Apify / Firecrawl，不自建代理池与反爬对抗系统。
2. **成本可控**：通过“轻量初筛 + 双层向量去重”拦截 85% 以上噪音，将强模型深评压到每天 30–50 条；同时为 Apify 和 Deep Dive Agent 设置硬性额度护栏。
3. **高信噪比与可进化**：通过跨平台语义共振加权与 `dismissed` 高分负样本回流，把单点吐槽升级为趋势信号并持续校准评分模型。

## 2. 端到端数据流

```text
[采集调度器] (Tier A 免Key/直抓 · Tier B Firecrawl正文下钻 · Tier C Apify差评/定制)
      │  └─ 源角色分层：demand (需求痛点) / supply (供给参考库，不进AI漏斗)
      ▼  URL 规范化 + SHA-256 硬去重 -> 写入 raw_signals (status=pending, source_role)
[阶段 1：初筛去噪] (轻量模型并发 + blacklist_rules + 创始人硬排斥 + 误杀捞回正样本)
      │
      ├─ pass=false -> 更新 raw_signals (status=rejected -> 盲审抽检估算 FNR)
      │
      ▼  pass=true (提取 core_evidence)
[向量语义去重] (Embedding -> 批次内内存余弦去重 + 近 14 天数据库 pgvector 检索 >= 0.88)
      │
      ├─ 命中已有/同批机会 -> mention_count + 1，刷新所属主题指标
      │
      ▼  全新机会 -> 打分前外部事实验证 (Google Autocomplete / GitHub / DuckDuckGo 竞品)
[阶段 2：双轴深度评分] (机会质量 5 维 + 个人适配 4 维 + 2×2 象限 + 行动深度加权 Few-Shot)
      │
      ▼  [阶段 2.5：需求主题聚类] -> 挂载/新建 problem_themes + 4 维客观证据分 + 首现/加速/Watchlist 提醒
      │
      ▼  推送前 Pairwise 小组相对重排 + 保留 1 条探索位 (is_exploration)
[分发与自进化] (Telegram / 飞书 / Web 工作台 -> 行动漏斗验证 -> 扩源 Agent / Bandit ROI 反馈)
```

## 3. 核心模块设计

### 3.1 分级采集层（`collectors/`）

所有采集器继承 `BaseCollector` 并输出统一的 `RawSignal` 模型（见 [backend/collectors/base.py](../backend/collectors/base.py)），屏蔽不同平台的字段差异：

```python
from datetime import datetime
from pydantic import BaseModel, HttpUrl

class RawSignal(BaseModel):
    source_platform: str        # 如 reddit / upwork / github / indiehackers / shopify_app_store
    source_name: str            # 对应 sources.yaml 中的唯一名称
    url: HttpUrl                # 规范化后的原始链接
    title: str                  # 标题或摘要
    raw_content: str            # 清洗后的纯文本/Markdown 正文（截断至 4000 字符）
    author: str | None = None
    engagement_meta: dict = {}  # 点赞、评论数、预算金额、Star 数等原始指标
    published_at: datetime | None = None
```

按站点反爬难度与内容深度分为三层：
- **Tier A（免 Key 公开接口 / 直抓）**：
  - Reddit（Arctic Shift 公开检索接口；v0.2 增加命中主贴的 Top 10 评论区下钻）。
  - GitHub Trending（网页直抓；v0.2 补抓仓库 `README.md` 摘要）。
- **Tier B（网页正文提取）**：Firecrawl（已配置 Key，未配置时自动降级 Jina Reader）。v0.2 升级为“列表页发现 → URL 硬去重过滤 → 仅对新链接抓正文”的二级下钻模式，避免列表片段过浅。
- **Tier C（托管爬虫服务）**：Apify Actors。专门处理强风控站点（Shopify App Store 差评、Chrome Web Store 差评、G2、Upwork、小红书），按量付费并强制设置单次 `maxItems` 上限。

### 3.2 数据持久化层（`db/`）—— VPS 自托管 PostgreSQL 为主

- **推荐主方案（v0.2 落地）：VPS 自托管 PostgreSQL 16 + `pgvector`**
  - 使用官方镜像 `pgvector/pgvector:pg16` 在 VPS Docker Compose 中运行，**零改造直接复用**现有 [backend/db/schema.sql](../backend/db/schema.sql) 的全部表结构、HNSW 向量索引与 `match_similar_opportunities` RPC/SQL 函数。
  - 优势：无第三方 SaaS 行数/流量/休眠限制，容器内网毫秒级读写，商业情报与私有笔记完全自主可控。
  - 在 `db/repository.py` 中新增 `PostgresRepository`（基于 `psycopg[binary,pool]` 通过 `DATABASE_URL` 直连），与现有 `SupabaseRepository`、`InMemoryRepository` 共享 `BaseRepository` 抽象接口。
  - 运维护栏：VPS 宿主机/容器侧配置每日 `pg_dump` 压缩备份与 14 天轮转。
- **备选兼容方案**：云托管 Supabase（配置 `SUPABASE_URL` / `SUPABASE_SERVICE_ROLE_KEY`）及本地调试内存模式（`--dry-run`）。

### 3.3 三层去重与“多源共振”机制（`pipeline/dedup.py`）

1. **第一层：URL 规范化与哈希硬去重**
   - 去除 `utm_*`、`ref`、`fbclid` 等追踪参数和末尾斜杠，计算 SHA-256 作为 `url_hash`。
   - 写入 `raw_signals` 表时使用 `ON CONFLICT (url_hash) DO NOTHING`。
2. **第二层：跨日 + 同批次向量语义去重**
   - 仅对通过阶段 1 的信号，使用 `core_evidence` 生成 `1536` 维 Embedding。
   - **跨日去重（v0.1 已实现）**：调用 `match_similar_opportunities`，在过去 14 天入库的 `opportunities` 中检索余弦相似度 `>= 0.88` 的记录。
   - **同批次去重（v0.2 补齐）**：同一次运行中进入待深评的候选在落库前先做批次内内存余弦比对，相似度 `>= 0.88` 直接合并为多证据候选，彻底修复同日重复生成相似卡片的漏洞。
3. **第三层：热度聚合与共振预警**
   - 若命中已有机会：不调用阶段 2 强模型，直接将当前 URL 追加到 `evidence_urls` 数组，并将 `mention_count` 加 1、更新 `last_seen_at`。
   - 当 `mention_count >= 3` 且涉及 2 个以上不同平台时，推送卡片自动标记为 **“🔥 跨平台共振”**，优先置顶展示。

### 3.4 容错、限流与熔断策略

- **单源隔离**：`main.py` 遍历采集器时独立捕获异常并记录 `sources_config.last_error` 与 `pipeline_runs` 台账，单个数据源超时或报错**不得中断**其他源及当日日报推送。
- **指数退避重试**：所有外部 API（采集器、LLM、数据库）统一使用 `tenacity` 重试 3 次（间隔 2s / 4s / 8s）。
- **JSON 强校验**：阶段 1 与阶段 2 均开启 Structured Outputs / JSON Mode，并用 `Pydantic` 做字段类型与分数范围校验（强制用 5 维子分重新求和覆盖 `total_score`）。
- **费用熔断**：硬编码 `MAX_DEEP_SCORE_PER_RUN = 50`，Apify 采集强制 `maxItems` 限制，v0.2 起 `pipeline_runs` 记录单次估算成本，v1.1 起支持 `DAILY_BUDGET_USD` 日预算自动熔断告警。

### 3.5 运行时多模型路由与调度热更新（v1.3–v1.4）

- **多模型热切换与独立向量路由（`pipeline/llm_client.py` + `app_settings`）**：支持在 Google Gemini 4 官方 SDK（`thinking_level` + `thoughts_token_count` 账单计入）、ChatGPT 中转站（OpenAI `Responses API` / `Chat Completions`，支持 `OPENAI_EXTRA_HEADERS`）与 DeepSeek 之间通过 `/sources` 面板在线热切换并持久化至 `app_settings['llm']`；向量检索始终独立使用 `gemini-embedding-001`（`1536` 维），切换聊天大模型不破坏历史向量空间。
- **调度热更新与运行状态观测（`api/scheduler.py` + `raw_signals.run_id`）**：`APScheduler` 的周期与开关配置持久化在 `app_settings['scheduler']`，支持首页及 `/sources` 无重启热加载；运行过程中通过 `progress_callback` 上报阶段进度与当前数据源，结束时计算 `outcome` 诊断结论与 Top 3 淘汰理由；`raw_signals.run_id` 与 `rescued_at` 将单次运行与原始信号明细精确关联，支撑台账下钻与「误杀捞回」重评闭环。

### 3.6 双轴评估、需求主题聚类与自进化架构（v1.5–v1.8）

- **显式创始人画像与 2×2 双轴决策**：`app_settings['founder_profile']` 持久化技能栈、已有渠道、时间预算、目标 MRR 与硬排斥项；阶段 1 提前拦截硬排斥方向，阶段 2 输出机会质量分（`total_score`）+ 个人匹配度（`personal_fit_score`）及四象限分类（`priority` / `market_only` / `niche_fit` / `skip`）。
- **需求主题聚合引擎（`pipeline/themes.py`）**：通过 `problem_themes.centroid_embedding` 将跨平台相似机会聚合成长期主题，确定性计算 4 维客观证据分并识别 `emerging → accelerating` 跃迁与 Watchlist 订阅提醒。
- **评分可信度增强与自进化闭环**：`pipeline/enricher.py` 在打分前并发检索外部意图与竞品事实；`pipeline/reranker.py` 在推送前执行小组相对排序并保留探索位；`pipeline/evolution.py` 与 `agents/expander.py` 持续追踪北极星指标（`Precision@5` / `FNR` / 可立项主题数）、Thompson Sampling Bandit ROI 与一键采纳扩源提案。

## 4. 定时调度与部署架构演进

### 方案 A：轻量无状态调度（v0.1 现状，适合临时试跑或纯脚本模式）
- 使用 `.github/workflows/daily_radar.yml`（UTC 23:30 = 北京时间次日 07:30），结合托管 Supabase 或单次运行。

### 方案 B：VPS Docker Compose 常驻服务（v0.2–v1.0 主推生产架构）
在自有 2C4G 轻量 VPS 上通过单份 `docker-compose.yml` 编排四个服务：
1. `postgres`：`pgvector/pgvector:pg16`（挂载本地持久化数据卷 + 每日 `pg_dump` 备份任务）。
2. `api`（v0.2 先行 Telegram Bot + 调度，v0.3 整合 FastAPI）：内置 `APScheduler` 定时采集打分、Telegram Bot Long-Polling 回调监听、REST API 与 v0.4 Deep Dive 异步任务。
3. `web`（v0.3 上线）：Next.js + Tailwind + shadcn/ui 机会工作台与 v1.0 `/digest` 公开情报页。
4. `caddy`（v0.3 上线）：自动申请 HTTPS 证书、反向代理与工作台基础访问鉴权。

## 5. 月度运行成本估算

### 5.1 轻量基线（v0.1 纯采集打分，无深挖与 VPS 费用）

| 项目 | 日均消耗估算 | 月度预估费用 |
| :--- | :--- | :--- |
| 阶段 1 初筛（轻量模型） | 500 条 × ~800 tokens | \$0.5 – \$2.0 |
| Embedding 向量化 | 60 条 × ~200 tokens | < \$0.2（或免费额度内） |
| 阶段 2 深评（强推理模型） | 40 条 × ~2000 tokens | \$2.5 – \$6.0 |
| Apify / Firecrawl 采集 | 每日定点抓取 | \$5.0 – \$15.0（含免费额度） |
| **小计** | — | **\$8 – \$23 / 月** |

### 5.2 重度武装生产方案（v0.2–v1.0 VPS 常驻 + 差评矿山 + Deep Dive Agent）

| 项目 | 用量估算 | 月度预估费用 |
| :--- | :--- | :--- |
| VPS 服务器（2C4G）+ 自托管 PostgreSQL | 常驻 `postgres` / `api` / `web` / `caddy` | \$10 – \$20 |
| Apify 差评矿山（Shopify / Chrome / G2 / Upwork） | 每日按最新排序增量抓取（严格设 `maxItems` 上限） | \$20 – \$40 |
| Firecrawl 正文下钻 | 仅抓取去重后的新案例正文（每日 ≤ 15 篇） | \$5 – \$15 |
| 两段式 LLM 漏斗 + 评论/README 上下文 | 初筛 + 强模型深评 | \$5 – \$10 |
| Deep Dive 深挖 Agent（v0.4） | 每周 2–4 份深度竞品与 MVP 研报（\$0.25/份） | \$3 – \$5 |
| **合计** | 零 Supabase 托管费用 | **\$43 – \$90 / 月** |
