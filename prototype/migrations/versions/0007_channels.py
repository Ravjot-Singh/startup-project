"""Channels: Telegram and unofficial WhatsApp next to Meta

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-12 10:00:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = '0007'
down_revision: str | None = '0006'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table('customers', schema=None) as batch_op:
        batch_op.add_column(sa.Column('channel', sa.String(length=10), nullable=False, server_default='auto'))
        batch_op.add_column(sa.Column('telegram_chat_id', sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column('telegram_link_code', sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column('telegram_linked_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('waweb_known_at', sa.DateTime(), nullable=True))
        batch_op.create_index(batch_op.f('ix_customers_telegram_chat_id'), ['telegram_chat_id'], unique=False)
        batch_op.create_unique_constraint('uq_customers_telegram_link_code', ['telegram_link_code'])

    with op.batch_alter_table('messages', schema=None) as batch_op:
        batch_op.add_column(sa.Column('channel', sa.String(length=10), nullable=True))
        batch_op.add_column(sa.Column('updated_at', sa.DateTime(), nullable=True))
        batch_op.create_index(batch_op.f('ix_messages_updated_at'), ['updated_at'], unique=False)

    with op.batch_alter_table('inbound_messages', schema=None) as batch_op:
        batch_op.add_column(sa.Column('channel', sa.String(length=10), nullable=False, server_default='meta'))

    # Everything sent so far went through Meta or test mode
    op.execute("UPDATE messages SET channel = 'dryrun' WHERE status = 'dryrun'")
    op.execute("UPDATE messages SET channel = 'meta' WHERE status IN ('sent', 'delivered', 'read')")
    op.execute("UPDATE messages SET updated_at = COALESCE(sent_at, created_at)")


def downgrade() -> None:
    with op.batch_alter_table('inbound_messages', schema=None) as batch_op:
        batch_op.drop_column('channel')

    with op.batch_alter_table('messages', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_messages_updated_at'))
        batch_op.drop_column('updated_at')
        batch_op.drop_column('channel')

    with op.batch_alter_table('customers', schema=None) as batch_op:
        batch_op.drop_constraint('uq_customers_telegram_link_code', type_='unique')
        batch_op.drop_index(batch_op.f('ix_customers_telegram_chat_id'))
        batch_op.drop_column('waweb_known_at')
        batch_op.drop_column('telegram_linked_at')
        batch_op.drop_column('telegram_link_code')
        batch_op.drop_column('telegram_chat_id')
        batch_op.drop_column('channel')
