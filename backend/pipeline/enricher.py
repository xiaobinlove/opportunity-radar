from __future__ import annotations

import asyncio
import logging
import re
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import httpx
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

_STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "for",
    "from",
    "how",
    "i",
    "in",
    "is",
    "it",
    "looking",
    "my",
    "need",
    "of",
    "on",
    "or",
    "our",
    "that",
    "the",
    "there",
    "this",
    "to",
    "tool",
    "using",
    "want",
    "way",
    "we",
    "with",
    "would",
    "you",
    "your",
    "recommend",
    "alternative",
    "anyone",
    "help",
}

_META_LABEL_MAP: list[tuple[str, str]] = [
    ("rating", "评分"),
    ("stars_today", "今日Star"),
    ("score", "赞/分"),
    ("score_snapshot", "帖赞"),
    ("like_count", "点赞"),
    ("vote_count", "投票"),
    ("view_count", "浏览"),
    ("views", "浏览"),
    ("answer_count", "回答"),
    ("reply_count", "回复"),
    ("comments_snapshot", "评论"),
    ("subreddit", "板块"),
    ("plugin_slug", "插件"),
    ("site", "站点"),
    ("forum", "社区"),
]


def format_structured_signal_meta(engagement_meta: dict[str, Any] | None) -> str:
    """将采集器抽取的结构化元数据格式化为单行事实摘要注入 Scorer。"""
    if not isinstance(engagement_meta, dict) or not engagement_meta:
        return "无结构化元数据"
    parts: list[str] = []
    for key, label in _META_LABEL_MAP:
        val = engagement_meta.get(key)
        if val is None or val == "" or key.startswith("_"):
            continue
        parts.append(f"{label}={val}")
    return " · ".join(parts) if parts else "无结构化元数据"


def extract_search_query(signal: dict[str, Any], core_evidence: str = "") -> str:
    """从信号标题与核心证据确定性提取 3–6 个核心检索词（零 LLM 成本）。"""
    title = str(signal.get("title") or "").strip()
    # 去掉前缀标签如 [WP:woocommerce] [softwarerecs] [PH]
    cleaned_title = re.sub(r"\[[^\]]+\]", " ", title)
    raw = f"{cleaned_title} {core_evidence}".strip()
    tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9\-\+]{1,24}|[\u4e00-\u9fff]{2,8}", raw)
    selected: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        low = tok.lower()
        if low in _STOPWORDS or low in seen or low.isdigit():
            continue
        seen.add(low)
        selected.append(tok)
        if len(selected) >= 5:
            break
    return " ".join(selected)


async def fetch_google_autocomplete(
    client: httpx.AsyncClient, query: str
) -> list[str]:
    if not query.strip():
        return []
    try:
        resp = await client.get(
            "https://suggestqueries.google.com/complete/search",
            params={"client": "firefox", "q": query},
            timeout=5.0,
        )
        if resp.status_code != 200:
            return []
        data = resp.json()
        if isinstance(data, list) and len(data) >= 2 and isinstance(data[1], list):
            return [str(item) for item in data[1][:6] if item]
    except Exception as exc:
        logger.debug("Google Autocomplete 查询跳过 (%s): %s", query, exc)
    return []


async def fetch_github_repos(
    client: httpx.AsyncClient, query: str
) -> list[dict[str, Any]]:
    if not query.strip():
        return []
    try:
        resp = await client.get(
            "https://api.github.com/search/repositories",
            params={"q": query, "sort": "stars", "order": "desc", "per_page": 3},
            headers={"Accept": "application/vnd.github+json"},
            timeout=6.0,
        )
        if resp.status_code != 200:
            return []
        items = (resp.json() or {}).get("items") or []
        results: list[dict[str, Any]] = []
        for repo in items[:3]:
            if not isinstance(repo, dict):
                continue
            results.append(
                {
                    "name": str(repo.get("full_name") or ""),
                    "stars": int(repo.get("stargazers_count") or 0),
                    "url": str(repo.get("html_url") or ""),
                    "description": str(repo.get("description") or "")[:120],
                }
            )
        return results
    except Exception as exc:
        logger.debug("GitHub Search 查询跳过 (%s): %s", query, exc)
    return []


def _unwrap_ddg_href(href: str) -> str:
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    parts = urlsplit(href)
    if "duckduckgo.com" in parts.netloc and parts.path.startswith("/l/"):
        uddg = parse_qs(parts.query).get("uddg")
        if uddg:
            return unquote(uddg[0])
    return href


async def fetch_market_competitors(
    client: httpx.AsyncClient, query: str
) -> list[dict[str, Any]]:
    if not query.strip():
        return []
    try:
        resp = await client.get(
            "https://html.duckduckgo.com/html/",
            params={"q": f"{query} tool OR app OR extension pricing"},
            headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
                "Accept-Language": "en-US,en;q=0.9",
            },
            timeout=6.0,
        )
        if resp.status_code != 200:
            return []
        soup = BeautifulSoup(resp.text, "html.parser")
        results: list[dict[str, Any]] = []
        for block in soup.select("div.result"):
            link = block.select_one("a.result__a")
            if not link or not link.get("href"):
                continue
            resolved = _unwrap_ddg_href(str(link["href"]))
            if not resolved.startswith(("http://", "https://")):
                continue
            snippet_el = block.select_one(".result__snippet")
            results.append(
                {
                    "title": link.get_text(" ", strip=True)[:100],
                    "url": resolved,
                    "snippet": (snippet_el.get_text(" ", strip=True) if snippet_el else "")[:140],
                }
            )
            if len(results) >= 3:
                break
        return results
    except Exception as exc:
        logger.debug("DuckDuckGo 轻量竞品查询跳过 (%s): %s", query, exc)
    return []


async def enrich_candidate_signal(
    signal: dict[str, Any],
    core_evidence: str = "",
    *,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """打分前轻量外部事实检索（搜索联想 + GitHub 开源替代 + 市场竞品列表）。"""
    query = extract_search_query(signal, core_evidence)
    if not query:
        return {
            "query": "",
            "autocomplete_suggestions": [],
            "github_repos": [],
            "market_competitors": [],
            "verified": False,
        }

    owns_client = client is None
    http_client = client or httpx.AsyncClient(
        headers={"User-Agent": "OpportunityRadar/1.7"}
    )
    try:
        ac_res, gh_res, comp_res = await asyncio.gather(
            fetch_google_autocomplete(http_client, query),
            fetch_github_repos(http_client, query),
            fetch_market_competitors(http_client, query),
            return_exceptions=True,
        )
        ac = ac_res if isinstance(ac_res, list) else []
        gh = gh_res if isinstance(gh_res, list) else []
        comp = comp_res if isinstance(comp_res, list) else []
        return {
            "query": query,
            "autocomplete_suggestions": ac,
            "github_repos": gh,
            "market_competitors": comp,
            "verified": bool(ac or gh or comp),
        }
    finally:
        if owns_client:
            await http_client.aclose()


def format_enrichment_for_scorer(enrichment: dict[str, Any] | None) -> str:
    """将打分前外部检索事实格式化为注入 Scorer Prompt 的参考区块。"""
    if not isinstance(enrichment, dict) or not enrichment.get("verified"):
        return (
            "\n# 打分前外部事实参考（Pre-score Enrichment）\n"
            "- 当前外部轻量检索未返回直接竞品或搜索量数据；评估 `competition_gap` 与 `acquisition_clarity` 时，"
            "严禁编造竞品名或搜索量，不确定项请标明「待验证」并保守给分。\n"
        )

    lines = [
        f"\n# 打分前外部事实参考（检索词：{enrichment.get('query', '')}，请据此客观校准竞品缝隙与获客难度）"
    ]
    ac = enrichment.get("autocomplete_suggestions") or []
    if ac:
        lines.append("- Google 搜索联想意图：" + " | ".join(str(x) for x in ac[:6]))
    gh = enrichment.get("github_repos") or []
    if gh:
        repo_strs = [
            f"{r.get('name', '')} ({r.get('stars', 0)}★)"
            for r in gh[:3]
            if isinstance(r, dict)
        ]
        if repo_strs:
            lines.append("- GitHub 已有开源方案：" + "；".join(repo_strs))
    comp = enrichment.get("market_competitors") or []
    if comp:
        comp_strs = [
            f"{c.get('title', '')} ({c.get('url', '')})"
            for c in comp[:3]
            if isinstance(c, dict)
        ]
        if comp_strs:
            lines.append("- 市场现有竞品线索：" + "；".join(comp_strs))
    return "\n".join(lines) + "\n"
