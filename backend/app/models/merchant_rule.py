from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin


class MerchantCategoryRule(Base, TimestampMixin):
    """Per-user learned merchant -> category rule."""

    __tablename__ = "merchant_category_rules"
    __table_args__ = (
        CheckConstraint("tx_type IN ('expense', 'income')", name="ck_merchant_rules_tx_type"),
        CheckConstraint("match_type IN ('exact', 'contains')", name="ck_merchant_rules_match_type"),
        CheckConstraint("source IN ('user_confirmed', 'manual')", name="ck_merchant_rules_source"),
        UniqueConstraint(
            "user_id",
            "tx_type",
            "pattern",
            name="uq_merchant_rules_user_type_pattern",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    tx_type: Mapped[str] = mapped_column(String(16), nullable=False)
    pattern: Mapped[str] = mapped_column(String(128), nullable=False)
    match_type: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=text("'exact'"),
    )
    category_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("categories.id", ondelete="CASCADE"),
        nullable=False,
    )
    hit_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("1"),
    )
    source: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default=text("'user_confirmed'"),
    )
    last_used_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
