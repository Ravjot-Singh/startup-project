"""Phase 1 of docs/security-review.md: money and data safety.

Busy uploads that would mark many bills paid wait for the owner (and can be undone), an upload never moves a
bill to another customer or overwrites a phone number, bill PDFs only attach to an exact bill, a payment or a
message is never recorded or sent twice by a double tap, and one bad pay link doesn't stop the others."""

from datetime import date, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from app import bills, entry, paylinks, payments
from app.importers.outstanding import (
    BatchError,
    confirm_missing_paid,
    import_customers,
    import_outstanding,
    marked_paid_bills,
    undo_missing_paid,
)
from app.models import PAID_AUTO, PAID_CONFIRMED, PAID_HELD, PAID_UNDONE, Customer, Invoice, Message, Receipt
from app.reminders import followups
from app.reminders.engine import ScheduleError, claim, send_bill_now, send_now, send_one
from app.routes.webhooks import handle_waweb
from app.whatsapp.provider import DryRunProvider, SendResult
from tests.conftest import csrf_from
from tests.test_paylinks import _paid, rzp  # noqa: F401  (pytest fixture)

TODAY = date(2026, 11, 10)
NOW = datetime(2026, 11, 10, 12, 0)

HEADER = "Bill No,Party Name,Bill Date,Bill Amount,Pending Amount,Mobile\n"
DAY1 = HEADER + "".join(
    f"INV10{i},{party},0{i}-10-2026,1000,1000,{phone}\n"
    for i, (party, phone) in enumerate([
        ("Sharma General Store", "9876543210"), ("Sharma General Store", ""), ("Gupta Kirana", "9812345678"),
        ("Gupta Kirana", ""), ("Verma Dairy", "9811111111"), ("Verma Dairy", ""), ("Bakery", "9822222222"),
        ("Bakery", ""),
    ], start=1)
)


def _status(db, no):
    return db.scalar(select(Invoice).where(Invoice.invoice_no == no)).status


def _owed(db):
    return sum((i.balance for i in db.scalars(select(Invoice)).all()), Decimal(0))


# ---------- missing bills: held for a check, confirmed, undone ----------

def test_one_unreadable_row_holds_the_mark_paid_step(db):
    import_outstanding(db, "day1.csv", DAY1.encode(), today=TODAY)
    day2 = HEADER + "INV101,Sharma General Store,01-10-2026,1000,1000,\nINV999,Bad Row,not-a-date,100,100,\n"
    res = import_outstanding(db, "day2.csv", day2.encode(), today=TODAY)
    assert res.batch.rows_failed == 1
    assert (res.batch.paid_state, res.batch.held_paid, res.batch.marked_paid) == (PAID_HELD, 7, 0)
    assert _owed(db) == Decimal(8000)  # nothing marked paid yet


def test_too_many_missing_bills_wait_for_the_owner_but_a_few_do_not(db):
    import_outstanding(db, "day1.csv", DAY1.encode(), today=TODAY)
    one_bill = HEADER + "INV101,Sharma General Store,01-10-2026,1000,1000,\n"
    res = import_outstanding(db, "one-party.csv", one_bill.encode(), today=TODAY)
    assert res.batch.paid_state == PAID_HELD and _status(db, "INV108") == "open"

    # a normal day: two bills paid out of eight
    six = HEADER + "".join(line + "\n" for line in DAY1.splitlines()[1:7])
    res = import_outstanding(db, "day3.csv", six.encode(), today=TODAY)
    assert (res.batch.paid_state, res.batch.marked_paid) == (PAID_AUTO, 2)
    assert _status(db, "INV107") == "paid" and _status(db, "INV106") == "open"


def test_confirm_then_undo_puts_bills_back_and_stops_thank_yous(db):
    import_outstanding(db, "day1.csv", DAY1.encode(), today=TODAY)
    res = import_outstanding(db, "day2.csv", (HEADER + "INV101,Sharma General Store,01-10-2026,1000,1000,\n").encode(),
                             today=TODAY)
    batch = res.batch
    assert confirm_missing_paid(db, batch, today=TODAY) == 7
    assert batch.paid_state == PAID_CONFIRMED and _owed(db) == Decimal(1000)
    assert len(marked_paid_bills(db, batch)) == 7
    with pytest.raises(BatchError):
        confirm_missing_paid(db, batch, today=TODAY)  # not twice

    followups.process_fully_paid(db, NOW)  # three customers fully paid: thank-yous and catalogue invites are queued
    thanks = db.scalars(select(Message).where(Message.kind == "thanks")).all()
    assert len(thanks) == 3

    done = undo_missing_paid(db, batch, NOW)
    assert (done.bills, done.thanks_cancelled, done.thanks_already_sent) == (7, 6, 0)  # 3 thank-yous + 3 invites
    assert batch.paid_state == PAID_UNDONE and _owed(db) == Decimal(8000)
    assert {_status(db, f"INV10{i}") for i in range(1, 9)} == {"open"}
    assert all(m.status == "cancelled" for m in thanks)
    assert db.scalar(select(Receipt.id).where(Receipt.note.like("Not in the Busy upload%"))) is None


def test_only_the_latest_upload_can_be_undone(db):
    import_outstanding(db, "day1.csv", DAY1.encode(), today=TODAY)
    six = HEADER + "".join(line + "\n" for line in DAY1.splitlines()[1:7])
    first = import_outstanding(db, "day2.csv", six.encode(), today=TODAY).batch
    assert first.paid_state == PAID_AUTO
    import_outstanding(db, "day3.csv", six.encode(), today=TODAY)
    with pytest.raises(BatchError, match="newer"):
        undo_missing_paid(db, first, NOW)
    assert _status(db, "INV107") == "paid"


# ---------- an upload doesn't move bills or overwrite phone numbers ----------

def test_a_bill_is_never_moved_to_another_customer(db):
    import_outstanding(db, "day1.csv", DAY1.encode(), today=TODAY)
    sharma = db.scalar(select(Customer).where(Customer.name == "Sharma General Store"))
    moved = HEADER + "INV101,Gupta Kirana,01-10-2026,1000,400,\n"
    res = import_outstanding(db, "moved.csv", moved.encode(), full_outstanding_report=False, today=TODAY)
    assert res.batch.rows_failed == 1 and "Sharma General Store's in the app" in res.errors[0]
    inv = db.scalar(select(Invoice).where(Invoice.invoice_no == "INV101"))
    assert inv.customer_id == sharma.id and inv.balance == Decimal(1000)


def test_a_file_fills_an_empty_phone_but_never_overwrites_one(db):
    import_outstanding(db, "day1.csv", DAY1.encode(), today=TODAY)
    sharma = db.scalar(select(Customer).where(Customer.name == "Sharma General Store"))
    sharma.phone = "919999999999"  # the owner corrected it in the app
    db.commit()
    parties = "Party Name,Mobile\nSharma General Store,9876543210\nNew Shop,9800000000\n"
    res = import_customers(db, "parties.csv", parties.encode())
    assert sharma.phone == "919999999999"
    assert res.phone_conflicts == [("Sharma General Store", "919876543210", "919999999999")]
    assert db.scalar(select(Customer).where(Customer.name == "New Shop")).phone == "919800000000"


# ---------- bill PDFs only attach to an exact bill ----------

def _bills(db, *numbers):
    c = entry.new_customer(db, "PDF Shop", phone="9876500000")
    return {n: entry.add_bill(db, c, n, date(2026, 11, 1), date(2026, 11, 15), Decimal(100)) for n in numbers}


def test_pdf_names_match_whole_numbers_only(db):
    b = _bills(db, "1001", "2", "26", "1002")
    found = lambda name: bills.find_bill_for_file(name, list(b.values()))  # noqa: E731
    assert found("1001.pdf")[0] is b["1001"]
    assert found("Sales Bill 1001 Sharma.pdf")[0] is b["1001"]
    assert found("1001-26.pdf")[0] is b["1001"]          # not bill 26
    assert found("Bill 1001 copy 2.pdf")[0] is b["1001"]  # not bill 2
    assert found("2.pdf")[0] is b["2"]                    # a short number is fine as the whole name
    inv, why = found("1001 and 1002.pdf")
    assert inv is None and "more than one bill" in why
    inv, why = found("Bill 2 copy.pdf")
    assert inv is None and "short" in why


# ---------- a payment is never recorded twice ----------

def test_a_double_tap_does_not_record_a_payment_twice(db):
    c = entry.new_customer(db, "Tap Shop", phone="9876511111")
    a = entry.add_bill(db, c, "T-1", date(2026, 11, 1), date(2026, 11, 15), Decimal(500))
    b = entry.add_bill(db, c, "T-2", date(2026, 11, 2), date(2026, 11, 16), Decimal(500))
    payments.record_payment(db, c, Decimal(500), TODAY, allocations={a.id: Decimal(500)})
    with pytest.raises(payments.PaymentError, match="a moment ago"):
        payments.record_payment(db, c, Decimal(500), TODAY, allocations={a.id: Decimal(500)})
    payments.record_payment(db, c, Decimal(500), TODAY, allocations={b.id: Decimal(500)})  # other bill: fine
    assert db.query(Receipt).count() == 2 and a.amount_paid == Decimal(500) and b.amount_paid == Decimal(500)


def test_a_bill_is_never_paid_past_its_amount(db):
    c = entry.new_customer(db, "Race Shop", phone="9876522222")
    inv = entry.add_bill(db, c, "R-1", date(2026, 11, 1), date(2026, 11, 15), Decimal(500))
    payments.record_payment(db, c, Decimal(500), TODAY, allocations={inv.id: Decimal(500)})
    # a second tab still showing ₹500 owing, paid by another way
    with pytest.raises(payments.PaymentError):
        payments.record_payment(db, c, Decimal(500), TODAY, mode="upi", allocations={inv.id: Decimal(500)},
                                check_duplicate=False)
    db.refresh(inv)
    assert inv.amount_paid == Decimal(500) and db.query(Receipt).count() == 1


# ---------- a message is never sent twice ----------

def test_send_now_and_send_bill_refuse_a_repeat_for_two_minutes(db):
    c = entry.new_customer(db, "Repeat Shop", phone="9876533333")
    inv = entry.add_bill(db, c, "S-1", date(2026, 10, 1), date(2026, 10, 15), Decimal(700))
    p = DryRunProvider()
    assert send_now(db, p, c, now=NOW).is_sent
    with pytest.raises(ScheduleError):
        send_now(db, p, c, now=NOW + timedelta(seconds=30))
    assert send_now(db, p, c, now=NOW + timedelta(minutes=3)).is_sent
    assert send_bill_now(db, p, inv, now=NOW).is_sent  # a different kind of message: fine
    with pytest.raises(ScheduleError):
        send_bill_now(db, p, inv, now=NOW + timedelta(seconds=10))
    assert len(p.sent) == 3


def test_a_failed_send_can_be_repeated_straight_away(db):
    class Down:
        name = "down"

        def send_template(self, to, template, params, media=None):
            return SendResult(ok=False, error="network down", status="failed")

    c = entry.new_customer(db, "Retry Shop", phone="9876544444")
    entry.add_bill(db, c, "F-1", date(2026, 10, 1), date(2026, 10, 15), Decimal(700))
    first = send_now(db, Down(), c, now=NOW)
    assert first.status == "queued"  # waiting for a retry: so a second press is refused...
    with pytest.raises(ScheduleError):
        send_now(db, DryRunProvider(), c, now=NOW)
    first.status = "failed"  # ...but once it has failed, the owner can try again
    db.commit()
    assert send_now(db, DryRunProvider(), c, now=NOW).is_sent


def test_a_message_another_sender_took_is_not_sent_again(db):
    c = entry.new_customer(db, "Claim Shop", phone="9876555555")
    entry.add_bill(db, c, "C-1", date(2026, 10, 1), date(2026, 10, 15), Decimal(700))
    msg = Message(customer=c, kind="one_off", run_date=TODAY, scheduled_for=NOW, status="queued")
    db.add(msg)
    db.commit()
    stale = msg.attempts
    assert claim(db, msg)  # the other sender
    msg.attempts = stale   # this sender still has the old copy
    p = DryRunProvider()
    assert send_one(db, p, msg, NOW) == "taken" and p.sent == []


def test_skipped_messages_do_not_count_as_tries(db):
    c = entry.new_customer(db, "Opted Out", phone="9876566666")
    entry.add_bill(db, c, "O-1", date(2026, 10, 1), date(2026, 10, 15), Decimal(700))
    c.whatsapp_opt_in = False
    db.commit()
    msg = send_now(db, DryRunProvider(), c, now=NOW)
    assert msg.status == "skipped" and msg.attempts == 0


def test_a_late_failed_report_does_not_queue_a_sent_message_again(db):
    c = entry.new_customer(db, "Late Shop", phone="9876577777")
    for status, after in (("delivered", "delivered"), ("sending", "queued")):
        msg = Message(customer=c, kind="manual", run_date=TODAY, status=status, provider_msg_id=f"wa-{status}",
                      attempts=1)
        db.add(msg)
        db.commit()
        handle_waweb(db, {"type": "status", "id": f"wa-{status}", "status": "failed", "error": "boom"})
        db.commit()
        assert msg.status == after


# ---------- pay links: one bad link doesn't stop the others ----------

def _two_links(db):
    from app.whatsapp.provider import get_provider

    for i, name in enumerate(("Link One", "Link Two")):
        c = entry.new_customer(db, name, phone=f"98765{i}0000")
        entry.add_bill(db, c, f"L-{i}", date(2026, 11, 1), date(2026, 11, 10), Decimal(1000))
        send_now(db, get_provider(db), c)


def test_one_bad_pay_link_does_not_stop_the_others(db, rzp):  # noqa: F811
    _two_links(db)
    rzp.get("/payment_links/plink_1").mock(return_value=httpx.Response(400, json={"error": {"description": "gone"}}))
    _paid(rzp, "plink_2", 100000, [("pay_B", 100000)])
    assert paylinks.check_open(db) == Decimal(1000)


def test_razorpay_down_stops_the_round_until_next_time(db, rzp):  # noqa: F811
    _two_links(db)
    rzp.get("/payment_links/plink_1").mock(return_value=httpx.Response(503))
    second = rzp.get("/payment_links/plink_2").mock(return_value=httpx.Response(200, json={}))
    assert paylinks.check_open(db) == Decimal(0) and not second.called


# ---------- the upload check page ----------

def test_upload_page_shows_the_held_list_and_confirm_and_undo_work(logged_in, db):
    import_outstanding(db, "day1.csv", DAY1.encode(), today=TODAY)
    batch = import_outstanding(db, "day2.csv", (HEADER + "INV101,Sharma General Store,01-10-2026,1000,1000,\n").encode(),
                               today=TODAY).batch
    page = logged_in.get(f"/import/{batch.id}")
    assert page.status_code == 200 and "INV108" in page.text and "mark these 7" in page.text.lower()
    token = csrf_from(page.text)
    r = logged_in.post(f"/import/{batch.id}/mark-paid", data={"csrf_token": token}, follow_redirects=False)
    assert r.status_code == 303 and batch.paid_state == PAID_CONFIRMED and _owed(db) == Decimal(1000)
    r = logged_in.post(f"/import/{batch.id}/undo-paid", data={"csrf_token": token}, follow_redirects=False)
    assert r.status_code == 303 and batch.paid_state == PAID_UNDONE and _owed(db) == Decimal(8000)
    assert logged_in.get("/import/99999").status_code == 404
