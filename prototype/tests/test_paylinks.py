"""Pay links: Razorpay Payment Links (test mode, mocked here) and the app's own UPI pay page."""

import hashlib
import hmac
import json
from datetime import date, timedelta
from decimal import Decimal

import httpx
import pytest
import respx

from app import business, clock, config, entry, paylinks, settings
from app.jobs import run_tick
from app.models import Message, PayLink, Receipt
from app.reminders.engine import send_now
from app.whatsapp.provider import DryRunProvider, get_provider

API = paylinks.API


@pytest.fixture
def rzp(monkeypatch):
    monkeypatch.setattr(config, "RAZORPAY_KEY_ID", "rzp_test_abc")
    monkeypatch.setattr(config, "RAZORPAY_KEY_SECRET", "secret")
    monkeypatch.setattr(config, "RAZORPAY_WEBHOOK_SECRET", "hook-secret")
    with respx.mock(base_url=API, assert_all_called=False) as mock:
        made = []

        def create(request):
            body = json.loads(request.content)
            made.append(body)
            n = len(made)
            return httpx.Response(200, json={"id": f"plink_{n}", "short_url": f"https://rzp.io/i/t{n}", "status": "created",
                                             "amount": body["amount"], "amount_paid": 0, "reference_id": body["reference_id"]})

        mock.post("/payment_links").mock(side_effect=create)
        mock.made = made
        yield mock


def _paid(mock, plink, paise, payments=(), status="paid"):
    mock.get(f"/payment_links/{plink}").mock(return_value=httpx.Response(200, json={
        "id": plink, "status": status, "amount_paid": paise,
        "payments": [{"payment_id": p, "amount": a, "status": "captured", "method": "upi"} for p, a in payments] or None}))


def _customer(db):
    c = entry.new_customer(db, "Verma Dairy", phone="9876543210")
    old = entry.add_bill(db, c, "H-1", date(2026, 11, 1), date(2026, 11, 10), Decimal(1000))
    new = entry.add_bill(db, c, "H-2", date(2026, 11, 20), date(2026, 11, 30), Decimal(500))
    return c, old, new


def test_a_link_is_made_when_sent_and_reused_for_the_same_amount(db, rzp):
    c, _, _ = _customer(db)
    first = send_now(db, get_provider(db), c)
    assert "https://rzp.io/i/t1" in first.message_preview
    body = rzp.made[0]
    assert body["amount"] == 150000 and body["currency"] == "INR" and body["notify"] == {"sms": False, "email": False}
    assert body["callback_url"].endswith("/pay/return") and body["callback_method"] == "get"
    assert body["customer"]["contact"] == "+919876543210" and len(body["reference_id"]) <= 40
    second = send_now(db, get_provider(db), c, now=clock.now() + timedelta(minutes=3))  # past the repeat guard
    assert "https://rzp.io/i/t1" in second.message_preview and len(rzp.made) == 1  # test mode allows few links
    link = db.query(PayLink).one()
    assert (link.external_id, link.amount, link.message_id) == ("plink_1", Decimal(1500), first.id)


def test_live_keys_are_never_used(db, monkeypatch):
    monkeypatch.setattr(config, "RAZORPAY_KEY_ID", "rzp_live_abc")
    monkeypatch.setattr(config, "RAZORPAY_KEY_SECRET", "secret")
    assert not config.razorpay_on()
    c, _, _ = _customer(db)
    business.save(db, "Gupta Traders", "gupta@ybl", "", "")
    with respx.mock(base_url=API, assert_all_called=False) as mock:
        route = mock.post("/payment_links")
        msg = send_now(db, get_provider(db), c)
        assert not route.called
    assert f"{config.APP_URL}/pay/" in msg.message_preview and db.query(PayLink).one().provider == "upi"


def test_razorpay_down_falls_back_to_the_upi_page(db, monkeypatch):
    monkeypatch.setattr(config, "RAZORPAY_KEY_ID", "rzp_test_abc")
    monkeypatch.setattr(config, "RAZORPAY_KEY_SECRET", "secret")
    c, _, _ = _customer(db)
    business.save(db, "Gupta Traders", "gupta@ybl", "", "")
    with respx.mock(base_url=API) as mock:
        mock.post("/payment_links").mock(return_value=httpx.Response(500, json={"error": {"description": "down"}}))
        msg = send_now(db, get_provider(db), c)
    assert msg.status == "dryrun" and f"{config.APP_URL}/pay/" in msg.message_preview


def test_a_paid_link_is_recorded_once_oldest_bill_first(db, rzp):
    c, old, new = _customer(db)
    send_now(db, get_provider(db), c)
    link = db.query(PayLink).one()
    _paid(rzp, "plink_1", 120000, [("pay_A", 120000)], status="paid")
    got = paylinks.check(db, link)
    assert got.recorded == Decimal(1200)
    rec = db.query(Receipt).one()
    assert (rec.amount, rec.mode) == (Decimal(1200), "upi") and rec.note == "Paid by pay link · pay_A"
    db.refresh(old), db.refresh(new)
    assert old.status == "paid" and new.amount_paid == Decimal(200)
    assert link.status == "paid" and link.amount_recorded == Decimal(1200) and link.paid_at is not None
    assert paylinks.check(db, link).recorded == 0 and db.query(Receipt).count() == 1  # never twice


def test_part_paid_then_paid_records_only_the_difference(db, rzp):
    c, _, _ = _customer(db)
    send_now(db, get_provider(db), c)
    link = db.query(PayLink).one()
    _paid(rzp, "plink_1", 50000, [("pay_A", 50000)], status="partially_paid")
    assert paylinks.check(db, link).recorded == Decimal(500)
    _paid(rzp, "plink_1", 150000, [("pay_A", 50000), ("pay_B", 100000)])
    assert paylinks.check(db, link).recorded == Decimal(1000)
    assert [r.amount for r in db.query(Receipt).order_by(Receipt.id)] == [Decimal(500), Decimal(1000)]
    assert db.query(Receipt).order_by(Receipt.id.desc()).first().note.endswith("pay_B")
    assert link.payment_ids == "pay_A,pay_B"


def test_ticks_record_link_payments_even_while_paused(db, rzp):
    c, _, _ = _customer(db)
    send_now(db, get_provider(db), c)
    settings.set_value(db, "sending_paused", True)
    _paid(rzp, "plink_1", 150000, [("pay_A", 150000)])
    result = run_tick(db, DryRunProvider(), now=clock.now())
    assert result["reminders"] == "paused" and result["paid_by_link"] == "1500.00"
    assert db.query(Receipt).one().amount == Decimal(1500)


def test_receipt_for_link_payments_only_when_switched_on(db, rzp):
    c, _, _ = _customer(db)
    send_now(db, get_provider(db), c)
    _paid(rzp, "plink_1", 50000, [("pay_A", 50000)], status="partially_paid")
    paylinks.check(db, db.query(PayLink).one())
    assert not db.query(Message).filter_by(kind="receipt").count()
    settings.set_value(db, "receipt_for_link_payments", True)
    _paid(rzp, "plink_1", 100000, [("pay_A", 50000), ("pay_B", 50000)], status="partially_paid")
    paylinks.check(db, db.query(PayLink).one())
    m = db.query(Message).filter_by(kind="receipt").one()
    assert "Rs. 500 " in m.message_preview and "Balance still due: Rs. 500" in m.message_preview


def test_webhook_needs_the_right_signature(client, db, rzp):
    c, _, _ = _customer(db)
    send_now(db, get_provider(db), c)
    _paid(rzp, "plink_1", 150000, [("pay_A", 150000)])
    body = json.dumps({"event": "payment_link.paid", "payload": {"payment_link": {"entity": {"id": "plink_1"}}}}).encode()
    r = client.post("/webhooks/razorpay", content=body, headers={"x-razorpay-signature": "nope"})
    assert r.status_code == 401 and db.query(Receipt).count() == 0
    good = hmac.new(b"hook-secret", body, hashlib.sha256).hexdigest()
    r = client.post("/webhooks/razorpay", content=body, headers={"x-razorpay-signature": good})
    assert r.status_code == 200 and db.query(Receipt).one().amount == Decimal(1500)


def test_coming_back_from_razorpay_records_and_thanks(client, db, rzp):
    c, _, _ = _customer(db)
    send_now(db, get_provider(db), c)
    _paid(rzp, "plink_1", 150000, [("pay_A", 150000)])
    r = client.get("/pay/return?razorpay_payment_link_id=plink_1&razorpay_payment_link_status=paid")
    assert r.status_code == 200 and "Thank you!" in r.text and "1,500" in r.text
    assert db.query(Receipt).count() == 1
    assert "If you paid" in client.get("/pay/return?razorpay_payment_link_id=plink_unknown").text


def test_own_upi_page_works_without_logging_in(client, db):
    c, _, _ = _customer(db)
    business.save(db, "Gupta Traders", "gupta@ybl", "98765 43210", "")
    send_now(db, get_provider(db), c)
    link = db.query(PayLink).one()
    page = client.get(f"/pay/{link.token}")
    assert page.status_code == 200 and "₹1,500" in page.text and "gupta@ybl" in page.text
    assert "upi://pay?pa=gupta%40ybl" in page.text and "am=1500.00" in page.text and "data:image/png;base64," in page.text
    assert client.get("/pay/not-a-token").status_code == 404


def test_payments_page_shows_links_and_checks_them(logged_in, db, rzp):
    c, _, _ = _customer(db)
    send_now(db, get_provider(db), c)
    _paid(rzp, "plink_1", 150000, [("pay_A", 150000)])
    page = logged_in.get(f"/customers/{c.id}/payments").text  # opening the page checks the links
    assert "https://rzp.io/i/t1" in page and "Pay link" in page and db.query(Receipt).count() == 1
    r = logged_in.post(f"/customers/{c.id}/payments/check", data={"csrf_token": logged_in.csrf})
    assert r.status_code == 303 and db.query(Receipt).count() == 1
    m = db.query(Message).filter_by(kind="manual").one()
    assert "https://rzp.io/i/t1" in logged_in.get(f"/messages/{m.id}").text
