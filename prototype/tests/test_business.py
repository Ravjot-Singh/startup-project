"""Settings -> Your business: name, UPI ID, phone and address, used in messages, bills and pages."""

from datetime import date
from decimal import Decimal

from app import business, clock, config
from app.models import Customer, Invoice
from app.reminders.engine import PAY_LINK_LATER, bill_params, message_content, send_now
from app.whatsapp.provider import get_provider


def post(client, url, **fields):
    return client.post(url, data={"csrf_token": client.csrf, **fields})


def _customer(db):
    c = Customer(name="Sharma Store", shop_name="Sharma Store", phone="919800000001")
    db.add(Invoice(customer=c, invoice_no="B1", invoice_date=date(2026, 11, 1), due_date=date(2026, 11, 5), amount=Decimal(500)))
    db.commit()
    return c


def test_defaults_come_from_the_environment(db, monkeypatch):
    monkeypatch.setattr(config, "BUSINESS_NAME", "Env Foods")
    monkeypatch.setattr(config, "BUSINESS_UPI_ID", "env@okaxis")
    b = business.details(db)
    assert (b.name, b.upi_id, b.phone, b.address) == ("Env Foods", "env@okaxis", "", "")


def test_saved_details_are_used_in_messages_and_bills(db):
    c = _customer(db)
    business.save(db, "Gupta Traders", "gupta@ybl", "98765 43210", "Shop 4, Model Town")
    content = message_content(c, list(c.invoices), clock.today())
    assert content.params[1] == "Gupta Traders" and content.params[6] == PAY_LINK_LATER  # the link is made on sending
    assert bill_params(c.invoices[0])[1] == "Gupta Traders"
    msg = send_now(db, get_provider(db), c)
    assert "Gupta Traders" in msg.message_preview and f"{config.APP_URL}/pay/" in msg.message_preview


def test_without_a_upi_id_the_message_says_to_contact(db):
    c = _customer(db)
    business.save(db, "Gupta Traders", "", "", "")
    assert "contact us for payment details" in send_now(db, get_provider(db), c).message_preview


def test_upi_id_must_look_like_one(db):
    for bad in ("gupta", "gupta@", "@ybl", "gupta ybl@okaxis"):
        try:
            business.save(db, "Gupta Traders", bad, "", "")
        except business.BusinessError:
            continue
        raise AssertionError(f"{bad!r} was accepted")
    assert business.valid_upi_id("9876543210@ybl") and business.valid_upi_id("abc.frozen-1@okhdfcbank")


def test_business_page_saves_and_shows_errors(logged_in, db):
    page = logged_in.get("/settings").text
    assert 'href="/settings/business"' in page and "Your business" in page
    r = post(logged_in, "/settings/business", name="Gupta Traders", upi_id="not a upi", phone="", address="")
    assert r.status_code == 400 and "look like a UPI ID" in r.text and 'value="not a upi"' in r.text
    r = post(logged_in, "/settings/business", name="Gupta Traders", upi_id="gupta@ybl", phone="", address="Model Town")
    assert r.status_code == 303 and r.headers["location"] == "/settings/business"
    page = logged_in.get("/settings/business").text
    assert "Gupta Traders" in page and "gupta@ybl" in page
    assert "<span>Gupta Traders</span>" in logged_in.get("/").text  # the name at the top of every page


def test_bill_summary_pdf_uses_the_saved_details(db):
    from app import bills

    c = _customer(db)
    business.save(db, "Gupta Traders", "gupta@ybl", "", "")
    pdf = bills.generate_summary_pdf(c.invoices[0])
    assert pdf.startswith(b"%PDF") and b"Gupta Traders" in pdf  # the PDF's author field is plain text
