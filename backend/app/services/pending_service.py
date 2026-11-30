import hashlib
import uuid
from datetime import timedelta

from fastapi import HTTPException, status
from pydantic import ValidationError
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.account import Account
from app.models.category import Category
from app.models.pending_transaction import PendingTransaction
from app.models.transaction import Transaction
from app.schemas.pending import (
    PendingConfirmRequest,
    PendingIngestRequest,
    PendingListResponse,
    PendingTransactionOut,
)
from app.schemas.transaction import TransactionCreate, TransactionOut
from app.services import transaction_service
from app.services.email_parser import parse_candidate


def _build_fingerprint(
    user_id: int,
    tx_type: str,
    amount_cents: int,
    occurred_at_iso: str,
) -> str:
    raw = f"{user_id}:{tx_type}:{amount_cents}:{occurred_at_iso[:16]}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def _to_pending_out(db: AsyncSession, pending: PendingTransaction) -> PendingTransactionOut:
    acc_name: str | None = None
    if pending.matched_account_id is not None:
        acc_name = await db.scalar(
            select(Account.name).where(Account.id == pending.matched_account_id)
        )
    cat_name: str | None = None
    cat_icon: str | None = None
    if pending.suggested_category_id is not None:
        cat_row = (
            await db.execute(
                select(Category.name, Category.icon).where(
                    Category.id == pending.suggested_category_id
                )
            )
        ).first()
        if cat_row:
            cat_name, cat_icon = cat_row
    return PendingTransactionOut(
        id=pending.id,
        user_id=pending.user_id,
        ledger_id=pending.ledger_id,
        source=pending.source,
        external_id=pending.external_id,
        fingerprint=pending.fingerprint,
        status=pending.status,
        type=pending.type,
        amount_cents=pending.amount_cents,
        occurred_at=pending.occurred_at,
        card_last4=pending.card_last4,
        matched_account_id=pending.matched_account_id,
        matched_account_name=acc_name,
        suggested_category_id=pending.suggested_category_id,
        suggested_category_name=cat_name,
        suggested_category_icon=cat_icon,
        merchant=pending.merchant,
        raw_subject=pending.raw_subject,
        raw_excerpt=pending.raw_excerpt,
        confirmed_tx_id=pending.confirmed_tx_id,
        merged_into_id=pending.merged_into_id,
        created_at=pending.created_at,
        updated_at=pending.updated_at,
    )


async def ingest_candidate(
    db: AsyncSession,
    user_id: int,
    payload: PendingIngestRequest,
) -> tuple[PendingTransactionOut, str]:
    """Parse and ingest a candidate transaction. Returns (item, action: created|merged|skipped)."""
    if payload.external_id:
        existing_ext = await db.scalar(
            select(PendingTransaction).where(
                PendingTransaction.user_id == user_id,
                PendingTransaction.source == payload.source,
                PendingTransaction.external_id == payload.external_id,
            )
        )
        if existing_ext is not None:
            return await _to_pending_out(db, existing_ext), "skipped"

    parsed = await parse_candidate(payload.raw_subject, payload.raw_text, payload.occurred_at)
    if parsed is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Could not parse transaction amount from content",
        )

    ledger_id = await transaction_service._resolve_ledger_id(db, user_id, None)

    matched_account_id: int | None = None
    if parsed.card_last4:
        matched_account_id = await db.scalar(
            select(Account.id)
            .where(
                Account.user_id == user_id,
                Account.card_last4 == parsed.card_last4,
                Account.is_archived.is_(False),
            )
            .limit(1)
        )

    suggested_category_id = await db.scalar(
        select(Category.id)
        .where(
            or_(Category.user_id.is_(None), Category.user_id == user_id),
            Category.type == parsed.type,
            Category.name == parsed.suggested_category_name,
            Category.is_archived.is_(False),
        )
        .limit(1)
    )

    window_start = parsed.occurred_at - timedelta(minutes=5)
    window_end = parsed.occurred_at + timedelta(minutes=5)
    fingerprint = _build_fingerprint(
        user_id, parsed.type, parsed.amount_cents, parsed.occurred_at.isoformat()
    )

    # 1. Check if already recorded as a confirmed/manual Transaction in ±5 min
    existing_tx_id = await db.scalar(
        select(Transaction.id)
        .where(
            Transaction.user_id == user_id,
            Transaction.is_deleted.is_(False),
            Transaction.type == parsed.type,
            Transaction.amount_cents == parsed.amount_cents,
            Transaction.occurred_at >= window_start,
            Transaction.occurred_at <= window_end,
        )
        .limit(1)
    )
    if existing_tx_id is not None:
        merged_row = PendingTransaction(
            user_id=user_id,
            ledger_id=ledger_id,
            source=payload.source,
            external_id=payload.external_id,
            fingerprint=fingerprint,
            status="merged",
            type=parsed.type,
            amount_cents=parsed.amount_cents,
            occurred_at=parsed.occurred_at,
            card_last4=parsed.card_last4,
            matched_account_id=matched_account_id,
            suggested_category_id=suggested_category_id,
            merchant=parsed.merchant,
            raw_subject=payload.raw_subject[:255],
            raw_excerpt=payload.raw_text[:500],
            confirmed_tx_id=existing_tx_id,
        )
        db.add(merged_row)
        await db.commit()
        await db.refresh(merged_row)
        return await _to_pending_out(db, merged_row), "merged"

    # 2. Check if an active pending_transaction exists in ±5 min
    existing_pending = await db.scalar(
        select(PendingTransaction)
        .where(
            PendingTransaction.user_id == user_id,
            PendingTransaction.status == "pending",
            PendingTransaction.type == parsed.type,
            PendingTransaction.amount_cents == parsed.amount_cents,
            PendingTransaction.occurred_at >= window_start,
            PendingTransaction.occurred_at <= window_end,
        )
        .order_by(PendingTransaction.id.asc())
        .limit(1)
    )
    if existing_pending is not None:
        if not existing_pending.card_last4 and parsed.card_last4:
            existing_pending.card_last4 = parsed.card_last4
        if existing_pending.matched_account_id is None and matched_account_id is not None:
            existing_pending.matched_account_id = matched_account_id
        if not existing_pending.merchant and parsed.merchant:
            existing_pending.merchant = parsed.merchant

        merged_row = PendingTransaction(
            user_id=user_id,
            ledger_id=ledger_id,
            source=payload.source,
            external_id=payload.external_id,
            fingerprint=fingerprint,
            status="merged",
            type=parsed.type,
            amount_cents=parsed.amount_cents,
            occurred_at=parsed.occurred_at,
            card_last4=parsed.card_last4,
            matched_account_id=matched_account_id,
            suggested_category_id=suggested_category_id,
            merchant=parsed.merchant,
            raw_subject=payload.raw_subject[:255],
            raw_excerpt=payload.raw_text[:500],
            merged_into_id=existing_pending.id,
        )
        db.add(merged_row)
        await db.commit()
        await db.refresh(existing_pending)
        return await _to_pending_out(db, existing_pending), "merged"

    # 3. Create new pending transaction
    pending = PendingTransaction(
        user_id=user_id,
        ledger_id=ledger_id,
        source=payload.source,
        external_id=payload.external_id,
        fingerprint=fingerprint,
        status="pending",
        type=parsed.type,
        amount_cents=parsed.amount_cents,
        occurred_at=parsed.occurred_at,
        card_last4=parsed.card_last4,
        matched_account_id=matched_account_id,
        suggested_category_id=suggested_category_id,
        merchant=parsed.merchant,
        raw_subject=payload.raw_subject[:255],
        raw_excerpt=payload.raw_text[:500],
    )
    db.add(pending)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if payload.external_id:
            raced = await db.scalar(
                select(PendingTransaction).where(
                    PendingTransaction.user_id == user_id,
                    PendingTransaction.source == payload.source,
                    PendingTransaction.external_id == payload.external_id,
                )
            )
            if raced is not None:
                return await _to_pending_out(db, raced), "skipped"
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid pending transaction data",
        ) from exc
    await db.refresh(pending)
    return await _to_pending_out(db, pending), "created"


async def list_pending(
    db: AsyncSession,
    user_id: int,
    *,
    status_filter: str = "pending",
    limit: int = 50,
) -> PendingListResponse:
    pending_count = (
        await db.scalar(
            select(func.count())
            .select_from(PendingTransaction)
            .where(
                PendingTransaction.user_id == user_id,
                PendingTransaction.status == "pending",
            )
        )
        or 0
    )

    stmt = (
        select(
            PendingTransaction,
            Account.name.label("matched_account_name"),
            Category.name.label("suggested_category_name"),
            Category.icon.label("suggested_category_icon"),
        )
        .outerjoin(Account, PendingTransaction.matched_account_id == Account.id)
        .outerjoin(Category, PendingTransaction.suggested_category_id == Category.id)
        .where(PendingTransaction.user_id == user_id)
    )
    if status_filter != "all":
        stmt = stmt.where(PendingTransaction.status == status_filter)
    stmt = stmt.order_by(PendingTransaction.occurred_at.desc(), PendingTransaction.id.desc()).limit(
        limit
    )

    rows = (await db.execute(stmt)).all()
    items = [
        PendingTransactionOut(
            id=p.id,
            user_id=p.user_id,
            ledger_id=p.ledger_id,
            source=p.source,
            external_id=p.external_id,
            fingerprint=p.fingerprint,
            status=p.status,
            type=p.type,
            amount_cents=p.amount_cents,
            occurred_at=p.occurred_at,
            card_last4=p.card_last4,
            matched_account_id=p.matched_account_id,
            matched_account_name=acc_name,
            suggested_category_id=p.suggested_category_id,
            suggested_category_name=cat_name,
            suggested_category_icon=cat_icon,
            merchant=p.merchant,
            raw_subject=p.raw_subject,
            raw_excerpt=p.raw_excerpt,
            confirmed_tx_id=p.confirmed_tx_id,
            merged_into_id=p.merged_into_id,
            created_at=p.created_at,
            updated_at=p.updated_at,
        )
        for p, acc_name, cat_name, cat_icon in rows
    ]
    return PendingListResponse(pending_count=int(pending_count), items=items)


async def confirm_pending(
    db: AsyncSession,
    user_id: int,
    pending_id: int,
    payload: PendingConfirmRequest,
) -> TransactionOut:
    pending = await db.scalar(
        select(PendingTransaction)
        .where(
            PendingTransaction.id == pending_id,
            PendingTransaction.user_id == user_id,
        )
        .with_for_update()
    )
    if pending is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pending item not found")
    if pending.status != "pending":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Pending item already {pending.status}",
        )

    tx_type = payload.type or pending.type
    category_id = (
        payload.category_id
        if payload.category_id is not None
        else pending.suggested_category_id
    )
    try:
        tx_payload = TransactionCreate(
            client_tx_id=uuid.uuid5(uuid.NAMESPACE_URL, f"flowpick:pending:{pending.id}"),
            ledger_id=pending.ledger_id,
            type=tx_type,
            amount_cents=payload.amount_cents or pending.amount_cents,
            account_id=payload.account_id,
            target_account_id=payload.target_account_id,
            category_id=None if tx_type == "transfer" else category_id,
            occurred_at=payload.occurred_at or pending.occurred_at,
            note=(payload.note if payload.note is not None else pending.merchant).strip(),
        )
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=[{"msg": err.get("msg", "Invalid transaction data")} for err in exc.errors()],
        ) from exc

    tx_out, _ = await transaction_service.create_transaction(
        db, user_id, tx_payload, auto_commit=False
    )
    pending.status = "confirmed"
    pending.confirmed_tx_id = tx_out.id
    await db.commit()
    return tx_out


async def ignore_pending(db: AsyncSession, user_id: int, pending_id: int) -> None:
    pending = await db.scalar(
        select(PendingTransaction)
        .where(
            PendingTransaction.id == pending_id,
            PendingTransaction.user_id == user_id,
        )
        .with_for_update()
    )
    if pending is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pending item not found")
    if pending.status != "pending":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Pending item already {pending.status}",
        )
    pending.status = "ignored"
    await db.commit()
