import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.account import Account
from app.models.budget import Budget
from app.models.category import Category
from app.models.ledger import Ledger
from app.models.transaction import Transaction
from app.models.user import User
from app.services.seed_service import bootstrap_owner_and_defaults


async def test_seed_is_idempotent(db_session: AsyncSession) -> None:
    user1 = await bootstrap_owner_and_defaults(db_session)
    user2 = await bootstrap_owner_and_defaults(db_session)
    assert user1.id == user2.id

    user_count = await db_session.scalar(
        select(func.count()).select_from(User).where(User.username == settings.OWNER_USERNAME)
    )
    ledger_count = await db_session.scalar(
        select(func.count()).select_from(Ledger).where(Ledger.owner_id == user1.id)
    )
    account_count = await db_session.scalar(
        select(func.count()).select_from(Account).where(Account.user_id == user1.id)
    )
    preset_cat_count = await db_session.scalar(
        select(func.count()).select_from(Category).where(Category.user_id.is_(None))
    )

    assert user_count == 1
    assert ledger_count == 1
    assert account_count >= 4
    assert preset_cat_count >= 14

    account_count_after = await db_session.scalar(
        select(func.count()).select_from(Account).where(Account.user_id == user2.id)
    )
    assert account_count_after == account_count


async def test_login_success_and_failure(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    await bootstrap_owner_and_defaults(db_session)

    ok_resp = await async_client.post(
        "/api/v1/auth/login",
        json={"username": settings.OWNER_USERNAME, "password": settings.OWNER_PASSWORD},
    )
    assert ok_resp.status_code == 200
    body = ok_resp.json()
    assert body["token_type"] == "bearer"
    assert body["access_token"]
    assert body["user"]["username"] == settings.OWNER_USERNAME

    bad_pw = await async_client.post(
        "/api/v1/auth/login",
        json={"username": settings.OWNER_USERNAME, "password": "wrong-password"},
    )
    assert bad_pw.status_code == 401

    bad_user = await async_client.post(
        "/api/v1/auth/login",
        json={"username": "nonexistent", "password": settings.OWNER_PASSWORD},
    )
    assert bad_user.status_code == 401


async def test_auth_me_token_validation(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    await bootstrap_owner_and_defaults(db_session)

    missing_resp = await async_client.get("/api/v1/auth/me")
    assert missing_resp.status_code == 401

    invalid_resp = await async_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": "Bearer invalid.jwt.token"},
    )
    assert invalid_resp.status_code == 401

    login_resp = await async_client.post(
        "/api/v1/auth/login",
        json={"username": settings.OWNER_USERNAME, "password": settings.OWNER_PASSWORD},
    )
    token = login_resp.json()["access_token"]

    me_resp = await async_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert me_resp.status_code == 200
    me = me_resp.json()
    assert me["username"] == settings.OWNER_USERNAME
    assert me["default_ledger_id"] is not None
    assert me["account_count"] == 4
    assert me["category_count"] == 14


async def test_change_password_flow(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    await bootstrap_owner_and_defaults(db_session)

    login_resp = await async_client.post(
        "/api/v1/auth/login",
        json={"username": settings.OWNER_USERNAME, "password": settings.OWNER_PASSWORD},
    )
    token = login_resp.json()["access_token"]

    change_resp = await async_client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "old_password": settings.OWNER_PASSWORD,
            "new_password": "new-strong-password-999",
        },
    )
    assert change_resp.status_code == 204

    old_login = await async_client.post(
        "/api/v1/auth/login",
        json={"username": settings.OWNER_USERNAME, "password": settings.OWNER_PASSWORD},
    )
    assert old_login.status_code == 401

    new_login = await async_client.post(
        "/api/v1/auth/login",
        json={"username": settings.OWNER_USERNAME, "password": "new-strong-password-999"},
    )
    assert new_login.status_code == 200


async def test_db_constraints_reject_negative_amount_and_duplicate_total_budget(
    db_session: AsyncSession,
) -> None:
    user = await bootstrap_owner_and_defaults(db_session)
    ledger = await db_session.scalar(
        select(Ledger).where(Ledger.owner_id == user.id, Ledger.is_default.is_(True))
    )
    account = await db_session.scalar(select(Account).where(Account.user_id == user.id).limit(1))
    assert ledger is not None
    assert account is not None

    ledger_id = ledger.id
    account_id = account.id

    bad_tx = Transaction(
        client_tx_id=uuid.uuid4(),
        ledger_id=ledger_id,
        user_id=user.id,
        account_id=account_id,
        type="expense",
        amount_cents=-100,
        occurred_at=datetime.now(UTC),
    )
    db_session.add(bad_tx)
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()

    b1 = Budget(ledger_id=ledger_id, category_id=None, year_month="2026-11", limit_cents=500000)
    db_session.add(b1)
    await db_session.flush()

    b2 = Budget(ledger_id=ledger_id, category_id=None, year_month="2026-11", limit_cents=600000)
    db_session.add(b2)
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()


async def test_change_password_failure_branches(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    await bootstrap_owner_and_defaults(db_session)

    login_resp = await async_client.post(
        "/api/v1/auth/login",
        json={"username": settings.OWNER_USERNAME, "password": settings.OWNER_PASSWORD},
    )
    token = login_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    wrong_old = await async_client.post(
        "/api/v1/auth/change-password",
        headers=headers,
        json={"old_password": "wrong-old-password", "new_password": "new-strong-password-999"},
    )
    assert wrong_old.status_code == 400

    short_new = await async_client.post(
        "/api/v1/auth/change-password",
        headers=headers,
        json={"old_password": settings.OWNER_PASSWORD, "new_password": "short"},
    )
    assert short_new.status_code == 422


async def test_jwt_expired_wrong_type_and_inactive_user(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    user = await bootstrap_owner_and_defaults(db_session)
    now = datetime.now(UTC)

    expired_token = jwt.encode(
        {
            "sub": str(user.id),
            "type": "access",
            "iat": now - timedelta(days=2),
            "exp": now - timedelta(minutes=1),
        },
        settings.JWT_SECRET_KEY,
        algorithm=settings.JWT_ALGORITHM,
    )
    expired_resp = await async_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {expired_token}"},
    )
    assert expired_resp.status_code == 401

    wrong_type_token = jwt.encode(
        {"sub": str(user.id), "type": "refresh", "iat": now, "exp": now + timedelta(minutes=10)},
        settings.JWT_SECRET_KEY,
        algorithm=settings.JWT_ALGORITHM,
    )
    wrong_type_resp = await async_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {wrong_type_token}"},
    )
    assert wrong_type_resp.status_code == 401

    valid_token = jwt.encode(
        {"sub": str(user.id), "type": "access", "iat": now, "exp": now + timedelta(minutes=10)},
        settings.JWT_SECRET_KEY,
        algorithm=settings.JWT_ALGORITHM,
    )
    user.is_active = False
    await db_session.flush()

    inactive_resp = await async_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {valid_token}"},
    )
    assert inactive_resp.status_code == 401


async def test_remaining_db_constraints(db_session: AsyncSession) -> None:
    user = await bootstrap_owner_and_defaults(db_session)
    ledger = await db_session.scalar(
        select(Ledger).where(Ledger.owner_id == user.id, Ledger.is_default.is_(True))
    )
    accounts = (
        await db_session.scalars(select(Account).where(Account.user_id == user.id).limit(2))
    ).all()
    category = await db_session.scalar(select(Category).limit(1))
    assert ledger is not None
    assert len(accounts) == 2
    assert category is not None

    user_id = user.id
    ledger_id = ledger.id
    acc1_id = accounts[0].id
    acc2_id = accounts[1].id
    cat_id = category.id

    invalid_transactions = [
        # Zero amount
        Transaction(
            client_tx_id=uuid.uuid4(),
            ledger_id=ledger_id,
            user_id=user_id,
            account_id=acc1_id,
            type="expense",
            amount_cents=0,
            occurred_at=datetime.now(UTC),
        ),
        # Self transfer
        Transaction(
            client_tx_id=uuid.uuid4(),
            ledger_id=ledger_id,
            user_id=user_id,
            account_id=acc1_id,
            target_account_id=acc1_id,
            type="transfer",
            amount_cents=100,
            occurred_at=datetime.now(UTC),
        ),
        # Transfer missing target_account_id
        Transaction(
            client_tx_id=uuid.uuid4(),
            ledger_id=ledger_id,
            user_id=user_id,
            account_id=acc1_id,
            target_account_id=None,
            type="transfer",
            amount_cents=100,
            occurred_at=datetime.now(UTC),
        ),
        # Expense with non-null target_account_id
        Transaction(
            client_tx_id=uuid.uuid4(),
            ledger_id=ledger_id,
            user_id=user_id,
            account_id=acc1_id,
            target_account_id=acc2_id,
            type="expense",
            amount_cents=100,
            occurred_at=datetime.now(UTC),
        ),
    ]
    for tx in invalid_transactions:
        db_session.add(tx)
        with pytest.raises(IntegrityError):
            await db_session.flush()
        await db_session.rollback()

    # Negative budget
    db_session.add(
        Budget(ledger_id=ledger_id, category_id=None, year_month="2026-11", limit_cents=-1)
    )
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()

    # Invalid year_month format
    db_session.add(
        Budget(ledger_id=ledger_id, category_id=None, year_month="2026-99", limit_cents=1000)
    )
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()

    # Duplicate category budget
    db_session.add(
        Budget(ledger_id=ledger_id, category_id=cat_id, year_month="2026-11", limit_cents=1000)
    )
    await db_session.flush()
    db_session.add(
        Budget(ledger_id=ledger_id, category_id=cat_id, year_month="2026-11", limit_cents=2000)
    )
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()

    # Duplicate default ledger for same owner
    db_session.add(
        Ledger(owner_id=user_id, name="第二个默认账本", currency="CNY", is_default=True)
    )
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()
