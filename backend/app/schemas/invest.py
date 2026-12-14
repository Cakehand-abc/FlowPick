"""Pydantic schemas for Phase 5C investment dashboard, evaluation, CRUD, and VLM reconcile."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field


class InvestConfigOut(BaseModel):
    cold_start_min_aum_cents: int
    rebalance_min_aum_cents: int
    weight_deviation_bp: int
    min_trade_amount_cents: int
    min_sell_amount_cents: int = 20000
    qdii_sell_buffer_bp: int = 200
    monthly_trading_days: int
    annual_check_mmdd: str


class InvestConfigUpdate(BaseModel):
    cold_start_min_aum_cents: int | None = Field(default=None, ge=0, le=9_999_999_999)
    rebalance_min_aum_cents: int | None = Field(default=None, ge=0, le=9_999_999_999)
    weight_deviation_bp: int | None = Field(default=None, ge=50, le=5000)
    min_trade_amount_cents: int | None = Field(default=None, ge=100, le=100_000_000)
    min_sell_amount_cents: int | None = Field(default=None, ge=100, le=100_000_000)
    qdii_sell_buffer_bp: int | None = Field(default=None, ge=0, le=2000)
    monthly_trading_days: int | None = Field(default=None, ge=1, le=31)
    annual_check_mmdd: str | None = Field(default=None, pattern=r"^\d{2}-\d{2}$")


class GroupWeightItem(BaseModel):
    group_id: int
    target_weight_bp: int = Field(ge=0, le=10000)
    is_qdii: bool | None = None
    upper_threshold_bp: int | None = Field(default=None, ge=100, le=5000)
    lower_threshold_bp: int | None = Field(default=None, ge=-5000, le=-100)


class GroupWeightsUpdate(BaseModel):
    weights: list[GroupWeightItem] = Field(min_length=1)


class InvestGroupCreate(BaseModel):
    asset_class: Literal["EQUITY", "GOLD", "BOND"]
    name: str = Field(min_length=1, max_length=64)
    target_weight_bp: int = Field(default=0, ge=0, le=10000)


class InvestGroupOut(BaseModel):
    id: int
    asset_class: str
    code: str
    name: str
    target_weight_bp: int
    is_qdii: bool = False
    upper_threshold_bp: int = 500
    lower_threshold_bp: int = -500
    sort_order: int

    model_config = {"from_attributes": True}


class L1MetricOut(BaseModel):
    asset_class: str
    target_weight_bp: int
    current_weight_bp: int
    deviation_bp: int
    effective_value_cents: int


class L2MetricOut(BaseModel):
    group_id: int
    asset_class: str
    code: str
    name: str
    target_weight_bp: int
    current_weight_bp: int
    deviation_bp: int
    effective_value_cents: int
    target_value_cents: int
    sellable_free_value_cents: int
    is_qdii: bool = False
    upper_threshold_bp: int = 500
    lower_threshold_bp: int = -500


class InvestFundOut(BaseModel):
    id: int
    group_id: int | None
    group_code: str
    account_id: str = "CMB"
    fund_code: str
    fund_name: str
    buy_fee_bp: int
    annual_fee_bp: int
    daily_purchase_limit_cents: int | None
    free_redemption_days: int
    settle_days: int = 1
    buy_priority: int = 10
    sell_priority: int = 10
    ai_exposure_bp: int
    status: str
    dividend_mode: str = "REINVEST"
    latest_nav_1e4: int
    latest_nav_date: date | None
    confirmed_shares_1e2: int
    effective_value_cents: int
    sellable_free_value_cents: int
    pending_buy_cents: int
    pending_sell_cents: int
    cost_cents: int = 0
    unrealized_pnl_cents: int = 0
    unrealized_pnl_bp: int = 0
    daily_pnl_cents: int | None = None
    daily_return_bp: int | None = None
    daily_pnl_is_today: bool = False
    prev_nav_date: date | None = None


class StrategyRuleCreate(BaseModel):
    fund_id: int
    rule_type: Literal["TAKE_PROFIT", "BUY_DIP"]
    trigger_return_bp: int = Field(gt=0, le=100000)
    action_mode: Literal["PERCENT", "FIXED_CENTS"]
    action_value: int = Field(gt=0, le=9_999_999_999)
    note: str = Field(default="", max_length=200)


class StrategyRuleOut(BaseModel):
    id: int
    fund_id: int
    fund_code: str
    fund_name: str
    rule_type: str
    trigger_return_bp: int
    action_mode: str
    action_value: int
    note: str
    is_active: bool
    current_return_bp: int = 0
    triggered: bool = False
    trigger_message: str = ""


class InvestFundCreate(BaseModel):
    group_id: int | None = None
    account_id: str = Field(default="CMB", min_length=1, max_length=32)
    fund_code: str = Field(min_length=4, max_length=16)
    fund_name: str = Field(min_length=1, max_length=100)
    buy_fee_bp: int = Field(default=12, ge=0, le=500)
    annual_fee_bp: int = Field(default=50, ge=0, le=500)
    daily_purchase_limit_cents: int | None = Field(default=None, ge=100, le=9_999_999_999)
    free_redemption_days: int = Field(default=7, ge=0, le=3650)
    settle_days: int = Field(default=1, ge=0, le=30)
    buy_priority: int = Field(default=10, ge=1, le=999)
    sell_priority: int = Field(default=10, ge=1, le=999)
    ai_exposure_bp: int = Field(default=0, ge=0, le=10000)
    status: Literal["ACTIVE", "LEGACY_HOLD"] = "ACTIVE"
    dividend_mode: Literal["REINVEST", "CASH"] = "REINVEST"


class InvestFundUpdate(BaseModel):
    fund_name: str | None = Field(default=None, min_length=1, max_length=100)
    group_id: int | None = None
    account_id: str | None = Field(default=None, min_length=1, max_length=32)
    buy_fee_bp: int | None = Field(default=None, ge=0, le=500)
    annual_fee_bp: int | None = Field(default=None, ge=0, le=500)
    daily_purchase_limit_cents: int | None = Field(default=None, ge=100, le=9_999_999_999)
    free_redemption_days: int | None = Field(default=None, ge=0, le=3650)
    settle_days: int | None = Field(default=None, ge=0, le=30)
    buy_priority: int | None = Field(default=None, ge=1, le=999)
    sell_priority: int | None = Field(default=None, ge=1, le=999)
    ai_exposure_bp: int | None = Field(default=None, ge=0, le=10000)
    status: Literal["ACTIVE", "LEGACY_HOLD"] | None = None
    dividend_mode: Literal["REINVEST", "CASH"] | None = None


class TradeInstructionOut(BaseModel):
    action: Literal["BUY", "SELL"]
    group_id: int
    group_code: str
    fund_id: int
    fund_code: str
    fund_name: str
    account_id: str = "CMB"
    amount_cents: int
    split_days: int | None = None
    reason: str
    execution_note: str


class ComparisonRowOut(BaseModel):
    group_id: int
    code: str
    name: str
    before_value_cents: int
    delta_cents: int
    after_value_cents: int
    before_weight_bp: int
    after_weight_bp: int
    target_weight_bp: int


class RebalancePlanOut(BaseModel):
    mode: str
    summary: str
    instructions: list[TradeInstructionOut]
    park_cash_cents: int
    new_cash_cents: int
    total_aum_before_cents: int
    total_aum_after_cents: int
    notes: list[str]
    comparison_rows: list[ComparisonRowOut]


class EvaluateRequest(BaseModel):
    new_cash_cents: int = Field(default=0, ge=0, le=9_999_999_999)
    as_of_date: date | None = None


class CashBucketCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    bucket_type: Literal["SHORT_TERM_BUDGET", "EMERGENCY_RESERVE"] = "SHORT_TERM_BUDGET"
    current_cents: int = Field(default=0, ge=0, le=9_999_999_999)
    target_cents: int = Field(default=0, ge=0, le=9_999_999_999)
    maturity_date: date | None = None
    liquidity_note: str = Field(default="", max_length=255)


class CashBucketUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    bucket_type: Literal["SHORT_TERM_BUDGET", "EMERGENCY_RESERVE"] | None = None
    current_cents: int | None = Field(default=None, ge=0, le=9_999_999_999)
    target_cents: int | None = Field(default=None, ge=0, le=9_999_999_999)
    maturity_date: date | None = None
    liquidity_note: str | None = Field(default=None, max_length=255)


class CashBucketOut(BaseModel):
    id: int
    name: str
    bucket_type: str
    current_cents: int
    target_cents: int
    maturity_date: date | None
    liquidity_note: str

    model_config = {"from_attributes": True}


class ManualTradeCreate(BaseModel):
    action: Literal["BUY", "SELL"]
    fund_id: int
    amount_cents: int = Field(gt=0, le=9_999_999_999)
    trade_date: date | None = None
    already_confirmed: bool = False
    shares_1e2: int | None = Field(default=None, ge=0)
    source: Literal["MANUAL", "REBALANCE"] = "MANUAL"


class InvestLotOut(BaseModel):
    id: int
    fund_id: int
    source: str
    trade_date: date
    amount_cents: int
    shares_1e2: int
    remaining_shares_1e2: int
    nav_1e4: int | None
    status: str

    model_config = {"from_attributes": True}


class ReconcileDiffItem(BaseModel):
    fund_id: int | None
    fund_code: str | None
    fund_name: str
    book_shares_1e2: int
    actual_shares_1e2: int
    diff_shares_1e2: int
    actual_value_cents: int | None = None
    actual_cost_cents: int | None = None
    matched: bool
    auto_created: bool = False


class ReconcileScreenshotResponse(BaseModel):
    diffs: list[ReconcileDiffItem]


class ReconcileCommitItem(BaseModel):
    fund_id: int
    actual_shares_1e2: int | None = Field(default=None, ge=0)
    actual_value_cents: int | None = Field(default=None, ge=0)
    actual_cost_cents: int | None = Field(default=None, ge=0)


class ReconcileCommitRequest(BaseModel):
    items: list[ReconcileCommitItem] = Field(min_length=1)


class ReconcileCommitResponse(BaseModel):
    adjusted_count: int


class InvestOverviewOut(BaseModel):
    config: InvestConfigOut
    total_active_aum_cents: int
    legacy_ignored_aum_cents: int
    total_cost_cents: int = 0
    total_unrealized_pnl_cents: int = 0
    total_daily_pnl_cents: int = 0
    total_daily_pnl_is_today: bool = False
    ai_penetration_bp: int
    recent_failed_dca_count: int
    l1_metrics: list[L1MetricOut]
    l2_metrics: list[L2MetricOut]
    funds: list[InvestFundOut]
    cash_buckets: list[CashBucketOut]
    strategy_rules: list[StrategyRuleOut] = Field(default_factory=list)
    default_plan: RebalancePlanOut


class MilestoneContributionPhase(BaseModel):
    start_month: int = Field(ge=1, le=600)
    monthly_cents: int = Field(ge=0, le=9_999_999_999)


class MilestoneSimulateRequest(BaseModel):
    milestones_cents: list[int] = Field(
        default=[20_000_000, 50_000_000, 80_000_000, 200_000_000],
        min_length=1,
        max_length=12,
    )
    annual_return_bp: int = Field(default=720, ge=0, le=5000)
    monthly_contribution_cents: int = Field(default=200_000, ge=0, le=9_999_999_999)
    contribution_phases: list[MilestoneContributionPhase] | None = None


class MilestoneItemOut(BaseModel):
    target_cents: int
    progress_bp: int
    reached: bool
    months_needed: int | None
    estimated_year_month: str | None
    projected_value_cents: int
    principal_cents: int
    compound_gain_cents: int


class MilestoneSimulateResponse(BaseModel):
    current_aum_cents: int
    annual_return_bp: int
    items: list[MilestoneItemOut]


class DcaSuggestRequest(BaseModel):
    monthly_budget_cents: int = Field(ge=10_000, le=9_999_999_999)


class DcaSuggestItemOut(BaseModel):
    fund_id: int
    fund_code: str
    fund_name: str
    group_code: str
    recommended_frequency: Literal["TRADING_DAILY", "BIWEEKLY", "MONTHLY_DAYS"]
    suggested_amount_cents: int
    monthly_equivalent_cents: int
    note: str


class DcaSuggestResponse(BaseModel):
    monthly_budget_cents: int
    items: list[DcaSuggestItemOut]
    warnings: list[str]


class DcaScreenshotItemOut(BaseModel):
    fund_id: int | None
    fund_code: str | None
    fund_name: str
    auto_created: bool = False
    amount_cents: int
    frequency: Literal["TRADING_DAILY", "BIWEEKLY", "MONTHLY_DAYS"]
    anchor_date: date | None = None
    schedule_days: list[int] = Field(default_factory=list)
    match_keyword: str = ""
    existing_schedule_id: int | None = None
    raw_freq_text: str = ""


class DcaScreenshotResponse(BaseModel):
    items: list[DcaScreenshotItemOut]
    unmatched_names: list[str] = Field(default_factory=list)


class DcaImportCommitItem(BaseModel):
    fund_id: int
    amount_cents: int = Field(gt=0, le=9_999_999_999)
    frequency: Literal["TRADING_DAILY", "BIWEEKLY", "MONTHLY_DAYS"]
    anchor_date: date | None = None
    schedule_days: list[int] = Field(default_factory=list)
    match_keyword: str = Field(default="", max_length=128)


class DcaImportCommitRequest(BaseModel):
    items: list[DcaImportCommitItem] = Field(min_length=1)


class DcaImportCommitResponse(BaseModel):
    created_count: int
    updated_count: int
