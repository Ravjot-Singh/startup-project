"""Payment reminders: who gets what, and the outbox that sends it.

Automatic reminders (the schedule)
  * Settings -> Reminder schedule picks what the steps count from: the bill date (default: after 4 days,
    then every 2 days twice, then every day until paid) or the due date. Each has its own list of steps.
  * Each schedule step (ReminderRule) fires once per bill when the bill reaches that many days, and a
    repeating step again every repeat_days until the bill is paid. If the app missed that day (server
    asleep, report uploaded late), the step still fires within GRACE_DAYS; earlier missed steps are not
    sent all at once. ReminderStep remembers which (bill, step, repeat) are done.
  * One message per customer covers all their unpaid bills. Its tone follows the OLDEST unpaid bill, but
    never says "overdue" before a bill is (fit_tone), and a customer gets at most one automatic reminder a day.

Every message (automatic, one-off "remind me on ...", or "send now") is a row in the outbox (Message).
It is written when it is sent, so it always quotes the latest balance; if nothing is owed any more by
then, it is cancelled. A failed send is retried on the next ticks, up to MAX_ATTEMPTS.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, joinedload

from app import bills, business, clock, config, settings, ui
from app.models import (
    CANCELLED,
    FAILED,
    KIND_BILL,
    KIND_MANUAL,
    KIND_ONE_OFF,
    KIND_PROMO,
    KIND_RECEIPT,
    KIND_REMINDER,
    KIND_REORDER,
    KIND_THANKS,
    BASES,
    BASIS_BILL,
    BASIS_DUE,
    MSG_SENDING,
    OPENING,
    PAID,
    QUEUED,
    SKIPPED,
    UNPAID_STATUSES,
    Customer,
    Invoice,
    Message,
    Receipt,
    ReminderRule,
    ReminderStep,
)
from app.whatsapp.provider import MediaFile, WhatsAppProvider, deliver
from app.whatsapp.templates import BILL_TEMPLATE, RECEIPT_TEMPLATE, render

GRACE_DAYS = 3  # a missed step still goes out up to this many days late
MAX_ATTEMPTS = 3
MAX_INVOICES_IN_MESSAGE = 3
AUTO_KINDS = (KIND_REMINDER, KIND_ONE_OFF, KIND_BILL, KIND_THANKS, KIND_REORDER, KIND_PROMO)  # held back by "Pause all sending" and the sending hours
BILL_SEND_DELAY = timedelta(minutes=30)  # time to upload Busy's PDFs after the outstanding report
BILL_MAX_AGE_DAYS = 3  # only bills this recent are sent automatically (not years of history on the first upload)

# Tone when no schedule step applies (no active steps at all)
FALLBACK_TEMPLATES = ((1, "payment_overdue"), (0, "payment_due_today"), (-10**6, "payment_reminder_upcoming"))


@dataclass
class RunSummary:
    run_date: date
    sent: int = 0
    failed: int = 0
    skipped: int = 0
    cancelled: int = 0
    already_done: int = 0
    outside_window: bool = False
    details: list[str] = field(default_factory=list)


# ---------- message content ----------

def fmt_amount(value: Decimal) -> str:
    return ui.inr(value)


# What a preview shows where the pay link goes: the real link is made only when the message is sent
PAY_LINK_LATER = "(a pay link, made when it is sent)"


def _preview_pay(amount: Decimal, note: str) -> str:
    return PAY_LINK_LATER


def _sending_pay(db: Session, customer: Customer, msg: Message):
    """The 'Pay via UPI' text for a message going out now: a Razorpay or own-page link (app/paylinks.py)."""
    from app import paylinks

    return lambda amount, note: paylinks.text_for(db, customer, amount, note, msg)


@dataclass
class Content:
    invoices: list[Invoice]  # every unpaid bill, oldest due first
    focus: list[Invoice]     # the bills the message is about: due or overdue (else the next ones coming due)
    focus_amount: Decimal
    total: Decimal
    params: list[str]


def message_content(customer: Customer, invoices: list[Invoice], today: date,
                    amount: Decimal | None = None, quote_date: date | None = None, pay=_preview_pay) -> Content | None:
    """Template parameters ({{1}}..{{7}}, see app/whatsapp/templates.py), or None if nothing is owed.
    `amount` and `quote_date` are the owner's changes to one message: the amount it asks for ({{3}}, also
    in the UPI link) and the date it quotes ({{6}}). The wording stays the approved template's."""
    unpaid = sorted((i for i in invoices if i.status in UNPAID_STATUSES and i.balance > 0), key=lambda i: (i.due_date, i.id))
    if not unpaid:
        return None
    focus = [i for i in unpaid if i.days_overdue(today) >= 0]
    if not focus:
        first_due = unpaid[0].due_date
        focus = [i for i in unpaid if i.due_date == first_due]
    focus_amount = amount if amount is not None and amount > 0 else sum((i.balance for i in focus), Decimal(0))
    total = sum((i.balance for i in unpaid), Decimal(0))
    nos = ", ".join(i.invoice_no for i in focus[:MAX_INVOICES_IN_MESSAGE])
    if len(focus) > MAX_INVOICES_IN_MESSAGE:
        nos += f" +{len(focus) - MAX_INVOICES_IN_MESSAGE} more"
    biz = business.of(customer)
    params = [
        customer.display_name,
        biz.name,
        fmt_amount(focus_amount),
        fmt_amount(total),
        nos,
        (quote_date or focus[0].due_date).strftime("%d-%b-%Y"),
        pay(focus_amount, f"Dues {customer.code or customer.id}"),
    ]
    return Content(invoices=unpaid, focus=focus, focus_amount=focus_amount, total=total, params=params)


def schedule_basis(db: Session) -> str:
    """What the schedule counts from: BASIS_BILL (the bill date) or BASIS_DUE (the due date)."""
    value = settings.get(db, "reminder_basis")
    return value if value in BASES else BASIS_DUE


def has_own_schedule(db: Session, customer: Customer) -> bool:
    """A customer with any steps of their own in the list in use (even all switched off) uses only those."""
    return customer.id is not None and db.scalar(
        select(ReminderRule.id).where(ReminderRule.customer_id == customer.id,
                                      ReminderRule.basis == schedule_basis(db)).limit(1)) is not None


def active_rules(db: Session, customer: Customer | None = None) -> list[ReminderRule]:
    """The switched-on schedule steps: the customer's own if they have any, else the ones in Settings."""
    own = customer is not None and has_own_schedule(db, customer)
    owner = ReminderRule.customer_id == customer.id if own else ReminderRule.customer_id.is_(None)
    return list(db.scalars(select(ReminderRule).where(ReminderRule.is_active, owner, ReminderRule.basis == schedule_basis(db))
                           .order_by(ReminderRule.offset_days)).all())


def _rules_by_customer(db: Session) -> tuple[list[ReminderRule], dict[int, list[ReminderRule]]]:
    """All switched-on steps of the list in use at once: (the steps in Settings, {customer id: their own steps})."""
    basis = schedule_basis(db)
    everyone: list[ReminderRule] = []
    own: dict[int, list[ReminderRule]] = {cid: [] for cid in db.scalars(
        select(ReminderRule.customer_id).where(ReminderRule.customer_id.is_not(None), ReminderRule.basis == basis).distinct())}
    for r in db.scalars(select(ReminderRule).where(ReminderRule.is_active, ReminderRule.basis == basis)
                        .order_by(ReminderRule.offset_days)):
        (everyone if r.customer_id is None else own[r.customer_id]).append(r)
    return everyone, own


def step_age(inv: Invoice, rule: ReminderRule, today: date) -> int:
    """How far the bill is along the step's count: days since the bill date, or days past the due date."""
    return (today - inv.invoice_date).days if rule.basis == BASIS_BILL else inv.days_overdue(today)


def _start(inv: Invoice, rule: ReminderRule) -> date:
    return (inv.invoice_date if rule.basis == BASIS_BILL else inv.due_date) + timedelta(days=rule.offset_days)


def due_occurrence(inv: Invoice, rule: ReminderRule, today: date) -> int | None:
    """Which repeat of the step is due for this bill today (0 = its first day), or None. A day missed by
    up to GRACE_DAYS still counts; older ones are let go."""
    late = step_age(inv, rule, today) - rule.offset_days
    if late < 0:
        return None
    k = late // rule.repeat_days if rule.repeat_days else 0
    return k if late - k * (rule.repeat_days or 0) < GRACE_DAYS else None


def next_occurrence(inv: Invoice, rule: ReminderRule, today: date, done: set) -> tuple[date, int] | None:
    """The next day (today or later) this step reminds about this bill and which repeat that is, or None."""
    k = due_occurrence(inv, rule, today)
    if k is not None and (inv.id, rule.id, k) not in done:
        return today, k
    late = step_age(inv, rule, today) - rule.offset_days
    if late < 0:
        k = 0
    elif not rule.repeat_days:
        return None
    else:
        k = late // rule.repeat_days + 1
    return _start(inv, rule) + timedelta(days=k * (rule.repeat_days or 0)), k


def _done_steps(db: Session, invoice_ids: list[int]) -> set[tuple[int, int, int]]:
    if not invoice_ids:
        return set()
    return set(db.execute(select(ReminderStep.invoice_id, ReminderStep.rule_id, ReminderStep.occurrence)
                          .where(ReminderStep.invoice_id.in_(invoice_ids))).all())


def send_hour(db: Session, customer: Customer) -> int:
    """The hour this customer's automatic reminders go out from: their own, or the one in Settings."""
    return customer.send_hour if customer.send_hour is not None else settings.get_int(db, "reminder_run_hour")


OVERDUE_TONES = ("payment_overdue", "payment_overdue_firm", "payment_final_notice")


def fit_tone(template: str, days_overdue: int) -> str:
    """Keep the wording true: no 'overdue' before the bill is due, no 'due on' once it is overdue."""
    if days_overdue < 0:
        return "payment_reminder_upcoming" if template in OVERDUE_TONES or template == "payment_due_today" else template
    if days_overdue == 0:
        return "payment_due_today" if template in OVERDUE_TONES or template == "payment_reminder_upcoming" else template
    return "payment_overdue" if template in ("payment_reminder_upcoming", "payment_due_today") else template


def tone_template(rules: list[ReminderRule], invoices: list[Invoice], today: date) -> tuple[ReminderRule | None, str]:
    """The step whose tone fits the customer's OLDEST unpaid bill, and its template (kept true by fit_tone)."""
    overdue = max(i.days_overdue(today) for i in invoices)
    if not rules:
        return None, next(t for limit, t in FALLBACK_TEMPLATES if overdue >= limit)
    worst = max(step_age(i, rules[0], today) for i in invoices)
    reached = [r for r in rules if r.offset_days <= worst]
    r = reached[-1] if reached else rules[0]  # nothing reached yet: the gentlest step
    return r, fit_tone(r.template_name, overdue)


def skip_reason(db: Session, customer: Customer, today: date, kind: str = KIND_REMINDER,
                paid_today: set[int] | None = None) -> str | None:
    """Why this message can't go to the customer now, or None. `paid_today` (customer ids with a payment
    today) saves a query per customer when checking many."""
    if not customer.is_active:
        return "customer inactive"
    if not customer.whatsapp_opt_in:
        return "not opted in to WhatsApp"
    if not customer.phone and not customer.telegram_chat_id:
        return "no phone number"
    if customer.reminders_paused and kind not in (KIND_MANUAL, KIND_BILL, KIND_THANKS, KIND_RECEIPT):
        return "reminders paused"
    if kind in (KIND_REORDER, KIND_PROMO) and not customer.marketing_opt_in:
        return "hasn't agreed to offers and catalogues"
    if kind == KIND_REMINDER:
        if paid_today is not None:
            if customer.id in paid_today:
                return "payment recorded today"
        elif db.scalar(select(Receipt.id).where(Receipt.customer_id == customer.id, Receipt.received_on == today,
                                                Receipt.source != OPENING).limit(1)):
            return "payment recorded today"
    return None


def unpaid_by_customer(db: Session, customer_ids: list[int] | None = None) -> dict[int, list[Invoice]]:
    stmt = select(Invoice).options(joinedload(Invoice.customer)).where(Invoice.status.in_(UNPAID_STATUSES))
    if customer_ids is not None:
        stmt = stmt.where(Invoice.customer_id.in_(customer_ids))
    out: dict[int, list[Invoice]] = defaultdict(list)
    for inv in db.scalars(stmt).all():
        if inv.balance > 0:
            out[inv.customer_id].append(inv)
    return out


# ---------- the schedule ----------

def auto_key(customer_id: int, day: date) -> str:
    return f"auto:{customer_id}:{day.isoformat()}"


@dataclass
class PlannedReminder:
    """A customer with schedule steps due today, and what the reminder would say."""

    customer: Customer
    rule: ReminderRule  # the step whose tone it has
    template: str       # that tone, kept true to the bills (fit_tone)
    steps: list[tuple[Invoice, ReminderRule, int]]  # (bill, step, which repeat)
    content: Content
    skip_reason: str | None = None
    existing: Message | None = None  # today's automatic reminder, if one was already made

    @property
    def total(self) -> Decimal:
        return self.content.total

    @property
    def params(self) -> list[str]:
        return self.content.params


def plan_reminders(db: Session, today: date) -> list[PlannedReminder]:
    """Who has schedule steps due today. Read-only: used by the run itself and the Today page."""
    everyone, own = _rules_by_customer(db)
    if not everyone and not any(own.values()):
        return []
    by_customer = unpaid_by_customer(db)
    done = _done_steps(db, [i.id for invs in by_customer.values() for i in invs])
    # Two lookups for everyone at once, instead of two queries per customer
    paid_today = set(db.scalars(select(Receipt.customer_id).where(
        Receipt.received_on == today, Receipt.source != OPENING, Receipt.customer_id.in_(list(by_customer)))).all())
    keys = {auto_key(cid, today): cid for cid in by_customer}
    existing = {m.customer_id: m for m in db.scalars(select(Message).where(Message.idempotency_key.in_(list(keys)))).all()}

    plan = []
    for cid in sorted(by_customer):
        invoices = by_customer[cid]
        rules = own.get(cid, everyone)
        steps = [(inv, r, k) for inv in invoices for r in rules
                 if (k := due_occurrence(inv, r, today)) is not None and (inv.id, r.id, k) not in done]
        if not steps:
            continue
        customer = invoices[0].customer
        rule, template = tone_template(rules, invoices, today)
        plan.append(PlannedReminder(
            customer=customer, rule=rule, template=template, steps=steps, content=message_content(customer, invoices, today),
            skip_reason=skip_reason(db, customer, today, paid_today=paid_today),
            existing=existing.get(cid),
        ))
    return plan


def enqueue_due_reminders(db: Session, now: datetime, summary: RunSummary | None = None,
                          hour_floor: int | None = None) -> list[Message]:
    """Put today's due schedule steps in the outbox (one message per customer) and mark the steps done.
    A customer with their own hour waits until then; everyone else waits until `hour_floor` (the hour in
    Settings, which the tick passes; "Run now" passes none)."""
    today = now.date()
    created = []
    for p in plan_reminders(db, today):
        if p.existing:
            # Already made by today's run (a bill that came in since waits for tomorrow), or the owner changed
            # this planned reminder beforehand: then it has no steps yet, and these are covered by it
            if not db.scalar(select(ReminderStep.id).where(ReminderStep.message_id == p.existing.id).limit(1)):
                for inv, rule, k in p.steps:
                    db.add(ReminderStep(invoice_id=inv.id, rule_id=rule.id, occurrence=k, message_id=p.existing.id))
            if summary:
                summary.already_done += 1
            continue
        hour = p.customer.send_hour if p.customer.send_hour is not None else hour_floor
        if hour is not None and now.hour < hour:
            continue  # their hour hasn't come yet; a later tick today queues it
        if p.skip_reason:  # not queued: if fixed within the grace days (e.g. number added), it still goes out
            if summary:
                summary.skipped += 1
                summary.details.append(f"Skipped {p.customer.display_name}: {p.skip_reason}")
            continue
        msg = Message(customer=p.customer, kind=KIND_REMINDER, rule=p.rule, template_name=p.template,
                      run_date=today, scheduled_for=now, status=QUEUED, idempotency_key=auto_key(p.customer.id, today))
        db.add(msg)
        db.flush()
        for inv, rule, k in p.steps:
            db.add(ReminderStep(invoice_id=inv.id, rule_id=rule.id, occurrence=k, message_id=msg.id))
        created.append(msg)
    db.commit()
    return created


# ---------- the outbox ----------

def claim(db: Session, msg: Message) -> bool:
    """Take a queued message for sending, so two senders (e.g. the scheduler and a second server) never both
    send it: only the one whose UPDATE finds it still queued with the same tries count gets it."""
    tried = msg.attempts or 0
    taken = db.execute(
        update(Message)
        .where(Message.id == msg.id, Message.status == QUEUED, func.coalesce(Message.attempts, 0) == tried)
        .values(attempts=tried + 1)
        .execution_options(synchronize_session=False)
    ).rowcount == 1
    db.commit()
    db.refresh(msg)
    return taken


def send_one(db: Session, provider: WhatsAppProvider, msg: Message, now: datetime) -> str:
    """Write and send one message. Returns 'sent', 'retrying', 'failed', 'skipped', 'cancelled', or 'taken'
    when another sender already has it."""
    tried = msg.attempts or 0
    if not claim(db, msg):
        return "taken"
    outcome = _send_claimed(db, provider, msg, now)
    if outcome in ("skipped", "cancelled") and msg.attempts != tried:  # not tried after all: don't count it
        msg.attempts = tried
        db.commit()
    return outcome


def _send_claimed(db: Session, provider: WhatsAppProvider, msg: Message, now: datetime) -> str:
    today = now.date()
    customer = msg.customer
    reason = skip_reason(db, customer, today, msg.kind)
    if reason:
        msg.status, msg.error = SKIPPED, reason
        db.commit()
        return "skipped"
    if msg.kind == KIND_BILL:
        return _send_bill(db, provider, msg, now)
    if msg.kind == KIND_RECEIPT:
        return _send_receipt(db, provider, msg, now)
    if msg.kind in (KIND_THANKS, KIND_REORDER):
        from app.reminders import followups

        return followups.send(db, provider, msg, now)
    if msg.kind == KIND_PROMO:
        from app import promotions

        return promotions.send(db, provider, msg, now)
    invoices = unpaid_by_customer(db, [customer.id]).get(customer.id, [])
    content = message_content(customer, invoices, today, msg.amount_override, msg.date_override,
                              pay=_sending_pay(db, customer, msg))
    if content is None:
        msg.status, msg.error = CANCELLED, "Nothing owed any more"
        db.commit()
        return "cancelled"
    if not msg.template_name or msg.kind != KIND_REMINDER:
        rule, template = tone_template(active_rules(db, customer), content.invoices, today)
        msg.template_name = template
        msg.rule = msg.rule or rule
    msg.invoice_nos = ",".join(i.invoice_no for i in content.invoices)
    msg.amount_due = content.total
    msg.message_preview = render(msg.template_name, content.params)

    result = deliver(provider, customer, msg.template_name, content.params, first=msg.channel_choice)
    return _record_result(db, msg, result, now)


def _record_result(db: Session, msg: Message, result, now: datetime) -> str:
    """After a send: `claim` has already counted the try in msg.attempts."""
    if getattr(result, "channel", None):
        msg.channel = result.channel
    if result.ok:
        # status "sending" (unofficial WhatsApp): handed over; its receipts move it on to sent/delivered/read
        msg.status, msg.provider_msg_id, msg.error, msg.sent_at = result.status, result.message_id, None, now
        outcome = "sent"
    elif getattr(result, "skip", False):  # no channel can reach this customer: retrying won't help
        msg.status, msg.error = SKIPPED, result.error
        outcome = "skipped"
    else:
        msg.error = result.error
        msg.status = FAILED if msg.attempts >= MAX_ATTEMPTS else QUEUED  # queued again = retried next tick
        outcome = "failed" if msg.status == FAILED else "retrying"
    db.commit()
    return outcome


def bill_params(inv: Invoice, pay=_preview_pay) -> list[str]:
    balance = max(inv.balance, Decimal(0))
    biz = business.of(inv)
    return [
        inv.customer.display_name,
        biz.name,
        inv.invoice_no,
        inv.invoice_date.strftime("%d-%b-%Y"),
        fmt_amount(inv.amount),
        fmt_amount(balance),
        inv.due_date.strftime("%d-%b-%Y"),
        pay(balance, f"Bill {inv.invoice_no}") if balance > 0 else "nothing due, thank you",
    ]


def _send_bill(db: Session, provider: WhatsAppProvider, msg: Message, now: datetime) -> str:
    inv = msg.invoice
    if inv is None:
        msg.status, msg.error = CANCELLED, "Bill no longer exists"
        db.commit()
        return "cancelled"
    if msg.idempotency_key and inv.status == PAID:  # automatic bill message, but already paid: not needed
        msg.status, msg.error = CANCELLED, "Already paid"
        db.commit()
        return "cancelled"
    pdf = bills.bill_pdf(db, inv)
    params = bill_params(inv, pay=_sending_pay(db, msg.customer, msg))
    msg.template_name = BILL_TEMPLATE
    msg.invoice_nos = inv.invoice_no
    msg.amount_due = max(inv.balance, Decimal(0))
    msg.message_preview = render(BILL_TEMPLATE, params) + f"\n[Attached: {pdf.filename}" + (" from Busy]" if pdf.from_busy else ", bill summary]")
    result = deliver(provider, msg.customer, BILL_TEMPLATE, params, first=msg.channel_choice,
                     media=MediaFile(data=pdf.data, mime=bills.PDF_MIME, filename=pdf.filename))
    return _record_result(db, msg, result, now)


def receipt_params(db: Session, customer: Customer, amount: Decimal, received_on: date, pay=_preview_pay) -> list[str]:
    """{{1}}..{{5}} of the payment receipt: who, business, amount, date, and what is left to pay."""
    biz = business.details(db)
    left = sum((i.balance for i in unpaid_by_customer(db, [customer.id]).get(customer.id, [])), Decimal(0))
    rest = (f"Balance still due: Rs. {fmt_amount(left)}. Pay via UPI: "
            f"{pay(left, f'Dues {customer.code or customer.id}')}") if left > 0 else "Nothing more is due."
    return [customer.display_name, biz.name, fmt_amount(amount), received_on.strftime("%d-%b-%Y"), rest]


def _send_receipt(db: Session, provider: WhatsAppProvider, msg: Message, now: datetime) -> str:
    params = receipt_params(db, msg.customer, msg.amount_override or Decimal(0), msg.date_override or now.date(),
                            pay=_sending_pay(db, msg.customer, msg))
    msg.template_name = RECEIPT_TEMPLATE
    msg.amount_due = msg.amount_override
    msg.message_preview = render(RECEIPT_TEMPLATE, params)
    result = deliver(provider, msg.customer, RECEIPT_TEMPLATE, params, first=msg.channel_choice)
    return _record_result(db, msg, result, now)


def send_receipt_now(db: Session, provider: WhatsAppProvider, receipt: Receipt, now: datetime | None = None) -> Message:
    """The owner ticked "Send a receipt" while recording a payment: it goes out straight away."""
    now = now or clock.now()
    msg = Message(customer_id=receipt.customer_id, kind=KIND_RECEIPT, run_date=now.date(), scheduled_for=now,
                  status=QUEUED, amount_override=receipt.amount, date_override=receipt.received_on)
    db.add(msg)
    db.flush()
    send_one(db, provider, msg, now)
    return msg


def queue_new_bills(db: Session, invoices: list[Invoice], now: datetime | None = None) -> list[Message]:
    """After an upload from Busy: queue each new, recent bill's PDF to its customer (once per bill)."""
    now = now or clock.now()
    if not settings.get_bool(db, "send_bills_automatically"):
        return []
    queued = []
    for inv in invoices:
        if (now.date() - inv.invoice_date).days > BILL_MAX_AGE_DAYS or inv.status == PAID:
            continue
        key = f"bill:{inv.id}"
        if db.scalar(select(Message.id).where(Message.idempotency_key == key)):
            continue
        msg = Message(customer_id=inv.customer_id, kind=KIND_BILL, invoice_id=inv.id, run_date=now.date(),
                      scheduled_for=now + BILL_SEND_DELAY, status=QUEUED, idempotency_key=key)
        db.add(msg)
        queued.append(msg)
    db.commit()
    return queued


def send_bill_now(db: Session, provider: WhatsAppProvider, inv: Invoice, now: datetime | None = None) -> Message:
    """The owner pressed "Send bill": goes out straight away, with the Busy PDF if uploaded."""
    now = now or clock.now()
    _refuse_repeat(db, now, KIND_BILL, inv.customer_id, inv.id)
    msg = Message(customer_id=inv.customer_id, kind=KIND_BILL, invoice_id=inv.id, run_date=now.date(),
                  scheduled_for=now, status=QUEUED, created_at=now)
    db.add(msg)
    db.flush()
    send_one(db, provider, msg, now)
    return msg


def due_messages(db: Session, now: datetime, kinds=AUTO_KINDS) -> list[Message]:
    return list(db.scalars(
        select(Message).options(joinedload(Message.customer))
        .where(Message.status == QUEUED, Message.kind.in_(kinds),
               (Message.scheduled_for.is_(None)) | (Message.scheduled_for <= now))
        .order_by(Message.scheduled_for, Message.id)
    ).all())


STALE_HANDOFF = timedelta(minutes=30)


def give_up_on_stale_handoffs(db: Session, now: datetime) -> None:
    """Messages handed to the unofficial WhatsApp sender that it never confirmed (e.g. it was restarted)."""
    stale = db.scalars(select(Message).where(Message.status == MSG_SENDING, Message.sent_at < now - STALE_HANDOFF)).all()
    for msg in stale:
        msg.status, msg.error = FAILED, "No confirmation from the WhatsApp demo number: check the customer's chat before resending"
    if stale:
        db.commit()


def in_send_window(db: Session, now: datetime) -> tuple[bool, int, int]:
    start, end = settings.get_int(db, "send_window_start"), settings.get_int(db, "send_window_end")
    return start <= now.hour < end, start, end


def send_due(db: Session, provider: WhatsAppProvider, now: datetime, summary: RunSummary) -> RunSummary:
    """Send everything in the outbox whose time has come (automatic and one-off reminders, retries).
    Promotion messages go out at most `promo_batch_size` per call; the rest wait for the next tick."""
    from app import promotions

    give_up_on_stale_handoffs(db, now)
    promo_budget = settings.get_int(db, "promo_batch_size")
    for msg in due_messages(db, now):
        if msg.kind == KIND_PROMO:
            if promo_budget <= 0:
                continue
            promo_budget -= 1
        outcome = send_one(db, provider, msg, now)
        name = msg.customer.display_name
        if outcome == "sent":
            summary.sent += 1
            summary.details.append(f"{ui.tone(msg.template_name)} -> {name} (Rs. {fmt_amount(msg.amount_due)})")
        elif outcome in ("failed", "retrying"):
            summary.failed += 1
            summary.details.append(f"FAILED {name}: {msg.error}" + (" (will retry)" if outcome == "retrying" else ""))
        elif outcome == "skipped":
            summary.skipped += 1
            summary.details.append(f"Skipped {name}: {msg.error}")
        elif outcome == "cancelled":
            summary.cancelled += 1
    promotions.refresh_statuses(db, now)
    return summary


def run_reminders(
    db: Session,
    provider: WhatsAppProvider,
    today: date | None = None,
    now: datetime | None = None,
    enforce_window: bool = True,
    hour_floor: int | None = None,
) -> RunSummary:
    """Queue today's due schedule steps and send everything that is due."""
    now = now or (datetime.combine(today, time(12, 0)) if today else clock.now())
    today = today or now.date()
    if now.date() != today:
        now = datetime.combine(today, now.time())
    summary = RunSummary(run_date=today)
    _process_followups(db, now)
    ok, start, end = in_send_window(db, now)
    if enforce_window and not ok:
        summary.outside_window = True
        summary.details.append(f"Not sending: {now:%H:%M} is outside the {start}:00-{end}:00 window")
        return summary
    if not db.scalar(select(ReminderRule.id).where(ReminderRule.is_active).limit(1)):
        summary.details.append("No active reminder steps")
    enqueue_due_reminders(db, now, summary, hour_floor)
    return send_due(db, provider, now, summary)


def send_pending(db: Session, provider: WhatsAppProvider, now: datetime) -> RunSummary:
    """Before the daily run hour: only one-off reminders and retries whose time has come."""
    summary = RunSummary(run_date=now.date())
    _process_followups(db, now)
    ok, _, _ = in_send_window(db, now)
    if not ok:
        summary.outside_window = True
        return summary
    return send_due(db, provider, now, summary)


def _process_followups(db: Session, now: datetime) -> None:
    """Turn new payoffs into a thank-you and a reorder invite (app/reminders/followups.py)."""
    from app.reminders import followups

    followups.process_fully_paid(db, now)


# ---------- the owner's own reminders ----------

class ScheduleError(ValueError):
    """Shown to the owner as-is."""


REPEAT_GUARD = timedelta(minutes=2)
_NOT_GONE = (FAILED, SKIPPED, CANCELLED)


def _refuse_repeat(db: Session, now: datetime, kind: str, customer_id: int, invoice_id: int | None = None) -> None:
    """A double click or a second tab: the same message to the same customer a moment ago is not sent twice."""
    q = select(Message.id).where(Message.kind == kind, Message.customer_id == customer_id,
                                 Message.created_at >= now - REPEAT_GUARD, Message.status.not_in(_NOT_GONE))
    if invoice_id is not None:
        q = q.where(Message.invoice_id == invoice_id)
    if db.scalar(q.limit(1)):
        raise ScheduleError("That was sent a moment ago. Check the Messages page before sending it again")


def send_now(db: Session, provider: WhatsAppProvider, customer: Customer, now: datetime | None = None) -> Message:
    """The owner pressed "Send reminder now": goes out straight away, even outside sending hours or when paused."""
    now = now or clock.now()
    _refuse_repeat(db, now, KIND_MANUAL, customer.id)
    msg = Message(customer=customer, kind=KIND_MANUAL, run_date=now.date(), scheduled_for=now, status=QUEUED,
                  created_at=now)
    db.add(msg)
    db.flush()
    send_one(db, provider, msg, now)
    return msg


def schedule_one_off(db: Session, customer: Customer, when: datetime, note: str | None = None,
                     is_promise: bool = False, now: datetime | None = None) -> Message:
    """'Remind on <date> at <time>' for one customer, e.g. the day they promised to pay."""
    now = now or clock.now()
    if when <= now:
        raise ScheduleError("Choose a time in the future")
    if not customer.phone and not customer.telegram_chat_id:
        raise ScheduleError("Add a WhatsApp number (or connect Telegram) for this customer first")
    msg = Message(customer=customer, kind=KIND_ONE_OFF, run_date=when.date(), scheduled_for=when, status=QUEUED,
                  note=(note or "").strip()[:200] or None, is_promise=is_promise)
    db.add(msg)
    db.commit()
    return msg


def cancel_message(db: Session, msg: Message) -> None:
    if msg.status != QUEUED:
        raise ScheduleError("That reminder has already been handled")
    msg.status, msg.error = CANCELLED, "Cancelled by you"
    db.commit()


# ---------- what's coming, and the owner's changes to one message ----------

REMINDER_KINDS = (KIND_REMINDER, KIND_ONE_OFF, KIND_MANUAL)  # payment reminders: amount and date can be changed


@dataclass
class NextReminder:
    """The next automatic reminder the schedule will send a customer."""

    day: date
    at: datetime
    rule: ReminderRule
    template: str
    content: Content
    preview: str
    existing: Message | None = None  # already in the outbox (the owner changed it beforehand)


def next_reminder(db: Session, customer: Customer, now: datetime) -> NextReminder | None:
    """Worked out from the customer's schedule steps and unpaid bills; None when nothing is planned."""
    today = now.date()
    if customer.reminders_paused or not customer.whatsapp_opt_in or not (customer.phone or customer.telegram_chat_id):
        return None
    invoices = unpaid_by_customer(db, [customer.id]).get(customer.id, [])
    rules = active_rules(db, customer)
    if not invoices or not rules:
        return None
    done = _done_steps(db, [i.id for i in invoices])
    days = {nxt[0] for inv in invoices for r in rules if (nxt := next_occurrence(inv, r, today, done)) is not None}
    hour = send_hour(db, customer)
    for day in sorted(days):
        existing = db.scalar(select(Message).where(Message.idempotency_key == auto_key(customer.id, day)))
        if existing is not None and existing.status != QUEUED:
            continue  # that day's reminder was already sent or cancelled
        rule, template = tone_template(rules, invoices, day)
        content = message_content(customer, invoices, day, existing.amount_override if existing else None,
                                  existing.date_override if existing else None)
        if content is None or rule is None:
            return None
        at = existing.scheduled_for if existing else datetime.combine(day, time(hour))
        return NextReminder(day=day, at=at, rule=rule, template=template, content=content,
                            preview=render(existing.template_name if existing else template, content.params), existing=existing)
    return None


def plan_editable(db: Session, customer: Customer, now: datetime) -> Message:
    """Put the next automatic reminder in the outbox now, so the owner can change it before it goes out.
    It keeps that day's key, so on the day the schedule counts it instead of making another one."""
    nr = next_reminder(db, customer, now)
    if nr is None:
        raise ScheduleError("No automatic reminder is planned for this customer")
    if nr.existing is not None:
        return nr.existing
    msg = Message(customer=customer, kind=KIND_REMINDER, rule=nr.rule, template_name=nr.template,
                  run_date=nr.day, scheduled_for=nr.at, status=QUEUED, idempotency_key=auto_key(customer.id, nr.day))
    db.add(msg)
    db.commit()
    return msg


def preview(db: Session, msg: Message, now: datetime) -> str:
    """The text a waiting message would have if it went out now (sent messages keep what was sent)."""
    if msg.status != QUEUED:
        return msg.message_preview
    if msg.kind == KIND_BILL and msg.invoice is not None:
        return render(BILL_TEMPLATE, bill_params(msg.invoice))
    if msg.kind not in REMINDER_KINDS:
        return msg.message_preview or ""
    day = max(now.date(), msg.scheduled_for.date() if msg.scheduled_for else now.date())
    invoices = unpaid_by_customer(db, [msg.customer_id]).get(msg.customer_id, [])
    content = message_content(msg.customer, invoices, day, msg.amount_override, msg.date_override)
    if content is None:
        return "Nothing is owed now, so this won't be sent."
    template = msg.template_name if msg.kind == KIND_REMINDER and msg.template_name else \
        tone_template(active_rules(db, msg.customer), content.invoices, day)[1]
    return render(template, content.params)


def edit_message(db: Session, msg: Message, when: datetime, channel: str | None, amount: Decimal | None,
                 quote_date: date | None, now: datetime) -> None:
    """The owner's changes to one waiting message. The wording stays the approved template's."""
    if msg.status != QUEUED:
        raise ScheduleError("That message has already been handled")
    if when < now - timedelta(minutes=1):
        raise ScheduleError("Choose a time from now on")
    if amount is not None and amount <= 0:
        raise ScheduleError("Enter an amount above zero, or leave it empty")
    msg.scheduled_for, msg.run_date = when, when.date()
    msg.channel_choice = None if channel in (None, "", "auto") else channel
    if msg.kind in REMINDER_KINDS:
        msg.amount_override, msg.date_override = amount, quote_date
    db.commit()


def call_list(db: Session, today: date | None = None, min_days_overdue: int = 15) -> list[dict]:
    """Customers whose oldest unpaid invoice is at least min_days_overdue late, worst first."""
    today = today or clock.today()
    rows: dict[int, dict] = {}
    for cid, invoices in unpaid_by_customer(db).items():
        r = rows.setdefault(cid, {"customer": invoices[0].customer, "total": Decimal("0"), "max_overdue": -10**6, "count": 0})
        for inv in invoices:
            r["total"] += inv.balance
            r["count"] += 1
            r["max_overdue"] = max(r["max_overdue"], inv.days_overdue(today))
    result = [r for r in rows.values() if r["max_overdue"] >= min_days_overdue]
    return sorted(result, key=lambda r: (-r["max_overdue"], -r["total"]))
