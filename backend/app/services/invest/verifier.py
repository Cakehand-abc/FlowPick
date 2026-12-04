from app.services.invest.types import (
    InvariantViolationError,
    PortfolioState,
    RebalancePlan,
)


class InvariantVerifier:
    """Independently verifies all 5 mandatory mathematical invariants on a RebalancePlan."""

    def verify(self, state: PortfolioState, plan: RebalancePlan) -> None:
        funds_by_id = {f.fund_id: f for g in state.groups for f in g.funds}
        groups_by_id = {g.group_id: g for g in state.groups}

        total_buy = sum(i.amount_cents for i in plan.instructions if i.action == "BUY")
        total_sell = sum(i.amount_cents for i in plan.instructions if i.action == "SELL")

        # 1. Cash conservation
        if plan.mode != "NO_OP" and (
            total_buy + plan.park_cash_cents != total_sell + plan.new_cash_cents
        ):
            raise InvariantViolationError(
                f"Cash conservation violated: buy({total_buy}) + park({plan.park_cash_cents}) "
                f"!= sell({total_sell}) + new_cash({plan.new_cash_cents})"
            )

        # 2. Zero punitive redemption fee & silent-period no-sell
        if state.total_aum_cents < state.config.rebalance_min_aum_cents and total_sell > 0:
            raise InvariantViolationError("Silent period must not emit SELL instructions")

        buy_by_fund: dict[int, int] = {}
        sell_by_fund: dict[int, int] = {}
        actions_by_group: dict[int, set[str]] = {}

        for instr in plan.instructions:
            if instr.amount_cents <= 0:
                raise InvariantViolationError("Instruction amount must be positive")
            actions_by_group.setdefault(instr.group_id, set()).add(instr.action)
            f = funds_by_id.get(instr.fund_id)
            if f is None:
                raise InvariantViolationError(f"Unknown fund_id {instr.fund_id}")

            if instr.action == "SELL":
                sell_by_fund[instr.fund_id] = (
                    sell_by_fund.get(instr.fund_id, 0) + instr.amount_cents
                )
                if sell_by_fund[instr.fund_id] > f.sellable_free_value_cents:
                    raise InvariantViolationError(
                        f"Fund {f.fund_code} sell exceeds sellable_free_value_cents"
                    )
            else:
                buy_by_fund[instr.fund_id] = buy_by_fund.get(instr.fund_id, 0) + instr.amount_cents
                if f.daily_purchase_limit_cents is not None:
                    monthly_cap = f.daily_purchase_limit_cents * state.config.monthly_trading_days
                    if buy_by_fund[instr.fund_id] > monthly_cap:
                        raise InvariantViolationError(
                            f"Fund {f.fund_code} buy exceeds monthly QDII cap"
                        )
                    if instr.amount_cents > f.daily_purchase_limit_cents and (
                        instr.split_days is None or instr.split_days < 2
                    ):
                        raise InvariantViolationError(
                            f"Fund {f.fund_code} buy > daily limit must specify split_days >= 2"
                        )

        # 4. Same L2 group buy/sell mutual exclusion
        for gid, acts in actions_by_group.items():
            if len(acts) > 1:
                raise InvariantViolationError(
                    f"Group {groups_by_id[gid].code} has both BUY and SELL"
                )

        # 5. Monotonic convergence (non-cold-start with instructions)
        if state.total_aum_cents > 0 and plan.instructions:
            v_new = state.total_aum_cents + plan.new_cash_cents
            gap_before = 0
            gap_after = 0
            for m in plan.group_metrics:
                t_i = (v_new * m.target_weight_bp) // 10000
                gap_before += abs(m.before_value_cents - t_i)
                gap_after += abs(m.after_value_cents - t_i)
            if gap_after >= gap_before:
                raise InvariantViolationError(
                    f"L1 cash gap did not strictly decrease: before={gap_before}, after={gap_after}"
                )

            if plan.new_cash_cents == 0 and plan.park_cash_cents == 0:
                w_dev_before = sum(
                    abs(m.before_weight_bp - m.target_weight_bp) for m in plan.group_metrics
                )
                w_dev_after = sum(
                    abs(m.after_weight_bp - m.target_weight_bp) for m in plan.group_metrics
                )
                if w_dev_after >= w_dev_before:
                    raise InvariantViolationError(
                        f"Weight L1 deviation did not decrease: "
                        f"before={w_dev_before}, after={w_dev_after}"
                    )
