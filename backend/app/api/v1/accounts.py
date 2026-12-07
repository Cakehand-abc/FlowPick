import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.constants import SHANGHAI_TZ
from app.core.database import get_db
from app.models.account import Account
from app.models.category import Category
from app.models.ledger import Ledger
from app.models.user import User
from app.schemas.account import (
    AccountCalibrateRequest,
    AccountCalibrateResponse,
    AccountCreate,
    AccountListResponse,
    AccountOut,
    AccountUpdate,
)
from app.schemas.transaction import TransactionCreate
from app.services import transaction_service

router = APIRouter()


@router.get("", response_model=AccountListResponse)
async def list_accounts(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    include_archived: Annotated[bool, Query()] = False,
) -> AccountListResponse:
    stmt = select(Account).where(Account.user_id == current_user.id)
    if not include_archived:
        stmt = stmt.where(Account.is_archived.is_(False))
    stmt = stmt.order_by(Account.sort_order.asc(), Account.id.asc())

    accounts = (await db.scalars(stmt)).all()
    total_balance = sum(acc.balance_cents for acc in accounts if not acc.is_archived)
    return AccountListResponse(
        total_balance_cents=total_balance,
        items=[AccountOut.model_validate(acc) for acc in accounts],
    )


@router.post("", response_model=AccountOut, status_code=status.HTTP_201_CREATED)
async def create_account(
    payload: AccountCreate,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AccountOut:
    acc = Account(
        user_id=current_user.id,
        name=payload.name,
        type=payload.type,
        balance_cents=payload.balance_cents,
        card_last4=payload.card_last4,
        sort_order=payload.sort_order,
    )
    db.add(acc)
    await db.commit()
    await db.refresh(acc)
    return AccountOut.model_validate(acc)


@router.patch("/{account_id}", response_model=AccountOut)
async def update_account(
    account_id: int,
    payload: AccountUpdate,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AccountOut:
    acc = await db.scalar(
        select(Account).where(Account.id == account_id, Account.user_id == current_user.id)
    )
    if acc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found")

    for field in payload.model_fields_set:
        setattr(acc, field, getattr(payload, field))

    await db.commit()
    await db.refresh(acc)
    return AccountOut.model_validate(acc)


@router.post("/{account_id}/calibrate", response_model=AccountCalibrateResponse)
async def calibrate_account_balance(
    account_id: int,
    payload: AccountCalibrateRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AccountCalibrateResponse:
    acc = await db.scalar(
        select(Account).where(Account.id == account_id, Account.user_id == current_user.id)
    )
    if acc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found")

    diff = payload.actual_balance_cents - acc.balance_cents
    if diff == 0:
        return AccountCalibrateResponse(
            account=AccountOut.model_validate(acc),
            diff_cents=0,
            transaction_id=None,
        )

    ledger = await db.scalar(
        select(Ledger)
        .where(Ledger.owner_id == current_user.id)
        .order_by(Ledger.is_default.desc(), Ledger.id.asc())
        .limit(1)
    )
    if ledger is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Default ledger missing"
        )

    tx_type = "income" if diff > 0 else "expense"
    cats = (
        await db.scalars(
            select(Category)
            .where(Category.user_id == current_user.id, Category.type == tx_type)
            .order_by(Category.sort_order.asc(), Category.id.asc())
        )
    ).all()
    preferred = ("理财收益", "利息", "其他收入") if diff > 0 else ("其他支出", "余额校准")
    cat_id: int | None = None
    for pname in preferred:
        hit = next((c for c in cats if c.name == pname), None)
        if hit is not None:
            cat_id = hit.id
            break
    if cat_id is None and cats:
        cat_id = cats[0].id
    if cat_id is None:
        fallback_cat = Category(
            user_id=current_user.id,
            type=tx_type,
            name="理财收益" if diff > 0 else "其他支出",
            icon="salary" if diff > 0 else "other",
            sort_order=99,
        )
        db.add(fallback_cat)
        await db.flush()
        cat_id = fallback_cat.id

    note = payload.note.strip() or (
        f"{acc.name}余额校准（{'理财收益' if diff > 0 else '差额扣减'}）"
    )
    tx_out, _ = await transaction_service.create_transaction(
        db,
        current_user.id,
        TransactionCreate(
            client_tx_id=uuid.uuid4(),
            ledger_id=ledger.id,
            type=tx_type,
            amount_cents=abs(diff),
            account_id=acc.id,
            category_id=cat_id,
            occurred_at=datetime.now(SHANGHAI_TZ),
            note=note,
        ),
        auto_commit=True,
    )
    await db.refresh(acc)
    return AccountCalibrateResponse(
        account=AccountOut.model_validate(acc),
        diff_cents=diff,
        transaction_id=tx_out.id,
    )
