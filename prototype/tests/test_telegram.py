"""Telegram bot channel: sending text and files, connecting customers, STOP / START (replies are not kept)."""

import json

import httpx
import pytest
import respx
from sqlalchemy import select

from app import config
from app.channels import telegram as tg
from app.channels.telegram_inbound import TelegramPoller, handle_update
from app.models import Customer, InboundMessage
from app.whatsapp.provider import MediaFile

TOKEN = "123:abc"
BASE = f"https://api.telegram.org/bot{TOKEN}"


def ok(result):
    return httpx.Response(200, json={"ok": True, "result": result})


@pytest.fixture
def bot(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", TOKEN)
    tg._channel.cache_clear()
    with respx.mock(assert_all_called=False) as mock:
        mock.post(f"{BASE}/getMe").mock(return_value=ok({"id": 1, "username": "abc_dues_bot", "first_name": "ABC"}))
        yield mock
    tg._channel.cache_clear()


def make_customer(db, **kw):
    c = Customer(name="Sharma Store", shop_name="Sharma Store", phone="919800000001", **kw)
    db.add(c)
    db.commit()
    return c


def test_text_message(bot, db):
    route = bot.post(f"{BASE}/sendMessage").mock(return_value=ok({"message_id": 42}))
    c = make_customer(db, telegram_chat_id="555")
    r = tg.telegram_channel().send(c, "payment_overdue", [], "Please pay Rs. 1,000")
    assert r.ok and r.message_id == "tg:555:42" and r.status == "sent"
    assert json.loads(route.calls[0].request.content) == {"chat_id": "555", "text": "Please pay Rs. 1,000", "disable_web_page_preview": True}


def test_bill_pdf_goes_as_a_document_with_the_text_as_caption(bot, db):
    route = bot.post(f"{BASE}/sendDocument").mock(return_value=ok({"message_id": 7}))
    c = make_customer(db, telegram_chat_id="555")
    pdf = MediaFile(data=b"%PDF-1.4 test", mime="application/pdf", filename="Bill-B1.pdf")
    assert tg.telegram_channel().send(c, "bill_document", [], "Your bill B1", media=pdf).ok
    body = route.calls[0].request.content
    assert b'name="caption"' in body and b"Your bill B1" in body and b'filename="Bill-B1.pdf"' in body


def test_photo_with_long_text_sends_the_text_first(bot, db):
    text_route = bot.post(f"{BASE}/sendMessage").mock(return_value=ok({"message_id": 1}))
    photo_route = bot.post(f"{BASE}/sendPhoto").mock(return_value=ok({"message_id": 2}))
    c = make_customer(db, telegram_chat_id="555")
    img = MediaFile(data=b"\x89PNG", mime="image/png", filename="offer.png")
    r = tg.telegram_channel().send(c, "offer_image", [], "x" * 1500, media=img)
    assert r.ok and r.message_id == "tg:555:2"
    assert text_route.called and b'name="caption"' not in photo_route.calls[0].request.content


def test_errors_come_back_as_a_failed_result(bot, db):
    bot.post(f"{BASE}/sendMessage").mock(return_value=httpx.Response(
        403, json={"ok": False, "error_code": 403, "description": "Forbidden: bot was blocked by the user"}))
    r = tg.telegram_channel().send(make_customer(db, telegram_chat_id="555"), "t", [], "hi")
    assert not r.ok and r.error == "403: Forbidden: bot was blocked by the user"


def test_network_error_does_not_raise(bot, db):
    bot.post(f"{BASE}/sendMessage").mock(side_effect=httpx.ConnectError("down"))
    r = tg.telegram_channel().send(make_customer(db, telegram_chat_id="555"), "t", [], "hi")
    assert not r.ok and "network error" in r.error


def test_unconnected_customer_is_unavailable(bot, db):
    assert tg.telegram_channel().unavailable_reason(db, make_customer(db)) == "not connected to Telegram yet"


# ---------- connecting, STOP / START ----------

def update(chat_id, text):
    return {"update_id": 1, "message": {"message_id": 9, "chat": {"id": int(chat_id), "type": "private"}, "text": text}}


def test_invite_link_connects_the_customer(bot, db):
    replies = bot.post(f"{BASE}/sendMessage").mock(return_value=ok({"message_id": 1}))
    c = make_customer(db)
    assert tg.invite_link(db, c) is None  # no invite until the owner makes one
    code = tg.ensure_link_code(db, c)
    link = tg.invite_link(db, c)
    assert link == f"https://t.me/abc_dues_bot?start={code}"
    assert tg.invite_link(db, c) == link  # the same link until it is used

    handle_update(db, update("777", f"/start {code}"), tg.telegram_channel())
    db.refresh(c)
    assert c.telegram_chat_id == "777" and c.telegram_linked_at is not None
    assert c.telegram_link_code is None  # used up
    assert "Connected!" in json.loads(replies.calls[0].request.content)["text"]


def test_an_old_invite_cant_take_over_a_connected_chat(bot, db):
    replies = bot.post(f"{BASE}/sendMessage").mock(return_value=ok({"message_id": 1}))
    c = make_customer(db)
    code = tg.ensure_link_code(db, c)
    handle_update(db, update("777", f"/start {code}"), tg.telegram_channel())
    c.telegram_link_code = code  # even if the same code were still around
    db.commit()
    handle_update(db, update("666", f"/start {code}"), tg.telegram_channel())
    db.refresh(c)
    assert c.telegram_chat_id == "777"
    assert "already been used" in json.loads(replies.calls[-1].request.content)["text"]


def test_new_codes_have_no_look_alike_characters(db):
    c = make_customer(db)
    code = tg.ensure_link_code(db, c)
    assert len(code) == tg.CODE_LENGTH and set(code) <= set(tg.CODE_ALPHABET)
    assert not set(code) & set("0O1IL")


def test_a_code_typed_by_hand_still_connects(bot, db):
    bot.post(f"{BASE}/sendMessage").mock(return_value=ok({"message_id": 1}))
    c = make_customer(db, telegram_link_code="lHp1eHC0mQHL")  # an older code, with look-alike characters
    handle_update(db, update("777", "/start IHPLEHCOMQHL "), tg.telegram_channel())  # caps, I for l and 1, O for 0
    assert db.get(Customer, c.id).telegram_chat_id == "777"


def test_an_unclear_code_connects_nobody(db):
    make_customer(db, telegram_link_code="AB1CD")
    db.add(Customer(name="Other Shop", shop_name="Other Shop", phone="919800000002", telegram_link_code="ABICD"))
    db.commit()
    assert tg.find_by_link_code(db, "ablcd") is None  # matches both by look: refuse rather than guess
    assert tg.find_by_link_code(db, "AB1CD").telegram_link_code == "AB1CD"  # exact still works


def test_wrong_code_connects_nobody(bot, db):
    replies = bot.post(f"{BASE}/sendMessage").mock(return_value=ok({"message_id": 1}))
    c = make_customer(db)
    tg.ensure_link_code(db, c)
    handle_update(db, update("777", "/start nope"), tg.telegram_channel())
    assert db.get(Customer, c.id).telegram_chat_id is None
    assert "open the link" in json.loads(replies.calls[0].request.content)["text"]


def test_one_chat_belongs_to_one_customer(bot, db):
    bot.post(f"{BASE}/sendMessage").mock(return_value=ok({"message_id": 1}))
    a = make_customer(db, telegram_chat_id="777")
    b = Customer(name="Other", phone="919800000002")
    db.add(b)
    db.commit()
    handle_update(db, update("777", f"/start {tg.ensure_link_code(db, b)}"), tg.telegram_channel())
    assert db.get(Customer, a.id).telegram_chat_id is None and db.get(Customer, b.id).telegram_chat_id == "777"


def test_replies_are_not_kept_but_stop_switches_messages_off(bot, db):
    replies = bot.post(f"{BASE}/sendMessage").mock(return_value=ok({"message_id": 1}))
    c = make_customer(db, telegram_chat_id="777")
    handle_update(db, update("777", "Will pay tomorrow"), tg.telegram_channel())
    assert not replies.called  # an ordinary reply: nothing kept, nothing answered
    handle_update(db, update("777", "STOP"), tg.telegram_channel())
    assert db.get(Customer, c.id).whatsapp_opt_in is False
    assert "won't get more messages" in json.loads(replies.calls[-1].request.content)["text"]
    handle_update(db, update("777", "START"), tg.telegram_channel())
    assert db.get(Customer, c.id).whatsapp_opt_in is True
    assert db.scalar(select(InboundMessage)) is None


def test_message_from_a_stranger_is_ignored(bot, db):
    handle_update(db, update("999", "hello?"), None)
    assert db.scalar(select(InboundMessage)) is None


def test_poller_fetches_and_handles_updates(bot, db):
    from sqlalchemy.orm import sessionmaker

    bot.post(f"{BASE}/sendMessage").mock(return_value=ok({"message_id": 1}))
    c = make_customer(db)
    bot.post(f"{BASE}/getUpdates").mock(return_value=ok([update("999", f"/start {tg.ensure_link_code(db, c)}")]))
    poller = TelegramPoller(tg.telegram_channel(), sessionmaker(bind=db.get_bind()))
    assert poller.poll_once(timeout=0) == 1 and poller.offset == 2
    db.expire_all()
    assert db.get(Customer, c.id).telegram_chat_id == "999"


# ---------- webhook and pages ----------

def test_webhook_needs_telegrams_secret(bot, client, db, monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_MODE", "webhook")
    bot.post(f"{BASE}/sendMessage").mock(return_value=ok({"message_id": 1}))
    c = make_customer(db)
    start = update("999", f"/start {tg.ensure_link_code(db, c)}")
    r = client.post("/webhooks/telegram", json=start, headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"})
    assert r.status_code == 401 and db.get(Customer, c.id).telegram_chat_id is None
    r = client.post("/webhooks/telegram", json=start, headers={"X-Telegram-Bot-Api-Secret-Token": config.TELEGRAM_WEBHOOK_SECRET})
    db.expire_all()
    assert r.status_code == 200 and db.get(Customer, c.id).telegram_chat_id == "999"


def test_webhook_is_off_without_a_bot(client, monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "")
    assert client.post("/webhooks/telegram", json={}).status_code == 404


def test_webhook_is_off_while_polling(bot, client, monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_MODE", "polling")
    r = client.post("/webhooks/telegram", json={}, headers={"X-Telegram-Bot-Api-Secret-Token": config.TELEGRAM_WEBHOOK_SECRET})
    assert r.status_code == 404


def test_customer_page_shows_the_invite_and_saves_the_channel(bot, logged_in, db):
    c = make_customer(db)
    logged_in.get(f"/customers/{c.id}")
    page = logged_in.get(f"/customers/{c.id}/sending").text
    assert f'href="/customers/{c.id}/telegram"' in page
    assert db.get(Customer, c.id).telegram_link_code is None  # no invite until it's asked for
    page = logged_in.get(f"/customers/{c.id}/telegram").text
    assert "Make an invite link" in page and db.get(Customer, c.id).telegram_link_code is None  # a GET makes nothing
    r = logged_in.post(f"/customers/{c.id}/telegram/new-code", data={"csrf_token": logged_in.csrf})
    assert r.status_code == 303
    page = logged_in.get(f"/customers/{c.id}/telegram").text
    assert "https://t.me/abc_dues_bot?start=" in page
    code = db.get(Customer, c.id).telegram_link_code
    assert 'src="data:image/png;base64,' in page and f"/start {code}" in page  # a sharp QR, and the typed fallback
    r = logged_in.post(f"/customers/{c.id}/channel", data={"csrf_token": logged_in.csrf, "channel": "telegram"})
    assert r.status_code == 303 and db.get(Customer, c.id).channel == "telegram"
    r = logged_in.post(f"/customers/{c.id}/channel", data={"csrf_token": logged_in.csrf, "channel": "waweb"})
    assert db.get(Customer, c.id).channel == "telegram"  # unofficial WhatsApp is off: not offered, not accepted


def test_disconnect_tells_the_old_chat(bot, logged_in, db):
    told = bot.post(f"{BASE}/sendMessage").mock(return_value=ok({"message_id": 1}))
    c = make_customer(db, telegram_chat_id="777")
    r = logged_in.post(f"/customers/{c.id}/telegram/new-code", data={"csrf_token": logged_in.csrf})
    assert r.status_code == 303 and db.get(Customer, c.id).telegram_link_code is None  # connected: no new invite
    logged_in.post(f"/customers/{c.id}/telegram/disconnect", data={"csrf_token": logged_in.csrf})
    c = db.get(Customer, c.id)
    assert c.telegram_chat_id is None and c.telegram_link_code is None
    sent = json.loads(told.calls[0].request.content)
    assert sent["chat_id"] == "777" and "no longer connected" in sent["text"]


def test_check_reports_the_bot(bot):
    from app.check import Report, check_demo_channels

    report = Report()
    check_demo_channels(report)
    assert any("Telegram: bot @abc_dues_bot" in line for _, line in report.lines)


def test_online_the_webhook_is_registered_with_the_secret(bot, monkeypatch):
    from app.telegram_setup import register_webhook

    monkeypatch.setattr(config, "APP_URL", "https://payment-reminders.onrender.com")
    hook = bot.post(f"{BASE}/setWebhook").mock(return_value=ok(True))
    assert register_webhook() == "https://payment-reminders.onrender.com/webhooks/telegram"
    sent = json.loads(hook.calls[0].request.content)
    assert sent["url"].endswith("/webhooks/telegram") and sent["secret_token"] == config.TELEGRAM_WEBHOOK_SECRET
