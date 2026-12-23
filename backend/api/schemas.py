from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class OpportunityEvidenceItem(BaseModel):
    url: str = Field(min_length=1, max_length=1000)
    title: str | None = Field(default=None, max_length=300)
    platform: str | None = Field(default=None, max_length=64)


class OpportunityCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    pain_point_summary: str = Field(min_length=1, max_length=4000)
    category: str | None = Field(default=None, max_length=80)
    opportunity_kind: Literal[
        "tool_product",
        "content_site",
        "productized_service",
        "digital_asset",
        "acquire_or_arbitrage",
    ] | None = None
    opportunity_track: Literal["early_bird", "rising_wave", "oss_workflow"] | None = None
    target_audience: str | None = Field(default=None, max_length=500)
    monetization_model: str | None = Field(default=None, max_length=1000)
    mvp_action: str | None = Field(default=None, max_length=1500)
    acquisition_channel: str | None = Field(default=None, max_length=1000)
    risks_and_traps: str | None = Field(default=None, max_length=1500)
    core_evidence: str | None = Field(default=None, max_length=2000)
    total_score: int | None = Field(default=None, ge=0, le=100)
    scores: dict[str, int | float] | None = None
    tags: list[str] = Field(default_factory=list)
    evidence_urls: list[OpportunityEvidenceItem | str] = Field(default_factory=list)
    source_platform: str | None = Field(default=None, max_length=64)
    source_client: str | None = Field(default=None, max_length=64)
    user_feedback: Literal["unreviewed", "starred", "archived", "dismissed"] | None = None
    workflow_stage: Literal[
        "inbox", "researching", "validating", "launched", "archived"
    ] | None = None
    user_notes: str | None = Field(default=None, max_length=10000)
    card_v2: dict[str, Any] | None = None
    auto_score: bool = False
    force_create: bool = False
    notify_telegram: bool = False
    dedup_lookback_days: int | None = Field(default=None, ge=1, le=365)


class OpportunityPatchRequest(BaseModel):
    user_feedback: Literal["unreviewed", "starred", "archived", "dismissed"] | None = None
    workflow_stage: Literal[
        "inbox", "researching", "validating", "launched", "archived"
    ] | None = None
    user_notes: str | None = Field(default=None, max_length=10000)
    is_public: bool | None = None
    feedback_tags: list[str] | None = None
    validation_outcome: Literal[
        "none", "landing_page", "interview_positive", "paid_intent", "first_revenue"
    ] | None = None


class PreferenceProfileUpdateRequest(BaseModel):
    summary_md: str = Field(min_length=1, max_length=4000)
    preferred_patterns: list[str] = Field(default_factory=list)
    rejected_patterns: list[str] = Field(default_factory=list)
    suggested_blacklist: list[str] = Field(default_factory=list)


class BlacklistCreateRequest(BaseModel):
    keyword: str = Field(min_length=1, max_length=120)
    reason: str | None = Field(default=None, max_length=300)


class SourceToggleRequest(BaseModel):
    enabled: bool | None = None
    config_json: dict[str, Any] | None = None


class ManualRunRequest(BaseModel):
    sources: list[str] | None = None
    skip_collect: bool = False
    no_push: bool = False
    dry_run: bool = False
    max_pending: int = Field(default=200, ge=1, le=1000)


class DigestGenerateRequest(BaseModel):
    days: int = Field(default=7, ge=1, le=90)
    opportunity_ids: list[str] | None = None
    edition_key: str | None = Field(default=None, max_length=64)
    topic: str | None = Field(default=None, max_length=120)
    max_opportunities: int = Field(default=12, ge=1, le=30)


class DigestPatchRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    subtitle: str | None = Field(default=None, max_length=500)
    drafts_json: dict[str, str] | None = None
    clusters_json: list[dict] | None = None
    is_public: bool | None = None


class DigestTelegramPublishRequest(BaseModel):
    custom_html: str | None = Field(default=None, max_length=6000)


class SchedulerConfigUpdateRequest(BaseModel):
    enabled: bool | None = None
    cron: str | None = Field(default=None, min_length=5, max_length=64)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    weekly_digest_enabled: bool | None = None
    weekly_digest_cron: str | None = Field(default=None, min_length=5, max_length=64)


class LlmConfigUpdateRequest(BaseModel):
    llm_provider: Literal["gemini", "openai_compatible", "deepseek", "auto"] | None = None
    llm_triage_model: str | None = Field(default=None, min_length=1, max_length=120)
    llm_scorer_model: str | None = Field(default=None, min_length=1, max_length=120)
    llm_triage_reasoning_effort: Literal["none", "low", "medium", "high", "max"] | None = None
    llm_scorer_reasoning_effort: Literal["none", "low", "medium", "high", "max"] | None = None
    openai_wire_api: Literal["responses", "chat_completions"] | None = None


class LlmTestRequest(BaseModel):
    llm_provider: Literal["gemini", "openai_compatible", "deepseek", "auto"] | None = None
    model: str | None = Field(default=None, min_length=1, max_length=120)
    reasoning_effort: Literal["none", "low", "medium", "high", "max"] | None = None
    openai_wire_api: Literal["responses", "chat_completions"] | None = None


class SignalRescueRequest(BaseModel):
    note: str | None = Field(default=None, max_length=240)


class FounderProfileUpdateRequest(BaseModel):
    skills: list[str] = Field(default_factory=list)
    channels_assets: list[str] = Field(default_factory=list)
    weekly_hours: int = Field(default=15, ge=1, le=80)
    target_mrr_usd: int = Field(default=2000, ge=0, le=1000000)
    preferred_models: list[str] = Field(default_factory=list)
    hard_exclusions: list[str] = Field(default_factory=list)
    bio_notes: str = Field(default="", max_length=1000)


class ThemePatchRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    summary: str | None = Field(default=None, max_length=2000)
    status: Literal["emerging", "accelerating", "validated", "archived"] | None = None
    is_watched: bool | None = None
    watch_notes: str | None = Field(default=None, max_length=2000)


class ThemeRebuildRequest(BaseModel):
    days: int = Field(default=90, ge=1, le=365)


class SignalAuditRequest(BaseModel):
    verdict: Literal["true_negative", "false_negative"]
    note: str | None = Field(default=None, max_length=240)


class ProposalGenerateRequest(BaseModel):
    include_dynamic_discovery: bool = True


class ProposalResolveRequest(BaseModel):
    action: Literal["approve", "reject"]


class EnrichmentConfigUpdateRequest(BaseModel):
    enable_dataforseo: bool | None = None
    dataforseo_location_code: int | None = Field(default=None, ge=1, le=99999)
    dataforseo_language_code: str | None = Field(default=None, min_length=2, max_length=10)
