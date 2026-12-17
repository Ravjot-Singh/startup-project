"""After a customer has paid everything: a thank-you now, and the catalogue a few days later.

* Each 'fully_paid' event (app.payments) queues a thank-you straight away, and a reorder invite with the
  current catalogue PDF for the owner's number of days later (Promotions page, 5 by default).
* The invite is a marketing message: it skips customers whose offers are off (they said STOP, or the owner
  switched them off), and is cancelled if the customer orders again first.
"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import business, config, settings, ui
from app.models import (
    CANCELLED,
    FAILED,
    KIND_RECEIPT,
    KIND_REORDER,
    KIND_THANKS,
    OPENING,
    QUEUED,
    SKIPPED,
    Customer,
    CustomerEvent,
    Invoice,
    Message,
    Receipt,
)
from app.payments import FULLY_PAID
from app.whatsapp.provider import MediaFile, WhatsAppProvider, deliver
from app.whatsapp.templates import REORDER_TEMPLATE, THANKS_TEMPLATE, render

STALE_EVENT_DAYS = 3        # a payoff noticed later than this gets no thank-you (it would be odd so late)


# ---------- when to send the catalogue ----------

def reorder_date(db: Session, paid_on: date) -> date:
    """The owner's number of days after the customer paid everything (at least the next day)."""
    return paid_on + timedelta(days=max(1, settings.get_int(db, "reorder_after_days")))


# ---------- turning payoffs into messages ----------

def process_fully_paid(db: Session, now: datetime) -> tuple[int, int]:
    """Queue a thank-you and a reorder invite for each new payoff. Returns (thanks, invites) queued."""
    events = db.scalars(select(CustomerEvent).where(CustomerEvent.kind == FULLY_PAID, CustomerEvent.handled_at.is_(None))
                        .order_by(CustomerEvent.id)).all()
    thanks = invites = 0
    for ev in events:
        ev.handled_at = now
        if (now.date() - ev.created_at.date()).days > STALE_EVENT_DAYS:
            continue
        customer = ev.customer
        receipt_sent = db.scalar(select(Message.id).where(
            Message.customer_id == customer.id, Message.kind == KIND_RECEIPT, Message.created_at >= ev.created_at,
            Message.status.not_in((QUEUED, FAILED, SKIPPED, CANCELLED))).limit(1))
        if settings.get_bool(db, "send_thank_you") and not receipt_sent:
            db.add(Message(customer=customer, kind=KIND_THANKS, run_date=now.date(), scheduled_for=now, status=QUEUED,
                           amount_due=ev.amount or Decimal(0), idempotency_key=f"thanks:{ev.id}"))
            thanks += 1
        if settings.get_bool(db, "send_reorder_invites") and customer.marketing_opt_in:
            cancel_reorders(db, [customer.id], "Replaced by a newer invite")
            when = reorder_date(db, ev.created_at.date())
            at = datetime.combine(when, time(settings.get_int(db, "reminder_run_hour")))
            db.add(Message(customer=customer, kind=KIND_REORDER, run_date=when, scheduled_for=at, status=QUEUED,
                           idempotency_key=f"reorder:{ev.id}"))
            invites += 1
    db.commit()
    return thanks, invites


def cancel_reorders(db: Session, customer_ids, reason: str = "Ordered again") -> int:
    pending = db.scalars(select(Message).where(Message.kind == KIND_REORDER, Message.status == QUEUED,
                                               Message.customer_id.in_(list(customer_ids)))).all()
    for m in pending:
        m.status, m.error = CANCELLED, reason
    return len(pending)


# ---------- the catalogue sent with invites ----------
# The catalogue library lives in app/catalogue.py; invites send its "current" catalogue.
from app.catalogue import current_catalogue  # noqa: E402


# ---------- sending ----------

def _last_payment(db: Session, customer_id: int) -> Decimal:
    amount = db.scalar(select(Receipt.amount).where(Receipt.customer_id == customer_id, Receipt.source != OPENING)
                       .order_by(Receipt.received_on.desc(), Receipt.id.desc()).limit(1))
    return Decimal(amount or 0)


def send(db: Session, provider: WhatsAppProvider, msg: Message, now: datetime) -> str:
    from app.reminders.engine import _record_result  # shared bookkeeping (attempts, retries)

    customer: Customer = msg.customer
    if msg.kind == KIND_THANKS:
        amount = msg.amount_due if msg.amount_due and msg.amount_due > 0 else _last_payment(db, customer.id)
        params = [customer.display_name, ui.inr(amount), business.details(db).name]
        msg.template_name, msg.amount_due = THANKS_TEMPLATE, amount
        msg.message_preview = render(THANKS_TEMPLATE, params)
        return _record_result(db, msg, deliver(provider, customer, THANKS_TEMPLATE, params), now)

    # reorder invite
    since = msg.created_at.date() if msg.created_at else now.date()
    if db.scalar(select(Invoice.id).where(Invoice.customer_id == customer.id, Invoice.invoice_date >= since).limit(1)):
        msg.status, msg.error = CANCELLED, "Ordered again"
        db.commit()
        return "cancelled"
    catalogue = current_catalogue(db)
    if catalogue is None:
        msg.status, msg.error = SKIPPED, "no catalogue uploaded (Settings)"
        db.commit()
        return "skipped"
    params = [customer.display_name, business.details(db).name]
    msg.template_name = REORDER_TEMPLATE
    msg.message_preview = render(REORDER_TEMPLATE, params) + f"\n[Attached: {catalogue.filename}]"
    media = MediaFile(data=catalogue.data, mime=catalogue.content_type, filename=catalogue.filename)
    return _record_result(db, msg, deliver(provider, customer, REORDER_TEMPLATE, params, media=media), now)
