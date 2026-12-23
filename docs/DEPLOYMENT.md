# Opportunity Radar 部署与运维指南（v1.8）

本文档说明如何将 Opportunity Radar 部署到自有 Linux VPS，并配置后台内置密码登录、HTTPS 泛域名反向代理、数据源轮换/调优、成本熔断及 Telegram 交互 Bot。

---

## 1. 环境准备

- Docker Engine（24+）与 Docker Compose v2/v5
- Git
- 可选域名与 Caddy（如与宿主机其他站点共用 `global_caddy`，**不要**启用本项目内置 `--profile prod`，仅启动 `--profile app` 并接入公共网关网络）

---

## 2. 首次部署步骤

```bash
git clone https://github.com/xiaobinlove/opportunity-radar.git /opt/opportunity-radar
cd /opt/opportunity-radar
cp .env.example .env
chmod 600 .env
```

编辑 `/opt/opportunity-radar/.env`，重点确认以下生产参数：

### 2.1 数据库与端口安全
```env
POSTGRES_USER=radar
POSTGRES_PASSWORD=<强随机密码>
POSTGRES_DB=opportunity_radar
POSTGRES_PORT=127.0.0.1:5432
WEB_PORT=127.0.0.1:3000
API_PORT=8000
```
> 注意：`API_PORT` 必须为纯整数 `8000`（后端 Pydantic `Settings` 会解析该整数）。如需限制 8000 仅监听回环地址，请使用 `docker-compose.override.yml` 的 `!override` 覆盖 `ports`。

### 2.2 后台访问保护（内置密码登录）
```env
# 设置后台访问密码后自动开启登录拦截；留空则免登录。
# 公开页面 /digest 与公开接口 /api/public/* 始终免密访问。
ADMIN_PASSWORD=<你的后台访问密码>
# 可选：Cookie 会话签名密钥（留空自动基于 ADMIN_PASSWORD + API_TOKEN 派生）
AUTH_SESSION_SECRET=<可选长随机字符串>
# 内部代理鉴权 Token（API_TOKEN 建议设置为 32 位以上随机 hex）
API_TOKEN=<随机Token>
```

工作机制：
- Next.js `middleware.ts` 使用 Web Crypto HMAC-SHA256 校验 `HttpOnly` Cookie（`radar_session`，有效期 7 天）。
- 未登录访问 `/`、`/opportunities`、`/studio`、`/sources` 会自动跳转 `/login`；未登录访问 `/api/backend/*`（除 `/api/backend/api/public/*` 与 `/health` 外）直接返回 `401`。
- 公开情报墙 `/digest` 不受登录拦截，且只暴露脱敏字段（无 `user_notes` / `embedding` / `evidence_urls`）。

### 2.3 LLM、采集源与预算护栏
```env
# 预算熔断（当日累计花费 >= 阈值时跳过付费抓取与 AI 分析并告警）
DAILY_BUDGET_USD=2.0

# 每日定时采集 & 每周日晚自动生成周报草稿（保持 is_public=false，仅发私域审稿提醒）
SCHEDULER_ENABLED=true
SCHEDULER_CRON=0 8 * * *
SCHEDULER_TIMEZONE=Asia/Shanghai
WEEKLY_DIGEST_ENABLED=true
WEEKLY_DIGEST_CRON=0 20 * * 0
WEB_PUBLIC_URL=https://radar.yourdomain.com
```

### 2.4 Telegram Bot 与对外频道隔离
```env
# 私域交互 Bot（用于接收每日 Top N、Deep Dive 摘要、审稿提醒及按钮回调）
# 注意：同一个 Bot Token 不能同时在多个进程或主机上运行 getUpdates，否则会报 409 Conflict！
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=

# 可选：对外公开/付费会员频道 ID（需先将 Bot 设为该频道管理员）
TELEGRAM_CHANNEL_ID=
```

---

## 3. 共用宿主机 Caddy 网关接入示例

若 VPS 已有全局 Caddy 容器（例如共用 `web_gw` 网络），在 `/opt/opportunity-radar/docker-compose.override.yml` 写入：

```yaml
services:
  api:
    ports: !override
      - "127.0.0.1:8000:8000"
    networks:
      - default
      - web_gw

  web:
    networks:
      - default
      - web_gw

networks:
  web_gw:
    external: true
```

在宿主机 Caddyfile 中添加（建议将 `/mcp*` 直连 `opportunity_radar_api:8000`；若暂不改宿主机 Caddy，`opportunity_radar_web:3000` 也已内置 `/mcp` 透明转发兜底）：

```caddyfile
    @radar host radar.yourdomain.com
    handle @radar {
        handle /mcp* {
            reverse_proxy opportunity_radar_api:8000 {
                flush_interval -1
            }
        }
        handle {
            reverse_proxy opportunity_radar_web:3000
        }
    }
```

> 启用外部 Agent MCP 前，请务必在 `.env` 配置独立强随机密钥 `MCP_API_TOKEN`（留空时 `/mcp` 默认 fail-closed 返回 `503`）。完整客户端接入示例（Gemini / Muse / Codex / Claude）见 [MCP 接入指南](MCP.md)。

串行构建与启动（适合 2–4GB 内存机器）：

```bash
cd /opt/opportunity-radar
docker compose --profile app build api
docker compose --profile app build web
docker compose --profile app up -d
```

---

## 4. 数据源管理与在线调优（v1.1）

- **免费主力源（每日抓取）**：
  - `reddit_pain_points`（Arctic Shift + Top 10 评论区下钻）
  - `github_trending_ai_tools`（GitHub Trending + README 摘要）
  - `hackernews_pain_points`（Algolia HN 官方免费 API：`Ask HN` / `Show HN`）
  - `producthunt_daily_launches`（Product Hunt 官方 Atom Feed）
- **Apify 差评源（有状态游标轮换 + 自适应动态冷却退避）**：
  - `shopify_app_low_ratings`：12 款热门插件每次按 `rotation_batch_size: 4` 推进 `rotation_cursor` 轮换抓取（避免跳过任何标的）；
  - `chrome_web_store_low_ratings`：9 款插件每次按 `rotation_batch_size: 3` 推进游标轮换抓取；
  - **动态调频机制（`adaptive_cooldown: true`）**：基础冷却 `min_interval_hours: 24`，上限 `max_interval_hours: 168`（7 天）。若本次去重后 `inserted == 0`（空跑），冷却时长自动指数翻倍（`24h → 48h → 96h → 168h`）；若 `0 < inserted < 3` 则温和回弹 `×0.75`；若 `inserted >= 3` 则立即重置回基础冷却 `24h`，全自动避开低频插件空跑浪费，并可在 `/sources` 实时查看当前冷却时长、连续空跑次数与游标进度。
- **Web 在线编辑**：进入 `/sources` 点击任意数据源右侧的 **「参数」** 按钮即可修改 JSON 配置（如 `min_interval_hours`、`max_interval_hours`、`rotation_batch_size`、`subreddits`、`appSlugs`），保存后写入 PostgreSQL `sources_config` 并即时生效，重启不会被 `sources.yaml` 覆盖。
- **在线自动触发设置**：在 **「雷达总览」** 右上角点击调度徽章或进入 `/sources` 顶部的 **「定时自动触发设置」** 面板，可直接开启/关闭后台自动定时采集与每周周报生成，支持按小时间隔（每 2/4/6/8/12 小时）、每天定时、每周指定日及自定义 5 段 Cron 与时区切换；保存后即时热更新 APScheduler 并持久化到 PostgreSQL `app_settings` 表。

---

## 5. 日常升级、一键部署与排查

已内置一键部署脚本 [deploy_vps.sh](../scripts/deploy_vps.sh)（默认连接 `~/.ssh/config` 中的 `md` 主机及 `/opt/opportunity-radar` 目录，可通过 `SSH_HOST` / `REMOTE_DIR` 覆盖）：

```bash
# 1) git 模式（推荐）：推送本地提交并在 VPS 拉取最新代码、串行构建并重启容器
./scripts/deploy_vps.sh --push

# 2) 仅更新前端 Web（跳过 API/Bot 构建，秒级发布）
./scripts/deploy_vps.sh --push --service web

# 3) 同步本地未提交改动（通过 rsync，自动跳过 .env 与 docker-compose.override.yml）
./scripts/deploy_vps.sh --mode sync --service all

# 4) 升级时顺带补跑幂等 SQL 迁移
./scripts/deploy_vps.sh --push --migrate
```

如需在 VPS 本机手动执行：

```bash
# 拉取最新代码并串行更新容器
cd /opt/opportunity-radar
git pull --ff-only
docker compose --profile app build api
docker compose --profile app build web
docker compose --profile app up -d

# 如需补跑增量 SQL 迁移（幂等可重复执行）
docker exec -i opportunity_radar_postgres psql -U radar -d opportunity_radar < backend/db/migrations/004_v10_digest_editions.sql
docker exec -i opportunity_radar_postgres psql -U radar -d opportunity_radar < backend/db/migrations/005_v12_feedback_learning.sql
docker exec -i opportunity_radar_postgres psql -U radar -d opportunity_radar < backend/db/migrations/006_v13_scheduler_settings.sql
docker exec -i opportunity_radar_postgres psql -U radar -d opportunity_radar < backend/db/migrations/007_v14_signal_run_id_and_rescue.sql
docker exec -i opportunity_radar_postgres psql -U radar -d opportunity_radar < backend/db/migrations/008_v15_personal_fit_and_source_roles.sql
docker exec -i opportunity_radar_postgres psql -U radar -d opportunity_radar < backend/db/migrations/009_v16_problem_themes.sql
docker exec -i opportunity_radar_postgres psql -U radar -d opportunity_radar < backend/db/migrations/010_v17_v18_enrichment_audit_evolution.sql

# 查看 API / Bot 日志
docker logs --tail 50 opportunity_radar_api
docker logs --tail 50 opportunity_radar_bot
```

---

## 6. v1.2 自进化学习与偏好校准

- 在 Web 列表/详情页或 Telegram 卡片点击 `⭐ 收藏` / `👎 毙掉` 时，建议顺手点选 1–2 个快捷理由标签或附带一句话说明；
- 系统会自动在阶段 2 打分前检索向量最相似的 Top 2 正例与 Top 2 反例动态注入 Prompt；
- 进入 `/sources` 页面可查看各平台真实 **收藏率 / 高分误报率**，并点击 **「一键从反馈提炼」** 更新或手动编辑个人选品偏好画像（同步影响阶段 1 初筛与阶段 2 打分）。

---

## 7. 主力模型（Gemini）与 Mac 本地直连 VPS 数据库调试

### 7.1 主力 Gemini 模型配置与多引擎在线切换
- `LLM_PROVIDER=gemini`
- `LLM_TRIAGE_MODEL=gemini-4-hydrogen` + `LLM_TRIAGE_REASONING_EFFORT=low`（阶段 1 初筛，映射到 Gemini 4 `thinking_level=LOW`，约 `$1.50 / $7.50` per 1M tokens，含思考 token）
- `LLM_SCORER_MODEL=gemini-4-neon` + `LLM_SCORER_REASONING_EFFORT=medium`（阶段 2 深评、Deep Dive、周报出版与偏好提炼，映射到 `thinking_level=MEDIUM`，约 `$3.00 / $15.00` per 1M tokens，含思考 token；若希望进一步压低费用可改为 `gemini-4-hydrogen`）
- `EMBEDDING_MODEL=gemini-embedding-001`（`1536` 维，与线上库现有向量完全兼容）
- **AI 模型引擎在线切换与 ChatGPT 中转站支持**：在 `.env` 配置 `OPENAI_BASE_URL`、`OPENAI_API_KEY`、`OPENAI_WIRE_API=responses`（支持通过 `OPENAI_EXTRA_HEADERS` 注入自定义认证头 JSON），即可在 `/sources` 页面 **「AI 模型引擎切换」** 面板一键于 Gemini 4、ChatGPT 中转站（下拉选择 `gpt-6.2-sol` / `gpt-6.2-astra` 等可用模型）及 DeepSeek 间手动切换、实测连通性并持久化到 `app_settings` 表。
- **手动运行实时进度与诊断闭环（`007` 迁移）**：执行 `007_v14_signal_run_id_and_rescue.sql` 为 `raw_signals` 增加 `run_id` 与 `rescued_at` 字段，前端「雷达总览」支持运行实时进度追踪、结果诊断卡（区分无新增 / 全部淘汰 / 归并 / 新发现机会）、台账展开查看分源表现与淘汰信号明细，以及「误杀捞回」正样本反哺初筛。

---

## 8. v1.5–v1.8 新增能力日常运维清单

1. **首次配置创始人画像（`/sources`）**：在「创始人显式画像」面板填好你的技能栈、已有渠道、每周小时数与硬排斥项，下轮运行即自动启用 2×2 双轴评分。
2. **存量历史机会聚类（`/themes`）**：执行 `009` 迁移后，进入 **「需求主题」** 页点击右上角 **「从存量机会聚类归集」**，即可将历史机会一键聚成主题并开启 Watchlist 订阅。
3. **自进化巡检（`/sources`）**：
   - 查看每个数据源的 **健康状态灯**（连续空抓/高报错标红预警）与 **ROI / Bandit 预算建议**；
   - 点击 **「生成扩源提案」**（含 AI 关键词反推 + WordPress 官方低分高装机插件动态扫描），一键采纳即可自动写入源配置；
   - 在 **「淘汰信号盲审抽检」** 定期抽检几条淘汰记录，估算真实漏报率（误杀一键捞回重评）。

### 7.2 Mac 本地调试直连 VPS PostgreSQL（SSH 隧道）
VPS 上的 `5432` 端口仅监听在 `127.0.0.1`，不暴露公网。本地 Mac 调试后端或工作台时，先启动本地端口转发：

```bash
chmod +x scripts/dev_tunnel.sh
./scripts/dev_tunnel.sh
```

该脚本会在后台建立幂等隧道 `127.0.0.1:15432 -> md:127.0.0.1:5432`。本地 `.env` 的 `DATABASE_URL` 指向 `postgresql://radar:<POSTGRES_PASSWORD>@127.0.0.1:15432/opportunity_radar` 后，即可直接运行后端单步调试、FastAPI 或流水线命令并读写线上真实数据。
