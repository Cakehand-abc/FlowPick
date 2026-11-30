from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.user import User
from app.schemas.stats import MonthlyStatsResponse, TrendStatsResponse
from app.services import stats_service

router = APIRouter()


@router.get("/monthly", response_model=MonthlyStatsResponse)
async def get_monthly_stats(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    year_month: Annotated[str | None, Query()] = None,
    ledger_id: Annotated[int | None, Query()] = None,
) -> MonthlyStatsResponse:
    return await stats_service.get_monthly_stats(
        db,
        current_user.id,
        year_month=year_month,
        ledger_id=ledger_id,
    )


@router.get("/trend", response_model=TrendStatsResponse)
async def get_trend_stats(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    months: Annotated[int, Query(ge=3, le=12)] = 6,
    end_month: Annotated[str | None, Query()] = None,
    ledger_id: Annotated[int | None, Query()] = None,
) -> TrendStatsResponse:
    return await stats_service.get_trend_stats(
        db,
        current_user.id,
        months=months,
        end_month=end_month,
        ledger_id=ledger_id,
    )
