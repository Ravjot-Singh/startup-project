"""Picks the channel for each message and falls back to the next one that can reach the customer.

Order: the customer's own channel first (or the Settings default when theirs is "auto"), then the rest
in ORDER (Meta, unofficial WhatsApp, Telegram), skipping any that are switched off or can't reach them.
"""

import logging
import uuid

from sqlalchemy.orm import Session

from app import config, settings
from app.channels import ORDER, label
from app.channels.base import Channel
from app.models import Customer
from app.whatsapp.provider import MediaFile, SendResult

log = logging.getLogger("reminders.channels")


class ChannelRouter:
    name = "router"

    def __init__(self, channels: dict[str, Channel], db: Session | None = None):
        self.channels = channels
        self.db = db
        self.dry_sent: list[tuple[int, str]] = []  # (customer id, template) held back by "test group only"

    def order_for(self, customer: Customer, first: str | None = None) -> list[str]:
        first = first if first and first != "auto" else (customer.channel or "auto")
        if first == "auto" and self.db is not None:
            first = settings.get(self.db, "default_channel")
        order = list(ORDER) if first not in ORDER else [first] + [c for c in ORDER if c != first]
        return [c for c in order if c in self.channels]

    def _held_back(self, customer: Customer) -> bool:
        if self.db is None or not settings.get_bool(self.db, "test_group_only"):
            return False
        return customer.phone not in settings.test_group_phones(self.db)

    def send_to_customer(self, customer: Customer, template_name: str, params: list[str], text: str,
                         media: MediaFile | None = None, first: str | None = None) -> SendResult:
        if self._held_back(customer):  # like test mode: recorded, not sent
            self.dry_sent.append((customer.id, template_name))
            return SendResult(ok=True, message_id=f"dryrun-{uuid.uuid4().hex[:12]}", status="dryrun", channel="dryrun")
        why_not: list[str] = []
        failures = 0
        for name in self.order_for(customer, first):
            channel = self.channels[name]
            reason = channel.unavailable_reason(self.db, customer)
            if reason:
                why_not.append(f"{label(name)}: {reason}")
                continue
            try:
                result = channel.send(customer, template_name, params, text, media)
            except Exception as e:  # a channel must not stop the whole tick
                log.exception("%s send failed", name)
                result = SendResult(ok=False, error=f"{type(e).__name__}: {e}", status="failed")
            result.channel = name
            if result.ok:
                return result
            failures += 1
            why_not.append(f"{label(name)}: {result.error}")
        if not why_not:
            return SendResult(ok=False, error="no channel is switched on", status="failed", skip=True)
        # Nothing was even tried (no channel can reach them): skip instead of retrying the same thing
        return SendResult(ok=False, error="; ".join(why_not), status="failed", skip=failures == 0)

    def send_template(self, to: str, template_name: str, params: list[str], media: MediaFile | None = None) -> SendResult:
        """Only for code that knows just a phone number: sends as a customer with that number and no other links."""
        return self.send_to_customer(Customer(name=to, phone=to, channel="auto"), template_name, params,
                                     _render(template_name, params), media)


def _render(template_name: str, params: list[str]) -> str:
    from app.whatsapp.templates import render

    return render(template_name, params)


def build_channels(db: Session | None = None) -> dict[str, Channel]:
    channels: dict[str, Channel] = {}
    if config.meta_enabled():
        from app.channels.meta import MetaChannel
        from app.whatsapp.provider import _meta_provider

        channels["meta"] = MetaChannel(_meta_provider(config.META_WA_TOKEN, config.META_WA_PHONE_NUMBER_ID,
                                                      config.META_WA_TEMPLATE_LANG))
    if config.WAWEB_ENABLED:
        from app.channels.waweb import waweb_channel

        channels["waweb"] = waweb_channel(db)
    if config.TELEGRAM_BOT_TOKEN:
        from app.channels.telegram import telegram_channel

        channels["telegram"] = telegram_channel()
    return channels


def build_router(db: Session | None = None) -> ChannelRouter:
    return ChannelRouter(build_channels(db), db)
