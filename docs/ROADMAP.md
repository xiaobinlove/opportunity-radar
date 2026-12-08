# Opportunity Radar 产品版本设计与项目规划（v0.2 → v1.0）

> **角色视角**：产品经理 & 项目负责人  
> **当前基线**：v0.1 主流程脚本已跑通（DeepSeek / Gemini / OpenAI 等 LLM 与 Embedding、Telegram 推送、Firecrawl API Key、Apify Token 均已就绪；数据库底座将在 v0.2 直接切入 VPS 自托管 PostgreSQL + `pgvector`，并补齐 Git 版本化）  
> **目标周期**：8 周（4 个迭代版本，每 2 周一个可验收里程碑）

---

## 一、产品战略定位与核心收敛

基于需求访谈，项目从 v0.1 的“泛机会采集脚本”正式收敛升级为：

> **产品定位**：聚焦 **「微工具 / 垂直小 SaaS / 浏览器与电商插件」** 赛道的自动化商业机会引擎与个人情报工作台——**对内**辅助自己更快找到高胜率产品机会并落地验证，**对外**支持一键沉淀高质量日报/周报，服务于内容 IP 与私域付费社群。

### 核心成功指标（North Star Metrics）

| 维度 | 指标定义 | v0.2 目标 | v1.0 目标 |
| :--- | :--- | :--- | :--- |
| **信噪比（核心）** | 推送卡片的人工收藏率（`⭐ 收藏 / 总推送`） | ≥ 35% | ≥ 50% |
| **漏斗健康度** | 单数据源初筛通过率（长期低于 3% 自动预警调优或下线） | 5% – 25% | 8% – 25% |
| **去重准确率** | 同批次 + 跨日重复机会卡片漏网率 | 0% | 0% |
| **决策转化率** | 每周产出可直接用于立项的深度研报（Deep Dive） | — | ≥ 2 份 / 周 |
| **情报出版** | 每周沉淀可对外发布的精选周报 / 内容素材 | — | ≥ 1 期 / 周 |
| **月度成本红线** | 采集 + LLM + 轻量 VPS 总支出 | ≤ \$50 / 月 | \$45 – \$90 / 月 |

---

## 二、当前基线与基础设施决策

### 1. v0.1 已跑通能力基线
- **AI 漏斗**：阶段 1 轻量初筛（`pipeline/triage.py`）+ 向量语义去重（`pipeline/dedup.py`）+ 阶段 2 五维评分（`pipeline/scorer.py`）+ 多种模型路由与本地兜底（`pipeline/llm_client.py`）。
- **多源采集骨架**：Tier A 免 Key（Reddit Arctic Shift / GitHub Trending）、Tier B 网页提取（Firecrawl / Jina Reader）、Tier C 托管爬虫（Apify）。`.env` 中已配置 Firecrawl API Key 与 Apify Token。
- **推送触达**：Telegram 与飞书群推送已跑通，后续以 **Telegram 作为内部交互主阵地**。

### 2. 关键架构决策：使用 VPS 自托管 PostgreSQL + `pgvector` 替代 Supabase

**结论：有 VPS 完全可以不用 Supabase，且自托管方案更契合本项目后续常驻演进。**

- **零改造复用现有 Schema**：官方镜像 `pgvector/pgvector:pg16` 可直接执行现有 `db/schema.sql`（标准 PostgreSQL DDL、`pgvector` HNSW 向量索引与 `match_similar_opportunities` 检索函数）。
- **工程优势明显**：零外部 SaaS 免费版行/流量限制与休眠唤醒问题，同机 Docker 内网毫秒级延迟，商业机会与私有研判数据 100% 自主可控。
- **代码兼容路径**：v0.2 在 `db/repository.py` 中新增 `PostgresRepository`（基于 `psycopg[binary,pool]` 通过 `DATABASE_URL` 直连），同时向下保留 `SupabaseRepository`（托管可选）与 `InMemoryRepository`（`--dry-run` 内存调试）。
- **备份策略**：VPS 上配合定时 `pg_dump` 每日自动备份并保留最近 14 天轮转归档。

---

## 三、目标系统架构演进（v0.2 → v1.0）

借助 VPS 常驻能力（Docker Compose 单机编排），系统从无状态批处理脚本演进为**闭环常驻服务**（全面复用现有 `collectors/`、`pipeline/`、`db/` 资产）：

```mermaid
flowchart TD
    subgraph Collect["1. 多源深度采集层（SaaS 与插件聚焦）"]
        A1["差评矿山 (Apify)<br/>Shopify App / Chrome / G2"]
        A2["社区痛点与评论下钻<br/>Reddit (Arctic Shift + Top 10 评论)"]
        A3["收入案例与正文下钻<br/>IndieHackers / Starter Story"]
        A4["工具趋势与外包反推<br/>GitHub (含 README) / Upwork"]
    end

    subgraph Funnel["2. AI 漏斗与双层去重引擎"]
        B1["URL 规范化硬去重"]
        B2["阶段 1 初筛 (动态黑名单)"]
        B3["同批次 + 跨日向量去重与共振加权"]
        B4["阶段 2 五维深评 (SaaS/插件权重 + 负样本反例)"]
    end

    subgraph Storage["3. 数据与向量底座 (VPS PostgreSQL 16 + pgvector)"]
        DB[("raw_signals / opportunities / pipeline_runs<br/>opportunity_reports / digest_editions")]
    end

    subgraph Backend["4. FastAPI 常驻后端 (Docker)"]
        S1["APScheduler 定时调度"]
        S2["Telegram Bot 交互回调<br/>收藏 / 毙掉 / 拉黑 / 深挖"]
        S3["Deep Dive 深挖 Agent<br/>联网竞品矩阵 + 7 天 MVP 落地包"]
        S4["情报出版引擎<br/>周报聚类 + 多渠道排版"]
        S5["REST API"]
    end

    subgraph Frontend["5. 触达与交互层"]
        TG["Telegram 内部雷达 & 未来私域频道"]
        WEB["Next.js 工作台<br/>看板 / 研报中心 / 源健康监控 / 内容出版"]
    end

    Collect --> B1 --> B2 --> B3 --> B4 --> DB
    DB <--> Backend
    S2 <--> TG
    S5 <--> WEB
    S3 --> TG
    S4 --> TG
    S4 --> WEB
```

### 技术栈选型定案
- **数据库**：`pgvector/pgvector:pg16`（VPS Docker 容器，挂载持久化卷 + 每日 `pg_dump` 备份）。
- **后端服务**：Python 3.11+ / **FastAPI** + `APScheduler` + `python-telegram-bot` + `psycopg`。
- **Web 工作台**：**Next.js (App Router) + TypeScript + Tailwind CSS + shadcn/ui**（现代质感，支持后续直接扩展 `/digest` 对外情报页）。
- **部署运维**：单机 **Docker Compose**（`postgres` + `api` + `web` + `caddy` 自动 HTTPS 与基础鉴权）。

---

## 四、业务核心重构：面向「微工具 / 小 SaaS / 插件」校准

v0.1 体感“信号太泛、不够真”的根因是**选源过宽**（混杂外包接单、虚拟模板、泛趋势）和**抓取过浅**（缺评论区和正文）。v0.2 起实施业务收敛：

### 1. 数据源优先级重构矩阵

| 优先级 | 数据源 | 采集方式与深度升级 | 挖掘目标 | 上线版本 |
| :--- | :--- | :--- | :--- | :--- |
| **P0 金矿** | **Shopify App Store 差评** | Apify Actor（按最新排序增量抓 1–3 星评价） | 付费电商商家吐槽“太贵/臃肿/缺小功能”的插件平替机会 | v0.2 |
| **P0 金矿** | **Chrome Web Store 差评** | Apify / 抓取高频效率/跨境/AI 插件 1–3 星评价 | 长期失修、突然涨价、体验极差的轻量浏览器微工具切入点 | v0.2 |
| **P0 金矿** | **Reddit 精准板块 + 评论下钻** | 聚焦 `r/shopify`, `r/SaaS`, `r/smallbusiness`, `r/ChromeExtensions`, `r/excel`, `r/ecommerce`, `r/automation`；补拉 **Top 10 高赞评论** | 评论区常直接暴露真实竞品名称、月费吐槽与“求平替”需求 | v0.2 |
| **P0 金矿** | **IndieHackers / Starter Story** | Firecrawl 列表发现 + **二级下钻抓取正文**（单次限流 10 篇） | 提取真实 MRR、切入场景、技术形态与冷启动渠道 | v0.2 |
| **P1 增强** | **GitHub Trending** | 网页直抓 + **补拉 README 摘要**（前 2000 字符） | 不再靠一句话简介盲评，筛选可封装为 Web 微工具的高热项目 | v0.2 |
| **P1 增强** | **G2 / Capterra B2B 差评** | Apify Actor（聚焦 `What do you dislike` 字段） | 传统垂直软件（财税/CRM/房产/客服）的轻量化外挂机会 | v0.3 |
| **P1 增强** | **Upwork 反向产品化挖掘** | Apify Actor（筛选预算 ≥ \$300 的插件/脚本/API 集成类高频需求） | **不是为了接廉价外包**，而是识别“反复有人花钱定制的共性需求”，封装成标准微工具 | v0.3 |
| **P2 对照** | **小红书 / 国内垂直工具求助** | Apify / 聚合接口（关键词：求插件、太贵了、平替、自动化） | 跨市场信息差对照 + 为中文内容 IP 直接提供高共鸣选题 | v0.4 |

### 2. 五维评分模型重塑（Micro-SaaS & Plugin 专用）

将原通用权重校准为产品化复利导向（总分仍为 100 分，保留 Pydantic 强制重算防幻觉）：

1. **付费刚需强度（0–30 分）**：原文是否存在真实竞品定价吐槽、插件月费不满、明确付费预算或高频刚性工作流痛点。
2. **MVP 产品化切入可行性（0–25 分）**：单人 + AI 能否在 1–2 周做出最小可用微工具或插件（浏览器 / Shopify / 轻量 Web App），无需重运维与强牌照。
3. **竞品缝隙与差异化（0–20 分）**：现有龙头是否明显存在“定价虚高、功能臃肿、停止维护、差评集中”或细分生态空白。
4. **分发与获客清晰度（0–15 分）**：是否存在现成应用商店搜索意图（Chrome / Shopify App Store）、精准社区入口或低成本长尾 SEO 词。
5. **留存与复利潜力（0–10 分）**：是否具备高频复购/订阅制潜力（自动压低“一次性人工接单/纯资料包”得分）。

> [!IMPORTANT]
> **自我进化闭环（负样本自动注入）**：系统自动抽取近 30 天内用户标记为 `dismissed`（毙掉）但当初系统打了 `≥ 75` 分的最近 5 条机会摘要，动态拼入阶段 2 System Prompt 的 `# 历史高分误判反例` 区块，持续压制模型“盲目乐观”。

---

## 五、四阶段版本路线图与排期计划（8 周）

```mermaid
flowchart LR
    V02["v0.2 (Week 1-2)<br/>VPS Postgres 基座 & 信噪比跃升<br/>+ Telegram 交互闭环"]
    V03["v0.3 (Week 3-4)<br/>FastAPI + Next.js 工作台<br/>+ Docker 常驻部署"]
    V04["v0.4 (Week 5-6)<br/>Deep Dive 一键深挖 Agent<br/>+ 7 天落地执行包"]
    V10["v1.0 (Week 7-8)<br/>趋势周报聚类 + 情报出版器<br/>+ 对外展示页"]

    V02 -->|"门禁: 收藏率 >= 35% 且零同批重复"| V03
    V03 -->|"门禁: 常驻稳定运行 7 天"| V04
    V04 -->|"门禁: 研报竞品真实可落地"| V10
```

---

### 阶段一：v0.2「基座夯实 & 信噪比跃升版」（已完成 · Week 1–2）

> **核心目标**：用 VPS 自托管 PostgreSQL + `pgvector` 打通持久化底座，把信号质量彻底拉起来，并用 Telegram Inline 按钮最快跑通反馈闭环。

#### Milestone 0：VPS 数据底座与隐蔽 Bug 修复（Day 1–3）
- **工程化收口**：初始化 Git 仓库、完善 `.gitignore` 与版本标签规范。
- **VPS PostgreSQL + `pgvector` 落地**：
  - 编写 `docker-compose.yml`（`pgvector/pgvector:pg16`），自动执行 `db/schema.sql` 与 v0.2 增量迁移；
  - 在 `db/repository.py` 新增 `PostgresRepository`（基于 `psycopg[binary,pool]` 直连 `DATABASE_URL`），向下保留 `SupabaseRepository` 与 `InMemoryRepository` 兼容；
  - 配置每日 `pg_dump` 自动备份脚本。
- **增量台账表 `pipeline_runs`**：记录每次运行的各源抓取量、新增量、初筛通过率、归并量、深评量、Token/采集估算成本与错误摘要。
- **修复同批次去重漏洞**：在 `pipeline/dedup.py` 中增加**批次内内存向量比对**——同一次运行中进入待深评的候选彼此先计算余弦相似度，高于阈值直接合并为一条多证据候选，彻底杜绝同日推送两条高度相似卡片。
- **SaaS/插件 Prompt 升级**：落地新 5 维权重 + 动态注入 `dismissed` 高分负样本反例。

#### Milestone 1：高价值数据源深度升级（Day 4–8）
- **Reddit 评论区下钻**：扩展 `collectors/reddit_collector.py`，对关键词命中的主贴补拉 Arctic Shift 评论接口（取前 10 条有效评论拼接进上下文），板块升级为高浓度 SaaS/插件社区。
- **网页正文二级下钻**：升级 `collectors/web_collector.py`，实现“列表页提取链接 → URL 硬去重过滤新链接 → Firecrawl 抓取新文章正文”（按单次配额上限控制成本）。
- **GitHub README 摘要补充**：为 `GitHubTrendingCollector` 增加轻量拉取仓库 `README.md` 前 2000 字符逻辑，不再仅靠一句话 Description 盲评。
- **差评矿山接入（Apify）**：在 `collectors/apify_collector.py` 中适配 **Shopify App Store 差评** 与 **Chrome Web Store 差评**，配置单次 `maxItems` 与按最新增量抓取得分硬上限。

#### Milestone 2：Telegram 交互式反馈闭环（Day 9–12）
- **推送形态改造**：从单条 4000 字符易截断的长消息，改为 **1 条漏斗总览 + 3–5 条独立机会卡片**。
- **Inline Keyboard 交互按钮**：每条机会卡片底部附带交互按钮：
  - `⭐ 收藏` → `user_feedback = 'starred'`，卡片同步更新已收藏标记；
  - `👎 毙掉` → `user_feedback = 'dismissed'`，自动纳入后续 Prompt 负样本反例池；
  - `🚫 拉黑此类` → Bot 引导输入或提取关键词写入 `blacklist_rules`；
  - `🔍 标记深挖` → 置为 `workflow_stage = 'researching'`（v0.4 接入后直接触发深挖 Agent）。
- **轻量 Bot 常驻服务**：支持 Long-Polling 模式，在 VPS 或本地零域名即可直接运行。

**v0.2 验收门禁**：
1. VPS PostgreSQL 连续 7 天稳定记录运行台账与历史机会（每日自动备份生效）；
2. 至少跑通 5 个核心源（Reddit 含评论、GitHub 含 README、IndieHackers 正文、Shopify 差评、Chrome 差评）；
3. 连续 5 天观察，每日 Top 5 卡片人工收藏率 ≥ 35%，无同日重复卡片，Telegram 按钮反馈 100% 落库生效。

---

### 阶段二：v0.3「Web 工作台 & 常驻部署版」（已完成 · Week 3–4）

> **核心目标**：摆脱“在聊天记录里翻历史机会”的痛苦，在 VPS 上建成可长期沉淀资产的个人商业机会指挥中心。

#### 核心交付模块
1. **FastAPI 统一后端（`api/`）**：
   - 将现有 `main.py` 管道服务化，整合 `APScheduler` 定时触发与 Telegram Bot 回调；
   - 提供标准 REST API：机会分页检索（按分数/分类/平台/状态/共振/全文与语义搜索）、状态流转（`inbox → researching → validating → launched / archived`）、个人笔记保存、黑名单与负样本管理、数据源启停与手动触发、运行日志与成本统计。
2. **Next.js 机会工作台（`web/`）**：
   - **雷达总览（Dashboard）**：今日新增高分、跨平台共振预警、近 7 日漏斗通过率、本月预计账单进度条；
   - **机会探索器（Opportunities Explorer）**：卡片/表格双视图切换、快捷状态流转、语义检索历史机会；
   - **机会详情页**：5 维能力雷达图、全部溯源链接时间线（直观看到跨平台共振轨迹）、Markdown 个人研判笔记、关联原始信号查看；
   - **源健康与调优台（Sources & Calibration）**：可视化查看每个源的 7 日抓取量、初筛通过率、高分产出率（一眼淘汰“废源”），动态管理黑名单与高分负样本池。
3. **数据源补强**：正式接入 **G2 B2B 差评** 与 **Upwork 反向产品化挖掘**。
4. **VPS Docker Compose 全栈上线**：
   - 编排 `postgres` + `api` + `web` + `caddy`（自动 HTTPS + 访问鉴权），配好环境变量与一键更新脚本。

**v0.3 验收门禁**：
- 通过自有域名或 VPS IP 访问 Web 工作台，手机端在 Telegram 点收藏后 3 秒内可在 Web 端看到同步状态；VPS 无人值守稳定运行 7 天无崩溃。

---

### 阶段三：v0.4「Deep Dive 一键深挖 Agent & 落地执行包」（已完成 · Week 5–6）

> **核心目标**：打通“看到好机会 → 知道能不能干、具体怎么干”的最后一公里。

#### Deep Dive Agent 4 阶段工作流
在 Telegram 卡片或 Web 详情页点击 **「🔍 一键深挖」**，后台异步启动多步研判 Agent（单份研报成本控制在 `\$0.15–\$0.35`，耗时约 60–90 秒）：

1. **真实竞品矩阵检索（强制联网，严禁编造）**：自动生成检索词搜索现有竞品与插件商店页面，抓取 3–5 个代表竞品的定价页/功能页/差评摘要，输出带真实引用链接的对比表。
2. **差异化切入与商业测算**：给出“砍掉什么、只做什么、定价锚点设多少（月订阅/一次性/分层）”、粗估客单价与盈亏平衡点。
3. **7 天 MVP 技术蓝图**：明确最优载体（如 Chrome MV3 插件 / Shopify App / Next.js 微工具）、核心页面与接口清单、7 天拆解里程碑。
4. **冷启动验证资产包**：直接输出可直接复制使用的：
   - Landing Page 首屏标题、痛点钩子与 CTA 文案（中英双语）；
   - 3 篇面向 Reddit / IndieHackers / X 的无硬广调研/冷启动引流贴草稿；
   - 10 个高意图应用商店或 Google 长尾 SEO 关键词。

完成后持久化至 `opportunity_reports` 表，在 Web 端以结构化研报页面渲染，同时向 Telegram 推送精简版结论 + Web 研报直达链接。

---

### 阶段四：v1.0「半产品化情报出版 & 私域变现版」（已完成 · Week 7–8）

> **核心目标**：在自用体系跑顺的基础上，把沉淀出的高质量洞察转化为“可对外交付的情报产品 / 内容 IP 资产”。

#### 核心交付模块（已实现）
1. **周度趋势聚类与出版引擎（`backend/agents/publisher.py`、`004_v10_digest_editions.sql`）**：
   - 自动检索近 N 天或手选高潜商机，基于 `pgvector` Embedding 执行余弦聚类，提炼 Top 3 商业趋势并持久化到 `digest_editions`（默认 `is_public = false`，绝不自动群发）。
2. **多渠道内容出版工作台（Content Studio · `/studio`）**：
   - 支持手动挑选或一键选中星标商机，生成并编辑 4 个渠道草稿：
     - **Telegram 公开/付费频道（HTML）**：独立使用 `TELEGRAM_CHANNEL_ID`（与内部 `TELEGRAM_CHAT_ID` 隔离），需人工弹窗确认后发布；
     - **小红书图文 / 公众号深文 / 知识星球 Newsletter**：支持在线修订、保存、一键复制与开启公开开关。
3. **对外只读情报展示墙（Public Digest Showcase · `/digest`）**：
   - 独立公开路由（免鉴权接口 `GET /api/public/digest`），采用字段白名单脱敏展示 `is_public = true` 的精选周报与高潜商机卡片，严格隐藏 `user_notes`、`embedding`、`evidence_urls` 与 `telegram_message_id`。

---

### 阶段五：v1.1「运维加固、免费源扩容与成本护栏版」（已完成 · 上线后调优）

1. **Web 管理台内置密码鉴权**：通过 `.env` 配置 `ADMIN_PASSWORD`，基于 Next.js Edge Middleware 与 HMAC-SHA256 `HttpOnly` Cookie 保护全部内部管理面，公开墙 `/digest` 保持免密访问。
2. **免费社区源扩容 & Apify 轮换省钱**：接入官方免费 `HackerNewsCollector`（`Ask HN` / `Show HN`）与 `ProductHuntCollector`（Atom Feed），扩充 Shopify 12 款 / Chrome 9 款差评标的池并启用日轮换 + `48h` 冷却周期。
3. **真实成本记账与每日预算熔断**：统计 LLM Token 与采集调用花销写入 `pipeline_runs.estimated_cost_usd`，超出 `DAILY_BUDGET_USD` 自动熔断告警。
4. **数据源参数在线编辑 & 周报定时提醒**：`/sources` 支持直接编辑 JSON 运行参数且不覆盖重启同步；每周日定时生成周报草稿并向私域 Bot 提醒审稿。

### 阶段六：v1.2「带理由反馈、向量动态 Few-Shot 校准与偏好画像自进化版」（已完成）

1. **Web + Telegram 低摩擦带理由反馈**：支持一键点选快捷原因标签（`feedback_tags`）及一句话补充，精准记录收藏/毙掉动机。
2. **向量动态正反例 Few-Shot 校准**：基于 `pgvector` 实时匹配最相似的 Top 2 历史收藏与 Top 2 历史毙掉样本动态注入打分 Prompt。
3. **全局选品偏好画像与源质量反哺**：`PreferenceLearner` 自动或手动提炼个人选品偏好画像注入初筛 + 打分；`/sources` 展示各源真实收藏率与高分误报率。

### 阶段七：v1.3「Gemini 4 升级、调度在线配置与多模型引擎切换版」（已完成）

1. **Gemini 4 主力升级与精确思考计费**：默认使用 `gemini-4-hydrogen`（LOW）+ `gemini-4-neon`（MEDIUM），计费累加 `thoughts_token_count`。
2. **定时自动触发可视化配置**：支持开关后台定时采集与每周周报草稿，支持周期模板 / 自定义 Cron 与时区配置，热更新 `APScheduler` 并落库 `app_settings`。
3. **ChatGPT 中转站与多引擎热切换**：兼容 OpenAI `Responses API`（含自定义代理头），支持在 `/sources` 通过下拉框切换模型、拉取 `/v1/models` 实时列表与一键连通测试。

### 阶段八：v1.4「运行可观测、结果诊断与误杀捞回闭环版」（已完成）

1. **实时进度追踪与自动刷新**：后台运行期间每 2.5s 同步采集/初筛/去重/评分阶段进度与实时计数，结束自动刷新并弹出结果诊断卡。
2. **结构化结论诊断与预期提醒**：自动计算 `outcome`（新发现 / 归并 / 全部初筛淘汰 + Top 3 淘汰理由 / 无新增 / 熔断 / 失败），并在短间隔重复触发前发出预期提醒。
3. **信号下钻与误杀捞回闭环**：`raw_signals` 关联 `run_id` 与 `rescued_at`，台账可展开查看分源表现与淘汰明细，支持一键捞回并反哺阶段 1 初筛 Prompt。

### 阶段九：v1.5「创始人画像双轴评分与免费高信噪比增源版」（已完成）

1. **创始人显式画像与 2×2 双轴决策象限（`008_v15_personal_fit_and_source_roles.sql`）**：在 `/sources` 配置技能栈、已有渠道、每周时间预算、目标 MRR 与硬排斥项，初筛提前拦截硬排斥方向，深评同时输出机会质量（`total_score`）与个人适配度（`personal_fit_score`）四象限（🎯 双高必做 / 📈 市场好·适配弱 / 🧩 贴合我·偏小众 / ⏸️ 双低观望）。
2. **3 个零成本需求侧新采集器 & 垂直买家 Reddit**：新增 `StackExchangeCollector`（`softwarerecs`/`webapps`/`superuser`）、`WordPressSupportCollector`（官方支持论坛与评价 RSS）、`DiscourseCollector`（n8n/Obsidian/Make 等高投票功能请求）及垂直行业买家板块 `reddit_vertical_buyers`。
3. **数据源角色分层（`demand` / `supply` / `validation`）**：将 `producthunt_daily_launches` 划入 `supply` 供给侧参考流，入库展示于 `/sources` 但不进入 AI 需求漏斗消耗评分预算。

### 阶段十：v1.6「需求主题化聚类与 Watchlist 订阅版」（已完成）

1. **机会单位升级为需求主题（`009_v16_problem_themes.sql`、`backend/pipeline/themes.py`）**：跨平台跨时间将语义相似的机会聚合成 `problem_themes`，维护质心向量 `centroid_embedding` 并建立 `opportunities.theme_id` 关联。
2. **客观证据分与加速/首现/Watchlist 推送**：确定性计算 4 维客观证据分（证据总量 / 来源多样性 / 近 7 日增速 / 付费证据密度），自动识别 `emerging → accelerating` 跃迁并向 Telegram / 飞书推送趋势提醒。
3. **主题雷达 & Watchlist 工作台（`/themes`、`/themes/[id]`）**：支持查看跨平台统一证据时间线、一键订阅 Watchlist、编辑主题备注及一键从存量机会聚类归集。

### 阶段十一：v1.7「评分可信度增强版」（已完成）

1. **打分前外部事实检索（Pre-score Enrichment，`backend/pipeline/enricher.py`）**：在阶段 2 打分前对前 12 条候选并发检索 Google Autocomplete 搜索意图、GitHub 开源替代与 DuckDuckGo 市场竞品列表，连同结构化互动元数据（`rating` / `stars` / `views` / `votes`）一并注入 Scorer Prompt 并持久化至 `opportunities.enrichment_json`。
2. **推送前 Pairwise 相对排序与防过滤气泡探索位（`backend/pipeline/reranker.py`）**：对每日待推送候选池做横向相对排序并记录 `rerank_reason`；当 Top N 全部高适配同质时，自动在第 N 位保留 1 条高质量跨界/低适配 `is_exploration` 探索机会。

### 阶段十二：v1.8「自进化闭环与北极星度量版」（已完成）

1. **行动漏斗真标签与加权学习（`010_v17_v18_enrichment_audit_evolution.sql`、`backend/agents/learner.py`）**：支持记录 `validation_outcome`（已发落地页 2x / 访谈正向 3x / 付费意向 4x / 已获首单 5x），`PreferenceLearner` 按验证深度加权正样本。
2. **数据源采集健康监控、ROI 与 Thompson Sampling Bandit（`backend/pipeline/evolution.py`）**：自动识别连续空抓或高报错异常源（`healthy` / `warning` / `broken`），统计 `stars_per_dollar` 与 Beta 分布置信均值，给出 `boost` / `keep` / `trim` 预算分配建议。
3. **扩源 Agent 提案箱 & 盲审漏报率闭环（`backend/agents/expander.py`）**：`SourceExpanderAgent` 从高价值收藏与加速主题外加 WordPress 官方低分高装机插件动态扫描生成扩源提案（支持一键采纳并合并写入源配置）；支持随机抽检淘汰信号估算 `false_negative_rate`（误杀自动捞回），并在首页展示北极星质量指标条。

---

## 六、数据库增量模型规划（兼容现有 `db/schema.sql`）

现有 `db/schema.sql` 基于标准 PostgreSQL + `pgvector`，后续仅做**非破坏性增量迁移**：

| 表名 / 变更 | 阶段 | 核心字段与用途 |
| :--- | :--- | :--- |
| `pipeline_runs`（新增） | v0.2 | `id`, `started_at`, `finished_at`, `status`, `source_stats_json`（分源抓取/新增/通过率）, `funnel_stats_json`, `estimated_cost_usd`, `error_summary` |
| `opportunities`（增量字段） | v0.2 / v0.3 / v1.2 | 新增 `workflow_stage`、`deep_dive_status`、`is_public`（默认 `false`）、`telegram_message_id`、`feedback_tags`（`text[]`） |
| `opportunity_reports`（新增） | v0.4 | `id`, `opportunity_id`, `version`, `competitors_json`, `positioning_md`, `mvp_blueprint_md`, `gtm_assets_json`, `citations_json`, `estimated_cost_usd`, `created_at` |
| `digest_editions`（新增） | v1.0 | `id`, `edition_key`, `title`, `subtitle`, `period_days`, `opportunity_ids`, `clusters_json`, `drafts_json`, `is_public`, `published_telegram_at`, `telegram_message_id`, `estimated_cost_usd`, `created_at`, `updated_at` |
| `preference_profiles`（新增） | v1.2 | `id`, `profile_key`, `summary_md`, `preferred_patterns`, `rejected_patterns`, `suggested_blacklist`, `sample_counts`, `updated_at` |
| `app_settings`（新增） | v1.3 / v1.5 | `setting_key`（`scheduler` / `llm` / `founder_profile`）, `value_json`, `updated_at`，持久化在线调度、大模型切换与创始人显式画像 |
| `raw_signals`（增量字段） | v1.4–v1.8 | 新增 `run_id`、`rescued_at`、`source_role`（`demand`/`supply`/`validation`）、`audit_verdict` 与 `audited_at` |
| `opportunities`（v1.5–v1.8 增量） | v1.5–v1.8 | 新增 `personal_fit_*`、`quadrant`、`theme_id`、`enrichment_json`、`validation_outcome`、`rerank_reason`、`is_exploration` |
| `problem_themes`（新增） | v1.6 | `id`, `title`, `status`, `is_watched`, `evidence_count`, `source_platforms`, `paid_evidence_count`, `recent_7d_count`, `evidence_score`, `theme_score`, `centroid_embedding` |
| `source_proposals`（新增） | v1.8 | `id`, `target_source_name`, `proposal_type`, `proposed_value`, `rationale`, `status`, `created_at`, `resolved_at` |

---

## 七、风险管控与成本护栏

| 风险点 | 潜在后果 | 工程与产品护栏 |
| :--- | :--- | :--- |
| **Apify 差评抓取账单失控** | 单个热门插件有上万条评论，未设上限会瞬间烧光月预算 | 每个 Apify 源强制设置 `maxItems` 硬上限 + 仅抓“按最新排序的前 30–50 条” + `pipeline_runs` 追踪单日消耗，超日预算自动熔断告警 |
| **Deep Dive Agent 编造竞品数据** | 研报出现虚假竞品名或过时价格，误导立项或损害内容 IP 口碑 | 强制先经搜索工具 + 网页正文抓取拿到真实页面，Prompt 要求每条竞品事实必须附带真实 URL，否则标明“待验证” |
| **功能膨胀导致半途而废** | 还没把信噪比调准就花 2 周写炫酷前端，最终看板里全是垃圾数据 | 严格执行 **v0.2 → v0.3 门禁**：v0.2 的数据信噪比（收藏率 ≥ 35%）未达标前，不提前开启 v0.3 前端开发 |
| **对外发布泄露私有底牌** | 自己正打算做的绝佳机会不小心同步到公开页 | `is_public` 严格默认 `false`，所有对外出版内容必须经人工勾选 + 预览确认，**永不自动对外群发** |
| **VPS 自托管数据库数据丢失** | 误操作或磁盘故障导致历史机会库与向量丢失 | 数据卷持久化 + 每日自动 `pg_dump` 压缩备份与 14 天轮转（可选同步至对象存储） |
