import hashlib
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from pydantic import ValidationError
from sqlalchemy import exists, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.constants import SHANGHAI_TZ
from app.core.logging_config import log_event
from app.models.account import Account
from app.models.category import Category
from app.models.invest import InvestFund, InvestLot
from app.models.merchant_rule import MerchantCategoryRule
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
from app.services.category_classifier import (
    VALID_ICON_KEYS,
    ClassificationResult,
    classify_transaction,
    infer_icon_key_for_category,
)
from app.services.email_parser import (
    detect_treasury_transfer,
    extract_internal_transfer_signal,
    is_generic_merchant,
    normalize_merchant,
    parse_candidate,
)

RECEIPT_EXT_MIN_CONFIDENCE = 6000


def auto_confirm_min_confidence(external_id: str | None) -> int:
    """Receipt pages (a11y/vlm) carry an explicit merchant, so a looser bar is safe."""
    if external_id and external_id.startswith(("a11y:", "vlm:")):
        return min(settings.AUTO_CONFIRM_MIN_CONFIDENCE, RECEIPT_EXT_MIN_CONFIDENCE)
    return settings.AUTO_CONFIRM_MIN_CONFIDENCE


_BANK_EXT_PREFIXES = (
    "cmb.pb",
    "com.icbc",
    "com.chinamworld",
    "com.android.bankabc",
    "com.pingan",
    "com.bankcomm",
    "com.ecitic",
    "com.cebbank",
    "com.spdb",
    "com.cib",
    "com.cgbchina",
)


def _infer_account_type_from_source(
    source: str,
    external_id: str | None,
    combined_text: str,
) -> str | None:
    ext = (external_id or "").lower()
    if "com.eg.android.alipaygphone" in ext or ext.startswith("a11y:alipay:"):
        return "alipay"
    if "com.tencent.mm" in ext or ext.startswith("a11y:wechat:"):
        return "wechat"
    if (
        source == "email_imap"
        or ext.startswith("sms:")
        or ext.startswith("a11y:ccb:")
        or any(pkg in ext for pkg in _BANK_EXT_PREFIXES)
    ):
        return "bank"
    if "微信" in combined_text:
        return "wechat"
    if "支付宝" in combined_text:
        return "alipay"
    if any(k in combined_text for k in ("银行", "卡", "银联")):
        return "bank"
    return None


async def _resolve_default_account_id(
    db: AsyncSession,
    user_id: int,
    source: str,
    external_id: str | None,
    combined_text: str,
) -> int | None:
    """Resolve account by bank-name hint, source type, or user's primary account (sort_order)."""
    bank_hints: tuple[tuple[tuple[str, ...], str], ...] = (
        (("工商银行", "工行"), "%工行%"),
        (("建设银行", "建行"), "%建行%"),
        (("招商银行", "招行"), "%招行%"),
    )
    for kws, name_like in bank_hints:
        if any(kw in combined_text for kw in kws):
            acc_id = await db.scalar(
                select(Account.id)
                .where(
                    Account.user_id == user_id,
                    Account.name.ilike(name_like),
                    Account.is_archived.is_(False),
                )
                .order_by(Account.sort_order.asc(), Account.id.asc())
                .limit(1)
            )
            if acc_id is not None:
                return acc_id

    inferred_type = _infer_account_type_from_source(source, external_id, combined_text)
    if inferred_type is not None:
        acc_id = await db.scalar(
            select(Account.id)
            .where(
                Account.user_id == user_id,
                Account.type == inferred_type,
                Account.is_archived.is_(False),
            )
            .order_by(Account.sort_order.asc(), Account.id.asc())
            .limit(1)
        )
        if acc_id is not None:
            return acc_id

    return await db.scalar(
        select(Account.id)
        .where(Account.user_id == user_id, Account.is_archived.is_(False))
        .order_by(Account.sort_order.asc(), Account.id.asc())
        .limit(1)
    )


async def _autocreate_category_if_needed(
    db: AsyncSession,
    user_id: int,
    tx_type: str,
    cls_res: ClassificationResult,
) -> ClassificationResult:
    """Materialize an AI-proposed custom category directly without manual gating."""
    if (
        cls_res.is_advertisement
        or tx_type not in {"expense", "income"}
        or not cls_res.suggested_new_category_name
    ):
        return cls_res

    new_name = cls_res.suggested_new_category_name.strip()[:32]
    if not new_name:
        return cls_res

    cat = await db.scalar(
        select(Category).where(
            or_(Category.user_id.is_(None), Category.user_id == user_id),
            Category.type == tx_type,
            Category.name == new_name,
            Category.is_archived.is_(False),
        )
    )
    if cat is None:
        icon_key = infer_icon_key_for_category(new_name, cls_res.suggested_new_category_icon)
        cat = Category(
            user_id=user_id,
            type=tx_type,
            name=new_name,
            icon=icon_key,
            sort_order=99,
        )
        db.add(cat)
        await db.flush()

    return ClassificationResult(
        category_id=cat.id,
        source=cls_res.source,
        confidence=cls_res.confidence,
        reason=cls_res.reason,
        suggested_new_category_name=None,
        suggested_new_category_icon=None,
    )


def _build_fingerprint(
    user_id: int,
    tx_type: str,
    amount_cents: int,
    occurred_at_iso: str,
) -> str:
    raw = f"{user_id}:{tx_type}:{amount_cents}:{occurred_at_iso[:16]}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _row_to_pending_out(
    p: PendingTransaction,
    acc_name: str | None,
    cat_name: str | None,
    cat_icon: str | None,
) -> PendingTransactionOut:
    return PendingTransactionOut(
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
        classification_source=p.classification_source,
        classification_confidence=p.classification_confidence,
        classification_reason=p.classification_reason,
        suggested_new_category_name=p.suggested_new_category_name,
        suggested_new_category_icon=p.suggested_new_category_icon,
        created_at=p.created_at,
        updated_at=p.updated_at,
    )


async def _to_pending_out(db: AsyncSession, pending: PendingTransaction) -> PendingTransactionOut:
    row = (
        await db.execute(
            select(
                PendingTransaction,
                Account.name.label("matched_account_name"),
                Category.name.label("suggested_category_name"),
                Category.icon.label("suggested_category_icon"),
            )
            .outerjoin(Account, PendingTransaction.matched_account_id == Account.id)
            .outerjoin(Category, PendingTransaction.suggested_category_id == Category.id)
            .where(PendingTransaction.id == pending.id)
        )
    ).one()
    return _row_to_pending_out(*row)


async def _commit_or_return_existing(
    db: AsyncSession,
    user_id: int,
    source: str,
    external_id: str | None,
) -> PendingTransaction | None:
    try:
        await db.commit()
        return None
    except IntegrityError as exc:
        await db.rollback()
        if external_id:
            raced = await db.scalar(
                select(PendingTransaction).where(
                    PendingTransaction.user_id == user_id,
                    PendingTransaction.source == source,
                    PendingTransaction.external_id == external_id,
                )
            )
            if raced is not None:
                return raced
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid pending transaction data",
        ) from exc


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
            log_event(
                "pending",
                "ingest",
                outcome="skipped",
                source=payload.source,
                external_id=payload.external_id,
            )
            return await _to_pending_out(db, existing_ext), "skipped"

    ledger_id = await transaction_service._resolve_ledger_id(db, user_id, None)
    last4_rows = (
        await db.scalars(
            select(Account.card_last4).where(
                Account.user_id == user_id,
                Account.is_archived.is_(False),
                Account.card_last4.is_not(None),
            )
        )
    ).all()
    owned_card_last4s = {str(x) for x in last4_rows if x}

    prefer_llm = bool(
        payload.external_id
        and (
            payload.external_id.startswith("a11y:wechat:")
            or payload.external_id.startswith("a11y:alipay:")
        )
    )
    parsed = await parse_candidate(
        payload.raw_subject,
        payload.raw_text,
        payload.occurred_at,
        prefer_llm=prefer_llm,
        owned_card_last4s=owned_card_last4s,
    )
    if parsed is None:
        signal = extract_internal_transfer_signal(
            payload.raw_subject,
            payload.raw_text,
            payload.occurred_at,
            owned_card_last4s=owned_card_last4s,
        )
        if signal is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Could not parse transaction amount from content",
            )
        win_start = signal.occurred_at - timedelta(minutes=5)
        win_end = signal.occurred_at + timedelta(minutes=5)
        anchor_fp = _build_fingerprint(
            user_id, "transfer", signal.amount_cents, signal.occurred_at.isoformat()
        )
        anchor = PendingTransaction(
            user_id=user_id,
            ledger_id=ledger_id,
            source=payload.source,
            external_id=payload.external_id,
            fingerprint=anchor_fp,
            status="ignored",
            type="transfer",
            amount_cents=signal.amount_cents,
            occurred_at=signal.occurred_at,
            card_last4=signal.card_last4,
            matched_account_id=None,
            suggested_category_id=None,
            merchant=signal.merchant or "内部互转",
            raw_subject=payload.raw_subject[:255],
            raw_excerpt=payload.raw_text[:500],
            classification_source="rule",
            classification_confidence=10000,
            classification_reason="self_transfer_anchor",
        )
        db.add(anchor)
        raced = await _commit_or_return_existing(db, user_id, payload.source, payload.external_id)
        if raced is not None:
            return await _to_pending_out(db, raced), "skipped"
        await db.refresh(anchor)

        stale_pendings = (
            await db.scalars(
                select(PendingTransaction).where(
                    PendingTransaction.user_id == user_id,
                    PendingTransaction.status == "pending",
                    PendingTransaction.amount_cents == signal.amount_cents,
                    PendingTransaction.occurred_at >= win_start,
                    PendingTransaction.occurred_at <= win_end,
                )
            )
        ).all()
        for sp in stale_pendings:
            sp.status = "ignored"
            sp.merged_into_id = anchor.id
            sp.classification_reason = "已匹配为本人内部互转/理财划转，自动忽略"

        treasury_info = detect_treasury_transfer(payload.raw_subject, payload.raw_text)
        if treasury_info is not None:
            product_name, direction = treasury_info
            treasury_acc_id = await db.scalar(
                select(Account.id)
                .where(
                    Account.user_id == user_id,
                    Account.name == product_name,
                    Account.is_archived.is_(False),
                )
                .order_by(Account.sort_order.asc(), Account.id.asc())
                .limit(1)
            )
            bank_acc_id: int | None = None
            if signal.card_last4 and treasury_acc_id is not None:
                bank_acc_id = await db.scalar(
                    select(Account.id)
                    .where(
                        Account.user_id == user_id,
                        Account.card_last4 == signal.card_last4,
                        Account.is_archived.is_(False),
                        Account.id != treasury_acc_id,
                    )
                    .limit(1)
                )
            if bank_acc_id is None and treasury_acc_id is not None:
                bank_acc_id = await db.scalar(
                    select(Account.id)
                    .where(
                        Account.user_id == user_id,
                        Account.type == "bank",
                        Account.is_archived.is_(False),
                        Account.id != treasury_acc_id,
                    )
                    .order_by(Account.sort_order.asc(), Account.id.asc())
                    .limit(1)
                )
            if treasury_acc_id is not None and bank_acc_id is not None:
                src_id, dst_id = (
                    (bank_acc_id, treasury_acc_id)
                    if direction == "in"
                    else (treasury_acc_id, bank_acc_id)
                )
                tx_filters = [
                    Transaction.user_id == user_id,
                    Transaction.is_deleted.is_(False),
                    Transaction.type == "transfer",
                    Transaction.amount_cents == signal.amount_cents,
                    Transaction.account_id == src_id,
                    Transaction.target_account_id == dst_id,
                    Transaction.occurred_at >= win_start,
                    Transaction.occurred_at <= win_end,
                ]
                if payload.source == "email_imap":
                    tx_filters.append(
                        ~exists(
                            select(1).where(
                                PendingTransaction.confirmed_tx_id == Transaction.id,
                                PendingTransaction.source == "email_imap",
                            )
                        )
                    )
                existing_tx = await db.scalar(select(Transaction).where(*tx_filters).limit(1))
                if existing_tx is None:
                    tx_out, _ = await transaction_service.create_transaction(
                        db,
                        user_id,
                        TransactionCreate(
                            client_tx_id=uuid.uuid4(),
                            ledger_id=ledger_id,
                            type="transfer",
                            amount_cents=signal.amount_cents,
                            account_id=src_id,
                            target_account_id=dst_id,
                            category_id=None,
                            occurred_at=signal.occurred_at,
                            note=(
                                f"自动划转：{product_name}"
                                f"{'转入' if direction == 'in' else '转出'}"
                            ),
                        ),
                        auto_commit=False,
                    )
                    anchor.confirmed_tx_id = tx_out.id
                else:
                    anchor.confirmed_tx_id = existing_tx.id
                anchor.matched_account_id = src_id

        if stale_pendings or anchor.confirmed_tx_id is not None:
            await db.commit()
        log_event(
            "pending",
            "ingest",
            outcome="self_transfer_anchor",
            source=payload.source,
            external_id=payload.external_id,
            amount_cents=signal.amount_cents,
            offset_count=len(stale_pendings),
        )
        return await _to_pending_out(db, anchor), "skipped"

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

    window_start = parsed.occurred_at - timedelta(minutes=5)
    window_end = parsed.occurred_at + timedelta(minutes=5)
    fingerprint = _build_fingerprint(
        user_id, parsed.type, parsed.amount_cents, parsed.occurred_at.isoformat()
    )

    # 0a. Match against a silent self-transfer anchor in ±5 min
    anchor_filters = [
        PendingTransaction.user_id == user_id,
        PendingTransaction.status == "ignored",
        PendingTransaction.classification_reason == "self_transfer_anchor",
        PendingTransaction.amount_cents == parsed.amount_cents,
        PendingTransaction.occurred_at >= window_start,
        PendingTransaction.occurred_at <= window_end,
    ]
    if payload.source == "email_imap":
        if parsed.card_last4:
            anchor_filters.append(
                or_(
                    PendingTransaction.source != "email_imap",
                    PendingTransaction.card_last4 != parsed.card_last4,
                )
            )
        else:
            anchor_filters.append(PendingTransaction.source != "email_imap")
    anchor_hit = await db.scalar(
        select(PendingTransaction)
        .where(*anchor_filters)
        .order_by(PendingTransaction.id.asc())
        .limit(1)
    )
    if anchor_hit is not None:
        ignored_row = PendingTransaction(
            user_id=user_id,
            ledger_id=ledger_id,
            source=payload.source,
            external_id=payload.external_id,
            fingerprint=fingerprint,
            status="ignored",
            type=parsed.type,
            amount_cents=parsed.amount_cents,
            occurred_at=parsed.occurred_at,
            card_last4=parsed.card_last4,
            matched_account_id=matched_account_id,
            suggested_category_id=None,
            merchant=parsed.merchant,
            raw_subject=payload.raw_subject[:255],
            raw_excerpt=payload.raw_text[:500],
            merged_into_id=anchor_hit.id,
            classification_source="rule",
            classification_confidence=10000,
            classification_reason="已匹配为本人内部互转/理财划转，自动忽略",
        )
        db.add(ignored_row)
        raced = await _commit_or_return_existing(db, user_id, payload.source, payload.external_id)
        if raced is not None:
            return await _to_pending_out(db, raced), "skipped"
        await db.refresh(ignored_row)
        log_event(
            "pending",
            "ingest",
            outcome="ignored_by_self_transfer_anchor",
            source=payload.source,
            external_id=payload.external_id,
            amount_cents=parsed.amount_cents,
            anchor_id=anchor_hit.id,
        )
        return await _to_pending_out(db, ignored_row), "skipped"

    # 0b. Cross-account opposite-direction offset in ±5 min (e.g. CCB out + ICBC/CMB in)
    opposite_type = "income" if parsed.type == "expense" else "expense"
    opposite_pending = await db.scalar(
        select(PendingTransaction)
        .where(
            PendingTransaction.user_id == user_id,
            PendingTransaction.status == "pending",
            PendingTransaction.type == opposite_type,
            PendingTransaction.amount_cents == parsed.amount_cents,
            PendingTransaction.occurred_at >= window_start,
            PendingTransaction.occurred_at <= window_end,
        )
        .order_by(PendingTransaction.id.asc())
        .limit(1)
    )
    if opposite_pending is not None and (
        opposite_pending.card_last4 != parsed.card_last4
        or opposite_pending.source != payload.source
        or payload.source == "email_imap"
        or opposite_pending.source == "email_imap"
    ):
        opposite_pending.status = "ignored"
        opposite_pending.classification_reason = "同金额跨账户反向互转，自动抵消忽略"
        ignored_row = PendingTransaction(
            user_id=user_id,
            ledger_id=ledger_id,
            source=payload.source,
            external_id=payload.external_id,
            fingerprint=fingerprint,
            status="ignored",
            type=parsed.type,
            amount_cents=parsed.amount_cents,
            occurred_at=parsed.occurred_at,
            card_last4=parsed.card_last4,
            matched_account_id=matched_account_id,
            suggested_category_id=None,
            merchant=parsed.merchant,
            raw_subject=payload.raw_subject[:255],
            raw_excerpt=payload.raw_text[:500],
            merged_into_id=opposite_pending.id,
            classification_source="rule",
            classification_confidence=10000,
            classification_reason="同金额跨账户反向互转，自动抵消忽略",
        )
        db.add(ignored_row)
        raced = await _commit_or_return_existing(db, user_id, payload.source, payload.external_id)
        if raced is not None:
            return await _to_pending_out(db, raced), "skipped"
        await db.refresh(ignored_row)
        log_event(
            "pending",
            "ingest",
            outcome="ignored_by_opposite_offset",
            source=payload.source,
            external_id=payload.external_id,
            amount_cents=parsed.amount_cents,
            opposite_id=opposite_pending.id,
        )
        return await _to_pending_out(db, ignored_row), "skipped"

    # 0c. Same-merchant a11y/vlm animation-frame / discount refinement within ±15s
    if (
        payload.external_id
        and (
            payload.external_id.startswith("a11y:")
            or payload.external_id.startswith("vlm:")
        )
        and parsed.type == "expense"
        and normalize_merchant(parsed.merchant)
    ):
        norm_m = normalize_merchant(parsed.merchant)
        win15_start = parsed.occurred_at - timedelta(seconds=15)
        win15_end = parsed.occurred_at + timedelta(seconds=15)
        frame_cands = (
            await db.scalars(
                select(PendingTransaction)
                .where(
                    PendingTransaction.user_id == user_id,
                    PendingTransaction.status.in_(("pending", "confirmed")),
                    PendingTransaction.type == "expense",
                    PendingTransaction.amount_cents != parsed.amount_cents,
                    PendingTransaction.occurred_at >= win15_start,
                    PendingTransaction.occurred_at <= win15_end,
                    or_(
                        PendingTransaction.external_id.like("a11y:%"),
                        PendingTransaction.external_id.like("vlm:%"),
                    ),
                )
                .order_by(PendingTransaction.id.asc())
            )
        ).all()
        matched_frame = next(
            (c for c in frame_cands if normalize_merchant(c.merchant) == norm_m),
            None,
        )
        if matched_frame is not None:
            is_better_discount_frame = parsed.amount_cents < matched_frame.amount_cents and (
                matched_frame.card_last4 is None or parsed.card_last4 is not None
            )
            is_stale_full_frame = (
                parsed.amount_cents > matched_frame.amount_cents
                and matched_frame.card_last4 is not None
                and parsed.card_last4 is None
            )
            if is_better_discount_frame:
                old_amt = matched_frame.amount_cents
                matched_frame.amount_cents = parsed.amount_cents
                matched_frame.card_last4 = parsed.card_last4 or matched_frame.card_last4
                matched_frame.matched_account_id = (
                    matched_account_id or matched_frame.matched_account_id
                )
                matched_frame.raw_excerpt = payload.raw_text[:500]
                if (
                    matched_frame.status == "confirmed"
                    and matched_frame.confirmed_tx_id is not None
                ):
                    tx = await db.get(Transaction, matched_frame.confirmed_tx_id)
                    if tx is not None and not tx.is_deleted:
                        old_acc = await db.get(Account, tx.account_id)
                        if old_acc is not None:
                            old_acc.balance_cents += old_amt
                        new_acc_id = matched_account_id or tx.account_id
                        tx.amount_cents = parsed.amount_cents
                        tx.account_id = new_acc_id
                        new_acc = await db.get(Account, new_acc_id)
                        if new_acc is not None:
                            new_acc.balance_cents -= parsed.amount_cents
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
                    suggested_category_id=matched_frame.suggested_category_id,
                    merchant=parsed.merchant,
                    raw_subject=payload.raw_subject[:255],
                    raw_excerpt=payload.raw_text[:500],
                    merged_into_id=matched_frame.id,
                    confirmed_tx_id=matched_frame.confirmed_tx_id,
                    classification_source="rule",
                    classification_confidence=10000,
                    classification_reason="同笔支付动画折后帧合并更新",
                )
                db.add(merged_row)
                raced = await _commit_or_return_existing(
                    db, user_id, payload.source, payload.external_id
                )
                if raced is not None:
                    return await _to_pending_out(db, raced), "skipped"
                await db.refresh(matched_frame)
                return await _to_pending_out(db, matched_frame), "merged"
            if is_stale_full_frame:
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
                    suggested_category_id=matched_frame.suggested_category_id,
                    merchant=parsed.merchant,
                    raw_subject=payload.raw_subject[:255],
                    raw_excerpt=payload.raw_text[:500],
                    merged_into_id=matched_frame.id,
                    confirmed_tx_id=matched_frame.confirmed_tx_id,
                    classification_source="rule",
                    classification_confidence=10000,
                    classification_reason="同笔支付旧原价帧自动忽略合并",
                )
                db.add(merged_row)
                raced = await _commit_or_return_existing(
                    db, user_id, payload.source, payload.external_id
                )
                if raced is not None:
                    return await _to_pending_out(db, raced), "skipped"
                return await _to_pending_out(db, matched_frame), "merged"

    # 1. Check if already recorded as a confirmed/manual Transaction in ±5 min (skip LLM!)
    tx_dedup_filters = [
        Transaction.user_id == user_id,
        Transaction.is_deleted.is_(False),
        Transaction.type == parsed.type,
        Transaction.amount_cents == parsed.amount_cents,
        Transaction.occurred_at >= window_start,
        Transaction.occurred_at <= window_end,
    ]
    if payload.source == "email_imap":
        tx_dedup_filters.append(
            ~exists(
                select(1).where(
                    PendingTransaction.confirmed_tx_id == Transaction.id,
                    PendingTransaction.source == "email_imap",
                )
            )
        )
    existing_tx_id = await db.scalar(select(Transaction.id).where(*tx_dedup_filters).limit(1))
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
            suggested_category_id=None,
            merchant=parsed.merchant,
            raw_subject=payload.raw_subject[:255],
            raw_excerpt=payload.raw_text[:500],
            confirmed_tx_id=existing_tx_id,
            classification_source="fallback",
            classification_confidence=0,
            classification_reason="",
        )
        db.add(merged_row)
        raced = await _commit_or_return_existing(db, user_id, payload.source, payload.external_id)
        if raced is not None:
            return await _to_pending_out(db, raced), "skipped"
        await db.refresh(merged_row)
        log_event(
            "pending",
            "ingest",
            outcome="merged_confirmed_tx",
            source=payload.source,
            external_id=payload.external_id,
            amount_cents=parsed.amount_cents,
            merchant=parsed.merchant,
            confirmed_tx_id=existing_tx_id,
        )
        return await _to_pending_out(db, merged_row), "merged"

    # 1b. Check if already recorded as a confirmed PendingTransaction (e.g. imported & later offset)
    confirmed_pending_filters = [
        PendingTransaction.user_id == user_id,
        PendingTransaction.status == "confirmed",
        PendingTransaction.type == parsed.type,
        PendingTransaction.amount_cents == parsed.amount_cents,
        PendingTransaction.occurred_at >= window_start,
        PendingTransaction.occurred_at <= window_end,
    ]
    if payload.source == "email_imap":
        confirmed_pending_filters.append(PendingTransaction.source != "email_imap")
    existing_confirmed_pending = await db.scalar(
        select(PendingTransaction)
        .where(*confirmed_pending_filters)
        .order_by(PendingTransaction.id.asc())
        .limit(1)
    )
    if existing_confirmed_pending is not None:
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
            suggested_category_id=existing_confirmed_pending.suggested_category_id,
            merchant=parsed.merchant,
            raw_subject=payload.raw_subject[:255],
            raw_excerpt=payload.raw_text[:500],
            merged_into_id=existing_confirmed_pending.id,
            confirmed_tx_id=existing_confirmed_pending.confirmed_tx_id,
            classification_source=existing_confirmed_pending.classification_source,
            classification_confidence=existing_confirmed_pending.classification_confidence,
            classification_reason=existing_confirmed_pending.classification_reason,
        )
        db.add(merged_row)
        raced = await _commit_or_return_existing(db, user_id, payload.source, payload.external_id)
        if raced is not None:
            return await _to_pending_out(db, raced), "skipped"
        await db.refresh(merged_row)
        log_event(
            "pending",
            "ingest",
            outcome="merged_confirmed_pending",
            source=payload.source,
            external_id=payload.external_id,
            amount_cents=parsed.amount_cents,
            merchant=parsed.merchant,
            merged_into_id=existing_confirmed_pending.id,
        )
        return await _to_pending_out(db, existing_confirmed_pending), "merged"

    # 2. Check if an active pending_transaction exists in ±5 min
    active_pending_filters = [
        PendingTransaction.user_id == user_id,
        PendingTransaction.status == "pending",
        PendingTransaction.type == parsed.type,
        PendingTransaction.amount_cents == parsed.amount_cents,
        PendingTransaction.occurred_at >= window_start,
        PendingTransaction.occurred_at <= window_end,
    ]
    if payload.source == "email_imap":
        active_pending_filters.append(PendingTransaction.source != "email_imap")
    existing_pending = await db.scalar(
        select(PendingTransaction)
        .where(*active_pending_filters)
        .order_by(PendingTransaction.id.asc())
        .limit(1)
    )
    if existing_pending is not None:
        if not existing_pending.card_last4 and parsed.card_last4:
            existing_pending.card_last4 = parsed.card_last4
        if existing_pending.matched_account_id is None and matched_account_id is not None:
            existing_pending.matched_account_id = matched_account_id

        new_is_meaningful = bool(parsed.merchant) and not is_generic_merchant(parsed.merchant)
        old_is_generic = not existing_pending.merchant or is_generic_merchant(
            existing_pending.merchant
        )
        if old_is_generic and new_is_meaningful:
            existing_pending.merchant = parsed.merchant
            existing_pending.raw_subject = payload.raw_subject[:255]
            existing_pending.raw_excerpt = payload.raw_text[:500]
            cls_res = await classify_transaction(
                db,
                user_id,
                parsed.type,
                parsed.merchant,
                payload.raw_subject,
                payload.raw_text,
                parsed.amount_cents,
            )
            cls_res = await _autocreate_category_if_needed(db, user_id, parsed.type, cls_res)
            existing_pending.suggested_category_id = cls_res.category_id
            existing_pending.classification_source = cls_res.source
            existing_pending.classification_confidence = cls_res.confidence
            existing_pending.classification_reason = cls_res.reason
            existing_pending.suggested_new_category_name = cls_res.suggested_new_category_name
            existing_pending.suggested_new_category_icon = cls_res.suggested_new_category_icon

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
            suggested_category_id=existing_pending.suggested_category_id,
            merchant=parsed.merchant,
            raw_subject=payload.raw_subject[:255],
            raw_excerpt=payload.raw_text[:500],
            merged_into_id=existing_pending.id,
            classification_source=existing_pending.classification_source,
            classification_confidence=existing_pending.classification_confidence,
            classification_reason=existing_pending.classification_reason,
        )
        db.add(merged_row)
        raced = await _commit_or_return_existing(db, user_id, payload.source, payload.external_id)
        if raced is not None:
            return await _to_pending_out(db, raced), "skipped"
        await db.refresh(existing_pending)
        if (
            old_is_generic
            and new_is_meaningful
            and settings.AUTO_CONFIRM_PENDING_ENABLED
            and existing_pending.status == "pending"
            and existing_pending.type in ("expense", "income")
            and existing_pending.suggested_category_id is not None
            and not existing_pending.suggested_new_category_name
            and existing_pending.classification_confidence
            >= auto_confirm_min_confidence(payload.external_id)
        ):
            acc_id = existing_pending.matched_account_id
            if acc_id is None:
                combined_text = f"{payload.raw_subject} {payload.raw_text}"
                acc_id = await _resolve_default_account_id(
                    db, user_id, payload.source, payload.external_id, combined_text
                )
            if acc_id is not None:
                await confirm_pending(
                    db,
                    user_id,
                    existing_pending.id,
                    PendingConfirmRequest(
                        account_id=acc_id,
                        category_id=existing_pending.suggested_category_id,
                    ),
                )
                await db.refresh(existing_pending)
        log_event(
            "pending",
            "ingest",
            outcome="merged_pending",
            source=payload.source,
            external_id=payload.external_id,
            amount_cents=parsed.amount_cents,
            merchant=existing_pending.merchant,
            merged_into_id=existing_pending.id,
        )
        return await _to_pending_out(db, existing_pending), "merged"

    # 3. Classify and create new pending transaction (or drop if AI flags marketing ad)
    cls_res = await classify_transaction(
        db,
        user_id,
        parsed.type,
        parsed.merchant,
        payload.raw_subject,
        payload.raw_text,
        parsed.amount_cents,
    )
    if cls_res.is_advertisement:
        dropped = PendingTransaction(
            user_id=user_id,
            ledger_id=ledger_id,
            source=payload.source,
            external_id=payload.external_id,
            fingerprint=fingerprint,
            status="ignored",
            type=parsed.type,
            amount_cents=parsed.amount_cents,
            occurred_at=parsed.occurred_at,
            card_last4=parsed.card_last4,
            matched_account_id=matched_account_id,
            suggested_category_id=None,
            merchant=parsed.merchant,
            raw_subject=payload.raw_subject[:255],
            raw_excerpt=payload.raw_text[:500],
            classification_source=cls_res.source,
            classification_confidence=cls_res.confidence,
            classification_reason=cls_res.reason,
        )
        db.add(dropped)
        raced = await _commit_or_return_existing(db, user_id, payload.source, payload.external_id)
        if raced is not None:
            return await _to_pending_out(db, raced), "skipped"
        await db.refresh(dropped)
        log_event(
            "pending",
            "ingest",
            outcome="ai_ad_dropped",
            source=payload.source,
            external_id=payload.external_id,
            amount_cents=parsed.amount_cents,
            merchant=parsed.merchant,
            reason=cls_res.reason,
        )
        return await _to_pending_out(db, dropped), "ignored"

    cls_res = await _autocreate_category_if_needed(db, user_id, parsed.type, cls_res)
    suggested_category_id = cls_res.category_id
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
        classification_source=cls_res.source,
        classification_confidence=cls_res.confidence,
        classification_reason=cls_res.reason,
        suggested_new_category_name=cls_res.suggested_new_category_name,
        suggested_new_category_icon=cls_res.suggested_new_category_icon,
    )
    db.add(pending)
    raced = await _commit_or_return_existing(db, user_id, payload.source, payload.external_id)
    if raced is not None:
        return await _to_pending_out(db, raced), "skipped"
    await db.refresh(pending)

    budget_alerts = []
    if (
        settings.AUTO_CONFIRM_PENDING_ENABLED
        and pending.status == "pending"
        and pending.type in ("expense", "income")
        and pending.suggested_category_id is not None
        and not pending.suggested_new_category_name
        and pending.classification_confidence >= auto_confirm_min_confidence(payload.external_id)
    ):
        acc_id = pending.matched_account_id
        if acc_id is None:
            combined_text = f"{payload.raw_subject} {payload.raw_text}"
            acc_id = await _resolve_default_account_id(
                db, user_id, payload.source, payload.external_id, combined_text
            )
        if acc_id is not None:
            confirmed_tx = await confirm_pending(
                db,
                user_id,
                pending.id,
                PendingConfirmRequest(
                    account_id=acc_id,
                    category_id=pending.suggested_category_id,
                ),
            )
            budget_alerts = list(confirmed_tx.budget_alerts)
            await db.refresh(pending)

    out = await _to_pending_out(db, pending)
    out.budget_alerts = budget_alerts
    log_event(
        "pending",
        "ingest",
        outcome="auto_confirmed" if pending.status == "confirmed" else "created",
        source=payload.source,
        external_id=payload.external_id,
        amount_cents=parsed.amount_cents,
        merchant=parsed.merchant,
        card_last4=parsed.card_last4,
        matched_account_id=matched_account_id,
        suggested_category_id=suggested_category_id,
        classification_source=cls_res.source,
        classification_confidence=cls_res.confidence,
        classification_reason=cls_res.reason,
        alert_count=len(budget_alerts),
    )
    return out, "created"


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
    items = [_row_to_pending_out(*row) for row in rows]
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

    if payload.create_new_category and tx_type != "transfer":
        new_name = (
            payload.new_category_name or pending.suggested_new_category_name or ""
        ).strip()
        if not new_name:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="new_category_name is required when create_new_category is true",
            )
        new_icon = (
            payload.new_category_icon or pending.suggested_new_category_icon or "category"
        )
        if new_icon not in VALID_ICON_KEYS:
            new_icon = "category"

        existing_cat = await db.scalar(
            select(Category).where(
                or_(Category.user_id.is_(None), Category.user_id == user_id),
                Category.type == tx_type,
                Category.name == new_name,
                Category.is_archived.is_(False),
            )
        )
        if existing_cat is not None:
            category_id = existing_cat.id
        else:
            new_cat = Category(
                user_id=user_id,
                type=tx_type,
                name=new_name[:32],
                icon=new_icon,
                sort_order=99,
            )
            db.add(new_cat)
            await db.flush()
            category_id = new_cat.id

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

    combined_div = f"{pending.merchant} {pending.raw_subject} {pending.raw_excerpt}"
    if tx_type == "income" and any(
        kw in combined_div for kw in ("现金分红", "分红资金", "红利发放", "分红到账")
    ):
        from app.services.invest.reconcile import _fuzzy_match_fund

        user_funds = list(
            (await db.scalars(select(InvestFund).where(InvestFund.user_id == user_id))).all()
        )
        matched_fund = _fuzzy_match_fund(pending.raw_excerpt or pending.merchant, user_funds)
        if matched_fund is None:
            import re

            m_title = re.search(r"[「《]([^」》]{4,40})[」》]", pending.raw_excerpt or "")
            if m_title:
                matched_fund = _fuzzy_match_fund(m_title.group(1), user_funds)
        if matched_fund is not None:
            div_date = (
                tx_out.occurred_at.astimezone(SHANGHAI_TZ).date()
                if tx_out.occurred_at.tzinfo
                else tx_out.occurred_at.date()
            )
            existing_div = await db.scalar(
                select(InvestLot.id).where(
                    InvestLot.user_id == user_id,
                    InvestLot.fund_id == matched_fund.id,
                    InvestLot.source == "CALIBRATION",
                    InvestLot.trade_date == div_date,
                    InvestLot.shares_1e2 == 0,
                    InvestLot.amount_cents < 0,
                )
            )
            if existing_div is None:
                db.add(
                    InvestLot(
                        user_id=user_id,
                        fund_id=matched_fund.id,
                        source="CALIBRATION",
                        trade_date=div_date,
                        confirm_date=div_date,
                        amount_cents=-tx_out.amount_cents,
                        shares_1e2=0,
                        remaining_shares_1e2=0,
                        nav_1e4=None,
                        status="CONFIRMED",
                    )
                )

    norm_merchant = normalize_merchant(pending.merchant)
    if (
        tx_type in {"expense", "income"}
        and not is_generic_merchant(norm_merchant)
        and category_id is not None
    ):
        existing_rule = await db.scalar(
            select(MerchantCategoryRule).where(
                MerchantCategoryRule.user_id == user_id,
                MerchantCategoryRule.tx_type == tx_type,
                MerchantCategoryRule.pattern == norm_merchant,
            )
        )
        if existing_rule is not None:
            existing_rule.category_id = category_id
            existing_rule.hit_count += 1
            existing_rule.last_used_at = datetime.now(UTC)
        else:
            db.add(
                MerchantCategoryRule(
                    user_id=user_id,
                    tx_type=tx_type,
                    pattern=norm_merchant,
                    match_type="exact",
                    category_id=category_id,
                    source="user_confirmed",
                )
            )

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
