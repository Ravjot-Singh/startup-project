"""Messages people send to the Telegram bot.

  /start <code>  from a customer's invite link: connects that Telegram chat to the customer
  anything else  kept as a reply (shown under "Needs you"); STOP / START work like on WhatsApp

On a computer the app fetches them itself (TelegramPoller, long polling). Online, Telegram calls
POST /webhooks/telegram instead (app/routes/webhooks.py); both end up in handle_update.
"""

import logging
import threading

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock, config
from app.channels.telegram import TelegramChannel, TelegramError, find_by_link_code
from app.models import Customer, InboundMessage

log = logging.getLogger("reminders.telegram")


def _reply(channel: TelegramChannel | None, chat_id: str, text: str) -> None:
    if channel is None:
        return
    try:
        channel.send_text(chat_id, text)
    except TelegramError as e:
        log.warning("Telegram reply failed: %s", e)


def _link(db: Session, channel: TelegramChannel | None, chat_id: str, code: str) -> None:
    customer = find_by_link_code(db, code)
    if customer is None:
        log.info("Telegram: /start with %s", "an unknown code" if code else "no code")
        _reply(channel, chat_id, f"Hello! To get your bills and reminders from {config.BUSINESS_NAME} here, "
                                 "please open the link they shared with you, or send /start followed by the code "
                                 "shown under it.")
        return
    for other in db.scalars(select(Customer).where(Customer.telegram_chat_id == chat_id, Customer.id != customer.id)):
        other.telegram_chat_id = None  # one Telegram chat belongs to one customer
    customer.telegram_chat_id, customer.telegram_linked_at = chat_id, clock.now()
    db.commit()
    log.info("Telegram connected for customer %s", customer.id)
    _reply(channel, chat_id, f"Connected! {config.BUSINESS_NAME} will send your bills and payment reminders here "
                             f"({customer.display_name}). Reply STOP at any time to stop these messages.")


def handle_update(db: Session, update: dict, channel: TelegramChannel | None = None) -> None:
    from app.routes.webhooks import apply_opt_out_words  # same STOP/START words as WhatsApp

    msg = update.get("message") or update.get("edited_message")
    if not msg or (msg.get("chat") or {}).get("type") != "private":
        return
    chat_id = str(msg["chat"]["id"])
    text = (msg.get("text") or msg.get("caption") or "").strip()
    if text.startswith("/start"):
        parts = text.split(maxsplit=1)
        _link(db, channel, chat_id, parts[1].strip() if len(parts) > 1 else "")
        return
    if not text:
        kind = next((k for k in ("photo", "document", "voice", "audio", "video", "sticker", "contact", "location") if k in msg), "message")
        text = f"[{kind}]"
    customer = db.scalar(select(Customer).where(Customer.telegram_chat_id == chat_id))
    was_in = customer.whatsapp_opt_in if customer else None
    apply_opt_out_words(customer, text)
    phone = customer.phone if customer and customer.phone else f"tg:{chat_id}"
    db.add(InboundMessage(customer_id=customer.id if customer else None, phone=phone[:20], text=text, channel="telegram"))
    db.commit()
    if customer is not None and was_in != customer.whatsapp_opt_in:
        _reply(channel, chat_id, "Okay, you won't get more messages from us. Send START to turn them back on."
               if not customer.whatsapp_opt_in else "Welcome back! Messages are switched on again.")


class TelegramPoller:
    """Fetches new bot messages in the background (getUpdates, long polling). For computers without a public address."""

    def __init__(self, channel: TelegramChannel, session_factory):
        self.channel, self.session_factory = channel, session_factory
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, name="telegram-poller", daemon=True)
        self.offset: int | None = None

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()

    def poll_once(self, timeout: int = 25) -> int:
        params = {"timeout": timeout, "allowed_updates": ["message", "edited_message"]}
        if self.offset is not None:
            params["offset"] = self.offset
        updates = self.channel.call("getUpdates", params, timeout=timeout + 15) or []
        if updates:
            log.info("Telegram: %d new update(s)", len(updates))
        for upd in updates:
            self.offset = upd["update_id"] + 1
            try:
                with self.session_factory() as db:
                    handle_update(db, upd, self.channel)
            except Exception:
                log.exception("Telegram update %s failed", upd.get("update_id"))
        return len(updates)

    def _run(self) -> None:
        try:
            self.channel.call("deleteWebhook", {"drop_pending_updates": False})  # polling and a webhook can't both be on
        except TelegramError as e:
            log.warning("Telegram deleteWebhook failed: %s", e)
        backoff = 2
        while not self.stop_event.is_set():
            try:
                self.poll_once()
                backoff = 2
            except TelegramError as e:
                log.warning("Telegram polling: %s (retrying in %ss)", e, backoff)
                self.stop_event.wait(backoff)
                backoff = min(backoff * 2, 60)
