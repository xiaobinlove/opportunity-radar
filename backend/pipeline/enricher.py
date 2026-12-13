from __future__ import annotations

import asyncio
import logging
import re
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import httpx
from bs4 import BeautifulSoup

from collectors.crux_service import lookup_crux_rank, normalize_domain

logger = logging.getLogger(__name__)

_AGGREGATOR_HOSTS: frozenset[str] = frozenset(
    {
        "github.com",
        "news.ycombinator.com",
        "producthunt.com",
        "reddit.com",
        "old.reddit.com",
        "stackexchange.com",
        "stackoverflow.com",
        "chromewebstore.google.com",
        "chrome.google.com",
        "trustmrr.com",
        "uneed.best",
        "microlaunch.net",
        "wordpress.org",
        "x.com",
        "twitter.com",
        "youtube.com",
        "youtu.be",
    }
)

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
    # 去掉前缀标签如 [PH] [GitHub Trending] [uneed] [trustmrr] [microlaunch]
    cleaned_title = re.sub(r"\[[^\]]+\]", " ", title)
    cleaned_title = re.sub(r"\(\+\d+\s*stars\)", " ", cleaned_title, flags=re.IGNORECASE)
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


async def _search_duckduckgo(
    client: httpx.AsyncClient, search_query: str, *, max_results: int = 3
) -> list[dict[str, Any]]:
    if not search_query.strip():
        return []
    try:
        resp = await client.get(
            "https://html.duckduckgo.com/html/",
            params={"q": search_query},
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
            if len(results) >= max_results:
                break
        return results
    except Exception as exc:
        logger.debug("DuckDuckGo 检索跳过 (%s): %s", search_query, exc)
    return []


async def _search_serper(
    client: httpx.AsyncClient,
    search_query: str,
    *,
    api_key: str,
    max_results: int = 3,
) -> list[dict[str, Any]]:
    if not search_query.strip() or not api_key.strip():
        return []
    try:
        resp = await client.post(
            "https://google.serper.dev/search",
            headers={
                "X-API-KEY": api_key.strip(),
                "Content-Type": "application/json",
            },
            json={"q": search_query, "num": max(5, max_results)},
            timeout=8.0,
        )
        if resp.status_code != 200:
            logger.debug("Serper 返回状态 %s，准备降级 DuckDuckGo", resp.status_code)
            return []
        organic = resp.json().get("organic") or []
        results: list[dict[str, Any]] = []
        for item in organic:
            if not isinstance(item, dict):
                continue
            link = str(item.get("link") or "").strip()
            if not link.startswith(("http://", "https://")):
                continue
            results.append(
                {
                    "title": str(item.get("title") or link)[:100],
                    "url": link,
                    "snippet": str(item.get("snippet") or "")[:140],
                }
            )
            if len(results) >= max_results:
                break
        return results
    except Exception as exc:
        logger.debug("Serper 检索跳过 (%s): %s", search_query, exc)
    return []


async def _search_web(
    client: httpx.AsyncClient,
    search_query: str,
    *,
    serper_api_key: str = "",
    max_results: int = 3,
) -> list[dict[str, Any]]:
    if serper_api_key.strip():
        serper_results = await _search_serper(
            client,
            search_query,
            api_key=serper_api_key,
            max_results=max_results,
        )
        if serper_results:
            return serper_results
    return await _search_duckduckgo(client, search_query, max_results=max_results)


async def fetch_market_competitors(
    client: httpx.AsyncClient,
    query: str,
    *,
    serper_api_key: str = "",
) -> list[dict[str, Any]]:
    if not query.strip():
        return []
    return await _search_web(
        client,
        f"{query} tool OR app OR extension pricing",
        serper_api_key=serper_api_key,
    )


async def fetch_free_alternatives(
    client: httpx.AsyncClient,
    query: str,
    *,
    serper_api_key: str = "",
) -> list[dict[str, Any]]:
    """专门检索最便宜/免费无水印竞品线索，用于核算价格天花板与防红海误判。"""
    if not query.strip():
        return []
    return await _search_web(
        client,
        f"{query} free online OR open source OR no watermark",
        serper_api_key=serper_api_key,
    )


def _extract_product_domain(signal: dict[str, Any]) -> str:
    meta = signal.get("engagement_meta") if isinstance(signal.get("engagement_meta"), dict) else {}
    candidates = [
        meta.get("domain"),
        meta.get("website"),
        meta.get("homepage"),
        signal.get("url"),
    ]
    for raw in candidates:
        domain = normalize_domain(str(raw or ""))
        if not domain or "." not in domain:
            continue
        is_aggregator = any(
            domain == host or domain.endswith(f".{host}") for host in _AGGREGATOR_HOSTS
        )
        if not is_aggregator:
            return domain
    return ""


async def enrich_candidate_signal(
    signal: dict[str, Any],
    core_evidence: str = "",
    *,
    client: httpx.AsyncClient | None = None,
    serper_api_key: str = "",
    enable_crux: bool = True,
    crux_cache_dir: str | None = None,
) -> dict[str, Any]:
    """打分前轻量外部事实检索（搜索联想 + GitHub 开源替代 + Serper/DDG 市场竞品 + 免费替代品 + CrUX 流量校验）。"""
    query = extract_search_query(signal, core_evidence)
    target_domain = _extract_product_domain(signal) if enable_crux else ""

    if not query and not target_domain:
        return {
            "query": "",
            "autocomplete_suggestions": [],
            "github_repos": [],
            "market_competitors": [],
            "free_alternatives": [],
            "crux_traffic": None,
            "verified": False,
        }

    owns_client = client is None
    http_client = client or httpx.AsyncClient(
        headers={"User-Agent": "OpportunityRadar/2.1"}
    )
    try:
        async def _empty_list() -> list[dict[str, Any]]:
            return []

        async def _no_crux() -> dict[str, Any] | None:
            return None

        ac_coro = fetch_google_autocomplete(http_client, query) if query else _empty_list()
        gh_coro = fetch_github_repos(http_client, query) if query else _empty_list()
        comp_coro = (
            fetch_market_competitors(http_client, query, serper_api_key=serper_api_key)
            if query
            else _empty_list()
        )
        free_coro = (
            fetch_free_alternatives(http_client, query, serper_api_key=serper_api_key)
            if query
            else _empty_list()
        )
        crux_coro = (
            lookup_crux_rank(
                target_domain, cache_dir=crux_cache_dir, client=http_client
            )
            if target_domain
            else _no_crux()
        )

        ac_res, gh_res, comp_res, free_res, crux_res = await asyncio.gather(
            ac_coro,
            gh_coro,
            comp_coro,
            free_coro,
            crux_coro,
            return_exceptions=True,
        )
        ac = ac_res if isinstance(ac_res, list) else []
        gh = gh_res if isinstance(gh_res, list) else []
        comp = comp_res if isinstance(comp_res, list) else []
        free_alt = free_res if isinstance(free_res, list) else []
        crux_info = crux_res if isinstance(crux_res, dict) else None
        return {
            "query": query,
            "autocomplete_suggestions": ac,
            "github_repos": gh,
            "market_competitors": comp,
            "free_alternatives": free_alt,
            "crux_traffic": crux_info,
            "search_provider": "serper" if serper_api_key.strip() else "duckduckgo",
            "verified": bool(ac or gh or comp or free_alt or crux_info),
        }
    finally:
        if owns_client:
            await http_client.aclose()


def format_enrichment_for_scorer(enrichment: dict[str, Any] | None) -> str:
    """将打分前外部检索事实格式化为注入 Scorer Prompt 的参考区块。"""
    if not isinstance(enrichment, dict) or not enrichment.get("verified"):
        return (
            "\n# 打分前外部事实参考（Pre-score Enrichment）\n"
            "- 当前外部轻量检索未返回直接竞品、CrUX 流量或搜索联想词；填写 `benchmarks` 与 `cold_start_pack.search_keywords` 时，"
            "优先引用原文中真实出现的产品 URL，未核实链接或收入一律标为「待验证」，严禁编造虚假竞品域名。"
            "同时必须诚实评估是否存在免费无水印工具已够用的天花板风险。\n"
        )

    lines = [
        f"\n# 打分前外部事实参考（检索词：{enrichment.get('query', '')}，请优先据此核对真实对标品、CrUX 自然流量、免费竞品天花板与搜索词）"
    ]
    crux_info = enrichment.get("crux_traffic")
    if isinstance(crux_info, dict):
        domain = crux_info.get("domain", "")
        rank = crux_info.get("rank")
        bucket = crux_info.get("bucket_label", "")
        if crux_info.get("in_crux") and rank:
            lines.append(
                f"- Google CrUX 全球流量核验（{domain}）：第 {int(rank):,} 桶位（{bucket}，Chrome 真实自然访客验证，仅作流量证据非收入证明）"
            )
        else:
            lines.append(f"- Google CrUX 全球流量核验（{domain}）：{bucket}")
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
    free_alt = enrichment.get("free_alternatives") or []
    if free_alt:
        free_strs = [
            f"{c.get('title', '')} ({c.get('url', '')}) — {c.get('snippet', '')}"
            for c in free_alt[:3]
            if isinstance(c, dict)
        ]
        if free_strs:
            lines.append(
                "- 最便宜/免费无水印竞品线索（用于核算价格天花板，若免费版已足够好用且无明显硬伤请判 `free_good_enough_kill`）："
                + "；".join(free_strs)
            )
    return "\n".join(lines) + "\n"
