import math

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


def _water_fill_buys(
    groups: tuple[GroupValuation, ...],
    available_cash: int,
    targets: dict[int, int],
    config: InvestConfigData,
    *,
    allow_above_target: bool = False,
) -> tuple[dict[int, int], int]:
    """Allocate available_cash into underweight groups respecting QDII caps."""
    buys: dict[int, int] = {g.group_id: 0 for g in groups}
    caps = {g.group_id: _group_monthly_cap(g, config) for g in groups}
    cash = available_cash

    for _ in range(16):
        if cash <= 0:
            break
        eligibles: list[tuple[GroupValuation, int]] = []
        for g in groups:
            cap = caps[g.group_id]
            already = buys[g.group_id]
            cap_rem = None if cap is None else max(0, cap - already)
            if cap_rem == 0:
                continue
            gap = targets[g.group_id] - (g.effective_value_cents + already)
            if gap > 0:
                room = gap if cap_rem is None else min(gap, cap_rem)
                if room > 0:
                    eligibles.append((g, room))
        if not eligibles and allow_above_target:
            for g in groups:
                cap = caps[g.group_id]
                cap_rem = None if cap is None else max(0, cap - buys[g.group_id])
                if cap_rem is None or cap_rem > 0:
                    room = cash if cap_rem is None else min(cash, cap_rem)
                    if room > 0:
                        eligibles.append((g, room))
        if not eligibles:
            break

        total_room = sum(room for _, room in eligibles)
        if total_room <= 0:
            break

        spent_round = 0
        for g, room in eligibles:
            share = (cash * room) // total_room
            alloc = min(room, share, cash - spent_round)
            if alloc > 0:
                buys[g.group_id] += alloc
                spent_round += alloc

        # Distribute rounding dust 1 cent at a time to highest-room eligible
        dust = cash - spent_round
        if spent_round == 0 and dust > 0:
            for g, room in sorted(eligibles, key=lambda x: -x[1]):
                alloc = min(room, dust)
                if alloc > 0:
                    buys[g.group_id] += alloc
                    spent_round += alloc
                    dust -= alloc
                if dust <= 0:
                    break

        cash -= spent_round
        if spent_round == 0:
            break

    # Filter dust < min_trade_amount_cents; merge into largest-room uncapped group if possible
    dust_pool = 0
    for g in groups:
        gid = g.group_id
        if 0 < buys[gid] < config.min_trade_amount_cents:
            dust_pool += buys[gid]
            buys[gid] = 0

    if dust_pool > 0:
        best_gid: int | None = None
        best_room = 0
        for g in groups:
            gid = g.group_id
            cap = caps[gid]
            cap_rem = None if cap is None else max(0, cap - buys[gid])
            gap_rem = max(0, targets[gid] - (g.effective_value_cents + buys[gid]))
            room = gap_rem if cap_rem is None else min(gap_rem, cap_rem)
            if room >= dust_pool and buys[gid] + dust_pool >= config.min_trade_amount_cents:
                if room > best_room:
                    best_room = room
                    best_gid = gid
        if best_gid is not None:
            buys[best_gid] += dust_pool
        else:
            cash += dust_pool

    return buys, cash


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
        before_bp = (before_val * 10000) // total_before if total_before > 0 else 0
        after_bp = (after_val * 10000) // total_after if total_after > 0 else 0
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
) -> bool:
    total = sum(values_by_gid.values())
    if total <= 0:
        return True

    l1_cur: dict[str, int] = {"EQUITY": 0, "GOLD": 0, "BOND": 0}
    l1_tgt: dict[str, int] = {"EQUITY": 0, "GOLD": 0, "BOND": 0}
    for g in groups:
        cur_bp = (values_by_gid[g.group_id] * 10000) // total
        tgt_bp = targets_bp[g.group_id]
        if abs(cur_bp - tgt_bp) >= deviation_bp:
            return False
        l1_cur[g.asset_class] = l1_cur.get(g.asset_class, 0) + values_by_gid[g.group_id]
        l1_tgt[g.asset_class] = l1_tgt.get(g.asset_class, 0) + tgt_bp

    for ac in ("EQUITY", "GOLD", "BOND"):
        ac_bp = (l1_cur[ac] * 10000) // total
        if abs(ac_bp - l1_tgt[ac]) >= deviation_bp:
            return False
    return True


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

        # 2. Small-AUM silent period (< rebalance_min_aum_cents): NO SELLS allowed
        if total_before < config.rebalance_min_aum_cents:
            cur_vals = {g.group_id: g.effective_value_cents for g in groups}
            overweight_codes = [
                g.code
                for g in groups
                if ((cur_vals[g.group_id] * 10000) // total_before) - targets_bp[g.group_id]
                >= config.weight_deviation_bp
            ]
            overweight = bool(overweight_codes)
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

        # 3. Formal rebalance period (>= rebalance_min_aum_cents)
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

        # 3.1 Zero-sell short-circuit when new_cash_cents > 0 and not annual check day
        if new_cash_cents > 0 and not state.is_annual_check_day:
            v_new = total_before + new_cash_cents
            target_vals = _compute_target_values(groups, targets_bp, v_new)
            buys_sc, park_sc = _water_fill_buys(groups, new_cash_cents, target_vals, config)
            after_sc = {
                g.group_id: g.effective_value_cents + buys_sc[g.group_id] for g in groups
            }
            if (
                _is_balanced(groups, after_sc, targets_bp, config.weight_deviation_bp)
                or balanced_now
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

        # 3.2 Two-phase cash-conserving rebalance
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
        buys, park_cash = _water_fill_buys(groups, available_cash, target_vals, config)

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
