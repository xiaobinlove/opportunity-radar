from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from collectors.base import BaseCollector, RawSignal, truncate_text
from collectors.crux_service import diff_crux_breakouts, is_blocked_crux_page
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

TRUSTMRR_DEFAULT_EXCLUDE_CATEGORIES: frozenset[str] = frozenset(
    {
        "crypto-web3",
        "crypto",
        "web3",
        "games",
        "gaming",
        "entertainment",
        "real-estate",
        "real estate",
        "legal",
        "ecommerce",
        "e-commerce",
        "news-magazines",
        "travel",
        "health-fitness",
        "gambling",
        "betting",
        "mobile-apps",
        "mobile apps",
        "mobile",
        "ios",
        "android",
    }
)

TRUSTMRR_ANONYMOUS_TOKENS: tuple[str, ...] = (
    "anonymous",
    "stealth-company",
    "stealth company",
    "hidden-business",
    "hidden business",
    "unnamed startup",
)

_PRICE_PATTERN = re.compile(
    r"(?:\$\s?\d+(?:,\d{3})*(?:\.\d{1,2})?\s*(?:/\s*(?:mo|month|yr|year|week|wk|user|credit|one[- ]?time)|per\s+(?:month|year|user|credit)|lifetime|one[- ]?time)?)",
    re.IGNORECASE,
)

_MICRONS_NON_TOOL_TYPES: frozenset[str] = frozenset(
    {
        "newsletter",
        "youtube channel",
        "podcast",
        "blog",
        "community",
        "content site",
        "media",
        "agency",
        "e-commerce",
        "ecommerce",
        "dropshipping",
    }
)

APPSTORE_DEFAULT_EXCLUDE_DEVELOPERS: tuple[str, ...] = (
    "openai",
    "anthropic",
    "google",
    "microsoft",
    "adobe",
    "meta platforms",
    "facebook",
    "apple",
    "dropbox",
    "notion labs",
    "canva",
    "bytedance",
    "tiktok",
    "spotify",
    "netflix",
    "disney",
    "amazon",
    "grammarly",
    "slack",
    "zoom",
    "evernote",
    "box, inc",
    "docusign",
    "intuit",
    "nordvpn",
    "expressvpn",
    "surfshark",
    "cyberghost",
    "proton",
    "mcafee",
    "norton",
    "avast",
    "kaspersky",
    "bitdefender",
    "cloudflare",
    "x corp",
    "snap, inc",
    "pinterest",
    "reddit",
    "discord",
    "telegram",
    "whatsapp",
    "linkedin",
    "duolingo",
)

APPSTORE_DEFAULT_EXCLUDE_TITLE_TOKENS: tuple[str, ...] = (
    "vpn",
    "antivirus",
    "adblock",
    "ad blocker",
    "phone cleaner",
    "storage cleaner",
    "cleanup:",
    "cleanup ",
    "cleaner:",
    "battery",
    "caller id",
    "spam call",
    "robocall",
    "authenticator",
    "password manager",
    "1password",
    "lastpass",
    "dashlane",
    "bitwarden",
    "chatgpt",
    "claude",
    "gemini",
    "perplexity",
    "grok",
    "copilot",
    "tv remote",
    "universal remote",
    "remote control",
    "home monitor",
    "security camera",
    "smart home",
    "ring - always home",
    "roku",
)

APPSTORE_GENRE_LABELS: dict[int, str] = {
    6007: "Productivity (效率)",
    6002: "Utilities (实用工具)",
    6027: "Graphics & Design (图形设计)",
    6008: "Photo & Video (摄影录像)",
    6000: "Business (商务)",
}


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


def _parse_usd(value: Any) -> float | None:
    """解析美元金额（TrustMRR API v1 实测返回美元浮点/整数，不除以 100）。"""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return round(float(value), 2)
    cleaned = re.sub(r"[^0-9.\-]", "", str(value))
    if not cleaned:
        return None
    try:
        return round(float(cleaned), 2)
    except ValueError:
        return None


def _parse_dollar_amount_text(raw: str) -> float | None:
    """从文本如 `$12,500`、`$4.5k`、`$1.2M` 解析美元数值（严格要求 k/M 单位边界，避免误匹配 `$348 Monthly`）。"""
    if not raw:
        return None
    m = re.search(r"\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*([kKmM](?![a-zA-Z]))?", raw)
    if not m:
        return None
    try:
        val = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    suffix = (m.group(2) or "").lower()
    if suffix == "k":
        val *= 1_000.0
    elif suffix == "m":
        val *= 1_000_000.0
    return round(val, 2)


def _extract_pricing_hints(text: str, *, max_items: int = 5) -> list[str]:
    """从页面正文/Markdown 中提取合理的产品定价线索（如 `$19/mo`、`$29 one-time`，排除 `$0` 或 `$2,000,000` 营销数字）。"""
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for match in _PRICE_PATTERN.finditer(text):
        snippet = re.sub(r"\s+", " ", match.group(0)).strip()
        low = snippet.lower()
        amt = _parse_dollar_amount_text(snippet)
        if amt is None or amt < 1.0 or amt > 999.0:
            continue
        # 若没有周期后缀，过滤掉小于 $3 或纯小额零钱避免噪音
        has_period = any(tok in low for tok in ("/", "per ", "lifetime", "one-time", "one time"))
        if not has_period and amt < 3.0:
            continue
        if low not in seen:
            seen.add(low)
            found.append(snippet)
            if len(found) >= max_items:
                break
    return found


def _extract_html_summary(html: str, *, max_chars: int = 1200) -> str:
    """轻量抽取网页标题、meta 描述与正文摘要（零外部依赖费用）。"""
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "iframe"]):
        tag.decompose()
    parts: list[str] = []
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    if title:
        parts.append(f"页面标题: {title[:160]}")
    meta_desc = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)}) or soup.find(
        "meta", attrs={"property": re.compile(r"^og:description$", re.I)}
    )
    if meta_desc and meta_desc.get("content"):
        parts.append(f"页面简介: {str(meta_desc['content']).strip()[:280]}")
    body_text = " ".join(soup.get_text(" ", strip=True).split())
    if body_text:
        parts.append(body_text[:max_chars])
    return truncate_text("\n".join(parts), max_chars)


def _parse_trustmrr_markdown(md_text: str) -> dict[str, Any]:
    """解析 TrustMRR 官方零反爬 `/{slug}.md` 档案中的核心商业指标与简介。"""
    if not md_text:
        return {}
    info: dict[str, Any] = {}
    for line in md_text.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("- Description:"):
            info["description"] = s.split(":", 1)[1].strip()
        elif s.startswith("- Founder:"):
            info["founder"] = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s.split(":", 1)[1]).strip()
        elif s.startswith("- X followers:"):
            raw_num = re.sub(r"[^0-9]", "", s.split(":", 1)[1])
            if raw_num:
                info["x_followers"] = int(raw_num)
        elif s.startswith("- Verified payment provider API source:"):
            info["verified_provider"] = s.split(":", 1)[1].strip()
        elif s.startswith("| Last 7 days |"):
            val = _parse_dollar_amount_text(s)
            if val is not None:
                info["revenue_7d_usd"] = val
        elif s.startswith("| Last 30 days |"):
            val = _parse_dollar_amount_text(s)
            if val is not None:
                info["revenue_30d_usd"] = val
        elif s.startswith("| Last 3 months |"):
            val = _parse_dollar_amount_text(s)
            if val is not None:
                info["revenue_3m_usd"] = val
        elif s.startswith("| Last 12 months |"):
            val = _parse_dollar_amount_text(s)
            if val is not None:
                info["revenue_12m_usd"] = val
        elif s.startswith("| All time |"):
            val = _parse_dollar_amount_text(s)
            if val is not None:
                info["total_revenue_usd"] = val
        elif re.match(r"^- (?:Active )?customers?:", s, re.I):
            raw_num = re.sub(r"[^0-9]", "", s.split(":", 1)[1])
            if raw_num:
                info["customers"] = int(raw_num)
        elif re.match(r"^- (?:Target audience|Audience):", s, re.I):
            info["target_audience"] = s.split(":", 1)[1].strip()
        elif "plans start at" in s.lower() or "pricing" in s.lower():
            hints = _extract_pricing_hints(s, max_items=3)
            if hints and "pricing_hints" not in info:
                info["pricing_hints"] = hints
    return info


class TrustMRRCollector(BaseCollector):
    """Plan A+ / v2.2 真实收入验证采集器：
    - 有 TRUSTMRR_TOKEN 走官方 API v1（修正为真实 USD 单位，支持类目轮换、过滤匿名站与非工具类目）；
    - 自动并发拉取官方零反爬 `https://trustmrr.com/startup/{slug}.md` 与官网/定价页摘要，补足产品形态与收费标准；
    - 无 Key 自动无感降级 Jina Reader。
    """

    API_URL = "https://trustmrr.com/api/v1/startups"

    def _resolve_mrr_bounds_usd(self) -> tuple[int, int]:
        if "min_mrr_usd" in self.params or "max_mrr_usd" in self.params:
            min_usd = int(self.params.get("min_mrr_usd", 1_000))
            max_usd = int(self.params.get("max_mrr_usd", 80_000))
            return max(0, min_usd), max(min_usd, max_usd)
        # 兼容旧配置字段（原以 cents 命名，按 /100 折算为 USD）
        if "min_mrr_cents" in self.params or "max_mrr_cents" in self.params:
            min_usd = max(0, int(int(self.params.get("min_mrr_cents", 100_000)) / 100))
            max_usd = max(min_usd, int(int(self.params.get("max_mrr_cents", 8_000_000)) / 100))
            return min_usd, max_usd
        return 1_000, 80_000

    def _is_filtered_out(self, row: dict[str, Any]) -> bool:
        exclude_anonymous = bool(self.params.get("exclude_anonymous", True))
        name = str(row.get("name") or "").strip()
        slug = str(row.get("slug") or "").strip()
        website = str(row.get("website") or "").strip()
        category = str(row.get("category") or "").strip().lower()

        if exclude_anonymous:
            lower_name = name.lower()
            lower_slug = slug.lower()
            if not website or not website.startswith(("http://", "https://")) or "trustmrr.com" in website.lower():
                return True
            if any(tok in lower_name or tok in lower_slug for tok in TRUSTMRR_ANONYMOUS_TOKENS):
                return True

        exclude_cats = {
            str(c).strip().lower()
            for c in (self.params.get("exclude_categories") or TRUSTMRR_DEFAULT_EXCLUDE_CATEGORIES)
            if str(c).strip()
        }
        if category and category in exclude_cats:
            return True
        return False

    async def _enrich_startup_detail(
        self,
        client: httpx.AsyncClient,
        slug: str,
        website: str,
    ) -> tuple[dict[str, Any], str, list[str]]:
        """拉取 TrustMRR `.md` 档案并轻量抓取官网/定价页文本，失败不阻塞主流程。"""
        md_info: dict[str, Any] = {}
        website_summary = ""
        pricing_hints: list[str] = []

        if slug:
            try:
                r_md = await client.get(
                    f"https://trustmrr.com/startup/{slug}.md",
                    headers={"Accept": "text/markdown,text/plain;q=0.9,*/*;q=0.8"},
                    timeout=8.0,
                )
                if r_md.status_code == 200 and len(r_md.text) > 100:
                    md_info = _parse_trustmrr_markdown(r_md.text)
                    pricing_hints.extend(md_info.get("pricing_hints") or [])
            except Exception as exc:
                logger.debug("TrustMRR .md 拉取跳过 (%s): %s", slug, exc)

        if website.startswith(("http://", "https://")):
            web_headers = {
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
                "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
            }
            try:
                r_home = await client.get(website, headers=web_headers, timeout=6.0)
                if r_home.status_code == 200 and "text/html" in (r_home.headers.get("content-type") or "").lower():
                    website_summary = _extract_html_summary(r_home.text, max_chars=900)
                    for hint in _extract_pricing_hints(r_home.text, max_items=4):
                        if hint not in pricing_hints:
                            pricing_hints.append(hint)
            except Exception as exc:
                logger.debug("TrustMRR 官网首页抓取跳过 (%s): %s", website, exc)

            # 如果首页没抓到明确价格数字，顺手探一次 /pricing
            if not pricing_hints:
                try:
                    pricing_url = urljoin(website.rstrip("/") + "/", "pricing")
                    r_price = await client.get(pricing_url, headers=web_headers, timeout=5.0)
                    if r_price.status_code == 200 and "text/html" in (r_price.headers.get("content-type") or "").lower():
                        hints = _extract_pricing_hints(r_price.text, max_items=5)
                        for hint in hints:
                            if hint not in pricing_hints:
                                pricing_hints.append(hint)
                except Exception:
                    pass

        return md_info, website_summary, pricing_hints[:5]

    async def collect(self) -> list[RawSignal]:
        token = (self.settings.trustmrr_token or "").strip()
        if not token:
            logger.info("TRUSTMRR_TOKEN 未配置，降级使用 WebCollector (Jina Reader) 抓取 TrustMRR")
            return await self._fallback_web_collect()

        min_mrr_usd, max_mrr_usd = self._resolve_mrr_bounds_usd()
        min_growth = self.params.get("min_growth")
        sort_by = str(self.params.get("sort", "growth-desc")).strip() or "growth-desc"
        sort_modes_raw = [
            str(s).strip()
            for s in (self.params.get("sort_modes") or [])
            if str(s).strip()
        ]
        per_page = min(10, max(1, int(self.params.get("per_page", 10))))
        max_pages = max(1, int(self.params.get("max_api_pages", 2)))
        max_page_depth = max(1, int(self.params.get("max_page_depth", 5)))
        pages_per_category = max(1, min(3, int(self.params.get("pages_per_category", 1))))
        max_items = max(1, int(self.params.get("max_items", 25)))
        min_interval = max(0.0, float(self.params.get("rate_limit_seconds", 6.2)))
        categories_raw = [str(c).strip() for c in (self.params.get("categories") or []) if str(c).strip()]
        max_cats_per_run = max(1, int(self.params.get("max_categories_per_run", 3)))
        include_for_sale = bool(self.params.get("include_for_sale", False))
        detail_enrich_limit = max(0, int(self.params.get("detail_enrich_limit", 12)))

        # 读取有状态游标（由 main.py 每次运行后推进），实现多页深翻 + 排序模式轮换 + 类目轮换
        adaptive_state = (
            self.params.get("_adaptive") if isinstance(self.params.get("_adaptive"), dict) else {}
        )
        try:
            page_cursor = max(1, int(adaptive_state.get("page_cursor") or 1))
        except (TypeError, ValueError):
            page_cursor = 1
        if page_cursor > max_page_depth:
            page_cursor = ((page_cursor - 1) % max_page_depth) + 1

        try:
            sort_cursor = int(adaptive_state.get("sort_cursor") or 0)
        except (TypeError, ValueError):
            sort_cursor = 0
        active_sort = (
            sort_modes_raw[sort_cursor % len(sort_modes_raw)]
            if sort_modes_raw
            else sort_by
        )

        # 构造本次 API 查询计划：支持按类目游标轮换 + 逐日深翻分页 + 排序模式切换，避免反复只扫第 1 页
        query_plan: list[dict[str, Any]] = []
        if categories_raw:
            try:
                cat_cursor = int(
                    adaptive_state.get("category_cursor")
                    if adaptive_state.get("category_cursor") is not None
                    else datetime.now(timezone.utc).timetuple().tm_yday
                )
            except (TypeError, ValueError):
                cat_cursor = datetime.now(timezone.utc).timetuple().tm_yday
            rotated_cats = [
                categories_raw[(cat_cursor + i) % len(categories_raw)]
                for i in range(min(max_cats_per_run, len(categories_raw)))
            ]
            for cat in rotated_cats:
                for p_off in range(pages_per_category):
                    page_num = ((page_cursor - 1 + p_off) % max_page_depth) + 1
                    q: dict[str, Any] = {
                        "minMrr": min_mrr_usd,
                        "maxMrr": max_mrr_usd,
                        "category": cat,
                        "sort": active_sort,
                        "limit": per_page,
                        "page": page_num,
                    }
                    if min_growth is not None and active_sort != "newest":
                        q["minGrowth"] = float(min_growth)
                    query_plan.append(q)
            if include_for_sale:
                query_plan.append(
                    {
                        "minMrr": min_mrr_usd,
                        "maxMrr": max_mrr_usd,
                        "onSale": "true",
                        "sort": "listed-desc",
                        "limit": per_page,
                        "page": ((page_cursor - 1) % min(3, max_page_depth)) + 1,
                    }
                )
        else:
            for p_off in range(max_pages):
                page_num = ((page_cursor - 1 + p_off) % max_page_depth) + 1 if adaptive_state.get("page_cursor") else (p_off + 1)
                q = {
                    "minMrr": min_mrr_usd,
                    "maxMrr": max_mrr_usd,
                    "sort": active_sort,
                    "limit": per_page,
                    "page": page_num,
                }
                if min_growth is not None and active_sort != "newest":
                    q["minGrowth"] = float(min_growth)
                query_plan.append(q)

        api_headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "opportunity-radar/2.2",
        }
        deduped_rows: dict[str, dict[str, Any]] = {}
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(20.0, connect=8.0),
            follow_redirects=True,
        ) as client:
            for idx, query in enumerate(query_plan):
                if idx > 0 and min_interval > 0:
                    await asyncio.sleep(min_interval)
                try:
                    resp = await client.get(self.API_URL, params=query, headers=api_headers)
                    if resp.status_code in (401, 403, 429):
                        logger.warning(
                            "TrustMRR API 返回 %s，停止翻页并在空结果时降级 Jina Reader",
                            resp.status_code,
                        )
                        break
                    resp.raise_for_status()
                    payload = resp.json()
                except Exception as exc:
                    logger.warning("TrustMRR API 请求失败 (query=%s): %s", query, exc)
                    break

                batch = payload.get("data") if isinstance(payload, dict) else None
                if not isinstance(batch, list) or not batch:
                    if not categories_raw:
                        break
                    continue
                for row in batch:
                    if not isinstance(row, dict):
                        continue
                    if self._is_filtered_out(row):
                        continue
                    key = str(row.get("slug") or row.get("website") or row.get("name") or "").strip().lower()
                    if key and key not in deduped_rows:
                        deduped_rows[key] = row
                meta = payload.get("meta") if isinstance(payload, dict) else {}
                if not categories_raw and not bool(meta.get("hasMore")):
                    break
                if len(deduped_rows) >= max_items:
                    break

            if not deduped_rows:
                return await self._fallback_web_collect()

            selected_rows = list(deduped_rows.values())[:max_items]
            candidate_urls = [
                str(r.get("website") or f"https://trustmrr.com/startup/{r.get('slug') or ''}").strip()
                for r in selected_rows
            ]
            existing_hashes = (
                self.existing_hash_lookup([_hash_url(u) for u in candidate_urls if u])
                if self.existing_hash_lookup
                else set()
            )

            fresh_rows: list[tuple[dict[str, Any], str]] = []
            for row, target_url in zip(selected_rows, candidate_urls):
                if not target_url or _hash_url(target_url) in existing_hashes:
                    continue
                fresh_rows.append((row, target_url))

            # 并发抓取 .md 档案 + 官网/定价页（限制并发数防止过载）
            detail_sem = asyncio.Semaphore(4)

            async def _fetch_detail(i: int, row: dict[str, Any], target_url: str) -> tuple[dict[str, Any], str, list[str]]:
                if i >= detail_enrich_limit:
                    return {}, "", []
                slug = str(row.get("slug") or "").strip()
                async with detail_sem:
                    return await self._enrich_startup_detail(client, slug, target_url)

            enriched_details = await asyncio.gather(
                *(_fetch_detail(i, r, u) for i, (r, u) in enumerate(fresh_rows))
            )

        signals: list[RawSignal] = []
        for (row, target_url), (md_info, website_summary, pricing_hints) in zip(fresh_rows, enriched_details):
            name = str(row.get("name") or row.get("slug") or "Unnamed Startup").strip()
            slug = str(row.get("slug") or "").strip()
            trustmrr_url = f"https://trustmrr.com/startup/{slug}" if slug else "https://trustmrr.com/"

            revenue = row.get("revenue") if isinstance(row.get("revenue"), dict) else {}
            mrr_usd = _parse_usd(revenue.get("mrr"))
            rev30_usd = _parse_usd(revenue.get("last30Days") or revenue.get("revenue30d")) or md_info.get("revenue_30d_usd")
            total_rev_usd = _parse_usd(revenue.get("total")) or md_info.get("total_revenue_usd")
            rev12m_usd = md_info.get("revenue_12m_usd")
            growth30d = row.get("growth30d")
            asking_usd = _parse_usd(row.get("askingPrice"))
            on_sale = bool(row.get("onSale"))
            payment_provider = str(row.get("paymentProvider") or md_info.get("verified_provider") or "").strip()
            category = str(row.get("category") or "").strip()
            description = str(md_info.get("description") or row.get("description") or "").strip()
            founded = _parse_iso_datetime(row.get("foundedDate") or row.get("firstListedAt"))
            customers = md_info.get("customers")
            x_followers = md_info.get("x_followers")

            lines = [
                f"产品名称: {name}",
                f"官网: {target_url}",
                f"TrustMRR 验证页: {trustmrr_url}",
                "证据等级: verified_web_revenue（第三方支付 API 直连验证的网页端真实流水，确认该网页赛道已有真实付费客户；请重点评估能否切分单点高频功能、垂直场景平替或收购改造/信息差切口）",
            ]
            if mrr_usd is not None:
                lines.append(f"月经常性收入 (MRR): ${mrr_usd:,.2f}/月")
            if rev30_usd is not None:
                lines.append(f"近 30 天核验营收: ${rev30_usd:,.2f}")
            if rev12m_usd is not None:
                lines.append(f"近 12 个月核验营收: ${rev12m_usd:,.2f}")
            if growth30d is not None:
                lines.append(f"30 天增速: {float(growth30d):.1f}%")
            if total_rev_usd is not None:
                lines.append(f"累计核验营收: ${total_rev_usd:,.2f}")
            if customers is not None:
                lines.append(f"付费客户数: {customers}")
            if pricing_hints:
                lines.append(f"官网定价线索: {' | '.join(pricing_hints)}")
            if payment_provider:
                lines.append(f"支付核验渠道: {payment_provider}")
            if category:
                lines.append(f"赛道分类: {category}")
            if md_info.get("target_audience"):
                lines.append(f"目标客群: {md_info['target_audience']}")
            if x_followers is not None:
                warn = "（注意：创始人 X 粉丝较高，需评估是否强依赖个人 IP 流量）" if x_followers >= 20000 else ""
                lines.append(f"创始人 X 粉丝数: {x_followers:,}{warn}")
            if on_sale:
                asking_str = f" (要价 ${asking_usd:,.0f})" if asking_usd is not None else ""
                lines.append(f"挂牌出售中: 是{asking_str}（需关注是否因获客枯竭或高流失离场）")
            if description:
                lines.append(f"产品简介: {description}")
            if website_summary:
                lines.append(f"\n官网首页摘要:\n{website_summary}")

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
                        "evidence_subtype": "verified_web_revenue",
                        "revenue_channel": "web",
                        "api_verified": True,
                        "mrr_usd": mrr_usd,
                        "revenue_30d_usd": rev30_usd,
                        "revenue_12m_usd": rev12m_usd,
                        "total_revenue_usd": total_rev_usd,
                        "growth_30d_pct": round(float(growth30d), 2) if growth30d is not None else None,
                        "customers": customers,
                        "pricing_hints": pricing_hints,
                        "x_followers": x_followers,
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


class MicronsCollector(BaseCollector):
    """v2.2 Microns.io 盈利微 SaaS / AI 工具挂牌采集器（零反爬，直出 ARR/MRR/客户数/竞品/技术栈）。"""

    DEFAULT_LISTING_PAGES: tuple[str, ...] = (
        "https://www.microns.io/online-businesses-and-startups-for-sale",
        "https://www.microns.io/categories/saas",
    )

    @staticmethod
    def _parse_listing_detail(html: str, url: str) -> dict[str, Any] | None:
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "noscript", "svg"]):
            tag.decompose()
        lines = [line.strip() for line in soup.get_text("\n").splitlines() if line.strip()]
        if len(lines) < 10:
            return None

        h1 = soup.find("h1")
        title = h1.get_text(" ", strip=True) if h1 else ""
        if not title and soup.title:
            title = re.sub(r"\s+For Sale.*$", "", soup.title.get_text(" ", strip=True), flags=re.I)
        if not title:
            return None

        # 提取 label -> 前一行值（Microns 的 KPI 卡片是 Value 在前、Label 在后）
        def _find_prev_value(labels: set[str]) -> str:
            for idx, line in enumerate(lines):
                if line.lower() in labels and idx > 0:
                    cand = lines[idx - 1]
                    if cand and cand.lower() not in labels:
                        return cand
            return ""

        def _find_next_section(label_prefix: str, stop_labels: set[str]) -> str:
            low_prefix = label_prefix.lower()
            for idx, line in enumerate(lines):
                if line.lower() == low_prefix:
                    collected: list[str] = []
                    for nxt in lines[idx + 1 : idx + 6]:
                        if nxt.lower() in stop_labels:
                            break
                        collected.append(nxt)
                    return " ".join(collected).strip()
            return ""

        # 处理两行拆开的小标题如 "Target" + "Audience"、"Asking Price" + "Reasoning"
        merged_lines: list[str] = []
        i = 0
        while i < len(lines):
            if i + 1 < len(lines) and (lines[i], lines[i + 1]) in {
                ("Target", "Audience"),
                ("Asking Price", "Reasoning"),
                ("Reason", "for Selling"),
                ("Business", "Model"),
                ("Growth", "Opportunity"),
                ("Tech", "Stack"),
            }:
                merged_lines.append(f"{lines[i]} {lines[i + 1]}")
                i += 2
            else:
                merged_lines.append(lines[i])
                i += 1
        lines = merged_lines

        stop_headers = {
            "business model",
            "target audience",
            "asking price reasoning",
            "reason for selling",
            "growth opportunity",
            "competitors",
            "tech stack",
            "traffic metrics",
            "revenue metrics",
            "how it works",
            "founder details",
            "main metrics",
            "30 days free support from seller",
            "overview",
        }

        arr_raw = _find_prev_value({"arr", "ttm revenue"})
        asking_raw = _find_prev_value({"asking price"})
        customers_raw = _find_prev_value({"customers", "number of customers"})
        launched_raw = _find_prev_value({"launched"})

        arr_usd = _parse_dollar_amount_text(arr_raw)
        asking_usd = _parse_dollar_amount_text(asking_raw)
        customers_digits = re.sub(r"[^0-9]", "", customers_raw)
        customers = int(customers_digits) if customers_digits else None
        already_sold = any("already sold" in ln.lower() for ln in lines)

        # 提取一句话简介（通常在 h1 后 1-3 行）
        listing_type = ""
        summary = ""
        for idx, line in enumerate(lines):
            if line == title:
                if idx + 1 < len(lines):
                    cand_type = lines[idx + 1]
                    if len(cand_type) <= 40:
                        listing_type = cand_type
                if idx + 2 < len(lines):
                    cand_sum = lines[idx + 2]
                    if len(cand_sum) >= 15 and cand_sum.lower() not in ("published on", "main metrics"):
                        summary = cand_sum
                break

        business_model = _find_next_section("business model", stop_headers)
        target_audience = _find_next_section("target audience", stop_headers)
        reasoning = _find_next_section("asking price reasoning", stop_headers)
        growth_opp = _find_next_section("growth opportunity", stop_headers)
        competitors = _find_next_section("competitors", stop_headers)
        tech_stack = _find_next_section("tech stack", stop_headers)

        return {
            "url": url,
            "title": title,
            "listing_type": listing_type,
            "summary": summary,
            "arr_usd": arr_usd,
            "mrr_usd": round(arr_usd / 12.0, 2) if arr_usd is not None else None,
            "asking_price_usd": asking_usd,
            "customers": customers,
            "launched": launched_raw,
            "already_sold": already_sold,
            "business_model": business_model,
            "target_audience": target_audience,
            "reasoning": reasoning,
            "growth_opportunity": growth_opp,
            "competitors": competitors,
            "tech_stack": tech_stack,
        }

    async def collect(self) -> list[RawSignal]:
        pages = list(self.params.get("target_pages") or self.DEFAULT_LISTING_PAGES)
        max_listings = max(1, int(self.params.get("max_listings", 12)))
        min_arr_usd = float(self.params.get("min_arr_usd", 500))
        exclude_sold = bool(self.params.get("exclude_sold", False))

        headers = {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
        }
        listing_urls: list[str] = []
        seen_urls: set[str] = set()

        async with httpx.AsyncClient(
            timeout=httpx.Timeout(18.0, connect=8.0),
            follow_redirects=True,
            headers=headers,
        ) as client:
            for page_url in pages:
                try:
                    resp = await client.get(page_url)
                    if resp.status_code != 200:
                        logger.warning("Microns 列表页返回 %s: %s", resp.status_code, page_url)
                        continue
                    soup = BeautifulSoup(resp.text, "html.parser")
                    for a in soup.select('a[href*="/startup-listings/"]'):
                        href = str(a.get("href") or "").strip()
                        if not href:
                            continue
                        full_url = urljoin(page_url, href).split("?")[0].rstrip("/")
                        if full_url not in seen_urls:
                            seen_urls.add(full_url)
                            listing_urls.append(full_url)
                except Exception as exc:
                    logger.warning("Microns 列表页抓取失败 (%s): %s", page_url, exc)

            if not listing_urls:
                return []

            existing_hashes = (
                self.existing_hash_lookup([_hash_url(u) for u in listing_urls])
                if self.existing_hash_lookup
                else set()
            )
            fresh_urls = [u for u in listing_urls if _hash_url(u) not in existing_hashes][:max_listings]
            if not fresh_urls:
                return []

            sem = asyncio.Semaphore(4)

            async def _fetch_one(url: str) -> dict[str, Any] | None:
                async with sem:
                    try:
                        r = await client.get(url)
                        if r.status_code != 200:
                            return None
                        return self._parse_listing_detail(r.text, url)
                    except Exception as exc:
                        logger.debug("Microns 详情页跳过 (%s): %s", url, exc)
                        return None

            parsed_list = await asyncio.gather(*(_fetch_one(u) for u in fresh_urls))

        allow_money_plays = bool(self.params.get("allow_money_plays", False))
        blocked_types = (
            {"newsletter", "youtube channel", "podcast", "dropshipping"}
            if allow_money_plays
            else _MICRONS_NON_TOOL_TYPES
        )

        signals: list[RawSignal] = []
        for item in parsed_list:
            if not item:
                continue
            listing_type_low = str(item.get("listing_type") or "").strip().lower()
            if listing_type_low in blocked_types:
                continue
            if exclude_sold and item.get("already_sold"):
                continue
            arr_usd = item.get("arr_usd")
            if arr_usd is None or arr_usd < min_arr_usd:
                continue

            mrr_usd = item.get("mrr_usd")
            asking_usd = item.get("asking_price_usd")
            customers = item.get("customers")
            title = str(item["title"])

            lines = [
                f"挂牌微项目: {title} ({item.get('listing_type') or 'Micro-SaaS'})",
                f"Microns 详情页: {item['url']}",
                "证据等级: verified_web_revenue（Microns 盈利网页微项目真实挂牌披露营收、客群与竞品清单，直接验证细分需求有人愿意付费，适合评估网页工具复制或收购改造/内容变现思路）",
                f"年经常性/TTM 营收 (ARR): ${arr_usd:,.0f}/年（折合月均约 ${mrr_usd:,.0f}/月）",
            ]
            if asking_usd is not None:
                lines.append(f"挂牌要价: ${asking_usd:,.0f}")
            if customers is not None:
                lines.append(f"付费客户数: {customers}")
            if item.get("launched"):
                lines.append(f"上线年份: {item['launched']}")
            if item.get("already_sold"):
                lines.append("交易状态: 已成交（证明不仅有用户付钱，还有买家溢价收购该细分品类）")
            if item.get("summary"):
                lines.append(f"一句话简介: {item['summary']}")
            if item.get("business_model"):
                lines.append(f"变现模式: {item['business_model']}")
            if item.get("target_audience"):
                lines.append(f"目标用户: {item['target_audience']}")
            if item.get("competitors"):
                lines.append(f"卖家披露的直接竞品: {item['competitors']}")
            if item.get("tech_stack"):
                lines.append(f"技术栈: {item['tech_stack']}")
            if item.get("reasoning"):
                lines.append(f"项目亮点与估值依据: {item['reasoning']}")
            if item.get("growth_opportunity"):
                lines.append(f"增长/冷启动空间: {item['growth_opportunity']}")

            signals.append(
                RawSignal(
                    source_platform="microns",
                    source_name=self.source_name,
                    url=item["url"],
                    title=f"{title} — ARR ${arr_usd:,.0f}/yr (~${mrr_usd:,.0f}/mo, {item.get('listing_type') or 'Micro-SaaS'})",
                    raw_content=truncate_text("\n".join(lines), 4000),
                    author="Microns.io",
                    engagement_meta={
                        "evidence_level": "verified_revenue",
                        "evidence_subtype": "verified_web_revenue",
                        "revenue_channel": "web",
                        "arr_usd": arr_usd,
                        "mrr_usd": mrr_usd,
                        "asking_price_usd": asking_usd,
                        "customers": customers,
                        "listing_type": item.get("listing_type"),
                        "already_sold": bool(item.get("already_sold")),
                        "business_model": item.get("business_model"),
                        "competitors": item.get("competitors"),
                        "tech_stack": item.get("tech_stack"),
                    },
                    published_at=datetime.now(timezone.utc),
                )
            )
        return signals


class AppStoreGrossingCollector(BaseCollector):
    """v2.2 Apple App Store 美区畅销榜采集器（官方免费 JSON API，真金白银内购流水排序）。
    剔除科技巨头与纯 VPN/清理垃圾应用，捕捉已验证强付费刚需的垂直工具，用于评估海外 Web / Chrome 轻量化平替机会。
    """

    RSS_URL_TEMPLATE = "https://itunes.apple.com/{country}/rss/topgrossingapplications/limit={limit}/genre={genre_id}/json"
    LOOKUP_URL = "https://itunes.apple.com/lookup"

    def _is_excluded_app(self, name: str, developer: str) -> bool:
        dev_low = (developer or "").strip().lower()
        name_low = (name or "").strip().lower()
        extra_devs = [str(x).lower() for x in (self.params.get("exclude_developers") or [])]
        extra_titles = [str(x).lower() for x in (self.params.get("exclude_title_tokens") or [])]
        if any(tok in dev_low for tok in (*APPSTORE_DEFAULT_EXCLUDE_DEVELOPERS, *extra_devs)):
            return True
        if any(tok in name_low for tok in (*APPSTORE_DEFAULT_EXCLUDE_TITLE_TOKENS, *extra_titles)):
            return True
        return False

    async def collect(self) -> list[RawSignal]:
        country = str(self.params.get("country", "us")).strip().lower() or "us"
        genre_ids = [int(g) for g in (self.params.get("genre_ids") or [6007, 6002, 6027, 6008])]
        limit_per_genre = min(100, max(10, int(self.params.get("limit_per_genre", 40))))
        max_items = max(1, int(self.params.get("max_items", 20)))
        min_rating_count = max(0, int(self.params.get("min_rating_count", 100)))

        raw_entries: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        async with httpx.AsyncClient(
            timeout=httpx.Timeout(18.0, connect=8.0),
            follow_redirects=True,
            headers={"User-Agent": "opportunity-radar/2.2"},
        ) as client:
            for genre_id in genre_ids:
                rss_url = self.RSS_URL_TEMPLATE.format(
                    country=country,
                    limit=limit_per_genre,
                    genre_id=genre_id,
                )
                try:
                    resp = await client.get(rss_url)
                    if resp.status_code != 200:
                        logger.warning("App Store Grossing RSS 返回 %s (genre=%s)", resp.status_code, genre_id)
                        continue
                    entries = (resp.json().get("feed") or {}).get("entry") or []
                    if isinstance(entries, dict):
                        entries = [entries]
                except Exception as exc:
                    logger.warning("App Store Grossing RSS 请求失败 (genre=%s): %s", genre_id, exc)
                    continue

                for rank, entry in enumerate(entries, start=1):
                    if not isinstance(entry, dict):
                        continue
                    app_id = str(((entry.get("id") or {}).get("attributes") or {}).get("im:id") or "").strip()
                    name = str((entry.get("im:name") or {}).get("label") or "").strip()
                    developer = str((entry.get("im:artist") or {}).get("label") or "").strip()
                    summary = str((entry.get("summary") or {}).get("label") or "").strip()
                    app_url = str((entry.get("id") or {}).get("label") or "").strip()
                    price_label = str((entry.get("im:price") or {}).get("label") or "Free / In-App Purchases").strip()

                    if not app_id or app_id in seen_ids or not app_url:
                        continue
                    if self._is_excluded_app(name, developer):
                        continue
                    seen_ids.add(app_id)
                    raw_entries.append(
                        {
                            "app_id": app_id,
                            "name": name,
                            "developer": developer,
                            "summary": summary,
                            "url": app_url,
                            "price_label": price_label,
                            "grossing_rank": rank,
                            "genre_id": genre_id,
                            "genre_label": APPSTORE_GENRE_LABELS.get(genre_id, f"Genre {genre_id}"),
                        }
                    )

            if not raw_entries:
                return []

            existing_hashes = (
                self.existing_hash_lookup([_hash_url(e["url"]) for e in raw_entries])
                if self.existing_hash_lookup
                else set()
            )
            fresh_entries = [e for e in raw_entries if _hash_url(e["url"]) not in existing_hashes]
            # 按畅销榜名次靠前优先，兼顾多类目
            fresh_entries.sort(key=lambda x: (x["grossing_rank"], x["genre_id"]))
            fresh_entries = fresh_entries[: max_items * 2]
            if not fresh_entries:
                return []

            # 一次批量 Lookup 获取评分人数、星级、上架时间、定价与详情简介
            lookup_map: dict[str, dict[str, Any]] = {}
            batch_ids = [e["app_id"] for e in fresh_entries[:50]]
            try:
                r_lkp = await client.get(
                    self.LOOKUP_URL,
                    params={"id": ",".join(batch_ids), "country": country},
                )
                if r_lkp.status_code == 200:
                    for row in r_lkp.json().get("results") or []:
                        if isinstance(row, dict) and row.get("trackId"):
                            lookup_map[str(row["trackId"])] = row
            except Exception as exc:
                logger.debug("iTunes Lookup 批量补全跳过: %s", exc)

        signals: list[RawSignal] = []
        for entry in fresh_entries:
            if len(signals) >= max_items:
                break
            lkp = lookup_map.get(entry["app_id"]) or {}
            rating_count = int(lkp.get("userRatingCount") or 0)
            avg_rating = lkp.get("averageUserRating")
            if lookup_map and rating_count < min_rating_count:
                continue

            full_desc = str(lkp.get("description") or entry["summary"] or "").strip()
            pricing_hints = _extract_pricing_hints(full_desc, max_items=4)
            release_dt = _parse_iso_datetime(lkp.get("releaseDate"))
            seller = str(lkp.get("sellerName") or entry["developer"] or "").strip()
            formatted_price = str(lkp.get("formattedPrice") or entry["price_label"]).strip()
            canonical_url = str(lkp.get("trackViewUrl") or entry["url"]).strip()

            lines = [
                f"畅销榜工具 App: {entry['name']}",
                f"App Store 链接: {canonical_url}",
                f"美区畅销榜排名: #{entry['grossing_rank']} ({entry['genre_label']})",
                "证据等级: app_store_revenue（Apple App Store 美国区 Top Grossing 畅销榜按移动端内购/订阅流水排序，仅证明品类在移动端有人付费，迁移到 Web 网页端存在获客与场景差异；盈利分默认封顶 24，除非外部核验确认已有网页竞品付费墙；请严格审查是否真的可网页化，剔除强依赖手机硬件/系统权限/通讯录/相册常驻的应用）",
                f"开发商: {seller or '未知'} | 下载标价: {formatted_price}（含应用内订阅/购买）",
            ]
            if rating_count:
                rating_str = f"{float(avg_rating):.2f}★" if avg_rating is not None else "未知"
                lines.append(f"用户口碑规模: {rating_str}（{rating_count:,} 条评分）")
            if release_dt:
                lines.append(f"首次上架时间: {release_dt.strftime('%Y-%m-%d')}")
            if pricing_hints:
                lines.append(f"简介中披露的订阅/内购价位: {' | '.join(pricing_hints)}")
            if full_desc:
                lines.append(f"\n产品核心功能简介:\n{truncate_text(full_desc, 2200)}")

            signals.append(
                RawSignal(
                    source_platform="appstore_grossing",
                    source_name=self.source_name,
                    url=canonical_url,
                    title=f"[App Store 美区畅销 #{entry['grossing_rank']} · {entry['genre_label'].split(' ')[0]}] {entry['name']}",
                    raw_content=truncate_text("\n".join(lines), 4000),
                    author=seller or None,
                    engagement_meta={
                        "evidence_level": "verified_revenue",
                        "evidence_subtype": "app_store_revenue",
                        "revenue_channel": "app_store",
                        "grossing_rank": entry["grossing_rank"],
                        "genre_id": entry["genre_id"],
                        "genre": entry["genre_label"],
                        "rating": round(float(avg_rating), 2) if avg_rating is not None else None,
                        "rating_count": rating_count,
                        "developer": seller,
                        "price_label": formatted_price,
                        "pricing_hints": pricing_hints,
                        "app_id": entry["app_id"],
                    },
                    published_at=release_dt or datetime.now(timezone.utc),
                )
            )
        return signals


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
    """Plan A+ / v2.2 Google CrUX 官方月度黑马流量发现采集器（含成人/盗版过滤与定价线索抽取）。"""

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
            headers={"User-Agent": "opportunity-radar/2.2"},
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
                pricing_hints: list[str] = []
                if idx < enrich_jina_limit:
                    try:
                        resp = await client.get(f"https://r.jina.ai/{url}")
                        if resp.status_code == 200:
                            if is_blocked_crux_page(resp.text):
                                logger.info("CrUX 黑马站过滤脏页/空页: %s", domain)
                                continue
                            homepage_summary = truncate_text(resp.text, 1600)
                            pricing_hints = _extract_pricing_hints(resp.text, max_items=4)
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
                if pricing_hints:
                    lines.append(f"首页定价线索: {' | '.join(pricing_hints)}")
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
                            "pricing_hints": pricing_hints,
                        },
                        published_at=datetime.now(timezone.utc),
                    )
                )
        return signals


_FLIPPA_LISTING_URL_RE = re.compile(r"https?://(?:www\.)?flippa\.com/(\d{6,10})(?:-[^\s\)\]>\"']*)?", re.IGNORECASE)


class FlippaCollector(BaseCollector):
    """P2 (v2.3) Flippa 盈利站点与在线生意挂牌采集器（支持 Apify Actor 与免费 Jina 公开列表降级）。
    重点挖掘有真实月利润、流量与明确变现模式（Content/Affiliate/Directory/SaaS）的网站，覆盖「工具产品」与「赚钱思路（内容站/收购改造）」。
    """

    DEFAULT_SEARCH_URLS = (
        "https://flippa.com/search?filter%5Bproperty_type%5D=website,saas,starter_site&filter%5Bstatus%5D=open&sort_alias=most_active",
    )

    @staticmethod
    def _parse_money_field(item: dict[str, Any], *keys: str) -> float | None:
        for k in keys:
            val = item.get(k)
            if val is None or val == "":
                continue
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                return round(float(val), 2)
            parsed = _parse_dollar_amount_text(str(val))
            if parsed is not None:
                return parsed
            parsed_raw = _parse_usd(val)
            if parsed_raw is not None:
                return parsed_raw
        return None

    def _normalize_apify_item(self, item: dict[str, Any], min_monthly_profit: float) -> RawSignal | None:
        url = str(item.get("url") or item.get("listingUrl") or item.get("listing_url") or "").strip()
        if not url.startswith(("http://", "https://")):
            lid = str(item.get("id") or item.get("listing_id") or "").strip()
            if lid:
                url = f"https://flippa.com/{lid}"
            else:
                return None

        title = str(item.get("title") or item.get("property_name") or item.get("name") or "").strip()
        if not title:
            return None

        monthly_profit = self._parse_money_field(
            item, "profit_per_month", "monthlyProfit", "monthly_profit", "net_profit", "avg_profit"
        )
        monthly_revenue = self._parse_money_field(
            item, "revenue_per_month", "monthlyRevenue", "monthly_revenue", "avg_revenue"
        )
        asking_price = self._parse_money_field(
            item, "price", "askingPrice", "asking_price", "current_price", "buy_it_now_price"
        )

        best_monthly = monthly_profit if monthly_profit is not None else monthly_revenue
        if min_monthly_profit > 0 and best_monthly is not None and best_monthly < min_monthly_profit:
            return None

        prop_type = str(item.get("property_type") or item.get("type") or item.get("category") or "Website").strip()
        monetization = item.get("monetization") or item.get("monetizationMethods") or item.get("monetization_type")
        if isinstance(monetization, list):
            monetization_str = ", ".join(str(m).strip() for m in monetization if str(m).strip())
        else:
            monetization_str = str(monetization or "").strip()
        summary = str(item.get("summary") or item.get("description") or "").strip()
        page_views = item.get("page_views_per_month") or item.get("monthlyPageViews") or item.get("pageviews")
        site_age = item.get("site_age") or item.get("ageMonths") or item.get("age")

        lines = [
            f"Flippa 盈利站点挂牌: {title} ({prop_type})",
            f"挂牌链接: {url}",
            "证据等级: verified_web_revenue（Flippa 在线网站交易市场公开挂牌，披露月利润/月营收、变现模式与流量，既可作为网页工具立项参考，也适合评估内容站/目录站/收购改造等赚钱思路）",
        ]
        if monthly_profit is not None:
            lines.append(f"月净利润 (Net Profit): ${monthly_profit:,.0f}/月")
        if monthly_revenue is not None:
            lines.append(f"月营收 (Revenue): ${monthly_revenue:,.0f}/月")
        if asking_price is not None:
            lines.append(f"挂牌/当前价: ${asking_price:,.0f}")
        if monetization_str:
            lines.append(f"变现方式: {monetization_str}")
        if page_views:
            lines.append(f"月浏览量 (Page Views): {page_views}")
        if site_age:
            lines.append(f"站点年龄: {site_age}")
        if summary:
            lines.append(f"\n挂牌简介:\n{truncate_text(summary, 2000)}")

        rev_label = (
            f"Profit ${monthly_profit:,.0f}/mo"
            if monthly_profit is not None
            else (f"Rev ${monthly_revenue:,.0f}/mo" if monthly_revenue is not None else prop_type)
        )
        return RawSignal(
            source_platform="flippa",
            source_name=self.source_name,
            url=url,
            title=f"[Flippa · {rev_label}] {title}"[:500],
            raw_content=truncate_text("\n".join(lines), 4000),
            author="Flippa",
            engagement_meta={
                "evidence_level": "verified_revenue",
                "evidence_subtype": "verified_web_revenue",
                "revenue_channel": "web",
                "monthly_profit_usd": monthly_profit,
                "mrr_usd": monthly_revenue if monthly_revenue is not None else monthly_profit,
                "asking_price_usd": asking_price,
                "monetization_type": monetization_str or prop_type,
                "listing_type": prop_type,
                "page_views": page_views,
            },
            published_at=datetime.now(timezone.utc),
        )

    def _parse_jina_markdown(self, markdown: str, max_items: int, min_monthly_profit: float) -> list[RawSignal]:
        if not markdown or not markdown.strip():
            return []
        lines = markdown.splitlines()
        seen_ids: set[str] = set()
        signals: list[RawSignal] = []

        for idx, line in enumerate(lines):
            for match in _FLIPPA_LISTING_URL_RE.finditer(line):
                lid = match.group(1)
                if lid in seen_ids:
                    continue
                seen_ids.add(lid)
                url = match.group(0).rstrip(".,;:!?)\"'")
                ctx_lines = [ln.strip() for ln in lines[max(0, idx - 2) : min(len(lines), idx + 18)] if ln.strip()]
                ctx_text = "\n".join(ctx_lines)

                profit_m = re.search(
                    r"(?:net\s+profit|monthly\s+profit|profit)[\s:·\-a-zA-Z]{0,28}(\$\s?[0-9][0-9,]*(?:\.[0-9]+)?(?:\s*[kKmM](?![a-zA-Z]))?)",
                    ctx_text,
                    re.IGNORECASE,
                )
                rev_m = re.search(
                    r"(?:monthly\s+revenue|revenue|mrr)[\s:·\-a-zA-Z]{0,28}(\$\s?[0-9][0-9,]*(?:\.[0-9]+)?(?:\s*[kKmM](?![a-zA-Z]))?)",
                    ctx_text,
                    re.IGNORECASE,
                )
                price_m = re.search(
                    r"(?:asking\s+price|buy\s+now|price)[\s:·\-a-zA-Z]{0,24}(\$\s?[0-9][0-9,]*(?:\.[0-9]+)?(?:\s*[kKmM](?![a-zA-Z]))?)",
                    ctx_text,
                    re.IGNORECASE,
                )
                monthly_profit = _parse_dollar_amount_text(profit_m.group(1)) if profit_m else None
                monthly_rev = _parse_dollar_amount_text(rev_m.group(1)) if rev_m else None
                asking_price = _parse_dollar_amount_text(price_m.group(1)) if price_m else None

                best_monthly = monthly_profit if monthly_profit is not None else monthly_rev
                if min_monthly_profit > 0 and best_monthly is not None and best_monthly < min_monthly_profit:
                    continue
                if monthly_profit is None and monthly_rev is None and asking_price is None:
                    continue

                # 从锚文本或周边文本提炼标题
                title_clean = re.sub(r"!\[[^\]]*\]\([^)]+\)", " ", line)
                title_clean = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", title_clean)
                title_clean = re.sub(r"https?://\S+", " ", title_clean)
                title_clean = re.sub(r"[#*_>|`]+", " ", title_clean)
                title_clean = re.sub(r"\s+", " ", title_clean).strip(" -·:")
                if len(title_clean) < 6:
                    title_clean = f"Flippa Listing #{lid}"

                monetization_hits = [
                    m
                    for m in ("SaaS", "Affiliate", "Content", "AdSense", "Display Ads", "Directory", "Subscription", "Lead Gen")
                    if m.lower() in ctx_text.lower()
                ]
                monetization_str = ", ".join(monetization_hits) if monetization_hits else "Website"

                body_lines = [
                    f"Flippa 盈利站点挂牌: {title_clean}",
                    f"挂牌链接: {url}",
                    "证据等级: verified_web_revenue（Flippa 在线网站交易市场公开挂牌，披露月利润/月营收与变现方式）",
                ]
                if monthly_profit is not None:
                    body_lines.append(f"月净利润 (Net Profit): ${monthly_profit:,.0f}/月")
                if monthly_rev is not None:
                    body_lines.append(f"月营收 (Revenue): ${monthly_rev:,.0f}/月")
                if asking_price is not None:
                    body_lines.append(f"挂牌价: ${asking_price:,.0f}")
                body_lines.append(f"变现线索: {monetization_str}")
                body_lines.append(f"\n挂牌上下文摘录:\n{truncate_text(ctx_text, 1800)}")

                rev_tag = (
                    f"Profit ${monthly_profit:,.0f}/mo"
                    if monthly_profit is not None
                    else (f"Rev ${monthly_rev:,.0f}/mo" if monthly_rev is not None else f"Ask ${asking_price:,.0f}")
                )
                signals.append(
                    RawSignal(
                        source_platform="flippa",
                        source_name=self.source_name,
                        url=url,
                        title=f"[Flippa · {rev_tag}] {title_clean}"[:500],
                        raw_content=truncate_text("\n".join(body_lines), 4000),
                        author="Flippa",
                        engagement_meta={
                            "evidence_level": "verified_revenue",
                            "evidence_subtype": "verified_web_revenue",
                            "revenue_channel": "web",
                            "monthly_profit_usd": monthly_profit,
                            "mrr_usd": monthly_rev if monthly_rev is not None else monthly_profit,
                            "asking_price_usd": asking_price,
                            "monetization_type": monetization_str,
                        },
                        published_at=datetime.now(timezone.utc),
                    )
                )
                if len(signals) >= max_items:
                    return signals
        return signals

    async def collect(self) -> list[RawSignal]:
        max_items = max(1, int(self.params.get("max_items", 12)))
        min_monthly_profit = float(self.params.get("min_monthly_profit_usd", 200))
        actor_id = str(self.params.get("apify_actor") or "").strip()
        prefer_jina = bool(self.params.get("prefer_jina", False))

        async with httpx.AsyncClient(follow_redirects=True) as client:
            if actor_id and self.settings.apify_api_token.strip() and not prefer_jina:
                try:
                    normalized_actor = actor_id.replace("/", "~")
                    actor_input = dict(self.params.get("actor_input") or {})
                    actor_input.setdefault("maxItems", max_items)
                    resp = await client.post(
                        f"https://api.apify.com/v2/acts/{normalized_actor}/run-sync-get-dataset-items",
                        params={"limit": max_items},
                        headers={"Authorization": f"Bearer {self.settings.apify_api_token}"},
                        json=actor_input,
                        timeout=120.0,
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    if isinstance(data, list) and data:
                        out: list[RawSignal] = []
                        for item in data:
                            if not isinstance(item, dict):
                                continue
                            sig = self._normalize_apify_item(item, min_monthly_profit)
                            if sig:
                                out.append(sig)
                            if len(out) >= max_items:
                                break
                        if out:
                            return out
                except Exception as exc:
                    logger.warning("Flippa Apify 采集失败，自动降级 Jina 公开列表抓取: %s", exc)

            # 免费降级：Jina Reader 抓取 Flippa 公开检索页
            target_pages = list(self.params.get("target_pages") or self.DEFAULT_SEARCH_URLS)
            all_signals: list[RawSignal] = []
            seen_urls: set[str] = set()
            for page_url in target_pages:
                try:
                    resp = await client.get(
                        f"https://r.jina.ai/{page_url}",
                        headers={"User-Agent": "OpportunityRadar/2.3"},
                        timeout=35.0,
                    )
                    if resp.status_code != 200:
                        continue
                    parsed = self._parse_jina_markdown(resp.text, max_items, min_monthly_profit)
                    for sig in parsed:
                        u = str(sig.url)
                        if u not in seen_urls:
                            seen_urls.add(u)
                            all_signals.append(sig)
                        if len(all_signals) >= max_items:
                            break
                except Exception as exc:
                    logger.warning("Flippa 列表页抓取失败 (%s): %s", page_url, exc)
                if len(all_signals) >= max_items:
                    break
            return all_signals
