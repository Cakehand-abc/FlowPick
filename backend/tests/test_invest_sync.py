"""Phase 5B tests: CN trading calendar, DCA prebooking, webhook circuit-breaker, NAV settle."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.core.security import create_access_token
from app.models.invest import InvestDcaSchedule, InvestFund, InvestLot
from app.models.user import User
from app.services.invest import ValuationProvider, seed_default_invest_portfolio
from app.services.invest.calendar import is_cn_trading_day, next_trading_day
from app.services.invest.dca_sync import handle_dca_webhook, run_dca_prebooking
from app.services.invest.nav_sync import (
    NavFetcher,
    NavRecord,
    settle_pending_lots,
    sync_active_fund_navs,
)

SHANGHAI_TZ = timezone(timedelta(hours=8))


def test_cn_trading_calendar_holidays_and_rollover() -> None:
    """Weekends & 2026 statutory holidays are closed and roll forward to next trading day."""
    # 2026-01-01 (Thu) & 2026-01-02 (Fri) New Year, 01-03/04 weekend -> 2026-01-05 (Mon)
    assert is_cn_trading_day(date(2026, 1, 1)) is False
    assert is_cn_trading_day(date(2026, 1, 3)) is False
    assert is_cn_trading_day(date(2026, 1, 5)) is True
    assert next_trading_day(date(2026, 1, 1)) == date(2026, 1, 5)


@pytest.mark.asyncio
async def test_dca_prebooking_idempotent_and_holiday_rollover(db_session) -> None:
    """Monthly schedule on 2026-01-01 rolls to 2026-01-05 and prebooks idempotently."""
    user = User(username="dca-user", password_hash="hashed", display_name="DCA User")
    db_session.add(user)
    await db_session.flush()
    await seed_default_invest_portfolio(db_session, user.id)

    sp500 = await db_session.scalar(
        select(InvestFund).where(InvestFund.user_id == user.id, InvestFund.fund_code == "017641")
    )
    assert sp500 is not None
    db_session.add(
        InvestDcaSchedule(
            user_id=user.id,
            fund_id=sp500.id,
            amount_cents=1000,
            frequency="MONTHLY_DAYS",
            schedule_days=[1],
            match_keyword="标普500",
            is_active=True,
        )
    )
    await db_session.commit()

    # Holiday 2026-01-01 -> skipped
    res_holiday = await run_dca_prebooking(db_session, date(2026, 1, 1), user_id=user.id)
    assert res_holiday.skipped is True
    assert res_holiday.created_count == 0

    # Rolled over to 2026-01-05 -> created 1, second run idempotent
    res1 = await run_dca_prebooking(db_session, date(2026, 1, 5), user_id=user.id)
    res2 = await run_dca_prebooking(db_session, date(2026, 1, 5), user_id=user.id)
    assert res1.created_count == 1
    assert res2.created_count == 0
    assert res2.skipped_existing_count == 1


@pytest.mark.asyncio
async def test_dca_webhook_failed_and_success_idempotent(db_session) -> None:
    """DCA_FAILED flips PENDING_BUY to FAILED; DCA_SUCCESS -> DEDUCTED."""
    user = User(username="webhook-user", password_hash="hashed", display_name="Webhook User")
    db_session.add(user)
    await db_session.flush()
    await seed_default_invest_portfolio(db_session, user.id)

    sp500 = await db_session.scalar(
        select(InvestFund).where(InvestFund.user_id == user.id, InvestFund.fund_code == "017641")
    )
    assert sp500 is not None
    lot = InvestLot(
        user_id=user.id,
        fund_id=sp500.id,
        source="DCA_AUTO",
        trade_date=date(2026, 3, 2),
        amount_cents=1000,
        shares_1e2=0,
        remaining_shares_1e2=0,
        status="PENDING_BUY",
    )
    db_session.add(lot)
    await db_session.commit()

    occ = datetime(2026, 3, 2, 16, 0, tzinfo=SHANGHAI_TZ)
    fail_res = await handle_dca_webhook(
        db_session,
        user_id=user.id,
        event_type="DCA_FAILED",
        raw_text="招商银行提醒：您定投的摩根标普500指数(QDII)A因余额不足扣款失败",
        occurred_at=occ,
    )
    assert fail_res.matched is True
    assert fail_res.new_status == "FAILED"
    assert fail_res.alert_title is not None

    state = await ValuationProvider().load_portfolio_state(
        db_session, user.id, as_of_date=date(2026, 3, 2)
    )
    assert state.total_aum_cents == 0

    # Idempotent SUCCESS flip
    ok_res = await handle_dca_webhook(
        db_session,
        user_id=user.id,
        event_type="DCA_SUCCESS",
        raw_text="招商银行定投成功",
        occurred_at=occ,
        fund_code="017641",
    )
    assert ok_res.matched is True
    assert ok_res.new_status == "DEDUCTED"


@pytest.mark.asyncio
async def test_nav_sync_and_integer_exact_settlement_with_fifo_sell(db_session) -> None:
    """Outer-fee integer settlement (1000 cents, 12bp, nav 12345) + QDII T+2 + FIFO sell."""
    user = User(username="settle-user", password_hash="hashed", display_name="Settle User")
    db_session.add(user)
    await db_session.flush()
    await seed_default_invest_portfolio(db_session, user.id)

    sp500 = await db_session.scalar(
        select(InvestFund).where(InvestFund.user_id == user.id, InvestFund.fund_code == "017641")
    )
    assert sp500 is not None

    # Existing confirmed lot + pending buy + pending sell
    confirmed_lot = InvestLot(
        user_id=user.id,
        fund_id=sp500.id,
        source="MANUAL",
        trade_date=date(2026, 1, 10),
        amount_cents=10000,
        shares_1e2=10000,
        remaining_shares_1e2=10000,
        nav_1e4=10000,
        status="CONFIRMED",
    )
    pending_buy = InvestLot(
        user_id=user.id,
        fund_id=sp500.id,
        source="DCA_AUTO",
        trade_date=date(2026, 3, 2),
        amount_cents=1000,
        shares_1e2=0,
        remaining_shares_1e2=0,
        status="PENDING_BUY",
    )
    pending_sell = InvestLot(
        user_id=user.id,
        fund_id=sp500.id,
        source="MANUAL",
        trade_date=date(2026, 3, 2),
        amount_cents=5000,
        shares_1e2=0,
        remaining_shares_1e2=0,
        status="PENDING_SELL",
    )
    db_session.add_all([confirmed_lot, pending_buy, pending_sell])
    await db_session.commit()

    class _MockFetcher(NavFetcher):
        async def fetch_recent(self, fund_code: str, page_size: int = 10) -> list[NavRecord]:
            return [NavRecord(fund_code=fund_code, nav_date=date(2026, 3, 2), nav_1e4=12345)]

    sync_res = await sync_active_fund_navs(db_session, fetcher=_MockFetcher())
    assert sync_res.synced_count == 7
    assert sync_res.failed_codes == ()

    settle_res = await settle_pending_lots(db_session, user_id=user.id)
    assert settle_res.settled_buy_count == 1
    assert settle_res.settled_sell_count == 1

    await db_session.refresh(pending_buy)
    await db_session.refresh(confirmed_lot)
    # denom=10012; net_cents = (1000*10000 + 5006)//10012 = 999
    # shares_1e2 = (999*10000 + 6172)//12345 = 809
    assert pending_buy.status == "CONFIRMED"
    assert pending_buy.shares_1e2 == 809
    assert pending_buy.nav_1e4 == 12345

    # sell_shares_1e2 = (5000 * 10000) // 12345 = 4050 -> remaining = 10000 - 4050 = 5950
    assert confirmed_lot.remaining_shares_1e2 == 5950


@pytest.mark.asyncio
async def test_invest_api_auth_and_cross_user_isolation(
    async_client: AsyncClient, db_session
) -> None:
    """Invest endpoints require auth and isolate DCA schedules by user."""
    unauth = await async_client.get("/api/v1/invest/dca-schedules")
    assert unauth.status_code == 401

    user_a = User(username="inv_a", password_hash="hashed", display_name="A")
    user_b = User(username="inv_b", password_hash="hashed", display_name="B")
    db_session.add_all([user_a, user_b])
    await db_session.flush()
    await seed_default_invest_portfolio(db_session, user_a.id)
    await db_session.commit()

    tok_a = create_access_token(str(user_a.id))
    tok_b = create_access_token(str(user_b.id))
    fund_a = await db_session.scalar(
        select(InvestFund).where(InvestFund.user_id == user_a.id, InvestFund.fund_code == "017641")
    )
    assert fund_a is not None

    create_resp = await async_client.post(
        "/api/v1/invest/dca-schedules",
        headers={"Authorization": f"Bearer {tok_a}"},
        json={
            "fund_id": fund_a.id,
            "amount_cents": 1000,
            "frequency": "TRADING_DAILY",
            "schedule_days": [],
            "match_keyword": "标普500",
        },
    )
    assert create_resp.status_code == 201
    sched_id = create_resp.json()["id"]

    # User B cannot see or delete User A's schedule
    list_b = await async_client.get(
        "/api/v1/invest/dca-schedules",
        headers={"Authorization": f"Bearer {tok_b}"},
    )
    assert list_b.status_code == 200
    assert list_b.json() == []

    del_b = await async_client.delete(
        f"/api/v1/invest/dca-schedules/{sched_id}",
        headers={"Authorization": f"Bearer {tok_b}"},
    )
    assert del_b.status_code == 404


@pytest.mark.asyncio
async def test_dca_schedule_omit_match_keyword_no_500(
    async_client: AsyncClient, db_session
) -> None:
    """Omitting match_keyword defaults to empty string and returns 201."""
    user = User(username="kw_user", password_hash="hashed", display_name="KW")
    db_session.add(user)
    await db_session.flush()
    await seed_default_invest_portfolio(db_session, user.id)
    await db_session.commit()

    fund = await db_session.scalar(
        select(InvestFund).where(InvestFund.user_id == user.id, InvestFund.fund_code == "017641")
    )
    assert fund is not None
    tok = create_access_token(str(user.id))

    resp = await async_client.post(
        "/api/v1/invest/dca-schedules",
        headers={"Authorization": f"Bearer {tok}"},
        json={
            "fund_id": fund.id,
            "amount_cents": 1000,
            "frequency": "TRADING_DAILY",
            "schedule_days": [],
        },
    )
    assert resp.status_code == 201
    assert resp.json()["match_keyword"] == ""


@pytest.mark.asyncio
async def test_dca_webhook_auto_prebooks_today_without_touching_yesterday(db_session) -> None:
    """Webhook on trading day auto-prebooks today's lot and flips it instead of yesterday's."""
    user = User(username="early_sms", password_hash="hashed", display_name="Early")
    db_session.add(user)
    await db_session.flush()
    await seed_default_invest_portfolio(db_session, user.id)

    sp500 = await db_session.scalar(
        select(InvestFund).where(InvestFund.user_id == user.id, InvestFund.fund_code == "017641")
    )
    assert sp500 is not None
    db_session.add(
        InvestDcaSchedule(
            user_id=user.id,
            fund_id=sp500.id,
            amount_cents=1000,
            frequency="TRADING_DAILY",
            schedule_days=[],
            match_keyword="标普500",
            is_active=True,
        )
    )
    yesterday_lot = InvestLot(
        user_id=user.id,
        fund_id=sp500.id,
        source="DCA_AUTO",
        trade_date=date(2026, 3, 2),
        amount_cents=1000,
        shares_1e2=0,
        remaining_shares_1e2=0,
        status="DEDUCTED",
    )
    db_session.add(yesterday_lot)
    await db_session.commit()

    # 2026-03-03 08:45 Shanghai (before any cron): webhook arrives
    occ = datetime(2026, 3, 3, 8, 45, tzinfo=SHANGHAI_TZ)
    res = await handle_dca_webhook(
        db_session,
        user_id=user.id,
        event_type="DCA_FAILED",
        raw_text="招商银行标普500定投扣款失败",
        occurred_at=occ,
    )
    assert res.matched is True
    assert res.new_status == "FAILED"
    assert res.lot_id != yesterday_lot.id

    await db_session.refresh(yesterday_lot)
    assert yesterday_lot.status == "DEDUCTED"


@pytest.mark.asyncio
async def test_nav_sync_fetch_recent_backfills_multi_day_pending_lots(db_session) -> None:
    """fetch_recent upserts multi-day NAVs so a 2-day-old PENDING_BUY settles in one sync."""
    user = User(username="backfill_u", password_hash="hashed", display_name="Backfill")
    db_session.add(user)
    await db_session.flush()
    await seed_default_invest_portfolio(db_session, user.id)

    sp500 = await db_session.scalar(
        select(InvestFund).where(InvestFund.user_id == user.id, InvestFund.fund_code == "017641")
    )
    assert sp500 is not None
    old_pending = InvestLot(
        user_id=user.id,
        fund_id=sp500.id,
        source="DCA_AUTO",
        trade_date=date(2026, 3, 2),
        amount_cents=1000,
        shares_1e2=0,
        remaining_shares_1e2=0,
        status="PENDING_BUY",
    )
    db_session.add(old_pending)
    await db_session.commit()

    class _MultiDayFetcher(NavFetcher):
        async def fetch_recent(self, fund_code: str, page_size: int = 10) -> list[NavRecord]:
            return [
                NavRecord(fund_code=fund_code, nav_date=date(2026, 3, 4), nav_1e4=10500),
                NavRecord(fund_code=fund_code, nav_date=date(2026, 3, 2), nav_1e4=10000),
            ]

    await sync_active_fund_navs(db_session, fetcher=_MultiDayFetcher())
    settle_res = await settle_pending_lots(db_session, user_id=user.id)
    assert settle_res.settled_buy_count == 1
    await db_session.refresh(old_pending)
    assert old_pending.status == "CONFIRMED"
    assert old_pending.nav_1e4 == 10000
    assert old_pending.confirm_date == date(2026, 3, 2) + timedelta(days=sp500.settle_days)


@pytest.mark.asyncio
async def test_biweekly_dca_schedule_holiday_rollover_and_idempotency(db_session) -> None:
    """BIWEEKLY schedule rolls anchor 2026-01-01 -> 2026-01-05 and prebooks 2026-01-15 once."""
    user = User(username="biweekly_u", password_hash="hashed", display_name="BW")
    db_session.add(user)
    await db_session.flush()
    await seed_default_invest_portfolio(db_session, user.id)

    csi = await db_session.scalar(
        select(InvestFund).where(InvestFund.user_id == user.id, InvestFund.fund_code == "000311")
    )
    assert csi is not None
    sched = InvestDcaSchedule(
        user_id=user.id,
        fund_id=csi.id,
        amount_cents=25_000,
        frequency="BIWEEKLY",
        anchor_date=date(2026, 1, 1),
        schedule_days=[],
        match_keyword="沪深300",
        is_active=True,
    )
    db_session.add(sched)
    await db_session.commit()

    # Anchor 2026-01-01 holiday rolls to 2026-01-05
    r0 = await run_dca_prebooking(db_session, date(2026, 1, 5), user_id=user.id)
    assert r0.created_count == 1

    # Non-biweekly trading day 2026-01-08 -> skipped
    r_mid = await run_dca_prebooking(db_session, date(2026, 1, 8), user_id=user.id)
    assert r_mid.created_count == 0

    # Next biweekly date 2026-01-15 -> created once, repeat idempotent
    r1 = await run_dca_prebooking(db_session, date(2026, 1, 15), user_id=user.id)
    r2 = await run_dca_prebooking(db_session, date(2026, 1, 15), user_id=user.id)
    assert r1.created_count == 1
    assert r2.created_count == 0
    assert r2.skipped_existing_count == 1


@pytest.mark.asyncio
async def test_qdii_us_holiday_skip_and_rollover(db_session) -> None:
    """US Thanksgiving (2026-11-26) skips US QDII prebooking & rolls schedule to 2026-11-27."""
    user = User(username="us_hol_u", password_hash="hashed", display_name="US")
    db_session.add(user)
    await db_session.flush()
    await seed_default_invest_portfolio(db_session, user.id)

    sp500 = await db_session.scalar(
        select(InvestFund).where(InvestFund.user_id == user.id, InvestFund.fund_code == "017641")
    )
    csi = await db_session.scalar(
        select(InvestFund).where(InvestFund.user_id == user.id, InvestFund.fund_code == "000311")
    )
    assert sp500 is not None and csi is not None

    db_session.add_all(
        [
            InvestDcaSchedule(
                user_id=user.id,
                fund_id=sp500.id,
                amount_cents=1_000,
                frequency="BIWEEKLY",
                anchor_date=date(2026, 11, 26),
                schedule_days=[],
                match_keyword="标普500",
                is_active=True,
            ),
            InvestDcaSchedule(
                user_id=user.id,
                fund_id=csi.id,
                amount_cents=10_000,
                frequency="BIWEEKLY",
                anchor_date=date(2026, 11, 26),
                schedule_days=[],
                match_keyword="沪深300",
                is_active=True,
            ),
        ]
    )
    await db_session.commit()

    # Thanksgiving 2026-11-26: A-share CSI300 prebooks, US SP500 skips
    r_thx = await run_dca_prebooking(db_session, date(2026, 11, 26), user_id=user.id)
    assert r_thx.created_count == 1
    lots_thx = (
        await db_session.scalars(select(InvestLot).where(InvestLot.user_id == user.id))
    ).all()
    assert len(lots_thx) == 1
    assert lots_thx[0].fund_id == csi.id

    # Next joint day 2026-11-27: SP500 rolls over and prebooks
    r_fri = await run_dca_prebooking(db_session, date(2026, 11, 27), user_id=user.id)
    assert r_fri.created_count == 1
    lots_all = (
        await db_session.scalars(
            select(InvestLot)
            .where(InvestLot.user_id == user.id)
            .order_by(InvestLot.id.asc())
        )
    ).all()
    assert len(lots_all) == 2
    assert lots_all[1].fund_id == sp500.id
    assert lots_all[1].trade_date == date(2026, 11, 27)


@pytest.mark.asyncio
async def test_dca_prebook_deducts_and_failed_webhook_refunds_zhaozhaobao(db_session) -> None:
    """DCA prebooking deducts 朝朝宝 once idempotently, and DCA_FAILED refunds it."""
    from datetime import UTC, datetime

    from app.models.account import Account

    user = User(username="dca_bal_u", password_hash="hashed", display_name="DCA Balance")
    db_session.add(user)
    await db_session.flush()
    await seed_default_invest_portfolio(db_session, user.id)

    zzb = Account(user_id=user.id, name="朝朝宝", type="other", balance_cents=50_000)
    db_session.add(zzb)
    sp500 = await db_session.scalar(
        select(InvestFund).where(InvestFund.user_id == user.id, InvestFund.fund_code == "017641")
    )
    assert sp500 is not None
    sched = InvestDcaSchedule(
        user_id=user.id,
        fund_id=sp500.id,
        amount_cents=1_000,
        frequency="TRADING_DAILY",
        schedule_days=[],
        match_keyword="标普500",
        is_active=True,
    )
    db_session.add(sched)
    await db_session.commit()

    # Prebook once -> deducts 1000 cents (10.00)
    res1 = await run_dca_prebooking(db_session, date(2026, 12, 10), user_id=user.id)
    assert res1.created_count == 1
    await db_session.refresh(zzb)
    assert zzb.balance_cents == 49_000

    # Repeat prebooking same day -> idempotent, no second deduction
    res2 = await run_dca_prebooking(db_session, date(2026, 12, 10), user_id=user.id)
    assert res2.created_count == 0
    await db_session.refresh(zzb)
    assert zzb.balance_cents == 49_000

    # Webhook DCA_FAILED -> refunds 1000 cents back to 朝朝宝
    wh = await handle_dca_webhook(
        db_session,
        user_id=user.id,
        event_type="DCA_FAILED",
        raw_text="摩根标普500 定投扣款失败",
        occurred_at=datetime(2026, 12, 10, 8, 0, tzinfo=UTC),
        fund_code="017641",
    )
    assert wh.matched is True
    assert wh.new_status == "FAILED"
    await db_session.refresh(zzb)
    assert zzb.balance_cents == 50_000


@pytest.mark.asyncio
async def test_cash_dividend_skips_share_reinvest_and_nanfang_dca_deducts_debit_card(
    db_session,
) -> None:
    """CASH dividend funds skip share minting; 南方基金 DCA deducts 储蓄卡 rather than 朝朝宝."""
    from app.models.account import Account
    from app.services.invest.nav_sync import NavRecord, apply_reinvested_dividends

    user = User(username="div_dca_u", password_hash="hashed", display_name="DivDCA")
    db_session.add(user)
    await db_session.flush()
    await seed_default_invest_portfolio(db_session, user.id)

    zzb = Account(user_id=user.id, name="朝朝宝", type="other", balance_cents=50_000)
    chk = Account(
        user_id=user.id, name="储蓄卡", type="bank", card_last4="0453", balance_cents=50_000
    )
    db_session.add_all([zzb, chk])

    div_fund = await db_session.scalar(
        select(InvestFund).where(InvestFund.user_id == user.id, InvestFund.fund_code == "020602")
    )
    assert div_fund is not None
    div_fund.dividend_mode = "CASH"
    db_session.add(
        InvestLot(
            user_id=user.id,
            fund_id=div_fund.id,
            source="CALIBRATION",
            trade_date=date(2026, 12, 1),
            confirm_date=date(2026, 12, 2),
            amount_cents=10_000,
            shares_1e2=10_000,
            remaining_shares_1e2=10_000,
            nav_1e4=10_000,
            status="CONFIRMED",
        )
    )

    nf_fund = InvestFund(
        user_id=user.id,
        group_id=div_fund.group_id,
        account_id="南方基金",
        fund_code="021000",
        fund_name="南方纳斯达克100指数发起(QDII)I",
        status="ACTIVE",
    )
    db_session.add(nf_fund)
    await db_session.flush()
    db_session.add(
        InvestDcaSchedule(
            user_id=user.id,
            fund_id=nf_fund.id,
            amount_cents=1_000,
            frequency="TRADING_DAILY",
            schedule_days=[],
            match_keyword="南方纳斯达克",
            is_active=True,
        )
    )
    await db_session.commit()

    # Cash dividend fund does not mint bonus shares; it records a negative cost-offset lot
    added = await apply_reinvested_dividends(
        db_session,
        [
            NavRecord(
                fund_code="020602",
                nav_date=date(2026, 12, 14),
                nav_1e4=10_000,
                dividend_per_share_1e4=500,
            )
        ],
    )
    assert added == 1
    div_offset_lot = await db_session.scalar(
        select(InvestLot).where(
            InvestLot.user_id == user.id,
            InvestLot.fund_id == div_fund.id,
            InvestLot.shares_1e2 == 0,
            InvestLot.amount_cents < 0,
        )
    )
    assert div_offset_lot is not None and div_offset_lot.amount_cents == -500

    # 南方基金 DCA prebook deducts 储蓄卡 instead of 朝朝宝
    res = await run_dca_prebooking(db_session, date(2026, 12, 14), user_id=user.id)
    assert res.created_count == 1
    await db_session.refresh(chk)
    await db_session.refresh(zzb)
    assert chk.balance_cents == 49_000
    assert zzb.balance_cents == 50_000

    # Held LEGACY_HOLD fund (005623 with confirmed shares > 0) still syncs NAV
    from app.services.invest.nav_sync import sync_active_fund_navs

    bond_fund = await db_session.scalar(
        select(InvestFund).where(InvestFund.user_id == user.id, InvestFund.fund_code == "005623")
    )
    assert bond_fund is not None
    bond_fund.status = "LEGACY_HOLD"
    db_session.add(
        InvestLot(
            user_id=user.id,
            fund_id=bond_fund.id,
            source="CALIBRATION",
            trade_date=date(2026, 12, 1),
            confirm_date=date(2026, 12, 2),
            amount_cents=10_000,
            shares_1e2=9720,
            remaining_shares_1e2=9720,
            nav_1e4=10288,
            status="CONFIRMED",
        )
    )
    await db_session.commit()

    class _FakeNavFetcher:
        async def fetch_recent(self, code: str, page_size: int = 10):
            return [NavRecord(fund_code=code, nav_date=date(2026, 12, 14), nav_1e4=10301)]

        async def fetch_latest(self, code: str):
            return None

    sync_res = await sync_active_fund_navs(db_session, fetcher=_FakeNavFetcher())  # type: ignore[arg-type]
    assert sync_res.synced_count >= 1
