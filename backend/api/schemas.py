from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class OpportunityPatchRequest(BaseModel):
    user_feedback: Literal["unreviewed", "starred", "archived", "dismissed"] | None = None
    workflow_stage: Literal[
        "inbox", "researching", "validating", "launched", "archived"
    ] | None = None
    user_notes: str | None = Field(default=None, max_length=10000)
    is_public: bool | None = None
    feedback_tags: list[str] | None = None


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
