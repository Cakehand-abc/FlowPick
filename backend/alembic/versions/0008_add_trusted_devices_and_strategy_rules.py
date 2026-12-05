"""add_trusted_devices_and_strategy_rules

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-05 21:55:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '0008'
down_revision: str | Sequence[str] | None = '0007'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        'trusted_devices',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('user_id', sa.BigInteger(), nullable=False),
        sa.Column('device_id', sa.String(length=128), nullable=False),
        sa.Column('label', sa.String(length=64), server_default=sa.text("'Android'"), nullable=False),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.Column(
            'updated_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_trusted_devices_device_id'), 'trusted_devices', ['device_id'], unique=True)
    op.create_index(op.f('ix_trusted_devices_user_id'), 'trusted_devices', ['user_id'], unique=False)

    op.create_table(
        'invest_strategy_rules',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('user_id', sa.BigInteger(), nullable=False),
        sa.Column('fund_id', sa.BigInteger(), nullable=False),
        sa.Column('rule_type', sa.String(length=24), nullable=False),
        sa.Column('trigger_return_bp', sa.Integer(), nullable=False),
        sa.Column('action_mode', sa.String(length=24), nullable=False),
        sa.Column('action_value', sa.BigInteger(), nullable=False),
        sa.Column('note', sa.String(length=200), server_default=sa.text("''"), nullable=False),
        sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.Column(
            'updated_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.CheckConstraint("action_mode IN ('PERCENT', 'FIXED_CENTS')", name='ck_invest_strategy_action_mode'),
        sa.CheckConstraint("rule_type IN ('TAKE_PROFIT', 'BUY_DIP')", name='ck_invest_strategy_rule_type'),
        sa.ForeignKeyConstraint(['fund_id'], ['invest_funds.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_invest_strategy_rules_fund_id'), 'invest_strategy_rules', ['fund_id'], unique=False)
    op.create_index(op.f('ix_invest_strategy_rules_user_id'), 'invest_strategy_rules', ['user_id'], unique=False)

    # Split global default category '咖啡零食' -> '咖啡' and ensure '零食' exists
    op.execute(
        """
        UPDATE categories
        SET name = '咖啡'
        WHERE user_id IS NULL AND type = 'expense' AND name = '咖啡零食'
          AND NOT EXISTS (
            SELECT 1 FROM categories c2 WHERE c2.user_id IS NULL AND c2.type = 'expense' AND c2.name = '咖啡'
          )
        """
    )
    op.execute(
        """
        INSERT INTO categories (user_id, type, name, icon, sort_order)
        SELECT NULL, 'expense', '零食', 'snack', 3
        WHERE NOT EXISTS (
            SELECT 1 FROM categories WHERE user_id IS NULL AND type = 'expense' AND name = '零食'
        )
        """
    )


def downgrade() -> None:
    op.drop_index(op.f('ix_invest_strategy_rules_user_id'), table_name='invest_strategy_rules')
    op.drop_index(op.f('ix_invest_strategy_rules_fund_id'), table_name='invest_strategy_rules')
    op.drop_table('invest_strategy_rules')
    op.drop_index(op.f('ix_trusted_devices_user_id'), table_name='trusted_devices')
    op.drop_index(op.f('ix_trusted_devices_device_id'), table_name='trusted_devices')
    op.drop_table('trusted_devices')
