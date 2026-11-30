from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.user import User
from app.schemas.budget import BudgetListResponse, BudgetProgressOut, BudgetUpsertRequest
from app.services import budget_service

router = APIRouter()


@router.get("", response_model=BudgetListResponse)
async def list_budgets(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    year_month: Annotated[str | None, Query()] = None,
    ledger_id: Annotated[int | None, Query()] = None,
) -> BudgetListResponse:
    return await budget_service.list_budgets(
        db,
        current_user.id,
        year_month=year_month,
        ledger_id=ledger_id,
    )


@router.put("", response_model=BudgetProgressOut)
async def upsert_budget(
    payload: BudgetUpsertRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> BudgetProgressOut:
    return await budget_service.upsert_budget(db, current_user.id, payload)


@router.delete("/{budget_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_budget(
    budget_id: int,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> Response:
    await budget_service.delete_budget(db, current_user.id, budget_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
