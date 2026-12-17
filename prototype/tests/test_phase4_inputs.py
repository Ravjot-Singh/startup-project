"""Phase 4 of docs/security-review.md: odd input gives a clear message, never a crash."""

import io
from datetime import date, timedelta

import pytest
from openpyxl import Workbook
from PIL import Image
from sqlalchemy import select

from app import catalogue, clock, entry, leads, limits, payments, storage
from app.importers import outstanding
from app.importers.outstanding import ImportError_, import_outstanding
from app.models import Customer, Invoice

TODAY = date(2026, 11, 10)


@pytest.mark.parametrize("text", ["NaN", "Infinity", "-Infinity", "1e30", "-500", "snan", "abc"])
def test_odd_amounts_are_refused_clearly(text):
    with pytest.raises(payments.PaymentError):
        payments.parse_money(text)


def test_the_largest_amount_still_fits():
    assert payments.parse_money("9,99,99,99,999.99") == payments.MAX_MONEY
    with pytest.raises(payments.PaymentError, match="too big"):
        payments.parse_money("10000000000")


@pytest.mark.parametrize("amount", ["-500", "1e30", "NaN"])
def test_new_bill_form_shows_the_error_instead_of_crashing(logged_in, db, amount):
    c = entry.new_customer(db, "Odd Shop", phone="9876500002")
    today = clock.today()
    r = logged_in.post(f"/customers/{c.id}/bills/new", data={
        "invoice_no": "B-1", "invoice_date": today.isoformat(), "due_date": today.isoformat(), "amount": amount,
        "csrf_token": logged_in.csrf})
    assert r.status_code == 400 and db.scalar(select(Invoice.id)) is None


def test_new_bill_dates_must_be_near_today(logged_in, db):
    c = entry.new_customer(db, "Date Shop", phone="9876500003")
    far = (clock.today() - timedelta(days=366 * 3)).isoformat()
    r = logged_in.post(f"/customers/{c.id}/bills/new", data={
        "invoice_no": "B-2", "invoice_date": far, "due_date": far, "amount": "100", "csrf_token": logged_in.csrf})
    assert r.status_code == 400 and "years of today" in r.text


def test_a_nan_payment_is_refused(logged_in, db):
    c = entry.new_customer(db, "Pay Shop", phone="9876500004")
    r = logged_in.post(f"/customers/{c.id}/payments", data={"amount": "NaN", "mode": "cash", "csrf_token": logged_in.csrf})
    assert r.status_code == 400


@pytest.mark.parametrize("days", ["-400", "abc", "9999"])
def test_credit_days_are_checked_on_edit(logged_in, db, days):
    c = entry.new_customer(db, "Edit Shop", phone="9876500005")
    r = logged_in.post(f"/customers/{c.id}/edit", data={"credit_days": days, "csrf_token": logged_in.csrf})
    assert r.status_code == 303 and "Credit days must be" in logged_in.get(r.headers["location"]).text
    db.refresh(c)
    assert c.credit_days == 15


def test_a_huge_page_number_is_fine(logged_in):
    assert logged_in.get("/messages/sent?page=100000000000000000000").status_code == 200
    assert logged_in.get("/messages/sent?page=1e20").status_code == 200


def test_text_too_long_for_its_column_is_cut_before_saving(db):
    c = Customer(name="Long Area", area="x" * 500)
    db.add(c)
    db.commit()
    assert len(c.area) == Customer.__table__.c.area.type.length


# ---------- imports ----------

def _xlsx(rows) -> bytes:
    wb = Workbook()
    for r in rows:
        wb.active.append(r)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def test_nan_and_huge_amounts_in_a_spreadsheet_are_row_errors(db):
    data = _xlsx([["Bill No", "Party Name", "Bill Date", "Bill Amount"],
                  ["N1", "Shop", "01-11-2026", float("nan")], ["N2", "Shop", "01-11-2026", 1e30],
                  ["N3", "Shop", "01-11-2026", 500]])
    res = import_outstanding(db, "nan.xlsx", data, full_outstanding_report=False, today=TODAY)
    assert (res.batch.rows_ok, res.batch.rows_failed) == (1, 2)


def test_a_fake_excel_file_gives_a_clear_message(db):
    with pytest.raises(ImportError_, match="Could not read this Excel file"):
        import_outstanding(db, "report.xlsx", b"this is not excel", today=TODAY)


def test_a_huge_csv_field_gives_a_clear_message(db):
    data = b"Bill No,Party Name,Bill Date,Bill Amount\n1,\"" + b"x" * 200_000 + b"\",01-11-2026,5\n"
    with pytest.raises(ImportError_, match="Could not read this CSV"):
        import_outstanding(db, "big.csv", data, today=TODAY)


def test_too_many_rows_are_refused(db, monkeypatch):
    monkeypatch.setattr(outstanding, "MAX_ROWS", 3)
    data = "Bill No,Party Name,Bill Date,Bill Amount\n" + "".join(f"{i},Shop,01-11-2026,5\n" for i in range(5))
    with pytest.raises(ImportError_, match="more than 3 rows"):
        import_outstanding(db, "long.csv", data.encode(), today=TODAY)


def test_too_long_bill_numbers_are_row_errors(db):
    data = f"Bill No,Party Name,Bill Date,Bill Amount\n{'9' * 60},Shop,01-11-2026,5\n"
    res = import_outstanding(db, "long.csv", data.encode(), full_outstanding_report=False, today=TODAY)
    assert res.batch.rows_failed == 1 and "too long" in res.errors[0]


def test_a_leads_file_with_a_blank_header_works(db):
    data = _xlsx([["Name", None, "Mobile", 2026], ["Asha Stores", "x", "9876511234", "y"]])
    res = leads.import_leads(db, "leads.xlsx", data, "trade fair")
    assert res.added == 1 and not res.errors


# ---------- photos and downloads ----------

def test_a_photo_claiming_a_huge_size_is_refused(db):
    big = io.BytesIO()
    Image.new("1", (8000, 6000)).save(big, "PNG")  # 48 megapixels, a few KB on disk
    with pytest.raises(storage.StorageError, match="too big"):
        catalogue.save_photo(db, "huge.png", big.getvalue())


def test_only_real_photo_formats_are_taken(db):
    gif = io.BytesIO()
    Image.new("RGB", (10, 10)).save(gif, "GIF")
    with pytest.raises(storage.StorageError):
        catalogue.save_photo(db, "anim.gif", gif.getvalue())


def test_download_names_in_any_language(logged_in, db):
    f = storage.save(db, "catalogue", "मूल्य सूची.pdf",
                     "application/pdf", b"%PDF-1.4 test")
    db.commit()
    r = logged_in.get(f"/files/{f.id}")
    assert r.status_code == 200
    header = r.headers["content-disposition"]
    assert header.startswith("inline; filename=\"") and "filename*=UTF-8''%E0%A4" in header


def test_content_disposition_keeps_an_ascii_name():
    assert limits.content_disposition("Bill 1001.pdf") == "inline; filename=\"Bill 1001.pdf\"; filename*=UTF-8''Bill%201001.pdf"
    assert 'filename="file.pdf"' in limits.content_disposition("बिल.pdf")

