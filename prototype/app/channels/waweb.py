"""Unofficial WhatsApp as a channel: the Node program in prototype/waweb (Baileys), logged in to a spare
demo number by QR code. For testing and demos only: it is against WhatsApp's terms.

Keeping that number from being banned:
  * if switched on in Settings (off by default), it only writes to people who wrote to it first (or are on
    the allowed list in Settings, or are the linked phone itself);
  * at most `waweb_daily_cap` messages a day;
  * the program sends one at a time, with a random pause and "typing..." before each.

A message is handed over ("sending") and the program reports back (POST /webhooks/waweb) when it is
sent, delivered and read, or failed.
"""

import base64
import logging
import uuid
from datetime import datetime, time
from functools import lru_cache

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import clock, config, settings
from app.models import FAILED, MSG_SENDING, Customer, Message
from app.whatsapp.provider import MediaFile, SendResult

log = logging.getLogger("reminders.waweb")

NOT_KNOWN = ("hasn't messaged the demo number yet (ask them to send “hi” to it first, or add their number"
             " under Settings → Channels → Safety limits → Also allowed)")


@lru_cache(maxsize=1)
def _client(url: str, secret: str) -> httpx.Client:
    return httpx.Client(base_url=url, timeout=httpx.Timeout(30, connect=5), headers={"X-Waweb-Secret": secret})


def client() -> httpx.Client:
    return _client(config.WAWEB_URL, config.WAWEB_SECRET)


def status(timeout: float = 5) -> dict:
    """The program's state: {state: qr|connecting|open|logged_out|replaced|offline, me, qr_data_url, sent_today, ...}."""
    try:
        resp = client().get("/status", timeout=timeout)
    except httpx.HTTPError as e:
        return {"state": "offline", "error": f"not running ({type(e).__name__})"}
    if resp.status_code >= 400:
        return {"state": "offline", "error": f"answered {resp.status_code}"}
    return resp.json()


def logout() -> bool:
    try:
        return client().post("/logout", timeout=30).status_code < 400
    except httpx.HTTPError:
        return False


def sent_today(db: Session, now: datetime | None = None) -> int:
    """Messages this app handed to the demo number today (failed ones don't count)."""
    today = (now or clock.now()).date()
    return db.scalar(select(func.count(Message.id)).where(
        Message.channel == "waweb", Message.status != FAILED,
        Message.sent_at >= datetime.combine(today, time.min))) or 0


def is_own_number(db: Session, customer: Customer) -> bool:
    """The customer is the linked demo phone itself (a test message to yourself)."""
    return bool(customer.phone and customer.phone == settings.get(db, "waweb_me"))


def is_known(db: Session, customer: Customer) -> bool:
    if customer.waweb_known_at is not None or not settings.get_bool(db, "waweb_known_only"):
        return True
    return bool(customer.phone and (customer.phone in settings.waweb_allow_phones(db) or is_own_number(db, customer)))


class WawebChannel:
    name = "waweb"

    def __init__(self, http: httpx.Client, db: Session | None = None):
        self.http, self.db = http, db

    def unavailable_reason(self, db: Session | None, customer: Customer) -> str | None:
        db = db or self.db
        if not customer.phone:
            return "no phone number"
        if db is None:
            return None
        if not is_known(db, customer):
            return NOT_KNOWN
        cap = settings.get_int(db, "waweb_daily_cap")
        if sent_today(db) >= cap:
            return f"today's limit of {cap} messages is reached"
        return None

    def send(self, customer: Customer, template_name: str, params: list[str], text: str,
             media: MediaFile | None = None) -> SendResult:
        ref = f"waweb:{uuid.uuid4().hex}"
        body = {"ref": ref, "to": customer.phone, "text": text}
        if self.db is not None:
            body |= {"min_gap": settings.get_int(self.db, "waweb_min_gap_seconds"),
                     "max_gap": settings.get_int(self.db, "waweb_max_gap_seconds"),
                     "daily_cap": settings.get_int(self.db, "waweb_daily_cap")}
        if media is not None:
            body |= {"media_b64": base64.b64encode(media.data).decode(), "mime": media.mime, "filename": media.filename}
        try:
            resp = self.http.post("/send", json=body)
        except httpx.HTTPError as e:
            return SendResult(ok=False, error=f"WhatsApp demo sender isn't running ({type(e).__name__})", status="failed")
        if resp.status_code >= 400:
            try:
                reason = resp.json().get("error") or resp.text[:200]
            except ValueError:
                reason = resp.text[:200]
            return SendResult(ok=False, error=f"WhatsApp demo number: {reason}", status="failed")
        return SendResult(ok=True, message_id=ref, status=MSG_SENDING)


def waweb_channel(db: Session | None = None) -> WawebChannel:
    return WawebChannel(client(), db)
