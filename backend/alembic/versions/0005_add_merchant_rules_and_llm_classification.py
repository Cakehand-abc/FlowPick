"""add_merchant_rules_and_llm_classification

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-30 20:56:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "merchant_category_rules",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("tx_type", sa.String(length=16), nullable=False),
        sa.Column("pattern", sa.String(length=128), nullable=False),
        sa.Column("match_type", sa.String(length=16), server_default=sa.text("'exact'"), nullable=False),
        sa.Column("category_id", sa.BigInteger(), nullable=False),
        sa.Column("hit_count", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("source", sa.String(length=32), server_default=sa.text("'user_confirmed'"), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("tx_type IN ('expense', 'income')", name="ck_merchant_rules_tx_type"),
        sa.CheckConstraint("match_type IN ('exact', 'contains')", name="ck_merchant_rules_match_type"),
        sa.CheckConstraint("source IN ('user_confirmed', 'manual')", name="ck_merchant_rules_source"),
        sa.ForeignKeyConstraint(["category_id"], ["categories.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "tx_type", "pattern", name="uq_merchant_rules_user_type_pattern"),
    )
    op.create_index(op.f("ix_merchant_category_rules_user_id"), "merchant_category_rules", ["user_id"], unique=False)

    op.add_column(
        "pending_transactions",
        sa.Column("classification_source", sa.String(length=32), server_default=sa.text("'fallback'"), nullable=False),
    )
    op.add_column(
        "pending_transactions",
        sa.Column("classification_confidence", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column(
        "pending_transactions",
        sa.Column("classification_reason", sa.String(length=255), server_default=sa.text("''"), nullable=False),
    )
    op.add_column(
        "pending_transactions",
        sa.Column("suggested_new_category_name", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "pending_transactions",
        sa.Column("suggested_new_category_icon", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("pending_transactions", "suggested_new_category_icon")
    op.drop_column("pending_transactions", "suggested_new_category_name")
    op.drop_column("pending_transactions", "classification_reason")
    op.drop_column("pending_transactions", "classification_confidence")
    op.drop_column("pending_transactions", "classification_source")
    op.drop_index(op.f("ix_merchant_category_rules_user_id"), table_name="merchant_category_rules")
    op.drop_table("merchant_category_rules")
