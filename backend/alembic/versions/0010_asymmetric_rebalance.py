"""asymmetric_rebalance_and_defaults

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-13 19:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "invest_configs",
        sa.Column(
            "min_sell_amount_cents",
            sa.BigInteger(),
            server_default=sa.text("20000"),
            nullable=False,
        ),
    )
    op.add_column(
        "invest_configs",
        sa.Column(
            "qdii_sell_buffer_bp",
            sa.Integer(),
            server_default=sa.text("200"),
            nullable=False,
        ),
    )
    op.alter_column(
        "invest_configs",
        "cold_start_min_aum_cents",
        server_default=sa.text("100000"),
    )
    op.alter_column(
        "invest_configs",
        "rebalance_min_aum_cents",
        server_default=sa.text("0"),
    )

    op.add_column(
        "invest_groups",
        sa.Column(
            "is_qdii",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.add_column(
        "invest_groups",
        sa.Column(
            "upper_threshold_bp",
            sa.Integer(),
            server_default=sa.text("500"),
            nullable=False,
        ),
    )
    op.add_column(
        "invest_groups",
        sa.Column(
            "lower_threshold_bp",
            sa.Integer(),
            server_default=sa.text("-500"),
            nullable=False,
        ),
    )

    op.add_column(
        "invest_funds",
        sa.Column(
            "buy_priority",
            sa.Integer(),
            server_default=sa.text("10"),
            nullable=False,
        ),
    )
    op.add_column(
        "invest_funds",
        sa.Column(
            "sell_priority",
            sa.Integer(),
            server_default=sa.text("10"),
            nullable=False,
        ),
    )

    # Apply confirmed asymmetric bucket & fund priority rules
    op.execute(
        "UPDATE invest_configs SET cold_start_min_aum_cents = 100000, rebalance_min_aum_cents = 0, "
        "min_sell_amount_cents = 20000, qdii_sell_buffer_bp = 200"
    )
    op.execute(
        "UPDATE invest_groups SET target_weight_bp = 4000, is_qdii = true, "
        "upper_threshold_bp = 800, lower_threshold_bp = -500 WHERE code = 'US_NDX100'"
    )
    op.execute(
        "UPDATE invest_groups SET target_weight_bp = 2000, is_qdii = true, "
        "upper_threshold_bp = 800, lower_threshold_bp = -500 WHERE code = 'US_SP500'"
    )
    op.execute(
        "UPDATE invest_groups SET target_weight_bp = 1500, is_qdii = false, "
        "upper_threshold_bp = 500, lower_threshold_bp = -500 WHERE code IN ('CN_CSI300', 'CN_DIVIDEND')"
    )
    op.execute(
        "UPDATE invest_groups SET target_weight_bp = 1000, is_qdii = false, "
        "upper_threshold_bp = 500, lower_threshold_bp = -500 WHERE code = 'GOLD'"
    )
    op.execute(
        "UPDATE invest_groups SET target_weight_bp = 0, is_qdii = false, "
        "upper_threshold_bp = 500, lower_threshold_bp = -500 WHERE code = 'BOND'"
    )

    op.execute(
        "UPDATE invest_funds SET buy_priority = 1, sell_priority = 1, "
        "daily_purchase_limit_cents = 20000 WHERE fund_code = '021000'"
    )
    op.execute(
        "UPDATE invest_funds SET buy_priority = 2, sell_priority = 2, "
        "daily_purchase_limit_cents = 1000 WHERE fund_code = '019172'"
    )
    op.execute("UPDATE invest_funds SET status = 'LEGACY_HOLD' WHERE fund_code IN ('016452', '005623')")
    op.execute(
        "UPDATE invest_funds SET buy_priority = 1, sell_priority = 2, "
        "daily_purchase_limit_cents = 1000 WHERE fund_code = '017641'"
    )
    op.execute(
        "UPDATE invest_funds SET buy_priority = 2, sell_priority = 1, "
        "daily_purchase_limit_cents = 5000 WHERE fund_code = '096001'"
    )

    # Set ICBC card as default account ahead of CMB accounts
    op.execute(
        "UPDATE accounts SET sort_order = 5 WHERE card_last4 = '3752' AND sort_order = 0"
    )
    op.execute(
        "UPDATE accounts SET sort_order = 0 WHERE (card_last4 = '2152' OR name LIKE '%工行%') "
        "AND is_archived = false"
    )


def downgrade() -> None:
    op.drop_column("invest_funds", "sell_priority")
    op.drop_column("invest_funds", "buy_priority")
    op.drop_column("invest_groups", "lower_threshold_bp")
    op.drop_column("invest_groups", "upper_threshold_bp")
    op.drop_column("invest_groups", "is_qdii")
    op.alter_column(
        "invest_configs",
        "rebalance_min_aum_cents",
        server_default=sa.text("3000000"),
    )
    op.alter_column(
        "invest_configs",
        "cold_start_min_aum_cents",
        server_default=sa.text("500000"),
    )
    op.drop_column("invest_configs", "qdii_sell_buffer_bp")
    op.drop_column("invest_configs", "min_sell_amount_cents")
