from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin


class Budget(Base, TimestampMixin):
    """Monthly total or category-level budget in cents."""

    __tablename__ = "budgets"
    __table_args__ = (
        CheckConstraint("limit_cents >= 0", name="ck_budgets_limit_non_negative"),
        CheckConstraint(
            "year_month ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'",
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
