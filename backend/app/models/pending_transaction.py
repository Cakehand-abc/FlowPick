from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin


class PendingTransaction(Base, TimestampMixin):
    """Staging inbox for auto-captured transactions before user confirmation."""

    __tablename__ = "pending_transactions"
    __table_args__ = (
        CheckConstraint("amount_cents > 0", name="ck_pending_tx_amount_positive"),
        CheckConstraint(
            "source IN ('email_imap', 'android_notify', 'manual_import')",
            name="ck_pending_tx_source",
        ),
        CheckConstraint(
            "status IN ('pending', 'confirmed', 'ignored', 'merged')",
            name="ck_pending_tx_status",
        ),
        CheckConstraint(
            "type IN ('expense', 'income', 'transfer')",
            name="ck_pending_tx_type",
        ),
        CheckConstraint(
            "card_last4 IS NULL OR card_last4 ~ '^[0-9]{4}$'",
            name="ck_pending_tx_card_last4_digits",
        ),
        Index(
            "uq_pending_tx_user_source_ext",
            "user_id",
            "source",
            "external_id",
            unique=True,
            postgresql_where=text("external_id IS NOT NULL"),
        ),
        Index(
            "ix_pending_tx_user_status_occurred",
            "user_id",
            "status",
            "occurred_at",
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
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    external_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        server_default=text("'pending'"),
    )
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    amount_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    card_last4: Mapped[str | None] = mapped_column(String(4), nullable=True)
    matched_account_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("accounts.id", ondelete="SET NULL"),
        nullable=True,
    )
    suggested_category_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("categories.id", ondelete="SET NULL"),
        nullable=True,
    )
    merchant: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        server_default=text("''"),
    )
    raw_subject: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        server_default=text("''"),
    )
    raw_excerpt: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("''"),
    )
    confirmed_tx_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("transactions.id", ondelete="SET NULL"),
        nullable=True,
    )
    merged_into_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("pending_transactions.id", ondelete="SET NULL"),
        nullable=True,
    )
    classification_source: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default=text("'fallback'"),
    )
    classification_confidence: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    classification_reason: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        server_default=text("''"),
    )
    suggested_new_category_name: Mapped[str | None] = mapped_column(String(32), nullable=True)
    suggested_new_category_icon: Mapped[str | None] = mapped_column(String(64), nullable=True)
