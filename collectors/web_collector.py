from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from collectors.base import BaseCollector, RawSignal, truncate_text

logger = logging.getLogger(__name__)

MARKDOWN_LINK_RE = re.compile(r"\[([^\]]{12,180})\]\((https?://[^\s\)]+)\)")


class WebCollector(BaseCollector):
    """Tier B：网页正文提取采集器（优先 Firecrawl，未配置 Key 时自动降级 Jina Reader）。"""

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type((httpx.HTTPError, httpx.TimeoutException)),
        reraise=True,
    )
    async def _scrape_with_firecrawl(self, client: httpx.AsyncClient, url: str) -> str:
        resp = await client.post(
            "https://api.firecrawl.dev/v1/scrape",
            headers={
                "Authorization": f"Bearer {self.settings.firecrawl_api_key}",
                "Content-Type": "application/json",
            },
            json={"url": url, "formats": ["markdown"]},
            timeout=45.0,
        )
        resp.raise_for_status()
        data = resp.json().get("data") or {}
        return data.get("markdown") or ""

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type((httpx.HTTPError, httpx.TimeoutException)),
        reraise=True,
    )
    async def _scrape_with_jina(self, client: httpx.AsyncClient, url: str) -> str:
        resp = await client.get(
            f"https://r.jina.ai/{url}",
            headers={"User-Agent": "Mozilla/5.0 (compatible; OpportunityRadar/0.1)"},
            timeout=45.0,
        )
        resp.raise_for_status()
        return resp.text

    def _extract_entries_from_markdown(
        self, page_url: str, markdown: str, max_entries: int
    ) -> list[dict[str, Any]]:
        """从列表页 Markdown 中提取独立文章链接与上下文片段；若无法拆分则保留整页摘要。"""
        entries: list[dict[str, Any]] = []
        seen_links: set[str] = set()
        lines = markdown.splitlines()

        for idx, line in enumerate(lines):
            for match in MARKDOWN_LINK_RE.finditer(line):
                title = match.group(1).strip()
                link = match.group(2).strip()
                if link in seen_links or link.rstrip("/") == page_url.rstrip("/"):
                    continue
                if any(
                    skip in link.lower()
                    for skip in ("/login", "/signup", "/pricing", "twitter.com/intent", "mailto:")
                ):
                    continue
                seen_links.add(link)
                context_window = "\n".join(lines[max(0, idx - 1) : min(len(lines), idx + 5)]).strip()
                entries.append(
                    {
                        "title": title,
                        "url": link,
                        "content": f"Title: {title}\nSource Page: {page_url}\n\n{context_window}",
                    }
                )
                if len(entries) >= max_entries:
                    return entries

        if not entries and markdown.strip():
            entries.append(
                {
                    "title": f"{self.platform} digest ({page_url})",
                    "url": page_url,
                    "content": markdown,
                }
            )
        return entries

    async def collect(self) -> list[RawSignal]:
        target_pages: list[str] = self.params.get("target_pages") or []
        valid_pages = [p for p in target_pages if p.startswith(("http://", "https://"))]
        if not valid_pages:
            logger.warning("数据源 %s 未配置有效的 target_pages URL，跳过采集。", self.source_name)
            return []

        max_pages = int(self.params.get("max_pages", len(valid_pages)))
        max_items = self.global_config.max_items_per_source
        per_page_limit = max(5, max_items // max(1, min(len(valid_pages), max_pages)))
        now = datetime.now(timezone.utc)
        signals: list[RawSignal] = []

        async with httpx.AsyncClient(follow_redirects=True) as client:
            for page_url in valid_pages[:max_pages]:
                try:
                    if self.settings.firecrawl_api_key:
                        markdown = await self._scrape_with_firecrawl(client, page_url)
                        provider = "firecrawl"
                    else:
                        markdown = await self._scrape_with_jina(client, page_url)
                        provider = "jina_reader"
                except Exception as exc:
                    logger.warning("抓取网页 %s 失败: %s", page_url, exc)
                    continue

                entries = self._extract_entries_from_markdown(page_url, markdown, per_page_limit)
                for entry in entries:
                    signals.append(
                        RawSignal(
                            source_platform=self.platform,
                            source_name=self.source_name,
                            url=entry["url"],
                            title=entry["title"],
                            raw_content=truncate_text(
                                entry["content"], self.global_config.max_content_chars
                            ),
                            engagement_meta={"extractor": provider, "origin_page": page_url},
                            published_at=now,
                        )
                    )
                    if len(signals) >= max_items:
                        return signals

        return signals
