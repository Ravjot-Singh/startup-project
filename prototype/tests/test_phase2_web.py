"""Phase 2 of docs/security-review.md: login limits, sessions, security headers, body size, no inline scripts."""

import re
from datetime import date
from decimal import Decimal

from app import config, entry, login_guard
from app.routes import pages
from tests.conftest import ADMIN_PASS, ADMIN_USER, csrf_from


def _try(client, username, password):
    token = csrf_from(client.get("/login").text)
    return client.post("/login", data={"username": username, "password": password, "csrf_token": token})


# ---------- login limits ----------

def test_five_wrong_tries_then_even_the_right_password_waits(client):
    for _ in range(login_guard.FREE_TRIES):
        assert _try(client, ADMIN_USER, "wrong").status_code == 401
    r = _try(client, ADMIN_USER, ADMIN_PASS)
    assert r.status_code == 429 and "Too many wrong tries" in r.text
    login_guard.reset()
    assert _try(client, ADMIN_USER, ADMIN_PASS).status_code == 303


def test_waits_grow_and_are_capped():
    login_guard.reset()
    for i in range(login_guard.FREE_TRIES):
        login_guard.failed("1.2.3.4", "x", now=1000.0)
    assert login_guard.wait_seconds("1.2.3.4", "x", now=1000.0) == login_guard.FIRST_WAIT + 1
    assert login_guard.wait_seconds("1.2.3.4", "x", now=1000.0 + login_guard.FIRST_WAIT + 1) == 0
    for _ in range(20):
        login_guard.failed("1.2.3.4", "x", now=2000.0)
    assert login_guard.wait_seconds("9.9.9.9", "x", now=2000.0) == login_guard.MAX_WAIT + 1  # per username too
    login_guard.reset()


def test_any_characters_in_the_login_are_fine(client):
    assert _try(client, "admïn", "pässwörd").status_code == 401


def test_online_the_address_is_the_one_renders_proxy_added(monkeypatch):
    class Req:
        headers = {"x-forwarded-for": "6.6.6.6, 203.0.113.9"}
        client = type("C", (), {"host": "10.0.0.1"})()

    monkeypatch.setattr(config, "IS_PRODUCTION", True)
    assert login_guard.client_ip(Req()) == "203.0.113.9"
    monkeypatch.setattr(config, "IS_PRODUCTION", False)
    assert login_guard.client_ip(Req()) == "10.0.0.1"


# ---------- sessions ----------

def test_a_login_ends_after_12_hours_however_much_it_is_used(logged_in, monkeypatch):
    assert logged_in.get("/").status_code == 200
    real = pages.systime.time
    monkeypatch.setattr(pages.systime, "time", lambda: real() + pages.SESSION_SECONDS + 5)
    r = logged_in.get("/")
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_changing_the_password_logs_everyone_out(logged_in, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "a-new-long-password-123")
    assert logged_in.get("/").status_code == 303


def test_production_wants_a_14_character_password(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "only12chars!")
    assert any("ADMIN_PASSWORD" in p for p in config.production_problems())
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "four random words here")
    assert not any("ADMIN_PASSWORD" in p for p in config.production_problems())


# ---------- headers and hidden pages ----------

def test_every_response_has_the_security_headers(client):
    r = client.get("/login")
    csp = r.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp and "unsafe-inline" not in csp.split("script-src")[1].split(";")[0]
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


def test_pages_have_no_inline_scripts(logged_in, db):
    c = entry.new_customer(db, "Script Shop", phone="9876500001")
    entry.add_bill(db, c, "x');alert(1);('", date(2026, 11, 1), date(2026, 11, 15), Decimal(100))
    for path in ("/", f"/customers/{c.id}/bills", f"/customers/{c.id}/sending", f"/customers/{c.id}/telegram", "/rules",
                 "/messages/sent", "/login", "/settings"):
        html = logged_in.get(path).text
        assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html), path
        assert not re.search(r"\son[a-z]+=", html), path
    bills = logged_in.get(f"/customers/{c.id}/bills").text
    assert 'data-confirm="Remove bill x&#39;);alert(1);(&#39;?"' in bills


# ---------- body size ----------

def test_big_bodies_are_refused_before_reading(client):
    r = client.post("/login", content=b"a" * (70 * 1024), headers={"content-type": "application/x-www-form-urlencoded"})
    assert r.status_code == 413
    r = client.post("/import", content=b"a" * (70 * 1024), headers={"content-type": "multipart/form-data; boundary=x"})
    assert r.status_code != 413  # uploads may be bigger


def test_a_big_body_without_a_length_is_cut_off(client):
    def chunks():
        for _ in range(100):
            yield b"a" * 1024

    r = client.post("/login", content=chunks(), headers={"content-type": "application/x-www-form-urlencoded"})
    assert r.status_code == 413


def test_a_form_without_a_session_is_refused_before_reading(client):
    r = client.post("/customers/new", data={"name": "X", "csrf_token": "anything"})
    assert r.status_code == 403
