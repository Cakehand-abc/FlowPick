from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.user import User
from app.schemas.pending import (
    PendingConfirmRequest,
    PendingIngestRequest,
    PendingListResponse,
    PendingTransactionOut,
)
from app.schemas.transaction import TransactionOut
from app.services import pending_service

router = APIRouter()


@router.get("", response_model=PendingListResponse)
async def list_pending(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    status_filter: Annotated[
        Literal["pending", "confirmed", "ignored", "merged", "all"],
        Query(alias="status"),
    ] = "pending",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> PendingListResponse:
    return await pending_service.list_pending(
        db,
        current_user.id,
        status_filter=status_filter,
        limit=limit,
    )


@router.post("/ingest", response_model=PendingTransactionOut, status_code=status.HTTP_201_CREATED)
async def ingest_pending(
    payload: PendingIngestRequest,
    response: Response,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> PendingTransactionOut:
    item, action = await pending_service.ingest_candidate(db, current_user.id, payload)
    response.status_code = status.HTTP_201_CREATED if action == "created" else status.HTTP_200_OK
    return item


@router.post("/{pending_id}/confirm", response_model=TransactionOut)
async def confirm_pending(
    pending_id: int,
    payload: PendingConfirmRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> TransactionOut:
    return await pending_service.confirm_pending(db, current_user.id, pending_id, payload)


@router.post("/{pending_id}/ignore", status_code=status.HTTP_204_NO_CONTENT)
async def ignore_pending(
    pending_id: int,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> Response:
    await pending_service.ignore_pending(db, current_user.id, pending_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
