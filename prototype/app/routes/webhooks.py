"""WhatsApp Cloud API webhook: delivery/read receipts and customer replies.

In Meta App Dashboard -> WhatsApp -> Configuration, set the callback URL to
https://<your-domain>/webhooks/whatsapp and the verify token to META_WA_VERIFY_TOKEN,
then subscribe to the 'messages' field.
"""

import hashlib
import hmac
import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import delete, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app import config, settings
from app.db import get_db
from app.models import FAILED, MSG_SENDING, Customer, InboundMessage, Message, WawebState
from app.whatsapp.templates import MARKETING_STOP_WORDS, START_WORDS, STOP_WORDS

router = APIRouter(prefix="/webhooks")
log = logging.getLogger("reminders.webhook")

STATUS_ORDER = {"queued": 0, "sending": 0.5, "sent": 1, "delivered": 2, "read": 3}


@router.get("/whatsapp", response_class=PlainTextResponse)
def verify(request: Request):
    q = request.query_params
    if q.get("hub.mode") == "subscribe" and q.get("hub.verify_token") == config.META_WA_VERIFY_TOKEN:
        return q.get("hub.challenge", "")
    raise HTTPException(status_code=403, detail="verification failed")


def apply_opt_out_words(customer: Customer | None, text: str) -> None:
    """'STOP' switches the customer's WhatsApp messages off, 'START' back on. On WhatsApp Business (Meta)
    the reply is also kept (and shown under Needs you) so the owner knows; the demo channels keep no replies."""
    word = " ".join((text or "").lower().replace(".", " ").replace("!", " ").split())
    if customer is None:
        return
    if word in STOP_WORDS:
        customer.whatsapp_opt_in = False
        customer.marketing_opt_in = False
    elif word in MARKETING_STOP_WORDS:
        customer.marketing_opt_in = False
    elif word in START_WORDS:
        customer.whatsapp_opt_in = True


def handle_payload(db: Session, payload: dict) -> None:
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            for st in value.get("statuses", []):
                log = db.scalar(select(Message).where(Message.provider_msg_id == st.get("id")))
                if not log:
                    continue
                new = st.get("status")
                if new == "failed":
                    log.status = FAILED
                    errs = st.get("errors") or [{}]
                    log.error = f"{errs[0].get('code')}: {errs[0].get('title') or errs[0].get('message')}"
                elif STATUS_ORDER.get(new, -1) > STATUS_ORDER.get(log.status, -1):
                    log.status = new  # receipts can arrive out of order; never go backwards
            for msg in value.get("messages", []):
                phone = msg.get("from", "")
                text = (msg.get("text") or {}).get("body") or (msg.get("button") or {}).get("text") or f"[{msg.get('type')}]"
                customer = db.scalar(select(Customer).where(Customer.phone == phone))
                apply_opt_out_words(customer, text)
                db.add(InboundMessage(customer_id=customer.id if customer else None, phone=phone, text=text))
    db.commit()


def signature_ok(body: bytes, header: str | None, secret: str) -> bool:
    """Meta signs each webhook body: X-Hub-Signature-256: sha256=<hex HMAC of the raw body with the app secret>."""
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


def handle_waweb(db: Session, event: dict) -> None:
    """Reports from the unofficial WhatsApp sender (prototype/waweb): receipts, replies, connection changes."""
    from app import clock
    from app.models import QUEUED
    from app.reminders.engine import MAX_ATTEMPTS

    kind = event.get("type")
    if kind == "status":
        msg = db.scalar(select(Message).where(Message.provider_msg_id == event.get("id")))
        if msg is None:
            return
        new = event.get("status")
        if new == "failed":
            if msg.status != MSG_SENDING:
                # already reported sent/delivered (or given up on): a late "failed" must not queue it again,
                # or the customer could get it twice
                return
            msg.error = event.get("error") or "WhatsApp demo number could not send it"
            # not sent at all: try again on a later tick (the router may pick another channel), up to the limit
            msg.status = FAILED if (msg.attempts or 0) >= MAX_ATTEMPTS else QUEUED
        elif STATUS_ORDER.get(new, -1) > STATUS_ORDER.get(msg.status, -1):
            msg.status = new
            if new == "sent":
                msg.sent_at = clock.now()
    elif kind == "inbound":
        phone, text = str(event.get("from") or "")[:20], (event.get("text") or "")[:4000]
        if not phone or not text:
            return
        # Replies on the demo channels are never stored or shown (the demo number is often someone's own phone,
        # and its chats are none of the dashboard's business). A customer's message is only used to mark them
        # known to the demo number and for the STOP / START words.
        customer = db.scalar(select(Customer).where(Customer.phone == phone))
        if customer is None:
            return
        if customer.waweb_known_at is None:
            customer.waweb_known_at = clock.now()  # they wrote first: the demo number may now write to them
        apply_opt_out_words(customer, text)
    elif kind == "connection":
        state, me = event.get("state"), str(event.get("me") or "")[:20]
        log.info("WhatsApp demo number: %s %s", state, me)
        if state == "open" and me.isdigit() and me != settings.get(db, "waweb_me"):
            settings.set_value(db, "waweb_me", me)  # it may always write to its own number
        elif state == "logged_out" and settings.get(db, "waweb_me"):
            settings.set_value(db, "waweb_me", "")
    db.commit()


async def _from_waweb(request: Request) -> dict:
    """The body of a call from the unofficial WhatsApp sender, after checking the secret it shares with the app."""
    if not config.WAWEB_ENABLED:
        raise HTTPException(status_code=404)
    if not hmac.compare_digest(request.headers.get("X-Waweb-Secret", ""), config.WAWEB_SECRET):
        raise HTTPException(status_code=401, detail="bad secret")
    try:
        body = json.loads(await request.body() or b"{}")
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid JSON") from None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="expected an object")
    return body


@router.post("/waweb")
async def waweb_receive(request: Request, db: Session = Depends(get_db)):
    # database work off the event loop: a slow database must not hold up every other page
    await run_in_threadpool(handle_waweb, db, await _from_waweb(request))
    return {"ok": True}


# ---------- the sender's login, kept in the database (online the disk is wiped on every restart) ----------
# The sender encrypts each value and names each row by a keyed hash before it gets here (prototype/waweb/lib/store.js).

STATE_BATCH = 1000          # rows in one call (the sender splits bigger batches)
STATE_KEY = 64              # a row name: a hex hash
STATE_VALUE = 512 * 1024    # one encrypted value


def _state_keys(keys) -> list[str]:
    if not isinstance(keys, list) or len(keys) > STATE_BATCH:
        raise HTTPException(status_code=400, detail=f"keys: a list of at most {STATE_BATCH}")
    if not all(isinstance(k, str) and 0 < len(k) <= STATE_KEY for k in keys):
        raise HTTPException(status_code=400, detail="bad key")
    return keys


def _read_state(db: Session, keys: list[str]) -> dict[str, str]:
    rows = db.scalars(select(WawebState).where(WawebState.key.in_(keys))).all() if keys else []
    return {row.key: row.value for row in rows}


def _save_state(db: Session, values: dict) -> None:
    existing = {row.key: row for row in db.scalars(select(WawebState).where(WawebState.key.in_(list(values))))} if values else {}
    for key, value in values.items():
        row = existing.get(key)
        if value is None:
            if row is not None:
                db.delete(row)
        elif row is None:
            db.add(WawebState(key=key, value=value))
        else:
            row.value = value
    db.commit()


def _clear_state(db: Session) -> None:
    db.execute(delete(WawebState))
    db.commit()


@router.post("/waweb/state/get")
async def waweb_state_get(request: Request, db: Session = Depends(get_db)):
    keys = _state_keys((await _from_waweb(request)).get("keys"))
    return {"values": await run_in_threadpool(_read_state, db, keys)}


@router.post("/waweb/state/set")
async def waweb_state_set(request: Request, db: Session = Depends(get_db)):
    """{values: {key: encrypted value, or null to delete}}"""
    values = (await _from_waweb(request)).get("values")
    if not isinstance(values, dict):
        raise HTTPException(status_code=400, detail="values: an object")
    _state_keys(list(values))
    if not all(v is None or (isinstance(v, str) and len(v) <= STATE_VALUE) for v in values.values()):
        raise HTTPException(status_code=400, detail="bad value")
    await run_in_threadpool(_save_state, db, values)
    return {"ok": True}


@router.post("/waweb/state/clear")
async def waweb_state_clear(request: Request, db: Session = Depends(get_db)):
    """Logged out: forget the whole login."""
    await _from_waweb(request)
    await run_in_threadpool(_clear_state, db)
    return {"ok": True}


@router.post("/telegram")
async def telegram_receive(request: Request, db: Session = Depends(get_db)):
    """Telegram bot updates (TELEGRAM_MODE=webhook). Registered with  python -m app.telegram_setup."""
    if not config.TELEGRAM_BOT_TOKEN or config.TELEGRAM_MODE != "webhook":
        raise HTTPException(status_code=404)  # polling mode: the app fetches messages itself
    sent = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not hmac.compare_digest(sent, config.TELEGRAM_WEBHOOK_SECRET):
        raise HTTPException(status_code=401, detail="bad secret")
    try:
        update = json.loads(await request.body())
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid JSON") from None
    from app.channels.telegram import telegram_channel
    from app.channels.telegram_inbound import handle_update

    handle_update(db, update, telegram_channel())
    return {"ok": True}


@router.post("/whatsapp")
async def receive(request: Request, db: Session = Depends(get_db)):
    body = await request.body()
    if config.META_APP_SECRET:
        if not signature_ok(body, request.headers.get("X-Hub-Signature-256"), config.META_APP_SECRET):
            raise HTTPException(status_code=401, detail="bad signature")
    elif config.IS_PRODUCTION:
        # Without the secret anyone could post fake delivery receipts or replies.
        raise HTTPException(status_code=503, detail="webhook signature verification not configured")
    elif not config.ALLOW_UNSIGNED_WEBHOOKS:
        raise HTTPException(status_code=503, detail="set META_APP_SECRET (or ALLOW_UNSIGNED_WEBHOOKS=1 to try it locally)")
    else:
        log.warning("META_APP_SECRET not set: accepting unsigned webhook (ALLOW_UNSIGNED_WEBHOOKS, development only)")
    if "json" not in request.headers.get("content-type", ""):
        raise HTTPException(status_code=415, detail="JSON only")
    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid JSON") from None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="invalid JSON")
    handle_payload(db, payload)
    return {"ok": True}
