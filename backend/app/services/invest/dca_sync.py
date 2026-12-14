"""DCA prebooking and CMB SMS/notification webhook handling."""

from __future__ import annotations

import calendar as std_calendar
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import SHANGHAI_TZ
from app.core.logging_config import log_event
from app.models.account import Account
from app.models.invest import InvestDcaSchedule, InvestFund, InvestGroup, InvestLot
from app.services.invest.calendar import (
    is_cn_trading_day,
    is_qdii_us_trading_day,
    next_qdii_us_trading_day,
    next_trading_day,
)


@dataclass(frozen=True, slots=True)
class DcaPrebookResult:
    target_date: date
    skipped: bool
    created_count: int
    skipped_existing_count: int


@dataclass(frozen=True, slots=True)
class DcaWebhookResult:
    matched: bool
    lot_id: int | None
    fund_code: str | None
    new_status: str | None
    alert_title: str | None = None
    alert_body: str | None = None


async def _adjust_dca_funding_account(
    db: AsyncSession,
    user_id: int,
    delta_cents: int,
    fund_account_id: str = "CMB",
) -> None:
    """Adjust 朝朝宝 (for CMB DCA) or 储蓄卡 (for external fund apps) on DCA book/fail."""
    if delta_cents == 0:
        return
    preferred_order = (
        ("储蓄卡", "朝朝宝")
        if (fund_account_id or "CMB").upper() != "CMB"
        else ("朝朝宝", "储蓄卡")
    )
    acct = None
    for name in preferred_order:
        acct = await db.scalar(
            select(Account)
            .where(Account.user_id == user_id, Account.name == name)
            .order_by(Account.id.asc())
            .limit(1)
        )
        if acct is not None:
            break
    if acct is not None:
        acct.balance_cents += delta_cents


def _is_us_qdii_fund(fund: InvestFund, group_code: str | None) -> bool:
    if group_code in {"US_SP500", "US_NDX100"}:
        return True
    upper_name = fund.fund_name.upper()
    return any(
        kw in upper_name
        for kw in ("QDII", "标普", "纳斯达克", "纳指", "美股", "NASDAQ", "S&P")
    )


def _monthly_nominal_date(
    schedule_days: list[int],
    target_date: date,
    *,
    next_td_fn=next_trading_day,
) -> date | None:
    """Return nominal date in target_date's month (or prev month) rolling onto target_date."""
    candidates: list[tuple[int, int]] = [(target_date.year, target_date.month)]
    if target_date.month == 1:
        candidates.append((target_date.year - 1, 12))
    else:
        candidates.append((target_date.year, target_date.month - 1))

    for year, month in candidates:
        last_dom = std_calendar.monthrange(year, month)[1]
        for day_num in schedule_days:
            if day_num < 1:
                continue
            clamped = min(day_num, last_dom)
            base_d = date(year, month, clamped)
            if next_td_fn(base_d) == target_date:
                return base_d
    return None


def _biweekly_nominal_date(
    anchor_date: date | None,
    target_date: date,
    *,
    next_td_fn=next_trading_day,
) -> date | None:
    """Return biweekly nominal date d_k = anchor_date + 14k rolling onto target_date."""
    if anchor_date is None or target_date < anchor_date:
        return None
    days_since = (target_date - anchor_date).days
    k_max = days_since // 14
    for k in (k_max, k_max - 1):
        if k < 0:
            continue
        nominal = anchor_date + timedelta(days=14 * k)
        if next_td_fn(nominal) == target_date:
            return nominal
    return None


async def run_dca_prebooking(
    db: AsyncSession,
    target_date: date,
    user_id: int | None = None,
) -> DcaPrebookResult:
    """Idempotently create PENDING_BUY lots for active DCA schedules on trading days."""
    if not is_cn_trading_day(target_date):
        return DcaPrebookResult(
            target_date=target_date,
            skipped=True,
            created_count=0,
            skipped_existing_count=0,
        )

    stmt = (
        select(InvestDcaSchedule, InvestFund, InvestGroup.code)
        .join(InvestFund, InvestDcaSchedule.fund_id == InvestFund.id)
        .outerjoin(InvestGroup, InvestFund.group_id == InvestGroup.id)
        .where(
            InvestDcaSchedule.is_active.is_(True),
            InvestFund.status == "ACTIVE",
        )
    )
    if user_id is not None:
        stmt = stmt.where(InvestDcaSchedule.user_id == user_id)

    rows = (await db.execute(stmt)).all()
    created = 0
    skipped_existing = 0

    for sched, fund, group_code in rows:
        is_us = _is_us_qdii_fund(fund, group_code)
        if is_us and not is_qdii_us_trading_day(target_date):
            continue
        next_td_fn = next_qdii_us_trading_day if is_us else next_trading_day

        nominal_d: date | None = None
        if sched.frequency == "TRADING_DAILY":
            nominal_d = target_date
        elif sched.frequency == "BIWEEKLY":
            nominal_d = _biweekly_nominal_date(
                sched.anchor_date, target_date, next_td_fn=next_td_fn
            )
        elif sched.frequency == "MONTHLY_DAYS":
            nominal_d = _monthly_nominal_date(
                sched.schedule_days or [], target_date, next_td_fn=next_td_fn
            )

        if nominal_d is None:
            continue

        legacy_existing = await db.scalar(
            select(InvestLot.id).where(
                InvestLot.user_id == sched.user_id,
                InvestLot.fund_id == fund.id,
                InvestLot.source == "DCA_AUTO",
                InvestLot.schedule_id.is_(None),
                InvestLot.trade_date == target_date,
            )
        )
        if legacy_existing is not None:
            skipped_existing += 1
            continue

        insert_stmt = (
            pg_insert(InvestLot)
            .values(
                user_id=sched.user_id,
                fund_id=fund.id,
                schedule_id=sched.id,
                source="DCA_AUTO",
                nominal_date=nominal_d,
                trade_date=target_date,
                amount_cents=sched.amount_cents,
                shares_1e2=0,
                remaining_shares_1e2=0,
                nav_1e4=None,
                status="PENDING_BUY",
            )
            .on_conflict_do_nothing(
                index_elements=["user_id", "schedule_id", "nominal_date"],
                index_where=text(
                    "source = 'DCA_AUTO' AND schedule_id IS NOT NULL AND nominal_date IS NOT NULL"
                ),
            )
            .returning(InvestLot.id)
        )
        inserted_id = await db.scalar(insert_stmt)
        if inserted_id is None:
            skipped_existing += 1
        else:
            created += 1
            await _adjust_dca_funding_account(
                db, sched.user_id, -sched.amount_cents, fund.account_id
            )

    if created > 0:
        await db.commit()

    return DcaPrebookResult(
        target_date=target_date,
        skipped=False,
        created_count=created,
        skipped_existing_count=skipped_existing,
    )


async def handle_dca_webhook(
    db: AsyncSession,
    user_id: int,
    event_type: Literal["DCA_SUCCESS", "DCA_FAILED"],
    raw_text: str,
    occurred_at: datetime,
    fund_code: str | None = None,
) -> DcaWebhookResult:
    """Match a recent PENDING_BUY/DEDUCTED/FAILED DCA lot and update its status idempotently."""
    sh_dt = occurred_at.astimezone(SHANGHAI_TZ) if occurred_at.tzinfo else occurred_at
    sh_date = sh_dt.date()
    min_date = sh_date - timedelta(days=3)

    if is_cn_trading_day(sh_date):
        await run_dca_prebooking(db, target_date=sh_date, user_id=user_id)

    target_status = "FAILED" if event_type == "DCA_FAILED" else "DEDUCTED"

    stmt = (
        select(InvestLot, InvestFund)
        .join(InvestFund, InvestLot.fund_id == InvestFund.id)
        .where(
            InvestLot.user_id == user_id,
            InvestLot.source == "DCA_AUTO",
            InvestLot.trade_date >= min_date,
            InvestLot.trade_date <= sh_date,
            InvestLot.status.in_(("PENDING_BUY", "DEDUCTED", "FAILED")),
        )
        .order_by(InvestLot.trade_date.desc(), InvestLot.id.desc())
    )
    candidates = (await db.execute(stmt)).all()
    if not candidates:
        log_event(
            "invest_dca",
            "webhook",
            event_type=event_type,
            matched=False,
            reason="no_candidates",
        )
        return DcaWebhookResult(matched=False, lot_id=None, fund_code=None, new_status=None)

    scheds = (
        await db.scalars(select(InvestDcaSchedule).where(InvestDcaSchedule.user_id == user_id))
    ).all()
    kw_by_fund: dict[int, str] = {s.fund_id: s.match_keyword for s in scheds if s.match_keyword}

    matched_lot: InvestLot | None = None
    matched_fund: InvestFund | None = None

    # Prioritize same-day (sh_date) candidates first, then earlier window candidates
    ordered = sorted(candidates, key=lambda pair: (0 if pair[0].trade_date == sh_date else 1))

    if fund_code:
        for lot, fund in ordered:
            if fund.fund_code == fund_code:
                matched_lot, matched_fund = lot, fund
                break

    if matched_lot is None:
        for lot, fund in ordered:
            kw = kw_by_fund.get(fund.id)
            if (
                (kw and kw in raw_text)
                or (fund.fund_name in raw_text)
                or (fund.fund_code in raw_text)
            ):
                matched_lot, matched_fund = lot, fund
                break

    if matched_lot is None and len(candidates) == 1:
        matched_lot, matched_fund = candidates[0]

    if matched_lot is None or matched_fund is None:
        if event_type == "DCA_FAILED" and len(candidates) > 1:
            alert_title = "招行定投扣款失败（多笔待核对）"
            log_event(
                "invest_dca",
                "webhook",
                event_type=event_type,
                matched=False,
                candidate_count=len(candidates),
                alert_title=alert_title,
            )
            return DcaWebhookResult(
                matched=False,
                lot_id=None,
                fund_code=None,
                new_status=None,
                alert_title=alert_title,
                alert_body=(
                    f"当日有 {len(candidates)} 笔在途定投，收到扣款失败通知，"
                    "请打开 FlowPick 核对银行卡余额。"
                ),
            )
        log_event(
            "invest_dca",
            "webhook",
            event_type=event_type,
            matched=False,
            candidate_count=len(candidates),
        )
        return DcaWebhookResult(matched=False, lot_id=None, fund_code=None, new_status=None)

    prev_status = matched_lot.status
    if prev_status != target_status:
        matched_lot.status = target_status
        if prev_status in ("PENDING_BUY", "DEDUCTED") and target_status == "FAILED":
            await _adjust_dca_funding_account(
                db, user_id, matched_lot.amount_cents, matched_fund.account_id
            )
        elif prev_status == "FAILED" and target_status == "DEDUCTED":
            await _adjust_dca_funding_account(
                db, user_id, -matched_lot.amount_cents, matched_fund.account_id
            )
        await db.commit()

    alert_title: str | None = None
    alert_body: str | None = None
    if target_status == "FAILED":
        alert_title = f"定投扣款失败：{matched_fund.fund_name}"
        alert_body = (
            f"基金 {matched_fund.fund_code} 原定投 "
            f"{matched_lot.amount_cents / 100:.2f} 元扣款失败，"
            "已自动从有效市值中剔除，请检查银行卡余额。"
        )

    log_event(
        "invest_dca",
        "webhook",
        event_type=event_type,
        matched=True,
        lot_id=matched_lot.id,
        fund_id=matched_fund.id,
        fund_code=matched_fund.fund_code,
        new_status=target_status,
        alert_title=alert_title,
    )
    return DcaWebhookResult(
        matched=True,
        lot_id=matched_lot.id,
        fund_code=matched_fund.fund_code,
        new_status=target_status,
        alert_title=alert_title,
        alert_body=alert_body,
    )
