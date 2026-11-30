from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.config import settings
from app.core.database import get_db
from app.core.security import create_access_token, hash_password, verify_password
from app.models.account import Account
from app.models.category import Category
from app.models.ledger import Ledger
from app.models.user import User
from app.schemas.auth import (
    AuthMeResponse,
    ChangePasswordRequest,
    LoginRequest,
    TokenResponse,
    UserSummary,
)

router = APIRouter()


@router.post("/login", response_model=TokenResponse)
async def login(
    payload: LoginRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> TokenResponse:
    result = await db.execute(select(User).where(User.username == payload.username))
    user = result.scalar_one_or_none()
    if (
        user is None
        or not user.is_active
        or not verify_password(payload.password, user.password_hash)
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
        )

    token = create_access_token(user.id)
    return TokenResponse(
        access_token=token,
        expires_in=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        user=UserSummary(
            id=user.id,
            username=user.username,
            display_name=user.display_name,
        ),
    )


@router.get("/me", response_model=AuthMeResponse)
async def get_me(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AuthMeResponse:
    default_ledger_id = await db.scalar(
        select(Ledger.id).where(
            Ledger.owner_id == current_user.id,
            Ledger.is_default.is_(True),
        )
    )
    account_count = (
        await db.scalar(
            select(func.count())
            .select_from(Account)
            .where(Account.user_id == current_user.id, Account.is_archived.is_(False))
        )
        or 0
    )
    category_count = (
        await db.scalar(
            select(func.count())
            .select_from(Category)
            .where(
                or_(Category.user_id.is_(None), Category.user_id == current_user.id),
                Category.is_archived.is_(False),
            )
        )
        or 0
    )

    return AuthMeResponse(
        id=current_user.id,
        username=current_user.username,
        display_name=current_user.display_name,
        default_ledger_id=default_ledger_id,
        account_count=account_count,
        category_count=category_count,
    )


@router.post("/change-password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(
    payload: ChangePasswordRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> Response:
    if not verify_password(payload.old_password, current_user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Incorrect old password",
        )

    current_user.password_hash = hash_password(payload.new_password)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
