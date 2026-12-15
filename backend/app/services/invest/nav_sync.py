"""Public fund NAV fetcher and integer-exact pending lot settlement."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import httpx
from sqlalchemy import exists, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.constants import SHANGHAI_TZ
from app.models.invest import InvestFund, InvestLot, InvestNavHistory
from app.services.invest.calendar import next_trading_day

logger = logging.getLogger(__name__)
_FHSP_RE = re.compile(r"每份派现金\s*([0-9]+(?:\.[0-9]+)?)\s*元")


@dataclass(frozen=True, slots=True)
class NavRecord:
    fund_code: str
    nav_date: date
    nav_1e4: int
    dividend_per_share_1e4: int = 0


@dataclass(frozen=True, slots=True)
class NavSyncResult:
    total_funds: int
    synced_count: int
    failed_codes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class LotSettleResult:
    settled_buy_count: int
    settled_sell_count: int


class NavFetcher:
    """Fetches confirmed historical unit NAV from Eastmoney lsjz endpoint."""

    BASE_URL = "https://api.fund.eastmoney.com/f10/lsjz"

    async def fetch_recent(self, fund_code: str, page_size: int = 10) -> list[NavRecord]:
        timeout = settings.INVEST_NAV_TIMEOUT_SECONDS
        headers = {
            "Referer": "https://fundf10.eastmoney.com/",
            "User-Agent": "Mozilla/5.0",
        }
        params = {"fundCode": fund_code, "pageIndex": 1, "pageSize": page_size}
        async with httpx.AsyncClient(timeout=timeout, headers=headers) as client:
            resp = await client.get(self.BASE_URL, params=params)
            resp.raise_for_status()
            payload = resp.json()

        items = (payload.get("Data") or {}).get("LSJZList") or []
        records: list[NavRecord] = []
        for item in items:
            fsrq = item.get("FSRQ")
            dwjz = item.get("DWJZ")
            if not fsrq or not dwjz:
                continue
            nav_date = date.fromisoformat(str(fsrq))
            nav_1e4 = int((Decimal(str(dwjz)) * Decimal(10000)).to_integral_value())
            fhsp_raw = str(item.get("FHSP") or "")
            div_1e4 = 0
            m_div = _FHSP_RE.search(fhsp_raw)
            if m_div:
                div_1e4 = int((Decimal(m_div.group(1)) * Decimal(10000)).to_integral_value())
            if nav_1e4 > 0:
                records.append(
                    NavRecord(
                        fund_code=fund_code,
                        nav_date=nav_date,
                        nav_1e4=nav_1e4,
                        dividend_per_share_1e4=div_1e4,
                    )
                )
        return records

    async def fetch_latest(self, fund_code: str) -> NavRecord | None:
        records = await self.fetch_recent(fund_code, page_size=5)
        return records[0] if records else None


async def _upsert_nav_records(
    db: AsyncSession,
    recs: list[NavRecord],
    now_utc: datetime,
) -> None:
    for rec in recs:
        stmt = (
            pg_insert(InvestNavHistory)
            .values(
                fund_code=rec.fund_code,
                nav_date=rec.nav_date,
                nav_1e4=rec.nav_1e4,
                fetched_at=now_utc,
            )
            .on_conflict_do_update(
                index_elements=["fund_code", "nav_date"],
                set_={"nav_1e4": rec.nav_1e4},
            )
        )
        await db.execute(stmt)


async def apply_reinvested_dividends(
    db: AsyncSession,
    recs: list[NavRecord],
) -> int:
    """Idempotently credit reinvested shares (or CASH dividend cost offset) on Eastmoney FHSP."""
    div_recs = [r for r in recs if r.dividend_per_share_1e4 > 0 and r.nav_1e4 > 0]
    if not div_recs:
        return 0
    codes = list({r.fund_code for r in div_recs})
    funds = list(
        (await db.scalars(select(InvestFund).where(InvestFund.fund_code.in_(codes)))).all()
    )
    if not funds:
        return 0
    funds_by_code: dict[str, list[InvestFund]] = {}
    for f in funds:
        funds_by_code.setdefault(f.fund_code, []).append(f)

    added = 0
    for rec in div_recs:
        for f in funds_by_code.get(rec.fund_code, []):
            existing = await db.scalar(
                select(InvestLot.id).where(
                    InvestLot.user_id == f.user_id,
                    InvestLot.fund_id == f.id,
                    InvestLot.source == "CALIBRATION",
                    InvestLot.trade_date == rec.nav_date,
                    or_(
                        (InvestLot.amount_cents == 0) & (InvestLot.shares_1e2 > 0),
                        (InvestLot.amount_cents < 0) & (InvestLot.shares_1e2 == 0),
                    ),
                )
            )
            if existing is not None:
                continue
            lots = (
                await db.scalars(
                    select(InvestLot).where(
                        InvestLot.user_id == f.user_id,
                        InvestLot.fund_id == f.id,
                        InvestLot.status == "CONFIRMED",
                        InvestLot.trade_date < rec.nav_date,
                        InvestLot.remaining_shares_1e2 > 0,
                    )
                )
            ).all()
            eligible_shares_1e2 = sum(lt.remaining_shares_1e2 for lt in lots)
            if eligible_shares_1e2 <= 0:
                continue
            div_cents = (eligible_shares_1e2 * rec.dividend_per_share_1e4) // 10000
            if div_cents <= 0:
                continue
            if f.dividend_mode != "REINVEST":
                db.add(
                    InvestLot(
                        user_id=f.user_id,
                        fund_id=f.id,
                        source="CALIBRATION",
                        trade_date=rec.nav_date,
                        confirm_date=rec.nav_date,
                        amount_cents=-div_cents,
                        shares_1e2=0,
                        remaining_shares_1e2=0,
                        nav_1e4=rec.nav_1e4,
                        status="CONFIRMED",
                    )
                )
                added += 1
                continue
            bonus_shares_1e2 = (div_cents * 10000) // rec.nav_1e4
            if bonus_shares_1e2 <= 0:
                continue
            db.add(
                InvestLot(
                    user_id=f.user_id,
                    fund_id=f.id,
                    source="CALIBRATION",
                    trade_date=rec.nav_date,
                    confirm_date=rec.nav_date,
                    amount_cents=0,
                    shares_1e2=bonus_shares_1e2,
                    remaining_shares_1e2=bonus_shares_1e2,
                    nav_1e4=rec.nav_1e4,
                    status="CONFIRMED",
                )
            )
            added += 1
    return added


async def sync_single_fund_nav(
    db: AsyncSession,
    fund_code: str,
    fetcher: NavFetcher | None = None,
) -> int:
    """Fetch and upsert recent NAV history for a single fund code."""
    nav_fetcher = fetcher or NavFetcher()
    recs = await nav_fetcher.fetch_recent(fund_code, page_size=10)
    if not recs:
        latest = await nav_fetcher.fetch_latest(fund_code)
        recs = [latest] if latest is not None else []
    if not recs:
        return 0
    await _upsert_nav_records(db, recs, datetime.now(UTC))
    await apply_reinvested_dividends(db, recs)
    await db.commit()
    return len(recs)


async def sync_active_fund_navs(
    db: AsyncSession,
    fetcher: NavFetcher | None = None,
) -> NavSyncResult:
    """Fetch latest NAVs for all ACTIVE or held fund codes and upsert into invest_nav_history."""
    held_exists = exists(
        select(1).where(
            InvestLot.fund_id == InvestFund.id,
            or_(
                (InvestLot.status == "CONFIRMED") & (InvestLot.remaining_shares_1e2 > 0),
                InvestLot.status.in_(("PENDING_BUY", "DEDUCTED")),
            ),
        )
    )
    codes = list(
        (
            await db.scalars(
                select(InvestFund.fund_code)
                .where(or_(InvestFund.status == "ACTIVE", held_exists))
                .distinct()
            )
        ).all()
    )
    if not codes:
        return NavSyncResult(total_funds=0, synced_count=0, failed_codes=())

    nav_fetcher = fetcher or NavFetcher()
    sem = asyncio.Semaphore(4)

    async def _fetch_one(code: str) -> tuple[str, list[NavRecord]]:
        async with sem:
            try:
                recs = await nav_fetcher.fetch_recent(code, page_size=10)
                if not recs:
                    latest = await nav_fetcher.fetch_latest(code)
                    recs = [latest] if latest is not None else []
                return code, recs
            except Exception as exc:
                logger.warning("Failed to fetch NAV for fund %s: %s", code, exc)
                return code, []

    results = await asyncio.gather(*(_fetch_one(c) for c in codes))
    now_utc = datetime.now(UTC)
    synced = 0
    failed: list[str] = []

    all_recs: list[NavRecord] = []
    for code, recs in results:
        if not recs:
            failed.append(code)
            continue
        await _upsert_nav_records(db, recs, now_utc)
        all_recs.extend(recs)
        synced += 1

    if all_recs:
        await apply_reinvested_dividends(db, all_recs)
    if synced > 0:
        await db.commit()

    return NavSyncResult(total_funds=len(codes), synced_count=synced, failed_codes=tuple(failed))


def _add_trading_days(start: date, days: int) -> date:
    cur = start
    for _ in range(max(1, days)):
        cur = next_trading_day(cur + timedelta(days=1))
    return cur


async def settle_pending_lots(
    db: AsyncSession,
    user_id: int | None = None,
    as_of_date: date | None = None,
) -> LotSettleResult:
    """Settle PENDING_BUY/DEDUCTED and PENDING_SELL lots once NAV & confirm_date arrive."""
    effective_today = as_of_date or datetime.now(SHANGHAI_TZ).date()
    stmt = (
        select(InvestLot, InvestFund)
        .join(InvestFund, InvestLot.fund_id == InvestFund.id)
        .where(InvestLot.status.in_(("PENDING_BUY", "DEDUCTED", "PENDING_SELL")))
        .order_by(InvestLot.trade_date.asc(), InvestLot.id.asc())
        .with_for_update(of=InvestLot)
    )
    if user_id is not None:
        stmt = stmt.where(InvestLot.user_id == user_id)

    rows = (await db.execute(stmt)).all()
    if not rows:
        return LotSettleResult(settled_buy_count=0, settled_sell_count=0)

    needed_pairs = {(fund.fund_code, lot.trade_date) for lot, fund in rows}
    nav_rows = (
        await db.execute(
            select(
                InvestNavHistory.fund_code,
                InvestNavHistory.nav_date,
                InvestNavHistory.nav_1e4,
            ).where(
                InvestNavHistory.fund_code.in_(list({c for c, _ in needed_pairs})),
                InvestNavHistory.nav_date.in_(list({d for _, d in needed_pairs})),
            )
        )
    ).all()
    nav_map: dict[tuple[str, date], int] = {
        (code, d): int(nav_1e4) for code, d, nav_1e4 in nav_rows
    }

    settled_buy = 0
    settled_sell = 0

    for lot, fund in rows:
        nav_1e4 = nav_map.get((fund.fund_code, lot.trade_date))
        if nav_1e4 is None or nav_1e4 <= 0:
            continue
        expected_confirm = _add_trading_days(lot.trade_date, fund.settle_days)
        if effective_today < expected_confirm:
            continue

        if lot.status in ("PENDING_BUY", "DEDUCTED"):
            denom = 10000 + fund.buy_fee_bp
            net_cents = (lot.amount_cents * 10000 + denom // 2) // denom
            shares_1e2 = (net_cents * 10000 + nav_1e4 // 2) // nav_1e4
            lot.shares_1e2 = shares_1e2
            lot.remaining_shares_1e2 = shares_1e2
            lot.nav_1e4 = nav_1e4
            lot.confirm_date = expected_confirm
            lot.status = "CONFIRMED"
            settled_buy += 1
        elif lot.status == "PENDING_SELL":
            sell_shares_rem = (lot.amount_cents * 10000) // nav_1e4
            fifo_lots = (
                await db.scalars(
                    select(InvestLot)
                    .where(
                        InvestLot.user_id == lot.user_id,
                        InvestLot.fund_id == lot.fund_id,
                        InvestLot.status == "CONFIRMED",
                        InvestLot.remaining_shares_1e2 > 0,
                    )
                    .order_by(InvestLot.trade_date.asc(), InvestLot.id.asc())
                )
            ).all()
            for src_lot in fifo_lots:
                if sell_shares_rem <= 0:
                    break
                take = min(src_lot.remaining_shares_1e2, sell_shares_rem)
                src_lot.remaining_shares_1e2 -= take
                sell_shares_rem -= take

            lot.shares_1e2 = (lot.amount_cents * 10000) // nav_1e4
            lot.remaining_shares_1e2 = 0
            lot.nav_1e4 = nav_1e4
            lot.confirm_date = expected_confirm
            lot.status = "SETTLED_SELL"
            settled_sell += 1

    if settled_buy > 0 or settled_sell > 0:
        await db.commit()

    return LotSettleResult(settled_buy_count=settled_buy, settled_sell_count=settled_sell)
