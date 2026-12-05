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
    ValuationProvider,
    seed_default_invest_portfolio,
)


def _make_real_groups(
    values_by_code: dict[str, int],
    *,
    sellable_by_code: dict[str, int] | None = None,
    qdii_limit_cents: int | None = 1000,
    legacy_csi_value_cents: int = 0,
) -> tuple[GroupValuation, ...]:
    """Build the 6 real L2 groups (1050/2100/2500/2350/1000/1000 bp) with EQUITY/GOLD/BOND."""
    sellable = sellable_by_code or {}
    groups: list[GroupValuation] = []

    # 1. US_SP500 (1050bp)
    v1 = values_by_code.get("US_SP500", 0)
    groups.append(
        GroupValuation(
            group_id=1,
            asset_class="EQUITY",
            code="US_SP500",
            name="美股标普500",
            target_weight_bp=1050,
            effective_value_cents=v1,
            funds=(
                FundValuation(
                    fund_id=11,
                    group_id=1,
                    fund_code="017641",
                    fund_name="摩根标普500指数(QDII)A",
                    annual_fee_bp=50,
                    daily_purchase_limit_cents=qdii_limit_cents,
                    free_redemption_days=7,
                    effective_value_cents=v1,
                    sellable_free_value_cents=sellable.get("US_SP500", v1),
                    status="ACTIVE",
                ),
            ),
        )
    )

    # 2. US_NDX100 (2100bp) - two QDII funds 019172 & 016452
    v2 = values_by_code.get("US_NDX100", 0)
    s2 = sellable.get("US_NDX100", v2)
    groups.append(
        GroupValuation(
            group_id=2,
            asset_class="EQUITY",
            code="US_NDX100",
            name="美股纳斯达克100",
            target_weight_bp=2100,
            effective_value_cents=v2,
            funds=(
                FundValuation(
                    fund_id=21,
                    group_id=2,
                    fund_code="019172",
                    fund_name="摩根纳斯达克100指数(QDII)A",
                    annual_fee_bp=50,
                    daily_purchase_limit_cents=qdii_limit_cents,
                    free_redemption_days=7,
                    effective_value_cents=v2 // 2,
                    sellable_free_value_cents=s2 // 2,
                    status="ACTIVE",
                ),
                FundValuation(
                    fund_id=22,
                    group_id=2,
                    fund_code="016452",
                    fund_name="南方纳斯达克100指数(QDII)A",
                    annual_fee_bp=50,
                    daily_purchase_limit_cents=qdii_limit_cents,
                    free_redemption_days=7,
                    effective_value_cents=v2 - (v2 // 2),
                    sellable_free_value_cents=s2 - (s2 // 2),
                    status="ACTIVE",
                ),
            ),
        )
    )

    # 3. CN_CSI300 (2500bp)
    v3 = values_by_code.get("CN_CSI300", 0)
    csi_funds = [
        FundValuation(
            fund_id=31,
            group_id=3,
            fund_code="000311",
            fund_name="景顺长城沪深300指数增强A",
            annual_fee_bp=50,
            daily_purchase_limit_cents=None,
            free_redemption_days=7,
            effective_value_cents=v3,
            sellable_free_value_cents=sellable.get("CN_CSI300", v3),
            status="ACTIVE",
        )
    ]
    if legacy_csi_value_cents > 0:
        csi_funds.append(
            FundValuation(
                fund_id=39,
                group_id=3,
                fund_code="999999",
                fund_name="历史遗留小额",
                annual_fee_bp=50,
                daily_purchase_limit_cents=None,
                free_redemption_days=7,
                effective_value_cents=legacy_csi_value_cents,
                sellable_free_value_cents=legacy_csi_value_cents,
                status="LEGACY_HOLD",
            )
        )
    groups.append(
        GroupValuation(
            group_id=3,
            asset_class="EQUITY",
            code="CN_CSI300",
            name="A股沪深300",
            target_weight_bp=2500,
            effective_value_cents=v3,
            funds=tuple(csi_funds),
        )
    )

    # 4. CN_DIVIDEND (2350bp)
    v4 = values_by_code.get("CN_DIVIDEND", 0)
    groups.append(
        GroupValuation(
            group_id=4,
            asset_class="EQUITY",
            code="CN_DIVIDEND",
            name="A股红利低波",
            target_weight_bp=2350,
            effective_value_cents=v4,
            funds=(
                FundValuation(
                    fund_id=41,
                    group_id=4,
                    fund_code="020602",
                    fund_name="易方达红利低波ETF联接A",
                    annual_fee_bp=50,
                    daily_purchase_limit_cents=None,
                    free_redemption_days=7,
                    effective_value_cents=v4,
                    sellable_free_value_cents=sellable.get("CN_DIVIDEND", v4),
                    status="ACTIVE",
                ),
            ),
        )
    )

    # 5. GOLD (1000bp)
    v5 = values_by_code.get("GOLD", 0)
    groups.append(
        GroupValuation(
            group_id=5,
            asset_class="GOLD",
            code="GOLD",
            name="黄金ETF联接",
            target_weight_bp=1000,
            effective_value_cents=v5,
            funds=(
                FundValuation(
                    fund_id=51,
                    group_id=5,
                    fund_code="008701",
                    fund_name="华夏黄金ETF联接A",
                    annual_fee_bp=50,
                    daily_purchase_limit_cents=None,
                    free_redemption_days=7,
                    effective_value_cents=v5,
                    sellable_free_value_cents=sellable.get("GOLD", v5),
                    status="ACTIVE",
                ),
            ),
        )
    )

    # 6. BOND (1000bp)
    v6 = values_by_code.get("BOND", 0)
    groups.append(
        GroupValuation(
            group_id=6,
            asset_class="BOND",
            code="BOND",
            name="纯债基金",
            target_weight_bp=1000,
            effective_value_cents=v6,
            funds=(
                FundValuation(
                    fund_id=61,
                    group_id=6,
                    fund_code="005623",
                    fund_name="广发中债1-3年农发债A",
                    annual_fee_bp=25,
                    daily_purchase_limit_cents=None,
                    free_redemption_days=30,
                    effective_value_cents=v6,
                    sellable_free_value_cents=sellable.get("BOND", v6),
                    status="ACTIVE",
                ),
            ),
        )
    )

    return tuple(groups)


def test_tc01_cold_start_new_cash() -> None:
    """TC-01: Zero AUM + 200,000 new cash -> COLD_START, exact split, park_cash=0."""
    groups = _make_real_groups({})
    state = PortfolioState(
        config=InvestConfigData(),
        groups=groups,
        total_aum_cents=0,
        is_annual_check_day=False,
    )
    plan = RebalanceSolver().solve(state, new_cash_cents=200_000)
    InvariantVerifier().verify(state, plan)

    assert plan.mode == "COLD_START"
    assert plan.park_cash_cents == 0
    assert all(i.action == "BUY" for i in plan.instructions)

    by_code = {i.fund_code: i for i in plan.instructions}
    assert by_code["017641"].amount_cents == 21_000
    assert by_code["017641"].split_days == 21
    assert by_code["019172"].amount_cents == 21_000
    assert by_code["019172"].split_days == 21
    assert by_code["016452"].amount_cents == 21_000
    assert by_code["016452"].split_days == 21
    assert by_code["000311"].amount_cents == 50_000
    assert by_code["020602"].amount_cents == 47_000
    assert by_code["008701"].amount_cents == 20_000
    assert by_code["005623"].amount_cents == 20_000


def test_tc02_silent_period_no_op() -> None:
    """TC-02: Silent period (<3,000,000) with balanced 2,400,000 AUM and new_cash=0 -> NO_OP."""
    groups = _make_real_groups(
        {
            "US_SP500": 252_000,
            "US_NDX100": 504_000,
            "CN_CSI300": 600_000,
            "CN_DIVIDEND": 564_000,
            "GOLD": 240_000,
            "BOND": 240_000,
        }
    )
    state = PortfolioState(
        config=InvestConfigData(),
        groups=groups,
        total_aum_cents=2_400_000,
        is_annual_check_day=False,
    )
    plan = RebalanceSolver().solve(state, new_cash_cents=0)
    InvariantVerifier().verify(state, plan)

    assert plan.mode == "NO_OP"
    assert plan.instructions == ()
    assert plan.park_cash_cents == 0


def test_tc03_silent_period_overweight_incremental_redirect() -> None:
    """TC-03: Silent period 2,000,000 AUM, GOLD=320,000 (+600bp), new_cash=0."""
    groups = _make_real_groups(
        {
            "US_SP500": 180_000,
            "US_NDX100": 380_000,
            "CN_CSI300": 480_000,
            "CN_DIVIDEND": 460_000,
            "GOLD": 320_000,
            "BOND": 180_000,
        }
    )
    state = PortfolioState(
        config=InvestConfigData(),
        groups=groups,
        total_aum_cents=2_000_000,
        is_annual_check_day=False,
    )
    plan = RebalanceSolver().solve(state, new_cash_cents=0)
    InvariantVerifier().verify(state, plan)

    assert plan.mode == "INCREMENTAL_REDIRECT"
    assert all(i.action != "SELL" for i in plan.instructions)
    assert plan.park_cash_cents == 0


def test_tc04_annual_rebalance_free_redemption_cap_and_conservation() -> None:
    """TC-04: 5,000,000 AUM, GOLD=750,000 (free=80k), CN_CSI300=1,000,000 -> SELL=80k, BUY=80k."""
    groups = _make_real_groups(
        {
            "US_SP500": 525_000,
            "US_NDX100": 1_050_000,
            "CN_CSI300": 1_000_000,
            "CN_DIVIDEND": 1_175_000,
            "GOLD": 750_000,
            "BOND": 500_000,
        },
        sellable_by_code={"GOLD": 80_000},
    )
    state = PortfolioState(
        config=InvestConfigData(),
        groups=groups,
        total_aum_cents=5_000_000,
        is_annual_check_day=True,
    )
    plan = RebalanceSolver().solve(state, new_cash_cents=0)
    InvariantVerifier().verify(state, plan)

    assert plan.mode == "REBALANCE"
    sells = [i for i in plan.instructions if i.action == "SELL"]
    buys = [i for i in plan.instructions if i.action == "BUY"]
    assert len(sells) == 1
    assert sells[0].group_code == "GOLD"
    assert sells[0].amount_cents == 80_000
    assert len(buys) == 1
    assert buys[0].group_code == "CN_CSI300"
    assert buys[0].amount_cents == 80_000
    assert plan.park_cash_cents == 0
    assert any("GOLD" in note for note in plan.notes)


def test_tc05_large_new_cash_qdii_cap_park_cash() -> None:
    """TC-05: Balanced 3,000,000 + 2,000,000 new cash -> QDII capped, 567,000 parked, SELL=0."""
    groups = _make_real_groups(
        {
            "US_SP500": 315_000,
            "US_NDX100": 630_000,
            "CN_CSI300": 750_000,
            "CN_DIVIDEND": 705_000,
            "GOLD": 300_000,
            "BOND": 300_000,
        }
    )
    state = PortfolioState(
        config=InvestConfigData(),
        groups=groups,
        total_aum_cents=3_000_000,
        is_annual_check_day=False,
    )
    plan = RebalanceSolver().solve(state, new_cash_cents=2_000_000)
    InvariantVerifier().verify(state, plan)

    assert plan.mode == "ZERO_SELL_SHORT_CIRCUIT"
    assert all(i.action == "BUY" for i in plan.instructions)
    by_code = {i.fund_code: i for i in plan.instructions}
    assert by_code["017641"].amount_cents == 21_000
    assert by_code["019172"].amount_cents == 21_000
    assert by_code["016452"].amount_cents == 21_000
    assert by_code["000311"].amount_cents == 500_000
    assert by_code["020602"].amount_cents == 470_000
    assert by_code["008701"].amount_cents == 200_000
    assert by_code["005623"].amount_cents == 200_000
    assert plan.park_cash_cents == 567_000


def test_tc06_l1_macro_asset_class_deviation_triggers_rebalance() -> None:
    """TC-06: Non-annual day, all L2 < 500bp, but L1 EQUITY +600bp triggers REBALANCE."""
    groups = _make_real_groups(
        {
            "US_SP500": 625_000,  # +200bp
            "US_NDX100": 1_150_000,  # +200bp
            "CN_CSI300": 1_350_000,  # +200bp
            "CN_DIVIDEND": 1_175_000,  # 0bp
            "GOLD": 350_000,  # -300bp
            "BOND": 350_000,  # -300bp
        }
    )
    state = PortfolioState(
        config=InvestConfigData(),
        groups=groups,
        total_aum_cents=5_000_000,
        is_annual_check_day=False,
    )
    plan = RebalanceSolver().solve(state, new_cash_cents=0)
    InvariantVerifier().verify(state, plan)

    assert plan.mode == "REBALANCE"
    sells = {i.group_code: i.amount_cents for i in plan.instructions if i.action == "SELL"}
    buys = {i.group_code: i.amount_cents for i in plan.instructions if i.action == "BUY"}
    assert sells == {"US_SP500": 100_000, "US_NDX100": 100_000, "CN_CSI300": 100_000}
    assert buys == {"GOLD": 150_000, "BOND": 150_000}
    assert plan.park_cash_cents == 0


def test_tc07a_valuation_provider_pending_orders_yield_no_op() -> None:
    """TC-07a: ValuationProvider includes pending_sell/pending_buy -> balanced -> NO_OP."""
    provider = ValuationProvider()
    gold_val = provider.compute_fund_valuation(
        fund_id=51,
        group_id=5,
        fund_code="008701",
        fund_name="华夏黄金ETF联接A",
        annual_fee_bp=50,
        daily_purchase_limit_cents=None,
        free_redemption_days=7,
        status="ACTIVE",
        latest_nav_1e4=10000,
        confirmed_shares_1e2=750_000,
        free_shares_1e2=750_000,
        pending_buy_cents=0,
        pending_sell_cents=250_000,
    )
    csi_val = provider.compute_fund_valuation(
        fund_id=31,
        group_id=3,
        fund_code="000311",
        fund_name="景顺长城沪深300指数增强A",
        annual_fee_bp=50,
        daily_purchase_limit_cents=None,
        free_redemption_days=7,
        status="ACTIVE",
        latest_nav_1e4=10000,
        confirmed_shares_1e2=1_000_000,
        free_shares_1e2=1_000_000,
        pending_buy_cents=250_000,
        pending_sell_cents=0,
    )
    gold_eff, gold_free = gold_val.effective_value_cents, gold_val.sellable_free_value_cents
    csi_eff, csi_free = csi_val.effective_value_cents, csi_val.sellable_free_value_cents
    assert gold_eff == 500_000
    assert gold_free == 500_000
    assert csi_eff == 1_250_000
    assert csi_free == 1_000_000

    groups = _make_real_groups(
        {
            "US_SP500": 525_000,
            "US_NDX100": 1_050_000,
            "CN_CSI300": csi_eff,
            "CN_DIVIDEND": 1_175_000,
            "GOLD": gold_eff,
            "BOND": 500_000,
        },
        sellable_by_code={"CN_CSI300": csi_free, "GOLD": gold_free},
    )
    state = PortfolioState(
        config=InvestConfigData(),
        groups=groups,
        total_aum_cents=5_000_000,
        is_annual_check_day=True,
    )
    plan = RebalanceSolver().solve(state, new_cash_cents=0)
    InvariantVerifier().verify(state, plan)
    assert plan.mode == "NO_OP"


def test_tc07b_zero_sell_short_circuit_redirects_new_cash() -> None:
    """TC-07b: Non-annual day, GOLD +500bp & CN_CSI300 -500bp, new_cash=500,000."""
    groups = _make_real_groups(
        {
            "US_SP500": 420_000,
            "US_NDX100": 840_000,
            "CN_CSI300": 800_000,
            "CN_DIVIDEND": 940_000,
            "GOLD": 600_000,
            "BOND": 400_000,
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

    assert plan.mode == "ZERO_SELL_SHORT_CIRCUIT"
    assert all(i.action == "BUY" for i in plan.instructions)
    assert sum(i.amount_cents for i in plan.instructions) + plan.park_cash_cents == 500_000
    by_code = {i.fund_code: i.amount_cents for i in plan.instructions}
    assert by_code["017641"] == 21_000
    assert by_code["019172"] + by_code["016452"] == 42_000
    assert by_code["000311"] == 288_377
    assert by_code["020602"] == 104_258
    assert by_code["005623"] == 44_365
    assert plan.park_cash_cents == 0


def test_tc08_ultra_small_cold_start_debounce() -> None:
    """TC-08: Ultra-small AUM 58,461 (<500,000) + LEGACY_HOLD 5,088, new_cash=0 -> NO_OP."""
    groups = _make_real_groups(
        {
            "US_SP500": 7_161,
            "US_NDX100": 7_000,
            "CN_CSI300": 30_300,
            "CN_DIVIDEND": 14_000,
            "GOLD": 0,
            "BOND": 0,
        },
        legacy_csi_value_cents=5_088,
    )
    state = PortfolioState(
        config=InvestConfigData(),
        groups=groups,
        total_aum_cents=58_461,
        legacy_ignored_aum_cents=5_088,
        is_annual_check_day=False,
    )
    plan = RebalanceSolver().solve(state, new_cash_cents=0)
    InvariantVerifier().verify(state, plan)
    assert plan.mode == "NO_OP"
    assert plan.instructions == ()


def test_legacy_hold_isolation() -> None:
    """LEGACY_HOLD 50 CNY fund is isolated from active AUM and never receives BUY/SELL."""
    groups = _make_real_groups(
        {
            "US_SP500": 525_000,
            "US_NDX100": 1_050_000,
            "CN_CSI300": 1_250_000,
            "CN_DIVIDEND": 1_175_000,
            "GOLD": 500_000,
            "BOND": 500_000,
        },
        legacy_csi_value_cents=5_000,
    )
    state = PortfolioState(
        config=InvestConfigData(),
        groups=groups,
        total_aum_cents=5_000_000,
        legacy_ignored_aum_cents=5_000,
        is_annual_check_day=True,
    )
    plan = RebalanceSolver().solve(state, new_cash_cents=0)
    InvariantVerifier().verify(state, plan)
    assert plan.mode == "NO_OP"
    assert all(i.fund_code != "999999" for i in plan.instructions)


def test_invariant_verifier_catches_tampering() -> None:
    """InvariantVerifier raises InvariantViolationError on tampered plans, including NO_OP."""
    groups = _make_real_groups(
        {
            "US_SP500": 315_000,
            "US_NDX100": 630_000,
            "CN_CSI300": 750_000,
            "CN_DIVIDEND": 705_000,
            "GOLD": 300_000,
            "BOND": 300_000,
        },
        sellable_by_code={"GOLD": 100_000},
    )
    state = PortfolioState(
        config=InvestConfigData(),
        groups=groups,
        total_aum_cents=3_000_000,
        is_annual_check_day=False,
    )
    plan = RebalanceSolver().solve(state, new_cash_cents=2_000_000)
    verifier = InvariantVerifier()
    verifier.verify(state, plan)

    # 1. Tamper NO_OP with new_cash > 0 and park_cash = 0 -> Cash conservation catches it
    bad_noop = RebalancePlan(
        mode="NO_OP",
        new_cash_cents=100_000,
        park_cash_cents=0,
        total_aum_before_cents=3_000_000,
        total_aum_after_cents=3_000_000,
        group_metrics=plan.group_metrics,
    )
    with pytest.raises(InvariantViolationError, match="Cash conservation"):
        verifier.verify(state, bad_noop)

    # 2. Tamper SELL in silent period -> breaks silent period no-SELL invariant
    silent_state = replace(state, total_aum_cents=2_000_000)
    bad_sell = RebalancePlan(
        mode="REBALANCE",
        total_aum_before_cents=2_000_000,
        total_aum_after_cents=2_000_000,
        new_cash_cents=0,
        park_cash_cents=50_000,
        instructions=(
            TradeInstruction(
                group_id=5,
                group_code="GOLD",
                fund_id=51,
                fund_code="008701",
                fund_name="华夏黄金ETF联接A",
                action="SELL",
                amount_cents=50_000,
            ),
        ),
        group_metrics=plan.group_metrics,
    )
    with pytest.raises(InvariantViolationError, match="Silent period"):
        verifier.verify(silent_state, bad_sell)

    # 3. Tamper BUY missing split_days on QDII capped fund
    sp_inst = next(i for i in plan.instructions if i.fund_code == "017641")
    bad_qdii = replace(
        plan,
        instructions=tuple(
            replace(i, split_days=None) if i is sp_inst else i for i in plan.instructions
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
                group_id=5,
                group_code="GOLD",
                fund_id=51,
                fund_code="008701",
                fund_name="华夏黄金ETF联接A",
                action="SELL",
                amount_cents=200_000,  # > sellable_free_value_cents (100_000)
            ),
        ),
    )
    with pytest.raises(InvariantViolationError, match="sellable_free_value_cents"):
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

    assert cfg.cold_start_min_aum_cents == 500_000
    assert cfg.rebalance_min_aum_cents == 3_000_000
    assert len(groups) == 6
    assert sum(g.target_weight_bp for g in groups) == 10_000
    assert len(funds) == 7
    assert {f.fund_code for f in funds} == {
        "017641",
        "019172",
        "016452",
        "000311",
        "020602",
        "008701",
        "005623",
    }
