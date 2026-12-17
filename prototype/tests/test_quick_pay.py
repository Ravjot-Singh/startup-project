"""Quick 'paid in full' / 'part paid' on a bill, the oldest-first split, and the optional payment receipt."""

from datetime import date
from decimal import Decimal

from app import business, clock, entry, payments
from app.models import CustomerEvent, Message, Receipt
from app.reminders import followups
from app.reminders.engine import receipt_params


def post(client, url, **fields):
    return client.post(url, data={"csrf_token": client.csrf, **fields})


def _setup(db, phone="9876543210"):
    c = entry.new_customer(db, "Verma Dairy", phone=phone)
    old = entry.add_bill(db, c, "H-1", date(2026, 11, 1), date(2026, 11, 10), Decimal(1000))
    new = entry.add_bill(db, c, "H-2", date(2026, 11, 20), date(2026, 11, 30), Decimal(500))
    return c, old, new


def test_paid_in_full_records_against_that_bill_only(logged_in, db):
    c, old, new = _setup(db)
    page = logged_in.get(f"/customers/{c.id}/bills").text
    assert f'action="/invoices/{new.id}/paid"' in page and "Paid in full · ₹500" in page
    r = post(logged_in, f"/invoices/{new.id}/paid", how="full", mode="upi", amount="", received_on="")
    assert r.status_code == 303 and r.headers["location"] == f"/customers/{c.id}/bills"
    db.refresh(new), db.refresh(old)
    assert new.status == "paid" and old.amount_paid == 0
    rec = db.query(Receipt).one()
    assert (rec.amount, rec.mode, [p.invoice_id for p in rec.payments]) == (Decimal(500), "upi", [new.id])
    assert db.query(Message).count() == 0  # no receipt unless ticked


def test_part_paid_and_its_limits(logged_in, db):
    c, old, _ = _setup(db)
    r = post(logged_in, f"/invoices/{old.id}/paid", how="part", amount="300", mode="cash", received_on="2026-11-15")
    assert r.status_code == 303
    db.refresh(old)
    assert old.status == "partial" and old.balance == Decimal(700)
    assert db.query(Receipt).one().received_on == date(2026, 11, 15)
    r = post(logged_in, f"/invoices/{old.id}/paid", how="part", amount="900", mode="cash", received_on="")
    assert "only has" in logged_in.get(r.headers["location"]).text and db.query(Receipt).count() == 1
    r = post(logged_in, f"/invoices/{old.id}/paid", how="part", amount="", mode="cash", received_on="")
    assert "error=" not in r.headers["location"] and "Enter the amount received" in logged_in.get(r.headers["location"]).text


def test_receipt_goes_only_when_ticked(logged_in, db):
    c, old, new = _setup(db)
    post(logged_in, f"/invoices/{old.id}/paid", how="part", amount="400", mode="cash", received_on="", send_receipt="true")
    m = db.query(Message).one()
    assert m.kind == "receipt" and m.status == "dryrun" and m.amount_override == Decimal(400)
    assert "received your payment of Rs. 400" in m.message_preview and "Balance still due: Rs. 1,100" in m.message_preview
    page = logged_in.get(f"/customers/{c.id}/payments").text
    assert 'name="send_receipt"' in page


def test_record_payment_form_can_send_a_receipt(logged_in, db):
    c, old, new = _setup(db)
    r = post(logged_in, f"/customers/{c.id}/payments", amount="1500", received_on=clock.today().isoformat(), mode="upi",
             note="", send_receipt="true", **{f"alloc_{old.id}": "1000", f"alloc_{new.id}": "500"})
    assert r.status_code == 303
    m = db.query(Message).one()
    assert m.kind == "receipt" and "Nothing more is due." in m.message_preview


def test_receipt_text_with_and_without_a_balance(db):
    c, old, new = _setup(db)
    business.save(db, "Gupta Traders", "gupta@ybl", "", "")
    params = receipt_params(db, c, Decimal(200), date(2026, 12, 1))
    assert params[:4] == ["Verma Dairy", "Gupta Traders", "200", "01-Dec-2026"]
    assert params[4] == "Balance still due: Rs. 1,500. Pay via UPI: (a pay link, made when it is sent)"
    payments.record_payment(db, c, Decimal(1500), date(2026, 12, 1), "cash", None, {old.id: Decimal(1000), new.id: Decimal(500)})
    assert receipt_params(db, c, Decimal(1500), date(2026, 12, 1))[4] == "Nothing more is due."


def test_oldest_first_split(db):
    c, old, new = _setup(db)
    assert payments.oldest_first(db, c, Decimal(1200)) == {old.id: Decimal(1000), new.id: Decimal(200)}
    assert payments.oldest_first(db, c, Decimal(2000)) == {old.id: Decimal(1000), new.id: Decimal(500)}
    old.status = "disputed"
    db.commit()
    assert payments.oldest_first(db, c, Decimal(300)) == {new.id: Decimal(300)}


def test_no_thank_you_right_after_a_receipt_that_cleared_everything(logged_in, db):
    c, old, new = _setup(db)
    post(logged_in, f"/invoices/{old.id}/paid", how="full", mode="cash", amount="", received_on="")
    post(logged_in, f"/invoices/{new.id}/paid", how="full", mode="cash", amount="", received_on="", send_receipt="true")
    assert db.query(CustomerEvent).count() == 1
    thanks, _ = followups.process_fully_paid(db, clock.now())
    assert thanks == 0 and not db.query(Message).filter_by(kind="thanks").count()
