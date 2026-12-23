# Opportunity Radar MCP 接入指南（Gemini / Muse / Codex / Claude）

Opportunity Radar 内置了基于 **Streamable HTTP（Stateless）** 的远程 MCP 服务，直接挂载在现有 FastAPI 后端的 `/mcp` 路径下，供外部 AI Agent（**Gemini、Muse、Codex、Claude** 等）读取商业机会、语义检索、查看需求主题与创始人画像，并将外部对话/调研中发现的新商业机会结构化录入雷达库。

---

## 1. 服务端启用与安全配置

### 1.1 生成并配置 `MCP_API_TOKEN`

在项目根目录的 `.env` 中配置独立的 `MCP_API_TOKEN`（与管理端 `API_TOKEN` 隔离，方便随时轮换或禁用）：

```bash
# 生成 64 位随机十六进制 Token
openssl rand -hex 32
```

写入 `.env`：

```env
MCP_API_TOKEN=<替换为你生成的随机 Token>
# 可选：手动/MCP 添加机会时的语义查重回溯天数（默认 90 天）
MCP_DEDUP_LOOKBACK_DAYS=90
```

> **安全说明（Fail-Closed）**：若 `MCP_API_TOKEN` 留空，`/mcp` 端点默认拒绝所有访问并返回 `503 Service Unavailable`，避免服务意外暴露。请求支持 `Authorization: Bearer <MCP_API_TOKEN>` 或 `X-API-Key: <MCP_API_TOKEN>`。

### 1.2 入口路由说明

- **本地开发**：`http://127.0.0.1:8000/mcp`（直连 FastAPI）或 `http://127.0.0.1:3000/mcp`（经由 Next.js 透传）
- **线上域名**：`https://radar.yourdomain.com/mcp`
  - 若使用项目内置 [Caddyfile](../infra/caddy/Caddyfile) 或按 [DEPLOYMENT.md](DEPLOYMENT.md) 配置宿主机 `global_caddy`，`/mcp*` 会直接反代到 `api:8000`；
  - 若暂未修改宿主机 `global_caddy`，Next.js 也已在 `web/src/app/mcp/route.ts` 内置了免 Cookie 拦截的 `/mcp` 透明流式转发，升级 `api` 与 `web` 容器后即可开箱即用。

### 1.3 快速连通性验证

```bash
curl -sS -X POST https://radar.yourdomain.com/mcp \
  -H "Authorization: Bearer $MCP_API_TOKEN" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
      "protocolVersion": "2025-03-26",
      "capabilities": {},
      "clientInfo": {"name": "curl-check", "version": "1.0"}
    }
  }'
```

返回 `200 OK` 且包含 `"serverInfo":{"name":"opportunity-radar"...}` 即表示连通成功。

---

## 2. 四端客户端接入配置

以下示例均以 `https://radar.yourdomain.com/mcp` 和 `<MCP_API_TOKEN>` 为例（本地测试替换为 `http://127.0.0.1:8000/mcp`）。

### 2.1 Gemini（Gemini CLI / Antigravity）

在 `~/.gemini/settings.json`（或项目级 `.gemini/settings.json`）中添加 `mcpServers`：

```json
{
  "mcpServers": {
    "opportunity-radar": {
      "httpUrl": "https://radar.yourdomain.com/mcp",
      "headers": {
        "Authorization": "Bearer <MCP_API_TOKEN>"
      }
    }
  }
}
```

> 若客户端版本要求使用 `url` + `type: "http"`，可将 `"httpUrl"` 替换为 `"url": "https://radar.yourdomain.com/mcp", "type": "http"`。

### 2.2 Claude（Claude Code CLI / Claude Desktop）

**Claude Code CLI（推荐一条命令添加）**：

```bash
claude mcp add --transport http opportunity-radar https://radar.yourdomain.com/mcp \
  --header "Authorization: Bearer <MCP_API_TOKEN>"
```

或在 `~/.claude.json` / 项目 `.mcp.json` 中手动配置：

```json
{
  "mcpServers": {
    "opportunity-radar": {
      "type": "http",
      "url": "https://radar.yourdomain.com/mcp",
      "headers": {
        "Authorization": "Bearer <MCP_API_TOKEN>"
      }
    }
  }
}
```

**Claude Desktop（若当前桌面版仅支持 stdio，可通过 `mcp-remote` 桥接）**：

```json
{
  "mcpServers": {
    "opportunity-radar": {
      "command": "npx",
      "args": [
        "-y",
        "mcp-remote",
        "https://radar.yourdomain.com/mcp",
        "--header",
        "Authorization: Bearer <MCP_API_TOKEN>"
      ]
    }
  }
}
```

### 2.3 Codex（OpenAI Codex CLI）

在 `~/.codex/config.toml` 中添加（推荐用环境变量存放 Token，避免明文落盘）：

```toml
[mcp_servers.opportunity-radar]
url = "https://radar.yourdomain.com/mcp"
bearer_token_env_var = "OPPORTUNITY_RADAR_MCP_TOKEN"
```

在 shell 中导出环境变量：

```bash
export OPPORTUNITY_RADAR_MCP_TOKEN="<MCP_API_TOKEN>"
```

（也支持 `http_headers = { Authorization = "Bearer <MCP_API_TOKEN>" }` 直接配置。）

### 2.4 Muse

在 Muse 的 MCP 设置中添加远程 **Streamable HTTP** 服务：

- **Name**: `opportunity-radar`
- **Transport**: `Streamable HTTP`（或 `HTTP`）
- **URL**: `https://radar.yourdomain.com/mcp`
- **Headers**:
  ```json
  {
    "Authorization": "Bearer <MCP_API_TOKEN>"
  }
  ```

---

## 3. 已暴露的 MCP 能力清单

### 3.1 Tools（9 个）

| 工具名 | 类型 | 说明 |
|---|---|---|
| `list_opportunities` | 只读 | 多维筛选与分页（返回 `total`、`limit`、`offset`、`has_more`）；**默认按 `composite_score`（综合分）降序**；默认返回精简核心字段（含 `composite_score`，`pain_point_summary` 截断 ≤80 字），支持 `fields` 按需索取额外字段；默认排除 `unscored`（传 `include_unscored=true` 包含） |
| `search_opportunities` | 只读 | 混合语义检索（向量相似度 + 关键词精确命中加权，泛词自动降权；返回 `similarity`、`hybrid_score`、`keyword_hits`、`match_reason`）；支持英文查询自动双语扩展，0 结果时自动放宽阈值 `0.65 → 0.55 → 0.45` 并标注 `relaxed_threshold: true` |
| `get_opportunity` | 只读 | 读取单条机会完整详情（含 `card_v2_json`、关联原始信号摘要、最新 Deep Dive 研报摘要、所属主题）；默认不返回 `enrichment_json` 以稳定压在 ≤10KB，传 `include_enrichment=true` 按需返回 |
| `get_opportunity_reports` | 只读 | 按需读取某条机会的历次 Deep Dive 联网深挖研报全文 |
| `list_themes` | 只读 | 查询需求主题聚类精简摘要列表（10 个核心字段，**默认不含 `summary`**；支持 `fields=["summary"]` 取 ≤80 字截断版、`fields=["summary_full"]` 取全文及 `watch_notes` 等；含 `total`、`limit`、`offset`、`has_more`） |
| `get_theme` | 只读 | 查看单个主题完整详情（保留全文 `summary`）、4 维客观证据分拆解、关联机会与跨源时间线 |
| `get_radar_context` | 只读 | 读取创始人画像、AI 偏好画像、近 N 天看板摘要与精简版重点主题（`top_themes` 同 `list_themes` 口径，默认不含 `summary`） |
| `add_opportunity` | 写入 | 添加商业机会（详见第 4 节） |
| `update_opportunity` | 写入 | 轻量更新机会的收藏/毙掉、工作流阶段、备注、原因标签、验证结果或公开状态 |

### 3.1.1 返回去重、空值省略与 `compact` 参数（兼容四端客户端）

所有工具默认 **`compact=true`**：
- **`structuredContent`**：存放完整 JSON 数据（机器可读），并**自动省略值为 `null` 的字段**以节省上下文并减少噪音；布尔标记（如 `has_enrichment`、`unscored`、`has_more`、`relaxed_threshold`）即使为 `false` 也会保留，供 Agent 明确判断。
- **`content`**：仅放一句话人类可读摘要（例如「返回 10 条机会（共 42 条，has_more=true），当前页最高分 86。」），避免将同一份 JSON 重复发送两次，上下文体积直接减半。

客户端兼容说明：
- **Claude Code / Muse**：原生支持读取 `structuredContent`，直接用默认值 `compact=true`。
- **Codex / Gemini CLI（若所用版本或适配器仅读取 `content`）**：调用工具时显式传 **`compact=false`**，服务端会改为仅在 `content` 中返回压缩 JSON（**保留全字段含 `null`**），同时留空 `structuredContent`（依然去重不发两份）。

### 3.1.2 `list_opportunities` / `search_opportunities` / `list_themes` 精简字段与 `fields` 参数

- **`list_opportunities` / `search_opportunities` 默认核心字段（13 个）**：
  `id`、`title`、`total_score`、`personal_fit_score`、`composite_score`、`quadrant`、`evidence_tier`、`opportunity_kind`、`user_feedback`、`workflow_stage`、`mention_count`、`last_seen_at`、`pain_point_summary`（**截断至 ≤80 字**）。
  - `composite_score` 按市场总分 60% + 个人适配分 40% 计算，与默认排序一致；当 `total_score` 与 `personal_fit_score` 均为空时按 null 省略规则不返回；
  - 语义搜索额外附带 `similarity`、`hybrid_score`、`keyword_hits`（命中时）与 `match_reason`；
  - 未评分直写条目额外附带 `unscored: true`。
- **默认移除的重字段**（详情走 `get_opportunity`）：
  `monetization_model`、`mvp_action`、`target_audience`、`tags`、`source_platforms` 等不再默认返回。
- **`list_opportunities` 按需索取 `fields`**：传入字符串数组（如 `fields: ["monetization_model", "tags"]`）即可显式追加以下白名单字段：
  `category`、`opportunity_track`、`target_audience`、`monetization_model`、`mvp_action`、`acquisition_channel`、`risks_and_traps`、`core_evidence`、`tags`、`source_platforms`、`validation_outcome`、`deep_dive_status`、`theme_id`、`first_seen_at`、`user_notes`、`scores`、`unscored`、`pain_point_summary`（显式传入时返回未截断全文）。
- **`list_themes`（及 `get_radar_context.top_themes`）默认 10 个核心字段（不含 `summary`）**：
  `id`、`title`、`category`、`status`、`theme_score`、`evidence_score`、`opportunity_count`、`recent_7d_count`、`paid_evidence_count`、`last_seen_at`。
  - 支持 `fields` 白名单按需追加：`summary`（截断至 ≤80 字）、`summary_full`（未截断全文）、`is_watched`、`watch_notes`、`evidence_count`、`source_platforms`、`first_seen_at`、`avg_opportunity_score`、`max_personal_fit_score`。
  - `get_theme` 始终保留全文 `summary` 与完整字段。

### 3.1.3 `list_opportunities` 排序、`include_unscored` 与 `search_opportunities` 混合检索

- **默认排序与 `sort_by` 适用场景**（空值统一 `NULLS LAST`）：
  | `sort_by` | 适用场景 |
  |---|---|
  | `composite_score`（**默认**） | 综合推荐（市场分 60% + 个人适配分 40%），打开雷达先看最值得做的机会 |
  | `last_seen_at` | 看新进/最近再次被提及的机会 |
  | `total_score` | 纯看市场客观机会分 |
  | `personal_fit_score` | 纯看个人画像适配度 |
  | `mention_count` | 看跨源共振热度 |
  | `first_seen_at` | 看首次发现时间 |
- **分页字段**：`list_opportunities` 与 `list_themes` 统一返回 `items`、`total`、`limit`、`offset`、`has_more`。
- **`include_unscored`**：`list_opportunities` 默认 `include_unscored=false`，排除所有带 `unscored` 标签的直写草稿（即使未传 `min_score` 也排除）；传入 `include_unscored=true` 时才包含。
- **`include_enrichment`（`get_opportunity`）**：默认 `include_enrichment=false`，省略体积较大的 `enrichment_json` 并返回 `has_enrichment` 布尔标记，确保单条详情稳定 ≤10KB；需要原始搜索量/核验数据时传 `include_enrichment=true`。
- **混合语义检索（`search_opportunities`）**：
  - 向量相似度为主，叠加 `title` / `tags` / `pain_point_summary` 关键词精确命中加权（英文查询先双语扩展，提取关键词时**核心词优先于泛词**）：
    - `SEARCH_KEYWORD_TITLE_BOOST`（默认 `0.06`）
    - `SEARCH_KEYWORD_TAG_BOOST`（默认 `0.03`）
    - `SEARCH_KEYWORD_SUMMARY_BOOST`（默认 `0.02`）
    - `SEARCH_KEYWORD_MAX_BOOST`（默认 `0.18`，总加权上限）
    - `SEARCH_GENERIC_KEYWORD_MULTIPLIER`（默认 `0.25`，泛词加权倍率为核心词的 1/4，严格低于 1/3）
    - `SEARCH_GENERIC_KEYWORDS`（默认泛词表：`pdf,ai,saas,app,apps,web,site,tool,tools,seo,api,csv,ocr,mcp,chrome,platform,software,system,workflow,assistant,插件,工具,平台,软件,系统,网站,应用,商品,文案,视频,图片,文档,数据,自动,自动化,开源,托管,营销,独立站,开发者,创作者,效率,工作流,助手,代理,内容`）
  - 每条结果附带 `similarity`（原始向量分）、`hybrid_score`（加权总分）、`keyword_hits`（命中的词）与 `match_reason`（标注每个命中词属于 `core:` 核心词还是 `generic:` 泛词及各自加分，如 `vector=0.610 + keyword(+0.135: core:title:anki(+0.060),core:title:闪卡(+0.060),generic:title:pdf(+0.015)) = 0.745`）。
  - **`relaxed_threshold` 兜底**：若原阈值（默认 `0.65`）命中 0 条，会自动按 `0.55 → 0.45` 逐步放宽重试，并在返回中标注 `relaxed_threshold`、`effective_threshold` 与 `expanded_query`。

### 3.2 Resources（2 个） & Prompt（1 个）

- **`radar://founder-profile`**：创始人显式画像与历史偏好画像（JSON）
- **`radar://radar-summary`**：近 7 天雷达看板摘要与高分主题（JSON）
- **`add_opportunity_guide`**：引导外部 Agent 按 Opportunity Radar 口径对齐画像、语义查重并规范调用 `add_opportunity`

---

## 4. `add_opportunity` 行为说明（含共享 REST `POST /api/opportunities`）

1. **低门槛必填**：直写模式（默认 `auto_score=false`）仅 `title` 和 `pain_point_summary` 必填；未传分数和状态时默认 `total_score=0`、`personal_fit_score=null`、`user_feedback="unreviewed"`、`opportunity_kind="tool_product"`，并自动在 `tags` 中追加 **`unscored`** 与来源标签（如 `source:claude` / `source:codex` / `source:gemini` / `source:muse` / `source:mcp`）。未评分条目不会污染高分榜，默认也会被 `list_opportunities` 排除（需传 `include_unscored=true` 查看）。
2. **90 天语义查重合并**：入库前会自动生成向量并回溯近 90 天（`MCP_DEDUP_LOOKBACK_DAYS`）检索相似度 `>= 0.88` 的已有机会。命中时自动合并新证据并将 `mention_count + 1`（返回 `action: "merged"`）；传 `force_create=true` 可跳过合并强制新建。
3. **可选后端同口径评分（`auto_score=true`）**：同步调用系统 Scorer LLM（注入创始人画像、偏好画像与动态正反例，不跑耗时的外部 Enricher），约 5–15 秒返回完整评分卡并自动移除 `unscored` 标签；受 `DAILY_BUDGET_USD` 每日预算保护，超预算或模型异常时会自动降级为直写模式（`total_score=0` + `unscored`）入库，不丢失机会。
4. **自动主题归集（统一载体 + 双门槛 + 质心防漂移）与通知控制**：新机会入库时统一生成并持久化 `title + pain_point_summary` 向量（`opportunities.title_embedding`），与主题标题锚点向量（`problem_themes.title_embedding`）同载体比对，质心向量仅作辅助信号，需**同时满足**两个可配置门槛才归入已有主题（任一不过则新建独立主题，无向量保持 `theme_id=null`）：
   - `THEME_TITLE_SIMILARITY_THRESHOLD`（默认 **`0.72`**，主判定 `TitleSim`）
   - `THEME_SIMILARITY_THRESHOLD`（默认 **`0.80`**，辅助 `CentSim`）
   - `THEME_CROSS_CATEGORY_BONUS`（默认 **`0.03`**，跨分类时双门槛均额外上浮）
   - `THEME_CENTROID_DRIFT_FLOOR`（默认 **`0.75`**，质心更新防漂移下限；只吸收双门槛均过线的条目，超限时阻尼缩放或跳过本次 blend）
   - `THEME_SEED_EXEMPT_MIN_TITLE_SIMILARITY`（默认 **`0.68`**，历史重聚时同名种子条兜底保留下限；`>= 0.68` 保留并标注 `seed_exempt`，`< 0.68` 照常吐出并单列）
   默认不推送 Telegram 提醒，需要提醒时可显式传 `notify_telegram=true`。
5. **同源 REST 接口**：相同能力也已开放给 `POST /api/opportunities`（使用现有 `API_TOKEN` 鉴权），供自动化脚本或其他内部服务直接调用。

### 4.1 运维审计与存量清理脚本

- **存量机会 `title_embedding` 断点续跑回填**（严格受 `DAILY_BUDGET_USD` 保护，超预算立即停止并输出进度）：
  ```bash
  python backend/scripts/backfill_opportunity_title_embeddings.py --dry-run
  python backend/scripts/backfill_opportunity_title_embeddings.py --limit 500
  ```
- **主题归集错位只读审计**（不修改数据，输出与主题标题向量语义相似度最低的 20 条供人工复核）：
  ```bash
  python backend/scripts/audit_theme_alignment.py --top 20 --threshold 0.75
  # 离线演示：
  python backend/scripts/audit_theme_alignment.py --demo
  ```
- **历史主题双门槛重聚脚本**（默认 dry-run 打印各主题吐出/吸入汇总与逐条变更清单；`--apply` 执行前自动备份 JSON，支持 `--rollback`）：
  ```bash
  # 第一步：dry-run 预览清单
  python backend/scripts/recluster_themes.py
  # 第二步：人工确认后执行（自动写入 backups/theme_recluster_<ts>.json）
  python backend/scripts/recluster_themes.py --apply
  # 如需回滚：
  python backend/scripts/recluster_themes.py --rollback backups/theme_recluster_<ts>.json
  ```
- **存量默认 70 分未评分条目标记为 `unscored`**（默认仅输出清单不改数据，确认后加 `--apply`）：
  ```bash
  # 第一步：仅预览清单
  python backend/scripts/mark_legacy_unscored.py
  # 第二步：人工确认后执行（带交互确认）
  python backend/scripts/mark_legacy_unscored.py --apply
  ```

---

## 5. 给外部 Agent 的常用提示词（直接复制使用）

接好 MCP 后，可以在 **Gemini / Muse / Codex / Claude** 中直接使用下面这些提示词：

### 5.1 查机会 & 找最值得做的方向

```text
请先调用 opportunity-radar 的 get_radar_context 了解我的创始人画像和硬排斥项，
再用 list_opportunities 查一下最近总分 >= 75、quadrant="priority" 的未审阅机会（按 composite_score 排序，取前 10 条）。
挑出最适合我本周动手的 3 个，对比它们的痛点、变现路径和冷启动难度。
```

### 5.2 语义查重 + 录入新发现的机会（推荐日常用）

```text
我刚发现一个商业机会：<这里贴你的想法/帖子内容/链接>。
请用 opportunity-radar 按下面步骤处理：
1. 调用 get_radar_context 对齐我的技能栈与硬排斥项，判断是否值得做；
2. 调用 search_opportunities 查重，看库里是否已有相似机会；
3. 如果值得记录，整理好结构化字段后调用 add_opportunity 录入（source_client 填你当前客户端名，如 claude/codex/gemini/muse）。
   - 想快速记录直接默认直写即可；
   - 如果需要按雷达官方口径打分并算个人匹配度，请传 auto_score=true。
```

### 5.3 写代码 / 做 MVP 前拉取完整上下文与研报

```text
我准备立项做机会 <opportunity_id 或关键词>。
请先用 opportunity-radar 的 get_opportunity 和 get_opportunity_reports 拉取它的完整 card_v2、竞品对比、冷启动包和最新 Deep Dive 研报，
再结合这些证据给我输出一份 7 天 MVP 技术架构与落地计划；确认开干后帮我用 update_opportunity 把它标星并推进到 validating 阶段。
```

### 5.4 写入全局指令（`CLAUDE.md` / `GEMINI.md` / `AGENTS.md` / Muse 系统提示词）

如果你想让 4 个 Agent 在日常对话里**自动**善用你的机会雷达，可以把下面这段贴进各自的全局规则文件：

```markdown
## Opportunity Radar MCP 使用规范
- 当我询问"最近有什么好项目/机会/赚钱思路"或做选品评估时，优先调用 `opportunity-radar` 的 `get_radar_context`、`list_opportunities`、`search_opportunities`、`list_themes`，不要凭空编造库内数据。
- 当我让你"记到机会雷达 / 录入机会"或在调研中发现符合我画像的新商机并经我确认时：
  1. 先调用 `search_opportunities` 查重；
  2. 再调用 `add_opportunity` 写入，务必填写 `source_client`（如 `claude` / `codex` / `gemini` / `muse`）和 `evidence_urls`；
  3. 除非我明确要求"让系统重打分"或"发 Telegram 提醒"，默认保持 `auto_score=false`、`notify_telegram=false`。
```

