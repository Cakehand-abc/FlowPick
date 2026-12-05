import math
from dataclasses import replace

from app.services.invest.policy import AllocationPolicy, StaticWeightPolicy
from app.services.invest.types import (
    FundValuation,
    GroupMetric,
    GroupValuation,
    InvestConfigData,
    PortfolioState,
    RebalancePlan,
    TradeInstruction,
)


def _group_monthly_cap(group: GroupValuation, config: InvestConfigData) -> int | None:
    active_funds = [f for f in group.funds if f.status == "ACTIVE"]
    if not active_funds:
        return 0
    if any(f.daily_purchase_limit_cents is None for f in active_funds):
        return None
    return sum(
        (f.daily_purchase_limit_cents or 0) * config.monthly_trading_days
        for f in active_funds
    )


def _split_buy_to_funds(
    group: GroupValuation,
    buy_cents: int,
    config: InvestConfigData,
    reason: str,
) -> list[TradeInstruction]:
    if buy_cents <= 0:
        return []
    active_funds = [f for f in group.funds if f.status == "ACTIVE"]
    if not active_funds:
        return []

    unlimited = [f for f in active_funds if f.daily_purchase_limit_cents is None]
    if unlimited:
        chosen = min(unlimited, key=lambda f: (f.annual_fee_bp, f.fund_id))
        return [
            TradeInstruction(
                action="BUY",
                group_id=group.group_id,
                group_code=group.code,
                fund_id=chosen.fund_id,
                fund_code=chosen.fund_code,
                fund_name=chosen.fund_name,
                amount_cents=buy_cents,
                split_days=None,
                reason=reason,
            )
        ]

    # All funds have daily limits: allocate proportionally to monthly cap
    caps: list[tuple[FundValuation, int]] = [
        (f, (f.daily_purchase_limit_cents or 0) * config.monthly_trading_days)
        for f in active_funds
    ]
    total_cap = sum(c for _, c in caps)
    if total_cap <= 0:
        return []

    remaining = buy_cents
    out: list[TradeInstruction] = []
    for idx, (f, cap) in enumerate(caps):
        if remaining <= 0:
            break
        if idx == len(caps) - 1:
            amt = min(remaining, cap)
        else:
            amt = min(cap, (buy_cents * cap) // total_cap, remaining)
        if amt <= 0:
            continue
        daily = f.daily_purchase_limit_cents or 0
        split_days = math.ceil(amt / daily) if daily > 0 and amt > daily else None
        out.append(
            TradeInstruction(
                action="BUY",
                group_id=group.group_id,
                group_code=group.code,
                fund_id=f.fund_id,
                fund_code=f.fund_code,
                fund_name=f.fund_name,
                amount_cents=amt,
                split_days=split_days,
                reason=reason,
            )
        )
        remaining -= amt
    return out


def _split_sell_to_funds(
    group: GroupValuation,
    sell_cents: int,
    reason: str,
) -> list[TradeInstruction]:
    if sell_cents <= 0:
        return []
    candidates = sorted(
        (f for f in group.funds if f.status == "ACTIVE" and f.sellable_free_value_cents > 0),
        key=lambda f: (-f.annual_fee_bp, f.fund_id),
    )
    remaining = sell_cents
    out: list[TradeInstruction] = []
    for f in candidates:
        if remaining <= 0:
            break
        amt = min(remaining, f.sellable_free_value_cents)
        if amt <= 0:
            continue
        out.append(
            TradeInstruction(
                action="SELL",
                group_id=group.group_id,
                group_code=group.code,
                fund_id=f.fund_id,
                fund_code=f.fund_code,
                fund_name=f.fund_name,
                amount_cents=amt,
                split_days=None,
                reason=reason,
            )
        )
        remaining -= amt
    return out


def _compute_target_values(
    groups: tuple[GroupValuation, ...],
    targets_bp: dict[int, int],
    v_total: int,
) -> dict[int, int]:
    """Compute integer-cent target values, assigning remainder to largest-weight group."""
    target_vals = {
        g.group_id: (v_total * targets_bp[g.group_id]) // 10000 for g in groups
    }
    remainder = v_total - sum(target_vals.values())
    if remainder > 0 and groups:
        largest = max(groups, key=lambda g: (targets_bp[g.group_id], -g.group_id))
        target_vals[largest.group_id] += remainder
    return target_vals


def _round_bp(val: int, total: int) -> int:
    """Round integer ratio to basis points (half-up for non-negative integers)."""
    if total <= 0:
        return 0
    return (val * 10000 + total // 2) // total


def _water_fill_buys(
    groups: tuple[GroupValuation, ...],
    available_cash: int,
    targets: dict[int, int],
    config: InvestConfigData,
) -> tuple[dict[int, int], int]:
    """Allocate available_cash proportionally by unmet gap respecting QDII caps."""
    buys: dict[int, int] = {g.group_id: 0 for g in groups}
    if available_cash <= 0:
        return buys, 0

    caps = {g.group_id: _group_monthly_cap(g, config) for g in groups}
    d_gap = {
        g.group_id: max(0, targets[g.group_id] - g.effective_value_cents)
        for g in groups
    }
    u_cap = {
        g.group_id: (
            d_gap[g.group_id]
            if caps[g.group_id] is None
            else min(d_gap[g.group_id], caps[g.group_id] or 0)
        )
        for g in groups
    }
    rem = available_cash

    while rem > 0:
        active = [g for g in groups if buys[g.group_id] < u_cap[g.group_id]]
        if not active:
            break

        max_absorb = sum(u_cap[g.group_id] - buys[g.group_id] for g in active)
        if rem >= max_absorb:
            for g in active:
                buys[g.group_id] = u_cap[g.group_id]
            rem -= max_absorb
            break

        total_rem_gap = sum(d_gap[g.group_id] - buys[g.group_id] for g in active)
        if total_rem_gap <= 0:
            break

        deltas: dict[int, int] = {}
        for g in active:
            gid = g.group_id
            rem_u = u_cap[gid] - buys[gid]
            rem_d = d_gap[gid] - buys[gid]
            deltas[gid] = min(rem_u, (rem * rem_d) // total_rem_gap)

        spent_round = sum(deltas.values())
        if spent_round == 0:
            for g in sorted(
                active,
                key=lambda item: (-(u_cap[item.group_id] - buys[item.group_id]), item.group_id),
            ):
                if rem <= 0:
                    break
                if buys[g.group_id] < u_cap[g.group_id]:
                    buys[g.group_id] += 1
                    rem -= 1
            break

        for gid, delta in deltas.items():
            buys[gid] += delta
        rem -= spent_round

    if available_cash >= config.min_trade_amount_cents:
        dust_pool = 0
        for g in groups:
            gid = g.group_id
            if 0 < buys[gid] < config.min_trade_amount_cents:
                dust_pool += buys[gid]
                buys[gid] = 0
        if dust_pool > 0:
            rem += dust_pool
            retained = [
                g
                for g in groups
                if buys[g.group_id] >= config.min_trade_amount_cents
                and buys[g.group_id] < u_cap[g.group_id]
            ]
            for g in sorted(
                retained,
                key=lambda item: (-(u_cap[item.group_id] - buys[item.group_id]), item.group_id),
            ):
                if rem <= 0:
                    break
                room = u_cap[g.group_id] - buys[g.group_id]
                take = min(room, rem)
                if take > 0:
                    buys[g.group_id] += take
                    rem -= take
    elif available_cash > 0:
        buys = {g.group_id: 0 for g in groups}
        candidates = [g for g in groups if u_cap[g.group_id] > 0]
        if candidates:
            best = max(candidates, key=lambda item: (u_cap[item.group_id], -item.group_id))
            take = min(available_cash, u_cap[best.group_id])
            buys[best.group_id] = take
            rem = available_cash - take
        else:
            rem = available_cash

    return buys, rem


def _compute_metrics(
    groups: tuple[GroupValuation, ...],
    targets_bp: dict[int, int],
    buys: dict[int, int],
    sells: dict[int, int],
    total_before: int,
    total_after: int,
) -> tuple[GroupMetric, ...]:
    metrics: list[GroupMetric] = []
    for g in groups:
        before_val = g.effective_value_cents
        after_val = before_val + buys.get(g.group_id, 0) - sells.get(g.group_id, 0)
        before_bp = _round_bp(before_val, total_before)
        after_bp = _round_bp(after_val, total_after)
        metrics.append(
            GroupMetric(
                group_id=g.group_id,
                code=g.code,
                asset_class=g.asset_class,
                target_weight_bp=targets_bp[g.group_id],
                before_value_cents=before_val,
                after_value_cents=after_val,
                before_weight_bp=before_bp,
                after_weight_bp=after_bp,
            )
        )
    return tuple(metrics)


def _is_balanced(
    groups: tuple[GroupValuation, ...],
    values_by_gid: dict[int, int],
    targets_bp: dict[int, int],
    deviation_bp: int,
    *,
    denominator: int | None = None,
) -> bool:
    total = denominator if denominator is not None else sum(values_by_gid.values())
    if total <= 0:
        return True

    l1_cur: dict[str, int] = {"EQUITY": 0, "GOLD": 0, "BOND": 0}
    l1_tgt: dict[str, int] = {"EQUITY": 0, "GOLD": 0, "BOND": 0}
    for g in groups:
        cur_bp = _round_bp(values_by_gid[g.group_id], total)
        tgt_bp = targets_bp[g.group_id]
        if abs(cur_bp - tgt_bp) >= deviation_bp:
            return False
        l1_cur[g.asset_class] = l1_cur.get(g.asset_class, 0) + values_by_gid[g.group_id]
        l1_tgt[g.asset_class] = l1_tgt.get(g.asset_class, 0) + tgt_bp

    for ac in ("EQUITY", "GOLD", "BOND"):
        if l1_tgt[ac] == 0:
            continue
        ac_bp = _round_bp(l1_cur[ac], total)
        if abs(ac_bp - l1_tgt[ac]) >= deviation_bp:
            return False
    return True


def _has_overweight_drift(
    groups: tuple[GroupValuation, ...],
    values_by_gid: dict[int, int],
    denominator: int,
    targets_bp: dict[int, int],
    deviation_bp: int,
) -> bool:
    if denominator <= 0:
        return False
    l1_cur: dict[str, int] = {"EQUITY": 0, "GOLD": 0, "BOND": 0}
    l1_tgt: dict[str, int] = {"EQUITY": 0, "GOLD": 0, "BOND": 0}
    for g in groups:
        cur_bp = _round_bp(values_by_gid[g.group_id], denominator)
        tgt_bp = targets_bp[g.group_id]
        if cur_bp - tgt_bp >= deviation_bp:
            return True
        l1_cur[g.asset_class] = l1_cur.get(g.asset_class, 0) + values_by_gid[g.group_id]
        l1_tgt[g.asset_class] = l1_tgt.get(g.asset_class, 0) + tgt_bp

    for ac in ("EQUITY", "GOLD", "BOND"):
        if l1_tgt[ac] == 0:
            continue
        ac_bp = _round_bp(l1_cur[ac], denominator)
        if ac_bp - l1_tgt[ac] >= deviation_bp:
            return True
    return False


class RebalanceSolver:
    """Pure deterministic rebalance solver with zero database IO."""

    def __init__(self, policy: AllocationPolicy | None = None) -> None:
        self.policy = policy or StaticWeightPolicy()

    def solve(self, state: PortfolioState, new_cash_cents: int = 0) -> RebalancePlan:
        groups = state.groups
        config = state.config
        targets_bp = self.policy.get_target_weights(groups)
        total_before = state.total_aum_cents

        # 1. Cold start (zero AUM)
        if total_before == 0:
            if new_cash_cents <= 0:
                return RebalancePlan(
                    mode="NO_OP",
                    total_aum_before_cents=0,
                    total_aum_after_cents=0,
                    group_metrics=_compute_metrics(groups, targets_bp, {}, {}, 0, 0),
                )
            target_vals = _compute_target_values(groups, targets_bp, new_cash_cents)
            buys, park_cash = _water_fill_buys(groups, new_cash_cents, target_vals, config)
            instructions: list[TradeInstruction] = []
            for g in groups:
                instructions.extend(
                    _split_buy_to_funds(g, buys[g.group_id], config, "冷启动建仓")
                )
            total_after = sum(buys.values())
            return RebalancePlan(
                mode="COLD_START",
                instructions=tuple(instructions),
                park_cash_cents=park_cash,
                new_cash_cents=new_cash_cents,
                total_aum_before_cents=0,
                total_aum_after_cents=total_after,
                group_metrics=_compute_metrics(groups, targets_bp, buys, {}, 0, total_after),
            )

        # 2. Ultra-small cold-start debounce (< cold_start_min_aum_cents): NO overweight redirect
        if total_before < config.cold_start_min_aum_cents:
            if new_cash_cents <= 0:
                return RebalancePlan(
                    mode="NO_OP",
                    new_cash_cents=0,
                    total_aum_before_cents=total_before,
                    total_aum_after_cents=total_before,
                    group_metrics=_compute_metrics(
                        groups, targets_bp, {}, {}, total_before, total_before
                    ),
                )
            v_new = total_before + new_cash_cents
            target_vals = _compute_target_values(groups, targets_bp, v_new)
            buys, park_cash = _water_fill_buys(groups, new_cash_cents, target_vals, config)
            instructions = []
            for g in groups:
                instructions.extend(
                    _split_buy_to_funds(g, buys[g.group_id], config, "冷启动增量建仓")
                )
            total_after = total_before + sum(buys.values())
            return RebalancePlan(
                mode="COLD_START",
                instructions=tuple(instructions),
                park_cash_cents=park_cash,
                new_cash_cents=new_cash_cents,
                total_aum_before_cents=total_before,
                total_aum_after_cents=total_after,
                group_metrics=_compute_metrics(
                    groups, targets_bp, buys, {}, total_before, total_after
                ),
            )

        # 3. Small-AUM silent period (< rebalance_min_aum_cents): NO SELLS allowed
        if total_before < config.rebalance_min_aum_cents:
            cur_vals = {g.group_id: g.effective_value_cents for g in groups}
            overweight_codes = [
                g.code
                for g in groups
                if _round_bp(cur_vals[g.group_id], total_before) - targets_bp[g.group_id]
                >= config.weight_deviation_bp
            ]
            l1_cur: dict[str, int] = {"EQUITY": 0, "GOLD": 0, "BOND": 0}
            l1_tgt: dict[str, int] = {"EQUITY": 0, "GOLD": 0, "BOND": 0}
            for g in groups:
                l1_cur[g.asset_class] = l1_cur.get(g.asset_class, 0) + cur_vals[g.group_id]
                l1_tgt[g.asset_class] = l1_tgt.get(g.asset_class, 0) + targets_bp[g.group_id]
            overweight_l1 = [
                ac
                for ac in ("EQUITY", "GOLD", "BOND")
                if l1_tgt[ac] > 0
                and _round_bp(l1_cur[ac], total_before) - l1_tgt[ac] >= config.weight_deviation_bp
            ]
            if not overweight_codes and overweight_l1:
                ac_groups = [g for g in groups if g.asset_class in overweight_l1]
                if ac_groups:
                    top_g = max(
                        ac_groups,
                        key=lambda item: (
                            _round_bp(cur_vals[item.group_id], total_before)
                            - targets_bp[item.group_id],
                            -item.group_id,
                        ),
                    )
                    overweight_codes = [top_g.code]
            overweight = bool(overweight_codes or overweight_l1)
            if new_cash_cents <= 0:
                mode = "INCREMENTAL_REDIRECT" if overweight else "NO_OP"
                return RebalancePlan(
                    mode=mode,
                    new_cash_cents=0,
                    total_aum_before_cents=total_before,
                    total_aum_after_cents=total_before,
                    group_metrics=_compute_metrics(
                        groups, targets_bp, {}, {}, total_before, total_before
                    ),
                    notes=(
                        f"静默期禁止卖出，超配分组：{', '.join(overweight_codes)}，"
                        "建议后续定投向低配分组倾斜",
                    )
                    if overweight
                    else (),
                )

            v_new = total_before + new_cash_cents
            target_vals = _compute_target_values(groups, targets_bp, v_new)
            buys, park_cash = _water_fill_buys(groups, new_cash_cents, target_vals, config)
            instructions = []
            for g in groups:
                instructions.extend(
                    _split_buy_to_funds(g, buys[g.group_id], config, "静默期增量注水")
                )
            total_after = total_before + sum(buys.values())
            return RebalancePlan(
                mode="INCREMENTAL_REDIRECT" if overweight else "ZERO_SELL_SHORT_CIRCUIT",
                instructions=tuple(instructions),
                park_cash_cents=park_cash,
                new_cash_cents=new_cash_cents,
                total_aum_before_cents=total_before,
                total_aum_after_cents=total_after,
                group_metrics=_compute_metrics(
                    groups, targets_bp, buys, {}, total_before, total_after
                ),
            )

        # 4. Formal rebalance period (>= rebalance_min_aum_cents)
        cur_vals = {g.group_id: g.effective_value_cents for g in groups}
        balanced_now = _is_balanced(groups, cur_vals, targets_bp, config.weight_deviation_bp)
        if balanced_now and not state.is_annual_check_day and new_cash_cents <= 0:
            return RebalancePlan(
                mode="NO_OP",
                total_aum_before_cents=total_before,
                total_aum_after_cents=total_before,
                group_metrics=_compute_metrics(
                    groups, targets_bp, {}, {}, total_before, total_before
                ),
            )

        # 4.1 Zero-sell short-circuit when new_cash_cents > 0 and not annual check day
        if new_cash_cents > 0 and not state.is_annual_check_day:
            v_new = total_before + new_cash_cents
            target_vals = _compute_target_values(groups, targets_bp, v_new)
            buys_sc, park_sc = _water_fill_buys(groups, new_cash_cents, target_vals, config)
            after_sc = {
                g.group_id: g.effective_value_cents + buys_sc[g.group_id] for g in groups
            }
            still_any_drift = not _is_balanced(
                groups, after_sc, targets_bp, config.weight_deviation_bp, denominator=v_new
            )
            still_overweight = _has_overweight_drift(
                groups, after_sc, v_new, targets_bp, config.weight_deviation_bp
            )
            if (
                balanced_now
                or (park_sc == 0 and not still_any_drift)
                or (park_sc > 0 and not still_overweight)
            ):
                instructions = []
                for g in groups:
                    instructions.extend(
                        _split_buy_to_funds(g, buys_sc[g.group_id], config, "零卖出增量再平衡")
                    )
                total_after = total_before + sum(buys_sc.values())
                return RebalancePlan(
                    mode="ZERO_SELL_SHORT_CIRCUIT",
                    instructions=tuple(instructions),
                    park_cash_cents=park_sc,
                    new_cash_cents=new_cash_cents,
                    total_aum_before_cents=total_before,
                    total_aum_after_cents=total_after,
                    group_metrics=_compute_metrics(
                        groups, targets_bp, buys_sc, {}, total_before, total_after
                    ),
                )

        # 4.2 Two-phase cash-conserving rebalance
        v_new = total_before + new_cash_cents
        target_vals = _compute_target_values(groups, targets_bp, v_new)
        sells: dict[int, int] = {g.group_id: 0 for g in groups}
        notes: list[str] = []
        for g in groups:
            excess = g.effective_value_cents - target_vals[g.group_id]
            if excess >= config.min_trade_amount_cents:
                sell_amt = min(excess, g.sellable_free_value_cents)
                if sell_amt < excess:
                    notes.append(
                        f"{g.code} 受免赎回费额度限制，仅卖出 {sell_amt} 分"
                        f"（超配 {excess} 分，受阻 {excess - sell_amt} 分）"
                    )
                if sell_amt >= config.min_trade_amount_cents:
                    sells[g.group_id] = sell_amt

        available_cash = sum(sells.values()) + new_cash_cents
        post_sell_groups = tuple(
            replace(g, effective_value_cents=g.effective_value_cents - sells[g.group_id])
            for g in groups
        )
        buys, park_cash = _water_fill_buys(post_sell_groups, available_cash, target_vals, config)

        instructions = []
        for g in groups:
            if sells[g.group_id] > 0:
                instructions.extend(
                    _split_sell_to_funds(g, sells[g.group_id], "超配减仓（免赎回费）")
                )
            if buys[g.group_id] > 0:
                instructions.extend(
                    _split_buy_to_funds(g, buys[g.group_id], config, "低配补仓")
                )

        total_after = total_before + sum(buys.values()) - sum(sells.values())
        return RebalancePlan(
            mode="REBALANCE" if instructions else "NO_OP",
            instructions=tuple(instructions),
            park_cash_cents=park_cash,
            new_cash_cents=new_cash_cents,
            total_aum_before_cents=total_before,
            total_aum_after_cents=total_after,
            group_metrics=_compute_metrics(
                groups, targets_bp, buys, sells, total_before, total_after
            ),
            notes=tuple(notes),
        )
