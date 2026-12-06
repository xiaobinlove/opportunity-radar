from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from collectors.base import BaseCollector, RawSignal, truncate_text

logger = logging.getLogger(__name__)


class ApifyCollector(BaseCollector):
    """Tier C：Apify 托管爬虫采集器（适配 Upwork / G2 / Shopify / Etsy / 小红书等强风控站点）。"""

    def _build_actor_input(self) -> dict[str, Any]:
        """根据 sources.yaml 的 params 构造通用 Apify Actor 输入。"""
        actor_input = dict(self.params)
        actor_input.pop("apify_actor", None)
        actor_input.setdefault("maxItems", self.global_config.max_items_per_source)
        return actor_input

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type((httpx.HTTPError, httpx.TimeoutException)),
        reraise=True,
    )
    async def _run_actor(
        self, client: httpx.AsyncClient, actor_id: str, actor_input: dict[str, Any]
    ) -> list[dict[str, Any]]:
        normalized_actor = actor_id.replace("/", "~")
        url = f"https://api.apify.com/v2/acts/{normalized_actor}/run-sync-get-dataset-items"
        resp = await client.post(
            url,
            params={
                "token": self.settings.apify_api_token,
                "limit": self.global_config.max_items_per_source,
            },
            json=actor_input,
            timeout=120.0,
        )
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, list) else []

    def _normalize_item(self, item: dict[str, Any]) -> RawSignal | None:
        url = item.get("url") or item.get("link") or item.get("jobUrl") or item.get("noteUrl")
        if not url or not str(url).startswith(("http://", "https://")):
            return None

        title = (
            item.get("title")
            or item.get("name")
            or item.get("subject")
            or item.get("productName")
            or f"{self.platform} item"
        )
        body_parts = [
            f"Title: {title}",
            item.get("description")
            or item.get("text")
            or item.get("content")
            or item.get("what_do_you_dislike")
            or item.get("reviewText")
            or "",
        ]
        budget = item.get("budget") or item.get("price") or item.get("hourlyRate")
        if budget:
            body_parts.append(f"Budget/Price: {budget}")
        rating = item.get("rating") or item.get("stars")
        if rating is not None:
            body_parts.append(f"Rating: {rating}")

        published_raw = item.get("publishedAt") or item.get("createdAt") or item.get("date")
        published_at: datetime | None = None
        if isinstance(published_raw, str):
            try:
                published_at = datetime.fromisoformat(published_raw.replace("Z", "+00:00"))
            except ValueError:
                published_at = datetime.now(timezone.utc)
        else:
            published_at = datetime.now(timezone.utc)

        meta = {
            k: item[k]
            for k in ("budget", "price", "rating", "stars", "likes", "comments", "proposals", "reviewsCount")
            if k in item and item[k] is not None
        }

        return RawSignal(
            source_platform=self.platform,
            source_name=self.source_name,
            url=str(url),
            title=str(title),
            raw_content=truncate_text("\n\n".join(p for p in body_parts if p), self.global_config.max_content_chars),
            author=item.get("author") or item.get("clientName") or item.get("userName"),
            engagement_meta=meta,
            published_at=published_at,
        )

    async def collect(self) -> list[RawSignal]:
        actor_id: str = str(self.params.get("apify_actor") or "").strip()
        if not self.settings.apify_api_token:
            logger.info("未配置 APIFY_API_TOKEN，跳过 Apify 数据源 %s。", self.source_name)
            return []
        if not actor_id or actor_id.startswith("<"):
            logger.info("数据源 %s 尚未填写实际 apify_actor ID，跳过采集。", self.source_name)
            return []

        actor_input = self._build_actor_input()
        async with httpx.AsyncClient(follow_redirects=True) as client:
            items = await self._run_actor(client, actor_id, actor_input)

        signals: list[RawSignal] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            signal = self._normalize_item(item)
            if signal:
                signals.append(signal)
            if len(signals) >= self.global_config.max_items_per_source:
                break
        return signals
