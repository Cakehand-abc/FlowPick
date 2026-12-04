"""Phase 5B & 5C investment dashboard, evaluation, CRUD, sync, webhook, and VLM reconcile API."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_db
from app.core.constants import SHANGHAI_TZ
from app.models.invest import (
    InvestCashBucket,
    InvestConfig,
    InvestDcaSchedule,
    InvestFund,
    InvestGroup,
    InvestLot,
    InvestNavHistory,
)
from app.models.user import User
from app.schemas.invest import (
    CashBucketCreate,
    CashBucketOut,
    CashBucketUpdate,
    ComparisonRowOut,
    EvaluateRequest,
    GroupWeightsUpdate,
    InvestConfigOut,
    InvestConfigUpdate,
    InvestFundCreate,
    InvestFundOut,
    InvestFundUpdate,
    InvestLotOut,
    InvestOverviewOut,
    L1MetricOut,
    L2MetricOut,
    ManualTradeCreate,
    RebalancePlanOut,
    ReconcileCommitRequest,
    ReconcileCommitResponse,
    ReconcileScreenshotResponse,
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
from app.services.invest.dca_sync import handle_dca_webhook, run_dca_prebooking
from app.services.invest.nav_sync import settle_pending_lots, sync_active_fund_navs
from app.services.invest.reconcile import (
    build_reconcile_diffs,
    commit_reconcile,
    parse_holdings_screenshot,
)

router = APIRouter(prefix="/invest", tags=["invest"])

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
    frequency: Literal["TRADING_DAILY", "MONTHLY_DAYS"]
    schedule_days: list[int] = Field(default_factory=list)
    match_keyword: str = Field(default="", max_length=128)
    is_active: bool = True


class DcaScheduleUpdate(BaseModel):
    amount_cents: int | None = Field(default=None, gt=0, le=9_999_999_999)
    frequency: Literal["TRADING_DAILY", "MONTHLY_DAYS"] | None = None
    schedule_days: list[int] | None = None
    match_keyword: str | None = Field(default=None, max_length=128)
    is_active: bool | None = None


class DcaScheduleOut(BaseModel):
    id: int
    fund_id: int
    amount_cents: int
    frequency: str
    schedule_days: list[int]
    match_keyword: str
    is_active: bool

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _format_plan_out(state: PortfolioState, plan: RebalancePlan) -> RebalancePlanOut:
    group_name_by_id = {g.group_id: g.name for g in state.groups}
    instructions_out: list[TradeInstructionOut] = []
    for inst in plan.instructions:
        if inst.action == "BUY":
            if inst.split_days and inst.split_days > 1:
                daily = inst.amount_cents // inst.split_days
                exec_note = (
                    f"受 QDII 单日限购限制，建议拆分为 {inst.split_days} 个交易日买入"
                    f"（约 {daily / 100:.2f} 元/日）"
                )
            else:
                exec_note = f"一次性买入 {inst.amount_cents / 100:.2f} 元"
        else:
            exec_note = (
                f"卖出 {inst.amount_cents / 100:.2f} 元（仅使用免赎回费份额）"
            )
        instructions_out.append(
            TradeInstructionOut(
                action=inst.action,
                group_id=inst.group_id,
                group_code=inst.group_code,
                fund_id=inst.fund_id,
                fund_code=inst.fund_code,
                fund_name=inst.fund_name,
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
        summary = "静默期禁止卖出，建议将后续定投/新增资金向低配分组倾斜。"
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
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> InvestOverviewOut:
    await seed_default_invest_portfolio(db, current_user.id)
    await db.commit()

    today_sh = datetime.now(SHANGHAI_TZ).date()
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
        cur_bp = (val * 10000) // state.total_aum_cents if state.total_aum_cents > 0 else 0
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
            (g.effective_value_cents * 10000) // state.total_aum_cents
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
    nav_info: dict[str, tuple[int, date | None]] = {}
    if fund_codes:
        nav_rows = (
            await db.execute(
                select(
                    InvestNavHistory.fund_code,
                    InvestNavHistory.nav_1e4,
                    InvestNavHistory.nav_date,
                )
                .distinct(InvestNavHistory.fund_code)
                .where(InvestNavHistory.fund_code.in_(fund_codes))
                .order_by(InvestNavHistory.fund_code, InvestNavHistory.nav_date.desc())
            )
        ).all()
        for code, nav_1e4, nav_date in nav_rows:
            nav_info[code] = (int(nav_1e4), nav_date)

    lots = (
        await db.scalars(select(InvestLot).where(InvestLot.user_id == current_user.id))
    ).all()

    funds_out: list[InvestFundOut] = []
    ai_weighted_sum = 0
    for f in db_funds:
        f_lots = [lt for lt in lots if lt.fund_id == f.id]
        confirmed_shares = sum(
            lt.remaining_shares_1e2 for lt in f_lots if lt.status == "CONFIRMED"
        )
        pending_buy = sum(
            lt.amount_cents for lt in f_lots if lt.status in ("PENDING_BUY", "DEDUCTED")
        )
        pending_sell = sum(lt.amount_cents for lt in f_lots if lt.status == "PENDING_SELL")
        nav_1e4, nav_date = nav_info.get(f.fund_code, (10000, None))
        fv = fund_val_by_id.get(f.id)
        eff_val = fv.effective_value_cents if fv else 0
        free_val = fv.sellable_free_value_cents if fv else 0
        if f.status == "ACTIVE":
            ai_weighted_sum += eff_val * f.ai_exposure_bp

        funds_out.append(
            InvestFundOut(
                id=f.id,
                group_id=f.group_id,
                group_code=group_code_by_id.get(f.group_id, ""),
                fund_code=f.fund_code,
                fund_name=f.fund_name,
                buy_fee_bp=f.buy_fee_bp,
                annual_fee_bp=f.annual_fee_bp,
                daily_purchase_limit_cents=f.daily_purchase_limit_cents,
                free_redemption_days=f.free_redemption_days,
                ai_exposure_bp=f.ai_exposure_bp,
                status=f.status,
                latest_nav_1e4=nav_1e4,
                latest_nav_date=nav_date,
                confirmed_shares_1e2=confirmed_shares,
                effective_value_cents=eff_val,
                sellable_free_value_cents=free_val,
                pending_buy_cents=pending_buy,
                pending_sell_cents=pending_sell,
            )
        )

    ai_penetration_bp = (
        ai_weighted_sum // state.total_aum_cents if state.total_aum_cents > 0 else 0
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
            rebalance_min_aum_cents=state.config.rebalance_min_aum_cents,
            weight_deviation_bp=state.config.weight_deviation_bp,
            min_trade_amount_cents=state.config.min_trade_amount_cents,
            monthly_trading_days=state.config.monthly_trading_days,
            annual_check_mmdd=state.config.annual_check_mmdd,
        ),
        total_active_aum_cents=state.total_aum_cents,
        legacy_ignored_aum_cents=state.legacy_ignored_aum_cents,
        ai_penetration_bp=ai_penetration_bp,
        recent_failed_dca_count=int(recent_failed or 0),
        l1_metrics=l1_metrics,
        l2_metrics=l2_metrics,
        funds=funds_out,
        cash_buckets=[CashBucketOut.model_validate(b) for b in cash_buckets],
        default_plan=default_plan,
    )


@router.post("/evaluate", response_model=RebalancePlanOut)
async def evaluate_rebalance(
    payload: EvaluateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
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
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> InvestConfigOut:
    await seed_default_invest_portfolio(db, current_user.id)
    cfg = await db.scalar(select(InvestConfig).where(InvestConfig.user_id == current_user.id))
    assert cfg is not None
    for field, val in payload.model_dump(exclude_unset=True).items():
        setattr(cfg, field, val)
    await db.commit()
    await db.refresh(cfg)
    return InvestConfigOut(
        rebalance_min_aum_cents=cfg.rebalance_min_aum_cents,
        weight_deviation_bp=cfg.weight_deviation_bp,
        min_trade_amount_cents=cfg.min_trade_amount_cents,
        monthly_trading_days=cfg.monthly_trading_days,
        annual_check_mmdd=cfg.annual_check_mmdd,
    )


@router.put("/groups/weights", status_code=status.HTTP_200_OK)
async def update_group_weights(
    payload: GroupWeightsUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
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
        by_id[item.group_id].target_weight_bp = item.target_weight_bp
    await db.commit()
    return {"status": "ok"}


@router.get("/funds")
async def list_funds(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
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
            "ai_exposure_bp": f.ai_exposure_bp,
            "status": f.status,
        }
        for f in funds
    ]


@router.post("/funds", status_code=status.HTTP_201_CREATED)
async def create_fund(
    payload: InvestFundCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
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
        fund_code=payload.fund_code.strip(),
        fund_name=payload.fund_name.strip(),
        buy_fee_bp=payload.buy_fee_bp,
        annual_fee_bp=payload.annual_fee_bp,
        daily_purchase_limit_cents=payload.daily_purchase_limit_cents,
        free_redemption_days=payload.free_redemption_days,
        ai_exposure_bp=payload.ai_exposure_bp,
        status=payload.status,
    )
    db.add(fund)
    await db.commit()
    await db.refresh(fund)
    return {"id": fund.id, "fund_code": fund.fund_code, "fund_name": fund.fund_name}


@router.patch("/funds/{fund_id}")
async def update_fund(
    fund_id: int,
    payload: InvestFundUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    fund = await db.scalar(
        select(InvestFund).where(InvestFund.id == fund_id, InvestFund.user_id == current_user.id)
    )
    if fund is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Fund not found")
    for field, val in payload.model_dump(exclude_unset=True).items():
        setattr(fund, field, val)
    await db.commit()
    return {"id": fund.id, "status": fund.status}


# ---------------------------------------------------------------------------
# Phase 5C: Manual Trades & Lots
# ---------------------------------------------------------------------------


@router.post("/trades/manual", response_model=InvestLotOut, status_code=status.HTTP_201_CREATED)
async def create_manual_trade(
    payload: ManualTradeCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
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
    if payload.already_confirmed:
        latest_nav = await db.scalar(
            select(InvestNavHistory.nav_1e4)
            .where(InvestNavHistory.fund_code == fund.fund_code)
            .order_by(InvestNavHistory.nav_date.desc())
            .limit(1)
        )
        nav_used = int(latest_nav) if latest_nav is not None and latest_nav > 0 else 10000
        lot_status = "CONFIRMED"
        if payload.action == "BUY":
            if payload.shares_1e2 is not None:
                shares = payload.shares_1e2
            else:
                net_cents = (payload.amount_cents * 10000) // (10000 + fund.buy_fee_bp)
                shares = (net_cents * 10000) // nav_used
            rem_shares = shares
        else:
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
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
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
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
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
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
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
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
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
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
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
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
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
    extracted = await parse_holdings_screenshot(data, file.content_type)
    diffs = await build_reconcile_diffs(db, current_user.id, extracted)
    return ReconcileScreenshotResponse(diffs=diffs)


@router.post("/reconcile/commit", response_model=ReconcileCommitResponse)
async def reconcile_commit(
    payload: ReconcileCommitRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ReconcileCommitResponse:
    adjusted = await commit_reconcile(db, current_user.id, payload.items)
    return ReconcileCommitResponse(adjusted_count=adjusted)


# ---------------------------------------------------------------------------
# Phase 5B: Webhooks, Sync, DCA Schedules
# ---------------------------------------------------------------------------


@router.post("/webhooks/dca-event", response_model=DcaWebhookResponse)
async def dca_event_webhook(
    payload: DcaWebhookPayload,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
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
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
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
    payload: SyncDcaPrebookPayload | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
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
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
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
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> InvestDcaSchedule:
    fund = await db.scalar(
        select(InvestFund).where(
            InvestFund.id == payload.fund_id,
            InvestFund.user_id == current_user.id,
        )
    )
    if fund is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Fund not found")

    sched = InvestDcaSchedule(
        user_id=current_user.id,
        fund_id=payload.fund_id,
        amount_cents=payload.amount_cents,
        frequency=payload.frequency,
        schedule_days=payload.schedule_days,
        match_keyword=(payload.match_keyword or "").strip(),
        is_active=payload.is_active,
    )
    db.add(sched)
    await db.commit()
    await db.refresh(sched)
    return sched


@router.patch("/dca-schedules/{schedule_id}", response_model=DcaScheduleOut)
async def update_dca_schedule(
    schedule_id: int,
    payload: DcaScheduleUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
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
    await db.commit()
    await db.refresh(sched)
    return sched


@router.delete("/dca-schedules/{schedule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_dca_schedule(
    schedule_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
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
