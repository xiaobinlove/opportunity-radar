from __future__ import annotations

import csv
import gzip
import io
import logging
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)

CRUX_CURRENT_URL = (
    "https://raw.githubusercontent.com/zakird/crux-top-lists/main/data/global/current.csv.gz"
)
CRUX_FILE_BASE_URL = (
    "https://raw.githubusercontent.com/zakird/crux-top-lists/main/data/global"
)
CRUX_GITHUB_CONTENTS_URL = (
    "https://api.github.com/repos/zakird/crux-top-lists/contents/data/global"
)

_MONTHLY_FILE_RE = re.compile(r"^(\d{6})\.csv\.gz$")
_BACKEND_DIR = Path(__file__).resolve().parents[1]

# 内存缓存：{cache_key: (loaded_epoch, {domain: rank})}
_CRUX_MEM_CACHE: dict[str, tuple[float, dict[str, int]]] = {}
_MEM_CACHE_TTL_SECONDS = 6 * 3600

DEFAULT_TOOL_DOMAIN_KEYWORDS: tuple[str, ...] = (
    "pdf",
    "convert",
    "converter",
    "compress",
    "compressor",
    "resize",
    "crop",
    "removebg",
    "background",
    "upscale",
    "transcribe",
    "subtitle",
    "caption",
    "svg",
    "icon",
    "font",
    "json",
    "regex",
    "markdown",
    "qrcode",
    "barcode",
    "invoice",
    "receipt",
    "resume",
    "watermark",
    "ocr",
    "tts",
    "gif",
    "webp",
    "calculator",
    "generator",
    "checker",
    "validator",
    "formatter",
    "minifier",
    "extractor",
    "scraper",
    "mockup",
    "diagram",
    "whiteboard",
    "optimizer",
    "merger",
    "splitter",
    "scanner",
    "eraser",
    "enhancer",
    "translator",
    "tools",
    "tool",
    "utils",
)

BLOCKED_DOMAIN_SUBSTRINGS: tuple[str, ...] = (
    "sex",
    "porn",
    "xxx",
    "xnxx",
    "xvideo",
    "xhamster",
    "redtube",
    "pornhub",
    "hentai",
    "adult",
    "nude",
    "erotic",
    "escort",
    "camgirl",
    "stripchat",
    "chaturbate",
    "onlyfans",
    "milf",
    "bhabhi",
    "desi",
    "jav",
    "sexy",
    "hotgirl",
    "casino",
    "bet365",
    "1xbet",
    "poker",
    "slot",
    "gambl",
    "torrent",
    "pirate",
    "warez",
    "crack",
    "keygen",
    "modapk",
    "apk",
    "hdmovie",
    "fullmovie",
    "movies",
    "filmy",
    "drama",
    "anime",
    "manga",
    "y2mate",
    "mp3juice",
    "savefrom",
    "ssstik",
    "snaptik",
    "igdownloader",
)

BLOCKED_PAGE_KEYWORDS: tuple[str, ...] = (
    "porn",
    "xxx",
    "18+ only",
    "adult content",
    "sex video",
    "nude video",
    "hentai",
    "escort",
    "online casino",
    "sports betting",
    "free movies online",
    "watch free movies",
    "just a moment...",
    "enable javascript and cookies to continue",
    "403 forbidden",
    "404 not found",
)

NOISE_ROOT_DOMAINS: frozenset[str] = frozenset(
    {
        "google.com",
        "googleapis.com",
        "gstatic.com",
        "googleusercontent.com",
        "youtube.com",
        "youtu.be",
        "facebook.com",
        "fb.com",
        "instagram.com",
        "whatsapp.com",
        "tiktok.com",
        "twitter.com",
        "x.com",
        "linkedin.com",
        "reddit.com",
        "pinterest.com",
        "amazon.com",
        "amzn.to",
        "apple.com",
        "icloud.com",
        "microsoft.com",
        "live.com",
        "office.com",
        "azure.com",
        "github.com",
        "githubusercontent.com",
        "gitlab.com",
        "cloudflare.com",
        "amazonaws.com",
        "wikipedia.org",
        "wikimedia.org",
        "yahoo.com",
        "bing.com",
        "baidu.com",
        "qq.com",
        "taobao.com",
        "jd.com",
        "bilibili.com",
        "adobe.com",
        "canva.com",
        "figma.com",
        "notion.so",
        "openai.com",
        "anthropic.com",
        "chatgpt.com",
        "zoom.us",
        "shopify.com",
        "wordpress.org",
        "wordpress.com",
        "wix.com",
        "squarespace.com",
        "medium.com",
        "substack.com",
        "producthunt.com",
    }
)


def resolve_crux_cache_dir(cache_dir: str | Path | None = None) -> Path:
    if cache_dir and str(cache_dir).strip():
        return Path(str(cache_dir).strip()).expanduser()
    return _BACKEND_DIR / ".cache" / "crux"


def normalize_domain(url_or_origin: str) -> str:
    """将 URL、origin 或裸域名归一化为小写无 www 的 host。"""
    raw = (url_or_origin or "").strip().lower()
    if not raw:
        return ""
    if "://" not in raw:
        raw = f"https://{raw}"
    parsed = urlparse(raw)
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    return host


def _is_noise_domain(domain: str) -> bool:
    if not domain or "." not in domain:
        return True
    if domain.endswith((".gov", ".edu", ".mil", ".xxx", ".porn", ".adult", ".sex")) or ".gov." in domain or ".edu." in domain:
        return True
    stem = domain.rsplit(".", 1)[0]
    if any(tok in stem for tok in BLOCKED_DOMAIN_SUBSTRINGS):
        return True
    for root in NOISE_ROOT_DOMAINS:
        if domain == root or domain.endswith(f".{root}"):
            return True
    return False


def is_blocked_crux_page(text: str) -> bool:
    """过滤成人、赌博、盗版及被反爬拦截/空页面，防止脏站污染下游初筛。"""
    cleaned = (text or "").strip().lower()
    if len(cleaned) < 20:
        return True
    return any(tok in cleaned for tok in BLOCKED_PAGE_KEYWORDS)


def format_crux_bucket_label(rank: int | None) -> str:
    if rank is None or rank <= 0:
        return "未进入 CrUX 全球前 100 万（流量极低或刚上线）"
    if rank <= 1_000:
        return "Top 1K（巨头级流量）"
    if rank <= 5_000:
        return "Top 5K（头部流量站）"
    if rank <= 10_000:
        return "Top 10K（高流量热门站）"
    if rank <= 50_000:
        return "Top 50K（强自然流量站）"
    if rank <= 100_000:
        return "Top 100K（稳定中腰部独立站）"
    if rank <= 500_000:
        return "Top 500K（已跑出真实自然访问）"
    if rank <= 1_000_000:
        return "Top 1M（早期真实访客门槛）"
    return "Top 5M+（长尾有真实 Chrome 访问）"


def parse_crux_csv_gz(gz_bytes: bytes) -> dict[str, int]:
    """解析 CrUX `origin,rank` gzipped CSV，返回 {normalized_domain: best_rank}。"""
    rank_map: dict[str, int] = {}
    with gzip.GzipFile(fileobj=io.BytesIO(gz_bytes), mode="rb") as gz:
        text_stream = io.TextIOWrapper(gz, encoding="utf-8", errors="replace", newline="")
        reader = csv.reader(text_stream)
        for row in reader:
            if len(row) < 2:
                continue
            origin_raw, rank_raw = row[0].strip(), row[1].strip()
            if not origin_raw or origin_raw.lower() == "origin":
                continue
            try:
                rank = int(rank_raw)
            except ValueError:
                continue
            domain = normalize_domain(origin_raw)
            if not domain:
                continue
            existing = rank_map.get(domain)
            if existing is None or rank < existing:
                rank_map[domain] = rank
    return rank_map


async def load_crux_rank_map(
    filename: str = "current.csv.gz",
    *,
    cache_dir: str | Path | None = None,
    client: httpx.AsyncClient | None = None,
    force_refresh: bool = False,
) -> dict[str, int]:
    """加载指定 CrUX 全球榜映射，优先命中内存/本地磁盘缓存，失败时安全返回空字典。"""
    clean_name = Path(filename).name or "current.csv.gz"
    target_dir = resolve_crux_cache_dir(cache_dir)
    cache_path = target_dir / clean_name
    cache_key = str(cache_path.resolve())
    now = time.time()

    if not force_refresh and cache_key in _CRUX_MEM_CACHE:
        loaded_at, cached_map = _CRUX_MEM_CACHE[cache_key]
        if now - loaded_at < _MEM_CACHE_TTL_SECONDS and cached_map:
            return cached_map

    max_disk_age_seconds = 7 * 24 * 3600 if clean_name == "current.csv.gz" else 365 * 24 * 3600
    if (
        not force_refresh
        and cache_path.exists()
        and (now - cache_path.stat().st_mtime) < max_disk_age_seconds
    ):
        try:
            rank_map = parse_crux_csv_gz(cache_path.read_bytes())
            if rank_map:
                _CRUX_MEM_CACHE[cache_key] = (now, rank_map)
                return rank_map
        except Exception as exc:
            logger.warning("读取本地 CrUX 缓存失败 %s: %s", cache_path, exc)

    url = CRUX_CURRENT_URL if clean_name == "current.csv.gz" else f"{CRUX_FILE_BASE_URL}/{clean_name}"
    own_client = client is None
    http = client or httpx.AsyncClient(
        timeout=httpx.Timeout(20.0, connect=8.0),
        follow_redirects=True,
        headers={"User-Agent": "opportunity-radar/2.1"},
    )
    try:
        response = await http.get(url)
        response.raise_for_status()
        gz_bytes = response.content
        rank_map = parse_crux_csv_gz(gz_bytes)
        if rank_map:
            target_dir.mkdir(parents=True, exist_ok=True)
            tmp_path = cache_path.with_suffix(cache_path.suffix + ".tmp")
            tmp_path.write_bytes(gz_bytes)
            tmp_path.replace(cache_path)
            _CRUX_MEM_CACHE[cache_key] = (now, rank_map)
            logger.info("CrUX 榜单缓存已更新 %s (%d domains)", clean_name, len(rank_map))
            return rank_map
    except Exception as exc:
        logger.warning("下载 CrUX 榜单失败 (%s): %s", clean_name, exc)
        if cache_path.exists():
            try:
                rank_map = parse_crux_csv_gz(cache_path.read_bytes())
                if rank_map:
                    _CRUX_MEM_CACHE[cache_key] = (now, rank_map)
                    return rank_map
            except Exception:
                pass
    finally:
        if own_client:
            await http.aclose()
    return {}


async def lookup_crux_rank(
    url_or_domain: str,
    *,
    cache_dir: str | Path | None = None,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any] | None:
    """查询目标域名在最新 CrUX 全球榜中的真实 Chrome 访问量级桶位。"""
    domain = normalize_domain(url_or_domain)
    if not domain or "." not in domain:
        return None
    rank_map = await load_crux_rank_map(
        "current.csv.gz",
        cache_dir=cache_dir,
        client=client,
    )
    if not rank_map:
        return None
    rank = rank_map.get(domain)
    return {
        "domain": domain,
        "in_crux": rank is not None,
        "rank": rank,
        "bucket_label": format_crux_bucket_label(rank),
        "evidence_level": "traffic_estimate",
    }


async def list_crux_monthly_files(
    *,
    github_token: str = "",
    client: httpx.AsyncClient | None = None,
) -> list[str]:
    """列出 zakird/crux-top-lists/data/global 中按月份升序排列的 YYYYMM.csv.gz 文件名。"""
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "opportunity-radar/2.1",
    }
    if github_token.strip():
        headers["Authorization"] = f"Bearer {github_token.strip()}"

    own_client = client is None
    http = client or httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=8.0), follow_redirects=True)
    try:
        response = await http.get(CRUX_GITHUB_CONTENTS_URL, headers=headers)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, list):
            return []
        files = [
            str(item.get("name") or "")
            for item in payload
            if isinstance(item, dict) and _MONTHLY_FILE_RE.match(str(item.get("name") or ""))
        ]
        return sorted(files)
    except Exception as exc:
        logger.warning("获取 CrUX 月度文件目录失败: %s", exc)
        return []
    finally:
        if own_client:
            await http.aclose()


def _matches_tool_keywords(domain: str, keywords: tuple[str, ...]) -> list[str]:
    # 去掉末尾顶级域名片段，避免 .tool 或常见后缀误判，保留核心域名前缀做子串匹配
    stem = domain.rsplit(".", 1)[0] if "." in domain else domain
    return [kw for kw in keywords if kw in stem]


async def diff_crux_breakouts(
    prev_file: str | None = None,
    curr_file: str | None = None,
    *,
    cache_dir: str | Path | None = None,
    github_token: str = "",
    max_curr_rank: int = 500_000,
    min_jump_ratio: float = 2.0,
    tool_keywords: list[str] | tuple[str, ...] | None = None,
    limit: int = 25,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """对比相邻两月 CrUX 全球榜，筛出新进榜或排名跃升 >= 2x 的 Web 工具站域名。"""
    own_client = client is None
    http = client or httpx.AsyncClient(
        timeout=httpx.Timeout(20.0, connect=8.0),
        follow_redirects=True,
        headers={"User-Agent": "opportunity-radar/2.1"},
    )
    try:
        if not prev_file or not curr_file:
            monthly_files = await list_crux_monthly_files(
                github_token=github_token,
                client=http,
            )
            if len(monthly_files) < 2:
                return {"prev_file": prev_file or "", "curr_file": curr_file or "", "items": []}
            prev_file = prev_file or monthly_files[-2]
            curr_file = curr_file or monthly_files[-1]

        curr_map = await load_crux_rank_map(curr_file, cache_dir=cache_dir, client=http)
        prev_map = await load_crux_rank_map(prev_file, cache_dir=cache_dir, client=http)
        if not curr_map or not prev_map:
            return {"prev_file": prev_file, "curr_file": curr_file, "items": []}

        keywords = tuple(k.strip().lower() for k in (tool_keywords or DEFAULT_TOOL_DOMAIN_KEYWORDS) if k.strip())
        candidates: list[dict[str, Any]] = []

        for domain, curr_rank in curr_map.items():
            if curr_rank > max_curr_rank or _is_noise_domain(domain):
                continue
            matched_keywords = _matches_tool_keywords(domain, keywords)
            if not matched_keywords:
                continue

            prev_rank = prev_map.get(domain)
            if prev_rank is None:
                breakout_type = "new_entrant"
                jump_ratio = float(1_000_000 / max(curr_rank, 1))
                sort_priority = (0, curr_rank)
            elif prev_rank >= curr_rank * min_jump_ratio:
                breakout_type = "rank_jump"
                jump_ratio = round(prev_rank / max(curr_rank, 1), 2)
                sort_priority = (1, -jump_ratio, curr_rank)
            else:
                continue

            candidates.append(
                {
                    "domain": domain,
                    "url": f"https://{domain}",
                    "curr_rank": curr_rank,
                    "prev_rank": prev_rank,
                    "breakout_type": breakout_type,
                    "jump_ratio": jump_ratio,
                    "bucket_label": format_crux_bucket_label(curr_rank),
                    "matched_keywords": matched_keywords[:4],
                    "_sort_priority": sort_priority,
                }
            )

        candidates.sort(key=lambda item: item["_sort_priority"])
        items = []
        for item in candidates[:limit]:
            item.pop("_sort_priority", None)
            items.append(item)

        return {
            "prev_file": prev_file,
            "curr_file": curr_file,
            "items": items,
        }
    finally:
        if own_client:
            await http.aclose()
