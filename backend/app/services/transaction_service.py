import re
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy import case, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.constants import SHANGHAI_TZ
from app.core.logging_config import log_event
from app.models.account import Account
from app.models.category import Category
from app.models.ledger import Ledger
from app.models.transaction import Transaction
from app.schemas.transaction import (
    OffsetReimbursementRequest,
    OffsetReimbursementResponse,
    ReimbursementSuggestion,
    ReimbursementSuggestionListResponse,
    TransactionCreate,
    TransactionListResponse,
    TransactionOut,
    TransactionSummary,
    TransactionUpdate,
)

_YEAR_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")


def resolve_month_range(year_month: str | None) -> tuple[str, datetime, datetime]:
    """Resolve YYYY-MM in Asia/Shanghai into UTC half-open [start, end) bounds."""
    if year_month is None:
        year_month = datetime.now(SHANGHAI_TZ).strftime("%Y-%m")
    match = _YEAR_MONTH_RE.match(year_month)
    if not match:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="year_month must match YYYY-MM",
        )
    year = int(match.group(1))
    month = int(match.group(2))
    start_local = datetime(year, month, 1, tzinfo=SHANGHAI_TZ)
    if month == 12:
        end_local = datetime(year + 1, 1, 1, tzinfo=SHANGHAI_TZ)
    else:
        end_local = datetime(year, month + 1, 1, tzinfo=SHANGHAI_TZ)
    return year_month, start_local.astimezone(UTC), end_local.astimezone(UTC)


async def _resolve_ledger_id(db: AsyncSession, user_id: int, ledger_id: int | None) -> int:
    if ledger_id is None:
        default_id = await db.scalar(
            select(Ledger.id).where(Ledger.owner_id == user_id, Ledger.is_default.is_(True))
        )
        if default_id is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Default ledger not found",
            )
        return default_id

    owned = await db.scalar(
        select(Ledger.id).where(Ledger.id == ledger_id, Ledger.owner_id == user_id)
    )
    if owned is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Ledger not found")
    return owned


async def _validate_category(
    db: AsyncSession,
    user_id: int,
    tx_type: str,
    category_id: int | None,
    *,
    allow_archived: bool = False,
) -> None:
    if tx_type == "transfer":
        if category_id is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="category_id must be null for transfer",
            )
        return

    if category_id is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="category_id is required for expense and income",
        )

    filters = [
        Category.id == category_id,
        or_(Category.user_id.is_(None), Category.user_id == user_id),
    ]
    if not allow_archived:
        filters.append(Category.is_archived.is_(False))

    cat = await db.scalar(select(Category).where(*filters))
    if cat is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Category not found")
    if cat.type != tx_type:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Category type does not match transaction type",
        )


def _validate_transfer_accounts(
    tx_type: str,
    account_id: int,
    target_account_id: int | None,
) -> None:
    if tx_type == "transfer":
        if target_account_id is None or target_account_id == account_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Transfer requires a distinct target_account_id",
            )
    elif target_account_id is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="target_account_id must be null for expense and income",
        )


async def _lock_accounts(
    db: AsyncSession,
    user_id: int,
    account_ids: Iterable[int | None],
) -> dict[int, Account]:
    unique_ids = sorted({aid for aid in account_ids if aid is not None})
    if not unique_ids:
        return {}
    rows = (
        await db.scalars(
            select(Account)
            .where(Account.id.in_(unique_ids), Account.user_id == user_id)
            .order_by(Account.id.asc())
            .with_for_update()
        )
    ).all()
    accounts_map = {acc.id: acc for acc in rows}
    if len(accounts_map) != len(unique_ids):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found")
    return accounts_map


def _apply_delta(
    accounts_map: dict[int, Account],
    tx_type: str,
    amount_cents: int,
    account_id: int,
    target_account_id: int | None,
    *,
    reverse: bool = False,
) -> None:
    sign = -1 if reverse else 1
    if tx_type == "expense":
        accounts_map[account_id].balance_cents -= sign * amount_cents
    elif tx_type == "income":
        accounts_map[account_id].balance_cents += sign * amount_cents
    elif tx_type == "transfer":
        if target_account_id is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="target_account_id missing for transfer",
            )
        accounts_map[account_id].balance_cents -= sign * amount_cents
        accounts_map[target_account_id].balance_cents += sign * amount_cents


def _row_to_transaction_out(
    tx_obj: Transaction,
    cat_name: str | None,
    cat_icon: str | None,
    acc_name: str,
    target_acc_name: str | None,
) -> TransactionOut:
    return TransactionOut(
        id=tx_obj.id,
        client_tx_id=tx_obj.client_tx_id,
        ledger_id=tx_obj.ledger_id,
        user_id=tx_obj.user_id,
        account_id=tx_obj.account_id,
        target_account_id=tx_obj.target_account_id,
        category_id=tx_obj.category_id,
        type=tx_obj.type,
        amount_cents=tx_obj.amount_cents,
        occurred_at=tx_obj.occurred_at,
        note=tx_obj.note,
        is_deleted=tx_obj.is_deleted,
        created_at=tx_obj.created_at,
        updated_at=tx_obj.updated_at,
        category_name=cat_name,
        category_icon=cat_icon,
        account_name=acc_name,
        target_account_name=target_acc_name,
    )


async def _build_transaction_out(db: AsyncSession, tx: Transaction) -> TransactionOut:
    src_acc = aliased(Account)
    dst_acc = aliased(Account)
    row = (
        await db.execute(
            select(
                Transaction,
                Category.name.label("category_name"),
                Category.icon.label("category_icon"),
                src_acc.name.label("account_name"),
                dst_acc.name.label("target_account_name"),
            )
            .join(src_acc, Transaction.account_id == src_acc.id)
            .outerjoin(dst_acc, Transaction.target_account_id == dst_acc.id)
            .outerjoin(Category, Transaction.category_id == Category.id)
            .where(Transaction.id == tx.id)
        )
    ).one()
    return _row_to_transaction_out(*row)


async def _get_existing_by_client_tx_id(
    db: AsyncSession,
    client_tx_id: uuid.UUID,
) -> Transaction | None:
    return await db.scalar(select(Transaction).where(Transaction.client_tx_id == client_tx_id))


async def create_transaction(
    db: AsyncSession,
    user_id: int,
    payload: TransactionCreate,
    *,
    auto_commit: bool = True,
) -> tuple[TransactionOut, bool]:
    existing = await _get_existing_by_client_tx_id(db, payload.client_tx_id)
    if existing is not None:
        if existing.user_id != user_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="client_tx_id already exists",
            )
        return await _build_transaction_out(db, existing), False

    ledger_id = await _resolve_ledger_id(db, user_id, payload.ledger_id)
    _validate_transfer_accounts(payload.type, payload.account_id, payload.target_account_id)
    await _validate_category(db, user_id, payload.type, payload.category_id)

    accounts_map = await _lock_accounts(
        db, user_id, [payload.account_id, payload.target_account_id]
    )
    for acc in accounts_map.values():
        if acc.is_archived:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot record transaction on an archived account",
            )

    tx = Transaction(
        client_tx_id=payload.client_tx_id,
        ledger_id=ledger_id,
        user_id=user_id,
        account_id=payload.account_id,
        target_account_id=payload.target_account_id,
        category_id=payload.category_id,
        type=payload.type,
        amount_cents=payload.amount_cents,
        occurred_at=payload.occurred_at or datetime.now(UTC),
        note=payload.note.strip(),
    )

    try:
        if auto_commit:
            db.add(tx)
            _apply_delta(
                accounts_map,
                tx.type,
                tx.amount_cents,
                tx.account_id,
                tx.target_account_id,
            )
            await db.flush()
            alerts = (
                await _eval_alerts_if_expense(db, user_id, tx)
                if tx.type == "expense"
                else []
            )
            await db.commit()
        else:
            async with db.begin_nested():
                db.add(tx)
                _apply_delta(
                    accounts_map,
                    tx.type,
                    tx.amount_cents,
                    tx.account_id,
                    tx.target_account_id,
                )
                await db.flush()
            alerts = (
                await _eval_alerts_if_expense(db, user_id, tx)
                if tx.type == "expense"
                else []
            )
    except IntegrityError as exc:
        if auto_commit:
            await db.rollback()
        else:
            _apply_delta(
                accounts_map,
                tx.type,
                tx.amount_cents,
                tx.account_id,
                tx.target_account_id,
                reverse=True,
            )
        race_existing = await _get_existing_by_client_tx_id(db, payload.client_tx_id)
        if race_existing is not None:
            if race_existing.user_id != user_id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="client_tx_id already exists",
                ) from exc
            return await _build_transaction_out(db, race_existing), False
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid transaction data",
        ) from exc

    await db.refresh(tx)
    tx_out = await _build_transaction_out(db, tx)
    tx_out.budget_alerts = alerts
    return tx_out, True


async def _eval_alerts_if_expense(
    db: AsyncSession,
    user_id: int,
    tx: Transaction,
):
    from app.services.budget_service import evaluate_budget_alerts

    return await evaluate_budget_alerts(
        db, user_id, tx.ledger_id, tx.category_id, tx.occurred_at
    )


async def update_transaction(
    db: AsyncSession,
    user_id: int,
    tx_id: int,
    payload: TransactionUpdate,
) -> TransactionOut:
    tx = await db.scalar(
        select(Transaction)
        .where(
            Transaction.id == tx_id,
            Transaction.user_id == user_id,
            Transaction.is_deleted.is_(False),
        )
        .with_for_update()
    )
    if tx is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Transaction not found")

    fields_set = payload.model_fields_set
    new_ledger_id = (
        await _resolve_ledger_id(db, user_id, payload.ledger_id)
        if "ledger_id" in fields_set and payload.ledger_id is not None
        else tx.ledger_id
    )
    new_type = payload.type if "type" in fields_set and payload.type is not None else tx.type
    new_amount = (
        payload.amount_cents
        if "amount_cents" in fields_set and payload.amount_cents is not None
        else tx.amount_cents
    )
    new_account_id = (
        payload.account_id
        if "account_id" in fields_set and payload.account_id is not None
        else tx.account_id
    )
    new_target_id = (
        payload.target_account_id if "target_account_id" in fields_set else tx.target_account_id
    )
    new_category_id = payload.category_id if "category_id" in fields_set else tx.category_id
    new_occurred_at = (
        payload.occurred_at
        if "occurred_at" in fields_set and payload.occurred_at is not None
        else tx.occurred_at
    )
    new_note = (
        payload.note.strip()
        if "note" in fields_set and payload.note is not None
        else tx.note
    )

    _validate_transfer_accounts(new_type, new_account_id, new_target_id)
    await _validate_category(
        db,
        user_id,
        new_type,
        new_category_id,
        allow_archived=(new_category_id == tx.category_id),
    )

    accounts_map = await _lock_accounts(
        db,
        user_id,
        [tx.account_id, tx.target_account_id, new_account_id, new_target_id],
    )
    for new_acc_id in {aid for aid in (new_account_id, new_target_id) if aid is not None}:
        if (
            new_acc_id not in {tx.account_id, tx.target_account_id}
            and accounts_map[new_acc_id].is_archived
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot move transaction to an archived account",
            )

    _apply_delta(
        accounts_map,
        tx.type,
        tx.amount_cents,
        tx.account_id,
        tx.target_account_id,
        reverse=True,
    )

    tx.ledger_id = new_ledger_id
    tx.type = new_type
    tx.amount_cents = new_amount
    tx.account_id = new_account_id
    tx.target_account_id = new_target_id
    tx.category_id = new_category_id
    tx.occurred_at = new_occurred_at
    tx.note = new_note

    _apply_delta(
        accounts_map,
        tx.type,
        tx.amount_cents,
        tx.account_id,
        tx.target_account_id,
    )

    await db.flush()
    alerts = (
        await _eval_alerts_if_expense(db, user_id, tx)
        if tx.type == "expense"
        else []
    )
    await db.commit()
    await db.refresh(tx)
    tx_out = await _build_transaction_out(db, tx)
    tx_out.budget_alerts = alerts
    return tx_out


async def get_transaction(
    db: AsyncSession,
    user_id: int,
    tx_id: int,
) -> TransactionOut:
    tx = await db.scalar(
        select(Transaction).where(
            Transaction.id == tx_id,
            Transaction.user_id == user_id,
            Transaction.is_deleted.is_(False),
        )
    )
    if tx is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Transaction not found")
    return await _build_transaction_out(db, tx)


async def delete_transaction(db: AsyncSession, user_id: int, tx_id: int) -> None:
    tx = await db.scalar(
        select(Transaction)
        .where(
            Transaction.id == tx_id,
            Transaction.user_id == user_id,
            Transaction.is_deleted.is_(False),
        )
        .with_for_update()
    )
    if tx is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Transaction not found")

    accounts_map = await _lock_accounts(db, user_id, [tx.account_id, tx.target_account_id])
    _apply_delta(
        accounts_map,
        tx.type,
        tx.amount_cents,
        tx.account_id,
        tx.target_account_id,
        reverse=True,
    )
    tx.is_deleted = True
    await db.commit()


async def list_transactions(
    db: AsyncSession,
    user_id: int,
    *,
    year_month: str | None = None,
    ledger_id: int | None = None,
    tx_type: str | None = None,
    account_id: int | None = None,
    category_id: int | None = None,
    keyword: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> TransactionListResponse:
    resolved_ym, start_utc, end_utc = resolve_month_range(year_month)
    resolved_ledger_id = await _resolve_ledger_id(db, user_id, ledger_id)

    conditions = [
        Transaction.user_id == user_id,
        Transaction.ledger_id == resolved_ledger_id,
        Transaction.is_deleted.is_(False),
        Transaction.occurred_at >= start_utc,
        Transaction.occurred_at < end_utc,
    ]
    if tx_type is not None:
        conditions.append(Transaction.type == tx_type)
    if account_id is not None:
        conditions.append(
            or_(Transaction.account_id == account_id, Transaction.target_account_id == account_id)
        )
    if category_id is not None:
        conditions.append(Transaction.category_id == category_id)
    if keyword:
        cleaned_kw = keyword.strip()
        if cleaned_kw:
            escaped_kw = (
                cleaned_kw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            )
            conditions.append(Transaction.note.ilike(f"%{escaped_kw}%", escape="\\"))

    agg_row = (
        await db.execute(
            select(
                func.count().label("total_count"),
                func.coalesce(
                    func.sum(
                        case(
                            (Transaction.type == "expense", Transaction.amount_cents),
                            else_=0,
                        )
                    ),
                    0,
                ).label("total_expense"),
                func.coalesce(
                    func.sum(
                        case(
                            (Transaction.type == "income", Transaction.amount_cents),
                            else_=0,
                        )
                    ),
                    0,
                ).label("total_income"),
            ).where(*conditions)
        )
    ).one()

    total_count = int(agg_row.total_count)
    total_expense = int(agg_row.total_expense)
    total_income = int(agg_row.total_income)

    src_acc = aliased(Account)
    dst_acc = aliased(Account)
    rows = (
        await db.execute(
            select(
                Transaction,
                Category.name.label("category_name"),
                Category.icon.label("category_icon"),
                src_acc.name.label("account_name"),
                dst_acc.name.label("target_account_name"),
            )
            .join(src_acc, Transaction.account_id == src_acc.id)
            .outerjoin(dst_acc, Transaction.target_account_id == dst_acc.id)
            .outerjoin(Category, Transaction.category_id == Category.id)
            .where(*conditions)
            .order_by(Transaction.occurred_at.desc(), Transaction.id.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()

    items = [_row_to_transaction_out(*row) for row in rows]

    return TransactionListResponse(
        year_month=resolved_ym,
        summary=TransactionSummary(
            total_expense_cents=total_expense,
            total_income_cents=total_income,
            net_cents=total_income - total_expense,
        ),
        total_count=total_count,
        items=items,
    )


async def list_reimbursement_suggestions(
    db: AsyncSession,
    user_id: int,
    *,
    year_month: str | None = None,
    days_window: int = 7,
    limit: int = 10,
) -> ReimbursementSuggestionListResponse:
    """Detect ±days_window equal-amount expense/income pairs likely from reimbursements or AA."""
    resolved_ledger_id = await _resolve_ledger_id(db, user_id, None)
    if year_month is not None:
        _, month_start, month_end = resolve_month_range(year_month)
        query_start = month_start - timedelta(days=days_window)
        query_end = month_end + timedelta(days=days_window)
    else:
        month_start = None
        month_end = None
        query_end = datetime.now(UTC) + timedelta(days=1)
        query_start = query_end - timedelta(days=31)

    src_acc = aliased(Account)
    dst_acc = aliased(Account)
    rows = (
        await db.execute(
            select(
                Transaction,
                Category.name.label("category_name"),
                Category.icon.label("category_icon"),
                src_acc.name.label("account_name"),
                dst_acc.name.label("target_account_name"),
            )
            .join(src_acc, Transaction.account_id == src_acc.id)
            .outerjoin(dst_acc, Transaction.target_account_id == dst_acc.id)
            .outerjoin(Category, Transaction.category_id == Category.id)
            .where(
                Transaction.user_id == user_id,
                Transaction.ledger_id == resolved_ledger_id,
                Transaction.is_deleted.is_(False),
                Transaction.type.in_(("expense", "income")),
                Transaction.occurred_at >= query_start,
                Transaction.occurred_at < query_end,
            )
            .order_by(Transaction.occurred_at.desc(), Transaction.id.desc())
        )
    ).all()

    tx_outs = [_row_to_transaction_out(*row) for row in rows]
    expenses = [t for t in tx_outs if t.type == "expense"]
    incomes = [t for t in tx_outs if t.type == "income" and t.category_name != "工资"]

    max_delta_seconds = days_window * 86400
    candidate_pairs: list[tuple[float, TransactionOut, TransactionOut]] = []
    for exp in expenses:
        for inc in incomes:
            if exp.amount_cents != inc.amount_cents:
                continue
            delta_sec = abs((inc.occurred_at - exp.occurred_at).total_seconds())
            if delta_sec > max_delta_seconds:
                continue
            if month_start is not None and month_end is not None:
                in_target = (month_start <= exp.occurred_at < month_end) or (
                    month_start <= inc.occurred_at < month_end
                )
                if not in_target:
                    continue
            candidate_pairs.append((delta_sec, exp, inc))

    candidate_pairs.sort(key=lambda p: (p[0], -p[1].occurred_at.timestamp()))
    used_exp_ids: set[int] = set()
    used_inc_ids: set[int] = set()
    suggestions: list[ReimbursementSuggestion] = []

    for delta_sec, exp, inc in candidate_pairs:
        if exp.id in used_exp_ids or inc.id in used_inc_ids:
            continue
        used_exp_ids.add(exp.id)
        used_inc_ids.add(inc.id)
        days_apart = int(delta_sec // 86400)
        suggestions.append(
            ReimbursementSuggestion(
                expense_tx=exp,
                income_tx=inc,
                offset_amount_cents=exp.amount_cents,
                match_reason=(
                    f"{days_apart}天内等额收支（¥{exp.amount_cents / 100:.2f}）"
                    if days_apart > 0
                    else f"同日等额收支（¥{exp.amount_cents / 100:.2f}）"
                ),
                days_apart=days_apart,
            )
        )
        if len(suggestions) >= limit:
            break

    return ReimbursementSuggestionListResponse(items=suggestions)


async def offset_reimbursement(
    db: AsyncSession,
    user_id: int,
    payload: OffsetReimbursementRequest,
    *,
    auto_commit: bool = True,
) -> OffsetReimbursementResponse:
    """Offset a reimbursed/AA expense against its corresponding income transaction."""
    tx_rows = (
        await db.scalars(
            select(Transaction)
            .where(
                Transaction.user_id == user_id,
                Transaction.id.in_([payload.expense_tx_id, payload.income_tx_id]),
                Transaction.is_deleted.is_(False),
            )
            .order_by(Transaction.id.asc())
            .with_for_update()
        )
    ).all()
    tx_map = {t.id: t for t in tx_rows}
    exp = tx_map.get(payload.expense_tx_id)
    inc = tx_map.get(payload.income_tx_id)
    if exp is None or exp.type != "expense":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="未找到对应的有效支出记录",
        )
    if inc is None or inc.type != "income":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="未找到对应的有效收入记录",
        )

    max_offset = min(exp.amount_cents, inc.amount_cents)
    offset_cents = payload.amount_cents if payload.amount_cents is not None else max_offset
    if offset_cents <= 0 or offset_cents > max_offset:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"抵消金额必须大于 0 且不超过 ¥{max_offset / 100:.2f}",
        )

    accounts_map = await _lock_accounts(db, user_id, [exp.account_id, inc.account_id])
    _apply_delta(accounts_map, "expense", offset_cents, exp.account_id, None, reverse=True)
    _apply_delta(accounts_map, "income", offset_cents, inc.account_id, None, reverse=True)

    offset_yuan = f"¥{offset_cents / 100:.2f}"
    if offset_cents == exp.amount_cents:
        exp.is_deleted = True
        exp_action: str = "deleted"
        rem_exp = 0
    else:
        exp.amount_cents -= offset_cents
        suffix = f"（已抵消报销 {offset_yuan}）"
        exp.note = f"{exp.note}{suffix}"[:255] if exp.note else suffix.strip("（）")
        exp_action = "reduced"
        rem_exp = exp.amount_cents

    if offset_cents == inc.amount_cents:
        inc.is_deleted = True
        inc_action: str = "deleted"
        rem_inc = 0
    else:
        inc.amount_cents -= offset_cents
        suffix = f"（已核销报销 {offset_yuan}）"
        inc.note = f"{inc.note}{suffix}"[:255] if inc.note else suffix.strip("（）")
        inc_action = "reduced"
        rem_inc = inc.amount_cents

    if auto_commit:
        await db.commit()

    log_event(
        "reimbursement",
        "offset",
        user_id=user_id,
        expense_tx_id=exp.id,
        income_tx_id=inc.id,
        offset_amount_cents=offset_cents,
        expense_action=exp_action,
        income_action=inc_action,
    )
    return OffsetReimbursementResponse(
        offset_amount_cents=offset_cents,
        expense_action=exp_action,  # type: ignore[arg-type]
        income_action=inc_action,  # type: ignore[arg-type]
        remaining_expense_cents=rem_exp,
        remaining_income_cents=rem_inc,
    )
