"""Unofficial WhatsApp (demo number) channel: hand-off to the Node sender, safety rules, receipts, STOP (replies are not kept)."""

import json
from datetime import datetime, timedelta
from decimal import Decimal

import httpx
import pytest
import respx
from sqlalchemy import select

from app import clock, config, settings
from app.channels import waweb
from app.channels.router import ChannelRouter
from app.models import Customer, InboundMessage, Invoice, Message
from app.reminders.engine import give_up_on_stale_handoffs, send_now
from app.routes.webhooks import handle_waweb
from app.whatsapp.provider import MediaFile, SendResult

URL = "http://127.0.0.1:8100"
NOON = datetime(2026, 11, 10, 12, 0)


@pytest.fixture
def sidecar(monkeypatch):
    monkeypatch.setattr(config, "WAWEB_ENABLED", True)
    monkeypatch.setattr(config, "WAWEB_URL", URL)
    monkeypatch.setattr(config, "WAWEB_SECRET", "s" * 40)
    waweb._client.cache_clear()
    with respx.mock(base_url=URL, assert_all_called=False) as mock:
        mock.get("/status").mock(return_value=httpx.Response(200, json={"state": "open", "me": "919000000000", "qr_data_url": None, "sent_today": 0, "queued": 0}))
        yield mock
    waweb._client.cache_clear()


def customer(db, phone="919800000001", owes=True, **kw):
    c = Customer(name="Sharma Store", shop_name="Sharma Store", phone=phone, **kw)
    db.add(c)
    db.flush()
    if owes:
        inv = Invoice(customer=c, invoice_no=f"B-{c.id}", invoice_date=NOON.date() - timedelta(days=20),
                      due_date=NOON.date() - timedelta(days=5), amount=Decimal(1000))
        inv.refresh_status()
        db.add(inv)
    db.commit()
    return c


def test_hands_the_message_to_the_sender_with_the_safety_settings(sidecar, db):
    route = sidecar.post("/send").mock(return_value=httpx.Response(202, json={"accepted": True}))
    settings.set_value(db, "waweb_max_gap_seconds", 30)
    c = customer(db, waweb_known_at=NOON)
    pdf = MediaFile(data=b"%PDF", mime="application/pdf", filename="Bill-B1.pdf")
    r = waweb.waweb_channel(db).send(c, "bill_document", [], "Your bill", media=pdf)
    assert r.ok and r.status == "sending" and r.message_id.startswith("waweb:")
    body = json.loads(route.calls[0].request.content)
    assert route.calls[0].request.headers["X-Waweb-Secret"] == "s" * 40
    assert body["to"] == "919800000001" and body["text"] == "Your bill" and body["ref"] == r.message_id
    assert (body["min_gap"], body["max_gap"], body["daily_cap"]) == (8, 30, 30)
    assert body["media_b64"] == "JVBERg==" and body["filename"] == "Bill-B1.pdf"


def test_sender_refusal_and_being_down_are_failures_not_crashes(sidecar, db):
    c = customer(db, waweb_known_at=NOON)
    sidecar.post("/send").mock(return_value=httpx.Response(503, json={"error": "not logged in: scan the QR code in Settings"}))
    r = waweb.waweb_channel(db).send(c, "t", [], "hi")
    assert not r.ok and r.error == "WhatsApp demo number: not logged in: scan the QR code in Settings"
    sidecar.post("/send").mock(side_effect=httpx.ConnectError("refused"))
    r = waweb.waweb_channel(db).send(c, "t", [], "hi")
    assert not r.ok and "isn't running" in r.error


def test_writes_to_anyone_unless_told_to_wait_for_them(sidecar, db):
    ch = waweb.waweb_channel(db)
    assert ch.unavailable_reason(db, customer(db, phone="919833333333")) is None  # off by default
    settings.set_value(db, "waweb_known_only", True)
    stranger = customer(db)
    assert ch.unavailable_reason(db, stranger) == waweb.NOT_KNOWN
    settings.set_value(db, "waweb_allow_phones", "919800000001")
    assert ch.unavailable_reason(db, stranger) is None
    settings.set_value(db, "waweb_allow_phones", "")
    settings.set_value(db, "waweb_known_only", False)
    assert ch.unavailable_reason(db, stranger) is None
    assert ch.unavailable_reason(db, customer(db, phone=None, owes=False)) == "no phone number"


def test_the_linked_phone_may_always_write_to_itself(sidecar, client, db):
    settings.set_value(db, "waweb_known_only", True)
    ch = waweb.waweb_channel(db)
    me = customer(db)  # 919800000001
    assert ch.unavailable_reason(db, me) == waweb.NOT_KNOWN and "Also allowed" in waweb.NOT_KNOWN
    secret = {"X-Waweb-Secret": "s" * 40}
    assert client.post("/webhooks/waweb", json={"type": "connection", "state": "open", "me": "919800000001"},
                       headers=secret).status_code == 200
    db.expire_all()
    assert settings.get(db, "waweb_me") == "919800000001"
    assert ch.unavailable_reason(db, db.get(Customer, me.id)) is None
    assert ch.unavailable_reason(db, customer(db, phone="919822222222")) == waweb.NOT_KNOWN  # others still wait
    client.post("/webhooks/waweb", json={"type": "connection", "state": "logged_out"}, headers=secret)
    db.expire_all()
    assert settings.get(db, "waweb_me") == ""


def test_daily_limit(sidecar, db):
    settings.set_value(db, "waweb_daily_cap", 2)
    c = customer(db, waweb_known_at=NOON)
    for i in range(2):
        db.add(Message(customer=c, run_date=NOON.date(), channel="waweb", status="sent", sent_at=clock.now()))
    db.commit()
    assert waweb.waweb_channel(db).unavailable_reason(db, c) == "today's limit of 2 messages is reached"


def test_strangers_fall_back_to_telegram(sidecar, db):
    class Tg:
        name = "telegram"
        def unavailable_reason(self, db, c): return None
        def send(self, c, *a, **k): return SendResult(ok=True, message_id="tg:1:1")

    c = customer(db, telegram_chat_id="1")
    msg = send_now(db, ChannelRouter({"waweb": waweb.waweb_channel(db), "telegram": Tg()}, db), c, now=NOON)
    assert msg.channel == "telegram" and msg.status == "sent"


def test_receipts_move_the_message_on_and_never_back(sidecar, db):
    sidecar.post("/send").mock(return_value=httpx.Response(202, json={"accepted": True}))
    c = customer(db, waweb_known_at=NOON)
    msg = send_now(db, ChannelRouter({"waweb": waweb.waweb_channel(db)}, db), c, now=NOON)
    assert msg.status == "sending" and msg.channel == "waweb"
    for status, expected in [("sent", "sent"), ("read", "read"), ("delivered", "read")]:
        handle_waweb(db, {"type": "status", "id": msg.provider_msg_id, "status": status})
        assert db.get(Message, msg.id).status == expected


def test_a_failed_handoff_is_retried_then_given_up(sidecar, db):
    c = customer(db, waweb_known_at=NOON)
    msg = Message(customer=c, run_date=NOON.date(), status="sending", channel="waweb", provider_msg_id="waweb:x", attempts=1)
    db.add(msg)
    db.commit()
    handle_waweb(db, {"type": "status", "id": "waweb:x", "status": "failed", "error": "919800000001 is not on WhatsApp"})
    assert (msg.status, msg.error) == ("queued", "919800000001 is not on WhatsApp")
    msg.status, msg.attempts = "sending", 3
    db.commit()
    handle_waweb(db, {"type": "status", "id": "waweb:x", "status": "failed"})
    assert msg.status == "failed"


def test_a_reply_marks_the_customer_known_and_stop_works(sidecar, db):
    c = customer(db)
    handle_waweb(db, {"type": "inbound", "from": "919800000001", "text": "hi", "id": "A1"})
    c = db.get(Customer, c.id)
    assert c.waweb_known_at is not None
    assert waweb.waweb_channel(db).unavailable_reason(db, c) is None
    handle_waweb(db, {"type": "inbound", "from": "919800000001", "text": "Stop", "id": "A2"})
    assert db.get(Customer, c.id).whatsapp_opt_in is False
    assert db.scalar(select(InboundMessage)) is None  # replies on the demo number are never kept


def test_chats_from_people_who_are_not_customers_are_ignored(sidecar, db):
    customer(db)
    handle_waweb(db, {"type": "inbound", "from": "919811111111", "text": "dinner at 8?", "id": "P1"})
    assert db.scalar(select(InboundMessage)) is None


def test_unconfirmed_handoffs_are_marked_failed(db):
    c = customer(db)
    db.add(Message(customer=c, run_date=NOON.date(), status="sending", channel="waweb", sent_at=NOON - timedelta(hours=1)))
    db.add(Message(customer=c, run_date=NOON.date(), status="sending", channel="waweb", sent_at=NOON - timedelta(minutes=5)))
    db.commit()
    give_up_on_stale_handoffs(db, NOON)
    assert sorted(m.status for m in db.scalars(select(Message))) == ["failed", "sending"]


def test_webhook_needs_the_shared_secret(sidecar, client, db):
    customer(db)
    event = {"type": "inbound", "from": "919800000001", "text": "hi", "id": "A"}
    assert client.post("/webhooks/waweb", json=event, headers={"X-Waweb-Secret": "wrong"}).status_code == 401
    assert db.scalar(select(Customer.waweb_known_at)) is None
    assert client.post("/webhooks/waweb", json=event, headers={"X-Waweb-Secret": "s" * 40}).status_code == 200
    db.expire_all()
    assert db.scalar(select(Customer.waweb_known_at)) is not None


def test_webhook_is_off_when_the_channel_is(client, monkeypatch):
    monkeypatch.setattr(config, "WAWEB_ENABLED", False)
    assert client.post("/webhooks/waweb", json={}).status_code == 404


# ---------- the sender's login, kept in the database online ----------

SECRET_HEADER = {"X-Waweb-Secret": "s" * 40}


def test_sender_login_is_kept_in_the_database(sidecar, client, db):
    from app.models import WawebState

    a, b = "a" * 64, "b" * 64
    assert client.post("/webhooks/waweb/state/set", json={"values": {a: "enc-1", b: "enc-2"}}, headers=SECRET_HEADER).status_code == 200
    got = client.post("/webhooks/waweb/state/get", json={"keys": [a, b, "c" * 64]}, headers=SECRET_HEADER).json()
    assert got == {"values": {a: "enc-1", b: "enc-2"}}
    # changed and deleted in one call
    client.post("/webhooks/waweb/state/set", json={"values": {a: "enc-3", b: None}}, headers=SECRET_HEADER)
    assert client.post("/webhooks/waweb/state/get", json={"keys": [a, b]}, headers=SECRET_HEADER).json() == {"values": {a: "enc-3"}}
    assert client.post("/webhooks/waweb/state/get", json={"keys": []}, headers=SECRET_HEADER).json() == {"values": {}}
    # logged out: everything goes
    assert client.post("/webhooks/waweb/state/clear", headers=SECRET_HEADER).status_code == 200
    db.expire_all()
    assert db.scalars(select(WawebState)).all() == []


def test_sender_login_needs_the_secret_and_sane_input(sidecar, client, monkeypatch):
    for path, body in (("get", {"keys": ["a"]}), ("set", {"values": {"a": "x"}}), ("clear", {})):
        assert client.post(f"/webhooks/waweb/state/{path}", json=body, headers={"X-Waweb-Secret": "wrong"}).status_code == 401
    bad = [("get", {"keys": "a"}), ("get", {"keys": ["a"] * 1001}), ("get", {"keys": ["x" * 65]}), ("get", {"keys": [1]}),
           ("set", {"values": ["a"]}), ("set", {"values": {"a": 5}}), ("set", {"values": {"a": "x" * (512 * 1024 + 1)}})]
    for path, body in bad:
        assert client.post(f"/webhooks/waweb/state/{path}", json=body, headers=SECRET_HEADER).status_code in (400, 413), body
    assert client.post("/webhooks/waweb/state/get", content=b"[1]", headers=SECRET_HEADER).status_code == 400
    monkeypatch.setattr(config, "WAWEB_ENABLED", False)
    assert client.post("/webhooks/waweb/state/get", json={"keys": []}, headers=SECRET_HEADER).status_code == 404


def test_sender_is_told_where_to_keep_its_login_and_reach_the_app(monkeypatch):
    from app.channels.waweb_process import sender_env

    monkeypatch.setattr(config, "WAWEB_STORE", "app")
    monkeypatch.setattr(config, "WAWEB_CALLBACK_URL", "http://127.0.0.1:10000")
    env = sender_env()
    assert env["WAWEB_STORE"] == "app" and env["APP_URL"] == "http://127.0.0.1:10000"


def test_settings_page_shows_the_qr_and_saves_limits(sidecar, logged_in, db):
    sidecar.get("/status").mock(return_value=httpx.Response(200, json={"state": "qr", "qr_data_url": "data:image/png;base64,QQ==", "me": None}))
    page = logged_in.get("/settings/channels").text
    assert "WhatsApp demo phone" in page and "data:image/png;base64,QQ==" in page and "Scan to link" in page
    r = logged_in.post("/settings/waweb", data={"csrf_token": logged_in.csrf, "daily_cap": "500", "min_gap": "1", "max_gap": "2",
                                                 "known_only": "true", "allow": "98000 00009"})
    assert r.status_code == 303
    assert (settings.get_int(db, "waweb_daily_cap"), settings.get_int(db, "waweb_min_gap_seconds"),
            settings.get_int(db, "waweb_max_gap_seconds")) == (100, 3, 3)
    assert settings.waweb_allow_phones(db) == {"919800000009"}
    assert logged_in.get("/waweb/status").json()["state"] == "qr"


def test_settings_page_when_the_sender_is_not_running(sidecar, logged_in):
    sidecar.get("/status").mock(side_effect=httpx.ConnectError("refused"))
    assert "Not running" in logged_in.get("/settings").text
