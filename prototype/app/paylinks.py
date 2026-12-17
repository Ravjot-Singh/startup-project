"""Pay links: the "Pay via UPI" part of a message, as a link that opens on any phone.

WhatsApp and Telegram don't make upi:// links tappable, so every message gets an https link instead:

- With Razorpay test keys (RAZORPAY_KEY_ID = rzp_test_...): a Razorpay Payment Link (rzp.io). Razorpay is an
  RBI-authorised payment gateway; the customer pays on its page and the app records the payment by itself:
  it asks Razorpay about open links every tick (once a minute on this computer), when the customer comes
  back from Razorpay, when the customer's Payments page is opened, and on Razorpay's webhook (hosted app).
  TEST MODE ONLY for now: no real money moves, and live keys are refused (config.razorpay_on).
- Without keys: the app's own page /pay/<token> with the amount, a UPI QR code and an "Open UPI app" button to
  the business's UPI ID. Payments there go straight to the business's bank, so they are recorded by hand.

Razorpay's test mode allows only a few dozen links per account, so an open link for the same customer and the
same amount is reused rather than making a new one.
"""

import hashlib
import hmac
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

import httpx
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app import business, clock, config, payments
from app.models import (
    LINK_CANCELLED,
    LINK_CREATED,
    LINK_EXPIRED,
    LINK_OPEN_STATES,
    LINK_PAID,
    PAYLINK_RAZORPAY,
    PAYLINK_UPI,
    Customer,
    Message,
    PayLink,
    Receipt,
)

log = logging.getLogger(__name__)

API = "https://api.razorpay.com/v1"
TIMEOUT = 10
LINK_DAYS = 30          # a Razorpay link stays payable this long
CHECK_DAYS = 31         # open links younger than this are checked every tick
PAGE_DAYS = 30          # the app's own pay page closes after this long
RECHECK_SECONDS = 30    # a page a customer opens asks Razorpay at most this often per link
MIN_AMOUNT = Decimal(1)  # Razorpay's minimum is Rs. 1
RECEIPT_NOTE = "Paid by pay link"


__all__ = ["PAYLINK_RAZORPAY", "PAYLINK_UPI", "RazorpayError", "link_for", "text_for", "check", "check_open", "page_url",
           "by_external_id", "valid_webhook", "handle_webhook"]


class RazorpayError(Exception):
    def __init__(self, message: str, unreachable: bool = False):
        super().__init__(message)
        self.unreachable = unreachable  # Razorpay itself is down or busy (not a problem with one link)


def _auth() -> tuple[str, str]:
    return config.RAZORPAY_KEY_ID, config.RAZORPAY_KEY_SECRET


def _paise(amount: Decimal) -> int:
    return int((amount * 100).quantize(Decimal(1)))


def _rupees(paise: int | None) -> Decimal:
    return (Decimal(paise or 0) / 100).quantize(Decimal("0.01"))


def _request(method: str, path: str, json: dict | None = None) -> dict:
    try:
        r = httpx.request(method, API + path, json=json, auth=_auth(), timeout=TIMEOUT)
    except httpx.HTTPError as e:
        raise RazorpayError(f"Razorpay couldn't be reached ({e.__class__.__name__})", unreachable=True) from e
    if r.status_code >= 400:
        try:
            why = r.json().get("error", {}).get("description") or r.text[:200]
        except ValueError:
            why = r.text[:200]
        raise RazorpayError(f"Razorpay said: {why}", unreachable=r.status_code >= 500 or r.status_code == 429)
    try:
        return r.json()
    except ValueError:
        raise RazorpayError("Razorpay sent an answer that isn't JSON", unreachable=True) from None


# ---------- making links ----------

def page_url(link: PayLink) -> str:
    return f"{config.APP_URL}/pay/{link.token}"


def _new_token(db: Session) -> str:
    while True:
        token = secrets.token_urlsafe(12)  # 16 characters: also fits Razorpay's 40-character reference_id
        if not db.scalar(select(PayLink.id).where(PayLink.token == token)):
            return token


def _reusable(db: Session, customer: Customer, amount: Decimal, provider: str) -> PayLink | None:
    now = clock.now()
    for link in db.scalars(select(PayLink).where(
            PayLink.customer_id == customer.id, PayLink.provider == provider, PayLink.status == LINK_CREATED,
            PayLink.amount == amount).order_by(PayLink.id.desc())):
        if provider == PAYLINK_UPI or link.created_at > now - timedelta(days=LINK_DAYS - 2):
            return link
    return None


def link_for(db: Session, customer: Customer, amount: Decimal, note: str, message: Message | None = None) -> PayLink | None:
    """The pay link to put in a message asking for `amount` (None if nothing can be paid by link).
    Never raises: if Razorpay can't be reached, the app's own UPI page is used."""
    amount = Decimal(amount).quantize(Decimal("0.01"))
    if amount < MIN_AMOUNT:
        return None
    if config.razorpay_on():
        link = _reusable(db, customer, amount, PAYLINK_RAZORPAY)
        if link is not None:
            return link
        try:
            return _create_razorpay(db, customer, amount, note, message)
        except RazorpayError as e:
            log.warning("Pay link: %s; using the app's own UPI page", e)
    if not business.details(db).upi_id:
        return None
    link = _reusable(db, customer, amount, PAYLINK_UPI)
    if link is None:
        link = PayLink(customer_id=customer.id, message_id=message.id if message else None, provider=PAYLINK_UPI,
                       token=_new_token(db), url="", amount=amount, note=note[:100], status=LINK_CREATED)
        link.url = page_url(link)
        db.add(link)
        db.flush()
    return link


def _create_razorpay(db: Session, customer: Customer, amount: Decimal, note: str, message: Message | None) -> PayLink:
    token = _new_token(db)
    body = {
        "amount": _paise(amount), "currency": "INR", "accept_partial": False,
        "description": f"{business.details(db).name}: {note}"[:2048],
        "reference_id": token,
        "customer": {"name": customer.display_name[:100]} | ({"contact": "+" + customer.phone} if customer.phone else {}),
        "notify": {"sms": False, "email": False},  # our own message carries the link
        "reminder_enable": False,
        "expire_by": int((clock.now() + timedelta(days=LINK_DAYS)).timestamp()),
        "callback_url": f"{config.APP_URL}/pay/return", "callback_method": "get",
        "notes": {"customer_id": str(customer.id)},
    }
    data = _request("POST", "/payment_links", body)
    link = PayLink(customer_id=customer.id, message_id=message.id if message else None, provider=PAYLINK_RAZORPAY,
                   external_id=data["id"], token=token, url=data["short_url"], amount=amount, note=note[:100],
                   status=data.get("status") or LINK_CREATED)
    db.add(link)
    db.flush()
    return link


def text_for(db: Session, customer: Customer, amount: Decimal, note: str, message: Message | None = None) -> str:
    """What goes in a message's "Pay via UPI: ..." part."""
    link = link_for(db, customer, amount, note, message)
    if link is not None:
        return link.url
    biz = business.details(db)
    return f"pay to UPI ID {biz.upi_id}" if biz.upi_id else "contact us for payment details"


# ---------- recording payments made through a link ----------

@dataclass
class Checked:
    link: PayLink
    recorded: Decimal  # new money recorded by this check (0 if nothing new)
    receipt: Receipt | None = None


def check(db: Session, link: PayLink, now: datetime | None = None, data: dict | None = None) -> Checked:
    """Ask Razorpay what was paid on this link and record anything new as a payment (never twice).
    `data`: the link as Razorpay sent it (webhook), to skip asking again."""
    now = now or clock.now()
    if link.provider != PAYLINK_RAZORPAY or not link.external_id:
        return Checked(link, Decimal(0))
    if data is None:
        if not config.razorpay_on():
            return Checked(link, Decimal(0))
        data = _request("GET", f"/payment_links/{link.external_id}")
    link.checked_at = now
    link.status = data.get("status") or link.status
    link.amount_paid = _rupees(data.get("amount_paid"))
    old = Decimal(link.amount_recorded or 0)
    new = link.amount_paid - old
    receipt = None
    if new > 0:
        # Claim this money first: if another check (the tick, the customer coming back, the webhook) got here
        # at the same moment, only one of them changes the row and records the payment.
        claimed = db.execute(update(PayLink).where(PayLink.id == link.id, PayLink.amount_recorded == old)
                             .values(amount_recorded=link.amount_paid)).rowcount
        if claimed != 1:
            db.rollback()
            db.refresh(link)
            return Checked(link, Decimal(0))
        ids = [p.get("payment_id") for p in (data.get("payments") or []) if p.get("payment_id")]
        known = set(filter(None, (link.payment_ids or "").split(",")))
        fresh = [i for i in ids if i not in known]
        customer = db.get(Customer, link.customer_id)
        try:
            receipt = payments.record_payment(
                db, customer, new, now.date(), "upi",
                f"{RECEIPT_NOTE} · {', '.join(fresh) or link.external_id}"[:200],
                payments.oldest_first(db, customer, new), commit=False, check_duplicate=False)
        except payments.PaymentError:
            # A bill was paid another way at this very moment: put everything back; the next check splits it again
            db.rollback()
            db.refresh(link)
            return Checked(link, Decimal(0))
        link.payment_ids = ",".join(sorted(known | set(fresh)))[:500]
        if link.status == LINK_PAID:
            link.paid_at = now
    db.commit()
    if receipt is not None:
        log.info("Pay link %s: Rs. %s recorded for customer %s", link.external_id, new, link.customer_id)
        _maybe_send_receipt(db, receipt, now)
    return Checked(link, new if new > 0 else Decimal(0), receipt)


def _maybe_send_receipt(db: Session, receipt: Receipt, now: datetime) -> None:
    from app import settings

    if not settings.get_bool(db, "receipt_for_link_payments"):
        return
    from app.reminders.engine import send_receipt_now
    from app.whatsapp.provider import get_provider

    try:
        send_receipt_now(db, get_provider(db), receipt, now)
    except Exception:  # the payment is recorded; a failed receipt must not undo that
        log.exception("Receipt after a pay-link payment failed")


def recently_checked(link: PayLink, now: datetime, seconds: int = RECHECK_SECONDS) -> bool:
    return link.checked_at is not None and timedelta(0) <= now - link.checked_at < timedelta(seconds=seconds)


def page_closed(link: PayLink, now: datetime) -> bool:
    """The app's own pay page: closed when cancelled or older than PAGE_DAYS."""
    return link.status in (LINK_EXPIRED, LINK_CANCELLED) or link.created_at < now - timedelta(days=PAGE_DAYS)


# ---------- closing links that ask for too much ----------

def _cancel_razorpay(link: PayLink) -> None:
    _request("POST", f"/payment_links/{link.external_id}/cancel")


def close_outdated(db: Session, now: datetime | None = None, customer_id: int | None = None) -> int:
    """Close open links that ask for more than the customer owes now (paid another way, a bill removed):
    paying one would take too much. A Razorpay link is checked first (so a payment on it is recorded) and
    cancelled on Razorpay; it is only marked closed here once Razorpay has cancelled it, so a link that can
    still be paid is never left unchecked. Returns how many were closed."""
    now = now or clock.now()
    q = select(PayLink).where(PayLink.status.in_(LINK_OPEN_STATES))
    if customer_id is not None:
        q = q.where(PayLink.customer_id == customer_id)
    links = list(db.scalars(q))
    owed = payments.outstanding(db, {lk.customer_id for lk in links}) if links else {}
    closed = 0
    for link in links:
        if link.amount - Decimal(link.amount_recorded or 0) <= owed.get(link.customer_id, Decimal(0)):
            continue
        if link.provider == PAYLINK_UPI:
            link.status = LINK_CANCELLED
            closed += 1
            continue
        if not config.razorpay_on():
            continue
        try:
            check(db, link, now)
            if link.status not in LINK_OPEN_STATES or Decimal(link.amount_paid or 0) > 0:
                continue  # paid (or part paid: Razorpay won't cancel those) meanwhile
            if link.amount <= payments.outstanding(db, [link.customer_id]).get(link.customer_id, Decimal(0)):
                continue
            _cancel_razorpay(link)
            link.status = LINK_CANCELLED
            closed += 1
        except RazorpayError as e:
            db.rollback()
            log.warning("Closing pay link %s: %s", link.external_id, e)
            if e.unreachable:
                break
    db.commit()
    return closed


def open_links(db: Session, customer_id: int | None = None, now: datetime | None = None) -> list[PayLink]:
    now = now or clock.now()
    q = select(PayLink).where(PayLink.provider == PAYLINK_RAZORPAY, PayLink.status.in_(LINK_OPEN_STATES),
                              PayLink.created_at >= now - timedelta(days=CHECK_DAYS))
    if customer_id is not None:
        q = q.where(PayLink.customer_id == customer_id)
    return list(db.scalars(q.order_by(PayLink.id)))


def check_open(db: Session, customer_id: int | None = None, now: datetime | None = None, skip_recent: int = 0) -> Decimal:
    """Check every open Razorpay link (of one customer, or all). Returns the money newly recorded.
    skip_recent: leave out links checked less than this many seconds ago (pages people open)."""
    if not config.razorpay_on():
        return Decimal(0)
    now = now or clock.now()
    total = Decimal(0)
    due = [lk for lk in open_links(db, customer_id, now) if not (skip_recent and recently_checked(lk, now, skip_recent))]
    for link_id, external_id in [(lk.id, lk.external_id) for lk in due]:
        try:
            total += check(db, db.get(PayLink, link_id), now).recorded
        except RazorpayError as e:
            db.rollback()
            log.warning("Checking pay link %s: %s", external_id, e)
            if e.unreachable:
                break  # Razorpay down or busy: try them all again next tick
            # Something wrong with this one link (e.g. deleted on Razorpay): the others are still checked
        except Exception:
            db.rollback()
            log.exception("Checking pay link %s failed", external_id)
    return total


def by_external_id(db: Session, external_id: str) -> PayLink | None:
    return db.scalar(select(PayLink).where(PayLink.external_id == external_id))


# ---------- Razorpay's webhook (hosted app) ----------

def valid_webhook(body: bytes, signature: str) -> bool:
    """X-Razorpay-Signature = hex HMAC-SHA256 of the raw body, keyed with the webhook secret."""
    if not config.RAZORPAY_WEBHOOK_SECRET or not signature:
        return False
    expected = hmac.new(config.RAZORPAY_WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def handle_webhook(db: Session, event: dict) -> Checked | None:
    entity = (((event.get("payload") or {}).get("payment_link") or {}).get("entity")) or {}
    link = by_external_id(db, entity.get("id") or "")
    if link is None:
        return None
    if event.get("event") in ("payment_link.paid", "payment_link.partially_paid"):
        return check(db, link)  # ask Razorpay again rather than trust the body for the amount and payment ids
    if event.get("event") in ("payment_link.expired", "payment_link.cancelled"):
        link.status = LINK_EXPIRED if event["event"].endswith("expired") else LINK_CANCELLED
        db.commit()
    return Checked(link, Decimal(0))

