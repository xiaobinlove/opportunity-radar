# 高信噪比信息源清单（DATA_SOURCES）

选源的核心原则：**聚焦「微工具 / 垂直小 SaaS / 浏览器与电商插件」，优先抓“正在花钱且不满”的需求侧，减少泛外包与泛趋势噪音。**

---

## 1. P0/P1/P2 分级数据源矩阵（v0.2 起重构）

| 优先级 | 机会类型 | 具体站点与细分入口 | 抓取重点与深度升级 | 采集方式 | 目标版本 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **P0 金矿** | 电商插件平替 | **Shopify App Store**（高付费插件 1–3 星最新评价） | 付费商家抱怨“月费太贵、功能臃肿、缺某单一小功能、客服失联” | Apify Actor（按最新排序设上限） | v0.2 |
| **P0 金矿** | 浏览器微工具 | **Chrome Web Store**（效率/跨境/AI 插件 1–3 星评价） | 长期不更新报错、突然强制付费、体验差的高安装量插件差评 | Apify / 网页抓取 | v0.2 |
| **P0 金矿** | 真实付费痛点 | **Reddit 精准板块 + 垂直行业买家板块**（`r/shopify`, `r/SaaS` + `r/realtors`, `r/bookkeeping`, `r/Accounting`, `r/EtsySellers`, `r/AmazonSeller`, `r/msp`, `r/sysadmin` 等） | 含 `looking for`, `alternative to`, `too expensive`, `manually`, `spend hours` 的贴文 + **补抓高赞评论** | Arctic Shift API（免 Key 主贴 + 评论下钻） | v0.2 / v1.5 |
| **P0 金矿** | 结构化工具求助 | **Stack Exchange**（`softwarerecs`, `webapps`, `superuser`） | 明确描述场景与约束的“求推荐软件/插件”结构化问答 | 官方公开 API（免 Key） | v1.5 |
| **P0 金矿** | 插件缺口与报错 | **WordPress.org 插件支持论坛与评价**（WooCommerce, Elementor, WPForms 等） | 付费/高频插件的功能缺失、Pro 版定价吐槽与集成故障 | 官方公开 RSS（免 Key） | v1.5 |
| **P0 金矿** | 高投票功能请求 | **Discourse 产品社区**（n8n, Obsidian, Make） | Feature Request 板块按赞数/投票数排序的官方未做需求 | Discourse JSON API（免 Key） | v1.5 |
| **P0 金矿** | 已验证小产品 | **IndieHackers / Starter Story**（带 MRR 收入披露案例） | 列表发现 → URL 去重 → **Firecrawl 二级下钻正文**（提取真实 MRR、切入场景、冷启动渠道） | Firecrawl（单次限流 10 篇新文） | v0.2（升级） |
| **P1 增强** | 开源转托管 SaaS | **GitHub Trending**（AI / Automation / Productivity 飙升仓库） | 抓取仓库基础指标 + **补抓 `README.md` 前 2000 字符**，识别“高 Star 但普通用户不会部署”的产品化机会 | 网页直抓 + Raw README | v0.2（升级） |
| **P1 增强** | B2B 轻量化外挂 | **G2 / Capterra**（CRM / 财税 / 房产 / 客服等传统软件） | 重点抓取 `What do you dislike` 字段，寻找大软件臃肿生态里的微工具/插件切缝 | Apify Actor | v0.3 |
| **P1 增强** | 需求反推微工具 | **Upwork 高预算定制单**（预算 ≥ \$300 的插件/自动化/API 集成） | **不接廉价人工单**，专抓“反复出现、多人愿意花 \$300+ 定制的共性脚本/插件需求” | Apify Actor | v0.3 |
| **P2 对照** | 跨市场与内容 IP | **小红书**（关键词：求插件、太贵了、有没有平替、自动化工具） | 高赞求工具贴，与海外已验证方案对照并直接反哺中文内容 IP 选题 | Apify / 聚合接口 | v0.4 / v1.0 |

---

## 2. 深度抓取与成本防爆规范

1. **禁止只抓列表碎片**：凡是文章或帖子型数据源（Reddit、IndieHackers、GitHub），必须将**评论区高赞回复、文章正文或 README 摘要**拼入 `raw_content`，确保阶段 2 评分基于完整事实，减少模型“脑补”。
2. **Apify 差评矿山防爆准则**：
   - 热门插件往往有数千条历史差评，**严禁全量拉取**；
   - 必须配置“按最新时间排序” + 严格 `maxItems`（建议每源每次 30–50 条） + 靠 `url_hash` 去重，确保每日仅消化增量。
3. **动态淘汰红线**：
   - v0.2 起 `pipeline_runs` 会统计每个数据源的**初筛通过率**与**高分（≥ 75）产出率**；
   - 新接入源观察 3–5 天，若初筛通过率长期低于 **3%** 或连续无高分产出，直接收窄关键词或置为 `enabled: false`。

---

## 3. 刻意排除的低信噪比来源

以下渠道**不建议**接入自动化雷达：
- **Product Hunt 每日全量榜**：同行互赞比例过高，多数产品缺乏真实留存和付费验证（v1.5 起显式归类为 `role: supply` 供给侧参考流，仅入库展示不进 AI 需求评分漏斗）。
- **Hacker News 首页**：偏技术架构与行业八卦，离“个人快速变现微工具”较远（仅可在后期定向抓取 `Ask HN` 求助贴）。
- **低单价纯人力外包单 / 卖课引流贴**：如 \$20 数据录入、洗稿接单、缺乏具体产品场景的“AI 副业焦虑帖”。
- **国内泛科技媒体与热搜榜**：信息传递链条过长，传到热搜时红利期和信息差基本已消失。
