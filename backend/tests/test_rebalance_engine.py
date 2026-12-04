"""Phase 5A golden unit tests for the 4-component rebalance engine & DB seed."""

from __future__ import annotations

from dataclasses import replace

import pytest
from sqlalchemy import select

from app.models.invest import InvestConfig, InvestFund, InvestGroup
from app.models.user import User
from app.services.invest import (
    FundValuation,
    GroupValuation,
    InvariantVerifier,
    InvariantViolationError,
    InvestConfigData,
    PortfolioState,
    RebalancePlan,
    RebalanceSolver,
    TradeInstruction,
    seed_default_invest_portfolio,
)


def _make_standard_groups(
    values_by_code: dict[str, int],
    *,
    sellable_by_code: dict[str, int] | None = None,
    qdii_limit_cents: int | None = 10_000,
    legacy_a_value_cents: int = 0,
) -> tuple[GroupValuation, ...]:
    """Build the 6 standard L2 groups (3000/2000/1000/1500/1500/1000 bp) for unit tests."""
    sellable = sellable_by_code or {}
    specs = [
        ("EQUITY", "A_CORE", "沪深300", 3000, 1, "000300", 15, None),
        ("EQUITY", "US_CORE", "标普500", 2000, 2, "050025", 15, qdii_limit_cents),
        ("EQUITY", "GOLD", "黄金ETF", 1000, 3, "000216", 35, None),
        ("BOND", "SHORT_BOND", "短债", 1500, 4, "000128", 10, None),
        ("BOND", "LONG_BOND", "纯债", 1500, 5, "000129", 20, None),
        ("CASH", "MMF", "货币基金", 1000, 6, "000198", 0, None),
    ]
    groups: list[GroupValuation] = []
    for asset_class, code, name, weight_bp, gid, fcode, fee_bp, limit_cents in specs:
        val = values_by_code.get(code, 0)
        free_val = sellable.get(code, val)
        funds = [
            FundValuation(
                fund_id=gid * 10,
                group_id=gid,
                fund_code=fcode,
                fund_name=name,
                annual_fee_bp=fee_bp,
                daily_purchase_limit_cents=limit_cents,
                free_redemption_days=7,
                effective_value_cents=val,
                sellable_free_value_cents=free_val,
                status="ACTIVE",
            )
        ]
        if code == "A_CORE" and legacy_a_value_cents > 0:
            funds.append(
                FundValuation(
                    fund_id=gid * 10 + 1,
                    group_id=gid,
                    fund_code="999999",
                    fund_name="历史遗留小额",
                    annual_fee_bp=50,
                    daily_purchase_limit_cents=0,
                    free_redemption_days=7,
                    effective_value_cents=legacy_a_value_cents,
                    sellable_free_value_cents=legacy_a_value_cents,
                    status="LEGACY_HOLD",
                )
            )
        groups.append(
            GroupValuation(
                group_id=gid,
                asset_class=asset_class,
                code=code,
                name=name,
                target_weight_bp=weight_bp,
                effective_value_cents=val,
                funds=tuple(funds),
            )
        )
    return tuple(groups)


def test_tc01_cold_start_new_cash() -> None:
    """TC-01: Empty portfolio + 100,000 CNY new cash -> COLD_START, all BUY, QDII split."""
    groups = _make_standard_groups({})
    state = PortfolioState(
        config=InvestConfigData(),
        groups=groups,
        total_aum_cents=0,
        is_annual_check_day=False,
    )
    solver = RebalanceSolver()
    verifier = InvariantVerifier()

    plan = solver.solve(state, new_cash_cents=10_000_000)
    verifier.verify(state, plan)

    assert plan.mode == "COLD_START"
    assert plan.park_cash_cents == 1_790_000
    assert all(inst.action == "BUY" for inst in plan.instructions)

    total_buy = sum(inst.amount_cents for inst in plan.instructions)
    assert total_buy + plan.park_cash_cents == 10_000_000

    # US_CORE has 10,000/day * 21 = 210,000 monthly cap -> split_days=21
    us_inst = next(i for i in plan.instructions if i.group_code == "US_CORE")
    assert us_inst.amount_cents == 210_000
    assert us_inst.split_days == 21


def test_tc02_silent_period_no_op() -> None:
    """TC-02: Non-annual-check day with zero new cash and small drift -> NO_OP."""
    groups = _make_standard_groups(
        {
            "A_CORE": 1_220_000,
            "US_CORE": 800_000,
            "GOLD": 380_000,
            "SHORT_BOND": 600_000,
            "LONG_BOND": 600_000,
            "MMF": 400_000,
        }
    )
    state = PortfolioState(
        config=InvestConfigData(),
        groups=groups,
        total_aum_cents=4_000_000,
        is_annual_check_day=False,
    )
    plan = RebalanceSolver().solve(state, new_cash_cents=0)
    InvariantVerifier().verify(state, plan)

    assert plan.mode == "NO_OP"
    assert plan.instructions == ()
    assert plan.park_cash_cents == 0


def test_tc03_silent_period_overweight_incremental_redirect() -> None:
    """TC-03: Silent period with A_CORE overweight + 500,000 new cash -> zero SELL."""
    groups = _make_standard_groups(
        {
            "A_CORE": 2_000_000,  # target 30% of 4.5M = 1.35M -> already overweight
            "US_CORE": 600_000,
            "GOLD": 300_000,
            "SHORT_BOND": 450_000,
            "LONG_BOND": 450_000,
            "MMF": 200_000,
        }
    )
    state = PortfolioState(
        config=InvestConfigData(),
        groups=groups,
        total_aum_cents=4_000_000,
        is_annual_check_day=False,
    )
    plan = RebalanceSolver().solve(state, new_cash_cents=500_000)
    InvariantVerifier().verify(state, plan)

    assert plan.mode == "REBALANCE"
    buy_total = sum(inst.amount_cents for inst in plan.instructions if inst.action == "BUY")
    sell_total = sum(inst.amount_cents for inst in plan.instructions if inst.action == "SELL")
    assert buy_total + plan.park_cash_cents == 500_000 + sell_total


def test_tc04_annual_rebalance_free_redemption_cap_and_conservation() -> None:
    """TC-04: Annual check day with A_CORE overweight, sellable capped at 500,000."""
    groups = _make_standard_groups(
        {
            "A_CORE": 3_000_000,  # 50% vs 30% target (+2000bp), target=1.8M, ideal sell=1.2M
            "US_CORE": 800_000,
            "GOLD": 400_000,
            "SHORT_BOND": 700_000,
            "LONG_BOND": 700_000,
            "MMF": 400_000,
        },
        sellable_by_code={"A_CORE": 500_000},
    )
    state = PortfolioState(
        config=InvestConfigData(),
        groups=groups,
        total_aum_cents=6_000_000,
        is_annual_check_day=True,
    )
    plan = RebalanceSolver().solve(state, new_cash_cents=0)
    InvariantVerifier().verify(state, plan)

    assert plan.mode == "REBALANCE"
    sells = [i for i in plan.instructions if i.action == "SELL"]
    buys = [i for i in plan.instructions if i.action == "BUY"]
    assert len(sells) == 1
    assert sells[0].group_code == "A_CORE"
    assert sells[0].amount_cents == 500_000
    assert sum(b.amount_cents for b in buys) + plan.park_cash_cents == 500_000


def test_tc05_large_new_cash_qdii_cap_park_cash() -> None:
    """TC-05: Large new cash + QDII 10,000/day * 21 days = 210,000 cap -> 567,000 parked."""
    groups = _make_standard_groups(
        {
            "A_CORE": 1_800_000,
            "US_CORE": 423_000,  # gap to 1,200,000 is 777,000; cap is 210,000 -> 567,000 parked!
            "GOLD": 600_000,
            "SHORT_BOND": 900_000,
            "LONG_BOND": 900_000,
            "MMF": 600_000,
        },
        qdii_limit_cents=10_000,
    )
    state = PortfolioState(
        config=InvestConfigData(monthly_trading_days=21),
        groups=groups,
        total_aum_cents=5_223_000,
        is_annual_check_day=False,
    )
    plan = RebalanceSolver().solve(state, new_cash_cents=777_000)
    InvariantVerifier().verify(state, plan)

    assert plan.mode == "REBALANCE"
    us_inst = next(i for i in plan.instructions if i.group_code == "US_CORE")
    assert us_inst.amount_cents == 210_000
    assert us_inst.split_days == 21
    assert plan.park_cash_cents == 567_000


def test_tc06_l1_macro_asset_class_deviation_triggers_rebalance() -> None:
    """TC-06: L1 EQUITY overweight +600bp on annual check day triggers REBALANCE."""
    # EQUITY target = 60% (6000bp), actual = 66% (6600bp) -> +600bp >= 500bp
    groups = _make_standard_groups(
        {
            "A_CORE": 2_200_000,  # target 1.8M (+400k)
            "US_CORE": 1_160_000,  # target 1.2M (-40k)
            "GOLD": 600_000,  # target 600k (0)
            "SHORT_BOND": 700_000,  # target 900k (-200k)
            "LONG_BOND": 740_000,  # target 900k (-160k)
            "MMF": 600_000,  # target 600k (0)
        }
    )
    state = PortfolioState(
        config=InvestConfigData(),
        groups=groups,
        total_aum_cents=6_000_000,
        is_annual_check_day=True,
    )
    plan = RebalanceSolver().solve(state, new_cash_cents=0)
    InvariantVerifier().verify(state, plan)

    assert plan.mode == "REBALANCE"
    assert any(i.action == "SELL" and i.group_code == "A_CORE" for i in plan.instructions)


def test_tc07_pending_orders_no_op_and_zero_sell_short_circuit() -> None:
    """TC-07a: Pending orders already reflected -> NO_OP.
    TC-07b: Annual check day with >=500bp drift but 0 sellable -> NO_OP."""
    # TC-07a: all groups already at target
    balanced = _make_standard_groups(
        {
            "A_CORE": 1_800_000,
            "US_CORE": 1_200_000,
            "GOLD": 600_000,
            "SHORT_BOND": 900_000,
            "LONG_BOND": 900_000,
            "MMF": 600_000,
        }
    )
    state_a = PortfolioState(
        config=InvestConfigData(),
        groups=balanced,
        total_aum_cents=6_000_000,
        is_annual_check_day=True,
    )
    plan_a = RebalanceSolver().solve(state_a, new_cash_cents=0)
    InvariantVerifier().verify(state_a, plan_a)
    assert plan_a.mode == "NO_OP"

    # TC-07b: A_CORE overweight +1000bp, annual check day, but sellable_free_value_cents=0
    locked = _make_standard_groups(
        {
            "A_CORE": 2_400_000,
            "US_CORE": 1_200_000,
            "GOLD": 600_000,
            "SHORT_BOND": 600_000,
            "LONG_BOND": 600_000,
            "MMF": 600_000,
        },
        sellable_by_code={"A_CORE": 0},
    )
    state_b = PortfolioState(
        config=InvestConfigData(),
        groups=locked,
        total_aum_cents=6_000_000,
        is_annual_check_day=True,
    )
    plan_b = RebalanceSolver().solve(state_b, new_cash_cents=0)
    InvariantVerifier().verify(state_b, plan_b)
    assert plan_b.mode == "NO_OP"
    assert plan_b.instructions == ()


def test_legacy_hold_isolation() -> None:
    """LEGACY_HOLD 50 CNY fund is isolated from active AUM and never receives BUY/SELL."""
    groups = _make_standard_groups(
        {
            "A_CORE": 1_800_000,
            "US_CORE": 1_200_000,
            "GOLD": 600_000,
            "SHORT_BOND": 900_000,
            "LONG_BOND": 900_000,
            "MMF": 600_000,
        },
        legacy_a_value_cents=5_000,
    )
    state = PortfolioState(
        config=InvestConfigData(),
        groups=groups,
        total_aum_cents=6_000_000,
        legacy_ignored_aum_cents=5_000,
        is_annual_check_day=True,
    )
    plan = RebalanceSolver().solve(state, new_cash_cents=0)
    InvariantVerifier().verify(state, plan)
    assert plan.mode == "NO_OP"
    assert all(i.fund_code != "999999" for i in plan.instructions)


def test_invariant_verifier_catches_tampering() -> None:
    """InvariantVerifier raises InvariantViolationError on tampered plans."""
    groups = _make_standard_groups(
        {
            "A_CORE": 2_000_000,
            "US_CORE": 600_000,
            "GOLD": 300_000,
            "SHORT_BOND": 450_000,
            "LONG_BOND": 450_000,
            "MMF": 200_000,
        },
        sellable_by_code={"A_CORE": 100_000},
    )
    state = PortfolioState(
        config=InvestConfigData(),
        groups=groups,
        total_aum_cents=4_000_000,
        is_annual_check_day=False,
    )
    plan = RebalanceSolver().solve(state, new_cash_cents=500_000)
    verifier = InvariantVerifier()
    verifier.verify(state, plan)

    # 1. Tamper park_cash_cents -> breaks cash conservation
    bad_cash = replace(plan, park_cash_cents=plan.park_cash_cents + 100)
    with pytest.raises(InvariantViolationError, match="Cash conservation"):
        verifier.verify(state, bad_cash)

    # 2. Tamper SELL in silent period -> breaks silent period no-SELL invariant
    bad_sell = RebalancePlan(
        mode="REBALANCE",
        total_aum_before_cents=plan.total_aum_before_cents,
        total_aum_after_cents=plan.total_aum_after_cents,
        new_cash_cents=plan.new_cash_cents,
        park_cash_cents=plan.park_cash_cents,
        instructions=(
            TradeInstruction(
                group_id=1,
                group_code="A_CORE",
                fund_id=10,
                fund_code="000300",
                fund_name="沪深300",
                action="SELL",
                amount_cents=50_000,
            ),
            *plan.instructions,
        ),
        group_metrics=plan.group_metrics,
    )
    with pytest.raises(InvariantViolationError):
        verifier.verify(state, bad_sell)

    # 3. Tamper BUY missing split_days on QDII capped fund
    us_inst = next(i for i in plan.instructions if i.group_code == "US_CORE")
    bad_qdii = replace(
        plan,
        instructions=tuple(
            replace(i, split_days=None) if i is us_inst else i
            for i in plan.instructions
        ),
    )
    with pytest.raises(InvariantViolationError, match="split_days"):
        verifier.verify(state, bad_qdii)

    # 4. Tamper SELL exceeding sellable_free_value_cents on annual check day
    annual_state = replace(state, is_annual_check_day=True)
    over_sell = replace(
        plan,
        mode="REBALANCE",
        new_cash_cents=0,
        park_cash_cents=200_000,
        instructions=(
            TradeInstruction(
                group_id=1,
                group_code="A_CORE",
                fund_id=10,
                fund_code="000300",
                fund_name="沪深300",
                action="SELL",
                amount_cents=200_000,  # > sellable_free_value_cents (100_000)
            ),
        ),
    )
    with pytest.raises(InvariantViolationError):
        verifier.verify(annual_state, over_sell)


@pytest.mark.asyncio
async def test_seed_default_invest_portfolio_idempotent(db_session) -> None:
    """seed_default_invest_portfolio creates 1 config, 6 groups, 7 funds and is idempotent."""
    user = User(username="invest-seed", password_hash="hashed", display_name="Invest Seed")
    db_session.add(user)
    await db_session.flush()

    await seed_default_invest_portfolio(db_session, user.id)
    await seed_default_invest_portfolio(db_session, user.id)

    cfg = (
        await db_session.execute(select(InvestConfig).where(InvestConfig.user_id == user.id))
    ).scalar_one()
    groups = (
        await db_session.execute(select(InvestGroup).where(InvestGroup.user_id == user.id))
    ).scalars().all()
    funds = (
        await db_session.execute(select(InvestFund).where(InvestFund.user_id == user.id))
    ).scalars().all()

    assert cfg.rebalance_min_aum_cents == 3_000_000
    assert len(groups) == 6
    assert sum(g.target_weight_bp for g in groups) == 10_000
    assert len(funds) == 7
