"""add_account_card_last4

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-30 16:35:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("accounts", sa.Column("card_last4", sa.String(length=4), nullable=True))
    op.create_check_constraint(
        "ck_accounts_card_last4_digits",
        "accounts",
        "card_last4 IS NULL OR card_last4 ~ '^[0-9]{4}$'",
    )


def downgrade() -> None:
    op.drop_constraint("ck_accounts_card_last4_digits", "accounts", type_="check")
    op.drop_column("accounts", "card_last4")
