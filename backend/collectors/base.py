from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, HttpUrl

from config.settings import GlobalSourceConfig, Settings, SourceConfig

logger = logging.getLogger(__name__)


class RawSignal(BaseModel):
    """所有采集器输出的统一原始信号模型。"""

    source_platform: str
    source_name: str
    url: HttpUrl
    title: str
    raw_content: str
    author: str | None = None
    engagement_meta: dict[str, Any] = Field(default_factory=dict)
    published_at: datetime | None = None

    def to_db_dict(self, max_content_chars: int = 4000) -> dict[str, Any]:
        return {
            "source_platform": self.source_platform,
            "source_name": self.source_name,
            "url": str(self.url),
            "title": self.title.strip()[:500],
            "raw_content": truncate_text(self.raw_content, max_content_chars),
            "author": self.author,
            "engagement_meta": self.engagement_meta,
            "published_at": self.published_at.isoformat() if self.published_at else None,
        }


def truncate_text(text: str, max_chars: int = 4000) -> str:
    cleaned = (text or "").strip()
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max_chars - 3].rstrip() + "..."


class BaseCollector(ABC):
    """分级采集器基类。"""

    def __init__(
        self,
        source_config: SourceConfig,
        global_config: GlobalSourceConfig,
        settings: Settings,
        existing_hash_lookup: Callable[[list[str]], set[str]] | None = None,
    ) -> None:
        self.source_config = source_config
        self.global_config = global_config
        self.settings = settings
        self.existing_hash_lookup = existing_hash_lookup

    @property
    def source_name(self) -> str:
        return self.source_config.name

    @property
    def platform(self) -> str:
        return self.source_config.platform

    @property
    def params(self) -> dict[str, Any]:
        return self.source_config.params

    @abstractmethod
    async def collect(self) -> list[RawSignal]:
        """执行单源抓取并返回统一的 RawSignal 列表。"""
