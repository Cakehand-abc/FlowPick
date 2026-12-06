from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.user import User
from app.schemas.transaction import (
    OffsetReimbursementRequest,
    OffsetReimbursementResponse,
    ReimbursementSuggestionListResponse,
    TransactionCreate,
    TransactionListResponse,
    TransactionOut,
    TransactionType,
    TransactionUpdate,
)
from app.services import export_service, transaction_service

router = APIRouter()


@router.get("", response_model=TransactionListResponse)
async def list_transactions(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    year_month: Annotated[str | None, Query()] = None,
    ledger_id: Annotated[int | None, Query()] = None,
    tx_type: Annotated[TransactionType | None, Query(alias="type")] = None,
    account_id: Annotated[int | None, Query()] = None,
    category_id: Annotated[int | None, Query()] = None,
    keyword: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> TransactionListResponse:
    return await transaction_service.list_transactions(
        db,
        current_user.id,
        year_month=year_month,
        ledger_id=ledger_id,
        tx_type=tx_type,
        account_id=account_id,
        category_id=category_id,
        keyword=keyword,
        limit=limit,
        offset=offset,
    )


@router.post("", response_model=TransactionOut)
async def create_transaction(
    payload: TransactionCreate,
    response: Response,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> TransactionOut:
    tx_out, created = await transaction_service.create_transaction(db, current_user.id, payload)
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return tx_out


@router.get("/export")
async def export_transactions(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    year_month: Annotated[str | None, Query()] = None,
    ledger_id: Annotated[int | None, Query()] = None,
    tx_type: Annotated[TransactionType | None, Query(alias="type")] = None,
    account_id: Annotated[int | None, Query()] = None,
    category_id: Annotated[int | None, Query()] = None,
    keyword: Annotated[str | None, Query()] = None,
) -> Response:
    filename, csv_bytes = await export_service.export_transactions_csv(
        db,
        current_user.id,
        year_month=year_month,
        ledger_id=ledger_id,
        tx_type=tx_type,
        account_id=account_id,
        category_id=category_id,
        keyword=keyword,
    )
    return Response(
        content=csv_bytes,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/reimbursement-suggestions", response_model=ReimbursementSuggestionListResponse)
async def list_reimbursement_suggestions(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    year_month: Annotated[str | None, Query()] = None,
) -> ReimbursementSuggestionListResponse:
    return await transaction_service.list_reimbursement_suggestions(
        db,
        current_user.id,
        year_month=year_month,
    )


@router.post("/offset-reimbursement", response_model=OffsetReimbursementResponse)
async def offset_reimbursement(
    payload: OffsetReimbursementRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> OffsetReimbursementResponse:
    return await transaction_service.offset_reimbursement(db, current_user.id, payload)


@router.get("/{tx_id}", response_model=TransactionOut)
async def get_transaction(
    tx_id: int,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> TransactionOut:
    return await transaction_service.get_transaction(db, current_user.id, tx_id)


@router.patch("/{tx_id}", response_model=TransactionOut)
async def update_transaction(
    tx_id: int,
    payload: TransactionUpdate,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> TransactionOut:
    return await transaction_service.update_transaction(db, current_user.id, tx_id, payload)


@router.delete("/{tx_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_transaction(
    tx_id: int,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> Response:
    await transaction_service.delete_transaction(db, current_user.id, tx_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
