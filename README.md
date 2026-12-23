# Opportunity Radar（深度采集与自进化版机会雷达）

一个面向个人或小团队的自动化**商业机会发现、需求主题聚类与自进化决策工作台**。当前已完成 **v1.8 全栈演进**，聚焦 **「微工具 / 垂直小 SaaS / 浏览器与电商插件」** 赛道，覆盖多源深度采集、创始人画像双轴评分、需求主题聚类与 Watchlist、打分前外部事实验证、Deep Dive 联网深挖及半产品化情报出版。

系统核心不是做“资讯聚合器”，而是通过**多源深度采集 → 轻量模型去噪 → 同批次 + 跨日向量语义去重与共振加权 → 强模型 5 维商业化打分（带历史负样本自校准）**，每天自动把真正具备付费信号和产品化切入路径的 Top 3–5 条机会推送到 Telegram / 飞书。

## 文档导航

- [产品版本设计与项目规划（v0.2 → v1.0）](docs/ROADMAP.md)：战略定位、VPS 自托管演进架构、数据源重构与 8 周里程碑排期
- [VPS 部署与运维指南（v1.1）](docs/DEPLOYMENT.md)：内置密码登录配置、宿主机 Caddy 泛域名接入、数据源轮换/在线调优与日常升级命令
- [外部 Agent MCP 接入指南](docs/MCP.md)：Streamable HTTP `/mcp` 端点、Fail-Closed `MCP_API_TOKEN` 鉴权，以及 Gemini / Muse / Codex / Claude 四端配置示例
- [技术架构与工程设计](docs/ARCHITECTURE.md)：系统分层架构、采集策略、三层去重、VPS 常驻部署与成本控制
- [两段式 LLM 提示词规范](docs/PROMPTS.md)：阶段 1 初筛、阶段 2 五维评分（含 v0.2 SaaS/插件专属校准与负样本反例注入）
- [高信噪比信息源清单](docs/DATA_SOURCES.md)：聚焦 SaaS/插件的 P0/P1/P2 数据源矩阵、深度下钻与避坑原则
- [数据库建表与向量检索脚本](backend/db/schema.sql)：PostgreSQL + `pgvector` 完整 Schema（及 [迁移脚本目录](backend/db/migrations/)）
- [数据源配置文件](backend/config/sources.yaml)：核心数据源与扩展源配置

## 当前项目目录结构（Monorepo）

```text
opportunity-radar/
├── backend/                     # Python 后端、采集管道与测试（完全自包含）
│   ├── agents/                  # Deep Dive 深挖 (v0.4) / 出版引擎 (v1.0) / 偏好学习 (v1.2) / 扩源 Agent (v1.8)
│   ├── api/                     # FastAPI REST 服务、鉴权与 APScheduler 调度器 (v0.3–v1.8)
│   ├── bot/
│   │   └── telegram_bot.py      # Telegram Long-Polling 交互 Bot（按钮回调与动态黑名单）
│   ├── collectors/              # 分级采集层（Tier A Reddit/SE/WP/Discourse/HN/GitHub · Tier B Firecrawl · Tier C Apify）
│   ├── config/                  # settings.py / founder_profile.py / sources.yaml
│   ├── db/
│   │   ├── migrations/          # 有序幂等 SQL 迁移（001–010：覆盖全套演进表结构）
│   │   ├── schema.sql           # PostgreSQL + pgvector 初始建表脚本
│   │   └── repository.py        # PostgresRepository / SupabaseRepository / InMemoryRepository
│   ├── pipeline/
│   │   ├── llm_client.py        # 多模型路由（Gemini 4 / ChatGPT 中转站 / DeepSeek）与独立向量路由
│   │   ├── triage.py            # 阶段 1：SaaS/插件聚焦初筛（硬排斥 + 误杀捞回正样本）
│   │   ├── dedup.py             # 跨日 + 同批次向量语义去重
│   │   ├── enricher.py          # 打分前外部事实验证（Google Autocomplete / GitHub / 竞品）(v1.7)
│   │   ├── scorer.py            # 阶段 2：双轴评分（机会质量 + 个人适配）与 2×2 象限 (v1.5/v1.7)
│   │   ├── themes.py            # 需求主题聚类、客观证据分与 Watchlist 提醒 (v1.6)
│   │   ├── reranker.py          # 推送前 Pairwise 相对重排与探索位保留 (v1.7)
│   │   ├── evolution.py         # 源健康监控、Bandit ROI 与北极星指标 (v1.8)
│   │   └── notifier.py          # Telegram / 飞书每日卡片与趋势提醒渲染
│   ├── tests/                   # 离线单测与全栈 API 集成测试
│   ├── Dockerfile
│   ├── main.py                  # CLI 管道编排入口
│   ├── pyproject.toml
│   └── requirements.txt
├── web/                         # Next.js 15 + Tailwind 机会工作台 (v0.3–v1.8)
│   ├── src/
│   │   ├── app/                 # 总览 / 探索器 / 需求主题 (/themes) / 详情页 / 出版工坊 (/studio) / 公开墙 (/digest) / 调优台 (/sources)
│   │   ├── components/          # AppShell / 雷达图 / 运行进度与诊断 / 调度与 LLM 引擎在线配置
│   │   └── lib/                 # TypeScript 类型与 API 客户端
│   ├── Dockerfile
│   └── package.json
├── infra/
│   ├── caddy/Caddyfile          # Caddy 反向代理与自动 HTTPS 配置
│   └── scripts/
│       └── backup_db.sh         # VPS PostgreSQL 每日 pg_dump 压缩备份与 14 天轮转
├── docs/                        # 项目规划与架构文档
├── docker-compose.yml           # VPS 容器编排（postgres + api + bot + web + caddy）
├── .env.example                 # 环境变量模板
├── .gitignore
├── README.md
└── .github/workflows/
    └── daily_radar.yml          # GitHub Actions 定时运行模板
```

## 环境准备与数据库选项

### 1. 数据库底座（三选一）
- **方案 A：VPS 自托管 PostgreSQL 16 + `pgvector`（推荐，v0.2 已支持）**
  - 在本地或 VPS 根目录直接启动数据库容器（首次启动会自动按顺序执行 `backend/db/migrations/*.sql`）：
    ```bash
    docker compose up -d postgres
    ```
  - 在 `.env` 中配置 `POSTGRES_USER`、`POSTGRES_PASSWORD`、`POSTGRES_DB` 与 `DATABASE_URL`（示例见 `.env.example`），程序将自动启用 `PostgresRepository`。
  - 定期备份可执行 `./infra/scripts/backup_db.sh`。
- **方案 B：Supabase（云托管可选）**
  - 在 SQL Editor 中依次执行 `backend/db/migrations/001_init.sql` 与 `002_v02_runs_and_workflow.sql`，配置 `SUPABASE_URL` 与 `SUPABASE_SERVICE_ROLE_KEY`。
- **方案 C：本地内存模式（试运行 / 单测）**
  - 未配置 `DATABASE_URL` / Supabase 或运行 `--dry-run` 时，自动切换为 `InMemoryRepository`。

### 2. 模型、采集与推送配置
- **大模型与向量**：支持 DeepSeek / Gemini / OpenAI 及兼容代理（见 `.env.example`）。
- **采集工具**：
  - Tier A（Reddit / GitHub）：免 Key（Arctic Shift 接口 + 网页直抓）。
  - Tier B（IndieHackers 等网页）：Firecrawl API Key（未配置时自动降级 Jina Reader）。
  - Tier C（Shopify App Store / Chrome Web Store / Upwork / G2 等）：Apify API Token。
- **推送渠道**：Telegram Bot Token + Chat ID（内部交互主阵地）或飞书群自定义机器人 Webhook。

## 本地运行与测试

```bash
# 安装后端依赖（使用 uv 管理虚拟环境）
uv pip install --python .venv/bin/python -r backend/requirements.txt

# 运行离线单元测试（需在 backend/ 目录执行）
cd backend && ../.venv/bin/pytest -v

# 本地试运行（内存仓库 + 控制台打印日报，不写库也不发外部推送）
cd backend && ../.venv/bin/python main.py --dry-run

# 仅跑指定数据源
cd backend && ../.venv/bin/python main.py --dry-run --sources reddit_pain_points,github_trending_ai_tools

# 仅采集 / 跳过采集仅处理 pending 信号 / 不发送推送
cd backend && ../.venv/bin/python main.py --only-collect
cd backend && ../.venv/bin/python main.py --skip-collect
cd backend && ../.venv/bin/python main.py --no-push

# 启动 Telegram 交互 Bot（Long-Polling 常驻，支持按钮回调与 /ban /blacklist 指令）
cd backend && ../.venv/bin/python -m bot.telegram_bot

# 启动 FastAPI 后端与 APScheduler 定时调度（默认监听 http://0.0.0.0:8000）
cd backend && ../.venv/bin/uvicorn api.app:app --host 0.0.0.0 --port 8000 --reload

# 启动 Next.js Web 工作台（默认监听 http://127.0.0.1:3000，内置 /api/backend 代理）
cd web && npm run dev

# 在 VPS 使用 Docker Compose 一键常驻启动全栈（数据库 + API + Bot + Web）
docker compose --profile app up -d --build

# 绑定域名上线生产反向代理与自动 HTTPS（需在 .env 配置 SITE_ADDRESS）
docker compose --profile app --profile prod up -d --build
```

## 版本演进里程碑

- **v0.1（已完成）**：跑通分级采集、URL 硬去重、两段式 AI 漏斗、向量语义去重与 Telegram/飞书推送主流程。
- **v0.2（已完成）**：
  - **Milestone 0**：Monorepo 目录重组、VPS PostgreSQL + `pgvector` 底座、`pipeline_runs` 台账、同批去重修复与 SaaS/插件专属 Prompt + 负样本自动注入；
  - **Milestone 1**：Reddit Top 10 评论区下钻、GitHub README 摘要、WebCollector 去重后正文二级下钻、Apify 差评矿山（Shopify / Chrome）适配与硬上限护栏、分源初筛通过率统计；
  - **Milestone 2**：Telegram 漏斗总览 + 独立交互卡片推送、Inline Keyboard 回调（`⭐ 收藏 / 👎 毙掉 / 🔍 标记深挖 / 🚫 拉黑此类`）与 Long-Polling 常驻 Bot。
- **v0.3（已完成）**：
  - **Milestone 1**：FastAPI 统一后端、APScheduler 定时调度、Token 鉴权与全量 API 自动化测试；
  - **Milestone 2**：Next.js 15 机会工作台（雷达总览、多维过滤与语义检索探索器、五维 SVG 雷达图详情页、源健康与黑名单/负样本调优台）+ Caddy 反向代理与全栈 Docker Compose 编排。
- **v0.4（已完成）**：
  - **Deep Dive 联网深挖 Agent（`backend/agents/`）**：强制联网竞品扫描（Firecrawl Search + DDG/Jina 降级）→ 差异化定位与 7 天 MVP 蓝图 → 中英双语冷启动文案与 SEO 词包 → 研报版本化落库（`opportunity_reports`）+ Telegram 摘要直达推送 + Web 详情页一键复制执行包。
- **v1.0（已完成）**：
  - **周度向量聚类 & 多渠道情报出版工坊（`/studio`、`backend/agents/publisher.py`）**：基于 `embedding` 余弦相似度的 Top 3 趋势聚类、`004_v10_digest_editions.sql` 期刊落库，以及 Telegram 频道（`TELEGRAM_CHANNEL_ID` 严格与私域 `TELEGRAM_CHAT_ID` 隔离，需人工确认发布）/ 小红书 / 公众号 / 知识星球 4 渠道草稿编辑与复制；
  - **公开商业情报展示墙（`/digest`、`GET /api/public/digest`）**：免鉴权只读页面，`is_public` 默认 `false` 且接口采用严格白名单脱敏（剥离 `user_notes` / `embedding` / `evidence_urls` / `telegram_message_id`）。
- **v1.1（已完成）**：
  - **管理台内置密码保护（`ADMIN_PASSWORD`）**：基于 Next.js Edge Middleware + HMAC-SHA256 `HttpOnly` Cookie 拦截全部管理页（`/login` 登录），始终放行 `/digest` 公开页与 `/api/public/*`；
  - **免费高信噪比数据源扩容 & Apify 智能省钱**：新增 `HackerNewsCollector`（`Ask HN` / `Show HN`）与 `ProductHuntCollector`（Atom Feed），扩充 Shopify 12 款 / Chrome 9 款差评标的池并启用有状态游标轮换（`rotation_cursor`）与自适应动态冷却退避（空跑 `24h → 48h → 96h → 168h` 指数拉长，高产自动回弹）；
  - **真实成本记账与每日预算熔断（`DAILY_BUDGET_USD`）**：累计每次 LLM Token 与采集调用估算花销写入 `pipeline_runs.estimated_cost_usd`，超额自动跳过付费链路并告警；
  - **在线数据源调优 & 周报定时草稿**：`/sources` 新增 JSON 参数编辑器且不覆盖重启同步；新增每周日定时生成周报草稿并向私域 Bot 发送审稿提醒。
- **v1.2（已完成）**：
  - **带理由反馈闭环（Web + Telegram）**：收藏 / 毙掉时支持快捷原因标签（`feedback_tags`）与一句话补充，数据增量迁移 `005_v12_feedback_learning.sql`（公开接口 `/api/public/digest` 严格脱敏不泄露）；
  - **向量动态 Few-Shot 校准 & AI 选品偏好画像（`backend/agents/learner.py`）**：打分前按向量相似度动态检索 Top 2 相似历史收藏与毙掉案例，并将提炼出的个人选品偏好画像（`preference_profiles`）同时注入阶段 1 初筛与阶段 2 打分；
  - **源收藏率 / 高分误报率矩阵**：在 `/sources` 同屏监控各平台真实转化质量，并支持在线微调偏好画像与正反样本校准池。
- **v1.3（已完成）**：
  - **主力模型升级与思考 Token 精确计费**：升级为 **Gemini 4**（`gemini-4-hydrogen` 初筛 + `gemini-4-neon` 深评），接入 `thinking_level` 与 `thoughts_token_count` 累加计费；向量检索独立保留 `gemini-embedding-001`（`1536` 维）；
  - **定时自动触发可视化配置（`006_v13_scheduler_settings.sql`）**：在首页与 `/sources` 支持一键开启/关闭自动采集与周报生成、配置周期与时区，热更新 `APScheduler` 并持久化至 `app_settings`；
  - **ChatGPT 中转站接入与 AI 引擎在线切换**：支持 OpenAI Responses API（含自定义代理请求头），`/sources` 提供下拉切换预设/模型、拉取 `/v1/models` 实时列表与一键连通性测试。
- **v1.4（已完成）**：
  - **手动运行实时进度与诊断闭环（`007_v14_signal_run_id_and_rescue.sql`）**：首页新增 5 阶段实时进度条（运行结束自动刷新）、一句话结果诊断卡（区分新发现机会 / 归并已有机会 / 全部初筛淘汰 + Top 3 淘汰理由 / 无新增信号 / 预算熔断 / 失败），并在触发间隔 `< 2h` 时弹出预期提醒；
  - **运行台账漏斗补全与信号明细下钻（`GET /api/runs/{id}/signals`）**：台账展示 `采集 → 新增 → 通过 → 入库` 全漏斗，点击任意运行可展开分源执行情况（含冷却跳过）及所有信号淘汰明细（兼容历史记录时间窗回退）；
  - **误杀捞回与初筛自学习（`POST /api/signals/{id}/rescue`）**：支持一键将误淘汰信号捞回重评（直接放行进入阶段 2 并支持仅评估待处理信号），同时自动将人工捞回正样本注入后续初筛 Prompt。
- **v1.5（已完成）**：
  - **创始人显式画像与 2×2 双轴决策象限（`008_v15_personal_fit_and_source_roles.sql`）**：支持在 `/sources` 配置技能栈、已有渠道、每周时间预算、目标 MRR 与硬排斥项；阶段 1 初筛提前拦截硬排斥方向，阶段 2 输出机会质量分 + 个人匹配度（`personal_fit_score` / `quadrant`），推送与探索器支持按象限筛选和综合分排序；
  - **3 个免费高信噪比需求采集器 + 垂直行业买家 Reddit**：新增 `StackExchangeCollector`、`WordPressSupportCollector`、`DiscourseCollector`（均 Tier A 零费用）与 `reddit_vertical_buyers`；
  - **数据源角色分层（`demand` / `supply` / `validation`）**：将 `producthunt_daily_launches` 划归 `supply` 供给侧参考库，独立展示于 `/sources` 而不消耗 AI 漏斗预算。
- **v1.6（已完成）**：
  - **需求主题化聚类（`009_v16_problem_themes.sql`、`backend/pipeline/themes.py`）**：跨源跨时间自动将相似机会聚合成 `problem_themes` 并计算 4 维客观证据分（证据量 / 来源多样性 / 7 日增速 / 付费证据密度），支持历史机会一键归集（`POST /api/themes/rebuild`）；
  - **首现 / 加速 / Watchlist 提醒 & 主题工作台（`/themes`、`/themes/[id]`）**：支持新主题首现、跨源加速升温与 Watchlist 关注更新推送，并提供跨平台统一证据时间线与状态步进管理。
- **v1.7（已完成）**：
  - **打分前外部事实验证（`backend/pipeline/enricher.py`）**：在阶段 2 打分前并发检索 Google Autocomplete、GitHub 开源项目与 DuckDuckGo 市场竞品线索，连同结构化互动元数据注入 Prompt 并持久化至 `enrichment_json`；
  - **推送前 Pairwise 相对排序与探索位（`backend/pipeline/reranker.py`）**：用强模型横向对比候选池产出排序理由，并在必要时保留 1 条高质量探索位机会（`is_exploration`），防止过滤气泡。
- **v1.8（已完成）**：
  - **行动漏斗加权 & 盲审漏报率闭环（`010_v17_v18_enrichment_audit_evolution.sql`）**：记录 `validation_outcome`（落地页 → 访谈正向 → 付费意向 → 首单）并按深度加权学习；支持随机抽检淘汰信号估算 `false_negative_rate`（误杀自动捞回）；
  - **采集健康监控、Bandit ROI & 扩源 Agent（`backend/pipeline/evolution.py`、`backend/agents/expander.py`）**：追踪连续空抓与报错率、计算 `stars_per_dollar` 与 Thompson Sampling 预算建议，并由 `SourceExpanderAgent` 结合 WordPress 官方低分高装机扫描生成一键采纳的扩源提案；首页展示北极星指标条。

详细设计与排期请查阅 [产品版本设计与项目规划（ROADMAP.md）](docs/ROADMAP.md)。
