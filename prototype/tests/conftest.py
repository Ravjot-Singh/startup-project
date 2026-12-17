"""Shared fixtures.

Tests run on in-memory SQLite by default. Set TEST_DATABASE_URL (e.g. a Postgres URL in CI) to run the
same suite against that database instead; its tables are dropped and recreated for every test.
"""

import os
import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import MetaData, create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import config
from app.db import get_db, init_db, make_engine
from app.seed import seed_rules

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")
ADMIN_USER, ADMIN_PASS = "owner", "test-password-123"


def drop_everything(engine) -> None:
    """Drop every table in the database, including ones the models no longer have (e.g. reminder_logs,
    left by a migration test that stopped half-way), so one failed test can't break the ones after it."""
    found = MetaData()
    found.reflect(engine)
    found.drop_all(engine)


def _engine():
    if TEST_DATABASE_URL:
        engine = make_engine(TEST_DATABASE_URL)
        drop_everything(engine)
        return engine
    return create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)


@pytest.fixture(autouse=True)
def no_real_channels(monkeypatch):
    """Keep the developer's .env (a real Telegram bot token, a logged-in demo WhatsApp number, Meta keys)
    out of the tests: no test may send a real message. Tests that need a channel turn it on themselves."""
    monkeypatch.setattr(config, "WHATSAPP_PROVIDER", "dryrun")
    monkeypatch.setattr(config, "WAWEB_ENABLED", False)
    monkeypatch.setattr(config, "WAWEB_URL", "http://127.0.0.1:8100")
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setattr(config, "RAZORPAY_KEY_ID", "")
    monkeypatch.setattr(config, "RAZORPAY_KEY_SECRET", "")
    monkeypatch.setattr(config, "RAZORPAY_WEBHOOK_SECRET", "")


@pytest.fixture
def db():
    from app import business

    business.reset()  # no business details left over from another test's database
    engine = _engine()
    init_db(engine)
    session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    seed_rules(session)
    # The older tests are about the schedule counted from the due date; test_bill_schedule.py switches
    from app import settings

    settings.set_value(session, "reminder_basis", "due")
    yield session
    session.close()
    drop_everything(engine)
    engine.dispose()


@pytest.fixture
def client(db, monkeypatch):
    """A TestClient wired to the test database (the app's startup/lifespan is not run)."""
    from app import login_guard
    from app.main import app

    login_guard.reset()
    monkeypatch.setattr(config, "ADMIN_USERNAME", ADMIN_USER)
    monkeypatch.setattr(config, "ADMIN_PASSWORD", ADMIN_PASS)
    monkeypatch.setattr(config, "WHATSAPP_PROVIDER", "dryrun")
    app.dependency_overrides[get_db] = lambda: db
    # Not used as a context manager on purpose: that would run the app's startup (migrations,
    # scheduler) against the real database.
    c = TestClient(app, follow_redirects=False)
    yield c
    app.dependency_overrides.clear()


def csrf_from(html: str) -> str:
    m = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert m, "page has no CSRF token"
    return m.group(1)


@pytest.fixture
def logged_in(client):
    """A client that is logged in. Use client.csrf for POST forms."""
    token = csrf_from(client.get("/login").text)
    r = client.post("/login", data={"username": ADMIN_USER, "password": ADMIN_PASS, "csrf_token": token})
    assert r.status_code == 303 and r.headers["location"] == "/"
    client.csrf = csrf_from(client.get("/settings").text)  # logging in starts a fresh session, with a new token
    return client
