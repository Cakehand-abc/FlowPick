"""recurring_budget_and_alert_logs

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-04 09:20:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("ck_budgets_year_month_format", "budgets", type_="check")
    op.create_check_constraint(
        "ck_budgets_year_month_format",
        "budgets",
        "year_month = 'default' OR year_month ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'",
    )

    op.create_table(
        "budget_alert_logs",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("ledger_id", sa.BigInteger(), nullable=False),
        sa.Column("category_id", sa.BigInteger(), nullable=True),
        sa.Column("year_month", sa.String(length=7), nullable=False),
        sa.Column("threshold", sa.Integer(), nullable=False),
        sa.Column("spent_cents", sa.BigInteger(), nullable=False),
        sa.Column("limit_cents", sa.BigInteger(), nullable=False),
        sa.Column(
            "triggered_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("threshold IN (80, 100)", name="ck_budget_alerts_threshold"),
        sa.ForeignKeyConstraint(["category_id"], ["categories.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["ledger_id"], ["ledgers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_budget_alerts_ledger_month_total",
        "budget_alert_logs",
        ["ledger_id", "year_month", "threshold"],
        unique=True,
        postgresql_where=sa.text("category_id IS NULL"),
    )
    op.create_index(
        "uq_budget_alerts_ledger_cat_month",
        "budget_alert_logs",
        ["ledger_id", "category_id", "year_month", "threshold"],
        unique=True,
        postgresql_where=sa.text("category_id IS NOT NULL"),
    )

    conn = op.get_bind()
    coffee_id = conn.execute(
        sa.text(
            "SELECT id FROM categories "
            "WHERE user_id IS NULL AND type = 'expense' AND name = '咖啡零食' LIMIT 1"
        )
    ).scalar()
    if coffee_id is None:
        coffee_id = conn.execute(
            sa.text(
                "INSERT INTO categories (user_id, type, name, icon, sort_order) "
                "VALUES (NULL, 'expense', '咖啡零食', 'coffee', 2) RETURNING id"
            )
        ).scalar()

    default_ledgers = conn.execute(
        sa.text("SELECT id FROM ledgers WHERE is_default IS TRUE")
    ).scalars().all()
    for ledger_id in default_ledgers:
        exists = conn.execute(
            sa.text(
                "SELECT id FROM budgets "
                "WHERE ledger_id = :lid AND category_id = :cid LIMIT 1"
            ),
            {"lid": ledger_id, "cid": coffee_id},
        ).scalar()
        if exists is None:
            conn.execute(
                sa.text(
                    "INSERT INTO budgets (ledger_id, category_id, year_month, limit_cents) "
                    "VALUES (:lid, :cid, 'default', 20000)"
                ),
                {"lid": ledger_id, "cid": coffee_id},
            )


def downgrade() -> None:
    op.drop_index("uq_budget_alerts_ledger_cat_month", table_name="budget_alert_logs")
    op.drop_index("uq_budget_alerts_ledger_month_total", table_name="budget_alert_logs")
    op.drop_table("budget_alert_logs")
    op.execute(sa.text("DELETE FROM budgets WHERE year_month = 'default'"))
    op.drop_constraint("ck_budgets_year_month_format", "budgets", type_="check")
    op.create_check_constraint(
        "ck_budgets_year_month_format",
        "budgets",
        "year_month ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'",
    )
