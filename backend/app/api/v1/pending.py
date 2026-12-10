from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.constants import SHANGHAI_TZ
from app.core.database import get_db
from app.models.user import User
from app.schemas.pending import (
    PendingConfirmRequest,
    PendingIngestRequest,
    PendingListResponse,
    PendingScreenshotIngestRequest,
    PendingScreenshotIngestResponse,
    PendingTransactionOut,
)
from app.schemas.transaction import TransactionOut
from app.services import email_parser, pending_service

router = APIRouter()


@router.get("", response_model=PendingListResponse)
async def list_pending(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    status_filter: Annotated[
        Literal["pending", "confirmed", "ignored", "merged", "all"],
        Query(alias="status"),
    ] = "pending",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> PendingListResponse:
    return await pending_service.list_pending(
        db,
        current_user.id,
        status_filter=status_filter,
        limit=limit,
    )


@router.post("/ingest", response_model=PendingTransactionOut, status_code=status.HTTP_201_CREATED)
async def ingest_pending(
    payload: PendingIngestRequest,
    response: Response,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> PendingTransactionOut:
    item, action = await pending_service.ingest_candidate(db, current_user.id, payload)
    response.status_code = status.HTTP_201_CREATED if action == "created" else status.HTTP_200_OK
    return item


@router.post("/ingest-screenshot", response_model=PendingScreenshotIngestResponse)
async def ingest_pending_screenshot(
    payload: PendingScreenshotIngestRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> PendingScreenshotIngestResponse:
    if payload.mime_type not in {"image/jpeg", "image/png", "image/webp"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="仅支持 JPEG / PNG / WEBP 截图",
        )
    parsed = await email_parser.parse_payment_screenshot_by_vlm(
        payload.image_base64,
        payload.mime_type,
        payload.source_app,
    )
    if not parsed or not parsed.get("is_payment_receipt"):
        reason = str((parsed or {}).get("reject_reason") or "未识别为有效支付完成截图")
        return PendingScreenshotIngestResponse(status="ignored", reason=reason)

    try:
        amount_yuan = float(parsed.get("amount_yuan") or 0)
    except (TypeError, ValueError):
        amount_yuan = 0.0
    amount_cents = round(amount_yuan * 100)
    if amount_cents <= 0:
        return PendingScreenshotIngestResponse(status="ignored", reason="截图未包含有效金额")

    tx_type = "income" if parsed.get("type") == "income" else "expense"
    merchant = str(parsed.get("merchant") or "").strip() or "未知商户"
    goods = str(parsed.get("goods") or "").strip()
    pay_method = str(parsed.get("payment_method") or "").strip()
    card_last4 = str(parsed.get("card_last4") or "").strip()
    occ_str = str(parsed.get("occurred_at") or "").strip()

    occurred_at = payload.occurred_at
    if occ_str and occ_str.lower() != "null":
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                dt = datetime.strptime(occ_str[:19], fmt).replace(tzinfo=SHANGHAI_TZ)
                occurred_at = dt.astimezone(UTC)
                break
            except ValueError:
                continue

    if payload.source_app == "wechat":
        raw_subject = "微信支付成功页"
    elif payload.source_app == "alipay":
        raw_subject = "支付宝付款成功页"
    else:
        raw_subject = "支付成功页截图"

    prefix = "收入 " if tx_type == "income" else "已支付 "
    parts = [f"{prefix}{amount_cents / 100:.2f} 元", f"商户：{merchant}"]
    if goods:
        parts.append(f"商品：{goods}")
    if pay_method:
        parts.append(f"付款方式：{pay_method}")
    if card_last4.isdigit() and len(card_last4) == 4:
        parts.append(f"尾号{card_last4}")
    if not pay_method and payload.source_app == "wechat":
        parts.append("付款方式：微信零钱")

    ext_id = payload.external_id or f"vlm:{payload.source_app}:{amount_cents}:{merchant[:20]}"
    ingest_req = PendingIngestRequest(
        source="android_notify",
        external_id=ext_id[:255],
        raw_subject=raw_subject,
        raw_text="\n".join(parts),
        occurred_at=occurred_at,
    )
    try:
        item, action = await pending_service.ingest_candidate(db, current_user.id, ingest_req)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY:
            return PendingScreenshotIngestResponse(status="ignored", reason=str(exc.detail))
        raise
    return PendingScreenshotIngestResponse(status=action, item=item)


@router.post("/{pending_id}/confirm", response_model=TransactionOut)
async def confirm_pending(
    pending_id: int,
    payload: PendingConfirmRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> TransactionOut:
    return await pending_service.confirm_pending(db, current_user.id, pending_id, payload)


@router.post("/{pending_id}/ignore", status_code=status.HTTP_204_NO_CONTENT)
async def ignore_pending(
    pending_id: int,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> Response:
    await pending_service.ignore_pending(db, current_user.id, pending_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
