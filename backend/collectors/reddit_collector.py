from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from bs4 import BeautifulSoup
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from collectors.base import BaseCollector, RawSignal, truncate_text

logger = logging.getLogger(__name__)

REMOVED_CONTENT_MARKERS = {"[removed]", "[deleted]"}


class RedditCollector(BaseCollector):
    """Tier A：基于 Arctic Shift 公开 API 的免 Key Reddit 痛点采集器。

    说明：Reddit 已于 2026-10-31 停止旧版公开 Data API 新申请，且匿名直连 .json/.rss
    易受 403/429 拦截。本采集器默认通过 Arctic Shift 公开镜像检索 API 拉取近 N 小时
    帖子，再结合关键词与正文长度过滤后交由阶段 1 LLM 去噪。如需抓取实时点赞数或评论区，
    可在 sources.yaml 中将 collector 切换为 apify 并指定 Reddit Scraper Actor。
    """

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type((httpx.HTTPError, httpx.TimeoutException)),
        reraise=True,
    )
    async def _fetch_subreddit_posts(
        self,
        client: httpx.AsyncClient,
        subreddit: str,
        after_ts: int,
        limit: int,
    ) -> list[dict[str, Any]]:
        api_url = self.settings.reddit_api_base_url
        resp = await client.get(
            api_url,
            params={
                "subreddit": subreddit,
                "after": after_ts,
                "limit": min(max(limit, 1), 100),
                "sort": "desc",
            },
            headers={"User-Agent": self.settings.reddit_user_agent},
            timeout=25.0,
        )
        resp.raise_for_status()
        payload = resp.json()
        data = payload.get("data")
        return data if isinstance(data, list) else []

    def _parse_post_to_signal(
        self,
        post: dict[str, Any],
        subreddit: str,
        keywords: list[str],
        min_content_chars: int,
        cutoff: datetime,
    ) -> RawSignal | None:
        if post.get("stickied") or post.get("over_18"):
            return None

        title = (post.get("title") or "").strip()
        selftext = (post.get("selftext") or "").strip()
        if not title:
            return None
        if selftext.lower() in REMOVED_CONTENT_MARKERS:
            return None

        combined_text = f"{title}\n{selftext}".strip()
        if len(combined_text) < min_content_chars:
            return None

        created_utc = post.get("created_utc")
        published_at = (
            datetime.fromtimestamp(float(created_utc), tz=timezone.utc)
            if created_utc
            else None
        )
        if published_at and published_at < cutoff:
            return None

        combined_lower = combined_text.lower()
        if keywords and not any(kw in combined_lower for kw in keywords):
            return None

        permalink = (post.get("permalink") or "").strip()
        post_id = (post.get("id") or "").strip()
        if permalink:
            url = (
                permalink
                if permalink.startswith(("http://", "https://"))
                else f"https://www.reddit.com{permalink}"
            )
        elif post_id:
            url = f"https://www.reddit.com/r/{subreddit}/comments/{post_id}/"
        else:
            url = (post.get("url") or "").strip()

        if not url or not url.startswith(("http://", "https://")):
            return None

        content = f"Title: {title}\nSubreddit: r/{subreddit}\n\n{selftext or '(no body text)'}"
        return RawSignal(
            source_platform="reddit",
            source_name=self.source_name,
            url=url,
            title=title,
            raw_content=truncate_text(content, self.global_config.max_content_chars),
            author=post.get("author"),
            engagement_meta={
                "subreddit": subreddit,
                "score_snapshot": int(post.get("score") or 0),
                "comments_snapshot": int(post.get("num_comments") or 0),
                "provider": "arctic_shift",
            },
            published_at=published_at,
        )

    async def collect(self) -> list[RawSignal]:
        subreddits: list[str] = self.params.get("subreddits") or []
        keywords: list[str] = [k.lower() for k in (self.params.get("query_keywords") or [])]
        min_content_chars: int = int(self.params.get("min_content_chars", 80))
        per_sub_limit: int = int(self.params.get("per_subreddit_limit", 100))
        max_items: int = self.global_config.max_items_per_source

        cutoff = datetime.now(timezone.utc) - timedelta(hours=self.global_config.lookback_hours)
        after_ts = int(cutoff.timestamp())

        signals: list[RawSignal] = []
        seen_urls: set[str] = set()

        async with httpx.AsyncClient(follow_redirects=True) as client:
            for idx, sub in enumerate(subreddits):
                if idx > 0:
                    await asyncio.sleep(0.5)
                try:
                    posts = await self._fetch_subreddit_posts(client, sub, after_ts, per_sub_limit)
                except Exception as exc:
                    logger.warning("通过 Arctic Shift 抓取 r/%s 失败，跳过该板块: %s", sub, exc)
                    continue

                for post in posts:
                    if not isinstance(post, dict):
                        continue
                    signal = self._parse_post_to_signal(
                        post=post,
                        subreddit=sub,
                        keywords=keywords,
                        min_content_chars=min_content_chars,
                        cutoff=cutoff,
                    )
                    if not signal:
                        continue
                    url_str = str(signal.url)
                    if url_str in seen_urls:
                        continue
                    seen_urls.add(url_str)
                    signals.append(signal)
                    if len(signals) >= max_items:
                        return signals

        return signals


class GitHubTrendingCollector(BaseCollector):
    """Tier A：GitHub Trending 开源项目采集器。"""

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type((httpx.HTTPError, httpx.TimeoutException)),
        reraise=True,
    )
    async def _fetch_trending_html(
        self, client: httpx.AsyncClient, language: str, since: str
    ) -> str:
        lang_segment = f"/{language}" if language else ""
        url = f"https://github.com/trending{lang_segment}"
        resp = await client.get(
            url,
            params={"since": since},
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; OpportunityRadar/0.1)",
                "Accept-Language": "en-US,en;q=0.9",
            },
            timeout=20.0,
        )
        resp.raise_for_status()
        return resp.text

    @staticmethod
    def _parse_int(text: str) -> int:
        digits = re.sub(r"[^\d]", "", text or "")
        return int(digits) if digits else 0

    def _parse_trending_page(self, html: str, language: str) -> list[dict[str, Any]]:
        soup = BeautifulSoup(html, "html.parser")
        repos: list[dict[str, Any]] = []
        for article in soup.select("article.Box-row"):
            link = article.select_one("h2 a")
            if not link or not link.get("href"):
                continue
            repo_path = link["href"].strip()
            repo_name = repo_path.lstrip("/")
            repo_url = f"https://github.com{repo_path}"

            desc_el = article.select_one("p")
            description = desc_el.get_text(" ", strip=True) if desc_el else ""

            lang_el = article.select_one('[itemprop="programmingLanguage"]')
            detected_lang = lang_el.get_text(strip=True) if lang_el else (language or "unknown")

            total_stars = 0
            star_link = article.select_one(f'a[href="{repo_path}/stargazers"]')
            if star_link:
                total_stars = self._parse_int(star_link.get_text(strip=True))

            stars_today = 0
            today_span = article.select_one("span.d-inline-block.float-sm-right")
            if today_span:
                stars_today = self._parse_int(today_span.get_text(strip=True))

            repos.append(
                {
                    "repo_name": repo_name,
                    "url": repo_url,
                    "description": description,
                    "language": detected_lang,
                    "total_stars": total_stars,
                    "stars_today": stars_today,
                }
            )
        return repos

    async def collect(self) -> list[RawSignal]:
        since: str = self.params.get("since", "daily")
        languages: list[str] = self.params.get("languages") or [""]
        focus_topics: list[str] = [t.lower() for t in (self.params.get("focus_topics") or [])]
        min_stars_today: int = int(self.params.get("min_stars_today", 80))
        max_items: int = self.global_config.max_items_per_source

        signals: list[RawSignal] = []
        seen_urls: set[str] = set()
        now = datetime.now(timezone.utc)

        async with httpx.AsyncClient(follow_redirects=True) as client:
            for lang in languages:
                try:
                    html = await self._fetch_trending_html(client, lang, since)
                except Exception as exc:
                    logger.warning("抓取 GitHub Trending (%s) 失败: %s", lang or "all", exc)
                    continue

                for repo in self._parse_trending_page(html, lang):
                    if repo["url"] in seen_urls:
                        continue
                    if repo["stars_today"] < min_stars_today:
                        continue

                    haystack = f"{repo['repo_name']} {repo['description']}".lower()
                    if focus_topics and not any(topic in haystack for topic in focus_topics):
                        continue

                    seen_urls.add(repo["url"])
                    content = (
                        f"GitHub Trending Repository: {repo['repo_name']}\n"
                        f"Language: {repo['language']}\n"
                        f"Total Stars: {repo['total_stars']} | Stars ({since}): +{repo['stars_today']}\n"
                        f"Description: {repo['description'] or '(no description)'}\n"
                        f"URL: {repo['url']}"
                    )
                    signals.append(
                        RawSignal(
                            source_platform="github",
                            source_name=self.source_name,
                            url=repo["url"],
                            title=f"[GitHub Trending] {repo['repo_name']} (+{repo['stars_today']} stars)",
                            raw_content=truncate_text(content, self.global_config.max_content_chars),
                            author=repo["repo_name"].split("/")[0] if "/" in repo["repo_name"] else None,
                            engagement_meta={
                                "language": repo["language"],
                                "total_stars": repo["total_stars"],
                                "stars_today": repo["stars_today"],
                                "since": since,
                            },
                            published_at=now,
                        )
                    )
                    if len(signals) >= max_items:
                        return signals

        return signals
