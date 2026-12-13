from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from bs4 import BeautifulSoup
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from collectors.base import BaseCollector, RawSignal, truncate_text

logger = logging.getLogger(__name__)

ATOM_NS = "{http://www.w3.org/2005/Atom}"


def _find_first(parent: ET.Element, *tags: str) -> ET.Element | None:
    for tag in tags:
        el = parent.find(tag)
        if el is not None:
            return el
    return None


def _strip_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    return soup.get_text("\n", strip=True)


def _parse_iso_datetime(raw: str | None) -> datetime | None:
    if not raw:
        return None
    cleaned = raw.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(cleaned)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


class HackerNewsCollector(BaseCollector):
    """Tier A：基于官方 Algolia HN 公开 API 的免 Key 痛点与 Show HN 信号采集器。"""

    API_URL = "https://hn.algolia.com/api/v1/search_by_date"

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type((httpx.HTTPError, httpx.TimeoutException)),
        reraise=True,
    )
    async def _fetch_tag_hits(
        self, client: httpx.AsyncClient, tag: str, since_ts: int, hits_per_page: int
    ) -> list[dict[str, Any]]:
        resp = await client.get(
            self.API_URL,
            params={
                "tags": tag,
                "numericFilters": f"created_at_i>{since_ts}",
                "hitsPerPage": hits_per_page,
            },
            timeout=20.0,
        )
        resp.raise_for_status()
        payload = resp.json()
        hits = payload.get("hits") if isinstance(payload, dict) else []
        return hits if isinstance(hits, list) else []

    def _parse_hits(self, hits: list[dict[str, Any]]) -> list[RawSignal]:
        min_points = int(self.params.get("min_points", 5))
        min_comments = int(self.params.get("min_comments", 2))
        keywords = [
            str(k).strip().lower()
            for k in (self.params.get("query_keywords") or [])
            if str(k).strip()
        ]
        max_items = int(self.global_config.max_items_per_source)

        seen_ids: set[str] = set()
        results: list[RawSignal] = []

        # 按热度与讨论度优先排序
        ordered = sorted(
            hits,
            key=lambda h: (int(h.get("points") or 0) + int(h.get("num_comments") or 0) * 2),
            reverse=True,
        )

        for hit in ordered:
            obj_id = str(hit.get("objectID") or "").strip()
            if not obj_id or obj_id in seen_ids:
                continue
            seen_ids.add(obj_id)

            points = int(hit.get("points") or 0)
            num_comments = int(hit.get("num_comments") or 0)
            if points < min_points and num_comments < min_comments:
                continue

            title = str(hit.get("title") or "").strip()
            if not title:
                continue

            story_text = _strip_html(str(hit.get("story_text") or ""))
            ext_url = str(hit.get("url") or "").strip()
            combined_lower = f"{title} {story_text}".lower()

            is_ask_or_show = title.lower().startswith(("ask hn:", "show hn:"))
            if keywords and not is_ask_or_show:
                if not any(kw in combined_lower for kw in keywords):
                    continue

            hn_url = f"https://news.ycombinator.com/item?id={obj_id}"
            body_parts = [f"Title: {title}"]
            if ext_url:
                body_parts.append(f"Project/Reference URL: {ext_url}")
            body_parts.append(f"Engagement: {points} points, {num_comments} comments")
            if story_text:
                body_parts.append(story_text)

            results.append(
                RawSignal(
                    source_platform=self.platform,
                    source_name=self.source_name,
                    url=hn_url,
                    title=title[:500],
                    raw_content=truncate_text(
                        "\n\n".join(body_parts), self.global_config.max_content_chars
                    ),
                    author=str(hit.get("author") or "") or None,
                    engagement_meta={
                        "points": points,
                        "num_comments": num_comments,
                        "external_url": ext_url or None,
                    },
                    published_at=_parse_iso_datetime(str(hit.get("created_at") or "")),
                )
            )
            if len(results) >= max_items:
                break
        return results

    async def collect(self) -> list[RawSignal]:
        lookback_hours = int(self.params.get("lookback_hours") or self.global_config.lookback_hours)
        since_ts = int((datetime.now(timezone.utc) - timedelta(hours=lookback_hours)).timestamp())
        tags = list(self.params.get("tags") or ["ask_hn", "show_hn"])
        hits_per_page = int(self.params.get("hits_per_page") or 40)

        all_hits: list[dict[str, Any]] = []
        async with httpx.AsyncClient(
            headers={"User-Agent": self.settings.reddit_user_agent}
        ) as client:
            for tag in tags:
                try:
                    tag_hits = await self._fetch_tag_hits(client, str(tag), since_ts, hits_per_page)
                    all_hits.extend(tag_hits)
                except Exception as exc:
                    logger.warning("HackerNews tag=%s 抓取失败（继续其他 tag）: %s", tag, exc)

        return self._parse_hits(all_hits)


class ProductHuntCollector(BaseCollector):
    """Tier A+：有 PRODUCTHUNT_TOKEN 走 GraphQL v2（48h 高赞与外链直达），无 Token 自动降级官方 Atom Feed。"""

    FEED_URL = "https://www.producthunt.com/feed"
    GRAPHQL_URL = "https://api.producthunt.com/v2/api/graphql"
    GRAPHQL_QUERY = """
    query RecentPosts($postedAfter: DateTime!, $first: Int!) {
      posts(postedAfter: $postedAfter, order: VOTES, first: $first) {
        edges {
          node {
            id
            name
            tagline
            description
            url
            website
            votesCount
            commentsCount
            createdAt
            topics(first: 6) {
              edges {
                node {
                  name
                }
              }
            }
          }
        }
      }
    }
    """

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=2, min=2, max=8),
        retry=retry_if_exception_type((httpx.HTTPError, httpx.TimeoutException)),
        reraise=True,
    )
    async def _fetch_feed(self, client: httpx.AsyncClient, feed_url: str) -> str:
        resp = await client.get(feed_url, timeout=25.0, follow_redirects=True)
        resp.raise_for_status()
        return resp.text

    def _parse_feed_xml(self, xml_text: str) -> list[RawSignal]:
        if not (xml_text or "").strip():
            return []

        max_items = int(self.global_config.max_items_per_source)
        keywords = [
            str(k).strip().lower()
            for k in (self.params.get("query_keywords") or [])
            if str(k).strip()
        ]

        root = ET.fromstring(xml_text)
        entries = root.findall(f"{ATOM_NS}entry")
        if not entries:
            entries = root.findall(".//item")

        results: list[RawSignal] = []
        for entry in entries:
            title_el = entry.find(f"{ATOM_NS}title")
            if title_el is None:
                title_el = entry.find("title")
            title = (title_el.text or "").strip() if title_el is not None else ""
            if not title:
                continue

            link_url = ""
            link_el = entry.find(f"{ATOM_NS}link")
            if link_el is not None:
                link_url = (link_el.attrib.get("href") or link_el.text or "").strip()
            else:
                rss_link = entry.find("link")
                if rss_link is not None:
                    link_url = (rss_link.text or "").strip()
            if not link_url.startswith(("http://", "https://")):
                continue

            content_el = _find_first(
                entry,
                f"{ATOM_NS}content",
                f"{ATOM_NS}summary",
                "content",
                "summary",
                "description",
            )
            raw_html = (content_el.text or "").strip() if content_el is not None else ""
            summary = _strip_html(raw_html)

            if keywords:
                combined = f"{title} {summary}".lower()
                if not any(kw in combined for kw in keywords):
                    continue

            author_el = _find_first(entry, f"{ATOM_NS}author/{ATOM_NS}name", "author")
            author = (author_el.text or "").strip() if author_el is not None else None

            pub_el = _find_first(
                entry,
                f"{ATOM_NS}published",
                f"{ATOM_NS}updated",
                "published",
                "updated",
                "pubDate",
            )
            published_at = _parse_iso_datetime(pub_el.text if pub_el is not None else None)

            body = (
                f"Product Hunt Launch: {title}\n\n{summary}\n\n"
                "证据等级: discovery_signal（Product Hunt 仅作新品发现线索，严禁把票数当作付费收入证据）"
                if summary
                else (
                    f"Product Hunt Launch: {title}\n\n"
                    "证据等级: discovery_signal（Product Hunt 仅作新品发现线索，严禁把票数当作付费收入证据）"
                )
            )
            results.append(
                RawSignal(
                    source_platform=self.platform,
                    source_name=self.source_name,
                    url=link_url,
                    title=f"[PH] {title}"[:500],
                    raw_content=truncate_text(body, self.global_config.max_content_chars),
                    author=author or None,
                    engagement_meta={
                        "source": "producthunt_feed",
                        "evidence_level": "discovery_signal",
                    },
                    published_at=published_at,
                )
            )
            if len(results) >= max_items:
                break
        return results

    async def _fetch_graphql(self, client: httpx.AsyncClient, token: str) -> list[RawSignal]:
        lookback_hours = max(1, int(self.params.get("lookback_hours", 48)))
        min_votes = max(0, int(self.params.get("min_votes", 50)))
        first = min(50, max(5, int(self.params.get("graphql_limit", 35))))
        max_items = int(self.global_config.max_items_per_source)
        keywords = [
            str(k).strip().lower()
            for k in (self.params.get("query_keywords") or [])
            if str(k).strip()
        ]
        posted_after = (datetime.now(timezone.utc) - timedelta(hours=lookback_hours)).isoformat()

        resp = await client.post(
            self.GRAPHQL_URL,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            json={
                "query": self.GRAPHQL_QUERY,
                "variables": {"postedAfter": posted_after, "first": first},
            },
            timeout=25.0,
        )
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("errors"):
            raise RuntimeError(f"Product Hunt GraphQL errors: {payload['errors']}")

        edges = (((payload.get("data") or {}).get("posts") or {}).get("edges")) or []
        results: list[RawSignal] = []
        for edge in edges:
            node = edge.get("node") if isinstance(edge, dict) else None
            if not isinstance(node, dict):
                continue
            name = str(node.get("name") or "").strip()
            tagline = str(node.get("tagline") or "").strip()
            description = str(node.get("description") or "").strip()
            votes = int(node.get("votesCount") or 0)
            comments = int(node.get("commentsCount") or 0)
            if not name or votes < min_votes:
                continue

            topics = [
                str(((t.get("node") or {}).get("name")) or "").strip()
                for t in ((node.get("topics") or {}).get("edges") or [])
                if isinstance(t, dict) and ((t.get("node") or {}).get("name"))
            ]
            combined_text = f"{name} {tagline} {description} {' '.join(topics)}".lower()
            if keywords and not any(kw in combined_text for kw in keywords):
                continue

            ph_url = str(node.get("url") or "").strip()
            website = str(node.get("website") or "").strip()
            target_url = website if website.startswith(("http://", "https://")) else ph_url
            if not target_url.startswith(("http://", "https://")):
                continue

            published_at = _parse_iso_datetime(node.get("createdAt"))
            lines = [
                f"Product Hunt Launch: {name} — {tagline}" if tagline else f"Product Hunt Launch: {name}",
                f"票数: {votes} upvotes | 评论数: {comments}",
                f"Topics: {', '.join(topics) if topics else '无'}",
                f"产品官网: {website or '未提供外链'} | PH 页: {ph_url}",
                "证据等级: discovery_signal（Product Hunt 票数仅作新品曝光发现线索，严禁当作付费收入证据，需另查定价页与 CrUX 流量）",
            ]
            if description:
                lines.append(f"\n产品描述:\n{description}")

            results.append(
                RawSignal(
                    source_platform=self.platform,
                    source_name=self.source_name,
                    url=target_url,
                    title=f"[PH {votes}▲] {name} — {tagline}"[:500] if tagline else f"[PH {votes}▲] {name}"[:500],
                    raw_content=truncate_text("\n".join(lines), self.global_config.max_content_chars),
                    author=None,
                    engagement_meta={
                        "source": "producthunt_graphql",
                        "evidence_level": "discovery_signal",
                        "votes": votes,
                        "comments_count": comments,
                        "topics": topics,
                        "website": website,
                        "ph_url": ph_url,
                        "votes_not_revenue": True,
                    },
                    published_at=published_at,
                )
            )
            if len(results) >= max_items:
                break
        return results

    async def collect(self) -> list[RawSignal]:
        token = (self.settings.producthunt_token or "").strip()
        feed_url = str(self.params.get("feed_url") or self.FEED_URL).strip()
        async with httpx.AsyncClient(
            headers={"User-Agent": "Mozilla/5.0 (compatible; OpportunityRadar/2.1)"}
        ) as client:
            if token:
                try:
                    graphql_signals = await self._fetch_graphql(client, token)
                    if graphql_signals:
                        return graphql_signals
                    logger.info("Product Hunt GraphQL 未命中符合条件的帖子，降级抓取 Atom Feed")
                except Exception as exc:
                    logger.warning("Product Hunt GraphQL 请求失败，自动降级 Atom Feed: %s", exc)
            xml_text = await self._fetch_feed(client, feed_url)
        return self._parse_feed_xml(xml_text)
