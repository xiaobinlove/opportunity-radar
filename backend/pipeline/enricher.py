from __future__ import annotations

import asyncio
import logging
import re
from typing import Any
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from collectors.crux_service import lookup_crux_rank, normalize_domain

logger = logging.getLogger(__name__)

_AGGREGATOR_HOSTS: frozenset[str] = frozenset(
    {
        "github.com",
        "news.ycombinator.com",
        "producthunt.com",
        "reddit.com",
        "old.reddit.com",
        "stackexchange.com",
        "stackoverflow.com",
        "chromewebstore.google.com",
        "chrome.google.com",
        "trustmrr.com",
        "uneed.best",
        "microlaunch.net",
        "wordpress.org",
        "x.com",
        "twitter.com",
        "youtube.com",
        "youtu.be",
    }
)

_STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "for",
    "from",
    "how",
    "i",
    "in",
    "is",
    "it",
    "looking",
    "my",
    "need",
    "of",
    "on",
    "or",
    "our",
    "that",
    "the",
    "there",
    "this",
    "to",
    "tool",
    "tools",
    "using",
    "want",
    "way",
    "we",
    "with",
    "would",
    "you",
    "your",
    "recommend",
    "alternative",
    "anyone",
    "help",
    # 平台/营收/公司名后缀噪音词（防止 TrustMRR/Microns/Flippa 标题污染检索词）
    "mrr",
    "arr",
    "mo",
    "month",
    "monthly",
    "yr",
    "year",
    "usd",
    "rev",
    "revenue",
    "profit",
    "stripe",
    "verified",
    "trustmrr",
    "microns",
    "flippa",
    "uneed",
    "microlaunch",
    "appstore",
    "github",
    "reddit",
    "hackernews",
    "buildinpublic",
    "llc",
    "fz",
    "inc",
    "ltd",
    "corp",
    "io",
    "com",
    "co",
    "app",
    "saas",
    "software",
    "startup",
    "microsaas",
    "artificial",
    "intelligence",
    "marketing",
    "design",
    "productivity",
    "no-code",
    "nocode",
    "listing",
    "for",
    "sale",
    "asking",
    "price",
}

_META_LABEL_MAP: list[tuple[str, str]] = [
    ("evidence_level", "证据级"),
    ("evidence_subtype", "证据细分"),
    ("revenue_channel", "收入渠道"),
    ("mrr_usd", "月MRR($)"),
    ("revenue_30d_usd", "30天营收($)"),
    ("arr_usd", "年ARR($)"),
    ("monthly_profit_usd", "月利润($)"),
    ("growth_30d_pct", "30天增速(%)"),
    ("customers", "付费客户数"),
    ("asking_price_usd", "挂牌价($)"),
    ("monetization_type", "变现类型"),
    ("grossing_rank", "美区畅销榜#"),
    ("revenue_hints", "自述收入"),
    ("rating", "评分"),
    ("rating_count", "评分数"),
    ("stars_today", "今日Star"),
    ("stars", "总Star"),
    ("stars_per_day", "日均Star"),
    ("score", "赞/分"),
    ("score_snapshot", "帖赞"),
    ("like_count", "点赞"),
    ("vote_count", "投票"),
    ("view_count", "浏览"),
    ("views", "浏览"),
    ("answer_count", "回答"),
    ("reply_count", "回复"),
    ("comments_snapshot", "评论"),
    ("subreddit", "板块"),
    ("plugin_slug", "插件"),
    ("site", "站点"),
    ("forum", "社区"),
]

_ENRICHER_PRICE_RE = re.compile(
    r"(?:\$\s?\d+(?:,\d{3})*(?:\.\d{1,2})?\s*(?:/\s*(?:mo|month|yr|year|week|wk|user|credit|one[- ]?time)|per\s+(?:month|year|user|credit)|lifetime|one[- ]?time)?)",
    re.IGNORECASE,
)
_PAID_TIER_KEYWORDS: tuple[str, ...] = (
    "/month",
    "/mo",
    "per month",
    "/year",
    "/yr",
    "buy credits",
    "credits pack",
    "pro plan",
    "paid plan",
    "subscribe",
    "one-time payment",
    "lifetime access",
    "billing",
    "checkout",
)
_FREE_TIER_KEYWORDS: tuple[str, ...] = (
    "free plan",
    "free tier",
    "free forever",
    "start for free",
    "try for free",
    "100% free",
    "completely free",
)


def format_structured_signal_meta(engagement_meta: dict[str, Any] | None) -> str:
    """将采集器抽取的结构化元数据格式化为单行事实摘要注入 Scorer。"""
    if not isinstance(engagement_meta, dict) or not engagement_meta:
        return "无结构化元数据"
    parts: list[str] = []
    for key, label in _META_LABEL_MAP:
        val = engagement_meta.get(key)
        if val is None or val == "" or key.startswith("_"):
            continue
        parts.append(f"{label}={val}")
    return " · ".join(parts) if parts else "无结构化元数据"


_FREE_PAGE_SIGNALS: tuple[tuple[str, str], ...] = (
    ("100% free", "宣称100%免费"),
    ("completely free", "宣称完全免费"),
    ("free forever", "宣称永久免费"),
    ("no watermark", "无水印"),
    ("without watermark", "无水印"),
    ("no sign up", "免注册"),
    ("no signup", "免注册"),
    ("no registration", "免注册"),
    ("no login", "免登录"),
    ("free online", "在线免费可用"),
    ("open source", "开源免费"),
)
_FREE_LIMIT_SIGNALS: tuple[tuple[str, str], ...] = (
    ("remove watermark", "免费版有水印"),
    ("with watermark", "免费版有水印"),
    ("daily limit", "有每日额度限制"),
    ("free limit", "有免费额度限制"),
    ("upgrade to pro", "需升级Pro解锁"),
    ("buy credits", "按点数付费"),
    ("sign up to download", "需注册才能下载"),
    ("sign in to download", "需登录才能下载"),
    ("file size limit", "有文件大小限制"),
    ("max file size", "有文件大小限制"),
)


def _clean_keyword_phrase(raw: str) -> str:
    """清洗单个英文搜索词，去掉平台标签、金额与多余标点。"""
    text = re.sub(r"\[[^\]]+\]", " ", str(raw or ""))
    text = re.sub(r"\$[\d,]+(?:\.\d+)?\s*[kKmM]?(?:/mo|/yr)?", " ", text)
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"[^A-Za-z0-9\s\-\+]", " ", text)
    tokens = [t for t in text.split() if t and t.lower() not in {"mrr", "arr", "trustmrr", "microns", "flippa", "stripe", "verified", "mo"}]
    cleaned = " ".join(tokens[:6]).strip()
    return cleaned if len(cleaned) >= 3 else ""


def _strip_revenue_title_noise(title: str) -> str:
    cleaned = re.sub(r"\[[^\]]+\]", " ", title)
    cleaned = re.sub(r"\(\+\d+\s*stars\)", " ", cleaned, flags=re.IGNORECASE)
    # 去掉 TrustMRR/Microns/Flippa 标题中括号内的营收/类目段，例如 "($3,200 MRR/mo · Marketing · Stripe)"
    cleaned = re.sub(r"\([^)]*(?:\$|MRR|ARR|profit|Stripe|Verified|asking|mo)[^)]*\)", " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\$[\d,]+(?:\.\d+)?\s*[kKmM]?(?:\s*/\s*(?:mo|month|yr|year))?", " ", cleaned, flags=re.IGNORECASE)
    return cleaned


_TOOL_ACTION_KEYWORDS: tuple[str, ...] = (
    "fixer",
    "fix",
    "checker",
    "check",
    "generator",
    "converter",
    "resizer",
    "resize",
    "editor",
    "maker",
    "builder",
    "calculator",
    "tool",
    "analyzer",
    "auditor",
    "formatter",
    "compressor",
    "extractor",
    "splitter",
    "merger",
)
_SYMPTOM_QUESTION_KEYWORDS: tuple[str, ...] = (
    "error",
    "how to",
    "why",
    "issue",
    "problem",
)


def _is_google_goto_redirect(url: str) -> bool:
    if not url:
        return False
    parts = urlsplit(url)
    return parts.netloc.lower().endswith("google.com") and parts.path.startswith("/goto")


def extract_search_query(
    signal: dict[str, Any],
    core_evidence: str = "",
    triage_keywords: list[str] | None = None,
) -> str:
    """提取高质量英文任务检索词：优先使用含动作/工具词且不含症状报错词的 Triage 词组，否则回退原逻辑。"""
    if triage_keywords:
        cleaned_list = [_clean_keyword_phrase(kw) for kw in triage_keywords]
        cleaned_list = [c for c in cleaned_list if c]
        # 1. 优先选 >=2 词、含工具/动作词且不含症状提问词的短语（如 "kdp cover bleed fix" 优于 "kdp cover size error"）
        for cleaned in cleaned_list:
            low = cleaned.lower()
            words = set(low.split())
            if (
                len(cleaned.split()) >= 2
                and any(tok in words for tok in _TOOL_ACTION_KEYWORDS)
                and not any(bad in low for bad in _SYMPTOM_QUESTION_KEYWORDS)
            ):
                return cleaned
        # 2. 次优：首个 >=2 词的短语
        for cleaned in cleaned_list:
            if len(cleaned.split()) >= 2:
                return cleaned
        # 3. 兜底：首个非空短语
        if cleaned_list:
            return cleaned_list[0]

    platform = str(signal.get("source_platform") or "").strip().lower()
    title = _strip_revenue_title_noise(str(signal.get("title") or "").strip())
    raw_content = str(signal.get("raw_content") or "")
    # TrustMRR / Microns / Flippa 标题往往只是品牌名，优先结合 raw_content 中的英文简介与 core_evidence
    desc_snippet = ""
    if platform in ("trustmrr", "microns", "flippa"):
        for line in raw_content.splitlines():
            s = line.strip()
            if not s:
                continue
            low = s.lower()
            if any(low.startswith(p) for p in ("简介:", "描述:", "description:", "tagline:", "summary:", "一句话")):
                desc_snippet = s.split(":", 1)[-1].split("：", 1)[-1].strip()
                break
        raw = f"{desc_snippet} {core_evidence} {title}".strip()
    else:
        raw = f"{title} {core_evidence}".strip()

    tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9\-\+]{1,24}|[\u4e00-\u9fff]{2,8}", raw)
    selected: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        low = tok.lower()
        if low in _STOPWORDS or low in seen or low.isdigit():
            continue
        if re.fullmatch(r"\d+[kKmM]?", tok):
            continue
        seen.add(low)
        selected.append(tok)
        if len(selected) >= 5:
            break
    return " ".join(selected)


def extract_candidate_keywords(
    signal: dict[str, Any],
    core_evidence: str = "",
    triage_keywords: list[str] | None = None,
    *,
    max_keywords: int = 3,
) -> list[str]:
    """收集候选信号用于 DataForSEO 批量查量的 1–3 个纯英文搜索词。"""
    picked: list[str] = []
    seen: set[str] = set()

    def _add(raw_kw: str) -> None:
        cleaned = _clean_keyword_phrase(raw_kw)
        if not cleaned:
            return
        # 仅保留含英文字母的词（Google Ads 英文查量）
        if not re.search(r"[A-Za-z]{2,}", cleaned):
            return
        key = cleaned.lower()
        if key not in seen and len(picked) < max_keywords:
            seen.add(key)
            picked.append(cleaned)

    for kw in triage_keywords or []:
        _add(kw)

    if not picked:
        fallback = extract_search_query(signal, core_evidence, triage_keywords=None)
        # 仅保留英文 token 作为查量词
        en_tokens = re.findall(r"[A-Za-z][A-Za-z0-9\-\+]{1,24}", fallback)
        if en_tokens:
            _add(" ".join(en_tokens[:4]))

    return picked


DATAFORSEO_BATCH_COST_ESTIMATE_USD = 0.09
DATAFORSEO_MIN_BALANCE_USD = 0.10
DATAFORSEO_LOW_BALANCE_WARN_USD = 0.50


async def fetch_dataforseo_balance(
    *,
    login: str,
    password: str,
    client: httpx.AsyncClient | None = None,
    timeout: float = 6.0,
) -> dict[str, Any]:
    """
    调用 DataForSEO 免费的 /v3/appendix/user_data 接口（cost = $0）查询实时账户余额与预计剩余轮数。
    返回 {ok, balance_usd, estimated_runs_left, balance_status, error}。
    """
    clean_login = (login or "").strip()
    clean_password = (password or "").strip()
    if not clean_login or not clean_password:
        return {
            "ok": False,
            "balance_usd": None,
            "estimated_runs_left": None,
            "balance_status": "unconfigured",
            "error": "未配置凭证",
        }

    owns_client = client is None
    http_client = client or httpx.AsyncClient(timeout=timeout)
    try:
        resp = await http_client.get(
            "https://api.dataforseo.com/v3/appendix/user_data",
            auth=(clean_login, clean_password),
            timeout=timeout,
        )
        if resp.status_code != 200:
            return {
                "ok": False,
                "balance_usd": None,
                "estimated_runs_left": None,
                "balance_status": "unknown",
                "error": f"HTTP {resp.status_code}",
            }
        payload = resp.json()
        if int(payload.get("status_code") or 0) != 20000:
            return {
                "ok": False,
                "balance_usd": None,
                "estimated_runs_left": None,
                "balance_status": "unknown",
                "error": str(payload.get("status_message") or "API 状态异常"),
            }
        tasks = payload.get("tasks") or []
        result = ((tasks[0].get("result") or [{}])[0] if tasks and isinstance(tasks[0], dict) else {}) or {}
        money = result.get("money") if isinstance(result.get("money"), dict) else {}
        raw_bal = money.get("balance")
        if raw_bal is None:
            return {
                "ok": False,
                "balance_usd": None,
                "estimated_runs_left": None,
                "balance_status": "unknown",
                "error": "响应未包含余额字段",
            }
        balance = round(float(raw_bal), 4)
        runs_left = max(0, int(balance // DATAFORSEO_BATCH_COST_ESTIMATE_USD))
        if balance < DATAFORSEO_MIN_BALANCE_USD:
            bal_status = "exhausted"
        elif balance < DATAFORSEO_LOW_BALANCE_WARN_USD:
            bal_status = "low"
        else:
            bal_status = "ok"
        return {
            "ok": True,
            "balance_usd": balance,
            "estimated_runs_left": runs_left,
            "balance_status": bal_status,
            "error": None,
        }
    except Exception as exc:
        logger.warning("查询 DataForSEO 余额异常: %s", exc)
        return {
            "ok": False,
            "balance_usd": None,
            "estimated_runs_left": None,
            "balance_status": "unknown",
            "error": str(exc)[:160],
        }
    finally:
        if owns_client:
            await http_client.aclose()


async def fetch_dataforseo_search_volumes_detailed(
    keywords: list[str],
    *,
    login: str,
    password: str,
    location_code: int = 2840,
    language_code: str = "en",
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """
    批量调用 DataForSEO Google Ads Search Volume Live API（带完整 fail-visible 错误归因）。
    返回 {ok, results, cost_usd, error_reason, error_detail, status_code}。
    """
    clean_login = (login or "").strip()
    clean_password = (password or "").strip()
    if not clean_login or not clean_password:
        return {
            "ok": False,
            "results": {},
            "cost_usd": 0.0,
            "error_reason": "unconfigured",
            "error_detail": "未配置 DATAFORSEO_LOGIN / DATAFORSEO_PASSWORD",
            "status_code": None,
        }

    deduped: list[str] = []
    seen: set[str] = set()
    for raw_kw in keywords:
        cleaned = _clean_keyword_phrase(raw_kw)
        if not cleaned or not re.search(r"[A-Za-z]{2,}", cleaned):
            continue
        low = cleaned.lower()
        if low not in seen:
            seen.add(low)
            deduped.append(cleaned)
        if len(deduped) >= 700:
            break

    if not deduped:
        return {
            "ok": True,
            "results": {},
            "cost_usd": 0.0,
            "error_reason": None,
            "error_detail": None,
            "status_code": 20000,
        }

    owns_client = client is None
    http_client = client or httpx.AsyncClient(timeout=25.0)
    try:
        resp = await http_client.post(
            "https://api.dataforseo.com/v3/keywords_data/google_ads/search_volume/live",
            auth=(clean_login, clean_password),
            json=[
                {
                    "keywords": deduped,
                    "location_code": int(location_code or 2840),
                    "language_code": (language_code or "en").strip().lower(),
                }
            ],
            timeout=25.0,
        )
        if resp.status_code == 402:
            detail = f"HTTP 402 Payment Required: {resp.text[:180]}"
            logger.warning("DataForSEO 余额不足 (%s)", detail)
            return {
                "ok": False,
                "results": {},
                "cost_usd": 0.0,
                "error_reason": "insufficient_balance",
                "error_detail": detail,
                "status_code": 402,
            }
        if resp.status_code in (401, 403):
            detail = f"HTTP {resp.status_code} 鉴权失败: {resp.text[:180]}"
            logger.warning("DataForSEO 鉴权失败 (%s)", detail)
            return {
                "ok": False,
                "results": {},
                "cost_usd": 0.0,
                "error_reason": "auth_failed",
                "error_detail": detail,
                "status_code": resp.status_code,
            }
        if resp.status_code != 200:
            detail = f"HTTP {resp.status_code}: {resp.text[:180]}"
            logger.warning("DataForSEO 查量返回异常: %s", detail)
            return {
                "ok": False,
                "results": {},
                "cost_usd": 0.0,
                "error_reason": "api_error",
                "error_detail": detail,
                "status_code": resp.status_code,
            }

        payload = resp.json()
        cost = round(float(payload.get("cost") or 0.0), 4)
        top_status = int(payload.get("status_code") or 0)
        top_msg = str(payload.get("status_message") or "")
        if top_status in (40200, 40201, 40202) or "payment required" in top_msg.lower() or "insufficient" in top_msg.lower():
            logger.warning("DataForSEO 业务状态余额不足 (%s): %s", top_status, top_msg)
            return {
                "ok": False,
                "results": {},
                "cost_usd": cost,
                "error_reason": "insufficient_balance",
                "error_detail": f"DataForSEO {top_status}: {top_msg}",
                "status_code": top_status,
            }
        if top_status != 20000:
            logger.warning("DataForSEO 查量业务状态异常 (%s): %s", top_status, top_msg)
            return {
                "ok": False,
                "results": {},
                "cost_usd": cost,
                "error_reason": "api_error",
                "error_detail": f"DataForSEO {top_status}: {top_msg}",
                "status_code": top_status,
            }

        result_map: dict[str, dict[str, Any]] = {}
        tasks = payload.get("tasks") or []
        for task in tasks:
            if not isinstance(task, dict):
                continue
            t_status = int(task.get("status_code") or 20000)
            t_msg = str(task.get("status_message") or "")
            if t_status in (40200, 40201, 40202) or "payment required" in t_msg.lower():
                logger.warning("DataForSEO Task 余额不足 (%s): %s", t_status, t_msg)
                return {
                    "ok": False,
                    "results": {},
                    "cost_usd": cost,
                    "error_reason": "insufficient_balance",
                    "error_detail": f"DataForSEO task {t_status}: {t_msg}",
                    "status_code": t_status,
                }
            if t_status != 20000:
                logger.warning("DataForSEO Task 异常 (%s): %s", t_status, t_msg)
                return {
                    "ok": False,
                    "results": {},
                    "cost_usd": cost,
                    "error_reason": "api_error",
                    "error_detail": f"DataForSEO task {t_status}: {t_msg}",
                    "status_code": t_status,
                }
            for item in task.get("result") or []:
                if not isinstance(item, dict):
                    continue
                kw = str(item.get("keyword") or "").strip()
                if not kw:
                    continue
                vol_raw = item.get("search_volume")
                vol = int(vol_raw) if isinstance(vol_raw, (int, float)) else None
                cpc_raw = item.get("cpc")
                cpc = round(float(cpc_raw), 2) if isinstance(cpc_raw, (int, float)) else None
                comp_idx = item.get("competition_index")
                result_map[kw.lower()] = {
                    "keyword": kw,
                    "search_volume": vol,
                    "competition": item.get("competition"),
                    "competition_index": int(comp_idx) if isinstance(comp_idx, (int, float)) else None,
                    "cpc": cpc,
                }
        logger.info(
            "DataForSEO 批量查量完成：查询 %d 个词，命中 %d 条记录，花费 $%.4f",
            len(deduped),
            sum(1 for v in result_map.values() if (v.get("search_volume") or 0) > 0),
            cost,
        )
        return {
            "ok": True,
            "results": result_map,
            "cost_usd": cost,
            "error_reason": None,
            "error_detail": None,
            "status_code": 20000,
        }
    except Exception as exc:
        logger.warning("DataForSEO 批量查量网络/解析异常（触发 fail-closed 保守封顶）: %s", exc)
        return {
            "ok": False,
            "results": {},
            "cost_usd": 0.0,
            "error_reason": "network_error",
            "error_detail": str(exc)[:200],
            "status_code": None,
        }
    finally:
        if owns_client:
            await http_client.aclose()


async def fetch_dataforseo_search_volumes(
    keywords: list[str],
    *,
    login: str,
    password: str,
    location_code: int = 2840,
    language_code: str = "en",
    client: httpx.AsyncClient | None = None,
) -> tuple[dict[str, dict[str, Any]], float]:
    """向后兼容封装：返回 (result_map, cost_usd)。"""
    res = await fetch_dataforseo_search_volumes_detailed(
        keywords,
        login=login,
        password=password,
        location_code=location_code,
        language_code=language_code,
        client=client,
    )
    return dict(res.get("results") or {}), float(res.get("cost_usd") or 0.0)


def build_search_volume_summary(
    candidate_keywords: list[str],
    search_volume_lookup: dict[str, dict[str, Any]] | None,
    *,
    dataforseo_enabled: bool = False,
    dataforseo_error: str | None = None,
    dataforseo_error_detail: str | None = None,
) -> dict[str, Any]:
    """将 DataForSEO 批量查量结果映射到单个候选信号，并产出确定性量级判定（失败时 fail-closed 标为 unverified_degraded）。"""
    if dataforseo_enabled and dataforseo_error:
        return {
            "provider": "dataforseo_error",
            "queried_keywords": list(candidate_keywords),
            "items": [],
            "max_monthly_volume": None,
            "total_monthly_volume": 0,
            "any_volume_found": False,
            "verdict": "unverified_degraded",
            "error_reason": dataforseo_error,
            "error_detail": dataforseo_error_detail or "",
        }
    if not dataforseo_enabled or search_volume_lookup is None:
        return {
            "provider": "disabled",
            "queried_keywords": list(candidate_keywords),
            "items": [],
            "max_monthly_volume": None,
            "total_monthly_volume": 0,
            "any_volume_found": False,
            "verdict": "disabled",
        }

    items: list[dict[str, Any]] = []
    max_vol = 0
    total_vol = 0
    any_found = False
    for kw in candidate_keywords:
        row = search_volume_lookup.get(kw.lower())
        if row:
            vol = row.get("search_volume")
            items.append(row)
            if isinstance(vol, int) and vol > 0:
                any_found = True
                max_vol = max(max_vol, vol)
                total_vol += vol
        else:
            items.append(
                {
                    "keyword": kw,
                    "search_volume": None,
                    "competition": None,
                    "competition_index": None,
                    "cpc": None,
                }
            )

    if not any_found:
        verdict = "unverified_null"
    elif max_vol >= 2000:
        verdict = "verified_high"
    elif max_vol >= 300:
        verdict = "verified_mid"
    else:
        verdict = "verified_low"

    return {
        "provider": "dataforseo",
        "queried_keywords": list(candidate_keywords),
        "items": items,
        "max_monthly_volume": max_vol if any_found else 0,
        "total_monthly_volume": total_vol,
        "any_volume_found": any_found,
        "verdict": verdict,
    }


async def fetch_google_autocomplete(
    client: httpx.AsyncClient, query: str
) -> list[str]:
    if not query.strip():
        return []
    try:
        resp = await client.get(
            "https://suggestqueries.google.com/complete/search",
            params={"client": "firefox", "q": query},
            timeout=5.0,
        )
        if resp.status_code != 200:
            return []
        data = resp.json()
        if isinstance(data, list) and len(data) >= 2 and isinstance(data[1], list):
            return [str(item) for item in data[1][:6] if item]
    except Exception as exc:
        logger.debug("Google Autocomplete 查询跳过 (%s): %s", query, exc)
    return []


async def fetch_github_repos(
    client: httpx.AsyncClient, query: str
) -> list[dict[str, Any]]:
    if not query.strip():
        return []
    try:
        resp = await client.get(
            "https://api.github.com/search/repositories",
            params={"q": query, "sort": "stars", "order": "desc", "per_page": 3},
            headers={"Accept": "application/vnd.github+json"},
            timeout=6.0,
        )
        if resp.status_code != 200:
            return []
        items = (resp.json() or {}).get("items") or []
        results: list[dict[str, Any]] = []
        for repo in items[:3]:
            if not isinstance(repo, dict):
                continue
            results.append(
                {
                    "name": str(repo.get("full_name") or ""),
                    "stars": int(repo.get("stargazers_count") or 0),
                    "url": str(repo.get("html_url") or ""),
                    "description": str(repo.get("description") or "")[:120],
                }
            )
        return results
    except Exception as exc:
        logger.debug("GitHub Search 查询跳过 (%s): %s", query, exc)
    return []


def _unwrap_ddg_href(href: str) -> str:
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    parts = urlsplit(href)
    if "duckduckgo.com" in parts.netloc and parts.path.startswith("/l/"):
        uddg = parse_qs(parts.query).get("uddg")
        if uddg:
            return unquote(uddg[0])
    return href


async def _search_duckduckgo(
    client: httpx.AsyncClient, search_query: str, *, max_results: int = 3
) -> list[dict[str, Any]]:
    if not search_query.strip():
        return []
    try:
        resp = await client.get(
            "https://html.duckduckgo.com/html/",
            params={"q": search_query},
            headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
                "Accept-Language": "en-US,en;q=0.9",
            },
            timeout=6.0,
        )
        if resp.status_code != 200:
            return []
        soup = BeautifulSoup(resp.text, "html.parser")
        results: list[dict[str, Any]] = []
        for block in soup.select("div.result"):
            link = block.select_one("a.result__a")
            if not link or not link.get("href"):
                continue
            resolved = _unwrap_ddg_href(str(link["href"]))
            if not resolved.startswith(("http://", "https://")):
                continue
            snippet_el = block.select_one(".result__snippet")
            results.append(
                {
                    "title": link.get_text(" ", strip=True)[:100],
                    "url": resolved,
                    "snippet": (snippet_el.get_text(" ", strip=True) if snippet_el else "")[:140],
                }
            )
            if len(results) >= max_results:
                break
        return results
    except Exception as exc:
        logger.debug("DuckDuckGo 检索跳过 (%s): %s", search_query, exc)
    return []


async def _search_serper(
    client: httpx.AsyncClient,
    search_query: str,
    *,
    api_key: str,
    max_results: int = 3,
) -> list[dict[str, Any]]:
    if not search_query.strip() or not api_key.strip():
        return []
    try:
        resp = await client.post(
            "https://google.serper.dev/search",
            headers={
                "X-API-KEY": api_key.strip(),
                "Content-Type": "application/json",
            },
            json={"q": search_query, "num": max(8, max_results * 2)},
            timeout=8.0,
        )
        if resp.status_code != 200:
            logger.debug("Serper 返回状态 %s，准备降级 DuckDuckGo", resp.status_code)
            return []
        organic = resp.json().get("organic") or []
        results: list[dict[str, Any]] = []
        for item in organic:
            if not isinstance(item, dict):
                continue
            link = str(item.get("link") or "").strip()
            if not link.startswith(("http://", "https://")) or _is_google_goto_redirect(link):
                continue
            results.append(
                {
                    "title": str(item.get("title") or link)[:100],
                    "url": link,
                    "snippet": str(item.get("snippet") or "")[:140],
                }
            )
            if len(results) >= max_results:
                break
        return results
    except Exception as exc:
        logger.debug("Serper 检索跳过 (%s): %s", search_query, exc)
    return []


async def _search_web(
    client: httpx.AsyncClient,
    search_query: str,
    *,
    serper_api_key: str = "",
    max_results: int = 3,
) -> list[dict[str, Any]]:
    if serper_api_key.strip():
        serper_results = await _search_serper(
            client,
            search_query,
            api_key=serper_api_key,
            max_results=max_results,
        )
        if serper_results:
            return serper_results
    return await _search_duckduckgo(client, search_query, max_results=max_results)


async def fetch_market_competitors(
    client: httpx.AsyncClient,
    query: str,
    *,
    serper_api_key: str = "",
) -> list[dict[str, Any]]:
    if not query.strip():
        return []
    return await _search_web(
        client,
        f"{query} tool OR app OR extension pricing",
        serper_api_key=serper_api_key,
    )


_KNOWN_NATIVE_PLATFORMS: tuple[tuple[str, str], ...] = (
    ("google search console", "Google Search Console"),
    ("search console", "Google Search Console"),
    ("gsc", "Google Search Console"),
    ("amazon kdp", "Amazon KDP"),
    ("kdp", "Amazon KDP"),
    ("kindle", "Amazon KDP"),
    ("ebay", "eBay"),
    ("poshmark", "Poshmark"),
    ("mercari", "Mercari"),
    ("shopify", "Shopify"),
    ("etsy", "Etsy"),
    ("youtube", "YouTube"),
    ("notion", "Notion"),
    ("figma", "Figma"),
    ("wordpress", "WordPress"),
    ("stripe", "Stripe"),
    ("canva", "Canva"),
    ("google sheets", "Google Sheets"),
    ("excel", "Microsoft Excel"),
    ("chrome", "Chrome"),
)


def detect_native_platforms(
    query: str, signal: dict[str, Any] | None = None, *, max_platforms: int = 2
) -> list[str]:
    """从检索词与信号标题/摘要中识别目标生态平台名称，用于官方原生免费功能检索。"""
    raw_parts = [query or ""]
    if isinstance(signal, dict):
        raw_parts.append(str(signal.get("title") or ""))
        raw_parts.append(str(signal.get("raw_content") or "")[:800])
    haystack = " ".join(raw_parts).lower()
    if not haystack.strip():
        return []
    matched: list[str] = []
    for kw, label in _KNOWN_NATIVE_PLATFORMS:
        pattern = rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])"
        if re.search(pattern, haystack):
            if label not in matched:
                matched.append(label)
            if len(matched) >= max_platforms:
                break
    return matched


async def fetch_official_native_free(
    client: httpx.AsyncClient,
    query: str,
    signal: dict[str, Any] | None = None,
    *,
    serper_api_key: str = "",
) -> list[dict[str, Any]]:
    """专门检索目标平台/官方是否已内置同形态免费功能。"""
    if not query.strip():
        return []
    platforms = detect_native_platforms(query, signal, max_platforms=2)
    if platforms:
        platform = platforms[0]
        search_q = f"{platform} official built-in free {query} -site:facebook.com -site:reddit.com -site:youtube.com"
    else:
        search_q = f"{query} official free tool OR built-in free feature -site:facebook.com -site:reddit.com -site:youtube.com"
    return await _search_web(
        client,
        search_q,
        serper_api_key=serper_api_key,
        max_results=3,
    )


async def fetch_free_alternatives(
    client: httpx.AsyncClient,
    query: str,
    *,
    serper_api_key: str = "",
) -> list[dict[str, Any]]:
    """专门检索同形态免费工具线索，用于核验是否存在不限量/够日常使用的免费对面。"""
    if not query.strip():
        return []
    # 去掉长短语的双引号包裹，排除社媒/视频噪音，保留 "no watermark" 兼容单测
    return await _search_web(
        client,
        f"{query} free online OR free no watermark OR free tool no signup OR open source -site:reddit.com -site:facebook.com -site:youtube.com -site:quora.com",
        serper_api_key=serper_api_key,
        max_results=4,
    )


async def fetch_generic_free_generators(
    client: httpx.AsyncClient,
    query: str,
    *,
    serper_api_key: str = "",
) -> list[dict[str, Any]]:
    """专门检索通用免费 AI 生成器层是否已覆盖该能力。"""
    if not query.strip():
        return []
    return await _search_web(
        client,
        f"{query} free generator OR free ai online tool",
        serper_api_key=serper_api_key,
        max_results=3,
    )


_PROBE_RELEVANCE_STOPWORDS: frozenset[str] = frozenset(
    {
        "free",
        "tool",
        "tools",
        "online",
        "best",
        "app",
        "web",
        "site",
        "with",
        "from",
        "for",
        "the",
        "and",
        "how",
    }
)


def has_relevant_probed_strong_free(
    enrichment_data: dict[str, Any] | None,
    *,
    opportunity_kind: str = "tool_product",
) -> bool:
    """
    仅针对 tool_product 判断页面探测中是否命中「与核心检索词相关」的强免费无限制竞品。
    非工具类（收购/服务/内容/数字资产）直接返回 False，防止跑题网页因含 '100% free' 触发误封顶。
    """
    if (opportunity_kind or "tool_product") != "tool_product":
        return False
    if not isinstance(enrichment_data, dict):
        return False
    probed = enrichment_data.get("free_alternatives_probed") or []
    if not isinstance(probed, list) or not probed:
        return False
    query = str(enrichment_data.get("query") or "")
    q_tokens = [
        tok.lower()
        for tok in re.findall(r"[A-Za-z0-9]{3,}", query)
        if tok.lower() not in _PROBE_RELEVANCE_STOPWORDS
    ]
    if not q_tokens:
        return False
    for fp in probed:
        if not isinstance(fp, dict) or not fp.get("is_strong_free"):
            continue
        haystack = f"{fp.get('domain') or ''} {fp.get('title') or ''}".lower()
        if any(tok in haystack for tok in q_tokens):
            return True
    return False


async def probe_free_alternatives(
    client: httpx.AsyncClient,
    free_alternatives: list[dict[str, Any]],
    *,
    max_urls: int = 3,
) -> list[dict[str, Any]]:
    """对 Top 3 免费竞品做限额页面探测，核实是否真免费无水印或存在明显硬伤（防止仅看搜索摘要漏判/误杀）。"""
    targets: list[dict[str, str]] = []
    seen_domains: set[str] = set()
    for item in free_alternatives or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if _is_google_goto_redirect(url):
            continue
        domain = normalize_domain(url)
        if not domain or domain in seen_domains or _is_aggregator_domain(domain):
            continue
        seen_domains.add(domain)
        targets.append(
            {
                "title": str(item.get("title") or domain)[:80],
                "url": url,
                "domain": domain,
                "snippet": str(item.get("snippet") or ""),
            }
        )
        if len(targets) >= max_urls:
            break

    if not targets:
        return []

    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
    }

    async def _probe(target: dict[str, str]) -> dict[str, Any]:
        combined_text = f"{target['title']} {target['snippet']}".lower()
        fetched = False
        try:
            resp = await client.get(
                target["url"], headers=headers, timeout=4.5, follow_redirects=True
            )
            if resp.status_code == 200 and "text/html" in (resp.headers.get("content-type") or "").lower():
                soup = BeautifulSoup(resp.text[:35000], "html.parser")
                for tag in soup(["script", "style", "noscript", "svg"]):
                    tag.decompose()
                body_text = soup.get_text(" ", strip=True)[:8000].lower()
                combined_text = f"{combined_text} {body_text}"
                fetched = True
        except Exception:
            pass

        free_hits = [label for kw, label in _FREE_PAGE_SIGNALS if kw in combined_text]
        limit_hits = [label for kw, label in _FREE_LIMIT_SIGNALS if kw in combined_text]
        prices = _extract_prices_from_text(combined_text, max_items=3)
        # 去重保持顺序
        free_hits = list(dict.fromkeys(free_hits))
        limit_hits = list(dict.fromkeys(limit_hits))
        if prices:
            limit_hits.append(f"含付费档({'/'.join(prices[:2])})")

        return {
            "domain": target["domain"],
            "url": target["url"],
            "title": target["title"],
            "fetched": fetched,
            "free_signals": free_hits[:4],
            "limit_signals": limit_hits[:4],
            "is_strong_free": bool(
                any(x in free_hits for x in ("宣称100%免费", "宣称完全免费", "宣称永久免费", "无水印", "开源免费"))
                and not limit_hits
            ),
        }

    results = await asyncio.gather(*(_probe(t) for t in targets), return_exceptions=True)
    return [r for r in results if isinstance(r, dict)]


def _extract_prices_from_text(text: str, *, max_items: int = 4) -> list[str]:
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for match in _ENRICHER_PRICE_RE.finditer(text):
        snippet = re.sub(r"\s+", " ", match.group(0)).strip()
        low = snippet.lower()
        num_m = re.search(r"([0-9][0-9,]*(?:\.[0-9]+)?)", snippet)
        if not num_m:
            continue
        try:
            amt = float(num_m.group(1).replace(",", ""))
        except ValueError:
            continue
        if amt < 1.0 or amt > 999.0:
            continue
        has_period = any(tok in low for tok in ("/", "per ", "lifetime", "one-time", "one time"))
        if not has_period and amt < 3.0:
            continue
        if low not in seen:
            seen.add(low)
            found.append(snippet)
            if len(found) >= max_items:
                break
    return found


def _is_aggregator_domain(domain: str) -> bool:
    if not domain or "." not in domain:
        return True
    return any(domain == host or domain.endswith(f".{host}") for host in _AGGREGATOR_HOSTS)


async def fetch_competitor_pricing(
    client: httpx.AsyncClient,
    market_competitors: list[dict[str, Any]],
    *,
    target_domain: str = "",
    enable_crux: bool = True,
    crux_cache_dir: str | None = None,
    max_domains: int = 2,
) -> list[dict[str, Any]]:
    """探测至多 2 个真实竞品的定价页与 CrUX 流量桶位，为打分提供付费墙与商业体量核验。"""
    candidates: list[dict[str, str]] = []
    seen_domains: set[str] = set()

    if target_domain and not _is_aggregator_domain(target_domain):
        seen_domains.add(target_domain)
        candidates.append(
            {
                "name": target_domain,
                "domain": target_domain,
                "url": f"https://{target_domain}",
                "snippet": "",
            }
        )

    for comp in market_competitors or []:
        if not isinstance(comp, dict):
            continue
        url = str(comp.get("url") or "").strip()
        domain = normalize_domain(url)
        if not domain or domain in seen_domains or _is_aggregator_domain(domain):
            continue
        seen_domains.add(domain)
        candidates.append(
            {
                "name": str(comp.get("title") or domain)[:80],
                "domain": domain,
                "url": url,
                "snippet": str(comp.get("snippet") or ""),
            }
        )
        if len(candidates) >= max_domains:
            break

    if not candidates:
        return []

    web_headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
    }

    async def _probe_one(cand: dict[str, str]) -> dict[str, Any]:
        domain = cand["domain"]
        snippet = cand["snippet"]
        prices = _extract_prices_from_text(snippet, max_items=4)
        low_text = snippet.lower()
        has_paid = bool(prices) or any(k in low_text for k in _PAID_TIER_KEYWORDS)
        has_free = any(k in low_text for k in _FREE_TIER_KEYWORDS)
        pricing_url = cand["url"]

        if not prices:
            probe_urls = [urljoin(f"https://{domain}/", "pricing")]
            if cand["url"] and cand["url"] != probe_urls[0]:
                probe_urls.append(cand["url"])
            for p_url in probe_urls:
                try:
                    resp = await client.get(
                        p_url,
                        headers=web_headers,
                        timeout=4.5,
                        follow_redirects=True,
                    )
                    if resp.status_code != 200:
                        continue
                    ctype = (resp.headers.get("content-type") or "").lower()
                    if "text/html" not in ctype and "text/plain" not in ctype:
                        continue
                    text_sample = resp.text[:40000]
                    found_prices = _extract_prices_from_text(text_sample, max_items=4)
                    low_body = text_sample.lower()
                    if found_prices:
                        prices = found_prices
                        has_paid = True
                        pricing_url = str(resp.url)
                        has_free = has_free or any(k in low_body for k in _FREE_TIER_KEYWORDS)
                        break
                    if any(k in low_body for k in _PAID_TIER_KEYWORDS):
                        has_paid = True
                        pricing_url = str(resp.url)
                    has_free = has_free or any(k in low_body for k in _FREE_TIER_KEYWORDS)
                except Exception:
                    continue

        crux_rank: int | None = None
        crux_bucket = ""
        if enable_crux:
            try:
                crux_res = await lookup_crux_rank(
                    domain, cache_dir=crux_cache_dir, client=client
                )
                if isinstance(crux_res, dict) and crux_res.get("in_crux"):
                    crux_rank = int(crux_res["rank"]) if crux_res.get("rank") else None
                    crux_bucket = str(crux_res.get("bucket_label") or "")
            except Exception:
                pass

        return {
            "name": cand["name"],
            "domain": domain,
            "pricing_url": pricing_url,
            "prices": prices,
            "has_paid_tier": has_paid,
            "has_free_tier": has_free,
            "crux_rank": crux_rank,
            "crux_bucket": crux_bucket,
        }

    results = await asyncio.gather(*(_probe_one(c) for c in candidates), return_exceptions=True)
    return [r for r in results if isinstance(r, dict)]


def build_revenue_proof_summary(
    signal: dict[str, Any],
    competitor_pricing: list[dict[str, Any]],
    crux_info: dict[str, Any] | None,
) -> dict[str, Any]:
    """汇总信号自带真实营收与竞品定价+流量核验，形成明确的付费证明结论。"""
    meta = signal.get("engagement_meta") if isinstance(signal.get("engagement_meta"), dict) else {}
    mrr_usd = meta.get("mrr_usd")
    arr_usd = meta.get("arr_usd")
    rev30_usd = meta.get("revenue_30d_usd")
    monthly_profit_usd = meta.get("monthly_profit_usd")
    grossing_rank = meta.get("grossing_rank")
    customers = meta.get("customers")
    signal_prices = [str(p) for p in (meta.get("pricing_hints") or []) if p]
    revenue_hints = [str(p) for p in (meta.get("revenue_hints") or []) if p]
    evidence_level = str(meta.get("evidence_level") or "").strip().lower()
    evidence_subtype = str(meta.get("evidence_subtype") or "").strip().lower()
    source_platform = str(signal.get("source_platform") or "").strip().lower()

    paid_comps = [c for c in competitor_pricing if c.get("has_paid_tier") or c.get("prices")]
    paid_with_traffic = [c for c in paid_comps if c.get("crux_rank")]
    all_prices: list[str] = []
    for p in signal_prices:
        if p not in all_prices:
            all_prices.append(p)
    for c in paid_comps:
        for p in c.get("prices") or []:
            if p not in all_prices:
                all_prices.append(p)

    # 1. 网页端直接核验收入（TrustMRR / Microns / Flippa 等）
    web_direct_parts: list[str] = []
    if mrr_usd is not None:
        web_direct_parts.append(f"MRR ${float(mrr_usd):,.0f}/月")
    if rev30_usd is not None:
        web_direct_parts.append(f"30天营收 ${float(rev30_usd):,.0f}")
    if arr_usd is not None:
        web_direct_parts.append(f"ARR ${float(arr_usd):,.0f}/年")
    if monthly_profit_usd is not None:
        web_direct_parts.append(f"月净利 ${float(monthly_profit_usd):,.0f}/月")
    if customers is not None:
        web_direct_parts.append(f"{int(customers):,} 付费客户")

    if web_direct_parts and source_platform != "appstore_grossing" and evidence_subtype != "app_store_revenue":
        price_note = f"；定价参考 {' / '.join(all_prices[:3])}" if all_prices else ""
        return {
            "level": "verified_direct",
            "evidence_tier_suggested": "verified_web_revenue",
            "has_direct_revenue": True,
            "has_web_paid_competitor": bool(paid_comps),
            "direct_mrr_usd": mrr_usd,
            "direct_arr_usd": arr_usd,
            "direct_revenue_30d_usd": rev30_usd,
            "grossing_rank": None,
            "paid_competitor_count": len(paid_comps),
            "sample_prices": all_prices[:5],
            "summary": f"网页端直接核验付费流水：{' · '.join(web_direct_parts)}{price_note}",
        }

    # 2. App Store 畅销榜（仅证明移动端品类付费，需区分是否已有网页付费竞品佐证）
    if grossing_rank is not None or source_platform == "appstore_grossing" or evidence_subtype == "app_store_revenue":
        genre = str(meta.get("genre") or "工具类").split(" ")[0]
        rank_txt = f"App Store 美区{genre}畅销榜 #{grossing_rank}" if grossing_rank is not None else "App Store 畅销榜"
        web_comp_note = (
            f"；已核验存在网页付费竞品（{paid_comps[0]['domain']}）"
            if paid_comps
            else "；暂未核验到网页端付费竞品（迁移网页存在获客风险，盈利分封顶 24）"
        )
        return {
            "level": "app_store_grossing",
            "evidence_tier_suggested": "app_store_revenue",
            "has_direct_revenue": True,
            "has_web_paid_competitor": bool(paid_comps),
            "direct_mrr_usd": None,
            "direct_arr_usd": None,
            "direct_revenue_30d_usd": None,
            "grossing_rank": grossing_rank,
            "paid_competitor_count": len(paid_comps),
            "sample_prices": all_prices[:5],
            "summary": f"移动端畅销流水佐证：{rank_txt}{web_comp_note}",
        }

    # 3. 社区/X 自述收入（Reddit / HN / X）：结合官网定价页与 CrUX 流量交叉验证
    if evidence_level == "self_reported_revenue" or evidence_subtype == "self_reported_revenue":
        hint_str = " / ".join(revenue_hints[:3]) if revenue_hints else "自述有稳定收入"
        has_cross = bool(paid_comps or (isinstance(crux_info, dict) and crux_info.get("in_crux")))
        cross_parts: list[str] = []
        if isinstance(crux_info, dict) and crux_info.get("in_crux"):
            cross_parts.append(f"CrUX {crux_info.get('bucket_label')}")
        if paid_comps:
            cross_parts.append(f"定价页实测 {paid_comps[0]['domain']} ({'/'.join((paid_comps[0].get('prices') or ['有付费墙'])[:2])})")
        cross_note = f"；交叉核验通过：{' + '.join(cross_parts)}" if cross_parts else "；尚未核验到独立流量或定价页"
        return {
            "level": "self_reported_verified" if has_cross else "self_reported_unverified",
            "evidence_tier_suggested": "self_reported_revenue",
            "has_direct_revenue": False,
            "has_web_paid_competitor": bool(paid_comps),
            "paid_competitor_count": len(paid_comps),
            "sample_prices": all_prices[:5],
            "summary": f"开发者/运营者自述收入（{hint_str}）{cross_note}",
        }

    if paid_with_traffic or (paid_comps and isinstance(crux_info, dict) and crux_info.get("in_crux")):
        ref_domains = [
            f"{c['domain']} ({'/'.join((c.get('prices') or ['付费档'])[:2])}, {c.get('crux_bucket') or 'CrUX验证'})"
            for c in (paid_with_traffic or paid_comps)[:2]
        ]
        return {
            "level": "pricing_plus_traffic",
            "has_direct_revenue": False,
            "paid_competitor_count": len(paid_comps),
            "sample_prices": all_prices[:5],
            "summary": f"竞品付费墙 + 真实自然流量佐证：{'；'.join(ref_domains)}",
        }

    if paid_comps:
        ref_domains = [
            f"{c['domain']} ({'/'.join((c.get('prices') or ['有付费档'])[:2])})"
            for c in paid_comps[:2]
        ]
        return {
            "level": "pricing_only",
            "has_direct_revenue": False,
            "paid_competitor_count": len(paid_comps),
            "sample_prices": all_prices[:5],
            "summary": f"检测到付费竞品但暂未进入 CrUX 流量榜：{'；'.join(ref_domains)}",
        }

    return {
        "level": "unverified_or_free",
        "has_direct_revenue": False,
        "paid_competitor_count": 0,
        "sample_prices": all_prices[:5],
        "summary": "暂未检测到明确竞品收入或公开付费墙（需严防免费无水印红海或纯伪需求）",
    }


def _extract_product_domain(signal: dict[str, Any]) -> str:
    meta = signal.get("engagement_meta") if isinstance(signal.get("engagement_meta"), dict) else {}
    candidates = [
        meta.get("domain"),
        meta.get("website"),
        meta.get("homepage"),
        signal.get("url"),
    ]
    for raw in candidates:
        domain = normalize_domain(str(raw or ""))
        if not domain or "." not in domain:
            continue
        if not _is_aggregator_domain(domain):
            return domain
    return ""


def build_failed_enrichment_payload(
    signal: dict[str, Any],
    error_message: str,
    *,
    triage_keywords: list[str] | None = None,
    dataforseo_enabled: bool = False,
    dataforseo_error: str | None = None,
    dataforseo_error_detail: str | None = None,
) -> dict[str, Any]:
    """当 Pre-score Enrichment 异常失败时构造显式 fail-visible 负载（绝不静默存 None）。"""
    candidate_keywords = extract_candidate_keywords(
        signal, "", triage_keywords=triage_keywords, max_keywords=3
    )
    sv = build_search_volume_summary(
        candidate_keywords,
        None,
        dataforseo_enabled=dataforseo_enabled,
        dataforseo_error=dataforseo_error or ("enrichment_exception" if dataforseo_enabled else None),
        dataforseo_error_detail=dataforseo_error_detail or error_message,
    )
    return {
        "enrichment_status": "failed",
        "enrichment_error": str(error_message or "unknown_error")[:240],
        "query": candidate_keywords[0] if candidate_keywords else "",
        "candidate_keywords": candidate_keywords,
        "search_volume": sv,
        "autocomplete_suggestions": [],
        "github_repos": [],
        "market_competitors": [],
        "free_alternatives": [],
        "free_alternatives_probed": [],
        "free_counterpart_search": {
            "checked_sources": [],
            "checked_sources_count": 0,
            "search_provider": "none",
            "official_native_results": [],
            "same_form_free_results": [],
            "generic_generator_results": [],
        },
        "competitor_pricing": [],
        "revenue_proof": build_revenue_proof_summary(signal, [], None),
        "crux_traffic": None,
        "verified": False,
    }


async def enrich_candidate_signal(
    signal: dict[str, Any],
    core_evidence: str = "",
    *,
    client: httpx.AsyncClient | None = None,
    serper_api_key: str = "",
    enable_crux: bool = True,
    crux_cache_dir: str | None = None,
    enable_pricing_probe: bool = True,
    enable_free_probe: bool = True,
    triage_keywords: list[str] | None = None,
    search_volume_lookup: dict[str, dict[str, Any]] | None = None,
    dataforseo_enabled: bool = False,
    dataforseo_error: str | None = None,
    dataforseo_error_detail: str | None = None,
) -> dict[str, Any]:
    """打分前轻量外部事实检索（搜索联想 + DataForSEO 真实搜索量 + GitHub 开源替代 + Serper/DDG 市场竞品 + 免费替代品页面实测 + CrUX 流量 + 竞品定价墙与收入核验）。"""
    query = extract_search_query(signal, core_evidence, triage_keywords=triage_keywords)
    candidate_keywords = extract_candidate_keywords(
        signal, core_evidence, triage_keywords=triage_keywords, max_keywords=3
    )
    search_volume_summary = build_search_volume_summary(
        candidate_keywords,
        search_volume_lookup,
        dataforseo_enabled=dataforseo_enabled,
        dataforseo_error=dataforseo_error,
        dataforseo_error_detail=dataforseo_error_detail,
    )
    target_domain = _extract_product_domain(signal) if enable_crux else ""
    meta = signal.get("engagement_meta") if isinstance(signal.get("engagement_meta"), dict) else {}
    has_direct_meta = any(
        meta.get(k) is not None
        for k in ("mrr_usd", "arr_usd", "revenue_30d_usd", "monthly_profit_usd", "grossing_rank")
    ) or str(meta.get("evidence_level") or "") == "self_reported_revenue"

    if not query and not target_domain and not has_direct_meta:
        return {
            "enrichment_status": "degraded" if dataforseo_error else "ok",
            "enrichment_error": dataforseo_error_detail if dataforseo_error else None,
            "query": "",
            "candidate_keywords": candidate_keywords,
            "search_volume": search_volume_summary,
            "autocomplete_suggestions": [],
            "github_repos": [],
            "market_competitors": [],
            "free_alternatives": [],
            "free_alternatives_probed": [],
            "free_counterpart_search": {
                "checked_sources": [],
                "checked_sources_count": 0,
                "search_provider": "none",
                "official_native_results": [],
                "same_form_free_results": [],
                "generic_generator_results": [],
            },
            "competitor_pricing": [],
            "revenue_proof": build_revenue_proof_summary(signal, [], None),
            "crux_traffic": None,
            "verified": False,
        }

    owns_client = client is None
    http_client = client or httpx.AsyncClient(
        headers={"User-Agent": "OpportunityRadar/2.4"}
    )
    try:
        async def _empty_list() -> list[dict[str, Any]]:
            return []

        async def _no_crux() -> dict[str, Any] | None:
            return None

        ac_coro = fetch_google_autocomplete(http_client, query) if query else _empty_list()
        gh_coro = fetch_github_repos(http_client, query) if query else _empty_list()
        comp_coro = (
            fetch_market_competitors(http_client, query, serper_api_key=serper_api_key)
            if query
            else _empty_list()
        )
        free_coro = (
            fetch_free_alternatives(http_client, query, serper_api_key=serper_api_key)
            if query
            else _empty_list()
        )
        official_free_coro = (
            fetch_official_native_free(
                http_client, query, signal, serper_api_key=serper_api_key
            )
            if query
            else _empty_list()
        )
        generic_gen_coro = (
            fetch_generic_free_generators(
                http_client, query, serper_api_key=serper_api_key
            )
            if query
            else _empty_list()
        )
        crux_coro = (
            lookup_crux_rank(
                target_domain, cache_dir=crux_cache_dir, client=http_client
            )
            if target_domain
            else _no_crux()
        )

        ac_res, gh_res, comp_res, free_res, official_free_res, generic_gen_res, crux_res = await asyncio.gather(
            ac_coro,
            gh_coro,
            comp_coro,
            free_coro,
            official_free_coro,
            generic_gen_coro,
            crux_coro,
            return_exceptions=True,
        )
        ac = ac_res if isinstance(ac_res, list) else []
        gh = gh_res if isinstance(gh_res, list) else []
        comp = comp_res if isinstance(comp_res, list) else []
        free_alt = free_res if isinstance(free_res, list) else []
        official_free = official_free_res if isinstance(official_free_res, list) else []
        generic_gen = generic_gen_res if isinstance(generic_gen_res, list) else []
        crux_info = crux_res if isinstance(crux_res, dict) else None

        # 并行执行竞品定价探测 + Top 2 免费竞品真实页面抓取
        async def _probe_pricing() -> list[dict[str, Any]]:
            if not (enable_pricing_probe and (comp or target_domain)):
                return []
            try:
                return await fetch_competitor_pricing(
                    http_client,
                    comp,
                    target_domain=target_domain,
                    enable_crux=enable_crux,
                    crux_cache_dir=crux_cache_dir,
                    max_domains=2,
                )
            except Exception as exc:
                logger.debug("竞品定价页探测跳过: %s", exc)
                return []

        async def _probe_free() -> list[dict[str, Any]]:
            if not (enable_free_probe and free_alt):
                return []
            try:
                return await probe_free_alternatives(http_client, free_alt, max_urls=3)
            except Exception as exc:
                logger.debug("免费竞品页面探测跳过: %s", exc)
                return []

        comp_pricing, free_probed = await asyncio.gather(_probe_pricing(), _probe_free())

        checked_sources: list[str] = []
        if query:
            if not isinstance(official_free_res, Exception):
                checked_sources.append("Web搜索(官方原生免费)")
            if not isinstance(free_res, Exception):
                checked_sources.append("Web搜索(同形态免费工具)")
            if not isinstance(generic_gen_res, Exception):
                checked_sources.append("Web搜索(通用免费生成器)")
            if not isinstance(gh_res, Exception):
                checked_sources.append("GitHub开源检索")
            if enable_free_probe and free_probed:
                checked_sources.append("免费竞品页面实测")

        free_counterpart_search = {
            "checked_sources": checked_sources,
            "checked_sources_count": len(checked_sources),
            "search_provider": "serper" if serper_api_key.strip() else "duckduckgo",
            "official_native_results": official_free,
            "same_form_free_results": free_alt,
            "generic_generator_results": generic_gen,
        }

        revenue_proof = build_revenue_proof_summary(signal, comp_pricing, crux_info)
        verified_flag = bool(
            ac
            or gh
            or comp
            or free_alt
            or official_free
            or generic_gen
            or crux_info
            or comp_pricing
            or has_direct_meta
            or search_volume_summary.get("any_volume_found")
        )
        enrichment_status = "degraded" if dataforseo_error else "ok"
        return {
            "enrichment_status": enrichment_status,
            "enrichment_error": dataforseo_error_detail if dataforseo_error else None,
            "query": query,
            "candidate_keywords": candidate_keywords,
            "search_volume": search_volume_summary,
            "autocomplete_suggestions": ac,
            "github_repos": gh,
            "market_competitors": comp,
            "free_alternatives": free_alt,
            "free_alternatives_probed": free_probed,
            "free_counterpart_search": free_counterpart_search,
            "competitor_pricing": comp_pricing,
            "revenue_proof": revenue_proof,
            "crux_traffic": crux_info,
            "search_provider": "serper" if serper_api_key.strip() else "duckduckgo",
            "verified": verified_flag,
        }
    finally:
        if owns_client:
            await http_client.aclose()


def format_enrichment_for_scorer(enrichment: dict[str, Any] | None) -> str:
    """将打分前外部检索事实格式化为注入 Scorer Prompt 的参考区块。"""
    if isinstance(enrichment, dict) and enrichment.get("enrichment_status") == "failed":
        err_txt = str(enrichment.get("enrichment_error") or "外部核验异常")
        return (
            "\n# 打分前外部事实参考（Pre-score Enrichment · ⚠️ 核验失败降级）\n"
            f"- ⚠️ 本条外部事实检索异常失败（{err_txt}），未获取到免费竞品、真实月搜索量与定价墙数据；"
            "系统已启用 fail-closed 保守封顶护栏（`cold_start_clarity ≤ 18` 且总分 `≤ 69`），禁止在缺失外部核验时给出虚高评分。\n"
        )

    if not isinstance(enrichment, dict) or (
        not enrichment.get("verified")
        and (enrichment.get("search_volume") or {}).get("provider") != "dataforseo_error"
    ):
        return (
            "\n# 打分前外部事实参考（Pre-score Enrichment）\n"
            "- 当前外部轻量检索未返回直接竞品收入、定价墙、CrUX 流量或搜索联想词；填写 `benchmarks` 与 `cold_start_pack.search_keywords` 时，"
            "优先引用原文中真实出现的产品 URL，未核实链接或收入一律标为「待验证」，严禁编造虚假竞品域名或假收入。"
            "同时必须诚实评估是否存在免费无水印工具已够用的天花板风险。\n"
        )

    lines = [
        f"\n# 打分前外部事实参考（检索词：{enrichment.get('query', '')}，请优先据此核对真实竞品收入/定价墙、CrUX 自然流量、免费竞品天花板与搜索词）"
    ]
    rev_proof = enrichment.get("revenue_proof")
    if isinstance(rev_proof, dict) and rev_proof.get("summary"):
        lines.append(f"- 💰 竞品收入与付费墙核验结论（{rev_proof.get('level', 'unknown')}）：{rev_proof['summary']}")

    sv = enrichment.get("search_volume")
    if isinstance(sv, dict) and sv.get("provider") == "dataforseo_error":
        reason_label = (
            "账户余额不足"
            if sv.get("error_reason") == "insufficient_balance"
            else str(sv.get("error_reason") or "接口异常")
        )
        lines.append(
            f"- ⚠️ DataForSEO 真实搜索量核验降级（{reason_label}：{sv.get('error_detail', '')}）——"
            "系统已启用 fail-closed 护栏，强制将 `cold_start_clarity` 封顶 ≤18/35，禁止无锚点脑补高冷启动分！"
        )
    elif isinstance(sv, dict) and sv.get("provider") == "dataforseo":
        sv_items = sv.get("items") or []
        sv_parts: list[str] = []
        for item in sv_items[:4]:
            if not isinstance(item, dict):
                continue
            kw = item.get("keyword") or ""
            vol = item.get("search_volume")
            cpc = item.get("cpc")
            comp_lvl = item.get("competition") or ""
            vol_str = f"{int(vol):,}/月" if isinstance(vol, int) else "无数据(null)"
            extra = f", CPC ${cpc:.2f}" if isinstance(cpc, (int, float)) else ""
            extra += f", 竞争={comp_lvl}" if comp_lvl else ""
            sv_parts.append(f"`{kw}`: {vol_str}{extra}")
        if sv.get("any_volume_found"):
            lines.append(
                f"- 📈 DataForSEO 美国真实月搜索量（{sv.get('verdict')} · 峰值 {int(sv.get('max_monthly_volume') or 0):,}/月）："
                + "；".join(sv_parts)
            )
        else:
            lines.append(
                f"- ⚠️ DataForSEO 美国真实月搜索量：已查核心词均无搜索量数据（null/0）（{'；'.join(sv_parts)}）——"
                "系统确定性护栏将把 `cold_start_clarity` 封顶 ≤18/35，禁止靠脑补长尾词给冷启动高分！"
            )

    comp_pricing = enrichment.get("competitor_pricing") or []
    if comp_pricing:
        p_strs = []
        for cp in comp_pricing[:3]:
            if not isinstance(cp, dict):
                continue
            dom = cp.get("domain") or cp.get("name") or ""
            prices = "/".join(cp.get("prices") or []) or ("有付费墙" if cp.get("has_paid_tier") else "未见明确付费标价")
            traffic = f", CrUX {cp['crux_bucket']}" if cp.get("crux_bucket") else ""
            p_strs.append(f"{dom} [{prices}{traffic}] ({cp.get('pricing_url') or ''})")
        if p_strs:
            lines.append("- 竞品定价页实测：" + "；".join(p_strs))

    crux_info = enrichment.get("crux_traffic")
    if isinstance(crux_info, dict):
        domain = crux_info.get("domain", "")
        rank = crux_info.get("rank")
        bucket = crux_info.get("bucket_label", "")
        if crux_info.get("in_crux") and rank:
            lines.append(
                f"- Google CrUX 全球流量核验（{domain}）：第 {int(rank):,} 桶位（{bucket}，Chrome 真实自然访客验证，仅作流量证据非收入证明）"
            )
        else:
            lines.append(f"- Google CrUX 全球流量核验（{domain}）：{bucket}")
    ac = enrichment.get("autocomplete_suggestions") or []
    if ac:
        lines.append("- Google 搜索联想意图：" + " | ".join(str(x) for x in ac[:6]))
    gh = enrichment.get("github_repos") or []
    if gh:
        repo_strs = [
            f"{r.get('name', '')} ({r.get('stars', 0)}★)"
            for r in gh[:3]
            if isinstance(r, dict)
        ]
        if repo_strs:
            lines.append("- GitHub 已有开源方案：" + "；".join(repo_strs))
    comp = enrichment.get("market_competitors") or []
    if comp:
        comp_strs = [
            f"{c.get('title', '')} ({c.get('url', '')})"
            for c in comp[:3]
            if isinstance(c, dict)
        ]
        if comp_strs:
            lines.append("- 市场现有竞品线索：" + "；".join(comp_strs))
    free_alt = enrichment.get("free_alternatives") or []
    free_probed = enrichment.get("free_alternatives_probed") or []
    if free_probed:
        probed_strs = []
        for fp in free_probed[:2]:
            if not isinstance(fp, dict):
                continue
            f_sigs = "、".join(fp.get("free_signals") or []) or "未见纯免费宣称"
            l_sigs = "、".join(fp.get("limit_signals") or []) or "未见明显水印/限额"
            tag = "🛑强免费无限制" if fp.get("is_strong_free") else "⚖️有免费但有限制/付费层"
            probed_strs.append(f"{fp.get('domain', '')} [{tag} | 免费特征:{f_sigs} | 限制:{l_sigs}]")
        if probed_strs:
            lines.append(
                "- 免费竞品真实页面探测（四级判定：`no_good_free` / `free_has_clear_gap` / `free_core_paid_layer` / `free_good_enough_kill`）："
                + "；".join(probed_strs)
            )
    if free_alt:
        free_strs = [
            f"{c.get('title', '')} ({c.get('url', '')}) — {c.get('snippet', '')}"
            for c in free_alt[:4]
            if isinstance(c, dict)
        ]
        if free_strs:
            lines.append(
                "- 最便宜/免费无水印竞品线索："
                + "；".join(free_strs)
            )

    fcs = enrichment.get("free_counterpart_search")
    if isinstance(fcs, dict):
        checked_sources = [str(s) for s in (fcs.get("checked_sources") or []) if s]
        checked_cnt = int(fcs.get("checked_sources_count") or len(checked_sources))
        src_label = "、".join(checked_sources) if checked_sources else "无"
        lines.append(
            f"\n# 免费对面三问前置检索事实（已查 {checked_cnt} 个来源：{src_label}）"
        )
        official_res = fcs.get("official_native_results") or []
        if official_res:
            o_strs = [
                f"{c.get('title', '')} ({c.get('url', '')}) — {c.get('snippet', '')}"
                for c in official_res[:3]
                if isinstance(c, dict)
            ]
            lines.append("1. 官方原生免费检索线索：" + "；".join(o_strs))
        else:
            lines.append("1. 官方原生免费检索线索：未检出明确结果（已查 Web 官方原生检索）")

        same_res = fcs.get("same_form_free_results") or free_alt
        if same_res:
            s_strs = [
                f"{c.get('title', '')} ({c.get('url', '')}) — {c.get('snippet', '')}"
                for c in same_res[:4]
                if isinstance(c, dict)
            ]
            lines.append("2. 同形态免费工具检索线索：" + "；".join(s_strs))
        else:
            lines.append("2. 同形态免费工具检索线索：未检出明确结果")

        gen_res = fcs.get("generic_generator_results") or []
        if gen_res:
            g_strs = [
                f"{c.get('title', '')} ({c.get('url', '')}) — {c.get('snippet', '')}"
                for c in gen_res[:3]
                if isinstance(c, dict)
            ]
            lines.append("3. 通用免费生成器层检索线索：" + "；".join(g_strs))
        else:
            lines.append("3. 通用免费生成器层检索线索：未检出明确结果")

        lines.append(
            f"   （必填要求：若三问均未命中且你自身知识也无法确认存在免费对面，"
            f"`card_v2.free_counterpart_check.summary` 必须显式写「未发现免费对面（已查 {checked_cnt} 个来源）」，不许留空或默认没有。）"
        )
    return "\n".join(lines) + "\n"
