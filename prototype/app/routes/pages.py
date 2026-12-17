import hashlib
import hmac
import re
import secrets
import time as systime
from functools import lru_cache
from datetime import date, datetime, time
from decimal import Decimal
from urllib.parse import quote_plus
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload, selectinload


from starlette.concurrency import run_in_threadpool

from app import bills, business, catalogue, channels, clock, config, limits, login_guard, payments, settings, ui
from app.dashboard import build_today, sending_status
from app.db import get_db
from app.importers.outstanding import ImportError_, import_customers, import_outstanding, normalize_phone
from app.models import (
    PAID_HELD,
    BASES,
    BASIS_BILL,
    BASIS_DUE,
    DISPUTED,
    MSG_SENDING,
    OPENING,
    QUEUED,
    OWING_STATUSES,
    UNPAID_STATUSES,
    Customer,
    ImportBatch,
    InboundMessage,
    Invoice,
    Payment,
    Receipt,
    Message,
    ReminderStep,
    ReminderRule,
)
from app.reminders import engine, followups
from app import storage
from app.reminders.engine import call_list, run_reminders
from app.security import csrf_input, csrf_protect
from app.whatsapp.provider import get_provider

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
templates = Jinja2Templates(directory=Path(__file__).resolve().parent.parent / "templates")
templates.env.filters.update(
    inr=ui.inr, when=ui.when, days_text=ui.days_text, step_text=ui.step_text, overdue_text=ui.overdue_text, tone=ui.tone, status_label=ui.status_label,
    message_label=ui.message_label, when_phrase=ui.when_phrase, channel_label=ui.channel_label,
    initials=ui.initials, avatar_hue=ui.avatar_hue,
)
templates.env.globals["config"] = config
templates.env.globals["csrf_input"] = csrf_input
templates.env.globals["current_business"] = business.current
# Changes whenever a stylesheet or script changes, so browsers fetch the new files instead of stale cached copies.
templates.env.globals["asset_v"] = hashlib.sha256(
    b"".join(f.read_bytes() for f in sorted(STATIC_DIR.glob("*.css")) + sorted(STATIC_DIR.glob("*.js")))).hexdigest()[:10]

router = APIRouter(dependencies=[Depends(csrf_protect)])

SESSION_SECONDS = 12 * 60 * 60  # a login lasts 12 hours, however much the app is used


def _password_mark() -> str:
    """Stored in the session at login: changing ADMIN_PASSWORD (or SESSION_SECRET) logs everyone out."""
    return hmac.new(config.SESSION_SECRET.encode(), b"pw:" + config.ADMIN_PASSWORD.encode(), hashlib.sha256).hexdigest()[:20]


def logged_in_user(request: Request) -> str | None:
    s = request.session
    user, at = s.get("user"), s.get("at")
    if not user or s.get("pw") != _password_mark() or not isinstance(at, (int, float)):
        return None
    if not 0 <= systime.time() - at < SESSION_SECONDS:
        return None
    return user


def require_login(request: Request) -> str:
    user = logged_in_user(request)
    if not user:
        if request.session.get("user"):
            request.session.clear()  # expired, or the password changed
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    return user


def redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def safe_next(url: str | None, default: str) -> str:
    """Only allow redirects back into this app (no '//evil.com' or absolute URLs)."""
    return url if url and url.startswith("/") and not url.startswith("//") else default


def render(request: Request, name: str, ctx: dict | None = None, status_code: int = 200):
    base = {"today": clock.today(), "flash": request.session.pop("flash", None)}
    return templates.TemplateResponse(request, name, base | (ctx or {}), status_code=status_code)


FLASH_MAX = 400  # the session lives in a cookie (4 KB at most): a longer note would end the login


def flash(request: Request, text: str, kind: str = "ok") -> None:
    if len(text) > FLASH_MAX:
        text = text[: FLASH_MAX - 1].rsplit(" ", 1)[0] + "…"
    request.session["flash"] = {"text": text, "kind": kind}  # shown once on the next page


def fail(request: Request, text: str, url: str) -> RedirectResponse:
    """Back to a page with an error note. The note travels in the session, never in the address, so a link
    from someone else can't make the app show their text."""
    flash(request, text, "error")
    return redirect(url)


def _404():
    raise HTTPException(status_code=404, detail="Not found")


# ---------- auth ----------

@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return render(request, "login.html", {"error": None})


@router.post("/login")
def login(request: Request, username: str = Form(...), password: str = Form(...)):
    ip = login_guard.client_ip(request)
    wait = login_guard.wait_seconds(ip, username)
    if wait:  # too many wrong tries: not even checked
        return render(request, "login.html", {"error": f"Too many wrong tries. Wait {login_guard.wait_text(wait)}, then try again."},
                      status_code=429)
    # compared as bytes: any characters work, and the time taken doesn't give the password away
    ok = (secrets.compare_digest(username.encode(), config.ADMIN_USERNAME.encode())
          & secrets.compare_digest(password.encode(), config.ADMIN_PASSWORD.encode()))
    if not ok:
        login_guard.failed(ip, username)
        return render(request, "login.html", {"error": "Wrong username or password"}, status_code=401)
    login_guard.succeeded(ip, username)
    request.session.clear()  # a fresh session (and CSRF token) for the logged-in user
    request.session.update({"user": username, "at": int(systime.time()), "pw": _password_mark()})
    return redirect("/")


@router.post("/logout")
def logout(request: Request):
    request.session.clear()
    return redirect("/login")


# ---------- today ----------

@router.get("/", response_class=HTMLResponse)
def today_page(request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    return render(request, "today.html", {"v": build_today(db, clock.now())})


@router.get("/today/{part}", response_class=HTMLResponse)
def today_part(part: str, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    """The full lists behind Today's short cards: needs, outgoing, detail."""
    if part not in ("needs", "outgoing", "detail"):
        _404()
    return render(request, f"today_{part}.html", {"v": build_today(db, clock.now())})


@router.post("/reminders/run")
def run_now(request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    s = run_reminders(db, get_provider(db))
    if s.outside_window:
        flash(request, "Nothing sent: it's outside your sending hours. Reminders go out automatically tomorrow.", "warn")
    elif s.sent or s.failed:
        text = f"Sent {s.sent} reminder{'s' if s.sent != 1 else ''}."
        if s.failed:
            text += f" {s.failed} failed; see Needs you."
        flash(request, text, "warn" if s.failed else "ok")
    else:
        flash(request, "Nothing new to send right now. Everyone due today has already been reminded.", "ok")
    return redirect("/")


# ---------- customers ----------

@router.get("/customers", response_class=HTMLResponse)
def customers(request: Request, q: str = "", missing: str = "", db: Session = Depends(get_db), user: str = Depends(require_login)):
    stmt = select(Customer).order_by(Customer.name)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Customer.name.ilike(like), Customer.shop_name.ilike(like), Customer.phone.ilike(like), Customer.area.ilike(like)))
    if missing == "phone":
        stmt = stmt.where(Customer.phone.is_(None))
    stmt = stmt.where(Customer.is_lead.is_(False))  # leads have their own page under Promotions
    rows = db.scalars(stmt).all()
    balances = dict(
        db.execute(
            select(Invoice.customer_id, func.sum(Invoice.amount - Invoice.amount_paid))
            .where(Invoice.status.in_(UNPAID_STATUSES))
            .group_by(Invoice.customer_id)
        ).all()
    )
    if missing == "phone":
        rows = [c for c in rows if balances.get(c.id, 0) > 0]
    return render(request, "customers.html", {"customers": rows, "balances": balances, "q": q, "missing": missing})


def _customer_page(request: Request, db: Session, c: Customer, error: str | None = None,
                   values: dict | None = None, status_code: int = 200, page: str = "hub"):
    from app.routes.customer_pages import customer_page

    return customer_page(request, db, c, page, error, values, status_code)


@router.post("/customers/{cid}/channel")
def customer_channel(cid: int, request: Request, channel: str = Form("auto"), db: Session = Depends(get_db),
                     user: str = Depends(require_login)):
    c = db.get(Customer, cid) or _404()
    if channel != "auto" and channel not in config.enabled_channels():
        return fail(request, "That channel is switched off", f"/customers/{cid}/sending")
    c.channel = channel
    db.commit()
    flash(request, f"{c.display_name}: messages go by {channels.label(channel).lower()}"
                   + (" (the first channel that can reach them)." if channel == "auto" else ", or the next channel if that can't reach them."))
    return redirect(f"/customers/{cid}/sending#mode")


@router.post("/customers/{cid}/telegram/disconnect")
def customer_telegram_disconnect(cid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    c = db.get(Customer, cid) or _404()
    old_chat = c.telegram_chat_id
    c.telegram_chat_id = c.telegram_linked_at = None
    c.telegram_link_code = None  # the old invite link stops working; a new one is made
    db.commit()
    from app.channels.telegram import tell_disconnected

    tell_disconnected(old_chat, business.details(db).name)
    flash(request, f"Telegram disconnected for {c.display_name}.")
    return redirect(f"/customers/{cid}/sending#mode")


@router.get("/customers/{cid:int}", response_class=HTMLResponse)
def customer_detail(cid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    return _customer_page(request, db, db.get(Customer, cid) or _404())


@router.post("/customers/{cid}/edit")
def customer_edit(
    cid: int,
    request: Request,
    phone: str = Form(""),
    credit_days: str = Form("15"),
    area: str = Form(""),
    salesman: str = Form(""),
    whatsapp_opt_in: bool = Form(False),
    reminders_paused: bool = Form(False),
    marketing_opt_in: bool = Form(False),
    consent_source: str = Form(""),
    tags: str = Form(""),
    db: Session = Depends(get_db),
    user: str = Depends(require_login),
):
    c = db.get(Customer, cid) or _404()
    days = int(credit_days) if credit_days.strip().isdigit() else -1
    if not 0 <= days <= 365:
        return fail(request, "Credit days must be between 0 and 365", f"/customers/{cid}/details")
    if len(area) > 100 or len(salesman) > 100:
        return fail(request, "Keep the area and salesman under 100 letters", f"/customers/{cid}/details")
    if marketing_opt_in and not c.marketing_opt_in:
        if not consent_source.strip():
            return fail(request, "Say how they agreed to offers (e.g. asked in person on 18 Nov)", f"/customers/{cid}/details")
        c.marketing_consent_at, c.marketing_consent_source = clock.now(), consent_source.strip()[:200]
    elif not marketing_opt_in:
        c.marketing_consent_at = c.marketing_consent_source = None
    c.marketing_opt_in = marketing_opt_in
    from app.leads import normalize_tags

    c.tags = normalize_tags(tags)
    if phone.strip():
        normalized = normalize_phone(phone)
        if not normalized:
            return fail(request, "That doesn't look like a mobile number", f"/customers/{cid}/details")
        c.phone = normalized
    else:
        c.phone = None
    c.credit_days, c.area, c.salesman = days, area.strip() or None, salesman.strip() or None
    c.whatsapp_opt_in, c.reminders_paused = whatsapp_opt_in, reminders_paused
    db.commit()
    flash(request, "Saved.")
    return redirect(f"/customers/{cid}/details")


def _allocations(form) -> dict[int, Decimal | None]:
    """Form fields alloc_<bill id> = amount for that bill."""
    out = {}
    for key, value in form.multi_items():
        if key.startswith("alloc_") and key[6:].isdigit() and isinstance(value, str):
            out[int(key[6:])] = payments.parse_money(value)
    return out


@router.post("/customers/{cid}/payments", response_class=HTMLResponse)
async def record_payment(cid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    c = db.get(Customer, cid) or _404()
    form = await request.form()
    values = {k: v for k, v in form.items() if isinstance(v, str) and k != "csrf_token"}
    try:
        amount = payments.parse_money(form.get("amount"))
        try:
            received_on = date.fromisoformat(str(form.get("received_on") or clock.today()))
        except ValueError:
            raise payments.PaymentError("Choose the date the money was received") from None
        if received_on > clock.today():
            raise payments.PaymentError("The date can't be in the future")
        receipt = payments.record_payment(db, c, amount, received_on, str(form.get("mode") or "cash"),
                                          str(form.get("note") or "").strip()[:200], _allocations(form))
    except payments.PaymentError as e:
        db.rollback()
        return _customer_page(request, db, c, error=str(e), values=values, status_code=400, page="payments")
    split = receipt.allocated
    text = f"₹{ui.inr(receipt.amount)} received."
    if receipt.unallocated > 0:
        text += f" ₹{ui.inr(receipt.unallocated)} kept as credit." if split > 0 else " Kept as credit; put it against bills when you're ready."
    if form.get("send_receipt"):
        from app.routes.customer_pages import _receipt_note

        text += " " + _receipt_note(db, receipt)
    flash(request, text)
    return redirect(f"/customers/{cid}/payments")


@router.post("/customers/{cid}/credit", response_class=HTMLResponse)
async def use_credit(cid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    c = db.get(Customer, cid) or _404()
    form = await request.form()
    try:
        used = payments.apply_credit(db, c, _allocations(form))
    except payments.PaymentError as e:
        db.rollback()
        return _customer_page(request, db, c, error=str(e), status_code=400, page="payments")
    flash(request, f"₹{ui.inr(used)} of credit put against bills.")
    return redirect(f"/customers/{cid}/payments")


@router.post("/receipts/{rid}/undo")
def undo_payment(rid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    r = db.get(Receipt, rid) or _404()
    cid, amount = r.customer_id, r.amount
    try:
        payments.undo_receipt(db, r)
    except payments.PaymentError as e:
        return fail(request, str(e), f"/customers/{cid}/payments")
    flash(request, f"Payment of ₹{ui.inr(amount)} removed.")
    return redirect(f"/customers/{cid}/payments")


@router.post("/customers/{cid}/send-now")
def send_reminder_now(cid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    c = db.get(Customer, cid) or _404()
    try:
        msg = engine.send_now(db, get_provider(db), c)
    except engine.ScheduleError as e:
        flash(request, f"Not sent again: {e}.", "warn")
        return redirect(safe_next(request.query_params.get("next"), f"/customers/{cid}/messages"))
    if msg.is_sent:
        flash(request, f"Reminder sent to {c.display_name} for ₹{ui.inr(msg.amount_due)}.")
    elif msg.status == MSG_SENDING:
        flash(request, f"Reminder to {c.display_name} for ₹{ui.inr(msg.amount_due)} is going out on WhatsApp (demo number) in a few seconds.")
    elif msg.status == QUEUED:
        flash(request, f"Couldn't send just now ({msg.error}). It will be tried again in a few minutes.", "warn")
    else:
        flash(request, f"Not sent: {msg.error}.", "warn")
    return redirect(safe_next(request.query_params.get("next"), f"/customers/{cid}/messages"))


@router.post("/customers/{cid}/remind-later", response_class=HTMLResponse)
def remind_later(
    cid: int,
    request: Request,
    on: str = Form(""),
    at: str = Form("11:00"),
    note: str = Form(""),
    promise: bool = Form(False),
    db: Session = Depends(get_db),
    user: str = Depends(require_login),
):
    c = db.get(Customer, cid) or _404()
    try:
        try:
            when = datetime.combine(date.fromisoformat(on), time.fromisoformat(at or "11:00"))
        except ValueError:
            raise engine.ScheduleError("Choose a date and time") from None
        engine.schedule_one_off(db, c, when, note, promise)
    except engine.ScheduleError as e:
        db.rollback()
        values = {"on": on, "at": at, "note": note, "promise": "true" if promise else ""}
        return _customer_page(request, db, c, error=str(e), values=values, status_code=400, page="messages")
    flash(request, f"Reminder set {ui.when_phrase(when.date(), clock.today(), 'for')} at {when:%H:%M}.")
    return redirect(f"/customers/{cid}/messages")


@router.post("/messages/{mid}/cancel")
def cancel_reminder(mid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    m = db.get(Message, mid) or _404()
    try:
        engine.cancel_message(db, m)
        flash(request, "Reminder cancelled.")
    except engine.ScheduleError as e:
        flash(request, str(e), "warn")
    return redirect(f"/customers/{m.customer_id}/messages")


@router.post("/messages/{mid}/promise-done")
def promise_done(mid: int, db: Session = Depends(get_db), user: str = Depends(require_login)):
    m = db.get(Message, mid) or _404()
    m.is_promise = False  # stop following it up under "Needs you"
    db.commit()
    return redirect("/")


@router.post("/customers/{cid}/pause")
def toggle_customer_pause(cid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    c = db.get(Customer, cid) or _404()
    c.reminders_paused = not c.reminders_paused
    db.commit()
    flash(request, f"Reminders {'paused' if c.reminders_paused else 'resumed'} for {c.display_name}.")
    return redirect(safe_next(request.query_params.get("next"), f"/customers/{cid}/sending"))


@router.get("/invoices/{iid}/pdf")
def bill_pdf_view(iid: int, db: Session = Depends(get_db), user: str = Depends(require_login)):
    inv = db.get(Invoice, iid) or _404()
    pdf = bills.bill_pdf(db, inv)
    return Response(pdf.data, media_type=bills.PDF_MIME, headers={"Content-Disposition": limits.content_disposition(pdf.filename)})


@router.post("/invoices/{iid}/send")
def send_bill(iid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    inv = db.get(Invoice, iid) or _404()
    try:
        msg = engine.send_bill_now(db, get_provider(db), inv)
    except engine.ScheduleError as e:
        flash(request, f"Bill {inv.invoice_no} not sent again: {e}.", "warn")
        return redirect(f"/customers/{inv.customer_id}/bills")
    if msg.is_sent:
        flash(request, f"Bill {inv.invoice_no} sent to {inv.customer.display_name}.")
    elif msg.status == MSG_SENDING:
        flash(request, f"Bill {inv.invoice_no} is going out to {inv.customer.display_name} on WhatsApp (demo number) in a few seconds.")
    elif msg.status == QUEUED:
        flash(request, f"Couldn't send bill {inv.invoice_no} just now ({msg.error}). It will be tried again in a few minutes.", "warn")
    else:
        flash(request, f"Bill {inv.invoice_no} not sent: {msg.error}.", "warn")
    return redirect(f"/customers/{inv.customer_id}/bills")


@router.post("/invoices/{iid}/dispute")
def toggle_dispute(iid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    inv = db.get(Invoice, iid) or _404()
    if inv.status == DISPUTED:
        inv.status = "open"
        inv.refresh_status()
        flash(request, f"Bill {inv.invoice_no} is no longer disputed. Reminders include it again.")
    else:
        inv.status = DISPUTED
        flash(request, f"Bill {inv.invoice_no} marked disputed. It's left out of reminders.")
    db.commit()
    return redirect(f"/customers/{inv.customer_id}/bills")


@router.get("/call-list", response_class=HTMLResponse)
def call_list_page(request: Request, days: int = 15, area: str = "", db: Session = Depends(get_db), user: str = Depends(require_login)):
    rows = call_list(db, today=clock.today(), min_days_overdue=days)
    if area:
        rows = [r for r in rows if (r["customer"].area or "").lower() == area.lower()]
    areas = sorted({a for (a,) in db.execute(select(Customer.area).where(Customer.area.is_not(None)).distinct())})
    return render(request, "call_list.html", {"rows": rows, "days": days, "area": area, "areas": areas})


# ---------- messages ----------

SENT_PAGE_SIZE = 50


def _sent_query(channel: str = "", status: str = ""):
    q = select(Message).options(joinedload(Message.customer)).where(Message.status != QUEUED)
    if channel:
        q = q.where(Message.channel == channel)
    if status:
        q = q.where(Message.status == status)
    return q


@router.get("/messages", response_class=HTMLResponse)
def messages(request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    logs = db.scalars(_sent_query().order_by(Message.id.desc()).limit(5)).all()
    sent_count = db.scalar(select(func.count()).select_from(_sent_query().subquery()))
    reply_q = select(InboundMessage).options(joinedload(InboundMessage.customer))
    replies = db.scalars(reply_q.order_by(InboundMessage.id.desc()).limit(3)).all()
    replies_count = db.scalar(select(func.count()).select_from(InboundMessage))
    return render(request, "messages.html", {"logs": logs, "sent_count": sent_count or 0, "replies": replies,
                                             "replies_count": replies_count or 0, "status": sending_status(db)})


@router.get("/messages/replies", response_class=HTMLResponse)
def messages_replies(request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    replies = db.scalars(select(InboundMessage).options(joinedload(InboundMessage.customer))
                         .order_by(InboundMessage.id.desc()).limit(200)).all()
    return render(request, "messages_replies.html", {"replies": replies})


@router.get("/messages/sent", response_class=HTMLResponse)
def messages_sent(request: Request, channel: str = "", status: str = "", page: str = "1",
                  db: Session = Depends(get_db), user: str = Depends(require_login)):
    page = limits.clamp_page(int(page) if page.isdigit() and len(page) < 7 else 1)
    q = _sent_query(channel, status)
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    logs = db.scalars(q.order_by(Message.id.desc()).offset((page - 1) * SENT_PAGE_SIZE).limit(SENT_PAGE_SIZE)).all()
    channels = [c for (c,) in db.execute(select(Message.channel).where(Message.channel.is_not(None)).distinct()) if c]
    statuses = [st for (st,) in db.execute(select(Message.status).where(Message.status != QUEUED).distinct()) if st]
    return render(request, "messages_sent.html", {
        "logs": logs, "total": total, "page": page, "pages": max(1, -(-total // SENT_PAGE_SIZE)),
        "channel": channel, "status": status, "channels": sorted(channels), "statuses": sorted(statuses)})


@router.get("/reminders")
def reminders_moved():
    return RedirectResponse("/messages", status_code=301)


@router.post("/replies/{mid}/handled")
def reply_handled(mid: int, request: Request, next: str = Form(""), db: Session = Depends(get_db), user: str = Depends(require_login)):
    m = db.get(InboundMessage, mid) or _404()
    m.handled = True
    db.commit()
    return redirect(safe_next(next, "/messages"))


# ---------- settings ----------

SETTINGS_PAGES = ("business", "sending", "channels", "bills", "after", "promotions")


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    return render(request, "settings.html", _settings_ctx(db, user))


@router.get("/settings/{section}", response_class=HTMLResponse)
def settings_section(section: str, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    if section not in SETTINGS_PAGES:
        _404()
    return render(request, f"settings_{section}.html", _settings_ctx(db, user))


@router.post("/settings/business", response_class=HTMLResponse)
def save_business(request: Request, name: str = Form(""), upi_id: str = Form(""), phone: str = Form(""),
                  address: str = Form(""), db: Session = Depends(get_db), user: str = Depends(require_login)):
    try:
        business.save(db, name, upi_id, phone, address)
    except business.BusinessError as e:
        ctx = _settings_ctx(db, user) | {"error": str(e), "values": {"name": name, "upi_id": upi_id, "phone": phone, "address": address}}
        return render(request, "settings_business.html", ctx, status_code=400)
    flash(request, "Saved. Messages and bills use these details from now on.")
    return redirect("/settings/business")


def _settings_ctx(db: Session, user: str) -> dict:
    basis = engine.schedule_basis(db)
    rules = db.scalars(select(ReminderRule).where(ReminderRule.customer_id.is_(None), ReminderRule.basis == basis)
                       .order_by(ReminderRule.offset_days)).all()
    last_import = db.scalar(select(ImportBatch).order_by(ImportBatch.id.desc()).limit(1))
    return {
        "biz": business.details(db),
        "razorpay": config.razorpay_on(), "razorpay_live_key": config.RAZORPAY_KEY_ID.startswith("rzp_live_"),
        "link_receipts": settings.get_bool(db, "receipt_for_link_payments"),
        "status": sending_status(db), "rules": rules, "basis": basis, "last_import": last_import, "user": user,
        "auto_bills": settings.get_bool(db, "send_bills_automatically"),
        "thanks_on": settings.get_bool(db, "send_thank_you"), "reorder_on": settings.get_bool(db, "send_reorder_invites"),
        "fallback_days": settings.get_int(db, "reorder_fallback_days"), "catalogue": followups.current_catalogue(db),
        "promo_cost": settings.get(db, "marketing_message_cost"), "promo_batch": settings.get_int(db, "promo_batch_size"),
        "group_phones": _short_phones(settings.test_group_phones(db)),
        "ch": _channels_view(db),
    }


def _short_phones(numbers: set[str]) -> str:
    return ", ".join(n[2:] if len(n) == 12 and n.startswith("91") else n for n in sorted(numbers))


def _channels_view(db: Session) -> dict:
    enabled = config.enabled_channels()
    view = {"enabled": enabled, "extra": any(c in enabled for c in ("waweb", "telegram")),
            "default": settings.get(db, "default_channel"),
            "choices": [c for c in channels.CHOICES if c == "auto" or c in enabled]}
    if "waweb" in enabled:
        from app.channels import waweb

        view["waweb"] = waweb.status(timeout=3)
        view["waweb_sent_today"] = waweb.sent_today(db)
        view["waweb_settings"] = {k: settings.get(db, k) for k in (
            "waweb_daily_cap", "waweb_min_gap_seconds", "waweb_max_gap_seconds")}
        view["waweb_known_only"] = settings.get_bool(db, "waweb_known_only")
        view["waweb_allow"] = _short_phones(settings.waweb_allow_phones(db))
    if "telegram" in enabled:
        from app.channels.telegram import telegram_channel

        view["telegram_bot"] = telegram_channel().username()
        view["telegram_linked"] = db.scalar(select(func.count(Customer.id)).where(Customer.telegram_chat_id.is_not(None))) or 0
        view["telegram_waiting"] = db.scalars(select(Customer).where(Customer.telegram_chat_id.is_(None), Customer.is_active,
                                                                     Customer.is_lead.is_(False)).order_by(Customer.name).limit(12)).all()
    return view


@router.get("/waweb/status")
def waweb_status(db: Session = Depends(get_db), user: str = Depends(require_login)):
    """For the Settings card: the demo number's state and QR code, refreshed every few seconds."""
    if not config.WAWEB_ENABLED:
        raise HTTPException(status_code=404)
    from app.channels import waweb

    st = waweb.status(timeout=3)
    return {"state": st.get("state"), "me": st.get("me"), "qr": st.get("qr_data_url"),
            "queued": st.get("queued", 0), "sent_today": waweb.sent_today(db),
            "cap": settings.get_int(db, "waweb_daily_cap"), "error": st.get("error")}


@router.post("/settings/channels")
def save_default_channel(request: Request, channel: str = Form("auto"), db: Session = Depends(get_db),
                         user: str = Depends(require_login)):
    if channel != "auto" and channel not in config.enabled_channels():
        flash(request, "That channel is switched off.", "error")
        return redirect("/settings/channels")
    settings.set_value(db, "default_channel", channel)
    flash(request, f"Saved. Customers set to Automatic get messages by {channels.label(channel).lower()}"
                   + (" (the first channel that can reach them)." if channel == "auto" else " first."))
    return redirect("/settings/channels")


@router.post("/settings/waweb")
def save_waweb_safety(request: Request, daily_cap: int = Form(30), min_gap: int = Form(8), max_gap: int = Form(20),
                      known_only: bool = Form(False), allow: str = Form(""),
                      db: Session = Depends(get_db), user: str = Depends(require_login)):
    numbers, bad = [], []
    for part in re.split(r"[,;\n]", allow):
        if part.strip():
            (numbers.append(n) if (n := normalize_phone(part)) else bad.append(part.strip()))
    if bad:
        flash(request, f"Not a mobile number: {', '.join(bad[:5])}. Nothing was changed.", "error")
        return redirect("/settings/channels")
    min_gap = max(3, min(min_gap, 600))
    settings.set_value(db, "waweb_daily_cap", max(1, min(daily_cap, 100)))
    settings.set_value(db, "waweb_min_gap_seconds", min_gap)
    settings.set_value(db, "waweb_max_gap_seconds", max(min_gap, min(max_gap, 900)))
    settings.set_value(db, "waweb_known_only", known_only)
    settings.set_value(db, "waweb_allow_phones", ",".join(dict.fromkeys(numbers)))
    flash(request, "Saved the WhatsApp demo number's safety limits.")
    return redirect("/settings/channels")


@router.post("/settings/waweb/logout")
def waweb_logout(request: Request, user: str = Depends(require_login)):
    from app.channels import waweb

    if waweb.logout():
        flash(request, "Logged out of the WhatsApp demo number. Scan the new QR code to log in again.")
    else:
        flash(request, "Couldn't reach the WhatsApp demo sender.", "error")
    return redirect("/settings/channels")


GUIDE_PATH = config.PROJECT_DIR / "docs" / "owner-guide.md"


@lru_cache(maxsize=1)
def _guide_html() -> Markup:
    import markdown

    text = GUIDE_PATH.read_text(encoding="utf-8")
    text = text.split("\n", 1)[1] if text.startswith("# ") else text  # the page has its own heading
    return Markup(markdown.markdown(text, extensions=["tables"]))


@router.get("/help", response_class=HTMLResponse)
def help_page(request: Request, user: str = Depends(require_login)):
    return render(request, "help.html", {"guide": _guide_html()})


@router.post("/settings/followups")
def save_followups(request: Request, send_thank_you: bool = Form(False), send_reorder_invites: bool = Form(False),
                   reorder_fallback_days: int = Form(7), db: Session = Depends(get_db), user: str = Depends(require_login)):
    if not 1 <= reorder_fallback_days <= 90:
        flash(request, "Choose between 1 and 90 days.", "error")
        return redirect("/settings/after")
    settings.set_value(db, "send_thank_you", send_thank_you)
    settings.set_value(db, "send_reorder_invites", send_reorder_invites)
    settings.set_value(db, "reorder_fallback_days", reorder_fallback_days)
    flash(request, "Saved.")
    return redirect("/settings/after")


@router.post("/settings/catalogue")
async def upload_catalogue(request: Request, file: UploadFile = File(...), db: Session = Depends(get_db),
                           user: str = Depends(require_login)):
    try:
        catalogue.add_catalogue(db, file.filename or "catalogue.pdf", await file.read(storage.MAX_BYTES + 1))
    except storage.StorageError as e:
        db.rollback()
        flash(request, str(e), "error")
        return redirect("/settings/after")
    flash(request, "Catalogue saved. Reorder invites will send it.")
    return redirect("/settings/after")


@router.post("/settings/catalogue/remove")
def remove_catalogue(request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    if (f := catalogue.current_catalogue(db)) is not None:
        try:
            catalogue.delete_catalogue(db, f.id)
        except storage.StorageError:  # used by a promotion: keep the file, just stop using it for invites
            settings.set_value(db, "current_catalogue_file_id", "")
    flash(request, "Catalogue removed. Reorder invites wait until you upload a new one.", "warn")
    return redirect("/settings/after")


@router.get("/catalogue.pdf")
def view_catalogue(db: Session = Depends(get_db), user: str = Depends(require_login)):
    f = followups.current_catalogue(db) or _404()
    return Response(f.data, media_type=f.content_type, headers={"Content-Disposition": limits.content_disposition(f.filename)})


@router.post("/settings/link-receipts")
def toggle_link_receipts(request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    on = not settings.get_bool(db, "receipt_for_link_payments")
    settings.set_value(db, "receipt_for_link_payments", on)
    flash(request, "A receipt now goes out when someone pays by pay link." if on else "No receipt for pay-link payments.")
    return redirect("/settings/business#links")


@router.post("/settings/pause")
def toggle_pause(request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    paused = not settings.get_bool(db, "sending_paused")
    settings.set_value(db, "sending_paused", paused)
    flash(request, "Automatic sending paused. Nothing goes out until you resume." if paused
          else "Automatic sending resumed.", "warn" if paused else "ok")
    return redirect("/settings/sending")


@router.post("/settings/test-group")
def save_test_group(request: Request, mode: str = Form("everyone"), phones: str = Form(""),
                    db: Session = Depends(get_db), user: str = Depends(require_login)):
    numbers, bad = [], []
    for part in re.split(r"[,;\n]", phones):
        if not part.strip():
            continue
        if n := normalize_phone(part):
            numbers.append(n)
        else:
            bad.append(part.strip())
    if bad:
        flash(request, f"Not a mobile number: {', '.join(bad[:5])}. Nothing was changed.", "error")
        return redirect("/settings/sending")
    if mode == "group" and not numbers:
        flash(request, "Add at least one number for the test group.", "error")
        return redirect("/settings/sending")
    settings.set_value(db, "test_group_phones", ",".join(dict.fromkeys(numbers)))
    settings.set_value(db, "test_group_only", mode == "group")
    if mode == "group":
        n = len(set(numbers))
        flash(request, f"Saved. Real messages go only to {n} test number{'s' if n != 1 else ''}.")
    else:
        flash(request, "Saved. Real messages go to everyone.")
    return redirect("/settings/sending")


@router.post("/settings/bills")
def toggle_auto_bills(request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    on = not settings.get_bool(db, "send_bills_automatically")
    settings.set_value(db, "send_bills_automatically", on)
    flash(request, "New bills will be sent automatically." if on else "New bills won't be sent automatically. Use “Send bill” on a customer's page.")
    return redirect("/settings/bills")


@router.post("/settings/sending")
def save_sending(
    request: Request,
    run_hour: int = Form(...),
    window_start: int = Form(...),
    window_end: int = Form(...),
    db: Session = Depends(get_db),
    user: str = Depends(require_login),
):
    if not (0 <= window_start < window_end <= 24):
        flash(request, "The sending hours must start before they end.", "error")
    elif not (window_start <= run_hour < window_end):
        flash(request, f"The daily send time must be within the sending hours ({window_start}:00 to {window_end}:00).", "error")
    else:
        settings.set_value(db, "reminder_run_hour", run_hour)
        settings.set_value(db, "send_window_start", window_start)
        settings.set_value(db, "send_window_end", window_end)
        flash(request, f"Saved. Reminders go out from {run_hour}:00 each day.")
    return redirect("/settings/sending")


RULE_RANGE = (-30, 365)
REPEAT_RANGE = (1, 30)


def _rule_offset(days: int, when: str, basis: str = BASIS_DUE) -> int:
    if basis == BASIS_BILL:
        if not 0 <= days <= RULE_RANGE[1]:
            raise ValueError(f"Choose 0 to {RULE_RANGE[1]} days after the bill date")
        return days
    if when == "on":
        return 0
    if days < 1:
        raise ValueError("Enter how many days")
    offset = -days if when == "before" else days
    if not RULE_RANGE[0] <= offset <= RULE_RANGE[1]:
        raise ValueError(f"Choose up to {-RULE_RANGE[0]} days before or {RULE_RANGE[1]} days after the due date")
    return offset


def _repeat_days(repeat: str) -> int | None:
    repeat = (repeat or "").strip()
    if repeat in ("", "0", "once"):
        return None
    if not repeat.isdigit() or not REPEAT_RANGE[0] <= int(repeat) <= REPEAT_RANGE[1]:
        raise ValueError(f"Repeat every {REPEAT_RANGE[0]} to {REPEAT_RANGE[1]} days, or just once")
    return int(repeat)


def _save_rule(db: Session, rule: ReminderRule, days: int, when: str, template: str, repeat: str = "") -> str | None:
    """Check and set one step; it counts from rule.basis (the list in use when it was added)."""
    rule.basis = rule.basis or engine.schedule_basis(db)
    try:
        offset = _rule_offset(days, when, rule.basis)
        repeat_days = _repeat_days(repeat)
    except ValueError as e:
        return str(e)
    if template not in ui.TONES:
        return "Choose a tone"
    owner = ReminderRule.customer_id == rule.customer_id if rule.customer_id else ReminderRule.customer_id.is_(None)
    clash = db.scalar(select(ReminderRule).where(ReminderRule.offset_days == offset, ReminderRule.basis == rule.basis, owner,
                                                ReminderRule.id != (rule.id or 0)))
    rule.offset_days, rule.repeat_days, rule.template_name = offset, repeat_days, template
    rule.name = ui.step_text(rule)
    if clash:
        return f"There is already a step for {ui.step_text(clash).lower()}"
    return None


def _rules_home(rule: ReminderRule) -> str:
    """Where a step is listed: the schedule in Settings, or the customer's own schedule."""
    return f"/customers/{rule.customer_id}/sending#days" if rule.customer_id else "/rules"


@router.get("/rules", response_class=HTMLResponse)
def rules(request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    basis = engine.schedule_basis(db)
    rows = db.scalars(select(ReminderRule).where(ReminderRule.customer_id.is_(None), ReminderRule.basis == basis)
                      .order_by(ReminderRule.offset_days)).all()
    return render(request, "rules.html", {"rules": rows, "tones": ui.TONES, "grace": engine.GRACE_DAYS, "basis": basis})


@router.post("/rules/basis")
def rules_basis(request: Request, basis: str = Form(...), db: Session = Depends(get_db), user: str = Depends(require_login)):
    if basis not in BASES:
        flash(request, "Choose the bill date or the due date.", "error")
        return redirect("/rules")
    settings.set_value(db, "reminder_basis", basis)
    flash(request, "Reminders now count from the " + ("bill date." if basis == BASIS_BILL else "due date."))
    return redirect("/rules")


@router.post("/rules")
def add_rule(request: Request, days: int = Form(0), when: str = Form("after"), template: str = Form(...),
             repeat: str = Form(""), db: Session = Depends(get_db), user: str = Depends(require_login)):
    rule = ReminderRule(is_active=True, basis=engine.schedule_basis(db))
    if error := _save_rule(db, rule, days, when, template, repeat):
        flash(request, error, "error")
        return redirect("/rules")
    db.add(rule)
    db.commit()
    flash(request, f"Added: {rule.name}.")
    return redirect("/rules")


@router.post("/rules/{rid}")
def edit_rule(rid: int, request: Request, days: int = Form(0), when: str = Form("after"), template: str = Form(...),
              repeat: str = Form(""), db: Session = Depends(get_db), user: str = Depends(require_login)):
    rule = db.get(ReminderRule, rid) or _404()
    if error := _save_rule(db, rule, days, when, template, repeat):
        db.rollback()
        flash(request, error, "error")
        return redirect(_rules_home(rule))
    db.commit()
    flash(request, f"Saved: {rule.name}.")
    return redirect(_rules_home(rule))


@router.post("/rules/{rid}/toggle")
def toggle_rule(rid: int, db: Session = Depends(get_db), user: str = Depends(require_login)):
    r = db.get(ReminderRule, rid) or _404()
    r.is_active = not r.is_active
    db.commit()
    return redirect(_rules_home(r))


@router.post("/rules/{rid}/delete")
def delete_rule(rid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    r = db.get(ReminderRule, rid) or _404()
    name, home = r.name, _rules_home(r)
    db.execute(ReminderStep.__table__.delete().where(ReminderStep.rule_id == rid))
    db.execute(Message.__table__.update().where(Message.rule_id == rid).values(rule_id=None))
    db.delete(r)
    db.commit()
    flash(request, f"Removed: {name}.")
    return redirect(home)


# ---------- import ----------

def _import_ctx(db: Session) -> dict:
    return {
        "batches": db.scalars(select(ImportBatch).order_by(ImportBatch.id.desc()).limit(10)).all(),
        "no_phone": db.scalar(select(func.count(Customer.id)).where(Customer.phone.is_(None), Customer.is_active)),
    }


@router.get("/import", response_class=HTMLResponse)
def import_page(request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    return render(request, "import.html", _import_ctx(db) | {"result": None, "error": None, "kind": None, "pdfs": None})


ALLOWED_EXTENSIONS = (".csv", ".xlsx", ".xlsm", ".xls")


async def _run_import(request: Request, db: Session, file: UploadFile, fn, kind: str, **kwargs):
    error, result = None, None
    if not (file.filename or "").lower().endswith(ALLOWED_EXTENSIONS):
        error = "Please upload an Excel (.xls / .xlsx) or CSV file"
    else:
        try:
            data = await limits.read_upload(file, limits.SHEET_BYTES)
            # read and saved in a worker thread: the app keeps answering other pages meanwhile
            result = await run_in_threadpool(fn, db, file.filename, data, **kwargs)
        except (ImportError_, limits.TooLarge) as e:
            db.rollback()
            error = str(e)
    return render(request, "import.html", _import_ctx(db) | {"result": result, "error": error, "kind": kind, "pdfs": None})


@router.post("/import", response_class=HTMLResponse)
async def import_upload(
    request: Request,
    file: UploadFile = File(...),
    full_report: bool = Form(False),
    db: Session = Depends(get_db),
    user: str = Depends(require_login),
):
    return await _run_import(request, db, file, import_outstanding, "outstanding", full_outstanding_report=full_report)


@router.post("/import/customers", response_class=HTMLResponse)
async def import_customers_upload(
    request: Request, file: UploadFile = File(...), db: Session = Depends(get_db), user: str = Depends(require_login)
):
    return await _run_import(request, db, file, import_customers, "customers")


# ---------- one upload: check bills before they are marked paid, or undo it ----------

def _batch(db: Session, bid: int) -> ImportBatch:
    return db.get(ImportBatch, bid) or _404()


@router.get("/import/{bid:int}", response_class=HTMLResponse)
def import_batch_page(bid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    from app.importers import outstanding as imp

    batch = _batch(db, bid)
    held = batch.paid_state == PAID_HELD
    bills = imp.missing_bills(db, batch) if held else imp.marked_paid_bills(db, batch)
    latest = imp.latest_bills_batch(db)
    return render(request, "import_batch.html", {
        "b": batch, "bills": bills, "total": sum((i.balance if held else i.amount for i in bills), Decimal(0)),
        "held": held, "is_latest": latest is not None and latest.id == batch.id,
        "errors": (batch.errors or "").splitlines(), "auto_max": imp.AUTO_MAX_BILLS,
    })


@router.post("/import/{bid:int}/mark-paid")
def import_batch_mark_paid(bid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    from app.importers import outstanding as imp

    batch = _batch(db, bid)
    try:
        n = imp.confirm_missing_paid(db, batch)
    except imp.BatchError as e:
        db.rollback()
        flash(request, str(e), "error")
    else:
        flash(request, f"Marked {n} bill{'s' if n != 1 else ''} paid. If that was a mistake, undo it below.")
    return redirect(f"/import/{bid}")


@router.post("/import/{bid:int}/undo-paid")
def import_batch_undo_paid(bid: int, request: Request, db: Session = Depends(get_db), user: str = Depends(require_login)):
    from app.importers import outstanding as imp

    batch = _batch(db, bid)
    try:
        u = imp.undo_missing_paid(db, batch)
    except imp.BatchError as e:
        db.rollback()
        flash(request, str(e), "error")
    else:
        text = f"Undone: {u.bills} bill{'s are' if u.bills != 1 else ' is'} unpaid again."
        if u.thanks_cancelled:
            text += f" {u.thanks_cancelled} thank-you or reorder message{'s' if u.thanks_cancelled != 1 else ''} won't go out."
        if u.thanks_already_sent:
            text += (f" {u.thanks_already_sent} had already gone out; you may want to tell "
                     f"{'those customers' if u.thanks_already_sent != 1 else 'that customer'}.")
        flash(request, text, "warn" if u.thanks_already_sent else "ok")
    return redirect(f"/import/{bid}")


MAX_PDF_FILES = 200


@router.post("/import/bill-pdfs", response_class=HTMLResponse)
async def import_bill_pdfs(request: Request, files: list[UploadFile] = File(...), db: Session = Depends(get_db),
                           user: str = Depends(require_login)):
    # each read up to just over the size a stored file may have, so a too-big one is reported, not read whole
    uploads = [(f.filename or "file", await f.read(storage.MAX_BYTES + 1)) for f in files[:MAX_PDF_FILES] if f.filename]
    result = await run_in_threadpool(bills.attach_busy_pdfs, db, uploads)
    return render(request, "import.html", _import_ctx(db) | {"result": None, "error": None, "kind": None, "pdfs": result})
