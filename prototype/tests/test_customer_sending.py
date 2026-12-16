"""A customer's own sending settings (hour, schedule) and the owner's changes to one message."""

from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app import settings
from app.jobs import run_tick
from app.models import Message, ReminderRule
from app.reminders.engine import (
    ScheduleError,
    active_rules,
    edit_message,
    next_reminder,
    plan_editable,
    preview,
    schedule_one_off,
)
from app.whatsapp.provider import DryRunProvider
from test_channels import FakeChannel, router
from test_engine import NOON, TODAY, make_customer, make_invoice


def at(hour, minute=0, days=0):
    return datetime(2026, 11, 10, hour, minute) + timedelta(days=days)


def sent_to(p):
    return [phone for phone, *_ in p.sent]


# ---------- their own hour ----------

def test_customer_with_own_hour_waits_for_it(db):
    early, late = make_customer(db, "Early", "919800000001"), make_customer(db, "Late", "919800000002", send_hour=18)
    make_invoice(db, early, "E1", 0)
    make_invoice(db, late, "L1", 0)
    p = DryRunProvider()
    run_tick(db, p, now=at(10, 5))
    assert sent_to(p) == [early.phone]
    run_tick(db, p, now=at(17, 50))
    assert sent_to(p) == [early.phone]
    run_tick(db, p, now=at(18, 5))
    assert sent_to(p) == [early.phone, late.phone]


def test_own_hour_earlier_than_settings_starts_the_day_sooner(db):
    c = make_customer(db, send_hour=9)
    make_invoice(db, c, "A", 0)
    other = make_customer(db, "Other", "919800000002")
    make_invoice(db, other, "B", 0)
    p = DryRunProvider()
    r = run_tick(db, p, now=at(9, 5))
    assert r["reminders"] == "ran" and sent_to(p) == [c.phone]


def test_run_now_still_respects_a_customers_own_hour(db):
    from app.reminders.engine import run_reminders

    c = make_customer(db, send_hour=18)
    make_invoice(db, c, "A", 0)
    p = DryRunProvider()
    run_reminders(db, p, now=NOON)  # what "Run now" does
    assert p.sent == []


# ---------- their own schedule ----------

def test_own_schedule_replaces_the_one_in_settings(db):
    mine = make_customer(db, "Mine", "919800000001")
    db.add(ReminderRule(customer_id=mine.id, name="10 days after", offset_days=10, template_name="payment_overdue_firm"))
    db.commit()
    other = make_customer(db, "Other", "919800000002")
    make_invoice(db, mine, "M1", 3)
    make_invoice(db, other, "O1", 3)
    assert [r.offset_days for r in active_rules(db, mine)] == [10]
    assert 10 not in [r.offset_days for r in active_rules(db, other)]

    p = DryRunProvider()
    run_tick(db, p, now=at(11))
    assert sent_to(p) == [other.phone]  # 3 days late: a step in Settings, not in theirs
    run_tick(db, p, now=at(11, days=7))
    assert sent_to(p)[-1] == mine.phone and p.sent[-1][1] == "payment_overdue_firm"


def test_own_schedule_all_switched_off_means_no_reminders(db):
    c = make_customer(db)
    db.add(ReminderRule(customer_id=c.id, name="x", offset_days=3, template_name="payment_overdue", is_active=False))
    db.commit()
    make_invoice(db, c, "A", 3)
    p = DryRunProvider()
    run_tick(db, p, now=at(11))
    assert p.sent == [] and next_reminder(db, c, at(11)) is None


def test_same_day_steps_can_exist_in_settings_and_a_customer_schedule(db):
    c = make_customer(db)
    db.add(ReminderRule(customer_id=c.id, name="On the due date", offset_days=0, template_name="payment_due_today"))
    db.commit()  # the schedule in Settings has a due-date step too: no clash
    assert db.scalar(select(ReminderRule).where(ReminderRule.customer_id.is_(None), ReminderRule.offset_days == 0))


# ---------- the next planned reminder, and changing one message ----------

def test_next_reminder_is_worked_out_from_the_schedule(db):
    c = make_customer(db, send_hour=17)
    make_invoice(db, c, "A", -2)  # due in two days; the schedule has a step 3 days before (missed) and on the day
    nr = next_reminder(db, c, NOON)
    assert nr is not None and nr.at.hour == 17 and nr.day >= TODAY
    assert "Sharma Store" in nr.preview


def test_overrides_change_the_data_not_the_wording(db):
    c = make_customer(db)
    make_invoice(db, c, "A", 10, amount=3000)  # between schedule steps: only the one-off goes
    msg = schedule_one_off(db, c, at(15), now=NOON)
    edit_message(db, msg, at(15), None, Decimal("500"), date(2026, 11, 20), now=NOON)
    text = preview(db, msg, NOON)
    assert "Rs. 500 " in text and "20-Nov-2026" in text and "3,000" in text  # the total balance stays

    p = DryRunProvider()
    run_tick(db, p, now=at(15, 5))
    params = p.sent[-1][2]
    assert params[2] == "500" and params[5] == "20-Nov-2026"
    from app.models import PayLink

    links = db.query(PayLink).all()  # the pay link asks for the changed amount too
    assert (links and links[0].amount == Decimal(500) and links[0].url == params[6]) or params[6] == "contact us for payment details"
    assert "Rs. 500 " in msg.message_preview


def test_edit_rejects_a_past_time_and_handled_messages(db):
    c = make_customer(db)
    make_invoice(db, c, "A", 10)
    msg = schedule_one_off(db, c, at(15), now=NOON)
    with pytest.raises(ScheduleError):
        edit_message(db, msg, at(9), None, None, None, now=NOON)
    with pytest.raises(ScheduleError):
        edit_message(db, msg, at(15), None, Decimal("0"), None, now=NOON)
    msg.status = "sent"
    with pytest.raises(ScheduleError):
        edit_message(db, msg, at(16), None, None, None, now=NOON)


def test_channel_chosen_for_one_message_is_tried_first(db):
    waweb, tg = FakeChannel("waweb"), FakeChannel("telegram")
    c = make_customer(db, telegram_chat_id="42")
    make_invoice(db, c, "A", 10)
    msg = schedule_one_off(db, c, at(15), now=NOON)
    edit_message(db, msg, at(15), "telegram", None, None, now=NOON)
    run_tick(db, router(db, waweb=waweb, telegram=tg), now=at(15, 5))
    assert msg.channel == "telegram" and tg.sent and not waweb.sent


def test_channel_choice_falls_back_when_it_cannot_reach_them(db):
    waweb, tg = FakeChannel("waweb"), FakeChannel("telegram", reason="not connected")
    c = make_customer(db)
    make_invoice(db, c, "A", 10)
    msg = schedule_one_off(db, c, at(15), now=NOON)
    edit_message(db, msg, at(15), "telegram", None, None, now=NOON)
    run_tick(db, router(db, waweb=waweb, telegram=tg), now=at(15, 5))
    assert msg.channel == "waweb"


def test_changed_planned_reminder_goes_once_at_its_new_time(db):
    c = make_customer(db)
    make_invoice(db, c, "A", 0)  # due today: the schedule's due-date step is today
    msg = plan_editable(db, c, at(8))
    assert msg.status == "queued" and msg.scheduled_for == at(10)
    edit_message(db, msg, at(15), None, Decimal("400"), None, now=at(8))

    p = DryRunProvider()
    run_tick(db, p, now=at(10, 5))  # the usual hour: the changed one is counted, nothing extra made
    assert p.sent == []
    run_tick(db, p, now=at(15, 5))
    run_tick(db, p, now=at(10, 5, days=1))  # next day, still inside the step's grace days
    assert len(p.sent) == 1 and p.sent[0][2][2] == "400"
    assert db.query(Message).count() == 1


def test_plan_editable_returns_the_same_message_twice(db):
    c = make_customer(db)
    make_invoice(db, c, "A", 0)
    assert plan_editable(db, c, at(8)).id == plan_editable(db, c, at(8)).id


def test_paused_customer_has_no_planned_reminder(db):
    c = make_customer(db, reminders_paused=True)
    make_invoice(db, c, "A", 0)
    assert next_reminder(db, c, at(8)) is None
    with pytest.raises(ScheduleError):
        plan_editable(db, c, at(8))


def test_settings_default_hour_still_applies_to_everyone_else(db):
    settings.set_value(db, "reminder_run_hour", 12)
    c = make_customer(db)
    make_invoice(db, c, "A", 0)
    p = DryRunProvider()
    assert run_tick(db, p, now=at(11))["reminders"] == "waiting until 12:00"
    run_tick(db, p, now=at(12, 5))
    assert len(p.sent) == 1
