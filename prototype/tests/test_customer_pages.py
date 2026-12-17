"""The customer's section pages and the page for one message: what the owner can change from them."""

from datetime import date, timedelta
from decimal import Decimal

from app import clock
from app.models import Customer, Message, ReminderRule
from app.reminders.engine import schedule_one_off
from test_pages import data  # noqa: F401  (fixture)


def post(client, url, **fields):
    return client.post(url, data={"csrf_token": client.csrf, **fields})


def test_own_send_hour_and_back_to_default(logged_in, db, data):
    c = data["customer"]
    r = post(logged_in, f"/customers/{c.id}/send-hour", hour="18")
    assert r.status_code == 303 and db.get(Customer, c.id).send_hour == 18
    page = logged_in.get(f"/customers/{c.id}").text
    assert "from 18:00" in page
    post(logged_in, f"/customers/{c.id}/send-hour", hour="default")
    assert db.get(Customer, c.id).send_hour is None
    post(logged_in, f"/customers/{c.id}/send-hour", hour="99")
    assert db.get(Customer, c.id).send_hour is None


def test_own_reminder_days_start_as_a_copy_and_can_be_dropped(logged_in, db, data):
    c = data["customer"]
    everyone = db.query(ReminderRule).filter(ReminderRule.customer_id.is_(None), ReminderRule.basis == "due").count()
    post(logged_in, f"/customers/{c.id}/schedule", mode="own")  # copies the list in use (due date, see conftest)
    own = db.query(ReminderRule).filter(ReminderRule.customer_id == c.id).all()
    assert len(own) == everyone
    assert "Their own" in logged_in.get(f"/customers/{c.id}/sending").text

    # change one of theirs: the step in Settings stays as it was
    step = own[0]
    r = post(logged_in, f"/rules/{step.id}/toggle")
    assert r.headers["location"] == f"/customers/{c.id}/sending#days"
    assert db.get(ReminderRule, step.id).is_active is False
    assert db.query(ReminderRule).filter(ReminderRule.customer_id.is_(None), ReminderRule.basis == "due",
                                         ReminderRule.is_active).count() == everyone

    r = post(logged_in, f"/customers/{c.id}/rules", days="45", when="after", template="payment_final_notice")
    assert db.query(ReminderRule).filter(ReminderRule.customer_id == c.id, ReminderRule.offset_days == 45).one()
    # the same day twice is refused for them, but not because Settings has it
    post(logged_in, f"/customers/{c.id}/rules", days="45", when="after", template="payment_overdue")
    assert db.query(ReminderRule).filter(ReminderRule.customer_id == c.id, ReminderRule.offset_days == 45).count() == 1

    post(logged_in, f"/customers/{c.id}/schedule", mode="default")
    assert db.query(ReminderRule).filter(ReminderRule.customer_id == c.id).count() == 0
    assert db.query(ReminderRule).filter(ReminderRule.customer_id.is_(None), ReminderRule.basis == "due").count() == everyone


def test_settings_schedule_page_lists_only_the_shared_steps(logged_in, db, data):
    c = data["customer"]
    db.add(ReminderRule(customer_id=c.id, name="x", offset_days=44, template_name="payment_overdue"))
    db.commit()
    assert "44 days after due" not in logged_in.get("/rules").text


def test_edit_a_waiting_message(logged_in, db, data):
    c = data["customer"]
    when = clock.now().replace(second=0, microsecond=0) + timedelta(days=1)
    m = schedule_one_off(db, c, when)
    page = logged_in.get(f"/messages/{m.id}").text
    assert "Change it" in page and "Sharma Store" in page and "Rs. 5,000" in page
    r = post(logged_in, f"/messages/{m.id}/edit", on=when.date().isoformat(), at="16:45", channel="auto",
             amount="1,500", date=(when.date() + timedelta(days=3)).isoformat())
    assert r.status_code == 303
    db.refresh(m)
    assert m.scheduled_for.strftime("%H:%M") == "16:45" and m.amount_override == Decimal("1500")
    page = logged_in.get(f"/messages/{m.id}").text
    assert "Rs. 1,500 for" in page and (when.date() + timedelta(days=3)).strftime("%d-%b-%Y") in page

    r = post(logged_in, f"/messages/{m.id}/edit", on="2020-01-01", at="10:00", channel="auto", amount="", date="")
    assert r.status_code == 400 and "Choose a time from now on" in r.text
    r = post(logged_in, f"/messages/{m.id}/edit", on=when.date().isoformat(), at="16:45", channel="telegram", amount="", date="")
    assert r.status_code == 400 and "switched off" in r.text


def test_send_a_waiting_message_now(logged_in, db, data):
    c = data["customer"]
    m = schedule_one_off(db, c, clock.now() + timedelta(days=2))
    r = post(logged_in, f"/messages/{m.id}/send-now")
    assert r.status_code == 303
    db.refresh(m)
    assert m.is_sent and "Rs. 5,000" in m.message_preview
    page = logged_in.get(f"/messages/{m.id}").text
    assert "What was sent" in page and "Change it" not in page


def test_change_the_next_automatic_reminder(logged_in, db, data):
    c = data["customer"]
    page = logged_in.get(f"/customers/{c.id}/messages").text
    assert "Automatic:" in page and f'action="/customers/{c.id}/plan-next"' in page
    r = post(logged_in, f"/customers/{c.id}/plan-next")
    m = db.query(Message).one()
    assert r.headers["location"] == f"/messages/{m.id}#edit" and m.kind == "reminder" and m.status == "queued"
    post(logged_in, f"/customers/{c.id}/plan-next")
    assert db.query(Message).count() == 1  # the same one again


def test_message_ids_only_match_numbers(logged_in):
    assert logged_in.get("/messages/abc").status_code == 404
    assert logged_in.get("/messages/99999").status_code == 404


def test_today_and_messages_show_short_lists_that_open_in_full(logged_in, db):
    from app.models import Customer, Invoice, Message

    names = [f"Shop {i}" for i in range(5)]
    for i, name in enumerate(names):
        c = Customer(name=name, shop_name=name, phone=f"91980000010{i}")
        db.add(Invoice(customer=c, invoice_no=f"S{i}", invoice_date=date(2026, 11, 1), due_date=date(2026, 11, 5), amount=Decimal(100)))
        db.add(Message(customer=c, kind="reminder", run_date=clock.today(), status="failed", channel="telegram", error="blocked"))
    db.commit()
    today = logged_in.get("/").text
    assert 'href="/today/needs"' in today and 'href="/today/detail"' in today and "More detail" in today
    full = logged_in.get("/today/needs").text
    assert all(f"Message to {n} failed" in full for n in names)
    assert sum(f"Message to {n} failed" in today for n in names) == 3

    page = logged_in.get("/messages").text
    m = db.query(Message).order_by(Message.id.desc()).first()
    assert f'href="/messages/{m.id}"' in page and 'href="/messages/sent"' in page
    assert "Shop 0" in logged_in.get("/messages/sent?channel=telegram&status=failed").text
    assert "Shop 0" not in logged_in.get("/messages/sent?channel=waweb").text
    assert logged_in.get("/today/nothing").status_code == 404
