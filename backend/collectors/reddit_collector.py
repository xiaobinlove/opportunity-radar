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
IGNORED_COMMENT_AUTHORS = {"automoderator", "[deleted]"}
HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
HTML_TAG_RE = re.compile(r"<[^>]+>")
MARKDOWN_BADGE_RE = re.compile(r"\[!\[[^\]]*\]\([^)]+\)\]\([^)]+\)|!\[[^\]]*\]\([^)]+\)")
EXTERNAL_URL_RE = re.compile(r"https?://[^\s\)\]>\"']+", re.IGNORECASE)
REVENUE_HINT_RE = re.compile(
    r"(?:\$\s?[0-9][0-9,]*(?:\.[0-9]+)?(?:\s*[kKmM](?![a-zA-Z]))?(?:\s*(?:/\s*(?:mo|month|yr|year|wk|week)|per\s+(?:month|year)|mrr|arr|revenue|profit))?|\b[0-9]+(?:\.[0-9]+)?\s*[kKmM]\s*(?:mrr|arr)\b)",
    re.IGNORECASE,
)
IGNORED_PRODUCT_DOMAINS = (
    "reddit.com",
    "redd.it",
    "imgur.com",
    "i.redd.it",
    "v.redd.it",
    "youtube.com",
    "youtu.be",
    "x.com",
    "twitter.com",
    "t.co",
    "wikipedia.org",
    "github.com",
    "medium.com",
    "linkedin.com",
)


def _extract_product_urls(text: str, extra_url: str = "") -> list[str]:
    candidates: list[str] = []
    if extra_url and extra_url.startswith(("http://", "https://")):
        candidates.append(extra_url.strip())
    for m in EXTERNAL_URL_RE.findall(text or ""):
        candidates.append(m.rstrip(".,;:!?)\"'"))
    found: list[str] = []
    seen: set[str] = set()
    for raw in candidates:
        low = raw.lower()
        if any(dom in low for dom in IGNORED_PRODUCT_DOMAINS):
            continue
        if raw not in seen:
            seen.add(raw)
            found.append(raw)
            if len(found) >= 3:
                break
    return found


def _extract_revenue_hints(text: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for m in REVENUE_HINT_RE.findall(text or ""):
        cleaned = re.sub(r"\s+", " ", m).strip()
        low = cleaned.lower()
        if not cleaned or low in seen:
            continue
        seen.add(low)
        found.append(cleaned)
        if len(found) >= 5:
            break
    return found


class RedditCollector(BaseCollector):
    """Tier A：基于 Arctic Shift 公开 API 的免 Key Reddit 痛点采集器（支持 Top 评论区下钻）。"""

    def _derive_comments_api_url(self) -> str:
        base = self.settings.reddit_api_base_url.strip()
        if "/api/posts/search" in base:
            return base.replace("/api/posts/search", "/api/comments/tree")
        return "https://arctic-shift.photon-reddit.com/api/comments/tree"

    @staticmethod
    def _extract_top_comments(
        payload: Any, limit: int = 10, max_comment_chars: int = 400
    ) -> list[dict[str, Any]]:
        """递归展平 Arctic Shift 评论树，过滤无效评论并按 score 降序取 Top N。"""
        raw_nodes: list[Any]
        if isinstance(payload, dict):
            data = payload.get("data")
            if isinstance(data, list):
                raw_nodes = data
            elif isinstance(data, dict) and isinstance(data.get("children"), list):
                raw_nodes = data["children"]
            else:
                raw_nodes = []
        elif isinstance(payload, list):
            raw_nodes = payload
        else:
            raw_nodes = []

        flattened: list[dict[str, Any]] = []

        def _walk(nodes: list[Any]) -> None:
            for node in nodes:
                if not isinstance(node, dict):
                    continue
                obj = node.get("data") if isinstance(node.get("data"), dict) and "body" not in node else node
                if not isinstance(obj, dict):
                    continue

                body = (obj.get("body") or "").strip()
                author = (obj.get("author") or "").strip()
                if (
                    body
                    and body.lower() not in REMOVED_CONTENT_MARKERS
                    and author.lower() not in IGNORED_COMMENT_AUTHORS
                ):
                    try:
                        score = int(obj.get("score") or 0)
                    except (TypeError, ValueError):
                        score = 0
                    flattened.append(
                        {
                            "author": author or "unknown",
                            "score": score,
                            "body": truncate_text(re.sub(r"\s+", " ", body), max_comment_chars),
                        }
                    )

                replies = obj.get("replies")
                if isinstance(replies, list):
                    _walk(replies)
                elif isinstance(replies, dict):
                    rep_data = replies.get("data")
                    if isinstance(rep_data, dict) and isinstance(rep_data.get("children"), list):
                        _walk(rep_data["children"])
                    elif isinstance(replies.get("children"), list):
                        _walk(replies["children"])

        _walk(raw_nodes)
        flattened.sort(key=lambda c: c["score"], reverse=True)
        return flattened[:limit]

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

    @retry(
        stop=stop_after_attempt(2),
        wait=wait_exponential(multiplier=1, min=1, max=4),
        retry=retry_if_exception_type((httpx.HTTPError, httpx.TimeoutException)),
        reraise=True,
    )
    async def _fetch_post_comments(
        self,
        client: httpx.AsyncClient,
        post_id: str,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        comments_url = self._derive_comments_api_url()
        link_id = post_id if post_id.startswith("t3_") else f"t3_{post_id}"
        resp = await client.get(
            comments_url,
            params={"link_id": link_id, "limit": max(limit * 3, 30)},
            headers={"User-Agent": self.settings.reddit_user_agent},
            timeout=20.0,
        )
        resp.raise_for_status()
        return self._extract_top_comments(resp.json(), limit=limit)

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

        evidence_level = str(self.params.get("evidence_level") or "").strip()
        require_revenue_hint = bool(self.params.get("require_revenue_hint", False))
        revenue_hints = _extract_revenue_hints(combined_text)
        if require_revenue_hint and not revenue_hints:
            return None

        post_ext_url = str(post.get("url") or "").strip()
        product_urls = _extract_product_urls(combined_text, extra_url=post_ext_url)

        header_lines = [f"Title: {title}", f"Subreddit: r/{subreddit}"]
        if evidence_level == "self_reported_revenue":
            header_lines.append(
                "证据等级: self_reported_revenue（Reddit 社区自述收入/变现复盘帖，盈利维度上限 26 分，建议结合官网/定价页与 CrUX 流量交叉验证）"
            )
        if revenue_hints:
            header_lines.append(f"自述收入线索: {' | '.join(revenue_hints)}")
        if product_urls:
            header_lines.append(f"文中外链产品/站点: {' | '.join(product_urls)}")

        content = "\n".join(header_lines) + f"\n\n{selftext or '(no body text)'}"
        meta: dict[str, Any] = {
            "subreddit": subreddit,
            "post_id": post_id,
            "score_snapshot": int(post.get("score") or 0),
            "comments_snapshot": int(post.get("num_comments") or 0),
            "provider": "arctic_shift",
        }
        if evidence_level:
            meta["evidence_level"] = evidence_level
            meta["evidence_subtype"] = evidence_level
        if revenue_hints:
            meta["revenue_hints"] = revenue_hints
        if product_urls:
            meta["website"] = product_urls[0]
            meta["extracted_urls"] = product_urls

        return RawSignal(
            source_platform=self.platform or "reddit",
            source_name=self.source_name,
            url=url,
            title=title,
            raw_content=truncate_text(content, self.global_config.max_content_chars),
            author=post.get("author"),
            engagement_meta=meta,
            published_at=published_at,
        )

    async def _enrich_with_comments(
        self,
        client: httpx.AsyncClient,
        signals: list[RawSignal],
        top_comments_limit: int,
        max_comment_posts: int,
    ) -> None:
        enriched = 0
        for sig in signals:
            if enriched >= max_comment_posts:
                break
            post_id = str(sig.engagement_meta.get("post_id") or "").strip()
            if not post_id:
                continue
            if enriched > 0:
                await asyncio.sleep(0.3)
            try:
                top_comments = await self._fetch_post_comments(client, post_id, top_comments_limit)
            except Exception as exc:
                logger.warning("抓取 Reddit 帖子 %s 评论失败（保留主贴继续）: %s", post_id, exc)
                continue

            sig.engagement_meta["comments_fetched"] = len(top_comments)
            if top_comments:
                comment_lines = [
                    f"{idx}. [score={c['score']} | u/{c['author']}] {c['body']}"
                    for idx, c in enumerate(top_comments, start=1)
                ]
                combined = f"{sig.raw_content}\n\n--- Top Comments ---\n" + "\n".join(comment_lines)
                sig.raw_content = truncate_text(combined, self.global_config.max_content_chars)
            enriched += 1

    async def collect(self) -> list[RawSignal]:
        subreddits: list[str] = self.params.get("subreddits") or []
        keywords: list[str] = [k.lower() for k in (self.params.get("query_keywords") or [])]
        min_content_chars: int = int(self.params.get("min_content_chars", 80))
        per_sub_limit: int = int(self.params.get("per_subreddit_limit", 100))
        fetch_comments: bool = bool(self.params.get("fetch_comments", True))
        top_comments_limit: int = int(self.params.get("top_comments_limit", 10))
        max_comment_posts: int = int(self.params.get("max_comment_posts", 20))
        max_items: int = int(self.params.get("max_items") or self.global_config.max_items_per_source)
        lookback_hours = int(self.params.get("lookback_hours") or self.global_config.lookback_hours)

        cutoff = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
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
                        break
                if len(signals) >= max_items:
                    break

            if fetch_comments and signals:
                await self._enrich_with_comments(
                    client,
                    signals,
                    top_comments_limit=top_comments_limit,
                    max_comment_posts=max_comment_posts,
                )

        return signals


class GitHubTrendingCollector(BaseCollector):
    """Tier A：GitHub Trending 开源项目采集器（支持 README 摘要补充）。"""

    @staticmethod
    def _clean_readme_text(markdown: str, max_chars: int = 2000) -> str:
        text = HTML_COMMENT_RE.sub("", markdown or "")
        text = MARKDOWN_BADGE_RE.sub("", text)
        text = HTML_TAG_RE.sub(" ", text)
        lines = [line.strip() for line in text.splitlines()]
        cleaned = "\n".join(line for line in lines if line)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
        return truncate_text(cleaned, max_chars)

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

    async def _fetch_repo_readme(
        self, client: httpx.AsyncClient, repo_name: str, max_chars: int = 2000
    ) -> str:
        for filename in ("README.md", "readme.md"):
            raw_url = f"https://raw.githubusercontent.com/{repo_name}/HEAD/{filename}"
            try:
                resp = await client.get(
                    raw_url,
                    headers={"User-Agent": "Mozilla/5.0 (compatible; OpportunityRadar/0.1)"},
                    timeout=10.0,
                )
                if resp.status_code == 200 and resp.text.strip():
                    return self._clean_readme_text(resp.text, max_chars=max_chars)
            except Exception as exc:
                logger.debug("拉取 %s %s 失败: %s", repo_name, filename, exc)
        return ""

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
        fetch_readme: bool = bool(self.params.get("fetch_readme", True))
        readme_max_chars: int = int(self.params.get("readme_max_chars", 2000))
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
                    readme_summary = ""
                    if fetch_readme:
                        readme_summary = await self._fetch_repo_readme(
                            client, repo["repo_name"], max_chars=readme_max_chars
                        )

                    content = (
                        f"GitHub Trending Repository: {repo['repo_name']}\n"
                        f"Language: {repo['language']}\n"
                        f"Total Stars: {repo['total_stars']} | Stars ({since}): +{repo['stars_today']}\n"
                        f"Description: {repo['description'] or '(no description)'}\n"
                        f"URL: {repo['url']}"
                    )
                    if readme_summary:
                        content += f"\n\n--- README Summary ---\n{readme_summary}"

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
                                "has_readme": bool(readme_summary),
                            },
                            published_at=now,
                        )
                    )
                    if len(signals) >= max_items:
                        return signals

        return signals
