"""AI natural-language command parsing and execution endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_db
from app.models.user import User
from app.schemas.ai_actions import (
    AiExecuteRequest,
    AiExecuteResponse,
    AiParseRequest,
    AiParseResponse,
)
from app.services.ai_action_service import (
    execute_ai_actions,
    parse_natural_language_actions,
)

router = APIRouter()


@router.post("/parse", response_model=AiParseResponse)
async def parse_ai_actions(
    payload: AiParseRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> AiParseResponse:
    return await parse_natural_language_actions(db, current_user.id, payload.text)


@router.post("/execute", response_model=AiExecuteResponse)
async def execute_parsed_ai_actions(
    payload: AiExecuteRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> AiExecuteResponse:
    return await execute_ai_actions(db, current_user.id, payload.actions)
