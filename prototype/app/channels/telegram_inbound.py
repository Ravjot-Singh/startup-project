"""Messages people send to the Telegram bot.

  /start <code>  from a customer's invite link: connects that Telegram chat to the customer
  STOP / START    switch the customer's messages off / on, like on WhatsApp
  anything else  ignored: replies on the demo channels are never stored or shown

On a computer the app fetches them itself (TelegramPoller, long polling). Online, Telegram calls
POST /webhooks/telegram instead (app/routes/webhooks.py); both end up in handle_update.
"""

import logging
import threading

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import business, clock, config
from app.channels.telegram import TelegramChannel, TelegramError, find_by_link_code
from app.models import Customer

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
        _reply(channel, chat_id, f"Hello! To get your bills and reminders from {business.details(db).name} here, "
                                 "please open the link they shared with you, or send /start followed by the code "
                                 "shown under it.")
        return
    if customer.telegram_chat_id and customer.telegram_chat_id != chat_id:
        # Already connected to another chat: an old or forwarded invite never takes it over. The owner
        # disconnects them first and makes a new invite.
        log.warning("Telegram: invite for customer %s used by another chat; refused", customer.id)
        _reply(channel, chat_id, f"This invite has already been used. Please ask {business.details(db).name} for a new one.")
        return
    for other in db.scalars(select(Customer).where(Customer.telegram_chat_id == chat_id, Customer.id != customer.id)):
        other.telegram_chat_id = None  # one Telegram chat belongs to one customer
    customer.telegram_chat_id, customer.telegram_linked_at = chat_id, clock.now()
    customer.telegram_link_code = None  # used up: the link can't connect anyone else
    db.commit()
    log.info("Telegram connected for customer %s", customer.id)
    _reply(channel, chat_id, f"Connected! {business.details(db).name} will send your bills and payment reminders here "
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
    customer = db.scalar(select(Customer).where(Customer.telegram_chat_id == chat_id))
    if customer is None or not text:
        return
    was_in = customer.whatsapp_opt_in
    apply_opt_out_words(customer, text)
    db.commit()
    if was_in != customer.whatsapp_opt_in:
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

    def _bot_is_free(self) -> bool:
        """A bot with a webhook belongs to the online app: polling here would take its messages (customers' STOP
        replies would land on this computer). Only take it when TELEGRAM_TAKE_BOT=1."""
        try:
            url = (self.channel.call("getWebhookInfo") or {}).get("url")
        except TelegramError as e:
            log.warning("Telegram getWebhookInfo failed: %s", e)
            url = None
        if url and not config.TELEGRAM_TAKE_BOT:
            log.error("Telegram: this bot sends its messages to %s (the online app), so this computer doesn't fetch "
                      "them. Use a separate test bot here, or set TELEGRAM_TAKE_BOT=1 to take it over.",
                      url.split("/webhooks")[0])
            return False
        if url:
            self.channel.call("deleteWebhook", {"drop_pending_updates": False})
        return True

    def _run(self) -> None:
        if not self._bot_is_free():
            return
        backoff = 2
        while not self.stop_event.is_set():
            try:
                self.poll_once()
                backoff = 2
            except TelegramError as e:
                log.warning("Telegram polling: %s (retrying in %ss)", e, backoff)
                self.stop_event.wait(backoff)
                backoff = min(backoff * 2, 60)
