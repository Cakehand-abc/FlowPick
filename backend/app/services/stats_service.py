import calendar
from datetime import UTC, datetime

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.category import Category
from app.models.transaction import Transaction
from app.schemas.stats import (
    CategoryStatsItem,
    DailyStatsPoint,
    MonthlyStatsResponse,
    TrendMonthPoint,
    TrendStatsResponse,
)
from app.services.transaction_service import SHANGHAI_TZ, _resolve_ledger_id, resolve_month_range


async def get_monthly_stats(
    db: AsyncSession,
    user_id: int,
    *,
    year_month: str | None = None,
    ledger_id: int | None = None,
) -> MonthlyStatsResponse:
    resolved_ym, start_utc, end_utc = resolve_month_range(year_month)
    resolved_ledger_id = await _resolve_ledger_id(db, user_id, ledger_id)

    base_filters = [
        Transaction.user_id == user_id,
        Transaction.ledger_id == resolved_ledger_id,
        Transaction.is_deleted.is_(False),
        Transaction.type.in_(["expense", "income"]),
        Transaction.occurred_at >= start_utc,
        Transaction.occurred_at < end_utc,
    ]

    local_date = func.date(func.timezone("Asia/Shanghai", Transaction.occurred_at))
    daily_rows = (
        await db.execute(
            select(
                local_date.label("day"),
                func.coalesce(
                    func.sum(
                        case((Transaction.type == "expense", Transaction.amount_cents), else_=0)
                    ),
                    0,
                ).label("expense_cents"),
                func.coalesce(
                    func.sum(
                        case((Transaction.type == "income", Transaction.amount_cents), else_=0)
                    ),
                    0,
                ).label("income_cents"),
                func.count().label("tx_count"),
            )
            .where(*base_filters)
            .group_by(local_date)
        )
    ).all()

    daily_map: dict[str, tuple[int, int]] = {}
    total_expense = 0
    total_income = 0
    tx_count = 0
    for row in daily_rows:
        day_str = row.day.isoformat()
        exp = int(row.expense_cents)
        inc = int(row.income_cents)
        daily_map[day_str] = (exp, inc)
        total_expense += exp
        total_income += inc
        tx_count += int(row.tx_count)

    year_num, month_num = (int(p) for p in resolved_ym.split("-"))
    days_in_month = calendar.monthrange(year_num, month_num)[1]
    daily_series = []
    for day in range(1, days_in_month + 1):
        date_str = f"{year_num:04d}-{month_num:02d}-{day:02d}"
        exp, inc = daily_map.get(date_str, (0, 0))
        daily_series.append(
            DailyStatsPoint(date=date_str, expense_cents=exp, income_cents=inc)
        )

    cat_rows = (
        await db.execute(
            select(
                Transaction.type.label("tx_type"),
                Transaction.category_id.label("category_id"),
                func.coalesce(Category.name, "未分类").label("category_name"),
                func.coalesce(Category.icon, "category").label("category_icon"),
                func.coalesce(func.sum(Transaction.amount_cents), 0).label("amount_cents"),
                func.count().label("tx_count"),
            )
            .outerjoin(Category, Transaction.category_id == Category.id)
            .where(*base_filters)
            .group_by(Transaction.type, Transaction.category_id, Category.name, Category.icon)
            .order_by(func.sum(Transaction.amount_cents).desc())
        )
    ).all()

    expense_cats: list[CategoryStatsItem] = []
    income_cats: list[CategoryStatsItem] = []
    for row in cat_rows:
        amt = int(row.amount_cents)
        denom = total_expense if row.tx_type == "expense" else total_income
        ratio_bp = round(amt * 10000 / denom) if denom > 0 else 0
        item = CategoryStatsItem(
            category_id=row.category_id,
            category_name=row.category_name,
            category_icon=row.category_icon,
            amount_cents=amt,
            tx_count=int(row.tx_count),
            ratio_bp=ratio_bp,
        )
        if row.tx_type == "expense":
            expense_cats.append(item)
        else:
            income_cats.append(item)

    return MonthlyStatsResponse(
        year_month=resolved_ym,
        total_expense_cents=total_expense,
        total_income_cents=total_income,
        net_cents=total_income - total_expense,
        tx_count=tx_count,
        daily_series=daily_series,
        expense_by_category=expense_cats,
        income_by_category=income_cats,
    )


def _shift_ym(year: int, month: int, delta: int) -> tuple[int, int]:
    total = year * 12 + (month - 1) + delta
    return total // 12, (total % 12) + 1


async def get_trend_stats(
    db: AsyncSession,
    user_id: int,
    *,
    months: int = 6,
    end_month: str | None = None,
    ledger_id: int | None = None,
) -> TrendStatsResponse:
    resolved_end_ym, _, end_utc = resolve_month_range(end_month)
    resolved_ledger_id = await _resolve_ledger_id(db, user_id, ledger_id)

    end_y, end_m = (int(p) for p in resolved_end_ym.split("-"))
    start_y, start_m = _shift_ym(end_y, end_m, -(months - 1))
    start_utc = datetime(start_y, start_m, 1, tzinfo=SHANGHAI_TZ).astimezone(UTC)

    ym_expr = func.to_char(func.timezone("Asia/Shanghai", Transaction.occurred_at), "YYYY-MM")
    rows = (
        await db.execute(
            select(
                ym_expr.label("ym"),
                func.coalesce(
                    func.sum(
                        case((Transaction.type == "expense", Transaction.amount_cents), else_=0)
                    ),
                    0,
                ).label("expense_cents"),
                func.coalesce(
                    func.sum(
                        case((Transaction.type == "income", Transaction.amount_cents), else_=0)
                    ),
                    0,
                ).label("income_cents"),
            )
            .where(
                Transaction.user_id == user_id,
                Transaction.ledger_id == resolved_ledger_id,
                Transaction.is_deleted.is_(False),
                Transaction.type.in_(["expense", "income"]),
                Transaction.occurred_at >= start_utc,
                Transaction.occurred_at < end_utc,
            )
            .group_by(ym_expr)
        )
    ).all()

    by_ym = {row.ym: (int(row.expense_cents), int(row.income_cents)) for row in rows}
    items: list[TrendMonthPoint] = []
    for offset in range(months):
        y, m = _shift_ym(start_y, start_m, offset)
        ym = f"{y:04d}-{m:02d}"
        exp, inc = by_ym.get(ym, (0, 0))
        items.append(
            TrendMonthPoint(
                year_month=ym,
                expense_cents=exp,
                income_cents=inc,
                net_cents=inc - exp,
            )
        )
    return TrendStatsResponse(items=items)
