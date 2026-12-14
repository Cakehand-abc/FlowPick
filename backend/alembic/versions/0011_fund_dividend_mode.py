"""fund_dividend_mode_and_cleanup

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-14 20:20:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0011"
down_revision: str | Sequence[str] | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "invest_funds",
        sa.Column(
            "dividend_mode",
            sa.String(16),
            server_default=sa.text("'REINVEST'"),
            nullable=False,
        ),
    )
    op.create_check_constraint(
        "ck_invest_funds_dividend_mode",
        "invest_funds",
        "dividend_mode IN ('REINVEST', 'CASH')",
    )

    op.execute(
        "UPDATE invest_funds SET dividend_mode = 'CASH' WHERE fund_code = '020602'"
    )
    # Remove empty legacy 016452 placeholder when user holds no lots or DCA on it
    op.execute(
        """
        DELETE FROM invest_funds f
        WHERE f.fund_code = '016452'
          AND f.status = 'LEGACY_HOLD'
          AND NOT EXISTS (SELECT 1 FROM invest_lots l WHERE l.fund_id = f.id)
          AND NOT EXISTS (SELECT 1 FROM invest_dca_schedules s WHERE s.fund_id = f.id)
        """
    )


def downgrade() -> None:
    op.drop_constraint("ck_invest_funds_dividend_mode", "invest_funds", type_="check")
    op.drop_column("invest_funds", "dividend_mode")
