from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone
from typing import Any

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from collectors.base import BaseCollector, RawSignal, truncate_text
from db.repository import compute_url_hash

logger = logging.getLogger(__name__)

MARKDOWN_LINK_RE = re.compile(r"\[([^\]]{12,180})\]\((https?://[^\s\)]+)\)")
DEFAULT_SKIP_URL_PATTERNS = (
    "/login",
    "/signup",
    "/register",
    "/pricing",
    "/privacy",
    "/terms",
    "twitter.com/intent",
    "mailto:",
)


class WebCollector(BaseCollector):
    """Tier B：网页正文提取采集器（支持去重后二级详情下钻；优先 Firecrawl，未配 Key 自动降级 Jina Reader）。"""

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

    async def _scrape_markdown(self, client: httpx.AsyncClient, url: str) -> tuple[str, str]:
        if self.settings.firecrawl_api_key:
            return await self._scrape_with_firecrawl(client, url), "firecrawl"
        return await self._scrape_with_jina(client, url), "jina_reader"

    def _extract_entries_from_markdown(
        self, page_url: str, markdown: str, max_entries: int
    ) -> list[dict[str, Any]]:
        """从列表页 Markdown 中提取独立文章链接与上下文片段；若无法拆分则保留整页摘要。"""
        custom_skips = [str(p).lower() for p in (self.params.get("skip_url_patterns") or [])]
        skip_patterns = tuple(DEFAULT_SKIP_URL_PATTERNS) + tuple(custom_skips)
        detail_keywords = [str(k).lower() for k in (self.params.get("detail_url_keywords") or [])]

        entries: list[dict[str, Any]] = []
        seen_links: set[str] = set()
        lines = markdown.splitlines()

        for idx, line in enumerate(lines):
            for match in MARKDOWN_LINK_RE.finditer(line):
                title = match.group(1).strip()
                link = match.group(2).strip()
                link_lower = link.lower()
                if link in seen_links or link.rstrip("/") == page_url.rstrip("/"):
                    continue
                if any(skip in link_lower for skip in skip_patterns):
                    continue
                if detail_keywords and not any(kw in link_lower for kw in detail_keywords):
                    continue
                seen_links.add(link)
                context_window = "\n".join(lines[max(0, idx - 1) : min(len(lines), idx + 5)]).strip()
                entries.append(
                    {
                        "title": title,
                        "url": link,
                        "content": f"Title: {title}\nSource Page: {page_url}\n\n{context_window}",
                        "origin_page": page_url,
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
                    "origin_page": page_url,
                    "is_digest_fallback": True,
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
        drill_down = bool(self.params.get("drill_down", True))
        max_detail_pages = int(self.params.get("max_detail_pages", 10))
        max_items = self.global_config.max_items_per_source
        per_page_limit = max(5, max_items // max(1, min(len(valid_pages), max_pages)))
        now = datetime.now(timezone.utc)

        raw_entries: list[dict[str, Any]] = []
        seen_entry_urls: set[str] = set()

        async with httpx.AsyncClient(follow_redirects=True) as client:
            for page_url in valid_pages[:max_pages]:
                try:
                    markdown, provider = await self._scrape_markdown(client, page_url)
                except Exception as exc:
                    logger.warning("抓取网页 %s 失败: %s", page_url, exc)
                    continue

                for entry in self._extract_entries_from_markdown(page_url, markdown, per_page_limit):
                    if entry["url"] in seen_entry_urls:
                        continue
                    seen_entry_urls.add(entry["url"])
                    entry["extractor"] = provider
                    raw_entries.append(entry)
                    if len(raw_entries) >= max_items:
                        break
                if len(raw_entries) >= max_items:
                    break

            # 先做批量 URL Hash 查重，跳过库中已存在的旧文章，节省 Firecrawl 详情抓额度
            if self.existing_hash_lookup and raw_entries:
                hash_map = {compute_url_hash(e["url"]): e for e in raw_entries}
                try:
                    existing_hashes = self.existing_hash_lookup(list(hash_map.keys()))
                except Exception as exc:
                    logger.warning("WebCollector 批量查重失败（忽略并继续）: %s", exc)
                    existing_hashes = set()
                if existing_hashes:
                    before_cnt = len(raw_entries)
                    raw_entries = [
                        e for e in raw_entries if compute_url_hash(e["url"]) not in existing_hashes
                    ]
                    logger.info(
                        "WebCollector %s 预去重过滤 %d 条已存在链接，剩余 %d 条新链接。",
                        self.source_name,
                        before_cnt - len(raw_entries),
                        len(raw_entries),
                    )

            signals: list[RawSignal] = []
            drilled_count = 0

            for entry in raw_entries[:max_items]:
                content = entry["content"]
                drilled_down = False
                extractor = entry.get("extractor", "unknown")

                if (
                    drill_down
                    and not entry.get("is_digest_fallback")
                    and drilled_count < max_detail_pages
                ):
                    if drilled_count > 0:
                        await asyncio.sleep(0.3)
                    try:
                        detail_md, detail_provider = await self._scrape_markdown(client, entry["url"])
                        if detail_md and detail_md.strip():
                            content = (
                                f"Title: {entry['title']}\n"
                                f"URL: {entry['url']}\n"
                                f"Source Page: {entry['origin_page']}\n\n"
                                f"{detail_md.strip()}"
                            )
                            extractor = detail_provider
                            drilled_down = True
                        drilled_count += 1
                    except Exception as exc:
                        logger.warning(
                            "详情页 %s 二级下钻失败（降级保留列表上下文）: %s",
                            entry["url"],
                            exc,
                        )
                        drilled_count += 1

                signals.append(
                    RawSignal(
                        source_platform=self.platform,
                        source_name=self.source_name,
                        url=entry["url"],
                        title=entry["title"],
                        raw_content=truncate_text(content, self.global_config.max_content_chars),
                        engagement_meta={
                            "extractor": extractor,
                            "origin_page": entry["origin_page"],
                            "drilled_down": drilled_down,
                        },
                        published_at=now,
                    )
                )

        return signals
