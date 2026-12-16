"""Live updates (app/routes/live.py): pages hear about sends, receipts and replies as they happen."""

from datetime import date

from app.models import Customer, InboundMessage, Message
from app.routes import live
from app.routes.webhooks import handle_waweb


def make(db):
    c = Customer(name="Sharma Store", shop_name="Sharma Store", phone="919800000001")
    db.add(c)
    db.commit()
    return c


def test_reports_each_status_change_once_and_new_replies(db):
    c = make(db)
    old = Message(customer=c, run_date=date.today(), status="sent", channel="meta")
    db.add(old)
    db.add(InboundMessage(customer_id=c.id, phone=c.phone, text="old reply"))
    db.commit()
    w = live.Watcher.start(db)
    assert w.changes() == []  # only what happens after the page opened

    m = Message(customer=c, run_date=date.today(), status="sending", channel="waweb", provider_msg_id="waweb:1")
    db.add(m)
    db.commit()
    first = w.changes()
    assert [(e["kind"], e["status"], e["channel_label"], e["customer"]) for e in first] == [
        ("message", "sending", "WhatsApp (demo number)", "Sharma Store")]
    assert w.changes() == []  # nothing new

    handle_waweb(db, {"type": "status", "id": "waweb:1", "status": "delivered"})
    handle_waweb(db, {"type": "inbound", "from": "919800000001", "text": "on the demo number", "id": "x"})  # not kept
    db.add(InboundMessage(customer_id=c.id, phone=c.phone, text="paid today", channel="meta"))  # a Meta reply
    db.commit()
    events = w.changes()
    assert [e["kind"] for e in events] == ["message", "reply"]
    assert events[0]["status_label"] == "Delivered"
    assert events[1]["text"] == "paid today"


def test_stream_needs_login(client):
    assert client.get("/events/stream").status_code in (303, 401)


def test_stream_sends_events(logged_in, monkeypatch):
    monkeypatch.setattr(live, "STREAM_SECONDS", 0.2)
    monkeypatch.setattr(live, "POLL_SECONDS", 0.05)
    r = logged_in.get("/events/stream")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    assert r.text.startswith("retry: 3000") and ": ok" in r.text


def test_pages_mark_their_live_parts(logged_in, db):
    from decimal import Decimal

    from app.models import Invoice

    c = make(db)
    db.add(Invoice(customer=c, invoice_no="B1", invoice_date=date(2026, 11, 1), due_date=date(2026, 11, 5), amount=Decimal(500)))
    db.commit()
    assert 'id="live-needs" data-live' in logged_in.get("/").text
    assert 'id="live-sent" data-live' in logged_in.get("/messages").text
    page = logged_in.get(f"/customers/{c.id}").text
    assert 'id="live-summary" data-live' in page and "/static/live.js" in page
    page = logged_in.get(f"/customers/{c.id}/messages").text
    assert 'id="live-upcoming" data-live' in page and 'id="live-sent" data-live' in page
    assert "Run the scheduler now" in logged_in.get("/").text
