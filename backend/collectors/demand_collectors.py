from __future__ import annotations

import html
import logging
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from bs4 import BeautifulSoup
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from collectors.base import BaseCollector, RawSignal, truncate_text
from db.repository import compute_url_hash

logger = logging.getLogger(__name__)

RSS_CONTENT_NS = "{http://purl.org/rss/1.0/modules/content/}"
DC_NS = "{http://purl.org/dc/elements/1.1/}"


def _clean_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    soup = BeautifulSoup(html.unescape(raw_html), "html.parser")
    return soup.get_text("\n", strip=True)


def _parse_iso_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    cleaned = raw.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(cleaned)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _parse_rfc822_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = parsedate_to_datetime(raw.strip())
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return _parse_iso_dt(raw)


class StackExchangeCollector(BaseCollector):
    """Tier A：基于 Stack Exchange 官方公开 API 的免费软件求助与工具痛点采集器。"""

    API_URL = "https://api.stackexchange.com/2.3/questions"

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type((httpx.HTTPError, httpx.TimeoutException)),
        reraise=True,
    )
    async def _fetch_site_questions(
        self,
        client: httpx.AsyncClient,
        site: str,
        fromdate: int,
        pagesize: int,
    ) -> list[dict[str, Any]]:
        resp = await client.get(
            self.API_URL,
            params={
                "site": site,
                "fromdate": fromdate,
                "order": "desc",
                "sort": "activity",
                "pagesize": pagesize,
                "filter": "withbody",
            },
            timeout=25.0,
        )
        resp.raise_for_status()
        payload = resp.json()
        items = payload.get("items") if isinstance(payload, dict) else []
        return items if isinstance(items, list) else []

    def _parse_questions(
        self,
        questions: list[dict[str, Any]],
        site: str,
    ) -> list[RawSignal]:
        min_score = int(self.params.get("min_score", 0))
        min_views = int(self.params.get("min_views", 10))
        min_chars = int(self.params.get("min_content_chars", 60))
        keywords = [
            str(k).strip().lower()
            for k in (self.params.get("query_keywords") or [])
            if str(k).strip()
        ]
        # softwarerecs 站点本身就是结构化软件推荐需求问答，豁免关键词过滤
        bypass_kw_sites = {
            str(s).strip().lower()
            for s in (self.params.get("bypass_keyword_sites") or ["softwarerecs"])
        }
        apply_keywords = bool(keywords) and site.lower() not in bypass_kw_sites
        max_items = int(self.global_config.max_items_per_source)

        ordered = sorted(
            questions,
            key=lambda q: (
                int(q.get("score") or 0) * 5
                + int(q.get("answer_count") or 0) * 3
                + int(q.get("view_count") or 0) // 20
            ),
            reverse=True,
        )

        results: list[RawSignal] = []
        seen_urls: set[str] = set()
        for q in ordered:
            link = str(q.get("link") or "").strip()
            if not link.startswith(("http://", "https://")) or link in seen_urls:
                continue

            score = int(q.get("score") or 0)
            views = int(q.get("view_count") or 0)
            if score < min_score or views < min_views:
                continue

            title = html.unescape(str(q.get("title") or "").strip())
            body_text = _clean_html(str(q.get("body") or ""))
            if not title or len(f"{title}\n{body_text}".strip()) < min_chars:
                continue

            if apply_keywords:
                combined = f"{title} {body_text}".lower()
                if not any(kw in combined for kw in keywords):
                    continue

            seen_urls.add(link)
            tags = [str(t) for t in (q.get("tags") or []) if t]
            owner = q.get("owner") if isinstance(q.get("owner"), dict) else {}
            author = str(owner.get("display_name") or "").strip() or None
            created_ts = q.get("creation_date")
            published_at = (
                datetime.fromtimestamp(float(created_ts), tz=timezone.utc)
                if created_ts
                else None
            )
            answer_count = int(q.get("answer_count") or 0)
            is_answered = bool(q.get("is_answered"))

            content_parts = [
                f"Title: {title}",
                f"StackExchange Site: {site} | Tags: {', '.join(tags) if tags else 'none'}",
                f"Engagement: score={score}, views={views}, answers={answer_count}, answered={is_answered}",
                body_text,
            ]
            results.append(
                RawSignal(
                    source_platform=self.platform,
                    source_name=self.source_name,
                    url=link,
                    title=f"[{site}] {title}"[:500],
                    raw_content=truncate_text(
                        "\n\n".join(p for p in content_parts if p),
                        self.global_config.max_content_chars,
                    ),
                    author=author,
                    engagement_meta={
                        "site": site,
                        "question_id": q.get("question_id"),
                        "score": score,
                        "view_count": views,
                        "answer_count": answer_count,
                        "is_answered": is_answered,
                        "tags": tags,
                    },
                    published_at=published_at,
                )
            )
            if len(results) >= max_items:
                break
        return results

    async def collect(self) -> list[RawSignal]:
        sites = [str(s).strip() for s in (self.params.get("sites") or ["softwarerecs", "webapps"]) if str(s).strip()]
        lookback_hours = int(self.params.get("lookback_hours") or max(self.global_config.lookback_hours, 72))
        fromdate = int((datetime.now(timezone.utc) - timedelta(hours=lookback_hours)).timestamp())
        pagesize = int(self.params.get("pagesize") or 30)
        max_items = int(self.global_config.max_items_per_source)

        all_signals: list[RawSignal] = []
        async with httpx.AsyncClient(
            headers={"User-Agent": "OpportunityRadar/1.5 (+https://github.com)"}
        ) as client:
            for site in sites:
                try:
                    raw_questions = await self._fetch_site_questions(
                        client, site, fromdate, pagesize
                    )
                    parsed = self._parse_questions(raw_questions, site)
                    all_signals.extend(parsed)
                except Exception as exc:
                    logger.warning("StackExchange site=%s 抓取失败（继续其他站点）: %s", site, exc)

        return all_signals[:max_items]


class WordPressSupportCollector(BaseCollector):
    """Tier A：WordPress.org 插件官方支持论坛与评价 RSS 免费痛点采集器。"""

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type((httpx.HTTPError, httpx.TimeoutException)),
        reraise=True,
    )
    async def _fetch_rss(self, client: httpx.AsyncClient, url: str) -> str:
        resp = await client.get(url, timeout=25.0, follow_redirects=True)
        resp.raise_for_status()
        return resp.text

    def _parse_feed_xml(
        self,
        xml_text: str,
        plugin_slug: str,
        feed_type: str,
        *,
        cutoff: datetime | None = None,
    ) -> list[RawSignal]:
        if not (xml_text or "").strip():
            return []

        min_chars = int(self.params.get("min_content_chars", 80))
        max_per_plugin = int(self.params.get("max_items_per_plugin", 8))
        keywords = [
            str(k).strip().lower()
            for k in (self.params.get("query_keywords") or [])
            if str(k).strip()
        ]

        root = ET.fromstring(xml_text)
        items = root.findall(".//item")

        results: list[RawSignal] = []
        seen_urls: set[str] = set()
        for item in items:
            title_el = item.find("title")
            link_el = item.find("link")
            title = html.unescape((title_el.text or "").strip()) if title_el is not None else ""
            link = (link_el.text or "").strip() if link_el is not None else ""
            if not title or not link.startswith(("http://", "https://")) or link in seen_urls:
                continue

            pub_el = item.find("pubDate")
            published_at = _parse_rfc822_dt(pub_el.text if pub_el is not None else None)
            if cutoff and published_at and published_at < cutoff:
                continue

            content_el = item.find(f"{RSS_CONTENT_NS}encoded")
            if content_el is None or not (content_el.text or "").strip():
                content_el = item.find("description")
            body_text = _clean_html(content_el.text if content_el is not None and content_el.text else "")

            combined = f"{title}\n{body_text}".strip()
            if len(combined) < min_chars:
                continue

            if keywords:
                combined_lower = combined.lower()
                if not any(kw in combined_lower for kw in keywords):
                    continue

            creator_el = item.find(f"{DC_NS}creator")
            author = (creator_el.text or "").strip() if creator_el is not None else None

            seen_urls.add(link)
            body = (
                f"WordPress Plugin: {plugin_slug} ({feed_type})\n"
                f"Title: {title}\n\n{body_text}"
            )
            results.append(
                RawSignal(
                    source_platform=self.platform,
                    source_name=self.source_name,
                    url=link,
                    title=f"[WP:{plugin_slug}] {title}"[:500],
                    raw_content=truncate_text(body, self.global_config.max_content_chars),
                    author=author or None,
                    engagement_meta={
                        "plugin_slug": plugin_slug,
                        "feed_type": feed_type,
                    },
                    published_at=published_at,
                )
            )
            if len(results) >= max_per_plugin:
                break
        return results

    async def collect(self) -> list[RawSignal]:
        slugs = [str(s).strip() for s in (self.params.get("plugin_slugs") or []) if str(s).strip()]
        feed_types = [
            str(ft).strip().lower()
            for ft in (self.params.get("feed_types") or ["support", "reviews"])
            if str(ft).strip()
        ]
        if not slugs:
            return []

        lookback_hours = int(self.params.get("lookback_hours") or max(self.global_config.lookback_hours, 72))
        cutoff = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
        max_items = int(self.global_config.max_items_per_source)

        all_signals: list[RawSignal] = []
        async with httpx.AsyncClient(
            headers={"User-Agent": "Mozilla/5.0 (compatible; OpportunityRadar/1.5)"}
        ) as client:
            for slug in slugs:
                for ft in feed_types:
                    if len(all_signals) >= max_items:
                        break
                    if ft == "reviews":
                        url = f"https://wordpress.org/support/plugin/{slug}/reviews/feed/"
                    else:
                        url = f"https://wordpress.org/support/plugin/{slug}/feed/"
                    try:
                        xml_text = await self._fetch_rss(client, url)
                        all_signals.extend(
                            self._parse_feed_xml(xml_text, slug, ft, cutoff=cutoff)
                        )
                    except Exception as exc:
                        logger.warning(
                            "WordPress RSS 抓取失败 (plugin=%s, type=%s): %s",
                            slug,
                            ft,
                            exc,
                        )
        return all_signals[:max_items]


class DiscourseCollector(BaseCollector):
    """Tier A：通用 Discourse 产品社区功能需求/痛点板块 JSON API 采集器。"""

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type((httpx.HTTPError, httpx.TimeoutException)),
        reraise=True,
    )
    async def _fetch_json(self, client: httpx.AsyncClient, url: str) -> dict[str, Any]:
        resp = await client.get(url, timeout=25.0, follow_redirects=True)
        resp.raise_for_status()
        payload = resp.json()
        return payload if isinstance(payload, dict) else {}

    def _parse_topics(
        self,
        payload: dict[str, Any],
        forum_cfg: dict[str, Any],
        *,
        detail_bodies: dict[int, str] | None = None,
        cutoff: datetime | None = None,
    ) -> list[RawSignal]:
        forum_name = str(forum_cfg.get("name") or "discourse").strip()
        base_url = str(forum_cfg.get("base_url") or "").rstrip("/")
        if not base_url:
            return []

        min_likes = int(self.params.get("min_likes", 2))
        min_views = int(self.params.get("min_views", 30))
        max_per_forum = int(self.params.get("max_items_per_forum", 15))
        keywords = [
            str(k).strip().lower()
            for k in (self.params.get("query_keywords") or [])
            if str(k).strip()
        ]

        topic_list = payload.get("topic_list") if isinstance(payload.get("topic_list"), dict) else {}
        topics = topic_list.get("topics") if isinstance(topic_list.get("topics"), list) else []

        ordered = sorted(
            topics,
            key=lambda t: (
                int(t.get("vote_count") or 0) * 4
                + int(t.get("like_count") or 0) * 3
                + int(t.get("reply_count") or 0) * 2
            ),
            reverse=True,
        )

        results: list[RawSignal] = []
        seen_urls: set[str] = set()
        for t in ordered:
            if not isinstance(t, dict) or t.get("pinned") or t.get("archived"):
                continue
            topic_id = t.get("id")
            if topic_id is None:
                continue
            slug = str(t.get("slug") or "").strip()
            url = (
                f"{base_url}/t/{slug}/{topic_id}"
                if slug
                else f"{base_url}/t/{topic_id}"
            )
            if url in seen_urls:
                continue

            likes = int(t.get("like_count") or 0)
            views = int(t.get("views") or 0)
            votes = int(t.get("vote_count") or 0)
            if likes < min_likes and votes < min_likes:
                continue
            if views < min_views:
                continue

            published_at = _parse_iso_dt(
                str(t.get("last_posted_at") or t.get("created_at") or "")
            )
            if cutoff and published_at and published_at < cutoff:
                continue

            title = html.unescape(str(t.get("title") or "").strip())
            if not title:
                continue

            body_text = (detail_bodies or {}).get(int(topic_id), "")
            if not body_text:
                body_text = _clean_html(str(t.get("excerpt") or ""))

            if keywords:
                combined = f"{title} {body_text}".lower()
                if not any(kw in combined for kw in keywords):
                    continue

            seen_urls.add(url)
            reply_count = int(t.get("reply_count") or max(0, int(t.get("posts_count") or 1) - 1))
            tags = [str(tag) for tag in (t.get("tags") or []) if tag]
            content_parts = [
                f"Forum: {forum_name} | Title: {title}",
                f"Engagement: likes={likes}, votes={votes}, replies={reply_count}, views={views}",
            ]
            if tags:
                content_parts.append(f"Tags: {', '.join(tags)}")
            if body_text:
                content_parts.append(body_text)

            results.append(
                RawSignal(
                    source_platform=self.platform,
                    source_name=self.source_name,
                    url=url,
                    title=f"[{forum_name}] {title}"[:500],
                    raw_content=truncate_text(
                        "\n\n".join(content_parts),
                        self.global_config.max_content_chars,
                    ),
                    author=None,
                    engagement_meta={
                        "forum": forum_name,
                        "topic_id": int(topic_id),
                        "like_count": likes,
                        "vote_count": votes,
                        "reply_count": reply_count,
                        "views": views,
                        "tags": tags,
                    },
                    published_at=published_at,
                )
            )
            if len(results) >= max_per_forum:
                break
        return results

    async def _enrich_topic_bodies(
        self,
        client: httpx.AsyncClient,
        signals: list[RawSignal],
        base_url: str,
        max_detail_topics: int,
    ) -> list[RawSignal]:
        if max_detail_topics <= 0 or not signals:
            return signals

        candidates = signals
        if self.existing_hash_lookup:
            hashes = [compute_url_hash(str(s.url)) for s in signals]
            try:
                existing = self.existing_hash_lookup(hashes)
                candidates = [s for s in signals if compute_url_hash(str(s.url)) not in existing]
            except Exception:
                candidates = signals

        for sig in candidates[:max_detail_topics]:
            topic_id = sig.engagement_meta.get("topic_id")
            if not topic_id:
                continue
            try:
                detail = await self._fetch_json(client, f"{base_url}/t/{topic_id}.json")
                post_stream = detail.get("post_stream") if isinstance(detail.get("post_stream"), dict) else {}
                posts = post_stream.get("posts") if isinstance(post_stream.get("posts"), list) else []
                if posts and isinstance(posts[0], dict):
                    first_post = _clean_html(str(posts[0].get("cooked") or ""))
                    author = str(posts[0].get("username") or "").strip() or None
                    if author:
                        sig.author = author
                    if first_post:
                        sig.raw_content = truncate_text(
                            f"{sig.raw_content}\n\n--- 首帖详情 ---\n{first_post}",
                            self.global_config.max_content_chars,
                        )
            except Exception as exc:
                logger.debug("Discourse topic=%s 详情下钻跳过: %s", topic_id, exc)
        return signals

    async def collect(self) -> list[RawSignal]:
        forums = self.params.get("forums") or []
        if not isinstance(forums, list) or not forums:
            return []

        lookback_hours = int(self.params.get("lookback_hours") or max(self.global_config.lookback_hours, 168))
        cutoff = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
        fetch_detail = bool(self.params.get("fetch_topic_detail", True))
        max_detail_topics = int(self.params.get("max_detail_topics", 8))
        max_items = int(self.global_config.max_items_per_source)

        all_signals: list[RawSignal] = []
        async with httpx.AsyncClient(
            headers={"User-Agent": "Mozilla/5.0 (compatible; OpportunityRadar/1.5)"}
        ) as client:
            for forum_cfg in forums:
                if not isinstance(forum_cfg, dict):
                    continue
                base_url = str(forum_cfg.get("base_url") or "").rstrip("/")
                endpoint = str(forum_cfg.get("endpoint") or "/latest.json").strip()
                if not base_url:
                    continue
                if not endpoint.startswith("/"):
                    endpoint = "/" + endpoint
                try:
                    payload = await self._fetch_json(client, f"{base_url}{endpoint}")
                    signals = self._parse_topics(payload, forum_cfg, cutoff=cutoff)
                    if fetch_detail and signals:
                        signals = await self._enrich_topic_bodies(
                            client, signals, base_url, max_detail_topics
                        )
                    all_signals.extend(signals)
                except Exception as exc:
                    logger.warning(
                        "Discourse 社区 %s 抓取失败（继续其他社区）: %s",
                        forum_cfg.get("name") or base_url,
                        exc,
                    )
        return all_signals[:max_items]
