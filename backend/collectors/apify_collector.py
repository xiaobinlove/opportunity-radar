from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from collectors.base import BaseCollector, RawSignal, truncate_text

logger = logging.getLogger(__name__)

INTERNAL_PARAM_KEYS = {
    "apify_actor",
    "actor_input",
    "hard_max_items",
    "max_star_rating",
    "min_review_chars",
    "rotation_batch_size",
    "min_interval_hours",
    "max_interval_hours",
    "active_insert_threshold",
    "adaptive_cooldown",
    "_adaptive",
}
LIMIT_KEYS = ("maxItems", "maxReviews", "maxReviewsPerApp", "maxReviewsPerExtension")


def _slice_by_cursor(items: list[Any], batch_size: int, cursor: int) -> list[Any]:
    """从游标位置开始连续切出 batch_size 个标的（到达尾部自动回绕）。"""
    if batch_size <= 0 or len(items) <= batch_size:
        return list(items)
    total = len(items)
    start = cursor % total
    return [items[(start + i) % total] for i in range(batch_size)]


def _rotate_targets(items: list[Any], batch_size: int, ordinal: int) -> list[Any]:
    """按日期序数确定性轮换切出本批次标的（无状态游标兜底）。"""
    if batch_size <= 0 or len(items) <= batch_size:
        return list(items)
    start = (ordinal * batch_size) % len(items)
    return _slice_by_cursor(items, batch_size, start)


def _append_query_param(url: str, key: str, value: str) -> str:
    """在保留原有查询参数的前提下安全追加唯一键，避免 fragment 被 normalize_url 清除。"""
    parts = urlsplit(url)
    query_items = parse_qsl(parts.query, keep_blank_values=True)
    if any(k == key for k, _ in query_items):
        return url
    query_items.append((key, value))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query_items), parts.fragment))


class ApifyCollector(BaseCollector):
    """Tier C：Apify 托管爬虫采集器（适配 Shopify App Store / Chrome Web Store / G2 / Upwork / 小红书）。"""

    def _effective_max_items(self) -> int:
        global_cap = int(self.global_config.max_items_per_source)
        hard_cap = int(self.params.get("hard_max_items", global_cap))
        return max(1, min(global_cap, hard_cap))

    def _build_actor_input(self, *, ordinal: int | None = None) -> dict[str, Any]:
        """根据 sources.yaml 构造 Apify Actor 输入并强制夹紧抓取条数上限（支持标的轮换）。"""
        effective_max = self._effective_max_items()
        explicit_input = self.params.get("actor_input")
        if isinstance(explicit_input, dict):
            actor_input = dict(explicit_input)
        else:
            actor_input = {k: v for k, v in self.params.items() if k not in INTERNAL_PARAM_KEYS}

        batch_raw = self.params.get("rotation_batch_size")
        if batch_raw is not None:
            try:
                batch_size = int(batch_raw)
            except (TypeError, ValueError):
                batch_size = 0
            adaptive_state = self.params.get("_adaptive")
            has_cursor = (
                ordinal is None
                and isinstance(adaptive_state, dict)
                and adaptive_state.get("rotation_cursor") is not None
            )
            cursor_val = 0
            if has_cursor:
                try:
                    cursor_val = int(adaptive_state["rotation_cursor"])
                except (TypeError, ValueError):
                    has_cursor = False
            day_ordinal = (
                ordinal if ordinal is not None else datetime.now(timezone.utc).toordinal()
            )
            for list_key in ("appSlugs", "startUrls"):
                val = actor_input.get(list_key)
                if isinstance(val, list) and len(val) > batch_size > 0:
                    if has_cursor:
                        actor_input[list_key] = _slice_by_cursor(val, batch_size, cursor_val)
                    else:
                        actor_input[list_key] = _rotate_targets(val, batch_size, day_ordinal)

        has_limit_key = False
        for key in LIMIT_KEYS:
            if key in actor_input and actor_input[key] is not None:
                has_limit_key = True
                try:
                    actor_input[key] = min(int(actor_input[key]), effective_max)
                except (TypeError, ValueError):
                    actor_input[key] = effective_max

        if not has_limit_key:
            actor_input["maxItems"] = effective_max
        return actor_input

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type((httpx.HTTPError, httpx.TimeoutException)),
        reraise=True,
    )
    async def _run_actor(
        self, client: httpx.AsyncClient, actor_id: str, actor_input: dict[str, Any], limit: int
    ) -> list[dict[str, Any]]:
        normalized_actor = actor_id.replace("/", "~")
        url = f"https://api.apify.com/v2/acts/{normalized_actor}/run-sync-get-dataset-items"
        resp = await client.post(
            url,
            params={"limit": limit},
            headers={"Authorization": f"Bearer {self.settings.apify_api_token}"},
            json=actor_input,
            timeout=120.0,
        )
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, list) else []

    @staticmethod
    def _parse_rating(raw_rating: Any) -> float | None:
        if raw_rating is None or isinstance(raw_rating, bool):
            return None
        try:
            return float(raw_rating)
        except (TypeError, ValueError):
            return None

    def _normalize_item(self, item: dict[str, Any]) -> RawSignal | None:
        raw_url = (
            item.get("url")
            or item.get("link")
            or item.get("jobUrl")
            or item.get("noteUrl")
            or item.get("extensionUrl")
            or item.get("storeUrl")
            or item.get("appUrl")
            or item.get("sourceUrl")
            or item.get("pageUrl")
        )
        if not raw_url or not str(raw_url).startswith(("http://", "https://")):
            return None

        review_id = item.get("reviewId") or item.get("review_id")
        url_str = str(raw_url).strip()
        if review_id:
            url_str = _append_query_param(url_str, "review_id", str(review_id).strip())

        rating_raw = item.get("rating") if item.get("rating") is not None else item.get("stars")
        if rating_raw is None:
            rating_raw = item.get("score")
        rating_val = self._parse_rating(rating_raw)

        max_star = self.params.get("max_star_rating")
        if max_star is not None and rating_val is not None and rating_val > float(max_star):
            return None

        body_text = str(
            item.get("body")
            or item.get("reviewBody")
            or item.get("reviewText")
            or item.get("text")
            or item.get("description")
            or item.get("content")
            or item.get("what_do_you_dislike")
            or ""
        ).strip()

        min_review_chars = int(self.params.get("min_review_chars", 0))
        if min_review_chars > 0 and len(body_text) < min_review_chars:
            return None

        product_name = (
            item.get("appName")
            or item.get("appHandle")
            or item.get("extensionName")
            or item.get("productName")
            or item.get("extensionId")
            or ""
        )
        base_title = (
            item.get("title")
            or item.get("reviewTitle")
            or item.get("name")
            or item.get("subject")
            or product_name
            or f"{self.platform} item"
        )
        if product_name and rating_val is not None:
            star_label = int(rating_val) if rating_val.is_integer() else rating_val
            title = f"[{self.platform} {star_label}★] {product_name}: {base_title}"
        elif product_name and str(product_name) not in str(base_title):
            title = f"{product_name}: {base_title}"
        else:
            title = str(base_title)

        body_parts = [f"Title: {title}"]
        if product_name:
            body_parts.append(f"Product/Extension: {product_name}")
        if rating_val is not None:
            body_parts.append(f"Rating: {rating_val}")
        if item.get("usingAppFor"):
            body_parts.append(f"Using For: {item['usingAppFor']}")
        ext_version = item.get("version") or item.get("extensionVersion")
        if ext_version:
            body_parts.append(f"Version: {ext_version}")
        if item.get("country"):
            body_parts.append(f"Country: {item['country']}")
        if body_text:
            body_parts.append(body_text)

        budget = item.get("budget") or item.get("price") or item.get("hourlyRate")
        if budget:
            body_parts.append(f"Budget/Price: {budget}")

        dev_reply = item.get("developerReply") if item.get("developerReply") is not None else item.get("developerResponse")
        if isinstance(dev_reply, dict):
            reply_text = dev_reply.get("body") or dev_reply.get("text")
            if reply_text:
                body_parts.append(f"Developer Reply: {reply_text}")
        elif isinstance(dev_reply, str) and dev_reply.strip():
            body_parts.append(f"Developer Reply: {dev_reply.strip()}")

        published_raw = (
            item.get("reviewedAt")
            or item.get("reviewDate")
            or item.get("publishedAt")
            or item.get("updatedDate")
            or item.get("createdAt")
            or item.get("date")
        )
        published_at: datetime
        if isinstance(published_raw, str):
            try:
                published_at = datetime.fromisoformat(published_raw.replace("Z", "+00:00"))
            except ValueError:
                published_at = datetime.now(timezone.utc)
        else:
            published_at = datetime.now(timezone.utc)

        meta: dict[str, Any] = {
            k: item[k]
            for k in (
                "budget",
                "price",
                "rating",
                "stars",
                "likes",
                "comments",
                "proposals",
                "reviewsCount",
                "totalReviewCount",
                "helpfulVotes",
                "helpfulCount",
                "likesCount",
                "usingAppFor",
                "usingAppForDays",
                "appHandle",
                "appName",
                "extensionId",
                "extensionName",
                "extensionVersion",
                "version",
                "country",
            )
            if k in item and item[k] is not None
        }
        if review_id:
            meta["review_id"] = str(review_id)
        if rating_val is not None:
            meta["rating"] = rating_val

        return RawSignal(
            source_platform=self.platform,
            source_name=self.source_name,
            url=url_str,
            title=str(title),
            raw_content=truncate_text(
                "\n\n".join(p for p in body_parts if p),
                self.global_config.max_content_chars,
            ),
            author=(
                item.get("author")
                or item.get("authorName")
                or item.get("reviewerName")
                or item.get("clientName")
                or item.get("userName")
            ),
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

        effective_max = self._effective_max_items()
        actor_input = self._build_actor_input()
        async with httpx.AsyncClient(follow_redirects=True) as client:
            items = await self._run_actor(client, actor_id, actor_input, limit=effective_max)

        signals: list[RawSignal] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            signal = self._normalize_item(item)
            if signal:
                signals.append(signal)
            if len(signals) >= effective_max:
                break
        return signals
