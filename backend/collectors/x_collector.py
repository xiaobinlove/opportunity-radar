from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from collectors.apify_collector import _rotate_targets, _slice_by_cursor
from collectors.base import BaseCollector, RawSignal, truncate_text
from collectors.v2_collectors import _extract_html_summary, _extract_pricing_hints

logger = logging.getLogger(__name__)

_URL_RE = re.compile(r"https?://[^\s\)\]>\"']+", re.IGNORECASE)
_X_REVENUE_RE = re.compile(
    r"(?:\$\s?[0-9][0-9,]*(?:\.[0-9]+)?(?:\s*[kKmM](?![a-zA-Z]))?(?:\s*(?:/\s*(?:mo|month|yr|year|wk|week|day)|per\s+(?:month|year)|mrr|arr|revenue|profit|sales))?|\b[0-9]+(?:\.[0-9]+)?\s*[kKmM]\s*(?:mrr|arr)\b|first\s+paying\s+customer)",
    re.IGNORECASE,
)
_X_IGNORED_DOMAINS = (
    "x.com",
    "twitter.com",
    "pic.twitter.com",
    "twimg.com",
    "youtube.com",
    "youtu.be",
    "instagram.com",
    "tiktok.com",
    "facebook.com",
    "linkedin.com",
    "discord.gg",
    "t.me",
    "reddit.com",
)

DEFAULT_X_SEARCH_QUERIES: tuple[str, ...] = (
    '"MRR" (stripe OR revenue) min_faves:30 -is:retweet lang:en',
    '"$1k MRR" OR "$5k MRR" OR "$10k MRR" min_faves:20 -is:retweet lang:en',
    '"first paying customer" (launched OR built OR SaaS OR site) min_faves:20 -is:retweet lang:en',
    '"my side project" ("per month" OR "/mo" OR "MRR") min_faves:20 -is:retweet lang:en',
    '#buildinpublic (revenue OR MRR OR Stripe OR "paying customers") min_faves:25 -is:retweet lang:en',
    '("directory site" OR "niche site" OR "micro saas") ("/mo" OR "MRR" OR "revenue") min_faves:15 -is:retweet lang:en',
)


def _hash_url(url: str) -> str:
    return hashlib.sha256(url.strip().encode("utf-8")).hexdigest()


def _parse_x_datetime(raw: Any) -> datetime | None:
    if not raw:
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        ts = float(raw)
        if ts > 1e12:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    cleaned = str(raw).strip()
    if not cleaned:
        return None
    try:
        dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    for fmt in ("%a %b %d %H:%M:%S %z %Y", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(cleaned, fmt)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _is_product_url(url: str) -> bool:
    if not url or not url.startswith(("http://", "https://")):
        return False
    host = (urlsplit(url).hostname or "").lower().lstrip("www.")
    if not host or "." not in host:
        return False
    if host == "t.co":
        return False
    return not any(host == dom or host.endswith(f".{dom}") for dom in _X_IGNORED_DOMAINS)


def _extract_tweet_urls(item: dict[str, Any], text: str) -> tuple[list[str], list[str]]:
    """返回 (已展开的产品URL列表, 待解析的 t.co 短链列表)。"""
    product_urls: list[str] = []
    short_urls: list[str] = []
    seen: set[str] = set()

    def _consider(raw: str) -> None:
        cleaned = (raw or "").strip().rstrip(".,;:!?)\"'")
        if not cleaned.startswith(("http://", "https://")) or cleaned in seen:
            return
        seen.add(cleaned)
        host = (urlsplit(cleaned).hostname or "").lower()
        if host == "t.co":
            short_urls.append(cleaned)
        elif _is_product_url(cleaned):
            product_urls.append(cleaned)

    entities = item.get("entities") if isinstance(item.get("entities"), dict) else {}
    for u in entities.get("urls") or []:
        if isinstance(u, dict):
            _consider(str(u.get("expanded_url") or u.get("expandedUrl") or u.get("url") or ""))
        elif isinstance(u, str):
            _consider(u)

    for key in ("urls", "links", "externalUrls"):
        val = item.get(key)
        if isinstance(val, list):
            for u in val:
                if isinstance(u, dict):
                    _consider(str(u.get("expanded_url") or u.get("expandedUrl") or u.get("url") or ""))
                elif isinstance(u, str):
                    _consider(u)

    for m in _URL_RE.findall(text or ""):
        _consider(m)

    return product_urls[:3], short_urls[:3]


def _extract_revenue_hints(text: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for raw in _X_REVENUE_RE.findall(text or ""):
        cleaned = re.sub(r"\s+", " ", raw).strip()
        low = cleaned.lower()
        if cleaned and low not in seen:
            seen.add(low)
            found.append(cleaned)
            if len(found) >= 5:
                break
    return found


class XBuildInPublicCollector(BaseCollector):
    """P1 (v2.3) X / Twitter #buildinpublic 网页收入信号采集器：
    - 默认走 Apify Tweet Scraper（复用已有 APIFY_API_TOKEN，低成本约 $3/月），也支持配置 X_BEARER_TOKEN 走官方 API v2；
    - 轮换高信噪比 MRR/Stripe/收入关键词搜索与关注开发者名单；
    - 自动抽出推文中的产品 URL（含 t.co 跳转展开），回抓官网首页与定价页摘要，供 Enricher 交叉核验 CrUX 流量与真实付费墙。
    """

    DEFAULT_APIFY_ACTOR = "apidojo/tweet-scraper"
    OFFICIAL_SEARCH_URL = "https://api.x.com/2/tweets/search/recent"

    def _effective_max_items(self) -> int:
        global_cap = int(self.global_config.max_items_per_source)
        hard_cap = int(self.params.get("hard_max_items", 25))
        return max(1, min(global_cap, hard_cap))

    def _select_queries(self, *, ordinal: int | None = None) -> list[str]:
        raw_queries = [
            str(q).strip()
            for q in (self.params.get("search_queries") or DEFAULT_X_SEARCH_QUERIES)
            if str(q).strip()
        ]
        watched_handles = [
            str(h).strip().lstrip("@")
            for h in (self.params.get("watched_handles") or [])
            if str(h).strip()
        ]
        # 若配置了博主观察名单，拼成 1 条定向收入查询一起参与轮换
        if watched_handles:
            chunk = watched_handles[:12]
            handles_clause = " OR ".join(f"from:{h}" for h in chunk)
            raw_queries.append(
                f"({handles_clause}) (MRR OR revenue OR stripe OR launched OR customers OR \"$1\" OR \"$5\" OR \"$10\") -is:retweet"
            )

        batch_size = max(1, int(self.params.get("rotation_batch_size", 2)))
        adaptive = self.params.get("_adaptive") if isinstance(self.params.get("_adaptive"), dict) else {}
        if ordinal is None and adaptive.get("rotation_cursor") is not None:
            try:
                cursor = int(adaptive["rotation_cursor"])
                return _slice_by_cursor(raw_queries, batch_size, cursor)
            except (TypeError, ValueError):
                pass
        day_ord = ordinal if ordinal is not None else datetime.now(timezone.utc).toordinal()
        return _rotate_targets(raw_queries, batch_size, day_ord)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type((httpx.HTTPError, httpx.TimeoutException)),
        reraise=True,
    )
    async def _fetch_via_apify(
        self, client: httpx.AsyncClient, queries: list[str], max_items: int
    ) -> list[dict[str, Any]]:
        actor_id = str(self.params.get("apify_actor") or self.DEFAULT_APIFY_ACTOR).strip()
        normalized_actor = actor_id.replace("/", "~")
        url = f"https://api.apify.com/v2/acts/{normalized_actor}/run-sync-get-dataset-items"
        actor_input: dict[str, Any] = {
            "searchTerms": queries,
            "maxItems": max_items,
            "sort": str(self.params.get("sort", "Top")),
            "tweetLanguage": str(self.params.get("language", "en")),
        }
        extra = self.params.get("actor_input")
        if isinstance(extra, dict):
            for k, v in extra.items():
                if k not in ("searchTerms", "maxItems"):
                    actor_input[k] = v

        resp = await client.post(
            url,
            params={"limit": max_items},
            headers={"Authorization": f"Bearer {self.settings.apify_api_token}"},
            json=actor_input,
            timeout=120.0,
        )
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, list) else []

    async def _fetch_via_official_api(
        self, client: httpx.AsyncClient, queries: list[str], max_items: int
    ) -> list[dict[str, Any]]:
        token = (self.settings.x_bearer_token or "").strip()
        if not token:
            return []
        per_query = max(10, min(50, max_items // max(1, len(queries))))
        items: list[dict[str, Any]] = []
        headers = {"Authorization": f"Bearer {token}"}
        for query in queries:
            # 官方 v2 Recent Search 不支持 min_faves 操作符，移除之避免 400
            clean_query = re.sub(r"\bmin_faves:\d+\b", "", query).strip()
            try:
                resp = await client.get(
                    self.OFFICIAL_SEARCH_URL,
                    headers=headers,
                    params={
                        "query": clean_query,
                        "max_results": per_query,
                        "tweet.fields": "created_at,public_metrics,entities,author_id",
                        "expansions": "author_id",
                        "user.fields": "username,name,public_metrics",
                    },
                    timeout=20.0,
                )
                resp.raise_for_status()
                payload = resp.json()
                users_by_id = {
                    str(u.get("id")): u
                    for u in ((payload.get("includes") or {}).get("users") or [])
                    if isinstance(u, dict) and u.get("id")
                }
                for tw in payload.get("data") or []:
                    if not isinstance(tw, dict):
                        continue
                    user = users_by_id.get(str(tw.get("author_id") or "")) or {}
                    metrics = tw.get("public_metrics") or {}
                    user_metrics = user.get("public_metrics") or {}
                    handle = str(user.get("username") or "").strip()
                    tid = str(tw.get("id") or "").strip()
                    items.append(
                        {
                            "id": tid,
                            "url": f"https://x.com/{handle}/status/{tid}" if handle and tid else f"https://x.com/i/web/status/{tid}",
                            "text": str(tw.get("text") or ""),
                            "createdAt": tw.get("created_at"),
                            "likeCount": int(metrics.get("like_count") or 0),
                            "retweetCount": int(metrics.get("retweet_count") or 0),
                            "replyCount": int(metrics.get("reply_count") or 0),
                            "viewCount": int(metrics.get("impression_count") or 0),
                            "entities": tw.get("entities") or {},
                            "author": {
                                "userName": handle,
                                "name": user.get("name") or handle,
                                "followers": int(user_metrics.get("followers_count") or 0),
                            },
                        }
                    )
            except Exception as exc:
                logger.warning("X 官方 API 检索失败 (%s): %s", clean_query[:60], exc)
        return items

    async def _resolve_and_enrich_product(
        self,
        client: httpx.AsyncClient,
        product_urls: list[str],
        short_urls: list[str],
    ) -> tuple[str, str, list[str]]:
        """解析 t.co 短链并回抓产品官网摘要与定价线索。"""
        resolved_urls = list(product_urls)
        if not resolved_urls and short_urls:
            for s_url in short_urls[:2]:
                try:
                    r_head = await client.get(s_url, timeout=6.0, follow_redirects=True)
                    final_url = str(r_head.url)
                    if _is_product_url(final_url) and final_url not in resolved_urls:
                        resolved_urls.append(final_url)
                        break
                except Exception:
                    continue

        if not resolved_urls:
            return "", "", []

        website = resolved_urls[0]
        summary = ""
        pricing_hints: list[str] = []
        web_headers = {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
        }
        try:
            r_home = await client.get(website, headers=web_headers, timeout=6.0)
            if r_home.status_code == 200 and "text/html" in (r_home.headers.get("content-type") or "").lower():
                summary = _extract_html_summary(r_home.text, max_chars=700)
                pricing_hints = _extract_pricing_hints(r_home.text, max_items=4)
        except Exception:
            pass

        if not pricing_hints:
            try:
                p_url = urljoin(website.rstrip("/") + "/", "pricing")
                r_price = await client.get(p_url, headers=web_headers, timeout=5.0)
                if r_price.status_code == 200 and "text/html" in (r_price.headers.get("content-type") or "").lower():
                    pricing_hints = _extract_pricing_hints(r_price.text, max_items=4)
            except Exception:
                pass

        return website, summary, pricing_hints

    async def collect(self) -> list[RawSignal]:
        provider = str(self.params.get("provider") or "apify").strip().lower()
        effective_max = self._effective_max_items()
        min_likes = int(self.params.get("min_likes", 10))
        min_text_chars = int(self.params.get("min_text_chars", 50))
        url_enrich_limit = max(0, int(self.params.get("url_enrich_limit", 10)))
        queries = self._select_queries()
        if not queries:
            return []

        use_official = provider == "official_api" or (
            provider == "auto" and bool(self.settings.x_bearer_token.strip()) and not bool(self.settings.apify_api_token.strip())
        )
        if use_official and not self.settings.x_bearer_token.strip():
            logger.info("未配置 X_BEARER_TOKEN，跳过 X 数据源 %s。", self.source_name)
            return []
        if not use_official and not self.settings.apify_api_token.strip():
            logger.info("未配置 APIFY_API_TOKEN，跳过 X 数据源 %s。", self.source_name)
            return []

        async with httpx.AsyncClient(follow_redirects=True) as client:
            if use_official:
                raw_items = await self._fetch_via_official_api(client, queries, effective_max)
            else:
                raw_items = await self._fetch_via_apify(client, queries, effective_max)

            # 预过滤有效推文并去重
            parsed_tweets: list[dict[str, Any]] = []
            seen_tweet_urls: set[str] = set()
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                if item.get("isRetweet") or str(item.get("text") or "").strip().startswith("RT @"):
                    continue
                text = str(item.get("fullText") or item.get("text") or "").strip()
                if len(text) < min_text_chars:
                    continue
                likes = int(item.get("likeCount") or item.get("likes") or item.get("favorite_count") or 0)
                if likes < min_likes:
                    continue

                author_obj = item.get("author") if isinstance(item.get("author"), dict) else {}
                handle = str(
                    author_obj.get("userName")
                    or author_obj.get("username")
                    or item.get("authorUserName")
                    or item.get("username")
                    or ""
                ).strip().lstrip("@")
                author_name = str(author_obj.get("name") or handle or "unknown").strip()
                author_followers = author_obj.get("followers") or author_obj.get("followersCount")
                tid = str(item.get("id") or item.get("tweetId") or "").strip()
                tweet_url = str(item.get("url") or item.get("twitterUrl") or "").strip()
                if not tweet_url.startswith(("http://", "https://")) and tid:
                    tweet_url = f"https://x.com/{handle}/status/{tid}" if handle else f"https://x.com/i/web/status/{tid}"
                if not tweet_url.startswith(("http://", "https://")) or tweet_url in seen_tweet_urls:
                    continue

                rev_hints = _extract_revenue_hints(text)
                product_urls, short_urls = _extract_tweet_urls(item, text)
                if not rev_hints and not product_urls:
                    continue

                seen_tweet_urls.add(tweet_url)
                parsed_tweets.append(
                    {
                        "url": tweet_url,
                        "text": text,
                        "likes": likes,
                        "retweets": int(item.get("retweetCount") or item.get("retweets") or 0),
                        "replies": int(item.get("replyCount") or item.get("replies") or 0),
                        "views": int(item.get("viewCount") or item.get("views") or 0),
                        "handle": handle,
                        "author_name": author_name,
                        "author_followers": int(author_followers) if isinstance(author_followers, (int, float)) else None,
                        "published_at": _parse_x_datetime(item.get("createdAt") or item.get("created_at")),
                        "revenue_hints": rev_hints,
                        "product_urls": product_urls,
                        "short_urls": short_urls,
                    }
                )

            if not parsed_tweets:
                return []

            existing_hashes = (
                self.existing_hash_lookup([_hash_url(t["url"]) for t in parsed_tweets])
                if self.existing_hash_lookup
                else set()
            )
            fresh_tweets = [t for t in parsed_tweets if _hash_url(t["url"]) not in existing_hashes]
            # 优先保留带产品 URL 与更高点赞的推文
            fresh_tweets.sort(
                key=lambda t: (1 if (t["product_urls"] or t["short_urls"]) else 0, t["likes"]),
                reverse=True,
            )
            fresh_tweets = fresh_tweets[:effective_max]

            sem = asyncio.Semaphore(4)

            async def _enrich_one(idx: int, tw: dict[str, Any]) -> tuple[str, str, list[str]]:
                if idx >= url_enrich_limit:
                    return (tw["product_urls"][0] if tw["product_urls"] else ""), "", []
                async with sem:
                    return await self._resolve_and_enrich_product(
                        client, tw["product_urls"], tw["short_urls"]
                    )

            enriched_results = await asyncio.gather(
                *(_enrich_one(i, tw) for i, tw in enumerate(fresh_tweets))
            )

        signals: list[RawSignal] = []
        for tw, (website, site_summary, pricing_hints) in zip(fresh_tweets, enriched_results):
            handle_label = f"@{tw['handle']}" if tw["handle"] else tw["author_name"]
            rev_prefix = f" ({tw['revenue_hints'][0]})" if tw["revenue_hints"] else ""
            first_line = next((ln.strip() for ln in tw["text"].splitlines() if ln.strip()), tw["text"][:80])
            title = f"[X {handle_label}{rev_prefix}] {first_line[:110]}"

            lines = [
                f"X 推文作者: {tw['author_name']} ({handle_label})",
                f"原推文链接: {tw['url']}",
                f"互动热度: {tw['likes']} likes | {tw['retweets']} retweets | {tw['replies']} replies"
                + (f" | {tw['views']:,} views" if tw["views"] else ""),
                "证据等级: self_reported_revenue（X/Twitter #buildinpublic 独立开发者自述收入与上线动态，盈利维度上限 26 分，已提取产品外链供官网定价页与 CrUX 交叉验证）",
            ]
            if tw["author_followers"] is not None:
                warn = "（注意：博主粉丝较高，需评估冷启动是否依赖个人大V流量）" if tw["author_followers"] >= 20000 else ""
                lines.append(f"博主粉丝数: {tw['author_followers']:,}{warn}")
            if tw["revenue_hints"]:
                lines.append(f"推文收入线索: {' | '.join(tw['revenue_hints'])}")
            if website:
                lines.append(f"提取产品官网: {website}")
            if pricing_hints:
                lines.append(f"官网定价线索: {' | '.join(pricing_hints)}")
            lines.append(f"\n推文原文:\n{tw['text']}")
            if site_summary:
                lines.append(f"\n产品官网摘要:\n{site_summary}")

            meta: dict[str, Any] = {
                "evidence_level": "self_reported_revenue",
                "evidence_subtype": "self_reported_revenue",
                "revenue_channel": "web",
                "likes": tw["likes"],
                "retweets": tw["retweets"],
                "replies": tw["replies"],
                "views": tw["views"],
                "author_handle": tw["handle"] or None,
                "author_followers": tw["author_followers"],
                "revenue_hints": tw["revenue_hints"],
                "pricing_hints": pricing_hints,
                "provider": "x_official_api" if use_official else "apify_tweet_scraper",
            }
            if website:
                meta["website"] = website

            signals.append(
                RawSignal(
                    source_platform="x_buildinpublic",
                    source_name=self.source_name,
                    url=tw["url"],
                    title=title[:500],
                    raw_content=truncate_text("\n".join(lines), self.global_config.max_content_chars),
                    author=handle_label,
                    engagement_meta=meta,
                    published_at=tw["published_at"] or datetime.now(timezone.utc),
                )
            )
        return signals
