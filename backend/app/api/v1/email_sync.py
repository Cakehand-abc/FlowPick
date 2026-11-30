from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.config import settings
from app.core.database import get_db
from app.models.user import User
from app.schemas.pending import EmailSyncStatusOut, EmailSyncTriggerOut
from app.services import email_ingestor

router = APIRouter()


def _require_owner(user: User) -> None:
    if user.username != settings.OWNER_USERNAME:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only owner can access email sync",
        )


@router.get("/status", response_model=EmailSyncStatusOut)
async def get_email_sync_status(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> EmailSyncStatusOut:
    _require_owner(current_user)
    return await email_ingestor.get_sync_status(db, current_user.id)


@router.post("/trigger", response_model=EmailSyncTriggerOut)
async def trigger_email_sync(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> EmailSyncTriggerOut:
    _require_owner(current_user)
    return await email_ingestor.sync_user_mailbox(db, current_user.id)
