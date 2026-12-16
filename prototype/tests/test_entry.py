"""Customers and bills typed in by hand."""

from datetime import date, timedelta
from decimal import Decimal

from app import clock, entry
from app.importers.outstanding import import_outstanding
from app.models import Customer, Invoice, Payment


def post(client, url, files=None, **fields):
    return client.post(url, data={"csrf_token": client.csrf, **fields}, files=files)


def test_new_customer_page_adds_one_and_opens_add_a_bill(logged_in, db):
    assert 'href="/customers/new"' in logged_in.get("/customers").text
    assert "New customer" in logged_in.get("/customers/new").text
    r = post(logged_in, "/customers/new", name="Verma Dairy", shop_name="", phone="98765 43210", area="Civil Lines",
             salesman="", credit_days="10")
    c = db.query(Customer).filter_by(name="Verma Dairy").one()
    assert r.status_code == 303 and r.headers["location"] == f"/customers/{c.id}/bills/new"
    assert (c.phone, c.area, c.credit_days) == ("919876543210", "Civil Lines", 10)
    page = logged_in.get(f"/customers/{c.id}/bills/new").text
    assert (clock.today() + timedelta(days=10)).isoformat() in page  # pay-by date filled from credit days


def test_new_customer_errors_keep_what_was_typed(logged_in, db):
    db.add(Customer(name="Verma Dairy"))
    db.commit()
    r = post(logged_in, "/customers/new", name="verma dairy", phone="", area="Civil Lines", credit_days="15")
    assert r.status_code == 400 and "already a customer called" in r.text and 'value="Civil Lines"' in r.text
    r = post(logged_in, "/customers/new", name="Other", phone="12", credit_days="15")
    assert r.status_code == 400 and "mobile number" in r.text


def test_add_bill_by_hand_with_a_pdf(logged_in, db):
    c = entry.new_customer(db, "Verma Dairy")
    r = post(logged_in, f"/customers/{c.id}/bills/new", files={"pdf": ("b.pdf", b"%PDF-1.4 test", "application/pdf")},
             invoice_no="H-1", invoice_date="2026-12-01", due_date="2026-12-11", amount="2,500")
    assert r.status_code == 303 and r.headers["location"] == f"/customers/{c.id}/bills"
    inv = db.query(Invoice).one()
    assert (inv.invoice_no, inv.amount, inv.source_ref, inv.fiscal_year) == ("H-1", Decimal("2500"), "manual", "2026-27")
    assert inv.bill_file_id is not None
    page = logged_in.get(f"/customers/{c.id}/bills").text
    assert "added by hand" in page and f'action="/invoices/{inv.id}/remove"' in page


def test_add_bill_checks_its_fields(logged_in, db):
    c = entry.new_customer(db, "Verma Dairy")
    url = f"/customers/{c.id}/bills/new"
    r = post(logged_in, url, invoice_no="H-1", invoice_date="2026-12-10", due_date="2026-12-01", amount="100")
    assert r.status_code == 400 and "before the bill date" in r.text and 'value="H-1"' in r.text
    assert post(logged_in, url, invoice_no="H-1", invoice_date="2026-12-01", due_date="2026-12-05", amount="0").status_code == 400
    assert post(logged_in, url, invoice_no="H-1", invoice_date="2026-12-01", due_date="2026-12-05", amount="100").status_code == 303
    r = post(logged_in, url, invoice_no="H-1", invoice_date="2026-12-02", due_date="2026-12-05", amount="100")
    assert r.status_code == 400 and "already exists" in r.text
    r = post(logged_in, url, files={"pdf": ("b.pdf", b"not a pdf", "application/pdf")},
             invoice_no="H-2", invoice_date="2026-12-01", due_date="2026-12-05", amount="100")
    assert r.status_code == 400 and "must be a PDF" in r.text


def test_add_bill_and_send_it_now(logged_in, db):
    c = entry.new_customer(db, "Verma Dairy", phone="9876543210")
    r = post(logged_in, f"/customers/{c.id}/bills/new", invoice_no="H-1", invoice_date="2026-12-01",
             due_date="2026-12-11", amount="900", send_now="true")
    assert r.status_code == 303
    from app.models import Message

    m = db.query(Message).one()
    assert m.kind == "bill" and m.invoice.invoice_no == "H-1"


def test_full_busy_upload_leaves_hand_entered_bills_alone(db):
    c = entry.new_customer(db, "Verma Dairy")
    manual = entry.add_bill(db, c, "H-1", date(2026, 12, 1), date(2026, 12, 11), Decimal(700))
    csv = b"Party,Bill No,Bill Date,Due Date,Amount\nSharma Store,B-9,01-12-2026,11-12-2026,500\n"
    import_outstanding(db, "out.csv", csv, full_outstanding_report=True, today=clock.today())
    db.refresh(manual)
    assert manual.status == "open" and manual.amount_paid == 0


def test_remove_only_hand_entered_bills_without_payments(logged_in, db):
    c = entry.new_customer(db, "Verma Dairy")
    inv = entry.add_bill(db, c, "H-1", date(2026, 12, 1), date(2026, 12, 11), Decimal(700))
    paid = entry.add_bill(db, c, "H-2", date(2026, 12, 1), date(2026, 12, 11), Decimal(700))
    from app.payments import record_payment

    record_payment(db, c, Decimal(100), date(2026, 12, 2), "cash", "", {paid.id: Decimal(100)})
    assert not entry.can_remove(db, paid) and db.query(Payment).count() == 1
    r = post(logged_in, f"/invoices/{paid.id}/remove")
    assert r.status_code == 303 and db.get(Invoice, paid.id) is not None
    r = post(logged_in, f"/invoices/{inv.id}/remove")
    assert r.status_code == 303 and db.get(Invoice, inv.id) is None
