# Opportunity Radar（深度采集版机会雷达）

一个面向个人或小团队的自动化**商业机会发现与信号过滤系统**。不只盯独立开发 SaaS，同时覆盖 **AI 降维交付服务、虚拟数字商品/模板、跨市场信息差套利、以及开源生态红利**。

系统核心不是做“资讯聚合器”，而是通过**多源深度采集 → 轻量模型去噪 → 向量语义去重与共振加权 → 强模型 5 维商业化打分**，每天自动把真正具备付费信号和落地路径的 Top 3–5 条机会推送到飞书/Telegram。

## 文档导航

- [技术架构与工程设计](docs/ARCHITECTURE.md)：系统分层架构、采集策略、三层去重、容错熔断与成本控制
- [两段式 LLM 提示词规范](docs/PROMPTS.md)：阶段 1 初筛 Prompt、阶段 2 五维评分 Prompt 与结构化 JSON 约束
- [高信噪比信息源清单](docs/DATA_SOURCES.md)：10 个精选数据源、分阶段接入节奏与避坑原则
- [数据库建表与向量检索脚本](db/schema.sql)：Supabase（PostgreSQL + `pgvector`）完整 Schema 与语义去重 RPC
- [数据源配置文件](config/sources.yaml)：首期 4 个核心源的开箱配置与扩展源模板

## 目标代码目录结构

```text
opportunity-radar/
├── docs/
│   ├── ARCHITECTURE.md       # 技术方案与工程设计
│   ├── PROMPTS.md            # 两段式提示词与输出 Schema
│   └── DATA_SOURCES.md       # 信息源清单与采集策略
├── config/
│   └── sources.yaml          # 数据源清单、关键词与抓取频率
├── db/
│   ├── schema.sql            # Supabase 建表与向量索引脚本
│   └── repository.py         # （待开发）数据读写与相似检索封装
├── collectors/
│   ├── base.py               # （待开发）BaseCollector 抽象类与 RawSignal 模型
│   ├── reddit_collector.py   # （待开发）Tier A: Reddit / GitHub / RSS
│   ├── web_collector.py      # （待开发）Tier B: Firecrawl / Jina Reader
│   └── apify_collector.py    # （待开发）Tier C: Upwork / G2 / 小红书 / Etsy
├── pipeline/
│   ├── triage.py             # （待开发）阶段 1：轻量模型初筛（asyncio 并发）
│   ├── dedup.py              # （待开发）Embedding 生成与 pgvector 语义去重
│   ├── scorer.py             # （待开发）阶段 2：强模型 5 维评分（Pydantic 强校验）
│   └── notifier.py           # （待开发）飞书 / Telegram 卡片渲染与每日 Top N 推送
├── main.py                   # （待开发）端到端编排入口
├── requirements.txt          # （待开发）Python 依赖清单
├── .env.example              # （待开发）环境变量模板
└── .github/workflows/
    └── daily_radar.yml       # （待开发）GitHub Actions 每日定时触发
```

## 开发前环境准备

### 1. 基础设施账号
- **Supabase**：新建免费项目，在 SQL Editor 中执行 `db/schema.sql`。
- **大模型 API**：准备 1 个轻量初筛模型 + 1 个强推理模型 + 1 个 Embedding 模型（如 Gemini / OpenAI / DeepSeek）。
- **采集工具**：
  - Tier A（Reddit / GitHub）：免付费、免申请官方 Key（Reddit 走 Arctic Shift 公开检索接口，GitHub Trending 网页直抓）。
  - Tier B（IndieHackers 等网页）：Firecrawl 或 Jina Reader API Key。
  - Tier C（Upwork / G2 / 小红书等）：Apify 账号（每月自带免费额度起步）。
- **推送渠道**：飞书群自定义机器人 Webhook 或 Telegram Bot Token + Chat ID。

### 2. 推荐环境变量

```env
# Supabase
SUPABASE_URL=
SUPABASE_SERVICE_ROLE_KEY=

# LLM & Embedding
LLM_TRIAGE_MODEL=gemini-2.5-flash
LLM_SCORER_MODEL=gemini-2.5-pro
EMBEDDING_MODEL=text-embedding-3-small
OPENAI_API_KEY=
GEMINI_API_KEY=

# Collectors
APIFY_API_TOKEN=
FIRECRAWL_API_KEY=
REDDIT_API_BASE_URL=https://arctic-shift.photon-reddit.com/api/posts/search
REDDIT_USER_AGENT=opportunity-radar/0.1

# Notifier
FEISHU_WEBHOOK_URL=
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=

# Pipeline Guardrails
MAX_DEEP_SCORE_PER_RUN=50
MIN_PUSH_SCORE=75
SIMILARITY_THRESHOLD=0.88
```

## 推荐开发里程碑（1 周落地）

1. **Day 1（底座）**：执行 `db/schema.sql`，完成 `db/repository.py` 与 `collectors/base.py` 的 `RawSignal` 数据结构。
2. **Day 2–3（采集）**：先跑通首期 4 个核心源（Reddit、GitHub Trending、IndieHackers、Upwork），验证原始数据成功去重写入 `raw_signals`。
3. **Day 4–5（漏斗）**：实现 `triage.py`（阶段 1 初筛）、`dedup.py`（向量相似度归并）、`scorer.py`（阶段 2 五维打分 + Pydantic 强校验）。
4. **Day 6（推送）**：实现 `notifier.py` 每日 Top 5 卡片推送，配置 GitHub Actions 定时运行。
5. **Day 7（调优）**：用首周真实数据迭代 `blacklist_rules` 与 Prompt，确认信噪比达标后再开启 `config/sources.yaml` 中的第二周扩展源。
