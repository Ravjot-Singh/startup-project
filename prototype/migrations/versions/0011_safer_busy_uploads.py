"""Safer Busy uploads: bills missing from a full upload wait for the owner's check, and can be undone

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-17 21:00:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = '0011'
down_revision: str | None = '0010'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table('import_batches', schema=None) as batch_op:
        batch_op.add_column(sa.Column('kind', sa.String(length=10), nullable=False, server_default='bills'))
        batch_op.add_column(sa.Column('paid_state', sa.String(length=10), nullable=True))
        batch_op.add_column(sa.Column('held_paid', sa.Integer(), nullable=False, server_default='0'))
    op.execute("UPDATE import_batches SET kind = 'customers' WHERE file_name LIKE '[customers]%'")

    with op.batch_alter_table('customer_events', schema=None) as batch_op:
        batch_op.add_column(sa.Column('import_batch_id', sa.Integer(), nullable=True))
        batch_op.create_index(batch_op.f('ix_customer_events_import_batch_id'), ['import_batch_id'], unique=False)
        batch_op.create_foreign_key('fk_customer_events_import_batch_id', 'import_batches', ['import_batch_id'], ['id'])


def downgrade() -> None:
    with op.batch_alter_table('customer_events', schema=None) as batch_op:
        batch_op.drop_constraint('fk_customer_events_import_batch_id', type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_customer_events_import_batch_id'))
        batch_op.drop_column('import_batch_id')

    with op.batch_alter_table('import_batches', schema=None) as batch_op:
        batch_op.drop_column('held_paid')
        batch_op.drop_column('paid_state')
        batch_op.drop_column('kind')
