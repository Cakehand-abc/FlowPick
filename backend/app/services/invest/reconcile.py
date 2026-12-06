"""CMB holdings screenshot VLM reconciliation & integer-exact share calibration."""

from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.constants import SHANGHAI_TZ
from app.core.logging_config import log_event
from app.models.invest import InvestFund, InvestLot, InvestNavHistory
from app.schemas.invest import ReconcileCommitItem, ReconcileDiffItem


async def parse_holdings_screenshot(
    image_bytes: bytes,
    content_type: str,
) -> list[dict[str, Any]]:
    """Call VLM to extract holdings [{fund_code, fund_name, actual_shares_1e2}]."""
    vlm_key = (settings.VLM_API_KEY or settings.LLM_API_KEY).strip()
    vlm_base = (settings.VLM_API_BASE_URL or settings.LLM_API_BASE_URL).strip()
    vlm_model = (settings.VLM_MODEL or settings.LLM_MODEL).strip()
    if not vlm_key or not vlm_base or not vlm_model:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "未配置 VLM 视觉模型（VLM_API_KEY / VLM_API_BASE_URL / VLM_MODEL），"
                "请使用手动校准"
            ),
        )

    b64 = base64.b64encode(image_bytes).decode("ascii")
    data_url = f"data:{content_type};base64,{b64}"
    base_url = vlm_base.rstrip("/")

    prompt = (
        "请从这张基金持仓截图中提取每只基金的持仓信息（支持招行、支付宝、天天基金、且慢等任意平台）。"
        "严格返回 JSON 数组，不要输出任何额外文字。格式："
        '[{"fund_code": "017641"或null, "fund_name": "基金名称", '
        '"actual_shares_1e2": 整数(份额乘100取整，无份额填null), '
        '"actual_value_cents": 整数(当前持仓金额乘100取整，无填null), '
        '"holding_profit_cents": 整数(持仓收益乘100取整，可为负数，无填null)}]'
    )

    payload = {
        "model": vlm_model,
        "temperature": 0,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        ],
    }
    headers = {
        "Authorization": f"Bearer {vlm_key}",
        "Content-Type": "application/json",
    }
    try:
        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(f"{base_url}/chat/completions", json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()
    except httpx.HTTPStatusError as exc:
        snippet = exc.response.text[:160]
        log_event(
            "invest_vlm",
            "error",
            model=vlm_model,
            image_bytes=len(image_bytes),
            status_code=exc.response.status_code,
            error=snippet,
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"VLM 视觉模型请求失败（HTTP {exc.response.status_code}）：{snippet}",
        ) from exc
    except httpx.HTTPError as exc:
        log_event(
            "invest_vlm",
            "error",
            model=vlm_model,
            image_bytes=len(image_bytes),
            error=str(exc)[:200],
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"VLM 视觉模型请求失败：{exc}",
        ) from exc

    try:
        content = data["choices"][0]["message"]["content"].strip()
        if content.startswith("```"):
            content = content.strip("`")
            if content.startswith("json"):
                content = content[4:].strip()
        parsed = json.loads(content)
        if not isinstance(parsed, list):
            raise ValueError("VLM response is not a JSON list")
        log_event(
            "invest_vlm",
            "parsed",
            model=vlm_model,
            image_bytes=len(image_bytes),
            extracted_count=len(parsed),
        )
        return parsed
    except (json.JSONDecodeError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="VLM 截图识别结果格式异常，请重试或使用手动校准",
        ) from exc


def _parse_opt_int(raw: Any, *, allow_negative: bool = False) -> int | None:
    """Safely convert numeric/string JSON fields to integer fixed-point values."""
    if raw is None or raw == "":
        return None
    try:
        cleaned = str(raw).replace(",", "").strip()
        val = int(Decimal(cleaned))
        return val if allow_negative else max(0, val)
    except (InvalidOperation, ValueError, TypeError):
        return None


async def build_reconcile_diffs(
    db: AsyncSession,
    user_id: int,
    extracted: list[dict[str, Any]],
) -> list[ReconcileDiffItem]:
    """Compare extracted VLM holdings against user's confirmed book shares."""
    funds = (
        await db.scalars(select(InvestFund).where(InvestFund.user_id == user_id))
    ).all()
    lots = (
        await db.scalars(
            select(InvestLot).where(
                InvestLot.user_id == user_id,
                InvestLot.status == "CONFIRMED",
            )
        )
    ).all()

    latest_nav_by_code: dict[str, int] = {}
    fund_codes = [f.fund_code for f in funds]
    if fund_codes:
        nav_rows = (
            await db.execute(
                select(InvestNavHistory.fund_code, InvestNavHistory.nav_1e4)
                .where(InvestNavHistory.fund_code.in_(fund_codes))
                .order_by(InvestNavHistory.fund_code.asc(), InvestNavHistory.nav_date.desc())
            )
        ).all()
        for code, nav_1e4 in nav_rows:
            if code not in latest_nav_by_code and nav_1e4 and nav_1e4 > 0:
                latest_nav_by_code[code] = int(nav_1e4)

    book_by_fund: dict[int, int] = {}
    for lt in lots:
        book_by_fund[lt.fund_id] = book_by_fund.get(lt.fund_id, 0) + lt.remaining_shares_1e2

    by_code = {f.fund_code: f for f in funds}
    diffs: list[ReconcileDiffItem] = []

    for item in extracted:
        fcode = item.get("fund_code")
        fname = str(item.get("fund_name") or "").strip()
        parsed_shares = _parse_opt_int(item.get("actual_shares_1e2"), allow_negative=False)
        val_cents = _parse_opt_int(item.get("actual_value_cents"), allow_negative=False)
        profit_cents = _parse_opt_int(item.get("holding_profit_cents"), allow_negative=True)
        actual_cost_cents = (
            max(0, val_cents - profit_cents)
            if val_cents is not None and profit_cents is not None
            else None
        )

        matched_fund = by_code.get(str(fcode)) if fcode else None
        if matched_fund is None and fname:
            for f in funds:
                if fname in f.fund_name or f.fund_name in fname:
                    matched_fund = f
                    break

        actual_1e2 = parsed_shares or 0
        if actual_1e2 == 0 and val_cents and val_cents > 0 and matched_fund is not None:
            nav_1e4 = latest_nav_by_code.get(matched_fund.fund_code, 0)
            if nav_1e4 > 0:
                actual_1e2 = (val_cents * 10000 + nav_1e4 // 2) // nav_1e4

        if matched_fund is not None:
            book_1e2 = book_by_fund.get(matched_fund.id, 0)
            diffs.append(
                ReconcileDiffItem(
                    fund_id=matched_fund.id,
                    fund_code=matched_fund.fund_code,
                    fund_name=matched_fund.fund_name,
                    book_shares_1e2=book_1e2,
                    actual_shares_1e2=actual_1e2,
                    diff_shares_1e2=actual_1e2 - book_1e2,
                    actual_value_cents=val_cents,
                    actual_cost_cents=actual_cost_cents,
                    matched=True,
                )
            )
        else:
            diffs.append(
                ReconcileDiffItem(
                    fund_id=None,
                    fund_code=str(fcode) if fcode else None,
                    fund_name=fname or "未知基金",
                    book_shares_1e2=0,
                    actual_shares_1e2=actual_1e2,
                    diff_shares_1e2=actual_1e2,
                    actual_value_cents=val_cents,
                    actual_cost_cents=actual_cost_cents,
                    matched=False,
                )
            )
    return diffs


async def commit_reconcile(
    db: AsyncSession,
    user_id: int,
    items: list[ReconcileCommitItem],
) -> int:
    """Apply confirmed share calibrations (positive -> CALIBRATION lot; negative -> FIFO)."""
    today_sh = datetime.now(SHANGHAI_TZ).date()
    adjusted = 0

    for item in items:
        fund = await db.scalar(
            select(InvestFund).where(
                InvestFund.id == item.fund_id,
                InvestFund.user_id == user_id,
            )
        )
        if fund is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Fund {item.fund_id} not found",
            )

        confirmed_lots = (
            await db.scalars(
                select(InvestLot)
                .where(
                    InvestLot.user_id == user_id,
                    InvestLot.fund_id == fund.id,
                    InvestLot.status == "CONFIRMED",
                    InvestLot.remaining_shares_1e2 > 0,
                )
                .order_by(InvestLot.trade_date.asc(), InvestLot.id.asc())
                .with_for_update()
            )
        ).all()

        latest_nav = await db.scalar(
            select(InvestNavHistory.nav_1e4)
            .where(InvestNavHistory.fund_code == fund.fund_code)
            .order_by(InvestNavHistory.nav_date.desc())
            .limit(1)
        )
        nav_used = int(latest_nav) if latest_nav is not None and latest_nav > 0 else 10000

        if item.actual_shares_1e2 is not None:
            target_shares_1e2 = item.actual_shares_1e2
        elif item.actual_value_cents is not None:
            target_shares_1e2 = (item.actual_value_cents * 10000 + nav_used // 2) // nav_used
        else:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="actual_shares_1e2 或 actual_value_cents 至少填一项",
            )

        book_1e2 = sum(lt.remaining_shares_1e2 for lt in confirmed_lots)
        diff = target_shares_1e2 - book_1e2
        if diff == 0:
            continue

        if diff > 0:
            lot_cost_cents = (
                item.actual_cost_cents
                if item.actual_cost_cents is not None
                else (diff * nav_used) // 10000
            )
            calib_date = today_sh - timedelta(days=fund.free_redemption_days)
            db.add(
                InvestLot(
                    user_id=user_id,
                    fund_id=fund.id,
                    source="CALIBRATION",
                    trade_date=calib_date,
                    confirm_date=calib_date,
                    amount_cents=lot_cost_cents,
                    shares_1e2=diff,
                    remaining_shares_1e2=diff,
                    nav_1e4=nav_used,
                    status="CONFIRMED",
                )
            )
        else:
            rem_to_deduct = -diff
            for lt in confirmed_lots:
                if rem_to_deduct <= 0:
                    break
                take = min(lt.remaining_shares_1e2, rem_to_deduct)
                lt.remaining_shares_1e2 -= take
                rem_to_deduct -= take
            db.add(
                InvestLot(
                    user_id=user_id,
                    fund_id=fund.id,
                    source="CALIBRATION",
                    trade_date=today_sh,
                    amount_cents=0,
                    shares_1e2=diff,
                    remaining_shares_1e2=0,
                    nav_1e4=None,
                    status="CONFIRMED",
                )
            )
        adjusted += 1

    if adjusted > 0:
        await db.commit()
    log_event("invest_reconcile", "commit", user_id=user_id, adjusted_count=adjusted)
    return adjusted
