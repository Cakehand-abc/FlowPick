from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin


class Budget(Base, TimestampMixin):
    """Monthly total or category-level budget in cents (year_month='default' for recurring)."""

    __tablename__ = "budgets"
    __table_args__ = (
        CheckConstraint("limit_cents >= 0", name="ck_budgets_limit_non_negative"),
        CheckConstraint(
            "year_month = 'default' OR year_month ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'",
            name="ck_budgets_year_month_format",
        ),
        Index(
            "uq_budgets_ledger_month_total",
            "ledger_id",
            "year_month",
            unique=True,
            postgresql_where=text("category_id IS NULL"),
        ),
        Index(
            "uq_budgets_ledger_category_month",
            "ledger_id",
            "category_id",
            "year_month",
            unique=True,
            postgresql_where=text("category_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ledger_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("ledgers.id", ondelete="CASCADE"),
        nullable=False,
    )
    category_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("categories.id", ondelete="CASCADE"),
        nullable=True,
    )
    year_month: Mapped[str] = mapped_column(String(7), nullable=False)
    limit_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)


class BudgetAlertLog(Base):
    """Deduplication log ensuring 80% / 100% budget alerts fire at most once per month."""

    __tablename__ = "budget_alert_logs"
    __table_args__ = (
        CheckConstraint("threshold IN (80, 100)", name="ck_budget_alerts_threshold"),
        Index(
            "uq_budget_alerts_ledger_month_total",
            "ledger_id",
            "year_month",
            "threshold",
            unique=True,
            postgresql_where=text("category_id IS NULL"),
        ),
        Index(
            "uq_budget_alerts_ledger_cat_month",
            "ledger_id",
            "category_id",
            "year_month",
            "threshold",
            unique=True,
            postgresql_where=text("category_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    ledger_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("ledgers.id", ondelete="CASCADE"),
        nullable=False,
    )
    category_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("categories.id", ondelete="CASCADE"),
        nullable=True,
    )
    year_month: Mapped[str] = mapped_column(String(7), nullable=False)
    threshold: Mapped[int] = mapped_column(Integer, nullable=False)
    spent_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    limit_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    triggered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
