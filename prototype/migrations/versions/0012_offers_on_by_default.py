"""Offers on by default: customers get promotions unless they said STOP or the owner switched offers off

Customers whose offers were simply never switched on get them now. Left off: anyone who said STOP to WhatsApp
messages, anyone who had offers on and then said "stop offers" (their consent date is still recorded), and
anyone whose kept reply is one of the stop words.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-17 23:00:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = '0012'
down_revision: str | None = '0011'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STOP_REPLIES = ["stop", "unsubscribe", "stop all", "band", "band karo", "no more",
                "stop promotions", "stop offers", "no offers", "no promotions"]


def upgrade() -> None:
    customers = sa.table("customers", sa.column("id", sa.Integer), sa.column("marketing_opt_in", sa.Boolean),
                         sa.column("whatsapp_opt_in", sa.Boolean), sa.column("marketing_consent_at", sa.DateTime))
    inbound = sa.table("inbound_messages", sa.column("customer_id", sa.Integer), sa.column("text", sa.Text))
    said_stop = sa.select(inbound.c.customer_id).where(
        inbound.c.customer_id.is_not(None), sa.func.lower(sa.func.trim(inbound.c.text)).in_(STOP_REPLIES))
    op.execute(customers.update()
               .where(customers.c.marketing_opt_in.is_(sa.false()), customers.c.whatsapp_opt_in.is_(sa.true()),
                      customers.c.marketing_consent_at.is_(None), customers.c.id.not_in(said_stop))
               .values(marketing_opt_in=True))


def downgrade() -> None:
    pass  # which customers were switched on can't be told apart afterwards: they keep their offers
