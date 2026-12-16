"""Per-customer sending: their own hour and schedule; changes to one message before it goes out

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-16 12:00:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = '0008'
down_revision: str | None = '0007'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 0001 made "offset_days" unique without naming the constraint. On SQLite batch mode can only drop it by a
# name, which this convention gives it; on Postgres it has the default name below.
_SQLITE_NAMES = {"uq": "uq_%(table_name)s_%(column_0_name)s"}
_PG_OLD_UNIQUE = "reminder_rules_offset_days_key"


def upgrade() -> None:
    with op.batch_alter_table('customers', schema=None) as batch_op:
        batch_op.add_column(sa.Column('send_hour', sa.Integer(), nullable=True))

    with op.batch_alter_table('messages', schema=None) as batch_op:
        batch_op.add_column(sa.Column('channel_choice', sa.String(length=10), nullable=True))
        batch_op.add_column(sa.Column('amount_override', sa.Numeric(precision=12, scale=2), nullable=True))
        batch_op.add_column(sa.Column('date_override', sa.Date(), nullable=True))

    sqlite = op.get_bind().dialect.name == 'sqlite'
    with op.batch_alter_table('reminder_rules', schema=None, naming_convention=_SQLITE_NAMES if sqlite else None) as batch_op:
        batch_op.drop_constraint('uq_reminder_rules_offset_days' if sqlite else _PG_OLD_UNIQUE, type_='unique')
        batch_op.add_column(sa.Column('customer_id', sa.Integer(), nullable=True))
        batch_op.create_index(batch_op.f('ix_reminder_rules_customer_id'), ['customer_id'], unique=False)
        batch_op.create_foreign_key('fk_reminder_rules_customer_id', 'customers', ['customer_id'], ['id'])
        batch_op.create_unique_constraint('uq_rule_customer_offset', ['customer_id', 'offset_days'])


def downgrade() -> None:
    op.execute("DELETE FROM reminder_steps WHERE rule_id IN (SELECT id FROM reminder_rules WHERE customer_id IS NOT NULL)")
    op.execute("UPDATE messages SET rule_id = NULL WHERE rule_id IN (SELECT id FROM reminder_rules WHERE customer_id IS NOT NULL)")
    op.execute("DELETE FROM reminder_rules WHERE customer_id IS NOT NULL")
    with op.batch_alter_table('reminder_rules', schema=None) as batch_op:
        batch_op.drop_constraint('uq_rule_customer_offset', type_='unique')
        batch_op.drop_constraint('fk_reminder_rules_customer_id', type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_reminder_rules_customer_id'))
        batch_op.drop_column('customer_id')
        batch_op.create_unique_constraint('uq_reminder_rules_offset_days' if op.get_bind().dialect.name == 'sqlite' else _PG_OLD_UNIQUE, ['offset_days'])

    with op.batch_alter_table('messages', schema=None) as batch_op:
        batch_op.drop_column('date_override')
        batch_op.drop_column('amount_override')
        batch_op.drop_column('channel_choice')

    with op.batch_alter_table('customers', schema=None) as batch_op:
        batch_op.drop_column('send_hour')
