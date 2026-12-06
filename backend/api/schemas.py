from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class OpportunityPatchRequest(BaseModel):
    user_feedback: Literal["unreviewed", "starred", "archived", "dismissed"] | None = None
    workflow_stage: Literal[
        "inbox", "researching", "validating", "launched", "archived"
    ] | None = None
    user_notes: str | None = Field(default=None, max_length=10000)
    is_public: bool | None = None


class BlacklistCreateRequest(BaseModel):
    keyword: str = Field(min_length=1, max_length=120)
    reason: str | None = Field(default=None, max_length=300)


class SourceToggleRequest(BaseModel):
    enabled: bool


class ManualRunRequest(BaseModel):
    sources: list[str] | None = None
    skip_collect: bool = False
    no_push: bool = False
    dry_run: bool = False
    max_pending: int = Field(default=200, ge=1, le=1000)
