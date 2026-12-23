from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger("opportunity_radar.settings")


BACKEND_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = BACKEND_DIR.parent
BASE_DIR = BACKEND_DIR
_DEFAULT_APP_VERSION = "2.4.1"


def get_app_version() -> str:
    """统一读取应用版本号：优先环境变量 APP_VERSION，其次仓库根目录 VERSION 文件。"""
    env_ver = (os.getenv("APP_VERSION") or "").strip().lstrip("vV")
    if env_ver:
        return env_ver
    for candidate in (ROOT_DIR / "VERSION", BACKEND_DIR / "VERSION"):
        if candidate.is_file():
            try:
                text = candidate.read_text(encoding="utf-8").strip().lstrip("vV")
                if text:
                    return text
            except Exception:
                pass
    return _DEFAULT_APP_VERSION


class GlobalSourceConfig(BaseModel):
    lookback_hours: int = 24
    max_items_per_source: int = 40
    max_content_chars: int = 4000


class SourceConfig(BaseModel):
    name: str
    platform: str
    collector: str
    role: Literal["demand", "supply", "validation"] = "demand"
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
    openai_wire_api: str = "chat_completions"  # chat_completions | responses
    openai_extra_headers: str = ""  # JSON 对象字符串，如 {"x-openai-actor-authorization":"..."}
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    gemini_api_key: str = ""

    # Collectors
    apify_api_token: str = ""
    firecrawl_api_key: str = ""
    trustmrr_token: str = ""
    producthunt_token: str = ""
    github_token: str = ""
    x_bearer_token: str = ""
    serper_api_key: str = ""
    dataforseo_login: str = ""
    dataforseo_password: str = ""
    enable_dataforseo: bool = False
    dataforseo_location_code: int = 2840  # United States
    dataforseo_language_code: str = "en"
    crux_cache_dir: str = ""
    enable_crux_lookup: bool = True
    reddit_api_base_url: str = "https://arctic-shift.photon-reddit.com/api/posts/search"
    reddit_user_agent: str = "opportunity-radar/0.1"

    # Notifier
    feishu_webhook_url: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_channel_id: str = ""

    # Pipeline Guardrails (v2.4 与生产实跑口径对齐)
    max_deep_score_per_run: int = 15
    min_push_score: int = 70
    min_practice_score: int = 50
    max_practice_items: int = 3
    min_push_personal_fit: int = 50
    max_push_items: int = 5
    similarity_threshold: float = 0.88
    dedup_lookback_days: int = 14
    theme_title_similarity_threshold: float = 0.72
    theme_similarity_threshold: float = 0.80
    theme_centroid_drift_floor: float = 0.75
    theme_cross_category_bonus: float = 0.03
    theme_seed_exempt_min_title_similarity: float = 0.68
    theme_first_seen_min_score: int = 80
    enable_pre_score_enrichment: bool = True
    enrichment_max_candidates: int = 15
    enable_push_rerank: bool = True
    enable_exploration_slot: bool = True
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
    mcp_api_token: str = ""
    mcp_dedup_lookback_days: int = 90
    search_keyword_title_boost: float = 0.06
    search_keyword_tag_boost: float = 0.03
    search_keyword_summary_boost: float = 0.02
    search_keyword_max_boost: float = 0.18
    search_generic_keyword_multiplier: float = 0.25  # 泛词加权倍率（核心词的 1/4，严格低于 1/3）
    search_generic_keywords: str = (
        "pdf,ai,saas,app,apps,web,site,tool,tools,seo,api,csv,ocr,mcp,chrome,"
        "platform,software,system,workflow,assistant,"
        "插件,工具,平台,软件,系统,网站,应用,商品,文案,视频,图片,文档,数据,自动,自动化,"
        "开源,托管,营销,独立站,开发者,创作者,效率,工作流,助手,代理,内容"
    )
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
    def has_dataforseo(self) -> bool:
        return bool(self.dataforseo_login.strip() and self.dataforseo_password.strip())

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

    @property
    def search_generic_keyword_set(self) -> frozenset[str]:
        return frozenset(
            item.strip().lower()
            for item in (self.search_generic_keywords or "").split(",")
            if item.strip()
        )

    @property
    def openai_extra_headers_dict(self) -> dict[str, str]:
        raw = (self.openai_extra_headers or "").strip()
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
        except Exception:
            logger.warning("OPENAI_EXTRA_HEADERS 不是合法 JSON 对象，已忽略。")
            return {}
        if not isinstance(parsed, dict):
            return {}
        return {
            str(k).strip(): str(v).strip()
            for k, v in parsed.items()
            if str(k).strip() and v is not None
        }


def apply_runtime_llm_settings(settings: Settings, repository: Any) -> Settings:
    """从数据库 app_settings['llm'] 加载前端切换的大模型配置，热覆盖运行态 Settings。"""
    try:
        saved = repository.get_app_setting("llm")
    except Exception as exc:
        logger.debug("读取 app_settings['llm'] 跳过: %s", exc)
        return settings

    if not saved or not isinstance(saved.get("value_json"), dict):
        return settings

    val = saved["value_json"]
    provider = str(val.get("llm_provider") or "").strip().lower()
    if provider in ("gemini", "openai_compatible", "deepseek", "auto"):
        settings.llm_provider = provider

    triage_model = str(val.get("llm_triage_model") or "").strip()
    if triage_model:
        settings.llm_triage_model = triage_model

    scorer_model = str(val.get("llm_scorer_model") or "").strip()
    if scorer_model:
        settings.llm_scorer_model = scorer_model

    triage_effort = str(val.get("llm_triage_reasoning_effort") or "").strip().lower()
    if triage_effort in ("none", "low", "medium", "high", "max"):
        settings.llm_triage_reasoning_effort = triage_effort

    scorer_effort = str(val.get("llm_scorer_reasoning_effort") or "").strip().lower()
    if scorer_effort in ("none", "low", "medium", "high", "max"):
        settings.llm_scorer_reasoning_effort = scorer_effort

    wire_api = str(val.get("openai_wire_api") or "").strip().lower()
    if wire_api in ("responses", "chat_completions"):
        settings.openai_wire_api = wire_api

    return settings


def apply_runtime_enrichment_settings(settings: Settings, repository: Any) -> Settings:
    """从数据库 app_settings['enrichment'] 加载前端切换的外部查量（DataForSEO 等）配置，热覆盖运行态 Settings。"""
    try:
        saved = repository.get_app_setting("enrichment")
    except Exception as exc:
        logger.debug("读取 app_settings['enrichment'] 跳过: %s", exc)
        return settings

    if not saved or not isinstance(saved.get("value_json"), dict):
        return settings

    val = saved["value_json"]
    if "enable_dataforseo" in val and val["enable_dataforseo"] is not None:
        settings.enable_dataforseo = bool(val["enable_dataforseo"])
    if val.get("dataforseo_location_code") is not None:
        try:
            loc = int(val["dataforseo_location_code"])
            if loc > 0:
                settings.dataforseo_location_code = loc
        except (TypeError, ValueError):
            pass
    lang = str(val.get("dataforseo_language_code") or "").strip().lower()
    if lang:
        settings.dataforseo_language_code = lang

    return settings


def load_sources_config(path: Path | None = None) -> SourcesFileConfig:
    config_path = path or (BASE_DIR / "config" / "sources.yaml")
    with config_path.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    return SourcesFileConfig.model_validate(raw)


def get_settings() -> Settings:
    return Settings()
