from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin


class InvestConfig(Base, TimestampMixin):
    """Per-user investment & rebalancing configuration."""

    __tablename__ = "invest_configs"

    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    cold_start_min_aum_cents: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default=text("100000"),
    )
    rebalance_min_aum_cents: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default=text("0"),
    )
    weight_deviation_bp: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("500"),
    )
    min_trade_amount_cents: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default=text("10000"),
    )
    min_sell_amount_cents: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default=text("20000"),
    )
    qdii_sell_buffer_bp: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("200"),
    )
    monthly_trading_days: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("21"),
    )
    annual_check_mmdd: Mapped[str] = mapped_column(
        String(5),
        nullable=False,
        server_default=text("'01-01'"),
    )
    base_currency: Mapped[str] = mapped_column(
        String(8),
        nullable=False,
        server_default=text("'CNY'"),
    )


class InvestGroup(Base, TimestampMixin):
    """L2 target allocation group under an L1 asset class."""

    __tablename__ = "invest_groups"
    __table_args__ = (
        CheckConstraint(
            "asset_class IN ('EQUITY', 'GOLD', 'BOND')",
            name="ck_invest_groups_asset_class",
        ),
        UniqueConstraint("user_id", "code", name="uq_invest_groups_user_code"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    asset_class: Mapped[str] = mapped_column(String(16), nullable=False)
    code: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    target_weight_bp: Mapped[int] = mapped_column(Integer, nullable=False)
    is_qdii: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )
    upper_threshold_bp: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("500"),
    )
    lower_threshold_bp: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("-500"),
    )
    sort_order: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )


class InvestFund(Base, TimestampMixin):
    """L3 fund instrument belonging to an L2 group."""

    __tablename__ = "invest_funds"
    __table_args__ = (
        CheckConstraint(
            "status IN ('ACTIVE', 'LEGACY_HOLD')",
            name="ck_invest_funds_status",
        ),
        CheckConstraint(
            "dividend_mode IN ('REINVEST', 'CASH')",
            name="ck_invest_funds_dividend_mode",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    group_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("invest_groups.id", ondelete="CASCADE"),
        nullable=True,
    )
    account_id: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default=text("'CMB'"),
    )
    currency: Mapped[str] = mapped_column(
        String(8),
        nullable=False,
        server_default=text("'CNY'"),
    )
    fund_code: Mapped[str] = mapped_column(String(32), nullable=False)
    fund_name: Mapped[str] = mapped_column(String(128), nullable=False)
    buy_fee_bp: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("12"),
    )
    annual_fee_bp: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("50"),
    )
    daily_purchase_limit_cents: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    free_redemption_days: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("7"),
    )
    settle_days: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("1"),
    )
    buy_priority: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("10"),
    )
    sell_priority: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("10"),
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=text("'ACTIVE'"),
    )
    dividend_mode: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=text("'REINVEST'"),
    )
    ai_exposure_bp: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )


class InvestDcaSchedule(Base, TimestampMixin):
    """Automated DCA schedule per fund."""

    __tablename__ = "invest_dca_schedules"
    __table_args__ = (
        CheckConstraint(
            "frequency IN ('TRADING_DAILY', 'BIWEEKLY', 'MONTHLY_DAYS')",
            name="ck_invest_dca_frequency",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    fund_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("invest_funds.id", ondelete="CASCADE"),
        nullable=False,
    )
    amount_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    frequency: Mapped[str] = mapped_column(String(24), nullable=False)
    anchor_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    schedule_days: Mapped[list[int]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'[]'::jsonb"),
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("true"),
    )
    match_keyword: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        server_default=text("''"),
    )


class InvestLot(Base):
    """Fund share lot / pending order for FIFO free-redemption tracking."""

    __tablename__ = "invest_lots"
    __table_args__ = (
        CheckConstraint(
            "source IN ('DCA_AUTO', 'MANUAL', 'REBALANCE', 'CALIBRATION')",
            name="ck_invest_lots_source",
        ),
        CheckConstraint(
            "status IN ("
            "'PENDING_BUY', 'DEDUCTED', 'CONFIRMED', "
            "'FAILED', 'PENDING_SELL', 'SETTLED_SELL'"
            ")",
            name="ck_invest_lots_status",
        ),
        Index(
            "uq_invest_lots_dca_auto",
            "user_id",
            "schedule_id",
            "nominal_date",
            unique=True,
            postgresql_where=text(
                "source = 'DCA_AUTO' AND schedule_id IS NOT NULL AND nominal_date IS NOT NULL"
            ),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    fund_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("invest_funds.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    schedule_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("invest_dca_schedules.id", ondelete="SET NULL"),
        nullable=True,
    )
    source: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    nominal_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    trade_date: Mapped[date] = mapped_column(Date, nullable=False)
    confirm_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    amount_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    shares_1e2: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    remaining_shares_1e2: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default=text("0"),
    )
    nav_1e4: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class InvestNavHistory(Base):
    """Cached fund NAV history (1e-4 precision)."""

    __tablename__ = "invest_nav_history"

    fund_code: Mapped[str] = mapped_column(String(32), primary_key=True)
    nav_date: Mapped[date] = mapped_column(Date, primary_key=True)
    nav_1e4: Mapped[int] = mapped_column(Integer, nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class InvestCashBucket(Base, TimestampMixin):
    """Short-term budget / emergency reserve cash buckets."""

    __tablename__ = "invest_cash_buckets"
    __table_args__ = (
        CheckConstraint(
            "bucket_type IN ('SHORT_TERM_BUDGET', 'EMERGENCY_RESERVE')",
            name="ck_invest_cash_bucket_type",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    bucket_type: Mapped[str] = mapped_column(String(32), nullable=False)
    current_cents: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default=text("0"),
    )
    target_cents: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default=text("0"),
    )
    maturity_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    liquidity_note: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        server_default=text("''"),
    )


class TrustedDevice(Base, TimestampMixin):
    """Trusted mobile device IDs allowed to auto-login without password."""

    __tablename__ = "trusted_devices"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    device_id: Mapped[str] = mapped_column(String(128), unique=True, index=True, nullable=False)
    label: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        server_default=text("'Android'"),
    )


class InvestStrategyRule(Base, TimestampMixin):
    """Per-fund custom take-profit / buy-the-dip threshold rules."""

    __tablename__ = "invest_strategy_rules"
    __table_args__ = (
        CheckConstraint(
            "rule_type IN ('TAKE_PROFIT', 'BUY_DIP')",
            name="ck_invest_strategy_rule_type",
        ),
        CheckConstraint(
            "action_mode IN ('PERCENT', 'FIXED_CENTS')",
            name="ck_invest_strategy_action_mode",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    fund_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("invest_funds.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    rule_type: Mapped[str] = mapped_column(String(24), nullable=False)
    trigger_return_bp: Mapped[int] = mapped_column(Integer, nullable=False)
    action_mode: Mapped[str] = mapped_column(String(24), nullable=False)
    action_value: Mapped[int] = mapped_column(BigInteger, nullable=False)
    note: Mapped[str] = mapped_column(
        String(200),
        nullable=False,
        server_default=text("''"),
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("true"),
    )
