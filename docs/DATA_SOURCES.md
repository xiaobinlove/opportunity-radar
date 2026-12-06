# 高信噪比信息源清单（DATA_SOURCES）

选源的核心原则只有一条：**优先抓“正在花钱”和“正在抱怨”的需求侧，少抓“已经做完在炫耀”的供给侧。**

## 1. 精选 10 大数据源矩阵

| 阶段 | 机会类型 | 具体站点与细分入口 | 抓取重点（信号特征） | 推荐采集方式 |
| :--- | :--- | :--- | :--- | :--- |
| **第一周** | AI 降维接单 | **Upwork**（Data Entry、Automation、Video Editing、Research） | 重复出现的人工外包需求、明确给出预算且可用 AI 批量交付的任务 | Apify Actor |
| **第一周** | 商业痛点 | **Reddit 细分板块**（`r/smallbusiness`、`r/shopify`、`r/excel`、`r/automation`） | 含 `looking for`、`alternative to`、`too expensive`、`manually` 的求助与抱怨贴 | Arctic Shift API（免 Key）/ Apify 备选 |
| **第一周** | 海外收入验证 | **IndieHackers / Starter Story**（带 MRR 收入披露的案例） | 月入 $1k–$20k 的小而美细分产品，寻找海外已跑通、国内无本土版的机会 | Firecrawl / RSSHub |
| **第一周** | 开源套壳红利 | **GitHub Trending**（每日/每周飙升的 AI 与效率工具仓库） | Star 暴涨但部署门槛高的开源项目，做成“小白一键托管版”或代部署服务 | GitHub API / 网页直抓 |
| **第二周** | 竞品差评 | **Shopify App Store / Chrome Web Store**（高付费插件 1–3 星评价） | 付费用户吐槽太贵、功能臃肿、缺小功能，做轻量平替 | Apify / Firecrawl |
| **第二周** | 软件差评 | **G2 / Capterra**（垂直行业 B2B 软件差评区） | 传统行业软件（房产、律所、财税、电商）的 `What do you dislike` 字段 | Apify Actor |
| **第二周** | 虚拟商品 | **Etsy / Gumroad**（Digital Downloads、Notion/AI Templates 热销区） | 近 30 天新增评论飙升的高转化虚拟模板、资料包、自动化脚本 | Apify Actor |
| **第二周** | AI 实操玩法 | **YouTube / X（垂直博主列表）**（AI Automation、n8n、Make 实操词） | 高收藏/高评论率的完整 AI 工作流演示，可打包成行业代运营或中文教程 | YouTube API / Apify |
| **第二周** | 国内需求与套利 | **小红书**（关键词：求工具、副业避坑、AI 接单、效率神器、有没有替代） | 高赞且评论区全是“求链接/求分享”的帖子，对应极强的国内信息差需求 | Apify / 第三方聚合 API |
| **第二周** | 国内虚拟品验证 | **闲鱼 / 淘宝虚拟类目**（代做、模板、脚本、AI 定制服务） | “想要”数高但交付靠人工的虚拟商品，用 AI 工作流降维打击 | Apify / 定时定点采集 |

## 2. 分阶段接入节奏

### Phase 1（第 1 周）：先跑通 4 个核心源
只启用 `config/sources.yaml` 中的前 4 个源（Reddit + GitHub Trending + IndieHackers + Upwork）：
- 覆盖了“痛点吐槽 + 开源套壳 + 海外收入验证 + 明确预算外包” 4 条不同变现路径。
- 前 3 个基本零反爬，Upwork 用 Apify 免费额度即可覆盖，1–2 天内就能把采集和两段式打分跑通。

### Phase 2（第 2 周）：引入“中外对照”与差评源
待 Prompt 调准、推送卡片让你觉得“每天值得花 5 分钟看”之后，再逐个开启 `enabled: true`：
- 重点把 **Etsy/Gumroad** 与 **小红书/闲鱼** 接进来，配合语义向量检索捕捉跨语言信息差。
- 每次新增 1–2 个源，观察 3 天该源的“初筛通过率”，若通过率长期低于 3% 则直接调窄关键词或下线。

## 3. 刻意排除的低信噪比来源

以下渠道**不建议**接入自动化雷达：
- **Product Hunt 每日全量榜**：同行互赞比例过高，多数产品无真实留存和付费验证。
- **Hacker News 首页**：偏技术架构与行业八卦，离“个人快速变现”较远（仅可在后期定向抓取 `Ask HN` 求助贴）。
- **国内泛科技媒体与热搜榜**：信息传递链条过长，传到热搜时红利期和信息差基本已消失。
