"""Pay links: Razorpay Payment Links (test mode) and the app's own UPI pay page

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-16 18:00:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = '0009'
down_revision: str | None = '0008'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        'pay_links',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('customer_id', sa.Integer(), nullable=False),
        sa.Column('message_id', sa.Integer(), nullable=True),
        sa.Column('provider', sa.String(length=10), nullable=False),
        sa.Column('external_id', sa.String(length=40), nullable=True),
        sa.Column('token', sa.String(length=32), nullable=False),
        sa.Column('url', sa.String(length=300), nullable=False),
        sa.Column('amount', sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column('note', sa.String(length=100), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('amount_paid', sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column('amount_recorded', sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column('payment_ids', sa.String(length=500), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('checked_at', sa.DateTime(), nullable=True),
        sa.Column('paid_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['customer_id'], ['customers.id']),
        sa.ForeignKeyConstraint(['message_id'], ['messages.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('external_id'),
        sa.UniqueConstraint('token'),
    )
    with op.batch_alter_table('pay_links', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_pay_links_customer_id'), ['customer_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_pay_links_status'), ['status'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('pay_links', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_pay_links_status'))
        batch_op.drop_index(batch_op.f('ix_pay_links_customer_id'))
    op.drop_table('pay_links')
