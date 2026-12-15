"""Phase 5B & 5C investment dashboard, evaluation, CRUD, sync, webhook, and VLM reconcile API."""

import asyncio
import inspect
import logging
import time
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_db
from app.core.config import settings
from app.core.constants import SHANGHAI_TZ
from app.core.database import AsyncSessionLocal
from app.models.invest import (
    InvestCashBucket,
    InvestConfig,
    InvestDcaSchedule,
    InvestFund,
    InvestGroup,
    InvestLot,
    InvestNavHistory,
    InvestStrategyRule,
)
from app.models.user import User
from app.schemas.invest import (
    CashBucketCreate,
    CashBucketOut,
    CashBucketUpdate,
    ComparisonRowOut,
    DcaImportCommitRequest,
    DcaImportCommitResponse,
    DcaScreenshotResponse,
    DcaSuggestItemOut,
    DcaSuggestRequest,
    DcaSuggestResponse,
    EvaluateRequest,
    GroupWeightsUpdate,
    InvestConfigOut,
    InvestConfigUpdate,
    InvestFundCreate,
    InvestFundOut,
    InvestFundUpdate,
    InvestGroupCreate,
    InvestGroupOut,
    InvestLotOut,
    InvestOverviewOut,
    L1MetricOut,
    L2MetricOut,
    ManualTradeCreate,
    MilestoneItemOut,
    MilestoneSimulateRequest,
    MilestoneSimulateResponse,
    RebalancePlanOut,
    ReconcileCommitRequest,
    ReconcileCommitResponse,
    ReconcileScreenshotResponse,
    StrategyRuleCreate,
    StrategyRuleOut,
    TradeInstructionOut,
)
from app.services.invest import (
    InvariantVerifier,
    InvariantViolationError,
    PortfolioState,
    RebalancePlan,
    RebalanceSolver,
    ValuationProvider,
    seed_default_invest_portfolio,
)
from app.services.invest.calendar import is_cn_trading_day
from app.services.invest.dca_sync import handle_dca_webhook, run_dca_prebooking
from app.services.invest.nav_sync import (
    settle_pending_lots,
    sync_active_fund_navs,
    sync_single_fund_nav,
)
from app.services.invest.reconcile import (
    build_dca_import_preview,
    build_reconcile_diffs,
    commit_dca_import,
    commit_reconcile,
    parse_dca_screenshot,
    parse_holdings_screenshot,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/invest", tags=["invest"])

_NAV_SELF_HEAL_COOLDOWN_SEC = 600.0
_last_auto_nav_sync_ts = 0.0
_bg_nav_tasks: set[asyncio.Task[None]] = set()


def _prev_cn_trading_day(d: date) -> date:
    cur = d - timedelta(days=1)
    while not is_cn_trading_day(cur):
        cur -= timedelta(days=1)
    return cur


async def _background_self_heal_navs() -> None:
    try:
        async with AsyncSessionLocal() as session:
            await sync_active_fund_navs(session)
            await settle_pending_lots(session)
    except Exception as exc:
        logger.warning("Background NAV self-heal failed: %s", exc)


def _maybe_schedule_nav_self_heal(
    active_funds: list[InvestFund],
    nav_info: dict[str, tuple[int, date | None]],
    now_sh: datetime,
) -> None:
    global _last_auto_nav_sync_ts
    if settings.APP_ENV == "test" or not active_funds:
        return
    now_ts = time.monotonic()
    if now_ts - _last_auto_nav_sync_ts < _NAV_SELF_HEAL_COOLDOWN_SEC:
        return
    prev_td = _prev_cn_trading_day(now_sh.date())
    after_evening = (now_sh.hour, now_sh.minute) >= (21, 30)
    needs_sync = any(
        nav_info.get(f.fund_code, (10000, None))[1] is None
        or (after_evening and (nav_info[f.fund_code][1] or date.min) < prev_td)
        for f in active_funds
    )
    if not needs_sync:
        return
    _last_auto_nav_sync_ts = now_ts
    task = asyncio.create_task(_background_self_heal_navs())
    _bg_nav_tasks.add(task)
    task.add_done_callback(_bg_nav_tasks.discard)

DbDep = Annotated[AsyncSession, Depends(get_db)]
UserDep = Annotated[User, Depends(get_current_user)]
UploadDep = Annotated[UploadFile, File(...)]

MAX_SCREENSHOT_BYTES = 8 * 1024 * 1024
ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}


# ---------------------------------------------------------------------------
# Phase 5B schemas (kept here for backward compatibility)
# ---------------------------------------------------------------------------


class DcaWebhookPayload(BaseModel):
    event_type: Literal["DCA_SUCCESS", "DCA_FAILED"]
    raw_text: str = Field(min_length=1, max_length=2000)
    occurred_at: datetime
    fund_code: str | None = Field(default=None, max_length=16)


class DcaWebhookResponse(BaseModel):
    matched: bool
    lot_id: int | None
    fund_code: str | None
    new_status: str | None
    alert_title: str | None = None
    alert_body: str | None = None


class SyncNavResponse(BaseModel):
    total_funds: int
    synced_count: int
    failed_codes: list[str]
    settled_buy_count: int
    settled_sell_count: int


class SyncDcaPrebookPayload(BaseModel):
    target_date: date | None = None


class SyncDcaPrebookResponse(BaseModel):
    target_date: date
    skipped: bool
    created_count: int
    skipped_existing_count: int


class DcaScheduleCreate(BaseModel):
    fund_id: int
    amount_cents: int = Field(gt=0, le=9_999_999_999)
    frequency: Literal["TRADING_DAILY", "BIWEEKLY", "MONTHLY_DAYS"]
    anchor_date: date | None = None
    schedule_days: list[int] = Field(default_factory=list)
    match_keyword: str = Field(default="", max_length=128)
    is_active: bool = True


class DcaScheduleUpdate(BaseModel):
    amount_cents: int | None = Field(default=None, gt=0, le=9_999_999_999)
    frequency: Literal["TRADING_DAILY", "BIWEEKLY", "MONTHLY_DAYS"] | None = None
    anchor_date: date | None = None
    schedule_days: list[int] | None = None
    match_keyword: str | None = Field(default=None, max_length=128)
    is_active: bool | None = None


class DcaScheduleOut(BaseModel):
    id: int
    fund_id: int
    amount_cents: int
    frequency: str
    anchor_date: date | None = None
    schedule_days: list[int]
    match_keyword: str
    is_active: bool

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _format_plan_out(state: PortfolioState, plan: RebalancePlan) -> RebalancePlanOut:
    group_name_by_id = {g.group_id: g.name for g in state.groups}
    fund_limit_by_id = {
        f.fund_id: f.daily_purchase_limit_cents for g in state.groups for f in g.funds
    }
    instructions_out: list[TradeInstructionOut] = []
    for inst in plan.instructions:
        platform_label = (
            "招行 App"
            if (inst.account_id or "CMB").upper() == "CMB"
            else (inst.account_id if inst.account_id.endswith("App") else f"{inst.account_id} App")
        )
        if inst.action == "BUY":
            if inst.split_days and inst.split_days > 1:
                limit = fund_limit_by_id.get(inst.fund_id)
                if limit and limit > 0:
                    full_days = inst.amount_cents // limit
                    tail_cents = inst.amount_cents % limit
                    if tail_cents == 0:
                        exec_note = (
                            f"请在{platform_label}连续 {full_days} 个交易日，"
                            f"每日买入 ¥{limit / 100:.2f}（单日限购 ¥{limit / 100:.2f}）"
                        )
                    else:
                        exec_note = (
                            f"请在{platform_label}分 {inst.split_days} 天买入："
                            f"前 {full_days} 个交易日每日 ¥{limit / 100:.2f}，"
                            f"最后 1 天补足 ¥{tail_cents / 100:.2f}"
                        )
                else:
                    daily = inst.amount_cents // inst.split_days
                    exec_note = (
                        f"请在{platform_label}分 {inst.split_days} 个交易日买入"
                        f"（约 {daily / 100:.2f} 元/日）"
                    )
            else:
                exec_note = f"在{platform_label}一次性买入 {inst.amount_cents / 100:.2f} 元"
        else:
            exec_note = (
                f"在{platform_label}卖出 {inst.amount_cents / 100:.2f} 元（仅使用免赎回费份额）"
            )
        instructions_out.append(
            TradeInstructionOut(
                action=inst.action,
                group_id=inst.group_id,
                group_code=inst.group_code,
                fund_id=inst.fund_id,
                fund_code=inst.fund_code,
                fund_name=inst.fund_name,
                account_id=inst.account_id,
                amount_cents=inst.amount_cents,
                split_days=inst.split_days,
                reason=inst.reason,
                execution_note=exec_note,
            )
        )

    comparison_rows = [
        ComparisonRowOut(
            group_id=m.group_id,
            code=m.code,
            name=group_name_by_id.get(m.group_id, m.code),
            before_value_cents=m.before_value_cents,
            delta_cents=m.after_value_cents - m.before_value_cents,
            after_value_cents=m.after_value_cents,
            before_weight_bp=m.before_weight_bp,
            after_weight_bp=m.after_weight_bp,
            target_weight_bp=m.target_weight_bp,
        )
        for m in plan.group_metrics
    ]

    if plan.mode == "NO_OP":
        summary = "当前组合权重处于目标容忍区间内，无需任何调仓操作。"
    elif plan.mode == "COLD_START":
        summary = f"冷启动建仓：将 {plan.new_cash_cents / 100:.2f} 元按目标权重分配买入。"
    elif plan.mode == "INCREMENTAL_REDIRECT":
        summary = (
            "当前偏离暂不触发卖出（低于最小卖出额或处于静默保护期），"
            "建议后续定投/新增资金向低配分组倾斜。"
        )
    elif plan.mode == "ZERO_SELL_SHORT_CIRCUIT":
        summary = (
            f"零卖出增量再平衡：新增 {plan.new_cash_cents / 100:.2f} 元全部注水低配资产，"
            "免去存量卖出摩擦。"
        )
    else:
        summary = "触发再平衡：已生成免赎回费卖出与低配补仓指令。"

    if plan.park_cash_cents > 0:
        summary += f" 另有 {plan.park_cash_cents / 100:.2f} 元受限购/最小交易额限制暂存货币过渡。"

    return RebalancePlanOut(
        mode=plan.mode,
        summary=summary,
        instructions=instructions_out,
        park_cash_cents=plan.park_cash_cents,
        new_cash_cents=plan.new_cash_cents,
        total_aum_before_cents=plan.total_aum_before_cents,
        total_aum_after_cents=plan.total_aum_after_cents,
        notes=list(plan.notes),
        comparison_rows=comparison_rows,
    )


def _solve_and_verify(
    state: PortfolioState, new_cash_cents: int = 0
) -> RebalancePlanOut:
    plan = RebalanceSolver().solve(state, new_cash_cents=new_cash_cents)
    try:
        InvariantVerifier().verify(state, plan)
    except InvariantViolationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Rebalance invariant violation: {exc}",
        ) from exc
    return _format_plan_out(state, plan)


# ---------------------------------------------------------------------------
# Phase 5C: Overview & Evaluate
# ---------------------------------------------------------------------------


@router.get("/overview", response_model=InvestOverviewOut)
async def get_invest_overview(
    db: DbDep,
    current_user: UserDep,
) -> InvestOverviewOut:
    await seed_default_invest_portfolio(db, current_user.id)
    await db.commit()

    now_sh = datetime.now(SHANGHAI_TZ)
    today_sh = now_sh.date()
    state = await ValuationProvider().load_portfolio_state(
        db, current_user.id, as_of_date=today_sh
    )
    default_plan = _solve_and_verify(state, new_cash_cents=0)

    # L1 metrics
    l1_agg: dict[str, dict[str, int]] = {}
    for g in state.groups:
        bucket = l1_agg.setdefault(g.asset_class, {"target_bp": 0, "val": 0})
        bucket["target_bp"] += g.target_weight_bp
        bucket["val"] += g.effective_value_cents

    l1_metrics: list[L1MetricOut] = []
    for ac in ("EQUITY", "GOLD", "BOND"):
        if ac not in l1_agg:
            continue
        t_bp = l1_agg[ac]["target_bp"]
        val = l1_agg[ac]["val"]
        cur_bp = (
            (val * 10000 + state.total_aum_cents // 2) // state.total_aum_cents
            if state.total_aum_cents > 0
            else 0
        )
        l1_metrics.append(
            L1MetricOut(
                asset_class=ac,
                target_weight_bp=t_bp,
                current_weight_bp=cur_bp,
                deviation_bp=cur_bp - t_bp,
                effective_value_cents=val,
            )
        )

    # L2 metrics
    l2_metrics: list[L2MetricOut] = []
    for g in state.groups:
        cur_bp = (
            (g.effective_value_cents * 10000 + state.total_aum_cents // 2)
            // state.total_aum_cents
            if state.total_aum_cents > 0
            else 0
        )
        target_val = (state.total_aum_cents * g.target_weight_bp) // 10000
        l2_metrics.append(
            L2MetricOut(
                group_id=g.group_id,
                asset_class=g.asset_class,
                code=g.code,
                name=g.name,
                target_weight_bp=g.target_weight_bp,
                current_weight_bp=cur_bp,
                deviation_bp=cur_bp - g.target_weight_bp,
                effective_value_cents=g.effective_value_cents,
                target_value_cents=target_val,
                sellable_free_value_cents=g.sellable_free_value_cents,
                is_qdii=g.is_qdii,
                upper_threshold_bp=g.upper_threshold_bp,
                lower_threshold_bp=g.lower_threshold_bp,
            )
        )

    # Funds detail + AI penetration
    db_funds = (
        await db.scalars(
            select(InvestFund)
            .where(InvestFund.user_id == current_user.id)
            .order_by(InvestFund.group_id.asc(), InvestFund.id.asc())
        )
    ).all()
    group_code_by_id = {g.group_id: g.code for g in state.groups}
    fund_val_by_id = {f.fund_id: f for g in state.groups for f in g.funds}

    fund_codes = list({f.fund_code for f in db_funds})
    nav_history_by_code: dict[str, list[tuple[int, date, datetime | None]]] = {}
    if fund_codes:
        nav_rows = (
            await db.execute(
                select(
                    InvestNavHistory.fund_code,
                    InvestNavHistory.nav_1e4,
                    InvestNavHistory.nav_date,
                    InvestNavHistory.fetched_at,
                )
                .where(InvestNavHistory.fund_code.in_(fund_codes))
                .order_by(InvestNavHistory.fund_code, InvestNavHistory.nav_date.desc())
            )
        ).all()
        for code, nav_1e4, nav_date, fetched_at in nav_rows:
            bucket = nav_history_by_code.setdefault(code, [])
            if len(bucket) < 2 and nav_1e4 and nav_1e4 > 0:
                bucket.append((int(nav_1e4), nav_date, fetched_at))
    nav_info: dict[str, tuple[int, date | None]] = {
        code: (rows[0][0], rows[0][1]) for code, rows in nav_history_by_code.items() if rows
    }

    lots = (
        await db.scalars(select(InvestLot).where(InvestLot.user_id == current_user.id))
    ).all()

    funds_out: list[InvestFundOut] = []
    ai_weighted_sum = 0
    total_cost_cents = 0
    total_pnl_cents = 0
    total_daily_pnl_cents = 0
    any_today_pnl = False
    today_sh = datetime.now(SHANGHAI_TZ).date()
    yesterday_sh = today_sh - timedelta(days=1)
    pnl_bp_by_fund: dict[int, tuple[int, int]] = {}
    heal_funds: list[InvestFund] = []
    for f in db_funds:
        f_lots = [lt for lt in lots if lt.fund_id == f.id]
        confirmed_shares = sum(
            lt.remaining_shares_1e2 for lt in f_lots if lt.status == "CONFIRMED"
        )
        pending_buy = sum(
            lt.amount_cents for lt in f_lots if lt.status in ("PENDING_BUY", "DEDUCTED")
        )
        pending_sell = sum(lt.amount_cents for lt in f_lots if lt.status == "PENDING_SELL")
        gross_confirmed_cost = sum(
            (lt.amount_cents * lt.remaining_shares_1e2) // lt.shares_1e2
            for lt in f_lots
            if lt.status == "CONFIRMED" and (lt.shares_1e2 or 0) > 0
        )
        cash_div_offset = sum(
            -lt.amount_cents
            for lt in f_lots
            if lt.status == "CONFIRMED" and (lt.shares_1e2 or 0) == 0 and lt.amount_cents < 0
        )
        confirmed_cost = max(0, gross_confirmed_cost - cash_div_offset)
        cost_cents = confirmed_cost + pending_buy
        nav_1e4, nav_date = nav_info.get(f.fund_code, (10000, None))
        fv = fund_val_by_id.get(f.id)
        if fv is not None:
            eff_val = fv.effective_value_cents
            free_val = fv.sellable_free_value_cents
        else:
            confirmed_cents = (confirmed_shares * nav_1e4 + 5000) // 10000
            eff_val = max(0, confirmed_cents + pending_buy - pending_sell)
            free_val = 0
        pnl_cents = eff_val - cost_cents
        if confirmed_cost > 0:
            raw_bp = pnl_cents * 10000
            half = confirmed_cost // 2
            pnl_bp = (
                (raw_bp + half) // confirmed_cost
                if raw_bp >= 0
                else -((-raw_bp + half) // confirmed_cost)
            )
        else:
            pnl_bp = 0
        hist_pairs = nav_history_by_code.get(f.fund_code, [])
        daily_pnl_cents: int | None = None
        daily_return_bp: int | None = None
        daily_pnl_is_today = False
        prev_nav_date: date | None = None
        latest_fetched = hist_pairs[0][2] if hist_pairs else None
        if latest_fetched is not None:
            if latest_fetched.tzinfo is None:
                latest_fetched = latest_fetched.replace(tzinfo=UTC)
            seen_date_sh: date | None = latest_fetched.astimezone(SHANGHAI_TZ).date()
        else:
            seen_date_sh = nav_date
        eligible_daily_shares = sum(
            lt.remaining_shares_1e2
            for lt in f_lots
            if lt.status == "CONFIRMED" and (nav_date is None or lt.trade_date < nav_date)
        )
        if seen_date_sh is not None and seen_date_sh < yesterday_sh:
            daily_pnl_cents = 0
            daily_return_bp = 0
            prev_nav_date = hist_pairs[1][1] if len(hist_pairs) >= 2 else None
        elif len(hist_pairs) >= 2 and hist_pairs[1][0] > 0:
            prev_nav_1e4, prev_nav_date, _ = hist_pairs[1]
            daily_pnl_is_today = seen_date_sh == today_sh
            daily_return_bp = ((nav_1e4 - prev_nav_1e4) * 10000) // prev_nav_1e4
            raw_daily = eligible_daily_shares * (nav_1e4 - prev_nav_1e4)
            daily_pnl_cents = (
                (raw_daily + 5000) // 10000
                if raw_daily >= 0
                else -((-raw_daily + 5000) // 10000)
            )
        if f.status == "ACTIVE" or confirmed_shares > 0 or pending_buy > 0:
            heal_funds.append(f)
        if f.status == "ACTIVE":
            total_cost_cents += cost_cents
            total_pnl_cents += pnl_cents
            if daily_pnl_cents is not None:
                total_daily_pnl_cents += daily_pnl_cents
            if daily_pnl_is_today:
                any_today_pnl = True
            ai_weighted_sum += eff_val * f.ai_exposure_bp
        pnl_bp_by_fund[f.id] = (cost_cents, pnl_bp)

        funds_out.append(
            InvestFundOut(
                id=f.id,
                group_id=f.group_id,
                group_code=group_code_by_id.get(f.group_id, "") if f.group_id else "",
                account_id=f.account_id,
                fund_code=f.fund_code,
                fund_name=f.fund_name,
                buy_fee_bp=f.buy_fee_bp,
                annual_fee_bp=f.annual_fee_bp,
                daily_purchase_limit_cents=f.daily_purchase_limit_cents,
                free_redemption_days=f.free_redemption_days,
                settle_days=f.settle_days,
                buy_priority=f.buy_priority,
                sell_priority=f.sell_priority,
                ai_exposure_bp=f.ai_exposure_bp,
                status=f.status,
                dividend_mode=f.dividend_mode,
                latest_nav_1e4=nav_1e4,
                latest_nav_date=nav_date,
                confirmed_shares_1e2=confirmed_shares,
                effective_value_cents=eff_val,
                sellable_free_value_cents=free_val,
                pending_buy_cents=pending_buy,
                pending_sell_cents=pending_sell,
                cost_cents=cost_cents,
                unrealized_pnl_cents=pnl_cents,
                unrealized_pnl_bp=pnl_bp,
                daily_pnl_cents=daily_pnl_cents,
                daily_return_bp=daily_return_bp,
                daily_pnl_is_today=daily_pnl_is_today,
                prev_nav_date=prev_nav_date,
            )
        )

    fund_map = {f.id: f for f in db_funds}
    raw_rules = (
        await db.scalars(
            select(InvestStrategyRule)
            .where(InvestStrategyRule.user_id == current_user.id)
            .order_by(InvestStrategyRule.id.asc())
        )
    ).all()
    strategy_rules_out = [
        _build_strategy_rule_out(
            r,
            fund_map.get(r.fund_id),
            *pnl_bp_by_fund.get(r.fund_id, (0, 0)),
        )
        for r in raw_rules
        if r.fund_id in fund_map
    ]

    ai_penetration_bp = (
        ai_weighted_sum // state.total_aum_cents if state.total_aum_cents > 0 else 0
    )
    _maybe_schedule_nav_self_heal(
        heal_funds,
        nav_info,
        now_sh,
    )

    failed_since = today_sh - timedelta(days=3)
    recent_failed = await db.scalar(
        select(func.count(InvestLot.id)).where(
            InvestLot.user_id == current_user.id,
            InvestLot.status == "FAILED",
            InvestLot.trade_date >= failed_since,
        )
    )

    cash_buckets = (
        await db.scalars(
            select(InvestCashBucket)
            .where(InvestCashBucket.user_id == current_user.id)
            .order_by(InvestCashBucket.id.asc())
        )
    ).all()

    return InvestOverviewOut(
        config=InvestConfigOut(
            cold_start_min_aum_cents=state.config.cold_start_min_aum_cents,
            rebalance_min_aum_cents=state.config.rebalance_min_aum_cents,
            weight_deviation_bp=state.config.weight_deviation_bp,
            min_trade_amount_cents=state.config.min_trade_amount_cents,
            min_sell_amount_cents=state.config.min_sell_amount_cents,
            qdii_sell_buffer_bp=state.config.qdii_sell_buffer_bp,
            monthly_trading_days=state.config.monthly_trading_days,
            annual_check_mmdd=state.config.annual_check_mmdd,
        ),
        total_active_aum_cents=state.total_aum_cents,
        legacy_ignored_aum_cents=state.legacy_ignored_aum_cents,
        total_cost_cents=total_cost_cents,
        total_unrealized_pnl_cents=total_pnl_cents,
        total_daily_pnl_cents=total_daily_pnl_cents,
        total_daily_pnl_is_today=any_today_pnl,
        ai_penetration_bp=ai_penetration_bp,
        recent_failed_dca_count=int(recent_failed or 0),
        l1_metrics=l1_metrics,
        l2_metrics=l2_metrics,
        funds=funds_out,
        cash_buckets=[CashBucketOut.model_validate(b) for b in cash_buckets],
        strategy_rules=strategy_rules_out,
        default_plan=default_plan,
    )


@router.post("/evaluate", response_model=RebalancePlanOut)
async def evaluate_rebalance(
    payload: EvaluateRequest,
    db: DbDep,
    current_user: UserDep,
) -> RebalancePlanOut:
    await seed_default_invest_portfolio(db, current_user.id)
    await db.commit()

    as_of = payload.as_of_date or datetime.now(SHANGHAI_TZ).date()
    state = await ValuationProvider().load_portfolio_state(
        db, current_user.id, as_of_date=as_of
    )
    return _solve_and_verify(state, new_cash_cents=payload.new_cash_cents)


# ---------------------------------------------------------------------------
# Phase 5C: Config, Group Weights, Funds
# ---------------------------------------------------------------------------


@router.put("/config", response_model=InvestConfigOut)
async def update_invest_config(
    payload: InvestConfigUpdate,
    db: DbDep,
    current_user: UserDep,
) -> InvestConfigOut:
    await seed_default_invest_portfolio(db, current_user.id)
    cfg = await db.scalar(select(InvestConfig).where(InvestConfig.user_id == current_user.id))
    assert cfg is not None
    for field, val in payload.model_dump(exclude_unset=True).items():
        setattr(cfg, field, val)
    await db.commit()
    await db.refresh(cfg)
    return InvestConfigOut(
        cold_start_min_aum_cents=cfg.cold_start_min_aum_cents,
        rebalance_min_aum_cents=cfg.rebalance_min_aum_cents,
        weight_deviation_bp=cfg.weight_deviation_bp,
        min_trade_amount_cents=cfg.min_trade_amount_cents,
        min_sell_amount_cents=cfg.min_sell_amount_cents,
        qdii_sell_buffer_bp=cfg.qdii_sell_buffer_bp,
        monthly_trading_days=cfg.monthly_trading_days,
        annual_check_mmdd=cfg.annual_check_mmdd,
    )


@router.post("/groups", response_model=InvestGroupOut, status_code=status.HTTP_201_CREATED)
async def create_invest_group(
    payload: InvestGroupCreate,
    db: DbDep,
    current_user: UserDep,
) -> InvestGroup:
    await seed_default_invest_portfolio(db, current_user.id)
    existing_codes = set(
        (
            await db.scalars(
                select(InvestGroup.code).where(InvestGroup.user_id == current_user.id)
            )
        ).all()
    )
    max_sort = (
        await db.scalar(
            select(func.max(InvestGroup.sort_order)).where(
                InvestGroup.user_id == current_user.id
            )
        )
    ) or 0
    while True:
        code = f"CUSTOM_{uuid.uuid4().hex[:6].upper()}"
        if code not in existing_codes:
            break
    grp = InvestGroup(
        user_id=current_user.id,
        asset_class=payload.asset_class,
        code=code,
        name=payload.name.strip(),
        target_weight_bp=payload.target_weight_bp,
        sort_order=int(max_sort) + 1,
    )
    db.add(grp)
    await db.commit()
    await db.refresh(grp)
    return grp


@router.put("/groups/weights", status_code=status.HTTP_200_OK)
async def update_group_weights(
    payload: GroupWeightsUpdate,
    db: DbDep,
    current_user: UserDep,
) -> dict[str, str]:
    groups = (
        await db.scalars(select(InvestGroup).where(InvestGroup.user_id == current_user.id))
    ).all()
    by_id = {g.id: g for g in groups}
    req_ids = [item.group_id for item in payload.weights]
    if len(req_ids) != len(set(req_ids)):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="存在重复的分组 ID",
        )
    if set(req_ids) != set(by_id.keys()):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="必须提交当前用户的全部分组权重",
        )
    if sum(item.target_weight_bp for item in payload.weights) != 10000:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="目标权重总和必须严格等于 10000 bp (100%)",
        )
    for item in payload.weights:
        grp = by_id[item.group_id]
        grp.target_weight_bp = item.target_weight_bp
        if item.is_qdii is not None:
            grp.is_qdii = item.is_qdii
        if item.upper_threshold_bp is not None:
            grp.upper_threshold_bp = item.upper_threshold_bp
        if item.lower_threshold_bp is not None:
            grp.lower_threshold_bp = item.lower_threshold_bp
    await db.commit()
    return {"status": "ok"}


@router.get("/funds")
async def list_funds(
    db: DbDep,
    current_user: UserDep,
) -> list[dict]:
    funds = (
        await db.scalars(
            select(InvestFund)
            .where(InvestFund.user_id == current_user.id)
            .order_by(InvestFund.group_id.asc(), InvestFund.id.asc())
        )
    ).all()
    return [
        {
            "id": f.id,
            "group_id": f.group_id,
            "fund_code": f.fund_code,
            "fund_name": f.fund_name,
            "buy_fee_bp": f.buy_fee_bp,
            "annual_fee_bp": f.annual_fee_bp,
            "daily_purchase_limit_cents": f.daily_purchase_limit_cents,
            "free_redemption_days": f.free_redemption_days,
            "settle_days": f.settle_days,
            "account_id": f.account_id,
            "buy_priority": f.buy_priority,
            "sell_priority": f.sell_priority,
            "ai_exposure_bp": f.ai_exposure_bp,
            "status": f.status,
            "dividend_mode": f.dividend_mode,
        }
        for f in funds
    ]


@router.post("/funds", status_code=status.HTTP_201_CREATED)
async def create_fund(
    payload: InvestFundCreate,
    db: DbDep,
    current_user: UserDep,
) -> dict:
    if payload.status == "ACTIVE" and payload.group_id is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="活跃基金必须指定所属分组",
        )
    if payload.group_id is not None:
        group = await db.scalar(
            select(InvestGroup).where(
                InvestGroup.id == payload.group_id, InvestGroup.user_id == current_user.id
            )
        )
        if group is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Group not found")
    fund = InvestFund(
        user_id=current_user.id,
        group_id=payload.group_id,
        account_id=payload.account_id.strip(),
        fund_code=payload.fund_code.strip(),
        fund_name=payload.fund_name.strip(),
        buy_fee_bp=payload.buy_fee_bp,
        annual_fee_bp=payload.annual_fee_bp,
        daily_purchase_limit_cents=payload.daily_purchase_limit_cents,
        free_redemption_days=payload.free_redemption_days,
        settle_days=payload.settle_days,
        buy_priority=payload.buy_priority,
        sell_priority=payload.sell_priority,
        ai_exposure_bp=payload.ai_exposure_bp,
        status=payload.status,
        dividend_mode=payload.dividend_mode,
    )
    db.add(fund)
    await db.commit()
    await db.refresh(fund)
    try:
        await sync_single_fund_nav(db, fund.fund_code)
    except Exception:
        pass
    return {"id": fund.id, "fund_code": fund.fund_code, "fund_name": fund.fund_name}


@router.patch("/funds/{fund_id}")
async def update_fund(
    fund_id: int,
    payload: InvestFundUpdate,
    db: DbDep,
    current_user: UserDep,
) -> dict:
    fund = await db.scalar(
        select(InvestFund).where(InvestFund.id == fund_id, InvestFund.user_id == current_user.id)
    )
    if fund is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Fund not found")
    for field, val in payload.model_dump(exclude_unset=True).items():
        setattr(fund, field, val)
    if fund.status == "ACTIVE" and fund.group_id is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="活跃基金必须绑定所属配置分组后才能启用",
        )
    await db.commit()
    return {"id": fund.id, "status": fund.status}


@router.delete("/funds/{fund_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_fund(
    fund_id: int,
    db: DbDep,
    current_user: UserDep,
) -> None:
    fund = await db.scalar(
        select(InvestFund).where(InvestFund.id == fund_id, InvestFund.user_id == current_user.id)
    )
    if fund is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Fund not found")
    await db.delete(fund)
    await db.commit()


def _build_strategy_rule_out(
    rule: InvestStrategyRule,
    fund: InvestFund | None,
    cost_cents: int,
    current_return_bp: int,
) -> StrategyRuleOut:
    threshold = abs(rule.trigger_return_bp)
    triggered = False
    trigger_message = "未触发"
    action_text = (
        f"{rule.action_value}%"
        if rule.action_mode == "PERCENT"
        else f"¥{rule.action_value / 100:.2f}"
    )
    if rule.is_active and cost_cents > 0:
        if rule.rule_type == "TAKE_PROFIT" and current_return_bp >= threshold:
            triggered = True
            trigger_message = f"已达止盈 +{threshold / 100:.2f}%，建议卖出 {action_text}"
        elif rule.rule_type == "BUY_DIP" and current_return_bp <= -threshold:
            triggered = True
            trigger_message = f"已达回撤 -{threshold / 100:.2f}%，建议加仓 {action_text}"
    return StrategyRuleOut(
        id=rule.id,
        fund_id=rule.fund_id,
        fund_code=fund.fund_code if fund else "",
        fund_name=fund.fund_name if fund else "",
        rule_type=rule.rule_type,
        trigger_return_bp=rule.trigger_return_bp,
        action_mode=rule.action_mode,
        action_value=rule.action_value,
        note=rule.note,
        is_active=rule.is_active,
        current_return_bp=current_return_bp,
        triggered=triggered,
        trigger_message=trigger_message,
    )


async def _compute_strategy_fund_metrics(
    db: AsyncSession,
    user_id: int,
    funds: list[InvestFund],
) -> dict[int, tuple[int, int]]:
    if not funds:
        return {}
    fund_ids = [f.id for f in funds]
    fund_codes = list({f.fund_code for f in funds})
    lots = (
        await db.scalars(
            select(InvestLot).where(InvestLot.user_id == user_id, InvestLot.fund_id.in_(fund_ids))
        )
    ).all()
    nav_by_code: dict[str, int] = {}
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
    metrics: dict[int, tuple[int, int]] = {}
    for f in funds:
        f_lots = [lt for lt in lots if lt.fund_id == f.id]
        confirmed_shares = sum(
            lt.remaining_shares_1e2 for lt in f_lots if lt.status == "CONFIRMED"
        )
        pending_buy = sum(
            lt.amount_cents for lt in f_lots if lt.status in ("PENDING_BUY", "DEDUCTED")
        )
        pending_sell = sum(lt.amount_cents for lt in f_lots if lt.status == "PENDING_SELL")
        confirmed_cost = sum(
            (lt.amount_cents * lt.remaining_shares_1e2) // lt.shares_1e2
            for lt in f_lots
            if lt.status == "CONFIRMED" and (lt.shares_1e2 or 0) > 0
        )
        cost_cents = confirmed_cost + pending_buy
        nav_1e4 = nav_by_code.get(f.fund_code, 10000)
        eff_val = max(0, (confirmed_shares * nav_1e4) // 10000 + pending_buy - pending_sell)
        pnl_bp = ((eff_val - cost_cents) * 10000) // cost_cents if cost_cents > 0 else 0
        metrics[f.id] = (cost_cents, pnl_bp)
    return metrics


@router.get("/strategy-rules", response_model=list[StrategyRuleOut])
async def list_strategy_rules(
    db: DbDep,
    current_user: UserDep,
) -> list[StrategyRuleOut]:
    rules = (
        await db.scalars(
            select(InvestStrategyRule)
            .where(InvestStrategyRule.user_id == current_user.id)
            .order_by(InvestStrategyRule.id.asc())
        )
    ).all()
    funds = list(
        (await db.scalars(select(InvestFund).where(InvestFund.user_id == current_user.id))).all()
    )
    fund_map = {f.id: f for f in funds}
    metrics = await _compute_strategy_fund_metrics(db, current_user.id, funds)
    return [
        _build_strategy_rule_out(
            r,
            fund_map.get(r.fund_id),
            metrics.get(r.fund_id, (0, 0))[0],
            metrics.get(r.fund_id, (0, 0))[1],
        )
        for r in rules
    ]


@router.post(
    "/strategy-rules",
    response_model=StrategyRuleOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_strategy_rule(
    payload: StrategyRuleCreate,
    db: DbDep,
    current_user: UserDep,
) -> StrategyRuleOut:
    fund = await db.scalar(
        select(InvestFund).where(
            InvestFund.id == payload.fund_id, InvestFund.user_id == current_user.id
        )
    )
    if fund is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Fund not found")
    if payload.action_mode == "PERCENT" and payload.action_value > 100:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="百分比动作值必须在 1 到 100 之间",
        )
    rule = InvestStrategyRule(
        user_id=current_user.id,
        fund_id=payload.fund_id,
        rule_type=payload.rule_type,
        trigger_return_bp=payload.trigger_return_bp,
        action_mode=payload.action_mode,
        action_value=payload.action_value,
        note=payload.note.strip(),
        is_active=True,
    )
    db.add(rule)
    await db.commit()
    await db.refresh(rule)
    metrics = await _compute_strategy_fund_metrics(db, current_user.id, [fund])
    cost_cents, cur_bp = metrics.get(fund.id, (0, 0))
    return _build_strategy_rule_out(rule, fund, cost_cents, cur_bp)


@router.delete("/strategy-rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_strategy_rule(
    rule_id: int,
    db: DbDep,
    current_user: UserDep,
) -> None:
    rule = await db.scalar(
        select(InvestStrategyRule).where(
            InvestStrategyRule.id == rule_id, InvestStrategyRule.user_id == current_user.id
        )
    )
    if rule is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Strategy rule not found")
    await db.delete(rule)
    await db.commit()


# ---------------------------------------------------------------------------
# Phase 5C: Manual Trades & Lots
# ---------------------------------------------------------------------------


@router.post("/trades/manual", response_model=InvestLotOut, status_code=status.HTTP_201_CREATED)
async def create_manual_trade(
    payload: ManualTradeCreate,
    db: DbDep,
    current_user: UserDep,
) -> InvestLot:
    fund = await db.scalar(
        select(InvestFund).where(
            InvestFund.id == payload.fund_id, InvestFund.user_id == current_user.id
        )
    )
    if fund is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Fund not found")

    t_date = payload.trade_date or datetime.now(SHANGHAI_TZ).date()
    nav_used: int | None = None
    confirm_dt: date | None = None
    if payload.already_confirmed:
        latest_nav = await db.scalar(
            select(InvestNavHistory.nav_1e4)
            .where(InvestNavHistory.fund_code == fund.fund_code)
            .order_by(InvestNavHistory.nav_date.desc())
            .limit(1)
        )
        nav_used = int(latest_nav) if latest_nav is not None and latest_nav > 0 else 10000
        confirm_dt = t_date
        if payload.action == "BUY":
            lot_status = "CONFIRMED"
            if payload.shares_1e2 is not None:
                shares = payload.shares_1e2
            else:
                net_cents = (payload.amount_cents * 10000) // (10000 + fund.buy_fee_bp)
                shares = (net_cents * 10000) // nav_used
            rem_shares = shares
        else:
            lot_status = "SETTLED_SELL"
            shares = (
                payload.shares_1e2
                if payload.shares_1e2 is not None
                else (payload.amount_cents * 10000) // nav_used
            )
            rem_shares = 0
            sell_rem = shares
            fifo_lots = (
                await db.scalars(
                    select(InvestLot)
                    .where(
                        InvestLot.user_id == current_user.id,
                        InvestLot.fund_id == fund.id,
                        InvestLot.status == "CONFIRMED",
                        InvestLot.remaining_shares_1e2 > 0,
                    )
                    .order_by(InvestLot.trade_date.asc(), InvestLot.id.asc())
                    .with_for_update()
                )
            ).all()
            for src_lot in fifo_lots:
                if sell_rem <= 0:
                    break
                take = min(src_lot.remaining_shares_1e2, sell_rem)
                src_lot.remaining_shares_1e2 -= take
                sell_rem -= take
    else:
        shares = 0
        rem_shares = 0
        lot_status = "PENDING_BUY" if payload.action == "BUY" else "PENDING_SELL"

    lot = InvestLot(
        user_id=current_user.id,
        fund_id=fund.id,
        source=payload.source,
        trade_date=t_date,
        confirm_date=confirm_dt,
        amount_cents=payload.amount_cents,
        shares_1e2=shares,
        remaining_shares_1e2=rem_shares,
        nav_1e4=nav_used,
        status=lot_status,
    )
    db.add(lot)
    await db.commit()
    await db.refresh(lot)
    return lot


@router.get("/lots", response_model=list[InvestLotOut])
async def list_lots(
    db: DbDep,
    current_user: UserDep,
) -> list[InvestLot]:
    rows = (
        await db.scalars(
            select(InvestLot)
            .where(InvestLot.user_id == current_user.id)
            .order_by(InvestLot.trade_date.desc(), InvestLot.id.desc())
            .limit(100)
        )
    ).all()
    return list(rows)


# ---------------------------------------------------------------------------
# Phase 5C: Cash Buckets
# ---------------------------------------------------------------------------


@router.get("/cash-buckets", response_model=list[CashBucketOut])
async def list_cash_buckets(
    db: DbDep,
    current_user: UserDep,
) -> list[InvestCashBucket]:
    rows = (
        await db.scalars(
            select(InvestCashBucket)
            .where(InvestCashBucket.user_id == current_user.id)
            .order_by(InvestCashBucket.id.asc())
        )
    ).all()
    return list(rows)


@router.post("/cash-buckets", response_model=CashBucketOut, status_code=status.HTTP_201_CREATED)
async def create_cash_bucket(
    payload: CashBucketCreate,
    db: DbDep,
    current_user: UserDep,
) -> InvestCashBucket:
    bucket = InvestCashBucket(
        user_id=current_user.id,
        name=payload.name.strip(),
        bucket_type=payload.bucket_type,
        current_cents=payload.current_cents,
        target_cents=payload.target_cents,
        maturity_date=payload.maturity_date,
        liquidity_note=payload.liquidity_note.strip(),
    )
    db.add(bucket)
    await db.commit()
    await db.refresh(bucket)
    return bucket


@router.patch("/cash-buckets/{bucket_id}", response_model=CashBucketOut)
async def update_cash_bucket(
    bucket_id: int,
    payload: CashBucketUpdate,
    db: DbDep,
    current_user: UserDep,
) -> InvestCashBucket:
    bucket = await db.scalar(
        select(InvestCashBucket).where(
            InvestCashBucket.id == bucket_id, InvestCashBucket.user_id == current_user.id
        )
    )
    if bucket is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Cash bucket not found")
    for field, val in payload.model_dump(exclude_unset=True).items():
        setattr(bucket, field, val)
    await db.commit()
    await db.refresh(bucket)
    return bucket


@router.delete("/cash-buckets/{bucket_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_cash_bucket(
    bucket_id: int,
    db: DbDep,
    current_user: UserDep,
) -> None:
    bucket = await db.scalar(
        select(InvestCashBucket).where(
            InvestCashBucket.id == bucket_id, InvestCashBucket.user_id == current_user.id
        )
    )
    if bucket is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Cash bucket not found")
    await db.delete(bucket)
    await db.commit()


# ---------------------------------------------------------------------------
# Phase 5C: VLM Screenshot Reconcile
# ---------------------------------------------------------------------------


@router.post("/reconcile/screenshot", response_model=ReconcileScreenshotResponse)
async def reconcile_screenshot(
    file: UploadDep,
    db: DbDep,
    current_user: UserDep,
) -> ReconcileScreenshotResponse:
    if file.content_type not in ALLOWED_IMAGE_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="仅支持 JPEG / PNG / WebP 格式图片",
        )
    data = await file.read()
    if len(data) > MAX_SCREENSHOT_BYTES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="图片大小不能超过 8MB",
        )
    await seed_default_invest_portfolio(db, current_user.id)
    await db.commit()
    existing_funds = list(
        (await db.scalars(select(InvestFund).where(InvestFund.user_id == current_user.id))).all()
    )
    existing_groups = list(
        (await db.scalars(select(InvestGroup).where(InvestGroup.user_id == current_user.id))).all()
    )
    parse_params = inspect.signature(parse_holdings_screenshot).parameters
    if "existing_funds" in parse_params:
        extracted = await parse_holdings_screenshot(
            data,
            file.content_type,
            existing_funds=existing_funds,
            existing_groups=existing_groups,
        )
    else:
        extracted = await parse_holdings_screenshot(data, file.content_type)
    diffs = await build_reconcile_diffs(
        db, current_user.id, extracted, auto_create=True
    )
    return ReconcileScreenshotResponse(diffs=diffs)


@router.post("/reconcile/commit", response_model=ReconcileCommitResponse)
async def reconcile_commit(
    payload: ReconcileCommitRequest,
    db: DbDep,
    current_user: UserDep,
) -> ReconcileCommitResponse:
    adjusted = await commit_reconcile(db, current_user.id, payload.items)
    return ReconcileCommitResponse(adjusted_count=adjusted)


# ---------------------------------------------------------------------------
# Phase 5B: Webhooks, Sync, DCA Schedules
# ---------------------------------------------------------------------------


@router.post("/webhooks/dca-event", response_model=DcaWebhookResponse)
async def dca_event_webhook(
    payload: DcaWebhookPayload,
    db: DbDep,
    current_user: UserDep,
) -> DcaWebhookResponse:
    res = await handle_dca_webhook(
        db,
        user_id=current_user.id,
        event_type=payload.event_type,
        raw_text=payload.raw_text,
        occurred_at=payload.occurred_at,
        fund_code=payload.fund_code,
    )
    return DcaWebhookResponse(
        matched=res.matched,
        lot_id=res.lot_id,
        fund_code=res.fund_code,
        new_status=res.new_status,
        alert_title=res.alert_title,
        alert_body=res.alert_body,
    )


@router.post("/sync/nav", response_model=SyncNavResponse)
async def trigger_nav_sync(
    db: DbDep,
    current_user: UserDep,
) -> SyncNavResponse:
    nav_res = await sync_active_fund_navs(db)
    settle_res = await settle_pending_lots(db, user_id=current_user.id)
    return SyncNavResponse(
        total_funds=nav_res.total_funds,
        synced_count=nav_res.synced_count,
        failed_codes=list(nav_res.failed_codes),
        settled_buy_count=settle_res.settled_buy_count,
        settled_sell_count=settle_res.settled_sell_count,
    )


@router.post("/sync/dca-prebook", response_model=SyncDcaPrebookResponse)
async def trigger_dca_prebook(
    db: DbDep,
    current_user: UserDep,
    payload: SyncDcaPrebookPayload | None = None,
) -> SyncDcaPrebookResponse:
    target = (
        payload.target_date
        if payload and payload.target_date
        else datetime.now(SHANGHAI_TZ).date()
    )
    res = await run_dca_prebooking(db, target_date=target, user_id=current_user.id)
    return SyncDcaPrebookResponse(
        target_date=res.target_date,
        skipped=res.skipped,
        created_count=res.created_count,
        skipped_existing_count=res.skipped_existing_count,
    )


@router.get("/dca-schedules", response_model=list[DcaScheduleOut])
async def list_dca_schedules(
    db: DbDep,
    current_user: UserDep,
) -> list[InvestDcaSchedule]:
    rows = (
        await db.scalars(
            select(InvestDcaSchedule)
            .where(InvestDcaSchedule.user_id == current_user.id)
            .order_by(InvestDcaSchedule.id.asc())
        )
    ).all()
    return list(rows)


@router.post("/dca-schedules", response_model=DcaScheduleOut, status_code=status.HTTP_201_CREATED)
async def create_dca_schedule(
    payload: DcaScheduleCreate,
    db: DbDep,
    current_user: UserDep,
) -> InvestDcaSchedule:
    fund = await db.scalar(
        select(InvestFund).where(
            InvestFund.id == payload.fund_id,
            InvestFund.user_id == current_user.id,
        )
    )
    if fund is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Fund not found")
    if payload.frequency == "BIWEEKLY" and payload.anchor_date is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="双周定投必须指定起始基准日期 (anchor_date)",
        )
    if payload.frequency == "MONTHLY_DAYS" and not payload.schedule_days:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="按月定投必须指定至少一个扣款日",
        )

    sched = InvestDcaSchedule(
        user_id=current_user.id,
        fund_id=payload.fund_id,
        amount_cents=payload.amount_cents,
        frequency=payload.frequency,
        anchor_date=payload.anchor_date,
        schedule_days=payload.schedule_days,
        match_keyword=(payload.match_keyword or "").strip(),
        is_active=payload.is_active,
    )
    db.add(sched)
    await db.commit()
    await db.refresh(sched)
    return sched


@router.post("/dca-schedules/import-screenshot", response_model=DcaScreenshotResponse)
async def import_dca_screenshot(
    file: UploadDep,
    db: DbDep,
    current_user: UserDep,
) -> DcaScreenshotResponse:
    if file.content_type not in ALLOWED_IMAGE_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="仅支持 JPEG / PNG / WebP 格式图片",
        )
    data = await file.read()
    if len(data) > MAX_SCREENSHOT_BYTES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="图片大小不能超过 8MB",
        )
    await seed_default_invest_portfolio(db, current_user.id)
    await db.commit()
    existing_funds = list(
        (await db.scalars(select(InvestFund).where(InvestFund.user_id == current_user.id))).all()
    )
    existing_groups = list(
        (await db.scalars(select(InvestGroup).where(InvestGroup.user_id == current_user.id))).all()
    )
    extracted = await parse_dca_screenshot(
        data,
        file.content_type,
        existing_funds=existing_funds,
        existing_groups=existing_groups,
    )
    items, unmatched = await build_dca_import_preview(
        db, current_user.id, extracted, auto_create=True
    )
    return DcaScreenshotResponse(items=items, unmatched_names=unmatched)


@router.post("/dca-schedules/import-commit", response_model=DcaImportCommitResponse)
async def import_dca_commit(
    payload: DcaImportCommitRequest,
    db: DbDep,
    current_user: UserDep,
) -> DcaImportCommitResponse:
    created, updated = await commit_dca_import(db, current_user.id, payload.items)
    return DcaImportCommitResponse(created_count=created, updated_count=updated)


@router.patch("/dca-schedules/{schedule_id}", response_model=DcaScheduleOut)
async def update_dca_schedule(
    schedule_id: int,
    payload: DcaScheduleUpdate,
    db: DbDep,
    current_user: UserDep,
) -> InvestDcaSchedule:
    sched = await db.scalar(
        select(InvestDcaSchedule).where(
            InvestDcaSchedule.id == schedule_id,
            InvestDcaSchedule.user_id == current_user.id,
        )
    )
    if sched is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Schedule not found")

    for field, val in payload.model_dump(exclude_unset=True).items():
        if field == "match_keyword":
            val = (val or "").strip()
        setattr(sched, field, val)
    if sched.frequency == "BIWEEKLY" and sched.anchor_date is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="双周定投必须指定起始基准日期 (anchor_date)",
        )
    if sched.frequency == "MONTHLY_DAYS" and not sched.schedule_days:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="按月定投必须指定至少一个扣款日",
        )
    await db.commit()
    await db.refresh(sched)
    return sched


@router.delete("/dca-schedules/{schedule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_dca_schedule(
    schedule_id: int,
    db: DbDep,
    current_user: UserDep,
) -> None:
    sched = await db.scalar(
        select(InvestDcaSchedule).where(
            InvestDcaSchedule.id == schedule_id,
            InvestDcaSchedule.user_id == current_user.id,
        )
    )
    if sched is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Schedule not found")
    await db.delete(sched)
    await db.commit()


# ---------------------------------------------------------------------------
# Phase 5 V2.1: Milestones Simulator & DCA Tier Suggester
# ---------------------------------------------------------------------------


def _add_months_ym(base: date, months: int) -> str:
    total = base.year * 12 + (base.month - 1) + months
    return f"{total // 12:04d}-{(total % 12) + 1:02d}"


@router.post("/milestones/simulate", response_model=MilestoneSimulateResponse)
async def simulate_milestones(
    payload: MilestoneSimulateRequest,
    db: DbDep,
    current_user: UserDep,
) -> MilestoneSimulateResponse:
    await seed_default_invest_portfolio(db, current_user.id)
    await db.commit()

    today_sh = datetime.now(SHANGHAI_TZ).date()
    state = await ValuationProvider().load_portfolio_state(
        db, current_user.id, as_of_date=today_sh
    )
    v0 = state.total_aum_cents
    phases = sorted(payload.contribution_phases or [], key=lambda p: p.start_month)

    def _monthly_contrib(m: int) -> int:
        amt = payload.monthly_contribution_cents
        for ph in phases:
            if ph.start_month <= m:
                amt = ph.monthly_cents
        return amt

    targets = sorted(set(payload.milestones_cents))
    hits: dict[int, tuple[int, int, int]] = {}
    for t in targets:
        if t <= v0:
            hits[t] = (0, v0, v0)

    v_curr = v0
    principal = v0
    max_months = 600
    for m in range(1, max_months + 1):
        if len(hits) == len(targets):
            break
        c_m = _monthly_contrib(m)
        v_curr = (v_curr * (120000 + payload.annual_return_bp)) // 120000 + c_m
        principal += c_m
        for t in targets:
            if t not in hits and v_curr >= t:
                hits[t] = (m, v_curr, principal)

    items: list[MilestoneItemOut] = []
    for t in sorted(payload.milestones_cents):
        progress_bp = min(10000, (v0 * 10000) // t) if t > 0 else 10000
        if t in hits:
            m_need, proj_val, princ = hits[t]
            items.append(
                MilestoneItemOut(
                    target_cents=t,
                    progress_bp=progress_bp,
                    reached=(m_need == 0),
                    months_needed=m_need,
                    estimated_year_month=_add_months_ym(today_sh, m_need),
                    projected_value_cents=proj_val,
                    principal_cents=princ,
                    compound_gain_cents=max(0, proj_val - princ),
                )
            )
        else:
            items.append(
                MilestoneItemOut(
                    target_cents=t,
                    progress_bp=progress_bp,
                    reached=False,
                    months_needed=None,
                    estimated_year_month=None,
                    projected_value_cents=v_curr,
                    principal_cents=principal,
                    compound_gain_cents=max(0, v_curr - principal),
                )
            )

    return MilestoneSimulateResponse(
        current_aum_cents=v0,
        annual_return_bp=payload.annual_return_bp,
        items=items,
    )


@router.post("/dca-schedules/suggest", response_model=DcaSuggestResponse)
async def suggest_dca_schedules(
    payload: DcaSuggestRequest,
    db: DbDep,
    current_user: UserDep,
) -> DcaSuggestResponse:
    await seed_default_invest_portfolio(db, current_user.id)
    await db.commit()

    cfg = await db.scalar(select(InvestConfig).where(InvestConfig.user_id == current_user.id))
    trading_days = cfg.monthly_trading_days if cfg is not None else 21
    groups = (
        await db.scalars(
            select(InvestGroup)
            .where(InvestGroup.user_id == current_user.id)
            .order_by(InvestGroup.sort_order.asc(), InvestGroup.id.asc())
        )
    ).all()
    funds = (
        await db.scalars(
            select(InvestFund)
            .where(InvestFund.user_id == current_user.id, InvestFund.status == "ACTIVE")
            .order_by(InvestFund.annual_fee_bp.asc(), InvestFund.id.asc())
        )
    ).all()

    funds_by_gid: dict[int, list[InvestFund]] = {g.id: [] for g in groups}
    for f in funds:
        if f.group_id is not None and f.group_id in funds_by_gid:
            funds_by_gid[f.group_id].append(f)

    items: list[DcaSuggestItemOut] = []
    warnings: list[str] = []

    for g in groups:
        g_funds = funds_by_gid.get(g.id, [])
        if not g_funds:
            continue
        g_budget = (payload.monthly_budget_cents * g.target_weight_bp) // 10000
        if g_budget <= 0:
            continue

        unlimited = [f for f in g_funds if f.daily_purchase_limit_cents is None]
        if not unlimited:
            caps = [(f, (f.daily_purchase_limit_cents or 0) * trading_days) for f in g_funds]
            total_cap = sum(c for _, c in caps)
            rem = min(g_budget, total_cap)
            for idx, (f, f_cap) in enumerate(caps):
                if rem <= 0 or (f.daily_purchase_limit_cents or 0) <= 0:
                    break
                target_slice = rem if idx == len(caps) - 1 else (rem * f_cap) // max(1, total_cap)
                raw_daily = min(f.daily_purchase_limit_cents or 0, target_slice // trading_days)
                daily_amt = (raw_daily // 100) * 100
                if daily_amt == 0 and raw_daily > 0:
                    daily_amt = raw_daily
                if daily_amt > 0:
                    monthly_eq = daily_amt * trading_days
                    rem -= monthly_eq
                    items.append(
                        DcaSuggestItemOut(
                            fund_id=f.id,
                            fund_code=f.fund_code,
                            fund_name=f.fund_name,
                            group_code=g.code,
                            recommended_frequency="TRADING_DAILY",
                            suggested_amount_cents=daily_amt,
                            monthly_equivalent_cents=monthly_eq,
                            note=(
                                f"受限购约束，按每日 ¥{daily_amt / 100:.2f}"
                                f" × {trading_days} 交易日"
                            ),
                        )
                    )
            if g_budget > total_cap:
                overflow = g_budget - total_cap
                warnings.append(
                    f"{g.name} ({g.code}) 目标月投 ¥{g_budget / 100:.2f} 超出当前 QDII "
                    f"月限额 ¥{total_cap / 100:.2f}（溢出 ¥{overflow / 100:.2f}/月），"
                    "建议增开同指数基金或切换直销 I 类份额"
                )
        else:
            chosen = unlimited[0]
            if g.asset_class == "BOND":
                amt = max(100, (g_budget // 100) * 100)
                items.append(
                    DcaSuggestItemOut(
                        fund_id=chosen.id,
                        fund_code=chosen.fund_code,
                        fund_name=chosen.fund_name,
                        group_code=g.code,
                        recommended_frequency="MONTHLY_DAYS",
                        suggested_amount_cents=amt,
                        monthly_equivalent_cents=amt,
                        note="建议每月固定 19 号扣款 1 次",
                    )
                )
            else:
                per_exec = max(100, ((g_budget // 2) // 100) * 100)
                items.append(
                    DcaSuggestItemOut(
                        fund_id=chosen.id,
                        fund_code=chosen.fund_code,
                        fund_name=chosen.fund_name,
                        group_code=g.code,
                        recommended_frequency="BIWEEKLY",
                        suggested_amount_cents=per_exec,
                        monthly_equivalent_cents=per_exec * 2,
                        note="建议每两周周四扣款（约每月 2 次）",
                    )
                )

    return DcaSuggestResponse(
        monthly_budget_cents=payload.monthly_budget_cents,
        items=items,
        warnings=warnings,
    )
