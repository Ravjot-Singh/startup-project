"""Phase 6 of docs/security-review.md: tidy-up."""

from datetime import date, timedelta

import httpx
import pytest

from app import clock, config
from app.channels.telegram import TelegramChannel, TelegramError
from app.models import Customer, Message
from app.routes import live


def test_more_than_a_page_of_changes_at_one_instant_all_arrive(db):
    c = Customer(name="Busy Shop", phone="919800000009")
    db.add(c)
    db.commit()
    w = live.Watcher.start(db)
    at = w.since + timedelta(seconds=1)
    db.add_all([Message(customer=c, run_date=date.today(), status="sent", channel="meta", updated_at=at)
                for _ in range(150)])
    db.commit()
    # the same instant for all of them: as when one upload or one tick changes many messages at once
    db.query(Message).update({Message.updated_at: at})
    db.commit()
    got = w.changes() + w.changes()
    assert len(got) == 150 and len({e["id"] for e in got}) == 150
    assert w.changes() == []


@pytest.mark.parametrize("raw", ["abc+/=def==", "has spaces in it", "x" * 300])
def test_a_generated_webhook_secret_is_made_telegram_safe(raw):
    safe = config.telegram_secret(raw)
    assert safe and len(safe) <= 256 and all(ch.isalnum() or ch in "_-" for ch in safe)
    assert config.telegram_secret(raw) == safe  # the same every time: registration and checks agree


def test_a_fine_webhook_secret_is_kept():
    assert config.telegram_secret("abc_DEF-123") == "abc_DEF-123"


def test_the_bot_token_never_appears_in_an_error():
    token = "123456:SECRET-token"

    def boom(request):
        raise httpx.ConnectError(f"failed for {request.url}", request=request)

    ch = TelegramChannel(token, client=httpx.Client(transport=httpx.MockTransport(boom)))
    with pytest.raises(TelegramError) as e:
        ch.call("getMe")
    assert token not in str(e.value) and "<bot token>" in str(e.value)


def test_versions_have_the_fixes():
    import jinja2
    import starlette

    assert tuple(int(x) for x in starlette.__version__.split(".")[:2]) >= (0, 49)
    assert tuple(int(x) for x in jinja2.__version__.split(".")) >= (3, 1, 6)
    assert clock  # app clock still imports with the new tzdata
