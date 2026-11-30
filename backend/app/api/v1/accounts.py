from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.account import Account
from app.models.user import User
from app.schemas.account import AccountCreate, AccountListResponse, AccountOut, AccountUpdate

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
