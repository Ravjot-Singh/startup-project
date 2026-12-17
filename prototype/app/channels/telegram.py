"""Telegram bot as a channel: https://core.telegram.org/bots/api

A bot can only write to people who pressed Start on it. Each customer gets an invite link
(t.me/<bot>?start=<code>); opening it and pressing Start connects their chat to their record
(see app/channels/telegram_inbound.py).

Telegram shows no delivered/read ticks to bots, so a message stays at "sent".
"""

import logging
import secrets
from functools import lru_cache

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config
from app.models import Customer
from app.whatsapp.provider import MediaFile, SendResult

log = logging.getLogger("reminders.telegram")

API = "https://api.telegram.org"
CAPTION_LIMIT = 1024  # Telegram's limit for a file's caption; longer text goes as its own message first


class TelegramError(Exception):
    pass


class TelegramChannel:
    name = "telegram"

    def __init__(self, token: str, client: httpx.Client | None = None):
        self.base = f"{API}/bot{token}"
        self._token = token
        self.client = client or httpx.Client(timeout=httpx.Timeout(40, connect=10))
        self._username: str | None = None

    # ---------- Bot API ----------

    def call(self, method: str, data: dict | None = None, files: dict | None = None, timeout: float | None = None):
        """Call a Bot API method; returns its result or raises TelegramError with Telegram's explanation."""
        try:
            kw = {"timeout": timeout} if timeout else {}
            resp = (self.client.post(f"{self.base}/{method}", data=data, files=files, **kw) if files
                    else self.client.post(f"{self.base}/{method}", json=data or {}, **kw))
        except httpx.HTTPError as e:
            raise TelegramError(self._hide(f"network error: {e}")) from None
        try:
            body = resp.json()
        except ValueError:
            raise TelegramError(self._hide(f"HTTP {resp.status_code}: {resp.text[:200]}")) from None
        if not body.get("ok"):
            raise TelegramError(f"{body.get('error_code', resp.status_code)}: {body.get('description', 'unknown error')}")
        return body.get("result")

    def _hide(self, text: str) -> str:
        return text.replace(self._token, "<bot token>") if self._token else text

    def get_me(self) -> dict:
        return self.call("getMe")

    def username(self) -> str | None:
        """The bot's @username, for invite links (asked once, then remembered)."""
        if self._username is None:
            try:
                self._username = self.get_me().get("username")
            except TelegramError as e:
                log.warning("Telegram getMe failed: %s", e)
        return self._username

    def send_text(self, chat_id: str, text: str) -> dict:
        return self.call("sendMessage", {"chat_id": chat_id, "text": text, "disable_web_page_preview": True})

    def send_file(self, chat_id: str, media: MediaFile, caption: str | None = None) -> dict:
        kind = "photo" if media.header_type == "image" else "document"
        data = {"chat_id": chat_id}
        if caption:
            data["caption"] = caption
        method = "sendPhoto" if kind == "photo" else "sendDocument"
        return self.call(method, data=data, files={kind: (media.filename, media.data, media.mime)}, timeout=120)

    # ---------- Channel ----------

    def unavailable_reason(self, db: Session | None, customer: Customer) -> str | None:
        return None if customer.telegram_chat_id else "not connected to Telegram yet"

    def send(self, customer: Customer, template_name: str, params: list[str], text: str,
             media: MediaFile | None = None) -> SendResult:
        chat_id = customer.telegram_chat_id
        try:
            if media is None:
                sent = self.send_text(chat_id, text)
            elif len(text) <= CAPTION_LIMIT:
                sent = self.send_file(chat_id, media, caption=text)
            else:
                self.send_text(chat_id, text)
                sent = self.send_file(chat_id, media)
        except TelegramError as e:
            return SendResult(ok=False, error=str(e), status="failed")
        return SendResult(ok=True, message_id=f"tg:{chat_id}:{sent.get('message_id')}", status="sent")


@lru_cache(maxsize=1)
def _channel(token: str) -> TelegramChannel:
    return TelegramChannel(token)  # one shared HTTP client for the app


def telegram_channel() -> TelegramChannel:
    if not config.TELEGRAM_BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set")
    return _channel(config.TELEGRAM_BOT_TOKEN)


# Codes get typed by hand off a screen, so they use no look-alike characters (no 0/O, 1/I/L).
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 8


def canonical_code(code: str) -> str:
    """A code as typed, made comparable: case, spaces and dashes ignored, look-alike characters merged."""
    code = "".join(ch for ch in code.upper() if ch.isalnum())
    return code.translate(str.maketrans({"0": "O", "1": "I", "L": "I"}))


def ensure_link_code(db: Session, customer: Customer) -> str:
    """The code in this customer's invite link (made when the owner asks for an invite, kept until it is used:
    connecting uses it up, so an old invite can't take the chat over later)."""
    if not customer.telegram_link_code:
        while True:
            code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
            if find_by_link_code(db, code) is None:
                break
        customer.telegram_link_code = code
        db.commit()
    return customer.telegram_link_code


def find_by_link_code(db: Session, code: str) -> Customer | None:
    """The customer whose invite code this is: exact, or as typed by hand (see canonical_code); None if unclear."""
    code = (code or "").strip()
    if not code:
        return None
    exact = db.scalar(select(Customer).where(Customer.telegram_link_code == code))
    if exact is not None:
        return exact
    wanted = canonical_code(code)
    found = [c for c in db.scalars(select(Customer).where(Customer.telegram_link_code.is_not(None)))
             if canonical_code(c.telegram_link_code) == wanted]
    return found[0] if len(found) == 1 else None


def invite_link(db: Session, customer: Customer) -> str | None:
    """t.me link with this customer's current invite code, or None if there is no code yet (the owner makes one
    with a button), Telegram is off, or the bot can't be reached."""
    if not config.TELEGRAM_BOT_TOKEN or not customer.telegram_link_code:
        return None
    username = telegram_channel().username()
    if not username:
        return None
    return f"https://t.me/{username}?start={customer.telegram_link_code}"


def tell_disconnected(chat_id: str | None, business_name: str) -> None:
    """Best effort: the chat that was connected hears that it won't get messages any more."""
    if not chat_id or not config.TELEGRAM_BOT_TOKEN:
        return
    try:
        telegram_channel().send_text(chat_id, f"This chat is no longer connected to {business_name}: you won't get bills "
                                              "or reminders here any more.")
    except TelegramError as e:
        log.warning("Telegram: couldn't tell a disconnected chat: %s", e)
