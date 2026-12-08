"""Comprehensive verification matrix tests for Modules A, B, C, and D."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.constants import SHANGHAI_TZ
from app.core.security import create_access_token
from app.models.account import Account
from app.models.category import Category
from app.models.invest import InvestDcaSchedule, InvestFund, InvestLot, InvestNavHistory
from app.models.ledger import Ledger
from app.models.transaction import Transaction
from app.models.user import User
from app.services import email_parser
from app.services.invest.dca_sync import handle_dca_webhook, run_dca_prebooking
from app.services.invest.nav_sync import (
    NavFetcher,
    NavRecord,
    settle_pending_lots,
    sync_active_fund_navs,
)
from app.services.invest.seed import seed_default_invest_portfolio
from app.services.invest.valuation import ValuationProvider


@pytest.mark.asyncio
async def test_module_a_valuation_and_daily_pnl(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """A-01..A-06: calibration shares, daily PnL (A-share + T+2 QDII), pending exclusion, legacy."""
    user = User(username="mat_a", password_hash="hashed", display_name="MA")
    db_session.add(user)
    await db_session.flush()
    await seed_default_invest_portfolio(db_session, user.id)

    sp500 = await db_session.scalar(
        select(InvestFund).where(InvestFund.user_id == user.id, InvestFund.fund_code == "017641")
    )
    csi = await db_session.scalar(
        select(InvestFund).where(InvestFund.user_id == user.id, InvestFund.fund_code == "000311")
    )
    gold = await db_session.scalar(
        select(InvestFund).where(InvestFund.user_id == user.id, InvestFund.fund_code == "008701")
    )
    bond = await db_session.scalar(
        select(InvestFund).where(InvestFund.user_id == user.id, InvestFund.fund_code == "005623")
    )
    assert sp500 and csi and gold and bond

    # Legacy fund (A-06)
    legacy = InvestFund(
        user_id=user.id,
        group_id=None,
        fund_code="999001",
        fund_name="遗留隔离基金A",
        status="LEGACY_HOLD",
    )
    db_session.add(legacy)
    await db_session.flush()

    # NAV history: CSI300 fetched yesterday; SP500 QDII fetched today; Bond fetched 3 days ago
    now_sh = datetime.now(SHANGHAI_TZ)
    today = now_sh.date()
    yesterday = today - timedelta(days=1)
    stale_latest = yesterday - timedelta(days=2)
    stale_prev = yesterday - timedelta(days=3)
    dt_today = now_sh
    dt_yesterday = now_sh - timedelta(days=1)
    dt_stale = now_sh - timedelta(days=3)
    db_session.add_all(
        [
            InvestNavHistory(
                fund_code="000311", nav_date=stale_latest, nav_1e4=10000, fetched_at=dt_yesterday
            ),
            InvestNavHistory(
                fund_code="000311", nav_date=yesterday, nav_1e4=10200, fetched_at=dt_yesterday
            ),
            InvestNavHistory(
                fund_code="017641", nav_date=stale_prev, nav_1e4=15000, fetched_at=dt_stale
            ),
            InvestNavHistory(
                fund_code="017641", nav_date=stale_latest, nav_1e4=15300, fetched_at=dt_today
            ),
            InvestNavHistory(
                fund_code="005623", nav_date=stale_prev, nav_1e4=10000, fetched_at=dt_stale
            ),
            InvestNavHistory(
                fund_code="005623", nav_date=stale_latest, nav_1e4=10100, fetched_at=dt_stale
            ),
            InvestNavHistory(
                fund_code="999001", nav_date=stale_latest, nav_1e4=10000, fetched_at=dt_yesterday
            ),
            InvestNavHistory(
                fund_code="999001", nav_date=yesterday, nav_1e4=11000, fetched_at=dt_yesterday
            ),
        ]
    )
    await db_session.commit()

    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}

    # A-01: Calibrate CSI300 by amount + cost (299.49 value -> 300.00 cost)
    cal = await async_client.post(
        "/api/v1/invest/reconcile/commit",
        headers=headers,
        json={
            "items": [
                {
                    "fund_id": csi.id,
                    "actual_value_cents": 29949,
                    "actual_cost_cents": 30000,
                }
            ]
        },
    )
    assert cal.status_code == 200

    # Confirmed SP500 (100 shares) + PENDING_BUY (10.00) must NOT count pending buy into daily PnL
    db_session.add_all(
        [
            InvestLot(
                user_id=user.id,
                fund_id=sp500.id,
                source="CALIBRATION",
                trade_date=date(2026, 12, 1),
                confirm_date=date(2026, 12, 3),
                amount_cents=15000,
                shares_1e2=10000,
                remaining_shares_1e2=10000,
                nav_1e4=15000,
                status="CONFIRMED",
            ),
            InvestLot(
                user_id=user.id,
                fund_id=sp500.id,
                source="DCA_AUTO",
                trade_date=date(2026, 12, 4),
                amount_cents=1000,
                shares_1e2=0,
                remaining_shares_1e2=0,
                status="PENDING_BUY",
            ),
            InvestLot(
                user_id=user.id,
                fund_id=legacy.id,
                source="CALIBRATION",
                trade_date=date(2026, 12, 1),
                confirm_date=date(2026, 12, 2),
                amount_cents=10000,
                shares_1e2=10000,
                remaining_shares_1e2=10000,
                nav_1e4=10000,
                status="CONFIRMED",
            ),
        ]
    )
    await db_session.commit()

    ov_resp = await async_client.get("/api/v1/invest/overview", headers=headers)
    assert ov_resp.status_code == 200
    ov = ov_resp.json()
    by_code = {f["fund_code"]: f for f in ov["funds"]}

    # A-02: CSI300 daily return +2.00% (200 bp), discovered yesterday -> 昨日收益
    csi_out = by_code["000311"]
    assert abs(csi_out["effective_value_cents"] - 29949) <= 1
    assert csi_out["daily_return_bp"] == 200
    assert csi_out["daily_pnl_cents"] > 0
    assert csi_out["daily_pnl_is_today"] is False
    assert csi_out["latest_nav_date"] == yesterday.isoformat()

    # A-03 & A-04: SP500 QDII NAV discovered today -> 今日收益 (+300 cents)
    sp_out = by_code["017641"]
    assert sp_out["latest_nav_date"] == stale_latest.isoformat()
    assert sp_out["prev_nav_date"] == stale_prev.isoformat()
    assert sp_out["daily_pnl_cents"] == 300
    assert sp_out["daily_return_bp"] == 200
    assert sp_out["daily_pnl_is_today"] is True
    assert ov["total_daily_pnl_is_today"] is True
    assert sp_out["pending_buy_cents"] == 1000
    # Confirmed cost = 15000 (pending_buy 1000 excluded): +300 / 15000 = +2.00% (200 bp)
    assert sp_out["unrealized_pnl_bp"] == 200

    # A-05: Gold has no NAV -> None; Bond fetched 3 days ago -> 0
    assert by_code["008701"]["daily_pnl_cents"] is None
    assert by_code["005623"]["daily_pnl_cents"] == 0
    assert by_code["005623"]["daily_return_bp"] == 0
    assert by_code["005623"]["daily_pnl_is_today"] is False

    # Half-up valuation rounding check (12.31 shares * 1.6303 = 20.068993 -> 2007 cents, not 2006)
    hv = ValuationProvider.compute_fund_valuation(
        fund_id=1,
        group_id=1,
        fund_code="019172",
        fund_name="test",
        annual_fee_bp=60,
        daily_purchase_limit_cents=None,
        free_redemption_days=7,
        status="ACTIVE",
        latest_nav_1e4=16303,
        confirmed_shares_1e2=1231,
        free_shares_1e2=1231,
        pending_buy_cents=2000,
        pending_sell_cents=0,
    )
    assert hv.effective_value_cents == 4007
    assert hv.sellable_free_value_cents == 2007

    # A-06: Total daily PnL excludes LEGACY_HOLD (+10.00 from 999001 ignored)
    assert ov["total_daily_pnl_cents"] == csi_out["daily_pnl_cents"] + sp_out["daily_pnl_cents"]


@pytest.mark.asyncio
async def test_module_b_dca_execution_settlement_webhook_and_edit(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """B-01..B-07: daily/biweekly/monthly rollover, US holiday, NAV settle, failed webhook, edit."""
    user = User(username="mat_b", password_hash="hashed", display_name="MB")
    db_session.add(user)
    await db_session.flush()
    await seed_default_invest_portfolio(db_session, user.id)

    sp500 = await db_session.scalar(
        select(InvestFund).where(InvestFund.user_id == user.id, InvestFund.fund_code == "017641")
    )
    csi = await db_session.scalar(
        select(InvestFund).where(InvestFund.user_id == user.id, InvestFund.fund_code == "000311")
    )
    bond = await db_session.scalar(
        select(InvestFund).where(InvestFund.user_id == user.id, InvestFund.fund_code == "005623")
    )
    assert sp500 and csi and bond

    s_daily = InvestDcaSchedule(
        user_id=user.id,
        fund_id=sp500.id,
        amount_cents=1000,
        frequency="TRADING_DAILY",
        schedule_days=[],
        match_keyword="标普500",
        is_active=True,
    )
    s_biweekly = InvestDcaSchedule(
        user_id=user.id,
        fund_id=csi.id,
        amount_cents=10000,
        frequency="BIWEEKLY",
        anchor_date=date(2026, 12, 17),
        schedule_days=[],
        match_keyword="沪深300",
        is_active=True,
    )
    s_monthly = InvestDcaSchedule(
        user_id=user.id,
        fund_id=bond.id,
        amount_cents=10000,
        frequency="MONTHLY_DAYS",
        schedule_days=[9],
        match_keyword="农发债",
        is_active=True,
    )
    db_session.add_all([s_daily, s_biweekly, s_monthly])
    await db_session.commit()

    # B-01: Daily idempotency on Monday 2026-12-07
    r1 = await run_dca_prebooking(db_session, date(2026, 12, 7), user_id=user.id)
    r2 = await run_dca_prebooking(db_session, date(2026, 12, 7), user_id=user.id)
    assert r1.created_count == 1
    assert r2.created_count == 0 and r2.skipped_existing_count == 1

    # B-02: Non-anchor Thursday 2026-12-10 skips CSI300; anchor 2026-12-17 hits CSI300
    r_10 = await run_dca_prebooking(db_session, date(2026, 12, 10), user_id=user.id)
    assert r_10.created_count == 1  # only daily sp500
    r_17 = await run_dca_prebooking(db_session, date(2026, 12, 17), user_id=user.id)
    assert r_17.created_count == 2  # sp500 + csi300

    # B-07: Edit monthly bond schedule 9 -> 17 via PATCH
    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}
    patch_resp = await async_client.patch(
        f"/api/v1/invest/dca-schedules/{s_monthly.id}",
        headers=headers,
        json={"schedule_days": [17]},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["schedule_days"] == [17]

    # B-03: 2027-01-17 is Sunday -> skips Sunday; 2027-01-18 is MLK Day (US holiday) so
    # bond rolls to 2027-01-18 while US QDII sp500 skips US holiday
    r_sun = await run_dca_prebooking(db_session, date(2027, 1, 17), user_id=user.id)
    assert r_sun.skipped is True and r_sun.created_count == 0
    r_mon = await run_dca_prebooking(db_session, date(2027, 1, 18), user_id=user.id)
    assert r_mon.created_count == 1

    # B-04: US Christmas 2026-12-25 -> SP500 skips while CSI300/bond logic runs normally
    r_xmas = await run_dca_prebooking(db_session, date(2026, 12, 25), user_id=user.id)
    assert r_xmas.created_count == 0  # only sp500 is daily and it's US-closed

    # B-05: T-1 NAV does NOT settle T pending lot; T NAV settles with exact buy_fee_bp
    class _NavMock(NavFetcher):
        def __init__(self, d: date, nav: int) -> None:
            self.d = d
            self.nav = nav

        async def fetch_recent(self, fund_code: str, page_size: int = 10) -> list[NavRecord]:
            return [NavRecord(fund_code=fund_code, nav_date=self.d, nav_1e4=self.nav)]

    await sync_active_fund_navs(db_session, fetcher=_NavMock(date(2026, 12, 4), 10000))
    settle_t_minus_1 = await settle_pending_lots(db_session, user_id=user.id)
    assert settle_t_minus_1.settled_buy_count == 0

    await sync_active_fund_navs(db_session, fetcher=_NavMock(date(2026, 12, 7), 12500))
    settle_same_day = await settle_pending_lots(
        db_session, user_id=user.id, as_of_date=date(2026, 12, 7)
    )
    assert settle_same_day.settled_buy_count == 0
    settle_t = await settle_pending_lots(
        db_session, user_id=user.id, as_of_date=date(2026, 12, 9)
    )
    assert settle_t.settled_buy_count == 1
    lot_1207 = await db_session.scalar(
        select(InvestLot).where(
            InvestLot.user_id == user.id,
            InvestLot.fund_id == sp500.id,
            InvestLot.trade_date == date(2026, 12, 7),
        )
    )
    assert lot_1207 is not None
    assert lot_1207.status == "CONFIRMED"
    denom = 10000 + sp500.buy_fee_bp
    net_cents = (1000 * 10000 + denom // 2) // denom
    assert lot_1207.shares_1e2 == (net_cents * 10000 + 6250) // 12500

    # B-06: Failed DCA webhook updates PENDING_BUY -> FAILED
    wh_res = await handle_dca_webhook(
        db_session,
        user.id,
        event_type="DCA_FAILED",
        raw_text="招商银行定投沪深300扣款失败，余额不足",
        occurred_at=datetime(2026, 12, 17, 10, 0, tzinfo=SHANGHAI_TZ),
        fund_code=None,
    )
    assert wh_res.matched is True and wh_res.new_status == "FAILED"


@pytest.mark.asyncio
async def test_module_c_strategy_rule_boundaries(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """C-01..C-04: take-profit, buy-dip negative boundary, zero-cost safe fallback."""
    user = User(username="mat_c", password_hash="hashed", display_name="MC")
    db_session.add(user)
    await db_session.flush()
    await seed_default_invest_portfolio(db_session, user.id)

    sp500 = await db_session.scalar(
        select(InvestFund).where(InvestFund.user_id == user.id, InvestFund.fund_code == "017641")
    )
    csi = await db_session.scalar(
        select(InvestFund).where(InvestFund.user_id == user.id, InvestFund.fund_code == "000311")
    )
    gold = await db_session.scalar(
        select(InvestFund).where(InvestFund.user_id == user.id, InvestFund.fund_code == "008701")
    )
    assert sp500 and csi and gold

    # SP500: +15.00% exactly; CSI300: -10.00% exactly; Gold: 0 cost
    db_session.add_all(
        [
            InvestNavHistory(fund_code="017641", nav_date=date(2026, 12, 4), nav_1e4=11500),
            InvestNavHistory(fund_code="000311", nav_date=date(2026, 12, 4), nav_1e4=9000),
            InvestLot(
                user_id=user.id,
                fund_id=sp500.id,
                source="CALIBRATION",
                trade_date=date(2026, 11, 1),
                confirm_date=date(2026, 11, 3),
                amount_cents=10000,
                shares_1e2=10000,
                remaining_shares_1e2=10000,
                nav_1e4=10000,
                status="CONFIRMED",
            ),
            InvestLot(
                user_id=user.id,
                fund_id=csi.id,
                source="CALIBRATION",
                trade_date=date(2026, 11, 1),
                confirm_date=date(2026, 11, 3),
                amount_cents=10000,
                shares_1e2=10000,
                remaining_shares_1e2=10000,
                nav_1e4=10000,
                status="CONFIRMED",
            ),
        ]
    )
    await db_session.commit()

    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}
    for body in (
        {
            "fund_id": sp500.id,
            "rule_type": "TAKE_PROFIT",
            "trigger_return_bp": 1500,
            "action_mode": "PERCENT",
            "action_value": 50,
        },
        {
            "fund_id": sp500.id,
            "rule_type": "TAKE_PROFIT",
            "trigger_return_bp": 1600,
            "action_mode": "PERCENT",
            "action_value": 50,
        },
        {
            "fund_id": csi.id,
            "rule_type": "BUY_DIP",
            "trigger_return_bp": 1000,
            "action_mode": "FIXED_CENTS",
            "action_value": 50000,
        },
        {
            "fund_id": gold.id,
            "rule_type": "BUY_DIP",
            "trigger_return_bp": 500,
            "action_mode": "FIXED_CENTS",
            "action_value": 10000,
        },
    ):
        r = await async_client.post("/api/v1/invest/strategy-rules", headers=headers, json=body)
        assert r.status_code == 201

    ov = (await async_client.get("/api/v1/invest/overview", headers=headers)).json()
    rules = ov["strategy_rules"]
    assert rules[0]["triggered"] is True    # C-02: +15.00% >= +15.00%
    assert rules[1]["triggered"] is False   # C-01: +15.00% < +16.00%
    assert rules[2]["triggered"] is True    # C-03: -10.00% <= -10.00%
    assert rules[3]["triggered"] is False   # C-04: zero cost never triggers
    assert rules[3]["current_return_bp"] == 0


@pytest.mark.asyncio
async def test_module_d_self_transfer_and_readable_ai_delete(
    async_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D-01 & D-03: self-transfer ignored; AI delete returns readable date/account/note/amount."""
    monkeypatch.setattr(settings, "OWNER_REAL_NAME", "胡吉涵")
    assert (
        await email_parser.parse_candidate(
            "一卡通账户变动通知",
            "您账户0453于12月03日他行实时转入人民币516.79，余额651.64，付方胡吉涵",
        )
        is None
    )

    user = User(username="mat_d", password_hash="hashed", display_name="MD")
    db_session.add(user)
    await db_session.flush()
    ledger = Ledger(owner_id=user.id, name="日常账本", currency="CNY", is_default=True)
    db_session.add(ledger)
    acc = Account(user_id=user.id, name="微信零钱", type="wechat", balance_cents=0, sort_order=1)
    cat = Category(user_id=user.id, type="income", name="其他收入", icon="other-income")
    db_session.add_all([acc, cat])
    await db_session.flush()

    tx = Transaction(
        client_tx_id=uuid.uuid4(),
        ledger_id=ledger.id,
        user_id=user.id,
        account_id=acc.id,
        category_id=cat.id,
        type="income",
        amount_cents=5900,
        occurred_at=datetime(2026, 12, 6, 22, 30, tzinfo=SHANGHAI_TZ),
        note="退款提醒",
    )
    db_session.add(tx)
    await db_session.commit()

    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}
    exec_resp = await async_client.post(
        "/api/v1/ai-actions/execute",
        headers=headers,
        json={
            "actions": [
                {
                    "action_type": "delete_transaction",
                    "summary": "删除 12-06 微信零钱 · 退款提醒 ¥59.00",
                    "risk_level": "danger",
                    "params": {"tx_id": tx.id},
                }
            ]
        },
    )
    assert exec_resp.status_code == 200
    detail = exec_resp.json()["results"][0]["detail"]
    assert "微信零钱" in detail
    assert "¥59.00" in detail
    assert f"#{tx.id}" not in detail


@pytest.mark.asyncio
async def test_dividend_reinvestment_and_ai_1500_cutoff_and_fees(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """Dividend FHSP adds reinvested shares; AI 15:00 cutoff rolls trade_date; AI sets fees."""
    user = User(username="div_cut_u", password_hash="hashed", display_name="DC")
    db_session.add(user)
    await db_session.flush()
    await seed_default_invest_portfolio(db_session, user.id)

    bond = await db_session.scalar(
        select(InvestFund).where(InvestFund.user_id == user.id, InvestFund.fund_code == "005623")
    )
    assert bond is not None
    db_session.add(
        InvestLot(
            user_id=user.id,
            fund_id=bond.id,
            source="CALIBRATION",
            trade_date=date(2026, 12, 1),
            confirm_date=date(2026, 12, 2),
            amount_cents=10000,
            shares_1e2=10000,
            remaining_shares_1e2=10000,
            nav_1e4=10000,
            status="CONFIRMED",
        )
    )
    await db_session.commit()

    # 1. Dividend reinvestment via FHSP -> 100.00 shares * 0.05 = 5.00 / 1.0000 = +5.00 shares
    class _DivFetcher(NavFetcher):
        async def fetch_recent(self, fund_code: str, page_size: int = 10) -> list[NavRecord]:
            if fund_code == "005623":
                return [
                    NavRecord(
                        fund_code="005623",
                        nav_date=date(2026, 12, 4),
                        nav_1e4=10000,
                        dividend_per_share_1e4=500,
                    )
                ]
            return []

    await sync_active_fund_navs(db_session, fetcher=_DivFetcher())
    await sync_active_fund_navs(db_session, fetcher=_DivFetcher())  # idempotent repeat
    lots_after_div = (
        await db_session.scalars(
            select(InvestLot)
            .where(InvestLot.fund_id == bond.id)
            .order_by(InvestLot.id.asc())
        )
    ).all()
    assert len(lots_after_div) == 2
    assert lots_after_div[1].amount_cents == 0
    assert lots_after_div[1].shares_1e2 == 500

    # 2. AI update_fund fees & create_manual_fund_trade before/after 15:00
    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}
    exec_resp = await async_client.post(
        "/api/v1/ai-actions/execute",
        headers=headers,
        json={
            "actions": [
                {
                    "action_type": "update_fund",
                    "summary": "设置农发债申购费0.08%、年管理费0.25%",
                    "risk_level": "normal",
                    "params": {
                        "fund_name": "广发中债1-3年农发债A",
                        "buy_fee_bp": 8,
                        "annual_fee_bp": 25,
                    },
                },
                {
                    "action_type": "create_manual_fund_trade",
                    "summary": "14:30买入广发中债1-3年农发债A 100元",
                    "risk_level": "normal",
                    "params": {
                        "fund_name": "广发中债1-3年农发债A",
                        "action": "BUY",
                        "amount_cents": 10000,
                        "order_time": "2026-12-07T14:30:00+08:00",
                    },
                },
                {
                    "action_type": "create_manual_fund_trade",
                    "summary": "周五15:05买入广发中债1-3年农发债A 100元",
                    "risk_level": "normal",
                    "params": {
                        "fund_name": "广发中债1-3年农发债A",
                        "action": "BUY",
                        "amount_cents": 10000,
                        "order_time": "2026-12-11T15:05:00+08:00",
                    },
                },
            ]
        },
    )
    assert exec_resp.status_code == 200
    assert exec_resp.json()["executed_count"] == 3

    await db_session.refresh(bond)
    assert bond.buy_fee_bp == 8
    assert bond.annual_fee_bp == 25

    manual_lots = (
        await db_session.scalars(
            select(InvestLot)
            .where(InvestLot.fund_id == bond.id, InvestLot.source == "MANUAL")
            .order_by(InvestLot.id.asc())
        )
    ).all()
    assert len(manual_lots) == 2
    assert manual_lots[0].trade_date == date(2026, 12, 7)
    assert manual_lots[1].trade_date == date(2026, 12, 14)  # Fri >15:00 rolls to Monday
