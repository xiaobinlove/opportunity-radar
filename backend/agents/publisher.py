from __future__ import annotations

import logging
from datetime import datetime, timezone
from html import escape
from typing import Any

from pydantic import BaseModel, Field

from config.settings import Settings
from db.repository import BaseRepository, _cosine_similarity
from pipeline.llm_client import LLMClient
from pipeline.notifier import Notifier

logger = logging.getLogger("opportunity_radar.publisher")

PUBLISHER_SYSTEM_PROMPT = """# Role
你是一名专注海外免备案 Web 微工具与 AI 单点工作流工具站赛道的科技商业情报主编。
你需要把本周高分商机信号与向量聚类结果，提炼成结构清晰、具有变现洞察的【每周商机情报周报】与 4 个不同渠道的发布草稿。

# 内容要求
1. 严禁编造数据：所有痛点、平台、评分、变现方向必须忠实于输入的商机样本，不得凭空捏造收入金额或未提及的竞品 URL。
2. 4 渠道草稿风格各异且开箱可用：
   - `telegram_html`: 仅允许使用 Telegram 安全 HTML 标签（`<b>`, `<i>`, `<code>`, `<a>`），严禁使用 Markdown 星号或不被 Telegram 支持的 `<br>` / `<p>` / `<ul>` 标签，总字数控制在 1200 字以内，结构紧凑直接。
   - `xiaohongshu_md`: 小红书图文爆款风格，含 1 个吸睛标题、痛点引入、Top 3 趋势微工具机会拆解、评论区互动提问与热门 #标签。
   - `wechat_md`: 微信公众号深度图文初稿（Markdown），含标题建议、本周风向研判、Top 3 赛道聚类深挖、独立开发者 7 天切入建议。
   - `newsletter_md`: 知识星球 / 邮件周刊 Newsletter 完整版（Markdown），面向付费会员，突出可验证痛点、冷启动获客路径与定价锚点建议。

# Output Format
严格输出以下合法 JSON：
{
  "title": "本周情报周报大标题",
  "subtitle": "一句话总结本周核心发现与机会主线",
  "clusters": [
    {
      "cluster_index": 1,
      "theme": "聚类的中文趋势主题名（8-18字）",
      "summary": "2-3句趋势判断：为什么这个痛点正在集中爆发，独立开发者该如何切入"
    }
  ],
  "drafts": {
    "telegram_html": "<b>...</b>...",
    "xiaohongshu_md": "# ...",
    "wechat_md": "# ...",
    "newsletter_md": "# ..."
  }
}"""


class DigestClusterSummary(BaseModel):
    cluster_index: int = 1
    theme: str = Field(min_length=1)
    summary: str = Field(min_length=1)


class DigestDraftsOutput(BaseModel):
    telegram_html: str = ""
    xiaohongshu_md: str = ""
    wechat_md: str = ""
    newsletter_md: str = ""


class DigestSynthesisOutput(BaseModel):
    title: str = Field(min_length=1)
    subtitle: str = ""
    clusters: list[DigestClusterSummary] = Field(default_factory=list)
    drafts: DigestDraftsOutput


def cluster_opportunities_by_embedding(
    opportunities: list[dict[str, Any]],
    *,
    similarity_threshold: float = 0.78,
    max_clusters: int = 3,
) -> list[dict[str, Any]]:
    """对入选商机执行轻量贪心余弦聚类；无向量时按 category 聚合，返回 Top N 聚类。"""
    if not opportunities:
        return []

    ordered = sorted(
        opportunities,
        key=lambda o: (
            1 if o.get("user_feedback") == "starred" else 0,
            int(o.get("total_score") or 0),
            int(o.get("mention_count") or 1),
        ),
        reverse=True,
    )

    clusters: list[dict[str, Any]] = []
    for opp in ordered:
        emb = opp.get("embedding")
        has_emb = isinstance(emb, list) and len(emb) > 0
        cat = str(opp.get("category") or "未分类")

        best_idx = -1
        best_sim = -1.0
        for idx, cl in enumerate(clusters):
            centroid = cl.get("_centroid")
            if has_emb and isinstance(centroid, list) and len(centroid) == len(emb):
                sim = _cosine_similarity(emb, centroid)
                if sim >= similarity_threshold and sim > best_sim:
                    best_sim = sim
                    best_idx = idx
            elif not has_emb and centroid is None and cl["category"] == cat:
                best_idx = idx
                break

        if best_idx == -1:
            clusters.append(
                {
                    "category": cat,
                    "_centroid": list(emb) if has_emb else None,
                    "items": [opp],
                }
            )
        else:
            cl = clusters[best_idx]
            cl["items"].append(opp)
            if has_emb and isinstance(cl.get("_centroid"), list):
                n = len(cl["items"])
                prev = cl["_centroid"]
                cl["_centroid"] = [
                    ((prev[i] * (n - 1)) + emb[i]) / n for i in range(len(emb))
                ]

    scored_clusters: list[tuple[float, dict[str, Any]]] = []
    for cl in clusters:
        items = cl["items"]
        scores = [int(i.get("total_score") or 0) for i in items]
        avg_score = sum(scores) / len(scores)
        max_score = max(scores)
        starred_bonus = sum(6 for i in items if i.get("user_feedback") == "starred")
        rank_score = avg_score + min(len(items) * 4, 16) + starred_bonus + max_score * 0.1
        lead = items[0]
        scored_clusters.append(
            (
                rank_score,
                {
                    "category": cl["category"],
                    "avg_score": round(avg_score, 1),
                    "opportunity_ids": [str(i.get("id")) for i in items if i.get("id")],
                    "opportunity_titles": [str(i.get("title") or "") for i in items],
                    "theme": f"{cl['category']}：{str(lead.get('title') or '')[:24]}",
                    "summary": str(lead.get("pain_point_summary") or ""),
                    "items": items,
                },
            )
        )

    scored_clusters.sort(key=lambda pair: pair[0], reverse=True)
    result: list[dict[str, Any]] = []
    for idx, (_, cl) in enumerate(scored_clusters[: max(1, max_clusters)], start=1):
        result.append(
            {
                "cluster_index": idx,
                "theme": cl["theme"],
                "category": cl["category"],
                "avg_score": cl["avg_score"],
                "opportunity_ids": cl["opportunity_ids"],
                "opportunity_titles": cl["opportunity_titles"],
                "summary": cl["summary"],
            }
        )
    return result


class ContentPublisher:
    """Weekly Clustering + 多渠道情报周报草稿引擎。"""

    def __init__(
        self,
        settings: Settings,
        repository: BaseRepository,
        *,
        llm_client: LLMClient | None = None,
        notifier: Notifier | None = None,
    ) -> None:
        self.settings = settings
        self.repository = repository
        self.llm_client = llm_client or LLMClient(settings)
        self.notifier = notifier or Notifier(settings)

    def _build_fallback_synthesis(
        self,
        opportunities: list[dict[str, Any]],
        raw_clusters: list[dict[str, Any]],
        edition_key: str,
        topic: str | None,
    ) -> DigestSynthesisOutput:
        topic_label = f" · {topic.strip()}" if topic and topic.strip() else ""
        title = f"Opportunity Radar 情报周刊 ({edition_key}){topic_label}"
        subtitle = (
            f"从本周 {len(opportunities)} 条高价值商机中聚类出 {len(raw_clusters)} 条核心微工具与垂直 SaaS 趋势。"
        )

        cluster_summaries = [
            DigestClusterSummary(
                cluster_index=cl["cluster_index"],
                theme=cl["theme"],
                summary=cl["summary"] or "高频出现的真实用户痛点，适合通过轻量 MVP 快速切入验证。",
            )
            for cl in raw_clusters
        ]

        tg_lines = [
            f"<b>📡 {escape(title)}</b>",
            f"<i>{escape(subtitle)}</i>",
            "",
        ]
        xhs_lines = [f"# {title}", "", f"> {subtitle}", "", "## 本期 Top 3 高潜风向"]
        wechat_lines = [f"# {title}", "", subtitle, "", "## 一、本周核心趋势聚类"]
        news_lines = [f"# {title}", "", f"**本期导语**：{subtitle}", "", "## 趋势集群拆解"]

        for cl in raw_clusters:
            titles_preview = " / ".join(cl["opportunity_titles"][:3])
            tg_lines.append(
                f"<b>{cl['cluster_index']}. {escape(cl['theme'])}</b>（均分 {cl['avg_score']}）\n"
                f"{escape(cl['summary'][:160])}\n"
                f"代表信号：<code>{escape(titles_preview[:140])}</code>\n"
            )
            xhs_lines.append(
                f"### {cl['cluster_index']}. {cl['theme']}（均分 {cl['avg_score']}）\n"
                f"- 痛点洞察：{cl['summary']}\n"
                f"- 代表方向：{titles_preview}\n"
            )
            wechat_lines.append(
                f"### {cl['cluster_index']}. {cl['theme']}\n\n"
                f"该方向本周平均机会分 **{cl['avg_score']}/100**，核心诉求集中在：{cl['summary']}\n\n"
                f"入选机会：{titles_preview}\n"
            )
            news_lines.append(
                f"### 方向 {cl['cluster_index']}：{cl['theme']}（均分 {cl['avg_score']}）\n\n"
                f"{cl['summary']}\n"
            )

        news_lines.append("## 精选商机速览与落地建议\n")
        for opp in opportunities[:6]:
            news_lines.append(
                f"- **{opp.get('title', '')}**（{opp.get('total_score', 0)}/100 · {opp.get('category', '')}）\n"
                f"  - 痛点：{opp.get('pain_point_summary', '')}\n"
                f"  - 变现假设：{opp.get('monetization_model', '')}\n"
                f"  - MVP 切入：{opp.get('mvp_action', '')}"
            )

        xhs_lines.extend(
            [
                "",
                "💬 你最想先做哪个微工具方向？评论区聊聊你的想法！",
                "#独立开发 #微SaaS #跨境电商工具 #副业灵感 #产品经理",
            ]
        )

        return DigestSynthesisOutput(
            title=title,
            subtitle=subtitle,
            clusters=cluster_summaries,
            drafts=DigestDraftsOutput(
                telegram_html="\n".join(tg_lines).strip(),
                xiaohongshu_md="\n".join(xhs_lines).strip(),
                wechat_md="\n".join(wechat_lines).strip(),
                newsletter_md="\n".join(news_lines).strip(),
            ),
        )

    async def _synthesize_with_llm(
        self,
        opportunities: list[dict[str, Any]],
        raw_clusters: list[dict[str, Any]],
        edition_key: str,
        topic: str | None,
    ) -> tuple[DigestSynthesisOutput, float]:
        opp_lines = []
        for idx, opp in enumerate(opportunities, start=1):
            opp_lines.append(
                f"[{idx}] ID={opp.get('id')} | 标题={opp.get('title')} | 分类={opp.get('category')} | "
                f"总分={opp.get('total_score')}/100 | 平台={','.join(opp.get('source_platforms') or [])}\n"
                f"痛点：{opp.get('pain_point_summary', '')}\n"
                f"受众：{opp.get('target_audience', '')} | 变现：{opp.get('monetization_model', '')}\n"
                f"MVP：{opp.get('mvp_action', '')}"
            )

        cluster_lines = []
        for cl in raw_clusters:
            cluster_lines.append(
                f"- 聚类 {cl['cluster_index']}（{cl['category']}，均分 {cl['avg_score']}）："
                f"{'；'.join(cl['opportunity_titles'][:4])}"
            )

        topic_text = topic.strip() if topic and topic.strip() else "本周高潜综合商机"
        user_prompt = (
            f"期号键：{edition_key}\n"
            f"选题焦点：{topic_text}\n\n"
            "## 向量聚类初稿（请提炼每个聚类的主题名与 2-3 句宏观洞察）\n"
            + "\n".join(cluster_lines)
            + "\n\n## 入选高分商机详情\n"
            + "\n\n".join(opp_lines)
        )

        raw_json = await self.llm_client.chat_json(
            model=self.settings.llm_scorer_model,
            system_prompt=PUBLISHER_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            temperature=0.35,
            reasoning_effort=self.settings.llm_scorer_reasoning_effort,
        )
        parsed = DigestSynthesisOutput.model_validate(raw_json)
        return parsed, 0.04

    async def generate_digest(
        self,
        *,
        days: int = 7,
        opportunity_ids: list[str] | None = None,
        edition_key: str | None = None,
        topic: str | None = None,
        max_opportunities: int = 12,
    ) -> dict[str, Any]:
        """执行近 N 天商机聚类并生成多渠道草稿版周报（默认 is_public=False，绝不自动外发）。"""
        candidates = self.repository.list_recent_opportunities_with_embeddings(
            days=days,
            limit=max(30, max_opportunities * 3),
            opportunity_ids=opportunity_ids,
        )
        if not candidates:
            raise ValueError("最近周期内暂无可用于生成周报的机会样本，请先运行采集或放宽时间窗口。")

        selected = candidates[: max(1, max_opportunities)]
        raw_clusters = cluster_opportunities_by_embedding(selected, max_clusters=3)

        now_utc = datetime.now(timezone.utc)
        resolved_key = (edition_key or "").strip() or f"{now_utc:%G-W%V}"

        estimated_cost = 0.0
        has_llm_key = bool(
            self.settings.openai_api_key
            or self.settings.deepseek_api_key
            or self.settings.gemini_api_key
        )
        if has_llm_key:
            try:
                synthesis, estimated_cost = await self._synthesize_with_llm(
                    selected, raw_clusters, resolved_key, topic
                )
            except Exception as exc:
                logger.warning("LLM 生成周报草稿失败，自动回退模板生成: %s", exc)
                synthesis = self._build_fallback_synthesis(
                    selected, raw_clusters, resolved_key, topic
                )
        else:
            synthesis = self._build_fallback_synthesis(
                selected, raw_clusters, resolved_key, topic
            )

        summary_by_idx = {c.cluster_index: c for c in synthesis.clusters}
        final_clusters: list[dict[str, Any]] = []
        for cl in raw_clusters:
            llm_cl = summary_by_idx.get(cl["cluster_index"])
            final_clusters.append(
                {
                    "cluster_index": cl["cluster_index"],
                    "theme": llm_cl.theme if llm_cl else cl["theme"],
                    "category": cl["category"],
                    "avg_score": cl["avg_score"],
                    "opportunity_ids": cl["opportunity_ids"],
                    "opportunity_titles": cl["opportunity_titles"],
                    "summary": llm_cl.summary if llm_cl else cl["summary"],
                }
            )

        edition_payload = {
            "edition_key": resolved_key,
            "title": synthesis.title,
            "subtitle": synthesis.subtitle,
            "period_days": int(days),
            "opportunity_ids": [str(o.get("id")) for o in selected if o.get("id")],
            "clusters_json": final_clusters,
            "drafts_json": synthesis.drafts.model_dump(),
            "is_public": False,
            "estimated_cost_usd": estimated_cost,
        }
        return self.repository.create_digest_edition(edition_payload)

    async def publish_to_telegram_channel(
        self,
        edition_id: str,
        *,
        custom_html: str | None = None,
    ) -> dict[str, Any]:
        """人工确认后，将指定周报的 Telegram 频道稿件推送到 TELEGRAM_CHANNEL_ID。"""
        edition = self.repository.get_digest_edition_by_id(edition_id)
        if not edition:
            raise ValueError(f"Digest edition not found: {edition_id}")

        drafts = dict(edition.get("drafts_json") or {})
        html_text = (
            custom_html if custom_html is not None else str(drafts.get("telegram_html") or "")
        ).strip()
        if not html_text:
            raise ValueError("该期周报的 Telegram 频道草稿为空，请先编辑补充后再发布。")

        send_result = await self.notifier.send_telegram_channel_post(html_text)
        now_iso = datetime.now(timezone.utc).isoformat()
        patch: dict[str, Any] = {
            "published_telegram_at": now_iso,
            "telegram_message_id": send_result.get("message_id"),
        }
        if custom_html is not None:
            drafts["telegram_html"] = html_text
            patch["drafts_json"] = drafts

        updated = self.repository.update_digest_edition(edition_id, patch)
        return {
            "edition": updated or edition,
            "delivery": send_result,
        }
