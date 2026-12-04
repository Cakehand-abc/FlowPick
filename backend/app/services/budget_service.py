from datetime import datetime

from fastapi import HTTPException, status
from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import SHANGHAI_TZ
from app.models.budget import Budget, BudgetAlertLog
from app.models.category import Category
from app.models.ledger import Ledger
from app.models.transaction import Transaction
from app.schemas.budget import (
    BudgetAlertOut,
    BudgetListResponse,
    BudgetProgressOut,
    BudgetStatus,
    BudgetUpsertRequest,
)
from app.services.transaction_service import _resolve_ledger_id, resolve_month_range


def _format_yuan(cents: int) -> str:
    abs_val = abs(cents)
    sign = "-" if cents < 0 else ""
    return f"{sign}{abs_val // 100}.{abs_val % 100:02d}"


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
    *,
    effective_ym: str | None = None,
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
        year_month=effective_ym or budget.year_month,
        limit_cents=budget.limit_cents,
        spent_cents=spent_cents,
        remaining_cents=remaining,
        usage_percent=usage_percent,
        status=budget_status,
        is_recurring=(budget.year_month == "default"),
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
            .where(
                Budget.ledger_id == resolved_ledger_id,
                Budget.year_month.in_([resolved_ym, "default"]),
            )
            .order_by(Budget.category_id.asc().nullsfirst(), Budget.id.asc())
        )
    ).all()

    merged: dict[int | None, tuple[Budget, str | None, str | None]] = {}
    for budget_obj, cat_name, cat_icon in rows:
        key = budget_obj.category_id
        if key not in merged or budget_obj.year_month == resolved_ym:
            merged[key] = (budget_obj, cat_name, cat_icon)

    total_budget: BudgetProgressOut | None = None
    category_budgets: list[BudgetProgressOut] = []
    for key, (budget_obj, cat_name, cat_icon) in merged.items():
        if key is None:
            total_budget = _to_progress_out(
                budget_obj, total_spent, effective_ym=resolved_ym
            )
        else:
            spent = by_cat.get(key, 0)
            category_budgets.append(
                _to_progress_out(
                    budget_obj,
                    spent,
                    effective_ym=resolved_ym,
                    cat_name=cat_name,
                    cat_icon=cat_icon,
                )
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

    progress_ym = (
        datetime.now(SHANGHAI_TZ).strftime("%Y-%m")
        if payload.year_month == "default"
        else payload.year_month
    )
    total_spent, by_cat = await _get_expense_spent_map(
        db, user_id, resolved_ledger_id, progress_ym
    )
    spent = total_spent if payload.category_id is None else by_cat.get(payload.category_id, 0)
    _, usage_pct, _ = _compute_progress(budget_obj.limit_cents, spent)

    # Clear obsolete alert logs if user raised the budget limit
    alert_cat_filter = (
        BudgetAlertLog.category_id.is_(None)
        if payload.category_id is None
        else BudgetAlertLog.category_id == payload.category_id
    )
    if usage_pct < 80.0:
        await db.execute(
            delete(BudgetAlertLog).where(
                BudgetAlertLog.ledger_id == resolved_ledger_id,
                BudgetAlertLog.year_month == progress_ym,
                alert_cat_filter,
            )
        )
        await db.commit()
    elif usage_pct < 100.0:
        await db.execute(
            delete(BudgetAlertLog).where(
                BudgetAlertLog.ledger_id == resolved_ledger_id,
                BudgetAlertLog.year_month == progress_ym,
                alert_cat_filter,
                BudgetAlertLog.threshold == 100,
            )
        )
        await db.commit()

    return _to_progress_out(
        budget_obj,
        spent,
        effective_ym=progress_ym,
        cat_name=cat_name,
        cat_icon=cat_icon,
    )


async def _has_alert_log(
    db: AsyncSession,
    ledger_id: int,
    category_id: int | None,
    year_month: str,
    threshold: int,
) -> bool:
    cat_filter = (
        BudgetAlertLog.category_id.is_(None)
        if category_id is None
        else BudgetAlertLog.category_id == category_id
    )
    existing = await db.scalar(
        select(BudgetAlertLog.id).where(
            BudgetAlertLog.ledger_id == ledger_id,
            BudgetAlertLog.year_month == year_month,
            BudgetAlertLog.threshold == threshold,
            cat_filter,
        )
    )
    return existing is not None


async def evaluate_budget_alerts(
    db: AsyncSession,
    user_id: int,
    ledger_id: int,
    category_id: int | None,
    occurred_at: datetime,
) -> list[BudgetAlertOut]:
    """Evaluate 80% / 100% thresholds for category and total budgets in current transaction."""
    ym = occurred_at.astimezone(SHANGHAI_TZ).strftime("%Y-%m")
    total_spent, by_cat = await _get_expense_spent_map(db, user_id, ledger_id, ym)

    target_cats: list[int | None] = []
    if category_id is not None:
        target_cats.append(category_id)
    target_cats.append(None)

    cat_conds = [Budget.category_id.is_(None)]
    if category_id is not None:
        cat_conds.append(Budget.category_id == category_id)

    rows = (
        await db.execute(
            select(Budget, Category.name)
            .outerjoin(Category, Budget.category_id == Category.id)
            .where(
                Budget.ledger_id == ledger_id,
                Budget.year_month.in_([ym, "default"]),
                or_(*cat_conds),
            )
        )
    ).all()

    effective_budgets: dict[int | None, tuple[Budget, str | None]] = {}
    for b_obj, c_name in rows:
        key = b_obj.category_id
        if key not in effective_budgets or b_obj.year_month == ym:
            effective_budgets[key] = (b_obj, c_name)

    alerts: list[BudgetAlertOut] = []
    for key in target_cats:
        entry = effective_budgets.get(key)
        if entry is None:
            continue
        budget_obj, c_name = entry
        spent = total_spent if key is None else by_cat.get(key, 0)
        limit = budget_obj.limit_cents
        if limit == 0 and spent == 0:
            continue

        remaining, usage_pct, _ = _compute_progress(limit, spent)
        label = c_name if c_name else "本月总"

        if usage_pct >= 100.0 or (limit == 0 and spent > 0):
            if not await _has_alert_log(db, ledger_id, key, ym, 100):
                db.add(
                    BudgetAlertLog(
                        user_id=user_id,
                        ledger_id=ledger_id,
                        category_id=key,
                        year_month=ym,
                        threshold=100,
                        spent_cents=spent,
                        limit_cents=limit,
                    )
                )
                if not await _has_alert_log(db, ledger_id, key, ym, 80):
                    db.add(
                        BudgetAlertLog(
                            user_id=user_id,
                            ledger_id=ledger_id,
                            category_id=key,
                            year_month=ym,
                            threshold=80,
                            spent_cents=spent,
                            limit_cents=limit,
                        )
                    )
                over = max(0, spent - limit)
                alerts.append(
                    BudgetAlertOut(
                        ledger_id=ledger_id,
                        category_id=key,
                        category_name=c_name,
                        year_month=ym,
                        threshold=100,
                        limit_cents=limit,
                        spent_cents=spent,
                        remaining_cents=remaining,
                        usage_percent=usage_pct,
                        title=f"{label}预算已达上限（{usage_pct}%）",
                        message=(
                            f"本月已花 ¥{_format_yuan(spent)} / ¥{_format_yuan(limit)}，"
                            f"已超支 ¥{_format_yuan(over)}"
                        ),
                    )
                )
        elif usage_pct >= 80.0:
            if not await _has_alert_log(db, ledger_id, key, ym, 80):
                db.add(
                    BudgetAlertLog(
                        user_id=user_id,
                        ledger_id=ledger_id,
                        category_id=key,
                        year_month=ym,
                        threshold=80,
                        spent_cents=spent,
                        limit_cents=limit,
                    )
                )
                alerts.append(
                    BudgetAlertOut(
                        ledger_id=ledger_id,
                        category_id=key,
                        category_name=c_name,
                        year_month=ym,
                        threshold=80,
                        limit_cents=limit,
                        spent_cents=spent,
                        remaining_cents=remaining,
                        usage_percent=usage_pct,
                        title=f"{label}预算提醒（已用 {usage_pct}%）",
                        message=(
                            f"本月已花 ¥{_format_yuan(spent)} / ¥{_format_yuan(limit)}，"
                            f"剩余 ¥{_format_yuan(remaining)}，注意控制哦"
                        ),
                    )
                )

    return alerts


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
