"""A customer's page as a hub of short summaries, each opening its own full page, and one page per message.

/customers/{id}            profile, balance and summary cards
/customers/{id}/messages   upcoming (changeable) and sent messages, "remind on a date"
/customers/{id}/bills      bills: PDF, send, dispute
/customers/{id}/payments   record a payment, use credit, history
/customers/{id}/sending    mode of sending, time of day, reminder days (Settings is the default)
/customers/{id}/telegram   the Telegram invite (made only here, when asked for)
/customers/{id}/details    contact and consent
/customers/new             add a customer by hand
/customers/{id}/bills/new  add a bill by hand
/messages/{id}             one message in full; changeable while it waits
"""

from datetime import date, datetime, time, timedelta
from urllib.parse import quote_plus
from decimal import Decimal

import segno
from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app import business, channels, clock, config, entry, limits, paylinks, payments, settings, storage, ui
from app.db import get_db
from app.models import (
    OPENING,
    OWING_STATUSES,
    QUEUED,
    UNPAID_STATUSES,
    Customer,
    InboundMessage,
    Invoice,
    Message,
    Payment,
    PayLink,
    Receipt,
    ReminderRule,
    ReminderStep,
)
from app.reminders import engine
from app.routes.pages import _404, _save_rule, fail, flash, redirect, render, require_login
from app.security import csrf_protect
from app.whatsapp.provider import get_provider

router = APIRouter(dependencies=[Depends(csrf_protect)])

PAGES = ("hub", "messages", "bills", "payments", "sending", "details")
TEMPLATES = {"hub": "customer_detail.html", "messages": "customer_messages.html", "bills": "customer_bills.html",
             "payments": "customer_payments.html", "sending": "customer_sending.html", "details": "customer_details.html",
             "bill_new": "customer_bill_new.html"}


# ---------- what every customer page needs ----------

def _money(db: Session, c: Customer, today: date) -> dict:
    invoices = db.scalars(select(Invoice).where(Invoice.customer_id == c.id).order_by(Invoice.due_date.desc())).all()
    owing = sorted((i for i in invoices if i.status in OWING_STATUSES and i.balance > 0), key=lambda i: (i.due_date, i.id))
    unpaid = [i for i in owing if i.status in UNPAID_STATUSES]
    return {"invoices": invoices, "owing": owing, "unpaid": unpaid,
            "due": sum((i.balance for i in unpaid), Decimal(0)),
            "overdue": sum((i.balance for i in unpaid if i.days_overdue(today) > 0), Decimal(0)),
            "credit": payments.customer_credit(db, c.id)}


def reach(db: Session, c: Customer) -> dict:
    """How this customer can be messaged (no Telegram invite is made here: see the Telegram page)."""
    enabled = config.enabled_channels()
    out = {"enabled": enabled, "extra": any(ch in enabled for ch in ("waweb", "telegram")),
           "choices": [ch for ch in channels.CHOICES if ch == "auto" or ch in enabled],
           "can_message": bool((c.phone or c.telegram_chat_id) and c.whatsapp_opt_in),
           "default_channel": settings.get(db, "default_channel")}
    if "waweb" in enabled:
        from app.channels import waweb

        out["waweb_own"] = waweb.is_own_number(db, c)
        out["waweb_allowed"] = bool(c.phone and c.phone in settings.waweb_allow_phones(db))
        out["waweb_known_only"] = settings.get_bool(db, "waweb_known_only")
        out["waweb_ready"] = waweb.is_known(db, c)
    return out


def _sending(db: Session, c: Customer) -> dict:
    basis = engine.schedule_basis(db)
    own_all = db.scalars(select(ReminderRule).where(ReminderRule.customer_id == c.id).order_by(ReminderRule.offset_days)).all()
    own_rules = [r for r in own_all if r.basis == basis]
    global_rules = db.scalars(select(ReminderRule).where(ReminderRule.customer_id.is_(None), ReminderRule.basis == basis)
                              .order_by(ReminderRule.offset_days)).all()
    return {"own_rules": own_rules, "global_rules": global_rules, "own_schedule": bool(own_rules), "basis": basis,
            "own_other": len(own_all) > len(own_rules),
            "global_hour": settings.get_int(db, "reminder_run_hour"), "hour": engine.send_hour(db, c),
            "window": (settings.get_int(db, "send_window_start"), settings.get_int(db, "send_window_end"))}


def _messages(db: Session, c: Customer, now: datetime, limit: int | None = 20) -> dict:
    upcoming = db.scalars(select(Message).where(Message.customer_id == c.id, Message.status == QUEUED)
                          .order_by(Message.scheduled_for)).all()
    q = select(Message).where(Message.customer_id == c.id, Message.status != QUEUED).order_by(Message.id.desc())
    sent = db.scalars(q.limit(limit) if limit else q).all()
    nxt = engine.next_reminder(db, c, now)
    return {"upcoming": upcoming, "sent": sent, "next": nxt if nxt and nxt.existing is None else None,
            "previews": {m.id: engine.preview(db, m, now) for m in upcoming}}


def customer_page(request: Request, db: Session, c: Customer, page: str = "hub", error: str | None = None,
                  values: dict | None = None, status_code: int = 200):
    now = clock.now()
    today = now.date()
    ctx = {"c": c, "page": page, "reach": reach(db, c), "error": error,
           "values": values or {}} | _money(db, c, today)
    if page in ("hub", "messages"):
        ctx |= _messages(db, c, now, None if page == "messages" else 3)
        ctx["replies"] = db.scalars(select(InboundMessage).where(InboundMessage.customer_id == c.id)
                                    .order_by(InboundMessage.id.desc()).limit(20)).all()
    if page == "bills":
        ctx["removable"] = {i.id for i in ctx["invoices"] if entry.can_remove(db, i)}
    if page in ("bills", "payments"):
        ctx["modes"] = list(payments.MODES.items())
    if page == "payments":
        if config.razorpay_on():
            try:
                # anything paid through a link shows up as soon as the page opens (Razorpay asked at most once a minute)
                paylinks.check_open(db, c.id, skip_recent=60)
            except Exception:
                db.rollback()
        ctx["links"] = db.scalars(select(PayLink).where(PayLink.customer_id == c.id).order_by(PayLink.id.desc()).limit(10)).all()
        ctx["razorpay"] = config.razorpay_on()
    if page in ("hub", "payments"):
        ctx["receipts"] = db.scalars(
            select(Receipt).options(selectinload(Receipt.payments).joinedload(Payment.invoice))
            .where(Receipt.customer_id == c.id, Receipt.source != OPENING)
            .order_by(Receipt.received_on.desc(), Receipt.id.desc()).limit(50)).all()
        ctx["modes"] = list(payments.MODES.items())
    if page in ("hub", "sending"):
        ctx |= _sending(db, c)
        ctx["tones"] = ui.TONES
    return render(request, TEMPLATES[page], ctx, status_code=status_code)


def _customer(db: Session, cid: int) -> Customer:
    return db.get(Customer, cid) or _404()


# ---------- their own sending settings ----------

@router.post("/customers/{cid}/send-hour")
def customer_send_hour(cid: int, request: Request, hour: str = Form(""), db: Session = Depends(get_db),
                       user: str = Depends(require_login)):
    c = _customer(db, cid)
    if hour in ("", "default"):
        c.send_hour = None
    elif hour.isdigit() and 0 <= int(hour) <= 23:
        c.send_hour = int(hour)
    else:
        return fail(request, "Choose an hour", f"/customers/{cid}/sending")
    db.commit()
    start, end = settings.get_int(db, "send_window_start"), settings.get_int(db, "send_window_end")
    h = engine.send_hour(db, c)
    text = f"{c.display_name}: automatic reminders go out from {h:02d}:00" + (" (the time in Settings)." if c.send_hour is None else ".")
    if not start <= h < end:
        flash(request, text + f" That's outside your sending hours ({start}:00–{end}:00), so they'll wait until {start}:00 the next day.", "warn")
    else:
        flash(request, text)
    return redirect(f"/customers/{cid}/sending#hour")


@router.post("/customers/{cid}/schedule")
def customer_schedule(cid: int, request: Request, mode: str = Form("default"), db: Session = Depends(get_db),
                      user: str = Depends(require_login)):
    """Own schedule: start from a copy of the one in Settings. Default: drop their own steps."""
    c = _customer(db, cid)
    basis = engine.schedule_basis(db)
    own = db.scalars(select(ReminderRule).where(ReminderRule.customer_id == c.id, ReminderRule.basis == basis)).all()
    if mode == "own" and not own:
        for r in db.scalars(select(ReminderRule).where(ReminderRule.customer_id.is_(None), ReminderRule.basis == basis)):
            db.add(ReminderRule(customer_id=c.id, name=r.name, basis=r.basis, offset_days=r.offset_days, repeat_days=r.repeat_days,
                                template_name=r.template_name, notify_salesman=r.notify_salesman,
                                escalate_to_owner=r.escalate_to_owner, is_active=r.is_active))
        db.commit()
        flash(request, f"{c.display_name} now has their own reminder days, starting from a copy of the schedule in Settings.")
    elif mode == "default" and own:
        ids = [r.id for r in own]
        db.execute(ReminderStep.__table__.delete().where(ReminderStep.rule_id.in_(ids)))
        db.execute(Message.__table__.update().where(Message.rule_id.in_(ids)).values(rule_id=None))
        for r in own:
            db.delete(r)
        db.commit()
        flash(request, f"{c.display_name} follows the reminder schedule in Settings again.")
    return redirect(f"/customers/{cid}/sending#days")


@router.post("/customers/{cid}/rules")
def customer_add_rule(cid: int, request: Request, days: int = Form(0), when: str = Form("after"), template: str = Form(...),
                      repeat: str = Form(""), db: Session = Depends(get_db), user: str = Depends(require_login)):
    c = _customer(db, cid)
    rule = ReminderRule(customer_id=c.id, is_active=True, basis=engine.schedule_basis(db))
    if error := _save_rule(db, rule, days, when, template, repeat):
        flash(request, error, "error")
        return redirect(f"/customers/{cid}/sending#days")
    db.add(rule)
    db.commit()
    flash(request, f"Added for {c.display_name}: {rule.name}.")
    return redirect(f"/customers/{cid}/sending#days")


# ---------- Telegram, on demand ----------

@router.get("/customers/{cid}/telegram", response_class=HTMLResponse)
def customer_telegram(cid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    c = _customer(db, cid)
    ctx = {"c": c, "enabled": "telegram" in config.enabled_channels(), "link": None, "qr": None}
    if ctx["enabled"] and not c.telegram_chat_id:
        from app.channels.telegram import invite_link

        link = invite_link(db, c)
        ctx["link"], ctx["code"], ctx["needs_code"] = link, c.telegram_link_code, not c.telegram_link_code
        # whole-pixel squares on white, lowest error level: big sharp squares that scan off a laptop screen
        ctx["qr"] = segno.make(link, error="l", micro=False).png_data_uri(scale=8, border=4, dark="black", light="white") if link else None
        if link:
            ctx["share_text"] = (f"Namaste {c.display_name}! Tap this link and press Start to get your bills and payment "
                                 f"reminders from {business.details(db).name} on Telegram: {link}")
    return render(request, "customer_telegram.html", ctx)


@router.post("/customers/{cid}/telegram/new-code")
def customer_telegram_new_code(cid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    c = _customer(db, cid)
    if c.telegram_chat_id:
        flash(request, "They're already connected. Disconnect them first (How and when we send) to make a new invite.", "warn")
        return redirect(f"/customers/{cid}/telegram")
    had = bool(c.telegram_link_code)
    c.telegram_link_code = None  # links already shared stop working
    from app.channels.telegram import ensure_link_code

    ensure_link_code(db, c)
    flash(request, "New invite made. The old link and code no longer work." if had else "Invite made.")
    return redirect(f"/customers/{cid}/telegram")


# ---------- one message ----------

def _message_ctx(db: Session, m: Message) -> dict:
    now = clock.now()
    c = m.customer
    sched = m.scheduled_for or now
    sent_text = m.message_preview or ""
    links = [link for link in db.scalars(select(PayLink).where(PayLink.customer_id == c.id)) if link.url in sent_text]
    return {"m": m, "c": c, "text": engine.preview(db, m, now), "reach": reach(db, c), "links": links,
            "editable": m.status == QUEUED, "data_editable": m.status == QUEUED and m.kind in engine.REMINDER_KINDS,
            "values": {"on": sched.date().isoformat(), "at": sched.strftime("%H:%M"), "channel": m.channel_choice or "auto",
                       "amount": ui.inr(m.amount_override) if m.amount_override else "",
                       "date": m.date_override.isoformat() if m.date_override else ""}}


@router.get("/messages/{mid:int}", response_class=HTMLResponse)
def message_page(mid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    m = db.get(Message, mid) or _404()
    return render(request, "message.html", _message_ctx(db, m))


@router.post("/messages/{mid:int}/edit", response_class=HTMLResponse)
def message_edit(mid: int, request: Request, on: str = Form(""), at: str = Form(""), channel: str = Form("auto"),
                 amount: str = Form(""), quote_date: str = Form("", alias="date"),
                 db: Session = Depends(get_db), user: str = Depends(require_login)):
    m = db.get(Message, mid) or _404()
    values = {"on": on, "at": at, "channel": channel, "amount": amount, "date": quote_date}
    try:
        try:
            when = datetime.combine(date.fromisoformat(on), time.fromisoformat(at))
        except ValueError:
            raise engine.ScheduleError("Choose a date and time") from None
        if channel != "auto" and channel not in config.enabled_channels():
            raise engine.ScheduleError("That channel is switched off")
        try:
            money = payments.parse_money(amount) if amount.strip() else None
        except payments.PaymentError as e:
            raise engine.ScheduleError(str(e)) from None
        try:
            qd = date.fromisoformat(quote_date) if quote_date else None
        except ValueError:
            raise engine.ScheduleError("Choose the date for the message, or leave it empty") from None
        engine.edit_message(db, m, when, channel, money, qd, clock.now())
    except engine.ScheduleError as e:
        db.rollback()
        ctx = _message_ctx(db, m) | {"error": str(e)}
        ctx["values"] = values
        return render(request, "message.html", ctx, status_code=400)
    flash(request, f"Saved. It goes out {ui.when_phrase(when.date(), clock.today())} at {when:%H:%M}.")
    return redirect(f"/messages/{mid}")


@router.post("/messages/{mid:int}/send-now")
def message_send_now(mid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    m = db.get(Message, mid) or _404()
    if m.status != QUEUED:
        flash(request, "That message has already been handled.", "warn")
        return redirect(f"/messages/{mid}")
    m.scheduled_for = clock.now()
    outcome = engine.send_one(db, get_provider(db), m, clock.now())
    texts = {"sent": "Sent.", "retrying": f"Couldn't send just now ({m.error}). It will be tried again in a few minutes.",
             "failed": f"Not sent: {m.error}.", "skipped": f"Not sent: {m.error}.", "cancelled": f"Not sent: {m.error}."}
    if m.status == "sending":
        flash(request, "Going out on WhatsApp (demo number) in a few seconds.")
    else:
        flash(request, texts.get(outcome, "Done."), "ok" if outcome == "sent" else "warn")
    return redirect(f"/messages/{mid}")


@router.post("/customers/{cid}/plan-next")
def customer_plan_next(cid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    """'Change' on the next automatic reminder: put it in the outbox so it can be changed before it goes."""
    c = _customer(db, cid)
    try:
        m = engine.plan_editable(db, c, clock.now())
    except engine.ScheduleError as e:
        flash(request, str(e), "warn")
        return redirect(f"/customers/{cid}/messages")
    return redirect(f"/messages/{m.id}#edit")


# last: /customers/{id}/<section> must not catch the routes above
# ---------- customers and bills typed in by hand ----------

@router.get("/customers/new", response_class=HTMLResponse)
def customer_new_page(request: Request, user: str = Depends(require_login)):
    return render(request, "customer_new.html", {"values": {"credit_days": "15"}})


@router.post("/customers/new", response_class=HTMLResponse)
def customer_new(request: Request, name: str = Form(""), shop_name: str = Form(""), phone: str = Form(""),
                 area: str = Form(""), salesman: str = Form(""), credit_days: str = Form("15"),
                 db: Session = Depends(get_db), user: str = Depends(require_login)):
    values = {"name": name, "shop_name": shop_name, "phone": phone, "area": area, "salesman": salesman, "credit_days": credit_days}
    try:
        days = int(credit_days or 15)
    except ValueError:
        days = -1
    try:
        c = entry.new_customer(db, name, shop_name, phone, area, salesman, days)
    except entry.EntryError as e:
        return render(request, "customer_new.html", {"values": values, "error": str(e)}, status_code=400)
    flash(request, f"Added {c.display_name}. Add their first bill below, or upload a Busy report.")
    return redirect(f"/customers/{c.id}/bills/new")


@router.get("/customers/{cid:int}/bills/new", response_class=HTMLResponse)
def bill_new_page(cid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    c = _customer(db, cid)
    today = clock.today()
    return customer_page(request, db, c, "bill_new", values={
        "invoice_date": today.isoformat(), "due_date": (today + timedelta(days=c.credit_days or 0)).isoformat()})


def _date(text: str) -> date | None:
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


@router.post("/customers/{cid:int}/bills/new", response_class=HTMLResponse)
async def bill_new(cid: int, request: Request, invoice_no: str = Form(""), invoice_date: str = Form(""),
                   due_date: str = Form(""), amount: str = Form(""), send_now: bool = Form(False),
                   pdf: UploadFile | None = File(None), db: Session = Depends(get_db), user: str = Depends(require_login)):
    c = _customer(db, cid)
    values = {"invoice_no": invoice_no, "invoice_date": invoice_date, "due_date": due_date, "amount": amount,
              "send_now": send_now}
    on, due = _date(invoice_date), _date(due_date)
    try:
        if on is None or due is None:
            raise entry.EntryError("Enter the bill date and the due date.")
        low, high = limits.date_window(clock.today())
        if not (low <= on <= high and low <= due <= high):
            raise entry.EntryError(f"Bill and due dates must be within {limits.BILL_DATE_YEARS} years of today.")
        upload = None
        if pdf is not None and pdf.filename:
            upload = (pdf.filename, await pdf.read(storage.MAX_BYTES + 1))
        try:
            money = payments.parse_money(amount)
        except payments.PaymentError as e:
            raise entry.EntryError(str(e)) from None
        inv = entry.add_bill(db, c, invoice_no, on, due, money, upload)
    except entry.EntryError as e:
        return customer_page(request, db, c, "bill_new", error=str(e), values=values, status_code=400)
    if send_now:
        msg = engine.send_bill_now(db, get_provider(db), inv)
        sent = msg.is_sent or msg.status == "sending"
        flash(request, f"Bill {inv.invoice_no} added and {'sent' if sent else 'saved, but not sent: ' + (msg.error or 'try again')}.",
              "ok" if sent else "warn")
    else:
        flash(request, f"Bill {inv.invoice_no} added. Reminders now include it.")
    return redirect(f"/customers/{cid}/bills")


@router.post("/invoices/{iid:int}/paid")
def bill_paid(iid: int, request: Request, how: str = Form("full"), amount: str = Form(""), mode: str = Form("cash"),
              received_on: str = Form(""), send_receipt: bool = Form(False),
              db: Session = Depends(get_db), user: str = Depends(require_login)):
    """Quick 'Paid in full' / 'Part paid' on one bill: an ordinary payment against just that bill."""
    inv = db.get(Invoice, iid) or _404()
    c, back = inv.customer, f"/customers/{inv.customer_id}/bills"
    try:
        if inv.status not in UNPAID_STATUSES or inv.balance <= 0:
            raise payments.PaymentError(f"Bill {inv.invoice_no} has nothing left to pay")
        money = inv.balance if how == "full" else payments.parse_money(amount)
        if money is None or money <= 0:
            raise payments.PaymentError("Enter the amount received")
        if money > inv.balance:
            raise payments.PaymentError(f"Bill {inv.invoice_no} only has ₹{ui.inr(inv.balance)} left. "
                                        "For more, use Record payment on the Payments page.")
        on = _date(received_on) or clock.today()
        if on > clock.today():
            raise payments.PaymentError("The date can't be in the future")
        receipt = payments.record_payment(db, c, money, on, mode, None, {inv.id: money})  # the bill shows in its split
    except payments.PaymentError as e:
        db.rollback()
        return fail(request, str(e), back)
    text = f"₹{ui.inr(receipt.amount)} received for bill {inv.invoice_no}."
    if send_receipt:
        text += " " + _receipt_note(db, receipt)
    flash(request, text)
    return redirect(back)


def _receipt_note(db: Session, receipt: Receipt) -> str:
    msg = engine.send_receipt_now(db, get_provider(db), receipt)
    if msg.is_sent or msg.status == "sending":
        return "Receipt sent to the customer."
    return f"The receipt wasn't sent ({msg.error or 'try again later'})."


@router.post("/customers/{cid:int}/payments/check")
def payments_check(cid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    c = _customer(db, cid)
    try:
        got = paylinks.check_open(db, c.id)
    except Exception as e:  # noqa: BLE001 (shown to the owner)
        db.rollback()
        flash(request, f"Couldn't check just now: {e}", "warn")
    else:
        flash(request, f"₹{ui.inr(got)} came in through pay links." if got else "Nothing new paid through pay links yet.")
    return redirect(f"/customers/{cid}/payments")


@router.post("/invoices/{iid:int}/remove")
def bill_remove(iid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    inv = db.get(Invoice, iid) or _404()
    cid, no = inv.customer_id, inv.invoice_no
    try:
        entry.remove_bill(db, inv)
    except entry.EntryError as e:
        flash(request, str(e), "error")
    else:
        flash(request, f"Bill {no} removed.")
    return redirect(f"/customers/{cid}/bills")


@router.get("/customers/{cid:int}/{page}", response_class=HTMLResponse)
def customer_section(cid: int, page: str, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    if page not in PAGES or page == "hub":
        _404()
    return customer_page(request, db, _customer(db, cid), page)
