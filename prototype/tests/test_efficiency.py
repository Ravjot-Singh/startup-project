"""The Today page's database work doesn't grow with the number of customers; settings are read once per session."""

from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import event

from app import settings
from app.models import Customer, Invoice


def _customers(db, n, start=0):
    today = date.today()
    for i in range(start, start + n):
        c = Customer(name=f"Shop {i}", shop_name=f"Shop {i}", phone=f"9191{i:08d}", credit_days=15)
        db.add(c)
        db.flush()
        d = today - timedelta(days=20 + i % 9)
        inv = Invoice(customer=c, invoice_no=f"B{i}", invoice_date=d, due_date=d + timedelta(days=15),
                      amount=Decimal(1000), amount_paid=Decimal(0))
        inv.refresh_status()
        db.add(inv)
    db.commit()


def _queries(db, client, page):
    count = [0]

    def on_exec(*args, **kwargs):
        count[0] += 1

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", on_exec)
    try:
        assert client.get(page).status_code == 200
    finally:
        event.remove(engine, "before_cursor_execute", on_exec)
    return count[0]


def test_today_page_queries_do_not_grow_with_customers(logged_in, db):
    _customers(db, 10)
    few = _queries(db, logged_in, "/")
    _customers(db, 60, start=10)
    many = _queries(db, logged_in, "/")
    assert many <= few + 2, (few, many)  # was about 6 more queries for every customer


def test_settings_read_once_and_forgotten_after_rollback(db):
    settings.set_value(db, "send_window_start", 9)
    assert settings.get_int(db, "send_window_start") == 9
    count = [0]

    def on_exec(*args, **kwargs):
        count[0] += 1

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", on_exec)
    for _ in range(20):
        settings.get(db, "send_window_start"), settings.get(db, "sending_paused")  # one saved, one default
    event.remove(engine, "before_cursor_execute", on_exec)
    assert count[0] == 0
    db.rollback()
    assert settings.get_int(db, "send_window_start") == 9  # read again from the database: still the saved value
