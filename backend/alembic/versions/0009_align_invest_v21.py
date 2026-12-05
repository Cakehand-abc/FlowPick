"""align_invest_v21

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-05 23:05:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0009'
down_revision: str | Sequence[str] | None = '0008'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        'invest_configs',
        sa.Column(
            'cold_start_min_aum_cents',
            sa.BigInteger(),
            server_default=sa.text('500000'),
            nullable=False,
        ),
    )

    op.add_column(
        'invest_funds',
        sa.Column('settle_days', sa.Integer(), server_default=sa.text('1'), nullable=False),
    )
    op.alter_column('invest_funds', 'group_id', existing_type=sa.BigInteger(), nullable=True)

    op.execute(
        "UPDATE invest_funds SET settle_days = 2 WHERE fund_code IN ('017641', '019172', '016452')"
    )
    op.execute(
        "UPDATE invest_funds SET ai_exposure_bp = 3500 WHERE fund_code = '017641' AND ai_exposure_bp = 0"
    )
    op.execute(
        "UPDATE invest_funds SET ai_exposure_bp = 6000 WHERE fund_code IN ('019172', '016452') AND ai_exposure_bp = 0"
    )
    op.execute(
        "UPDATE invest_funds SET ai_exposure_bp = 1500 WHERE fund_code = '000311' AND ai_exposure_bp = 0"
    )

    op.drop_constraint('ck_invest_dca_frequency', 'invest_dca_schedules', type_='check')
    op.create_check_constraint(
        'ck_invest_dca_frequency',
        'invest_dca_schedules',
        "frequency IN ('TRADING_DAILY', 'BIWEEKLY', 'MONTHLY_DAYS')",
    )
    op.add_column('invest_dca_schedules', sa.Column('anchor_date', sa.Date(), nullable=True))

    op.add_column('invest_lots', sa.Column('schedule_id', sa.BigInteger(), nullable=True))
    op.add_column('invest_lots', sa.Column('nominal_date', sa.Date(), nullable=True))
    op.add_column('invest_lots', sa.Column('confirm_date', sa.Date(), nullable=True))
    op.create_foreign_key(
        'fk_invest_lots_schedule_id',
        'invest_lots',
        'invest_dca_schedules',
        ['schedule_id'],
        ['id'],
        ondelete='SET NULL',
    )
    op.drop_constraint('ck_invest_lots_status', 'invest_lots', type_='check')
    op.create_check_constraint(
        'ck_invest_lots_status',
        'invest_lots',
        "status IN ('PENDING_BUY', 'DEDUCTED', 'CONFIRMED', 'FAILED', 'PENDING_SELL', 'SETTLED_SELL')",
    )
    op.create_index(
        'uq_invest_lots_dca_auto',
        'invest_lots',
        ['user_id', 'schedule_id', 'nominal_date'],
        unique=True,
        postgresql_where=sa.text(
            "source = 'DCA_AUTO' AND schedule_id IS NOT NULL AND nominal_date IS NOT NULL"
        ),
    )


def downgrade() -> None:
    op.drop_index('uq_invest_lots_dca_auto', table_name='invest_lots')
    op.drop_constraint('ck_invest_lots_status', 'invest_lots', type_='check')
    op.create_check_constraint(
        'ck_invest_lots_status',
        'invest_lots',
        "status IN ('PENDING_BUY', 'DEDUCTED', 'CONFIRMED', 'FAILED', 'PENDING_SELL')",
    )
    op.drop_constraint('fk_invest_lots_schedule_id', 'invest_lots', type_='foreignkey')
    op.drop_column('invest_lots', 'confirm_date')
    op.drop_column('invest_lots', 'nominal_date')
    op.drop_column('invest_lots', 'schedule_id')

    op.drop_column('invest_dca_schedules', 'anchor_date')
    op.drop_constraint('ck_invest_dca_frequency', 'invest_dca_schedules', type_='check')
    op.create_check_constraint(
        'ck_invest_dca_frequency',
        'invest_dca_schedules',
        "frequency IN ('TRADING_DAILY', 'MONTHLY_DAYS')",
    )

    op.alter_column('invest_funds', 'group_id', existing_type=sa.BigInteger(), nullable=False)
    op.drop_column('invest_funds', 'settle_days')
    op.drop_column('invest_configs', 'cold_start_min_aum_cents')
