"""Phase 5B investment sync, DCA schedule, and webhook endpoints."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_db
from app.core.constants import SHANGHAI_TZ
from app.models.invest import InvestDcaSchedule, InvestFund
from app.models.user import User
from app.services.invest.dca_sync import handle_dca_webhook, run_dca_prebooking
from app.services.invest.nav_sync import settle_pending_lots, sync_active_fund_navs

router = APIRouter(prefix="/invest", tags=["invest"])


class DcaWebhookPayload(BaseModel):
    event_type: Literal["DCA_SUCCESS", "DCA_FAILED"]
    raw_text: str = Field(min_length=1, max_length=2000)
    occurred_at: datetime
    fund_code: str | None = Field(default=None, max_length=16)


class DcaWebhookResponse(BaseModel):
    matched: bool
    lot_id: int | None
    fund_code: str | None
    new_status: str | None
    alert_title: str | None = None
    alert_body: str | None = None


class SyncNavResponse(BaseModel):
    total_funds: int
    synced_count: int
    failed_codes: list[str]
    settled_buy_count: int
    settled_sell_count: int


class SyncDcaPrebookPayload(BaseModel):
    target_date: date | None = None


class SyncDcaPrebookResponse(BaseModel):
    target_date: date
    skipped: bool
    created_count: int
    skipped_existing_count: int


class DcaScheduleCreate(BaseModel):
    fund_id: int
    amount_cents: int = Field(gt=0, le=9_999_999_999)
    frequency: Literal["TRADING_DAILY", "MONTHLY_DAYS"]
    schedule_days: list[int] = Field(default_factory=list)
    match_keyword: str = Field(default="", max_length=128)
    is_active: bool = True


class DcaScheduleUpdate(BaseModel):
    amount_cents: int | None = Field(default=None, gt=0, le=9_999_999_999)
    frequency: Literal["TRADING_DAILY", "MONTHLY_DAYS"] | None = None
    schedule_days: list[int] | None = None
    match_keyword: str | None = Field(default=None, max_length=100)
    is_active: bool | None = None


class DcaScheduleOut(BaseModel):
    id: int
    fund_id: int
    amount_cents: int
    frequency: str
    schedule_days: list[int]
    match_keyword: str | None
    is_active: bool

    model_config = {"from_attributes": True}


@router.post("/webhooks/dca-event", response_model=DcaWebhookResponse)
async def dca_event_webhook(
    payload: DcaWebhookPayload,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DcaWebhookResponse:
    res = await handle_dca_webhook(
        db,
        user_id=current_user.id,
        event_type=payload.event_type,
        raw_text=payload.raw_text,
        occurred_at=payload.occurred_at,
        fund_code=payload.fund_code,
    )
    return DcaWebhookResponse(
        matched=res.matched,
        lot_id=res.lot_id,
        fund_code=res.fund_code,
        new_status=res.new_status,
        alert_title=res.alert_title,
        alert_body=res.alert_body,
    )


@router.post("/sync/nav", response_model=SyncNavResponse)
async def trigger_nav_sync(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> SyncNavResponse:
    nav_res = await sync_active_fund_navs(db)
    settle_res = await settle_pending_lots(db, user_id=current_user.id)
    return SyncNavResponse(
        total_funds=nav_res.total_funds,
        synced_count=nav_res.synced_count,
        failed_codes=list(nav_res.failed_codes),
        settled_buy_count=settle_res.settled_buy_count,
        settled_sell_count=settle_res.settled_sell_count,
    )


@router.post("/sync/dca-prebook", response_model=SyncDcaPrebookResponse)
async def trigger_dca_prebook(
    payload: SyncDcaPrebookPayload | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> SyncDcaPrebookResponse:
    target = (
        payload.target_date
        if payload and payload.target_date
        else datetime.now(SHANGHAI_TZ).date()
    )
    res = await run_dca_prebooking(db, target_date=target, user_id=current_user.id)
    return SyncDcaPrebookResponse(
        target_date=res.target_date,
        skipped=res.skipped,
        created_count=res.created_count,
        skipped_existing_count=res.skipped_existing_count,
    )


@router.get("/dca-schedules", response_model=list[DcaScheduleOut])
async def list_dca_schedules(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[InvestDcaSchedule]:
    rows = (
        await db.scalars(
            select(InvestDcaSchedule)
            .where(InvestDcaSchedule.user_id == current_user.id)
            .order_by(InvestDcaSchedule.id.asc())
        )
    ).all()
    return list(rows)


@router.post("/dca-schedules", response_model=DcaScheduleOut, status_code=status.HTTP_201_CREATED)
async def create_dca_schedule(
    payload: DcaScheduleCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> InvestDcaSchedule:
    fund = await db.scalar(
        select(InvestFund).where(
            InvestFund.id == payload.fund_id,
            InvestFund.user_id == current_user.id,
        )
    )
    if fund is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Fund not found")

    sched = InvestDcaSchedule(
        user_id=current_user.id,
        fund_id=payload.fund_id,
        amount_cents=payload.amount_cents,
        frequency=payload.frequency,
        schedule_days=payload.schedule_days,
        match_keyword=(payload.match_keyword or "").strip(),
        is_active=payload.is_active,
    )
    db.add(sched)
    await db.commit()
    await db.refresh(sched)
    return sched


@router.patch("/dca-schedules/{schedule_id}", response_model=DcaScheduleOut)
async def update_dca_schedule(
    schedule_id: int,
    payload: DcaScheduleUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> InvestDcaSchedule:
    sched = await db.scalar(
        select(InvestDcaSchedule).where(
            InvestDcaSchedule.id == schedule_id,
            InvestDcaSchedule.user_id == current_user.id,
        )
    )
    if sched is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Schedule not found")

    for field, val in payload.model_dump(exclude_unset=True).items():
        if field == "match_keyword":
            val = (val or "").strip()
        setattr(sched, field, val)
    await db.commit()
    await db.refresh(sched)
    return sched


@router.delete("/dca-schedules/{schedule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_dca_schedule(
    schedule_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    sched = await db.scalar(
        select(InvestDcaSchedule).where(
            InvestDcaSchedule.id == schedule_id,
            InvestDcaSchedule.user_id == current_user.id,
        )
    )
    if sched is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Schedule not found")
    await db.delete(sched)
    await db.commit()
