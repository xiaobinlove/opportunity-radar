from __future__ import annotations

from collections.abc import Callable

from collectors.apify_collector import ApifyCollector
from collectors.base import BaseCollector, RawSignal
from collectors.community_collector import HackerNewsCollector, ProductHuntCollector
from collectors.demand_collectors import (
    DiscourseCollector,
    StackExchangeCollector,
    WordPressSupportCollector,
)
from collectors.reddit_collector import GitHubTrendingCollector, RedditCollector
from collectors.v2_collectors import (
    AppStoreGrossingCollector,
    CruxBreakoutCollector,
    GitHubSearchCollector,
    MicronsCollector,
    TrustMRRCollector,
)
from collectors.web_collector import WebCollector
from config.settings import GlobalSourceConfig, Settings, SourceConfig


def build_collector(
    source_config: SourceConfig,
    global_config: GlobalSourceConfig,
    settings: Settings,
    existing_hash_lookup: Callable[[list[str]], set[str]] | None = None,
) -> BaseCollector:
    """根据 sources.yaml 的 collector 和 platform 字段构建对应采集器实例。"""
    collector_type = source_config.collector.lower()
    platform = source_config.platform.lower()

    if collector_type == "api_rss":
        if platform == "reddit":
            return RedditCollector(source_config, global_config, settings, existing_hash_lookup)
        if platform == "github":
            return GitHubTrendingCollector(source_config, global_config, settings, existing_hash_lookup)
        if platform == "github_search":
            return GitHubSearchCollector(source_config, global_config, settings, existing_hash_lookup)
        if platform == "trustmrr":
            return TrustMRRCollector(source_config, global_config, settings, existing_hash_lookup)
        if platform == "microns":
            return MicronsCollector(source_config, global_config, settings, existing_hash_lookup)
        if platform == "appstore_grossing":
            return AppStoreGrossingCollector(source_config, global_config, settings, existing_hash_lookup)
        if platform == "crux_breakouts":
            return CruxBreakoutCollector(source_config, global_config, settings, existing_hash_lookup)
        if platform == "hackernews":
            return HackerNewsCollector(source_config, global_config, settings, existing_hash_lookup)
        if platform == "producthunt":
            return ProductHuntCollector(source_config, global_config, settings, existing_hash_lookup)
        if platform == "stackexchange":
            return StackExchangeCollector(source_config, global_config, settings, existing_hash_lookup)
        if platform == "wordpress_org":
            return WordPressSupportCollector(source_config, global_config, settings, existing_hash_lookup)
        if platform == "discourse":
            return DiscourseCollector(source_config, global_config, settings, existing_hash_lookup)
        raise ValueError(f"暂不支持的 api_rss 平台: {platform}")

    if collector_type == "firecrawl":
        return WebCollector(source_config, global_config, settings, existing_hash_lookup)

    if collector_type == "apify":
        return ApifyCollector(source_config, global_config, settings, existing_hash_lookup)

    raise ValueError(f"未知的 collector 类型: {collector_type}")


__all__ = [
    "ApifyCollector",
    "AppStoreGrossingCollector",
    "BaseCollector",
    "CruxBreakoutCollector",
    "DiscourseCollector",
    "GitHubSearchCollector",
    "GitHubTrendingCollector",
    "HackerNewsCollector",
    "MicronsCollector",
    "ProductHuntCollector",
    "RawSignal",
    "RedditCollector",
    "StackExchangeCollector",
    "TrustMRRCollector",
    "WebCollector",
    "WordPressSupportCollector",
    "build_collector",
]
