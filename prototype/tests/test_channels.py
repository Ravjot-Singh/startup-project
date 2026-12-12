"""Choosing the channel per customer (app/channels/router.py) and recording which one sent each message."""

from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

from app import config, settings
from app.channels.router import ChannelRouter
from app.dashboard import sending_status
from app.models import Customer, Invoice
from app.reminders.engine import run_reminders, send_now
from app.whatsapp import provider as wa
from app.whatsapp.provider import DryRunProvider, SendResult, get_provider

TODAY = date(2026, 11, 10)
NOON = datetime(2026, 11, 10, 12, 0)


class FakeChannel:
    def __init__(self, name, reason=None, ok=True):
        self.name, self.reason, self.ok = name, reason, ok
        self.sent = []

    def unavailable_reason(self, db, customer):
        return self.reason(customer) if callable(self.reason) else self.reason

    def send(self, customer, template_name, params, text, media=None):
        self.sent.append((customer.id, template_name, text, media))
        if self.ok:
            return SendResult(ok=True, message_id=f"{self.name}-1", status="sent")
        return SendResult(ok=False, error=f"{self.name} is down", status="failed")


def customer(db, name="Sharma Store", phone="919800000001", **kw):
    c = Customer(name=name, shop_name=name, phone=phone, **kw)
    db.add(c)
    db.flush()
    inv = Invoice(customer=c, invoice_no=f"B-{c.id}", invoice_date=TODAY - timedelta(days=20),
                  due_date=TODAY - timedelta(days=5), amount=Decimal(1000))
    inv.refresh_status()
    db.add(inv)
    db.commit()
    return c


def router(db, **channels):
    return ChannelRouter(channels, db)


def test_auto_uses_the_first_channel_that_can_reach_the_customer(db):
    meta = FakeChannel("meta", reason="no phone number")
    waweb, tg = FakeChannel("waweb"), FakeChannel("telegram")
    c = customer(db)
    msg = send_now(db, router(db, meta=meta, waweb=waweb, telegram=tg), c, now=NOON)
    assert msg.status == "sent" and msg.channel == "waweb"
    assert waweb.sent and not tg.sent
    # unofficial channels get the full written message, not a template name
    assert "Sharma Store" in waweb.sent[0][2]


def test_falls_back_to_the_next_channel_when_one_fails(db):
    waweb, tg = FakeChannel("waweb", ok=False), FakeChannel("telegram")
    msg = send_now(db, router(db, waweb=waweb, telegram=tg), customer(db), now=NOON)
    assert msg.status == "sent" and msg.channel == "telegram"
    assert len(waweb.sent) == 1 and len(tg.sent) == 1


def test_customer_channel_goes_first(db):
    waweb, tg = FakeChannel("waweb"), FakeChannel("telegram")
    c = customer(db, channel="telegram")
    assert send_now(db, router(db, waweb=waweb, telegram=tg), c, now=NOON).channel == "telegram"
    assert not waweb.sent


def test_settings_default_applies_to_auto_customers(db):
    settings.set_value(db, "default_channel", "telegram")
    waweb, tg = FakeChannel("waweb"), FakeChannel("telegram")
    assert send_now(db, router(db, waweb=waweb, telegram=tg), customer(db), now=NOON).channel == "telegram"


def test_nobody_can_reach_them_skips_with_the_reasons_and_does_not_retry(db):
    waweb = FakeChannel("waweb", reason="hasn't messaged the demo number yet")
    tg = FakeChannel("telegram", reason="Telegram not connected")
    msg = send_now(db, router(db, waweb=waweb, telegram=tg), customer(db), now=NOON)
    assert msg.status == "skipped"
    assert "WhatsApp (demo number): hasn't messaged the demo number yet" in msg.error
    assert "Telegram: Telegram not connected" in msg.error


def test_all_tried_and_failed_is_retried_later(db):
    msg = send_now(db, router(db, waweb=FakeChannel("waweb", ok=False)), customer(db), now=NOON)
    assert msg.status == "queued" and msg.attempts == 1 and "waweb is down" in msg.error


def test_test_group_only_holds_back_other_customers_on_every_channel(db):
    settings.set_value(db, "test_group_only", True)
    settings.set_value(db, "test_group_phones", "919800000001")
    tg = FakeChannel("telegram")
    r = router(db, telegram=tg)
    inside = send_now(db, r, customer(db, phone="919800000001"), now=NOON)
    outside = send_now(db, r, customer(db, name="Other", phone="919800000002"), now=NOON)
    assert inside.channel == "telegram" and inside.status == "sent"
    assert outside.channel == "dryrun" and outside.status == "dryrun"
    assert len(tg.sent) == 1


def test_a_telegram_only_customer_is_not_skipped_for_having_no_phone(db):
    tg = FakeChannel("telegram")
    c = customer(db, phone=None, telegram_chat_id="5550001")
    run_reminders(db, router(db, telegram=tg), today=TODAY, now=NOON)
    assert tg.sent and tg.sent[0][0] == c.id


def test_test_mode_records_the_channel_as_dryrun(db):
    msg = send_now(db, DryRunProvider(), customer(db), now=NOON)
    assert msg.status == "dryrun" and msg.channel == "dryrun"


@pytest.fixture
def telegram_on(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "123:abc")
    yield


def test_get_provider_routes_when_an_extra_channel_is_on(db, telegram_on):
    p = get_provider(db)
    assert isinstance(p, ChannelRouter) and list(p.channels) == ["telegram"]
    assert sending_status(db).test_mode is False


def test_meta_only_is_unchanged(db, monkeypatch):
    monkeypatch.setattr(config, "WHATSAPP_PROVIDER", "meta")
    monkeypatch.setattr(config, "META_WA_TOKEN", "token")
    monkeypatch.setattr(config, "META_WA_PHONE_NUMBER_ID", "123")
    wa._meta_provider.cache_clear()
    try:
        assert isinstance(get_provider(db), wa.MetaCloudProvider)
    finally:
        wa._meta_provider.cache_clear()
