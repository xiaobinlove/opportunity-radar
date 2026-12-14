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

NESTED_IMG_LINK_RE = re.compile(
    r"\[!\[([^\]]*)\]\([^)]+\)\]\((https?://[^\s\)]+)\)"
)
MARKDOWN_LINK_RE = re.compile(
    r"(?<!!)\[([^\]]{0,220})\]\((https?://[^\s\)]+)\)"
)
INLINE_IMG_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)")
STATIC_ASSET_PATTERNS = (
    "/_next/image",
    "/_ipx/",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".svg",
    ".ico",
    ".gif",
    "pbs.twimg.com",
    "googleusercontent.com",
    "api.producthunt.com/widgets",
)
GENERIC_ANCHOR_TEXTS = {
    "",
    "visit website",
    "visit",
    "website",
    "learn more",
    "view",
    "read more",
    "open",
    "link",
}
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

BLOCKED_DETAIL_MARKERS = (
    "just a moment...",
    "performing security verification",
    "enable javascript and cookies to continue",
    "checking your browser before accessing",
    "verify you are human",
    "warning: this page maybe requiring captcha",
    "attention required! | cloudflare",
    "access denied",
    "403 forbidden",
)


def _is_blocked_detail_markdown(markdown: str) -> bool:
    """检测详情页是否命中 Cloudflare/CAPTCHA/404 拦截页，避免把垃圾验证页写入信号库。"""
    cleaned = (markdown or "").strip()
    if not cleaned:
        return True
    low = cleaned.lower()
    if any(marker in low for marker in BLOCKED_DETAIL_MARKERS):
        return True
    # 短小 404/错误页
    if len(cleaned) < 500 and any(
        tok in low for tok in ("404 not found", "page not found", "error 404", "this page could not be found")
    ):
        return True
    return False


def _meaningful_markdown_length(markdown: str) -> int:
    """去除图片、纯链接与模板头后估算有效正文长度，防止只有 Logo+名称的空壳信号。"""
    if not markdown:
        return 0
    text = INLINE_IMG_RE.sub(" ", markdown)
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"^(?:Title|URL|URL Source|Source Page|Markdown Content)\s*:.*$", " ", text, flags=re.I | re.M)
    text = re.sub(r"[\[\]\(\)#*_>`|~-]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return len(text)


class WebCollector(BaseCollector):
    """Tier B：网页正文提取采集器（支持去重后二级详情下钻；优先 Firecrawl，未配 Key 自动降级 Jina Reader）。"""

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

    async def _scrape_markdown(
        self,
        client: httpx.AsyncClient,
        url: str,
        *,
        disable_firecrawl: list[bool] | None = None,
    ) -> tuple[str, str]:
        firecrawl_disabled = bool(disable_firecrawl and disable_firecrawl[0])
        if (
            self.settings.firecrawl_api_key
            and not bool(self.params.get("prefer_jina", False))
            and not firecrawl_disabled
        ):
            try:
                md = await self._scrape_with_firecrawl(client, url)
                if md and md.strip():
                    return md, "firecrawl"
            except Exception as exc:
                if disable_firecrawl is not None:
                    disable_firecrawl[0] = True
                logger.warning("Firecrawl 抓取 %s 失败，本次采集后续自动降级 Jina Reader: %s", url, exc)
        return await self._scrape_with_jina(client, url), "jina_reader"

    @staticmethod
    def _clean_link_title(raw_title: str, link: str, context_lines: list[str]) -> str:
        cleaned = INLINE_IMG_RE.sub(" ", raw_title or "")
        cleaned = re.sub(r"\b(?:Image\s+\d+:|Logo\s+of|FOR\s+SALE)\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" -|·:")
        if cleaned.lower() not in GENERIC_ANCHOR_TEXTS and len(cleaned) >= 2:
            return cleaned[:160]

        from urllib.parse import urlsplit

        parts = urlsplit(link)
        path_segments = [seg for seg in parts.path.split("/") if seg]
        if path_segments:
            slug_label = path_segments[-1].replace("-", " ").replace("_", " ").strip()
        else:
            slug_label = parts.netloc.strip()
        for ctx in context_lines:
            ctx_clean = INLINE_IMG_RE.sub(" ", ctx)
            ctx_clean = re.sub(r"\[[^\]]*\]\([^)]+\)", " ", ctx_clean)
            ctx_clean = re.sub(r"\s+", " ", ctx_clean).strip(" #-*|·:")
            if ctx_clean and len(ctx_clean) >= 4 and ctx_clean.lower() not in GENERIC_ANCHOR_TEXTS:
                return f"{slug_label} — {ctx_clean}"[:160]
        return (slug_label or parts.netloc)[:160]

    def _extract_entries_from_markdown(
        self, page_url: str, markdown: str, max_entries: int
    ) -> list[dict[str, Any]]:
        """从列表页 Markdown 中提取独立产品/文章链接与上下文片段；若无法拆分则保留整页摘要。"""
        from urllib.parse import urlsplit

        custom_skips = [str(p).lower() for p in (self.params.get("skip_url_patterns") or [])]
        skip_patterns = tuple(DEFAULT_SKIP_URL_PATTERNS) + tuple(custom_skips)
        detail_keywords = [str(k).lower() for k in (self.params.get("detail_url_keywords") or [])]
        external_links_only = bool(self.params.get("external_links_only", False))
        exclude_domains = [
            str(d).strip().lower()
            for d in (self.params.get("exclude_domains") or [])
            if str(d).strip()
        ]
        page_host = urlsplit(page_url).netloc.lower().lstrip("www.")

        entries: list[dict[str, Any]] = []
        seen_links: set[str] = set()
        lines = markdown.splitlines()

        for idx, line in enumerate(lines):
            candidates: list[tuple[str, str]] = []
            for m in NESTED_IMG_LINK_RE.finditer(line):
                candidates.append((m.group(1), m.group(2)))
            line_without_nested = NESTED_IMG_LINK_RE.sub(" ", line)
            for m in MARKDOWN_LINK_RE.finditer(line_without_nested):
                candidates.append((m.group(1), m.group(2)))

            for raw_title, raw_link in candidates:
                link = raw_link.strip()
                link_lower = link.lower()
                if link in seen_links or link.rstrip("/") == page_url.rstrip("/"):
                    continue
                if any(pat in link_lower for pat in STATIC_ASSET_PATTERNS):
                    continue
                if any(skip in link_lower for skip in skip_patterns):
                    continue

                link_host = urlsplit(link).netloc.lower().lstrip("www.")
                if external_links_only and link_host == page_host:
                    continue
                if exclude_domains and any(
                    link_host == dom or link_host.endswith("." + dom)
                    for dom in exclude_domains
                ):
                    continue
                if detail_keywords and not any(kw in link_lower for kw in detail_keywords):
                    continue
                if (
                    not detail_keywords
                    and not external_links_only
                    and len(raw_title.strip()) < 12
                ):
                    continue

                ctx_slice = lines[max(0, idx - 1) : min(len(lines), idx + 5)]
                title = self._clean_link_title(raw_title, link, ctx_slice)
                if not title:
                    continue

                seen_links.add(link)
                context_window = "\n".join(ctx_slice).strip()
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
        firecrawl_tripped = [False]

        async with httpx.AsyncClient(follow_redirects=True) as client:
            for page_url in valid_pages[:max_pages]:
                try:
                    markdown, provider = await self._scrape_markdown(
                        client, page_url, disable_firecrawl=firecrawl_tripped
                    )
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
            detail_attempts = 0
            require_detail_success = bool(self.params.get("require_detail_success", False))
            skip_blocked_pages = bool(self.params.get("skip_blocked_pages", True))
            min_detail_chars = int(self.params.get("min_detail_chars", 0))
            max_detail_attempts = max(max_detail_pages, int(self.params.get("max_detail_attempts", max_detail_pages * 2)))

            for entry in raw_entries[:max_items]:
                content = entry["content"]
                drilled_down = False
                extractor = entry.get("extractor", "unknown")

                should_attempt_drill = (
                    drill_down
                    and not entry.get("is_digest_fallback")
                    and drilled_count < max_detail_pages
                    and detail_attempts < max_detail_attempts
                )

                if should_attempt_drill:
                    if detail_attempts > 0:
                        await asyncio.sleep(0.3)
                    detail_attempts += 1
                    try:
                        detail_md, detail_provider = await self._scrape_markdown(
                            client, entry["url"], disable_firecrawl=firecrawl_tripped
                        )
                        if skip_blocked_pages and _is_blocked_detail_markdown(detail_md):
                            logger.info(
                                "WebCollector %s 跳过反爬/验证/空详情页: %s",
                                self.source_name,
                                entry["url"],
                            )
                            continue
                        if min_detail_chars > 0 and _meaningful_markdown_length(detail_md) < min_detail_chars:
                            logger.info(
                                "WebCollector %s 跳过正文过短详情页 (%d < %d): %s",
                                self.source_name,
                                _meaningful_markdown_length(detail_md),
                                min_detail_chars,
                                entry["url"],
                            )
                            continue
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
                        elif require_detail_success:
                            continue
                    except Exception as exc:
                        logger.warning(
                            "详情页 %s 二级下钻失败%s: %s",
                            entry["url"],
                            "（按配置跳过）" if require_detail_success else "（降级保留列表上下文）",
                            exc,
                        )
                        if require_detail_success:
                            continue
                        drilled_count += 1
                elif require_detail_success and drill_down and not entry.get("is_digest_fallback"):
                    # 超过详情页配额后不再把仅含名称/Logo 的列表碎片入库
                    break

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
