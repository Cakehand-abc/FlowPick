import asyncio

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.security import hash_password
from app.models.account import Account
from app.models.budget import Budget
from app.models.category import Category
from app.models.ledger import Ledger
from app.models.user import User

DEFAULT_ACCOUNTS: tuple[tuple[str, str], ...] = (
    ("微信零钱", "wechat"),
    ("支付宝", "alipay"),
    ("储蓄卡", "bank"),
    ("现金", "cash"),
)

DEFAULT_EXPENSE_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("餐饮", "food"),
    ("咖啡", "coffee"),
    ("零食", "snack"),
    ("交通", "transport"),
    ("购物", "shopping"),
    ("日用", "daily"),
    ("住房", "housing"),
    ("娱乐", "entertainment"),
    ("医疗", "medical"),
    ("通讯", "telecom"),
    ("学习", "education"),
    ("其他支出", "other-expense"),
)

DEFAULT_INCOME_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("工资", "salary"),
    ("奖金", "bonus"),
    ("理财", "investment"),
    ("转账收款", "transfer"),
    ("其他收入", "other-income"),
)


async def bootstrap_owner_and_defaults(session: AsyncSession) -> User:
    """Idempotently initialize the owner user, default ledger, accounts, and preset categories."""
    await session.execute(text("SELECT pg_advisory_xact_lock(918273645)"))

    user_result = await session.execute(
        select(User).where(User.username == settings.OWNER_USERNAME)
    )
    user = user_result.scalar_one_or_none()
    if user is None:
        user = User(
            username=settings.OWNER_USERNAME,
            password_hash=hash_password(settings.OWNER_PASSWORD),
            display_name="Owner",
            is_active=True,
        )
        session.add(user)
        await session.flush()

    ledger_result = await session.execute(
        select(Ledger).where(Ledger.owner_id == user.id, Ledger.is_default.is_(True))
    )
    default_ledger = ledger_result.scalar_one_or_none()
    if default_ledger is None:
        default_ledger = Ledger(
            owner_id=user.id,
            name="日常账本",
            currency="CNY",
            is_default=True,
        )
        session.add(default_ledger)
        await session.flush()

    account_count = await session.scalar(
        select(func.count()).select_from(Account).where(Account.user_id == user.id)
    )
    if not account_count:
        for idx, (name, acc_type) in enumerate(DEFAULT_ACCOUNTS, start=1):
            session.add(
                Account(
                    user_id=user.id,
                    name=name,
                    type=acc_type,
                    balance_cents=0,
                    sort_order=idx,
                )
            )

    existing_global = set(
        (
            await session.execute(
                select(Category.type, Category.name).where(Category.user_id.is_(None))
            )
        ).all()
    )
    for idx, (name, icon) in enumerate(DEFAULT_EXPENSE_CATEGORIES, start=1):
        if ("expense", name) not in existing_global:
            session.add(
                Category(
                    user_id=None,
                    type="expense",
                    name=name,
                    icon=icon,
                    sort_order=idx,
                )
            )
    for idx, (name, icon) in enumerate(DEFAULT_INCOME_CATEGORIES, start=1):
        if ("income", name) not in existing_global:
            session.add(
                Category(
                    user_id=None,
                    type="income",
                    name=name,
                    icon=icon,
                    sort_order=idx,
                )
            )
        await session.flush()

    coffee_cat = await session.scalar(
        select(Category).where(
            Category.user_id.is_(None),
            Category.type == "expense",
            Category.name == "咖啡",
        )
    )
    if coffee_cat is None:
        coffee_cat = Category(
            user_id=None,
            type="expense",
            name="咖啡",
            icon="coffee",
            sort_order=2,
        )
        session.add(coffee_cat)
        await session.flush()

    snack_cat = await session.scalar(
        select(Category).where(
            Category.user_id.is_(None),
            Category.type == "expense",
            Category.name == "零食",
        )
    )
    if snack_cat is None:
        session.add(
            Category(
                user_id=None,
                type="expense",
                name="零食",
                icon="snack",
                sort_order=3,
            )
        )
        await session.flush()

    existing_coffee_budget = await session.scalar(
        select(Budget).where(
            Budget.ledger_id == default_ledger.id,
            Budget.category_id == coffee_cat.id,
        )
    )
    if existing_coffee_budget is None:
        session.add(
            Budget(
                ledger_id=default_ledger.id,
                category_id=coffee_cat.id,
                year_month="default",
                limit_cents=20000,
            )
        )

    await session.commit()
    await session.refresh(user)
    return user


async def _main() -> None:
    async with AsyncSessionLocal() as session:
        user = await bootstrap_owner_and_defaults(session)
        print(f"Seed complete for user: {user.username} (id={user.id})")


if __name__ == "__main__":
    asyncio.run(_main())
