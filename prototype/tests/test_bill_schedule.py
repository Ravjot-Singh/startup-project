"""Reminders counted from the bill date: the first after 4 days, then every 2 days twice, then every day
until the bill is paid (the default list), with wording that stays true to whether the bill is due yet."""

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app import settings, ui
from app.models import Customer, Invoice, Message, ReminderRule, ReminderStep
from app.reminders.engine import next_reminder, run_reminders, schedule_basis
from app.whatsapp.provider import DryRunProvider
from test_customer_pages import post
from test_engine import TODAY, make_customer
from test_pages import data  # noqa: F401  (fixture)


@pytest.fixture
def bill_basis(db):
    settings.set_value(db, "reminder_basis", "bill")
    return db


def make_bill(db, customer, no="B-1", age=0, credit_days=15, amount=1000):
    """A bill dated `age` days before TODAY, due `credit_days` after its date."""
    billed = TODAY - timedelta(days=age)
    inv = Invoice(customer=customer, invoice_no=no, invoice_date=billed, due_date=billed + timedelta(days=credit_days),
                  amount=Decimal(amount), amount_paid=Decimal(0))
    inv.refresh_status()
    db.add(inv)
    db.commit()
    return inv


def noon(n):
    """Noon, n days after TODAY."""
    return datetime.combine(TODAY + timedelta(days=n), datetime.min.time()).replace(hour=12)


def run_day(db, n):
    return run_reminders(db, DryRunProvider(), today=noon(n).date(), now=noon(n))


def reminders(db):
    return db.scalars(select(Message).where(Message.kind == "reminder").order_by(Message.id)).all()


def test_default_is_the_bill_date_list(db):
    settings.set_value(db, "reminder_basis", "bill")
    assert schedule_basis(db) == "bill"
    steps = db.scalars(select(ReminderRule).where(ReminderRule.basis == "bill", ReminderRule.customer_id.is_(None))
                       .order_by(ReminderRule.offset_days)).all()
    assert [(r.offset_days, r.repeat_days) for r in steps] == [(4, None), (6, None), (8, None), (9, 1)]
    assert [ui.step_text(r) for r in steps] == ["4 days after the bill date", "6 days after the bill date",
                                                "8 days after the bill date", "Every day from 9 days after the bill date"]


def test_after_4_days_then_every_2_days_twice_then_daily(bill_basis):
    db = bill_basis
    make_bill(db, make_customer(db))
    sent_on = []
    for n in range(0, 21):
        before = len(reminders(db))
        run_day(db, n)
        if len(reminders(db)) > before:
            sent_on.append(n)
    assert sent_on == [4, 6, 8, *range(9, 21)]


def test_one_reminder_a_day_even_when_run_again(bill_basis):
    db = bill_basis
    make_bill(db, make_customer(db))
    run_day(db, 10)
    run_day(db, 10)
    assert len(reminders(db)) == 1
    done = {(db.get(ReminderRule, st.rule_id).offset_days, st.occurrence) for st in db.scalars(select(ReminderStep))}
    assert (9, 1) in done  # the daily step's second day (the missed day-8 step is covered by the same message)


def test_payment_in_full_stops_the_daily_reminders(bill_basis):
    db = bill_basis
    inv = make_bill(db, make_customer(db))
    run_day(db, 9)
    inv.amount_paid = inv.amount
    inv.refresh_status()
    db.commit()
    run_day(db, 10)
    run_day(db, 11)
    assert len(reminders(db)) == 1


def test_an_old_bill_gets_only_todays_step_not_all_missed_ones(bill_basis):
    db = bill_basis
    make_bill(db, make_customer(db), age=40)
    run_day(db, 0)
    [step] = db.scalars(select(ReminderStep)).all()
    assert (db.get(ReminderRule, step.rule_id).offset_days, step.occurrence) == (9, 31)
    assert len(reminders(db)) == 1


def test_wording_stays_true_to_the_due_date(bill_basis):
    db = bill_basis
    make_bill(db, make_customer(db), credit_days=15)
    for n in (4, 9, 15, 16):
        run_day(db, n)
    tones = [m.template_name for m in reminders(db)]
    # day 4 and 9: not due yet, so a heads-up even though day 9 is the firm step; day 15: due today; then firm
    assert tones == ["payment_reminder_upcoming", "payment_reminder_upcoming", "payment_due_today", "payment_overdue_firm"]
    assert "overdue" not in reminders(db)[1].message_preview


def test_next_reminder_follows_the_bill_date_steps(bill_basis):
    db = bill_basis
    c = make_customer(db)
    make_bill(db, c)
    assert next_reminder(db, c, noon(0)).day == TODAY + timedelta(days=4)
    run_day(db, 4)
    assert next_reminder(db, c, noon(4)).day == TODAY + timedelta(days=6)
    run_day(db, 12)
    assert next_reminder(db, c, noon(12)).day == TODAY + timedelta(days=13)


def test_due_date_list_is_untouched_by_the_bill_date_list(db):
    # conftest uses the due-date list: no reminder on day 4 of a 15-day bill
    make_bill(db, make_customer(db))
    run_day(db, 4)
    assert reminders(db) == []


def test_schedule_page_switches_lists_and_saves_repeating_steps(logged_in, db, data):
    settings.set_value(db, "reminder_basis", "bill")
    page = logged_in.get("/rules").text
    assert "Every day from 9 days after the bill date" in page and "3 days before due" not in page

    post(logged_in, "/rules", days="12", template="payment_overdue_firm", repeat="3")
    rule = db.scalar(select(ReminderRule).where(ReminderRule.basis == "bill", ReminderRule.offset_days == 12))
    assert (rule.repeat_days, rule.name) == (3, "Every 3 days from 12 days after the bill date")

    post(logged_in, "/rules", days="20", template="payment_overdue", repeat="99")
    assert db.scalar(select(ReminderRule).where(ReminderRule.offset_days == 20, ReminderRule.basis == "bill")) is None
    post(logged_in, "/rules", days="4", template="payment_overdue")  # already a step on day 4
    assert db.query(ReminderRule).filter(ReminderRule.basis == "bill", ReminderRule.offset_days == 4).count() == 1

    post(logged_in, "/rules/basis", basis="due")
    assert settings.get(db, "reminder_basis") == "due"
    page = logged_in.get("/rules").text
    assert "3 days before due" in page and "after the bill date" not in page
    post(logged_in, "/rules/basis", basis="nonsense")
    assert settings.get(db, "reminder_basis") == "due"


def test_customer_own_days_copy_the_list_in_use(logged_in, db, data):
    settings.set_value(db, "reminder_basis", "bill")
    c = data["customer"]
    post(logged_in, f"/customers/{c.id}/schedule", mode="own")
    own = db.scalars(select(ReminderRule).where(ReminderRule.customer_id == c.id).order_by(ReminderRule.offset_days)).all()
    assert [(r.basis, r.offset_days, r.repeat_days) for r in own] == [("bill", 4, None), ("bill", 6, None),
                                                                     ("bill", 8, None), ("bill", 9, 1)]
    assert "Every day from 9 days after the bill date" in logged_in.get(f"/customers/{c.id}/sending").text

    # Settings switching to the due date: they follow Settings again, their bill-date days are kept
    settings.set_value(db, "reminder_basis", "due")
    page = logged_in.get(f"/customers/{c.id}/sending").text
    assert "Schedule in Settings" in page and "used again if Settings switches back" in page
    assert db.query(ReminderRule).filter(ReminderRule.customer_id == c.id).count() == 4
    assert db.get(Customer, c.id) is not None
