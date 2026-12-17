"""Phase 3 of docs/security-review.md: a run on a computer can't touch real things."""

import json

from sqlalchemy import select

import run_local
from app import config
from app.channels import telegram as tg
from app.channels.telegram_inbound import TelegramPoller
from app.channels.waweb_process import sender_env
from app.importers.outstanding import normalize_phone
from app.models import Customer
from app.seed import seed_demo
from tests.test_telegram import BASE, bot, ok  # noqa: F401  (pytest fixture)


def test_production_unless_it_clearly_is_not():
    assert config.is_production("production", False, False)
    assert config.is_production("prod", False, True)          # a typo is production, not development
    assert config.is_production("", True, True)                # on Render, always
    assert config.is_production("", False, False)              # Postgres and no APP_ENV
    assert not config.is_production("", False, True)           # SQLite and no APP_ENV: a computer
    assert not config.is_production("development", False, False)


def test_a_local_server_refuses_a_shared_database(monkeypatch):
    monkeypatch.setattr(config, "USES_SQLITE", False)
    monkeypatch.setattr(config, "ALLOW_SHARED_DB", False)
    assert config.development_problems()
    monkeypatch.setattr(config, "ALLOW_SHARED_DB", True)
    assert not config.development_problems()


def test_local_secrets_are_random_and_kept(tmp_path):
    path = tmp_path / "secrets.json"
    first = config.local_secrets(path)
    assert len(first["session_secret"]) >= 40 and first["admin_password"] not in config._WEAK
    assert config.local_secrets(path) == first == json.loads(path.read_text())
    assert config.local_secrets(tmp_path / "other.json") != first


def test_a_local_run_keeps_whatsapp_business_in_test_mode():
    assert run_local.local_env("http://127.0.0.1:8000")["WHATSAPP_PROVIDER"] == "dryrun"
    assert "WHATSAPP_PROVIDER" not in run_local.local_env("http://127.0.0.1:8000", meta=True)


def test_sample_customers_have_numbers_no_one_can_have(db):
    seed_demo(db)
    phones = [c.phone for c in db.scalars(select(Customer)).all() if c.phone]
    assert phones and all(normalize_phone(p) is None for p in phones)


def test_the_app_answers_only_to_its_own_names(client):
    assert client.get("/login").status_code == 200
    assert client.get("/login", headers={"host": "attacker.example"}).status_code == 400


def test_polling_leaves_a_bot_with_a_webhook_alone(bot, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "TELEGRAM_TAKE_BOT", False)
    bot.post(f"{BASE}/getWebhookInfo").mock(return_value=ok({"url": "https://payment-reminders.onrender.com/webhooks/telegram"}))
    delete = bot.post(f"{BASE}/deleteWebhook").mock(return_value=ok(True))
    poller = TelegramPoller(tg.telegram_channel(), None)
    assert poller._bot_is_free() is False and not delete.called
    monkeypatch.setattr(config, "TELEGRAM_TAKE_BOT", True)
    assert poller._bot_is_free() is True and delete.called


def test_polling_a_free_bot(bot):  # noqa: F811
    bot.post(f"{BASE}/getWebhookInfo").mock(return_value=ok({"url": ""}))
    assert TelegramPoller(tg.telegram_channel(), None)._bot_is_free() is True


def test_the_demo_sender_gets_only_what_it_needs(monkeypatch):
    for name, value in (("TELEGRAM_BOT_TOKEN", "123:abc"), ("DATABASE_URL", "postgres://x"), ("RAZORPAY_KEY_SECRET", "s"),
                        ("ADMIN_PASSWORD", "p"), ("TIMEZONE", "Asia/Kolkata")):
        monkeypatch.setenv(name, value)
    env = sender_env()
    assert not {"TELEGRAM_BOT_TOKEN", "DATABASE_URL", "RAZORPAY_KEY_SECRET", "ADMIN_PASSWORD", "SESSION_SECRET"} & set(env)
    assert env["WAWEB_SECRET"] == config.WAWEB_SECRET and env["WAWEB_SKIP_ENV_FILE"] == "1" and env["TIMEZONE"] == "Asia/Kolkata"

