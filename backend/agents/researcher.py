from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel

from collectors.base import truncate_text
from config.settings import Settings

logger = logging.getLogger("opportunity_radar.researcher")


class WebEvidence(BaseModel):
    title: str
    url: str
    query: str
    snippet: str = ""
    content: str = ""
    provider: str = "firecrawl"


def _unwrap_ddg_url(href: str) -> str:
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


class WebResearcher:
    """强制联网竞品检索器（优先 Firecrawl Search API，降级 DuckDuckGo HTML + Jina Reader）。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def _search_with_firecrawl(
        self, client: httpx.AsyncClient, query: str, limit: int = 3
    ) -> list[WebEvidence]:
        resp = await client.post(
            "https://api.firecrawl.dev/v1/search",
            headers={
                "Authorization": f"Bearer {self.settings.firecrawl_api_key}",
                "Content-Type": "application/json",
            },
            json={
                "query": query,
                "limit": limit,
                "scrapeOptions": {"formats": ["markdown"]},
            },
            timeout=35.0,
        )
        resp.raise_for_status()
        raw_items = resp.json().get("data") or []
        results: list[WebEvidence] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                continue
            title = str(item.get("title") or url).strip()
            snippet = str(item.get("description") or "").strip()
            markdown = truncate_text(str(item.get("markdown") or snippet), 1800)
            results.append(
                WebEvidence(
                    title=title,
                    url=url,
                    query=query,
                    snippet=truncate_text(snippet, 400),
                    content=markdown,
                    provider="firecrawl_search",
                )
            )
        return results

    async def _fetch_jina_content(self, client: httpx.AsyncClient, url: str) -> str:
        try:
            resp = await client.get(
                f"https://r.jina.ai/{url}",
                headers={"User-Agent": "Mozilla/5.0 (compatible; OpportunityRadar/0.4)"},
                timeout=15.0,
            )
            if resp.status_code == 200 and resp.text.strip():
                return truncate_text(resp.text, 1800)
        except Exception as exc:
            logger.debug("Jina 补抓 %s 失败: %s", url, exc)
        return ""

    async def _search_with_ddg_and_jina(
        self, client: httpx.AsyncClient, query: str, limit: int = 3
    ) -> list[WebEvidence]:
        resp = await client.get(
            "https://html.duckduckgo.com/html/",
            params={"q": query},
            headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
                "Accept-Language": "en-US,en;q=0.9",
            },
            timeout=20.0,
        )
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        candidates: list[tuple[str, str, str]] = []
        for block in soup.select("div.result"):
            link = block.select_one("a.result__a")
            if not link or not link.get("href"):
                continue
            resolved_url = _unwrap_ddg_url(str(link["href"]))
            if not resolved_url.startswith(("http://", "https://")):
                continue
            if "duckduckgo.com/y.js" in resolved_url:
                continue
            title = link.get_text(" ", strip=True)
            snippet_el = block.select_one(".result__snippet")
            snippet = snippet_el.get_text(" ", strip=True) if snippet_el else ""
            candidates.append((title, resolved_url, snippet))
            if len(candidates) >= limit:
                break

        evidences: list[WebEvidence] = []
        for idx, (title, url, snippet) in enumerate(candidates):
            content = snippet
            if idx < 2:
                jina_md = await self._fetch_jina_content(client, url)
                if jina_md:
                    content = jina_md
            evidences.append(
                WebEvidence(
                    title=title,
                    url=url,
                    query=query,
                    snippet=truncate_text(snippet, 400),
                    content=truncate_text(content, 1800),
                    provider="ddg_jina",
                )
            )
        return evidences

    async def _search_with_serper_and_jina(
        self, client: httpx.AsyncClient, query: str, limit: int = 3
    ) -> list[WebEvidence]:
        api_key = (self.settings.serper_api_key or "").strip()
        if not api_key:
            return []
        resp = await client.post(
            "https://google.serper.dev/search",
            headers={
                "X-API-KEY": api_key,
                "Content-Type": "application/json",
            },
            json={"q": query, "num": max(5, limit)},
            timeout=15.0,
        )
        resp.raise_for_status()
        organic = resp.json().get("organic") or []
        candidates: list[tuple[str, str, str]] = []
        for item in organic:
            if not isinstance(item, dict):
                continue
            url = str(item.get("link") or "").strip()
            if not url.startswith(("http://", "https://")):
                continue
            title = str(item.get("title") or url).strip()
            snippet = str(item.get("snippet") or "").strip()
            candidates.append((title, url, snippet))
            if len(candidates) >= limit:
                break

        evidences: list[WebEvidence] = []
        for idx, (title, url, snippet) in enumerate(candidates):
            content = snippet
            if idx < 2:
                jina_md = await self._fetch_jina_content(client, url)
                if jina_md:
                    content = jina_md
            evidences.append(
                WebEvidence(
                    title=title,
                    url=url,
                    query=query,
                    snippet=truncate_text(snippet, 400),
                    content=truncate_text(content, 1800),
                    provider="serper_jina",
                )
            )
        return evidences

    async def research_queries(
        self,
        queries: list[str],
        max_total_sources: int = 6,
    ) -> list[WebEvidence]:
        clean_queries = [q.strip() for q in queries if q and q.strip()]
        if not clean_queries:
            return []

        per_query_limit = max(2, min(4, max_total_sources))
        seen_urls: set[str] = set()
        collected: list[WebEvidence] = []

        async with httpx.AsyncClient(follow_redirects=True) as client:
            for idx, query in enumerate(clean_queries):
                if len(collected) >= max_total_sources:
                    break
                if idx > 0:
                    await asyncio.sleep(0.3)

                batch: list[WebEvidence] = []
                if (self.settings.serper_api_key or "").strip():
                    try:
                        batch = await self._search_with_serper_and_jina(
                            client, query, limit=per_query_limit
                        )
                    except Exception as exc:
                        logger.warning("Serper+Jina 检索失败 (%s)，继续尝试备选检索: %s", query, exc)

                if not batch and self.settings.firecrawl_api_key:
                    try:
                        batch = await self._search_with_firecrawl(
                            client, query, limit=per_query_limit
                        )
                    except Exception as exc:
                        logger.warning("Firecrawl Search 失败 (%s)，降级 DDG+Jina: %s", query, exc)

                if not batch:
                    try:
                        batch = await self._search_with_ddg_and_jina(
                            client, query, limit=per_query_limit
                        )
                    except Exception as exc:
                        logger.warning("DDG+Jina 检索失败 (%s)，跳过此关键词: %s", query, exc)
                        continue

                for ev in batch:
                    if ev.url in seen_urls:
                        continue
                    seen_urls.add(ev.url)
                    collected.append(ev)
                    if len(collected) >= max_total_sources:
                        break

        return collected
