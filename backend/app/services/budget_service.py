from fastapi import HTTPException, status
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.budget import Budget
from app.models.category import Category
from app.models.ledger import Ledger
from app.models.transaction import Transaction
from app.schemas.budget import (
    BudgetListResponse,
    BudgetProgressOut,
    BudgetStatus,
    BudgetUpsertRequest,
)
from app.services.transaction_service import _resolve_ledger_id, resolve_month_range


def _compute_progress(limit_cents: int, spent_cents: int) -> tuple[int, float, BudgetStatus]:
    remaining = limit_cents - spent_cents
    if limit_cents == 0:
        if spent_cents > 0:
            return remaining, 100.0, "exceeded"
        return remaining, 0.0, "normal"

    usage_percent = round(spent_cents * 100 / limit_cents, 1)
    if spent_cents >= limit_cents:
        budget_status: BudgetStatus = "exceeded"
    elif spent_cents * 100 >= limit_cents * 80:
        budget_status = "warning"
    else:
        budget_status = "normal"
    return remaining, usage_percent, budget_status


async def _get_expense_spent_map(
    db: AsyncSession,
    user_id: int,
    ledger_id: int,
    year_month: str,
) -> tuple[int, dict[int, int]]:
    _, start_utc, end_utc = resolve_month_range(year_month)
    rows = (
        await db.execute(
            select(
                Transaction.category_id,
                func.coalesce(func.sum(Transaction.amount_cents), 0).label("spent_cents"),
            )
            .where(
                Transaction.user_id == user_id,
                Transaction.ledger_id == ledger_id,
                Transaction.is_deleted.is_(False),
                Transaction.type == "expense",
                Transaction.occurred_at >= start_utc,
                Transaction.occurred_at < end_utc,
            )
            .group_by(Transaction.category_id)
        )
    ).all()

    total_spent = 0
    by_cat: dict[int, int] = {}
    for row in rows:
        amt = int(row.spent_cents)
        total_spent += amt
        if row.category_id is not None:
            by_cat[row.category_id] = amt
    return total_spent, by_cat


def _to_progress_out(
    budget: Budget,
    spent_cents: int,
    cat_name: str | None = None,
    cat_icon: str | None = None,
) -> BudgetProgressOut:
    remaining, usage_percent, budget_status = _compute_progress(budget.limit_cents, spent_cents)
    return BudgetProgressOut(
        id=budget.id,
        ledger_id=budget.ledger_id,
        category_id=budget.category_id,
        category_name=cat_name,
        category_icon=cat_icon,
        year_month=budget.year_month,
        limit_cents=budget.limit_cents,
        spent_cents=spent_cents,
        remaining_cents=remaining,
        usage_percent=usage_percent,
        status=budget_status,
    )


async def list_budgets(
    db: AsyncSession,
    user_id: int,
    *,
    year_month: str | None = None,
    ledger_id: int | None = None,
) -> BudgetListResponse:
    resolved_ym, _, _ = resolve_month_range(year_month)
    resolved_ledger_id = await _resolve_ledger_id(db, user_id, ledger_id)
    total_spent, by_cat = await _get_expense_spent_map(
        db, user_id, resolved_ledger_id, resolved_ym
    )

    rows = (
        await db.execute(
            select(Budget, Category.name, Category.icon)
            .outerjoin(Category, Budget.category_id == Category.id)
            .where(Budget.ledger_id == resolved_ledger_id, Budget.year_month == resolved_ym)
            .order_by(Budget.category_id.asc().nullsfirst(), Budget.id.asc())
        )
    ).all()

    total_budget: BudgetProgressOut | None = None
    category_budgets: list[BudgetProgressOut] = []
    for budget_obj, cat_name, cat_icon in rows:
        if budget_obj.category_id is None:
            total_budget = _to_progress_out(budget_obj, total_spent)
        else:
            spent = by_cat.get(budget_obj.category_id, 0)
            category_budgets.append(
                _to_progress_out(budget_obj, spent, cat_name=cat_name, cat_icon=cat_icon)
            )

    return BudgetListResponse(
        year_month=resolved_ym,
        total_budget=total_budget,
        category_budgets=category_budgets,
    )


async def upsert_budget(
    db: AsyncSession,
    user_id: int,
    payload: BudgetUpsertRequest,
) -> BudgetProgressOut:
    resolved_ledger_id = await _resolve_ledger_id(db, user_id, payload.ledger_id)

    cat_name: str | None = None
    cat_icon: str | None = None
    if payload.category_id is not None:
        cat = await db.scalar(
            select(Category).where(
                Category.id == payload.category_id,
                or_(Category.user_id.is_(None), Category.user_id == user_id),
                Category.is_archived.is_(False),
            )
        )
        if cat is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Category not found")
        if cat.type != "expense":
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Budgets can only be set for expense categories",
            )
        cat_name = cat.name
        cat_icon = cat.icon

    cat_filter = (
        Budget.category_id.is_(None)
        if payload.category_id is None
        else Budget.category_id == payload.category_id
    )
    existing = await db.scalar(
        select(Budget).where(
            Budget.ledger_id == resolved_ledger_id,
            Budget.year_month == payload.year_month,
            cat_filter,
        )
    )
    if existing is not None:
        existing.limit_cents = payload.limit_cents
        await db.commit()
        await db.refresh(existing)
        budget_obj = existing
    else:
        budget_obj = Budget(
            ledger_id=resolved_ledger_id,
            category_id=payload.category_id,
            year_month=payload.year_month,
            limit_cents=payload.limit_cents,
        )
        db.add(budget_obj)
        try:
            await db.commit()
        except IntegrityError as exc:
            await db.rollback()
            raced = await db.scalar(
                select(Budget).where(
                    Budget.ledger_id == resolved_ledger_id,
                    Budget.year_month == payload.year_month,
                    cat_filter,
                )
            )
            if raced is None:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Invalid budget data",
                ) from exc
            raced.limit_cents = payload.limit_cents
            await db.commit()
            await db.refresh(raced)
            budget_obj = raced
        else:
            await db.refresh(budget_obj)

    total_spent, by_cat = await _get_expense_spent_map(
        db, user_id, resolved_ledger_id, payload.year_month
    )
    spent = total_spent if payload.category_id is None else by_cat.get(payload.category_id, 0)
    return _to_progress_out(budget_obj, spent, cat_name=cat_name, cat_icon=cat_icon)


async def delete_budget(db: AsyncSession, user_id: int, budget_id: int) -> None:
    budget = await db.scalar(
        select(Budget)
        .join(Ledger, Budget.ledger_id == Ledger.id)
        .where(Budget.id == budget_id, Ledger.owner_id == user_id)
    )
    if budget is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Budget not found")
    await db.delete(budget)
    await db.commit()
