from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


BACKEND_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = BACKEND_DIR.parent
BASE_DIR = BACKEND_DIR


class GlobalSourceConfig(BaseModel):
    lookback_hours: int = 24
    max_items_per_source: int = 40
    max_content_chars: int = 4000


class SourceConfig(BaseModel):
    name: str
    platform: str
    collector: str
    enabled: bool = True
    description: str = ""
    params: dict[str, Any] = Field(default_factory=dict)


class SourcesFileConfig(BaseModel):
    global_config: GlobalSourceConfig = Field(default_factory=GlobalSourceConfig, alias="global")
    sources: list[SourceConfig] = Field(default_factory=list)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(str(ROOT_DIR / ".env"), str(BACKEND_DIR / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Database (推荐 VPS 自托管 PostgreSQL + pgvector；Supabase 作为托管备选)
    database_url: str = ""
    supabase_url: str = ""
    supabase_service_role_key: str = ""

    # LLM & Embedding
    llm_provider: str = "gemini"  # auto | openai_compatible | gemini | deepseek
    llm_triage_model: str = "gemini-4-hydrogen"
    llm_scorer_model: str = "gemini-4-neon"
    llm_triage_reasoning_effort: str = "low"  # none | low | medium | high | max (Gemini 4: LOW/MEDIUM/HIGH/XHIGH)
    llm_scorer_reasoning_effort: str = "medium"  # none | low | medium | high | max
    embedding_model: str = "gemini-embedding-001"
    embedding_dimensions: int = 1536
    openai_api_key: str = ""
    openai_base_url: str = ""
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    gemini_api_key: str = ""

    # Collectors
    apify_api_token: str = ""
    firecrawl_api_key: str = ""
    reddit_api_base_url: str = "https://arctic-shift.photon-reddit.com/api/posts/search"
    reddit_user_agent: str = "opportunity-radar/0.1"

    # Notifier
    feishu_webhook_url: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_channel_id: str = ""

    # Pipeline Guardrails
    max_deep_score_per_run: int = 50
    min_push_score: int = 75
    max_push_items: int = 5
    similarity_threshold: float = 0.88
    dedup_lookback_days: int = 14
    triage_concurrency: int = 5
    scorer_concurrency: int = 3
    negative_sample_days: int = 30
    negative_sample_limit: int = 5
    daily_budget_usd: float = 2.0
    log_level: str = "INFO"

    # API & Scheduler (v0.3–v1.1)
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    api_token: str = ""
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    scheduler_enabled: bool = True
    scheduler_cron: str = "30 7 * * *"
    scheduler_timezone: str = "Asia/Shanghai"
    weekly_digest_enabled: bool = True
    weekly_digest_cron: str = "0 20 * * 0"

    # Deep Dive Agent & Web Public URL (v0.4)
    web_public_url: str = ""
    deep_dive_max_queries: int = 3
    deep_dive_max_sources: int = 6

    @property
    def has_postgres(self) -> bool:
        return bool(self.database_url.strip())

    @property
    def has_supabase(self) -> bool:
        return bool(self.supabase_url and self.supabase_service_role_key)

    @property
    def has_feishu(self) -> bool:
        return bool(self.feishu_webhook_url)

    @property
    def has_telegram(self) -> bool:
        return bool(self.telegram_bot_token and self.telegram_chat_id)

    @property
    def has_telegram_channel(self) -> bool:
        return bool(self.telegram_bot_token and self.telegram_channel_id)

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


def load_sources_config(path: Path | None = None) -> SourcesFileConfig:
    config_path = path or (BASE_DIR / "config" / "sources.yaml")
    with config_path.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    return SourcesFileConfig.model_validate(raw)


def get_settings() -> Settings:
    return Settings()
