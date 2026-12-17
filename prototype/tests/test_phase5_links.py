"""Phase 5 of docs/security-review.md: pay links that ask for too much close, pages that call Razorpay are
throttled, the pay page shows no customer name, and notes never travel in the address."""

from datetime import date, timedelta
from decimal import Decimal

import httpx

from app import business, clock, entry, paylinks, payments
from app.models import PayLink
from app.reminders.engine import send_now
from app.routes import pages
from app.whatsapp.provider import get_provider
from tests.test_paylinks import _customer, _paid, rzp  # noqa: F401  (pytest fixture)


def _upi_link(db):
    business.save(db, "Gupta Traders", "gupta@ybl", "", "")
    c, old, new = _customer(db)
    send_now(db, get_provider(db), c)
    return c, old, new, db.query(PayLink).one()


def test_an_own_pay_page_closes_when_it_asks_for_too_much(db):
    c, old, new, link = _upi_link(db)
    assert link.provider == "upi" and link.amount == Decimal(1500)
    assert paylinks.close_outdated(db) == 0  # still owed
    payments.record_payment(db, c, Decimal(1000), clock.today(), allocations={old.id: Decimal(1000)})
    assert paylinks.close_outdated(db) == 1 and link.status == "cancelled"


def test_the_own_pay_page_closes_after_30_days_and_shows_no_name(client, db):
    c, _, _, link = _upi_link(db)
    page = client.get(f"/pay/{link.token}").text
    assert "1,500" in page and c.display_name not in page
    link.created_at = clock.now() - timedelta(days=paylinks.PAGE_DAYS + 1)
    db.commit()
    page = client.get(f"/pay/{link.token}").text
    assert "This link has closed" in page and "upi://" not in page


def test_a_razorpay_link_asking_too_much_is_cancelled_there_first(db, rzp):  # noqa: F811
    c, old, new = _customer(db)
    send_now(db, get_provider(db), c)
    link = db.query(PayLink).one()
    _paid(rzp, "plink_1", 0, status="created")
    payments.record_payment(db, c, Decimal(1000), clock.today(), allocations={old.id: Decimal(1000)})
    cancel = rzp.post("/payment_links/plink_1/cancel").mock(return_value=httpx.Response(200, json={"status": "cancelled"}))
    assert paylinks.close_outdated(db) == 1 and cancel.called and link.status == "cancelled"


def test_a_razorpay_link_stays_open_here_if_razorpay_wont_cancel_it(db, rzp):  # noqa: F811
    c, old, new = _customer(db)
    send_now(db, get_provider(db), c)
    link = db.query(PayLink).one()
    _paid(rzp, "plink_1", 0, status="created")
    payments.record_payment(db, c, Decimal(1000), clock.today(), allocations={old.id: Decimal(1000)})
    rzp.post("/payment_links/plink_1/cancel").mock(return_value=httpx.Response(503))
    assert paylinks.close_outdated(db) == 0
    db.refresh(link)
    assert link.status == "created"  # still checked every tick, so a payment on it is still recorded


def test_coming_back_from_razorpay_asks_at_most_every_30_seconds(client, db, rzp):  # noqa: F811
    c, _, _ = _customer(db)
    send_now(db, get_provider(db), c)
    route = rzp.get("/payment_links/plink_1").mock(return_value=httpx.Response(200, json={
        "id": "plink_1", "status": "created", "amount_paid": 0, "payments": None}))
    for _ in range(3):
        client.get("/pay/return?razorpay_payment_link_id=plink_1")
    assert route.call_count == 1


def test_the_payments_page_asks_razorpay_at_most_once_a_minute(logged_in, db, rzp):  # noqa: F811
    c, _, _ = _customer(db)
    send_now(db, get_provider(db), c)
    route = rzp.get("/payment_links/plink_1").mock(return_value=httpx.Response(200, json={
        "id": "plink_1", "status": "created", "amount_paid": 0, "payments": None}))
    for _ in range(3):
        assert logged_in.get(f"/customers/{c.id}/payments").status_code == 200
    assert route.call_count == 1


def test_long_notes_are_shortened_so_the_login_survives(logged_in, db):
    c = entry.new_customer(db, "Note Shop", phone="9876500006")
    inv = entry.add_bill(db, c, "N-1", date(2026, 11, 1), date(2026, 11, 15), Decimal(100))
    r = logged_in.post(f"/invoices/{inv.id}/paid", data={"how": "part", "amount": "9" * 3000, "csrf_token": logged_in.csrf})
    assert r.status_code == 303 and "error" not in r.headers["location"]
    assert logged_in.get(r.headers["location"]).status_code == 200  # still logged in


def test_flash_text_is_capped():
    class Req:
        session: dict = {}

    req = Req()
    pages.flash(req, "word " * 500)
    assert len(req.session["flash"]["text"]) <= pages.FLASH_MAX
