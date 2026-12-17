"""Reminder steps counted from the bill date, and steps that repeat until paid

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-17 18:00:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = '0010'
down_revision: str | None = '0009'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Every step so far counts from the due date
    with op.batch_alter_table('reminder_rules', schema=None) as batch_op:
        batch_op.add_column(sa.Column('basis', sa.String(length=4), nullable=False, server_default='due'))
        batch_op.add_column(sa.Column('repeat_days', sa.Integer(), nullable=True))
        batch_op.drop_constraint('uq_rule_customer_offset', type_='unique')
        batch_op.create_unique_constraint('uq_rule_customer_offset', ['customer_id', 'basis', 'offset_days'])

    with op.batch_alter_table('reminder_steps', schema=None) as batch_op:
        batch_op.add_column(sa.Column('occurrence', sa.Integer(), nullable=False, server_default='0'))
        batch_op.drop_constraint('uq_step_once', type_='unique')
        batch_op.create_unique_constraint('uq_step_once', ['invoice_id', 'rule_id', 'occurrence'])


def downgrade() -> None:
    # Bill-date steps and repeats have no place in the old schema
    op.execute("DELETE FROM reminder_steps WHERE occurrence > 0 "
               "OR rule_id IN (SELECT id FROM reminder_rules WHERE basis <> 'due')")
    op.execute("UPDATE messages SET rule_id = NULL WHERE rule_id IN (SELECT id FROM reminder_rules WHERE basis <> 'due')")
    op.execute("DELETE FROM reminder_rules WHERE basis <> 'due'")
    with op.batch_alter_table('reminder_steps', schema=None) as batch_op:
        batch_op.drop_constraint('uq_step_once', type_='unique')
        batch_op.create_unique_constraint('uq_step_once', ['invoice_id', 'rule_id'])
        batch_op.drop_column('occurrence')

    with op.batch_alter_table('reminder_rules', schema=None) as batch_op:
        batch_op.drop_constraint('uq_rule_customer_offset', type_='unique')
        batch_op.create_unique_constraint('uq_rule_customer_offset', ['customer_id', 'offset_days'])
        batch_op.drop_column('repeat_days')
        batch_op.drop_column('basis')
