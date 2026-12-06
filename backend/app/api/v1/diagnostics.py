"""Diagnostics & persistent log inspection/upload endpoints."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.api.deps import get_current_user
from app.core.logging_config import append_client_logs, read_recent_events
from app.models.user import User

router = APIRouter()


class ClientLogUploadRequest(BaseModel):
    device_model: str = Field(default="android", max_length=64)
    app_version: str = Field(default="", max_length=32)
    lines: list[str] = Field(min_length=1, max_length=500)


class ClientLogUploadResponse(BaseModel):
    saved_lines: int


class RecentEventsResponse(BaseModel):
    items: list[dict[str, Any]]


@router.post("/client-logs", response_model=ClientLogUploadResponse)
async def upload_client_logs(
    payload: ClientLogUploadRequest,
    current_user: Annotated[User, Depends(get_current_user)],
) -> ClientLogUploadResponse:
    saved = append_client_logs(
        current_user.id,
        payload.device_model,
        payload.app_version,
        payload.lines,
    )
    return ClientLogUploadResponse(saved_lines=saved)


@router.get("/recent-events", response_model=RecentEventsResponse)
async def get_recent_events(
    _: Annotated[User, Depends(get_current_user)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> RecentEventsResponse:
    return RecentEventsResponse(items=read_recent_events(limit=limit))
