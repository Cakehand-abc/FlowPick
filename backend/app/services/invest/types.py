from dataclasses import dataclass, field
from typing import Literal


class InvariantViolationError(Exception):
    """Raised when a rebalance plan violates any mandatory mathematical invariant."""


@dataclass(frozen=True)
class InvestConfigData:
    cold_start_min_aum_cents: int = 100_000
    rebalance_min_aum_cents: int = 0
    weight_deviation_bp: int = 500
    min_trade_amount_cents: int = 10_000
    min_sell_amount_cents: int = 20_000
    qdii_sell_buffer_bp: int = 200
    monthly_trading_days: int = 21
    annual_check_mmdd: str = "01-01"


@dataclass(frozen=True)
class FundValuation:
    fund_id: int
    group_id: int | None
    fund_code: str
    fund_name: str
    annual_fee_bp: int
    daily_purchase_limit_cents: int | None
    free_redemption_days: int
    effective_value_cents: int
    sellable_free_value_cents: int
    status: Literal["ACTIVE", "LEGACY_HOLD"] = "ACTIVE"
    account_id: str = "CMB"
    buy_priority: int = 10
    sell_priority: int = 10


@dataclass(frozen=True)
class GroupValuation:
    group_id: int
    asset_class: Literal["EQUITY", "GOLD", "BOND"]
    code: str
    name: str
    target_weight_bp: int
    effective_value_cents: int
    funds: tuple[FundValuation, ...] = ()
    is_qdii: bool = False
    upper_threshold_bp: int = 500
    lower_threshold_bp: int = -500

    @property
    def sellable_free_value_cents(self) -> int:
        return sum(f.sellable_free_value_cents for f in self.funds if f.status == "ACTIVE")


@dataclass(frozen=True)
class PortfolioState:
    config: InvestConfigData
    groups: tuple[GroupValuation, ...]
    total_aum_cents: int
    legacy_ignored_aum_cents: int = 0
    is_annual_check_day: bool = False


@dataclass(frozen=True)
class TradeInstruction:
    action: Literal["BUY", "SELL"]
    group_id: int
    group_code: str
    fund_id: int
    fund_code: str
    fund_name: str
    amount_cents: int
    split_days: int | None = None
    reason: str = ""
    account_id: str = "CMB"


@dataclass(frozen=True)
class GroupMetric:
    group_id: int
    code: str
    asset_class: str
    target_weight_bp: int
    before_value_cents: int
    after_value_cents: int
    before_weight_bp: int
    after_weight_bp: int


@dataclass(frozen=True)
class RebalancePlan:
    mode: Literal[
        "NO_OP",
        "COLD_START",
        "INCREMENTAL_REDIRECT",
        "ZERO_SELL_SHORT_CIRCUIT",
        "REBALANCE",
    ]
    instructions: tuple[TradeInstruction, ...] = ()
    park_cash_cents: int = 0
    new_cash_cents: int = 0
    total_aum_before_cents: int = 0
    total_aum_after_cents: int = 0
    group_metrics: tuple[GroupMetric, ...] = ()
    notes: tuple[str, ...] = field(default_factory=tuple)
