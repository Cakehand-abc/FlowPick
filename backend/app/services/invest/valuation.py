from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.invest import InvestConfig, InvestFund, InvestGroup, InvestLot, InvestNavHistory
from app.services.invest.types import (
    FundValuation,
    GroupValuation,
    InvestConfigData,
    PortfolioState,
)


class ValuationProvider:
    """Computes integer-cent portfolio valuation from lots, NAVs, and pending orders."""

    @staticmethod
    def compute_fund_valuation(
        *,
        fund_id: int,
        group_id: int | None,
        fund_code: str,
        fund_name: str,
        annual_fee_bp: int,
        daily_purchase_limit_cents: int | None,
        free_redemption_days: int,
        status: str,
        latest_nav_1e4: int,
        confirmed_shares_1e2: int,
        free_shares_1e2: int,
        pending_buy_cents: int,
        pending_sell_cents: int,
        account_id: str = "CMB",
        buy_priority: int = 10,
        sell_priority: int = 10,
    ) -> FundValuation:
        confirmed_cents = (confirmed_shares_1e2 * latest_nav_1e4 + 5000) // 10000
        effective_cents = max(0, confirmed_cents + pending_buy_cents - pending_sell_cents)
        free_cents = (free_shares_1e2 * latest_nav_1e4 + 5000) // 10000
        sellable_free_cents = max(0, free_cents - pending_sell_cents)
        return FundValuation(
            fund_id=fund_id,
            group_id=group_id,
            fund_code=fund_code,
            fund_name=fund_name,
            annual_fee_bp=annual_fee_bp,
            daily_purchase_limit_cents=daily_purchase_limit_cents,
            free_redemption_days=free_redemption_days,
            effective_value_cents=effective_cents,
            sellable_free_value_cents=sellable_free_cents,
            status="LEGACY_HOLD" if status == "LEGACY_HOLD" else "ACTIVE",
            account_id=account_id,
            buy_priority=buy_priority,
            sell_priority=sell_priority,
        )

    async def load_portfolio_state(
        self,
        db: AsyncSession,
        user_id: int,
        as_of_date: date,
    ) -> PortfolioState:
        cfg_row = await db.scalar(select(InvestConfig).where(InvestConfig.user_id == user_id))
        config = (
            InvestConfigData(
                cold_start_min_aum_cents=cfg_row.cold_start_min_aum_cents,
                rebalance_min_aum_cents=cfg_row.rebalance_min_aum_cents,
                weight_deviation_bp=cfg_row.weight_deviation_bp,
                min_trade_amount_cents=cfg_row.min_trade_amount_cents,
                min_sell_amount_cents=cfg_row.min_sell_amount_cents,
                qdii_sell_buffer_bp=cfg_row.qdii_sell_buffer_bp,
                monthly_trading_days=cfg_row.monthly_trading_days,
                annual_check_mmdd=cfg_row.annual_check_mmdd,
            )
            if cfg_row is not None
            else InvestConfigData()
        )

        groups = (
            await db.scalars(
                select(InvestGroup)
                .where(InvestGroup.user_id == user_id)
                .order_by(InvestGroup.sort_order.asc(), InvestGroup.id.asc())
            )
        ).all()
        funds = (
            await db.scalars(select(InvestFund).where(InvestFund.user_id == user_id))
        ).all()
        lots = (
            await db.scalars(select(InvestLot).where(InvestLot.user_id == user_id))
        ).all()

        nav_by_code: dict[str, int] = {}
        fund_codes = list({f.fund_code for f in funds})
        if fund_codes:
            nav_rows = (
                await db.execute(
                    select(InvestNavHistory.fund_code, InvestNavHistory.nav_1e4)
                    .distinct(InvestNavHistory.fund_code)
                    .where(InvestNavHistory.fund_code.in_(fund_codes))
                    .order_by(InvestNavHistory.fund_code, InvestNavHistory.nav_date.desc())
                )
            ).all()
            for code, nav_1e4 in nav_rows:
                nav_by_code[code] = int(nav_1e4)
        for code in fund_codes:
            nav_by_code.setdefault(code, 10000)

        funds_by_group: dict[int, list[FundValuation]] = {g.id: [] for g in groups}
        legacy_aum = 0

        for f in funds:
            f_lots = [lt for lt in lots if lt.fund_id == f.id]
            confirmed_shares = sum(
                lt.remaining_shares_1e2 for lt in f_lots if lt.status == "CONFIRMED"
            )
            free_shares = 0
            for lt in f_lots:
                if lt.status != "CONFIRMED" or lt.remaining_shares_1e2 <= 0:
                    continue
                eff_confirm = lt.confirm_date or (lt.trade_date + timedelta(days=f.settle_days))
                if (as_of_date - eff_confirm).days >= f.free_redemption_days:
                    free_shares += lt.remaining_shares_1e2
            pending_buy = sum(
                lt.amount_cents for lt in f_lots if lt.status in {"PENDING_BUY", "DEDUCTED"}
            )
            pending_sell = sum(lt.amount_cents for lt in f_lots if lt.status == "PENDING_SELL")

            fv = self.compute_fund_valuation(
                fund_id=f.id,
                group_id=f.group_id,
                fund_code=f.fund_code,
                fund_name=f.fund_name,
                annual_fee_bp=f.annual_fee_bp,
                daily_purchase_limit_cents=f.daily_purchase_limit_cents,
                free_redemption_days=f.free_redemption_days,
                status=f.status,
                latest_nav_1e4=nav_by_code.get(f.fund_code, 10000),
                confirmed_shares_1e2=confirmed_shares,
                free_shares_1e2=free_shares,
                pending_buy_cents=pending_buy,
                pending_sell_cents=pending_sell,
                account_id=f.account_id,
                buy_priority=f.buy_priority,
                sell_priority=f.sell_priority,
            )
            if fv.status == "LEGACY_HOLD":
                legacy_aum += fv.effective_value_cents
            elif f.group_id is not None and f.group_id in funds_by_group:
                funds_by_group[f.group_id].append(fv)

        group_vals = tuple(
            GroupValuation(
                group_id=g.id,
                asset_class=g.asset_class,  # type: ignore[arg-type]
                code=g.code,
                name=g.name,
                target_weight_bp=g.target_weight_bp,
                effective_value_cents=sum(
                    fv.effective_value_cents for fv in funds_by_group[g.id]
                ),
                funds=tuple(funds_by_group[g.id]),
                is_qdii=g.is_qdii,
                upper_threshold_bp=g.upper_threshold_bp,
                lower_threshold_bp=g.lower_threshold_bp,
            )
            for g in groups
        )
        total_aum = sum(gv.effective_value_cents for gv in group_vals)
        is_annual = as_of_date.strftime("%m-%d") == config.annual_check_mmdd

        return PortfolioState(
            config=config,
            groups=group_vals,
            total_aum_cents=total_aum,
            legacy_ignored_aum_cents=legacy_aum,
            is_annual_check_day=is_annual,
        )
