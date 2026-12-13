from __future__ import annotations

import logging
import re
from collections import Counter
from typing import Any

import httpx
from pydantic import BaseModel, Field

from config.settings import Settings
from db.repository import BaseRepository
from pipeline.llm_client import LLMClient

logger = logging.getLogger("opportunity_radar.expander")

EXPANDER_SYSTEM_PROMPT = """# Role
你是一位海外 Web / AI 工具站机会雷达的数据源增长架构师。你需要根据用户近期收藏的高价值机会与加速升温的需求主题，为现有采集器生成精准的「扩源提案」。

# 可用的目标数据源与提案类型
1. `target_source_name="reddit_pain_points"` + `proposal_type="add_subreddit"`：建议新增创作者、独立产品或 AI 工作流相关的 subreddit 名称（不含 r/，例如 `VideoEditing`、`Notion`、`ObsidianMD`）。严禁推荐房产/律所/会计/Shopify 等重售后行业板块。
2. `target_source_name="reddit_pain_points"` + `proposal_type="add_keyword"`：建议新增表达「输入 A → 输出 B」转换或公开提取需求的英文短语（2–4 个词，如 `extract table pdf`、`youtube transcript`）。
3. `target_source_name="github_trending_ai_tools"` + `proposal_type="add_topic"`：建议新增适合转成在线点数网页工具的开源领域词（如 `transcribe`、`watermark`、`markdown`）。

# 要求
- 仅输出尚未在已有配置中出现的新标的或新关键词。
- 建议 3 到 5 条高信噪比提案，每条给出 1 句具体理由。

# Output Format
仅输出合法 JSON：
{
  "proposals": [
    {
      "target_source_name": "reddit_pain_points",
      "proposal_type": "add_keyword",
      "proposed_value": "batch convert pdf",
      "rationale": "高频批量文件处理单点任务需求"
    }
  ]
}"""


class SourceProposalDraft(BaseModel):
    target_source_name: str
    proposal_type: str
    proposed_value: str
    rationale: str = ""


class ExpanderOutput(BaseModel):
    proposals: list[SourceProposalDraft] = Field(default_factory=list)


async def discover_wordpress_pain_plugins(
    keywords: list[str],
    *,
    existing_slugs: set[str] | None = None,
    max_results: int = 3,
) -> list[dict[str, Any]]:
    """调用 WordPress.org 官方公开插件检索接口，动态发现高装机但评分 3.0–4.3 的痛点插件矿山。"""
    clean_kws = [str(k).strip() for k in keywords if str(k).strip()][:3]
    if not clean_kws:
        return []
    seen = {s.lower() for s in (existing_slugs or set())}
    discovered: list[dict[str, Any]] = []

    try:
        async with httpx.AsyncClient(
            headers={"User-Agent": "OpportunityRadar/1.8"}
        ) as client:
            for kw in clean_kws:
                if len(discovered) >= max_results:
                    break
                try:
                    resp = await client.get(
                        "https://api.wordpress.org/plugins/info/1.2/",
                        params={
                            "action": "query_plugins",
                            "request[search]": kw,
                            "request[per_page]": 10,
                            "request[fields][active_installs]": 1,
                            "request[fields][rating]": 1,
                        },
                        timeout=8.0,
                    )
                    if resp.status_code != 200:
                        continue
                    plugins = (resp.json() or {}).get("plugins") or []
                    for p in plugins:
                        if not isinstance(p, dict):
                            continue
                        slug = str(p.get("slug") or "").strip()
                        if not slug or slug.lower() in seen:
                            continue
                        rating = int(p.get("rating") or 0)  # 0-100 制，60=3.0星，86=4.3星
                        installs = int(p.get("active_installs") or 0)
                        if installs >= 10000 and 55 <= rating <= 86:
                            seen.add(slug.lower())
                            stars = round(rating / 20.0, 1)
                            discovered.append(
                                {
                                    "target_source_name": "wordpress_plugin_pain_points",
                                    "proposal_type": "add_plugin_slug",
                                    "proposed_value": slug,
                                    "rationale": f"动态发现：{installs:,}+ 装机但评分仅 {stars}★（检索词：{kw}），存在明确功能或收费吐槽",
                                }
                            )
                            if len(discovered) >= max_results:
                                break
                except Exception as exc:
                    logger.debug("WordPress 动态发现检索 %s 跳过: %s", kw, exc)
    except Exception:
        return []
    return discovered


def _collect_existing_values(sources: list[dict[str, Any]]) -> set[str]:
    existing: set[str] = set()
    for src in sources:
        cfg = src.get("config_json") or {}
        if not isinstance(cfg, dict):
            continue
        for key in ("subreddits", "query_keywords", "plugin_slugs"):
            for val in cfg.get(key) or []:
                existing.add(str(val).strip().lower())
        actor_input = cfg.get("actor_input") or {}
        if isinstance(actor_input, dict):
            for val in actor_input.get("appSlugs") or []:
                existing.add(str(val).strip().lower())
    return existing


def apply_proposal_to_source_config(
    proposal: dict[str, Any],
    current_config: dict[str, Any] | None,
) -> dict[str, Any]:
    """将一条扩源提案安全合并进目标源的 config_json，不破坏既有配置。"""
    cfg = dict(current_config or {})
    ptype = str(proposal.get("proposal_type") or "").strip()
    value = str(proposal.get("proposed_value") or "").strip()
    if not value:
        return cfg

    if ptype == "add_subreddit":
        clean_sub = value.lstrip("r/").strip()
        subs = list(cfg.get("subreddits") or [])
        if clean_sub and clean_sub.lower() not in {s.lower() for s in subs}:
            subs.append(clean_sub)
        cfg["subreddits"] = subs
    elif ptype == "add_keyword":
        kws = list(cfg.get("query_keywords") or [])
        if value.lower() not in {k.lower() for k in kws}:
            kws.append(value)
        cfg["query_keywords"] = kws
    elif ptype == "add_topic":
        topics = list(cfg.get("focus_topics") or [])
        if value.lower() not in {t.lower() for t in topics}:
            topics.append(value)
        cfg["focus_topics"] = topics
    elif ptype == "add_plugin_slug":
        slugs = list(cfg.get("plugin_slugs") or [])
        if value.lower() not in {s.lower() for s in slugs}:
            slugs.append(value)
        cfg["plugin_slugs"] = slugs
    elif ptype == "add_shopify_slug":
        actor_input = dict(cfg.get("actor_input") or {})
        app_slugs = list(actor_input.get("appSlugs") or [])
        if value.lower() not in {s.lower() for s in app_slugs}:
            app_slugs.append(value)
        actor_input["appSlugs"] = app_slugs
        cfg["actor_input"] = actor_input
    return cfg


class SourceExpanderAgent:
    """每周 / 按需从高价值收藏与加速主题反推新关键词、新板块与目标插件的扩源 Agent。"""

    def __init__(
        self,
        settings: Settings,
        repository: BaseRepository,
        *,
        llm_client: LLMClient | None = None,
    ) -> None:
        self.settings = settings
        self.repository = repository
        self.llm_client = llm_client or LLMClient(settings)

    def _fallback_proposals(
        self,
        starred: list[dict[str, Any]],
        themes: list[dict[str, Any]],
        existing: set[str],
    ) -> list[dict[str, Any]]:
        tag_counter: Counter[str] = Counter()
        for item in starred:
            for t in item.get("tags") or []:
                tok = str(t).strip()
                if tok:
                    tag_counter[tok] += 1
        proposals: list[dict[str, Any]] = []
        default_candidates = [
            ("reddit_pain_points", "add_keyword", "convert pdf to", "高频文件格式转换单点任务"),
            ("reddit_pain_points", "add_keyword", "extract from video", "公开视频内容提取与 AI 工作流需求"),
            ("reddit_pain_points", "add_subreddit", "VideoEditing", "创作者高频素材与字幕处理痛点"),
        ]
        for tname, ptype, val, reason in default_candidates:
            if val.lower() not in existing:
                proposals.append(
                    {
                        "target_source_name": tname,
                        "proposal_type": ptype,
                        "proposed_value": val,
                        "rationale": reason,
                    }
                )
        for tag, cnt in tag_counter.most_common(4):
            if re.match(r"^[A-Za-z][A-Za-z0-9\-\s]{2,24}$", tag) and tag.lower() not in existing:
                proposals.append(
                    {
                        "target_source_name": "reddit_pain_points",
                        "proposal_type": "add_keyword",
                        "proposed_value": tag.lower(),
                        "rationale": f"近期收藏样本中出现 {cnt} 次的高频关键词",
                    }
                )
        return proposals[:5]

    async def generate_proposals(
        self,
        *,
        include_dynamic_discovery: bool = True,
    ) -> list[dict[str, Any]]:
        sources = self.repository.list_sources_status()
        existing_vals = _collect_existing_values(sources)
        pending_existing = {
            str(p.get("proposed_value") or "").strip().lower()
            for p in self.repository.list_source_proposals(status="pending", limit=100)
        }
        blocked_vals = existing_vals | pending_existing

        starred = self.repository.list_feedback_samples(feedback="starred", limit=15)
        themes, _ = self.repository.list_problem_themes(sort_by="theme_score", limit=10)

        proposals: list[dict[str, Any]] = []
        has_llm_key = bool(
            self.settings.openai_api_key
            or self.settings.deepseek_api_key
            or self.settings.gemini_api_key
        )
        if has_llm_key and (starred or themes):
            try:
                star_lines = "\n".join(
                    f"- [{s.get('category', '')}] {s.get('title', '')} | 人群={s.get('target_audience', '')} | 标签={s.get('tags', [])}"
                    for s in starred[:10]
                )
                theme_lines = "\n".join(
                    f"- [{t.get('status', '')} · 证据{t.get('evidence_count', 1)}] {t.get('title', '')}"
                    for t in themes[:8]
                )
                user_prompt = (
                    f"## 近期高价值收藏机会\n{star_lines or '暂无'}\n\n"
                    f"## 加速/高分需求主题\n{theme_lines or '暂无'}\n\n"
                    f"## 已有配置词/标的（勿重复）\n{', '.join(sorted(list(blocked_vals))[:60])}"
                )
                raw = await self.llm_client.chat_json(
                    model=self.settings.llm_scorer_model,
                    system_prompt=EXPANDER_SYSTEM_PROMPT,
                    user_prompt=user_prompt,
                    temperature=0.3,
                    reasoning_effort=self.settings.llm_scorer_reasoning_effort,
                )
                parsed = ExpanderOutput.model_validate(raw)
                for item in parsed.proposals:
                    val = item.proposed_value.strip()
                    if val and val.lower() not in blocked_vals:
                        proposals.append(item.model_dump())
                        blocked_vals.add(val.lower())
            except Exception as exc:
                logger.warning("LLM 生成扩源提案失败，切换确定性兜底: %s", exc)

        if not proposals:
            for item in self._fallback_proposals(starred, themes, blocked_vals):
                proposals.append(item)
                blocked_vals.add(str(item["proposed_value"]).lower())

        if include_dynamic_discovery and False:
            wp_kws = ["invoice", "export", "booking"]
            wp_found = await discover_wordpress_pain_plugins(
                wp_kws, existing_slugs=blocked_vals, max_results=2
            )
            proposals.extend(wp_found)

        if not proposals:
            return []
        return self.repository.create_source_proposals(proposals)
