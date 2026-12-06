from __future__ import annotations

import secrets
from typing import TYPE_CHECKING

from fastapi import Depends, HTTPException, Request, status

from config.settings import Settings
from db.repository import BaseRepository

if TYPE_CHECKING:
    from api.scheduler import RadarScheduler


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_repository(request: Request) -> BaseRepository:
    return request.app.state.repository


def get_scheduler(request: Request) -> "RadarScheduler":
    return request.app.state.scheduler


def verify_api_token(
    request: Request, settings: Settings = Depends(get_app_settings)
) -> None:
    expected = settings.api_token.strip()
    if not expected:
        return

    auth_header = request.headers.get("Authorization", "")
    token = ""
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
    if not token:
        token = request.headers.get("X-API-Key", "").strip()

    if not token or not secrets.compare_digest(token, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing API token",
            headers={"WWW-Authenticate": "Bearer"},
        )
