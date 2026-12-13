from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from collectors.base import BaseCollector, RawSignal, truncate_text
from collectors.crux_service import diff_crux_breakouts
from collectors.reddit_collector import GitHubTrendingCollector
from collectors.web_collector import WebCollector

logger = logging.getLogger(__name__)

PERMISSIVE_COMMERCIAL_LICENSES: frozenset[str] = frozenset(
    {
        "MIT",
        "APACHE-2.0",
        "BSD-2-CLAUSE",
        "BSD-3-CLAUSE",
        "ISC",
        "0BSD",
        "UNLICENSE",
        "ZLIB",
        "MPL-2.0",
    }
)


def _hash_url(url: str) -> str:
    return hashlib.sha256(url.strip().encode("utf-8")).hexdigest()


def _parse_iso_datetime(value: Any) -> datetime | None:
    if not value:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _cents_to_usd(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return round(float(value) / 100.0, 2)
    except (TypeError, ValueError):
        return None


class TrustMRRCollector(BaseCollector):
    """Plan A+ 真实收入验证采集器：有 TRUSTMRR_TOKEN 走官方 API v1，否则无感降级 Jina Reader。"""

    API_URL = "https://trustmrr.com/api/v1/startups"

    async def collect(self) -> list[RawSignal]:
        token = (self.settings.trustmrr_token or "").strip()
        if not token:
            logger.info("TRUSTMRR_TOKEN 未配置，降级使用 WebCollector (Jina Reader) 抓取 TrustMRR")
            return await self._fallback_web_collect()

        min_mrr_cents = int(self.params.get("min_mrr_cents", 50_000))
        max_mrr_cents = int(self.params.get("max_mrr_cents", 1_000_000))
        min_growth = float(self.params.get("min_growth", 0.01))
        sort_by = str(self.params.get("sort", "growth-desc")).strip() or "growth-desc"
        per_page = min(50, max(1, int(self.params.get("per_page", 25))))
        max_pages = max(1, int(self.params.get("max_api_pages", 2)))
        max_items = max(1, int(self.params.get("max_items", 40)))
        min_interval = max(6.0, float(self.params.get("rate_limit_seconds", 6.2)))

        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "opportunity-radar/2.1",
        }
        items: list[dict[str, Any]] = []
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(20.0, connect=8.0),
            headers=headers,
        ) as client:
            for page in range(1, max_pages + 1):
                if page > 1:
                    await asyncio.sleep(min_interval)
                query = {
                    "minMrr": min_mrr_cents,
                    "maxMrr": max_mrr_cents,
                    "minGrowth": min_growth,
                    "sort": sort_by,
                    "limit": per_page,
                    "page": page,
                }
                try:
                    resp = await client.get(self.API_URL, params=query)
                    if resp.status_code in (401, 403, 429):
                        logger.warning(
                            "TrustMRR API 返回 %s，停止翻页并在空结果时降级 Jina Reader",
                            resp.status_code,
                        )
                        break
                    resp.raise_for_status()
                    payload = resp.json()
                except Exception as exc:
                    logger.warning("TrustMRR API 请求失败 (page=%d): %s", page, exc)
                    break

                batch = payload.get("data") if isinstance(payload, dict) else None
                if not isinstance(batch, list) or not batch:
                    break
                items.extend(x for x in batch if isinstance(x, dict))
                meta = payload.get("meta") if isinstance(payload, dict) else {}
                has_more = bool(meta.get("hasMore")) if isinstance(meta, dict) else False
                if not has_more or len(items) >= max_items:
                    break

        if not items:
            return await self._fallback_web_collect()

        signals: list[RawSignal] = []
        for row in items[:max_items]:
            name = str(row.get("name") or row.get("slug") or "Unnamed Startup").strip()
            slug = str(row.get("slug") or "").strip()
            website = str(row.get("website") or "").strip()
            trustmrr_url = f"https://trustmrr.com/startup/{slug}" if slug else "https://trustmrr.com/"
            target_url = website if website.startswith(("http://", "https://")) else trustmrr_url

            revenue = row.get("revenue") if isinstance(row.get("revenue"), dict) else {}
            mrr_usd = _cents_to_usd(revenue.get("mrr"))
            rev30_usd = _cents_to_usd(revenue.get("last30Days") or revenue.get("revenue30d"))
            total_rev_usd = _cents_to_usd(revenue.get("total"))
            growth30d = row.get("growth30d")
            asking_usd = _cents_to_usd(row.get("askingPrice"))
            on_sale = bool(row.get("onSale"))
            payment_provider = str(row.get("paymentProvider") or "").strip()
            category = str(row.get("category") or "").strip()
            description = str(row.get("description") or "").strip()
            founded = _parse_iso_datetime(row.get("foundedDate") or row.get("firstListedAt"))

            lines = [
                f"产品名称: {name}",
                f"官网: {target_url}",
                f"TrustMRR 验证页: {trustmrr_url}",
                "证据等级: verified_revenue（第三方支付流水直连披露；注意幸存者偏差：仅收录公开展示的成功样本，仍需核查 CrUX 流量与免费替代门槛）",
            ]
            if mrr_usd is not None:
                lines.append(f"月经常性收入 (MRR): ${mrr_usd:,.2f}/月")
            if rev30_usd is not None:
                lines.append(f"近 30 天营收: ${rev30_usd:,.2f}")
            if growth30d is not None:
                lines.append(f"30 天增速: {growth30d}%")
            if total_rev_usd is not None:
                lines.append(f"累计披露营收: ${total_rev_usd:,.2f}")
            if payment_provider:
                lines.append(f"支付渠道: {payment_provider}")
            if category:
                lines.append(f"赛道分类: {category}")
            if on_sale:
                asking_str = f" (要价 ${asking_usd:,.0f})" if asking_usd is not None else ""
                lines.append(f"挂牌出售中: 是{asking_str}（需警惕高流失或Founder套现离场风险）")
            if description:
                lines.append(f"产品简介: {description}")

            signals.append(
                RawSignal(
                    source_platform="trustmrr",
                    source_name=self.source_name,
                    url=target_url,
                    title=f"{name} — MRR ${mrr_usd:,.0f}/mo ({category or 'SaaS/Tool'})"
                    if mrr_usd is not None
                    else name,
                    raw_content=truncate_text("\n".join(lines), 4000),
                    author=payment_provider or None,
                    engagement_meta={
                        "evidence_level": "verified_revenue",
                        "api_verified": True,
                        "mrr_usd": mrr_usd,
                        "revenue_30d_usd": rev30_usd,
                        "total_revenue_usd": total_rev_usd,
                        "growth_30d_pct": growth30d,
                        "payment_provider": payment_provider,
                        "category": category,
                        "on_sale": on_sale,
                        "asking_price_usd": asking_usd,
                        "trustmrr_url": trustmrr_url,
                        "survivorship_bias_warning": True,
                    },
                    published_at=founded,
                )
            )
        return signals

    async def _fallback_web_collect(self) -> list[RawSignal]:
        if not self.params.get("target_pages"):
            return []
        return await WebCollector(
            self.source_config,
            self.global_config,
            self.settings,
            self.existing_hash_lookup,
        ).collect()


class GitHubSearchCollector(BaseCollector):
    """Plan A+ GitHub 新锐高增长开源工具采集器（含涨星速率与商用许可证合规核查）。"""

    SEARCH_URL = "https://api.github.com/search/repositories"
    DEFAULT_QUERY_GROUPS = [
        "pdf OR converter OR image OR watermark",
        "extension OR generator OR automation OR cli",
        "topic:ai",
    ]

    def _build_headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "opportunity-radar/2.1",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        token = (self.settings.github_token or "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def _fetch_readme(
        self,
        client: httpx.AsyncClient,
        full_name: str,
        default_branch: str,
    ) -> str:
        branch = default_branch or "main"
        raw_url = f"https://raw.githubusercontent.com/{full_name}/{branch}/README.md"
        try:
            resp = await client.get(raw_url)
            if resp.status_code == 200:
                return GitHubTrendingCollector._clean_readme_text(resp.text, max_chars=1800)
        except Exception:
            pass
        return ""

    async def collect(self) -> list[RawSignal]:
        lookback_days = max(1, int(self.params.get("lookback_days", 14)))
        min_stars = max(10, int(self.params.get("min_stars", 50)))
        per_page = min(30, max(5, int(self.params.get("per_page", 15))))
        max_queries = max(1, int(self.params.get("max_queries", 3)))
        readme_limit = max(0, int(self.params.get("readme_fetch_limit", 12)))
        query_groups = list(self.params.get("query_groups") or self.DEFAULT_QUERY_GROUPS)[:max_queries]

        since_date = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
        has_token = bool((self.settings.github_token or "").strip())
        polite_delay = 0.4 if has_token else 1.8

        seen_repos: dict[str, dict[str, Any]] = {}
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(18.0, connect=8.0),
            headers=self._build_headers(),
            follow_redirects=True,
        ) as client:
            for idx, group in enumerate(query_groups):
                if idx > 0:
                    await asyncio.sleep(polite_delay)
                query = f"{group} created:>{since_date} stars:>={min_stars} fork:false archived:false"
                try:
                    resp = await client.get(
                        self.SEARCH_URL,
                        params={
                            "q": query,
                            "sort": "stars",
                            "order": "desc",
                            "per_page": per_page,
                        },
                    )
                    if resp.status_code in (403, 429):
                        logger.warning("GitHub Search API 触发限流 (%s)，保留已采集结果", resp.status_code)
                        break
                    resp.raise_for_status()
                    payload = resp.json()
                    for repo in payload.get("items") or []:
                        if not isinstance(repo, dict):
                            continue
                        full_name = str(repo.get("full_name") or "").strip()
                        if full_name and full_name not in seen_repos:
                            seen_repos[full_name] = repo
                except Exception as exc:
                    logger.warning("GitHub Search 查询失败 (%s): %s", group, exc)

            now = datetime.now(timezone.utc)
            sorted_repos = sorted(
                seen_repos.values(),
                key=lambda r: int(r.get("stargazers_count") or 0),
                reverse=True,
            )

            urls = [str(r.get("html_url") or "") for r in sorted_repos if r.get("html_url")]
            existing_hashes = (
                self.existing_hash_lookup([_hash_url(u) for u in urls])
                if self.existing_hash_lookup and urls
                else set()
            )

            signals: list[RawSignal] = []
            readme_fetches = 0
            for repo in sorted_repos:
                html_url = str(repo.get("html_url") or "").strip()
                full_name = str(repo.get("full_name") or "").strip()
                if not html_url or not full_name:
                    continue
                if _hash_url(html_url) in existing_hashes:
                    continue

                stars = int(repo.get("stargazers_count") or 0)
                forks = int(repo.get("forks_count") or 0)
                created_at = _parse_iso_datetime(repo.get("created_at"))
                age_days = max(1.0, (now - created_at).total_seconds() / 86400.0) if created_at else float(lookback_days)
                stars_per_day = round(stars / age_days, 2)

                license_obj = repo.get("license") if isinstance(repo.get("license"), dict) else {}
                spdx_id = str(license_obj.get("spdx_id") or "").strip()
                license_upper = spdx_id.upper()
                commercial_license_risk = license_upper not in PERMISSIVE_COMMERCIAL_LICENSES

                readme_excerpt = ""
                if readme_fetches < readme_limit:
                    readme_excerpt = await self._fetch_readme(
                        client,
                        full_name,
                        str(repo.get("default_branch") or "main"),
                    )
                    readme_fetches += 1

                topics = [str(t) for t in (repo.get("topics") or [])[:8]]
                language = str(repo.get("language") or "Unknown")
                homepage = str(repo.get("homepage") or "").strip()
                description = str(repo.get("description") or "").strip()
                owner = (repo.get("owner") or {}).get("login") if isinstance(repo.get("owner"), dict) else None

                license_note = (
                    f"商业授权风险（{spdx_id or '未声明 License'}）：不可直接闭源/套壳商用，仅作需求验证参考或需自行重写核心功能"
                    if commercial_license_risk
                    else f"开源协议安全（{spdx_id}）：允许商用封装为在线 SaaS/工具站"
                )

                content_lines = [
                    f"项目: {full_name}",
                    f"简介: {description or '无'}",
                    f"创建时间: {created_at.strftime('%Y-%m-%d') if created_at else '未知'}（{age_days:.1f} 天内获得 {stars} Stars，日均涨星 {stars_per_day}/天，Forks {forks}）",
                    f"语言: {language} | Topics: {', '.join(topics) if topics else '无'}",
                    f"授权合规: {license_note}",
                    "证据等级: demand_signal（高涨星代表真实用户/开发者痛点需求，不代表已有付费收入）",
                ]
                if homepage:
                    content_lines.append(f"演示官网: {homepage}")
                if readme_excerpt:
                    content_lines.append(f"\nREADME 摘要:\n{readme_excerpt}")

                signals.append(
                    RawSignal(
                        source_platform="github_search",
                        source_name=self.source_name,
                        url=html_url,
                        title=f"{full_name} (+{stars}★, {stars_per_day}/day) — {description[:80]}"
                        if description
                        else f"{full_name} (+{stars}★, {stars_per_day}/day)",
                        raw_content=truncate_text("\n".join(content_lines), 4000),
                        author=str(owner) if owner else None,
                        engagement_meta={
                            "evidence_level": "demand_signal",
                            "stars": stars,
                            "forks": forks,
                            "age_days": round(age_days, 1),
                            "stars_per_day": stars_per_day,
                            "language": language,
                            "topics": topics,
                            "homepage": homepage,
                            "license_spdx": spdx_id or "NONE",
                            "commercial_license_risk": commercial_license_risk,
                        },
                        published_at=created_at,
                    )
                )
        return signals


class CruxBreakoutCollector(BaseCollector):
    """Plan A+ Google CrUX 官方月度黑马流量发现采集器（零反爬替代 Toolify）。"""

    async def collect(self) -> list[RawSignal]:
        max_curr_rank = int(self.params.get("max_curr_rank", 500_000))
        min_jump_ratio = float(self.params.get("min_jump_ratio", 2.0))
        limit = int(self.params.get("limit", 15))
        enrich_jina_limit = int(self.params.get("enrich_jina_limit", 10))
        tool_keywords = self.params.get("tool_keywords")

        diff_result = await diff_crux_breakouts(
            cache_dir=self.settings.crux_cache_dir,
            github_token=self.settings.github_token,
            max_curr_rank=max_curr_rank,
            min_jump_ratio=min_jump_ratio,
            tool_keywords=tool_keywords,
            limit=limit,
        )
        items = diff_result.get("items") or []
        if not items:
            return []

        urls = [str(item["url"]) for item in items]
        existing_hashes = (
            self.existing_hash_lookup([_hash_url(u) for u in urls])
            if self.existing_hash_lookup
            else set()
        )

        signals: list[RawSignal] = []
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(12.0, connect=6.0),
            follow_redirects=True,
            headers={"User-Agent": "opportunity-radar/2.1"},
        ) as client:
            for idx, item in enumerate(items):
                url = str(item["url"])
                if _hash_url(url) in existing_hashes:
                    continue
                domain = str(item["domain"])
                curr_rank = int(item["curr_rank"])
                prev_rank = item.get("prev_rank")
                breakout_type = str(item["breakout_type"])
                jump_ratio = item.get("jump_ratio")
                bucket_label = str(item["bucket_label"])
                matched_keywords = list(item.get("matched_keywords") or [])

                homepage_summary = ""
                if idx < enrich_jina_limit:
                    try:
                        resp = await client.get(f"https://r.jina.ai/{url}")
                        if resp.status_code == 200:
                            homepage_summary = truncate_text(resp.text, 1600)
                    except Exception:
                        pass

                rank_desc = (
                    f"新晋上榜（上月 {diff_result['prev_file']} 未进榜 -> 本月 {diff_result['curr_file']} 第 {curr_rank:,} 桶位）"
                    if breakout_type == "new_entrant"
                    else f"排名跃升 {jump_ratio}x（{prev_rank:,} -> {curr_rank:,}）"
                )
                lines = [
                    f"黑马工具站域名: {domain}",
                    f"Google CrUX 变化: {rank_desc}",
                    f"当前流量量级: {bucket_label}",
                    f"命中工具特征词: {', '.join(matched_keywords)}",
                    "证据等级: traffic_estimate（Chrome 真实独立访问桶位统计，仅证明自然流量起量，需结合定价页与免费竞品进一步判断变现能力）",
                ]
                if homepage_summary:
                    lines.append(f"\n首页内容摘要 (via Jina Reader):\n{homepage_summary}")

                signals.append(
                    RawSignal(
                        source_platform="crux_breakouts",
                        source_name=self.source_name,
                        url=url,
                        title=f"{domain} — Google CrUX {rank_desc} ({bucket_label})",
                        raw_content=truncate_text("\n".join(lines), 4000),
                        author=None,
                        engagement_meta={
                            "evidence_level": "traffic_estimate",
                            "domain": domain,
                            "prev_file": diff_result.get("prev_file"),
                            "curr_file": diff_result.get("curr_file"),
                            "prev_rank": prev_rank,
                            "curr_rank": curr_rank,
                            "breakout_type": breakout_type,
                            "jump_ratio": jump_ratio,
                            "bucket_label": bucket_label,
                            "matched_keywords": matched_keywords,
                        },
                        published_at=datetime.now(timezone.utc),
                    )
                )
        return signals
