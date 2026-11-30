"""tighten_constraints

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-30 15:35:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("ck_transactions_transfer_target", "transactions", type_="check")
    op.create_check_constraint(
        "ck_transactions_transfer_target",
        "transactions",
        "(type = 'transfer' AND target_account_id IS NOT NULL "
        "AND target_account_id != account_id) "
        "OR (type != 'transfer' AND target_account_id IS NULL)",
    )
    op.create_check_constraint(
        "ck_budgets_year_month_format",
        "budgets",
        "year_month ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'",
    )


def downgrade() -> None:
    op.drop_constraint("ck_budgets_year_month_format", "budgets", type_="check")
    op.drop_constraint("ck_transactions_transfer_target", "transactions", type_="check")
    op.create_check_constraint(
        "ck_transactions_transfer_target",
        "transactions",
        "type != 'transfer' OR "
        "(target_account_id IS NOT NULL AND target_account_id != account_id)",
    )
