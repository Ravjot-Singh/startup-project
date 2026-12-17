import hashlib
import os
from pathlib import Path

from dotenv import load_dotenv

# The project folder (prototype/): .env and the local SQLite database live here, wherever the app is started from.
PROJECT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_DIR / ".env")


def _int(name: str, default: int) -> int:
    return int(os.getenv(name, default))


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


def normalize_db_url(url: str) -> str:
    """Neon/Render hand out postgres:// or postgresql:// URLs; SQLAlchemy needs the psycopg (v3) driver name."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


# "development" (default) or "production". Production refuses to start with default secrets.
APP_ENV = os.getenv("APP_ENV", "development").strip().lower()
IS_PRODUCTION = APP_ENV == "production"

# Postgres (Neon) connection string. Empty or unset = a local SQLite file, prototype/reminders.db.
LOCAL_SQLITE_URL = f"sqlite:///{(PROJECT_DIR / 'reminders.db').as_posix()}"


def resolve_database_url(raw: str | None) -> str:
    return normalize_db_url((raw or "").strip().strip("'\"") or LOCAL_SQLITE_URL)


def default_local_scheduler(is_production: bool, uses_sqlite: bool) -> bool:
    return not is_production and uses_sqlite


DATABASE_URL = resolve_database_url(os.getenv("DATABASE_URL"))
USES_SQLITE = DATABASE_URL.startswith("sqlite")

# All dates/times in the app are in this zone, whatever the server clock is set to.
TIMEZONE = os.getenv("TIMEZONE", "Asia/Kolkata")

BUSINESS_NAME = os.getenv("BUSINESS_NAME", "ABC Frozen Foods")
BUSINESS_UPI_ID = os.getenv("BUSINESS_UPI_ID", "")

# Defaults for the settings stored in the database (the Settings page changes them later).
REMINDER_RUN_HOUR = _int("REMINDER_RUN_HOUR", 10)
SEND_WINDOW_START = _int("SEND_WINDOW_START", 9)
SEND_WINDOW_END = _int("SEND_WINDOW_END", 20)

WHATSAPP_PROVIDER = os.getenv("WHATSAPP_PROVIDER", "dryrun")
META_WA_TOKEN = os.getenv("META_WA_TOKEN", "")
META_WA_PHONE_NUMBER_ID = os.getenv("META_WA_PHONE_NUMBER_ID", "")
META_WA_TEMPLATE_LANG = os.getenv("META_WA_TEMPLATE_LANG", "en")
META_WA_VERIFY_TOKEN = os.getenv("META_WA_VERIFY_TOKEN", "change-me")
# Meta App Dashboard -> App settings -> Basic -> App secret. Used to verify webhook signatures.
META_APP_SECRET = os.getenv("META_APP_SECRET", "")

# ---------- Extra channels for testing and demos (see docs/demo-channels.md) ----------
# Each one is used next to Meta (above), never instead of it: a customer's channel picks the one to use.

# Unofficial WhatsApp: a small Node program (prototype/waweb, Baileys) logged in to a spare WhatsApp
# number by QR code. Not allowed by WhatsApp's terms: only for testing and demos, never the business's
# real number.
WAWEB_ENABLED = _bool("WAWEB_ENABLED", False)
WAWEB_URL = os.getenv("WAWEB_URL", "http://127.0.0.1:8100").rstrip("/")
# Start that program together with the app (on your computer). Online it runs as its own service.
WAWEB_AUTOSTART = _bool("WAWEB_AUTOSTART", not IS_PRODUCTION)
# Where that program sends delivery receipts and replies back to (this app's address)
APP_URL = os.getenv("APP_URL", "http://127.0.0.1:8000").rstrip("/")

# Razorpay Payment Links: each message's pay link, and payments made through it recorded on their own.
# TEST MODE ONLY for now: keys must start with rzp_test_ (no real money moves). Live keys are refused.
RAZORPAY_KEY_ID = os.getenv("RAZORPAY_KEY_ID", "").strip()
RAZORPAY_KEY_SECRET = os.getenv("RAZORPAY_KEY_SECRET", "").strip()
# Optional: the secret typed into Razorpay's webhook settings (only for the hosted app; locally the app checks
# each link every minute instead)
RAZORPAY_WEBHOOK_SECRET = os.getenv("RAZORPAY_WEBHOOK_SECRET", "").strip()


def razorpay_on() -> bool:
    """Both keys set, and test keys: a live key is never used."""
    return bool(RAZORPAY_KEY_SECRET) and RAZORPAY_KEY_ID.startswith("rzp_test_")


# Telegram bot from @BotFather. Empty = Telegram is off.
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
# "polling" (your computer: the app asks Telegram for new messages) or "webhook" (online: Telegram calls
# /webhooks/telegram; register it once with  python -m app.telegram_setup).
TELEGRAM_MODE = os.getenv("TELEGRAM_MODE", "webhook" if IS_PRODUCTION else "polling").strip().lower()

# Secret the external cron (cron-job.org) sends in the X-Tick-Token header to POST /jobs/tick.
# Empty = the endpoint is switched off.
TICK_TOKEN = os.getenv("TICK_TOKEN", "")
# Run the tick in-process every few minutes (handy locally). Off in production, where the
# free host sleeps and the external cron does the waking. Also off by default when a local copy
# points at a shared Postgres database (e.g. the live Neon one), so it doesn't send alongside the server.
LOCAL_SCHEDULER = _bool("LOCAL_SCHEDULER", default_local_scheduler(IS_PRODUCTION, USES_SQLITE))
# How often that built-in timer ticks. 600 = every 10 minutes; 60 for demos, so a reminder set for
# 10:42 goes out at 10:42.
LOCAL_TICK_SECONDS = max(15, _int("LOCAL_TICK_SECONDS", 600))

ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "change-me")
SESSION_SECRET = os.getenv("SESSION_SECRET", "dev-secret-change-me")


def _derived_secret(purpose: str) -> str:
    return hashlib.sha256(f"{purpose}:{SESSION_SECRET}".encode()).hexdigest()[:40]


# Shared secret between the app and the unofficial WhatsApp program (both directions). The program reads
# the same .env, so leaving it empty works on one computer; set it explicitly when they run apart (online).
WAWEB_SECRET = os.getenv("WAWEB_SECRET", "").strip() or _derived_secret("waweb")
# Telegram sends this back in a header on every webhook call, proving the call is really from Telegram
TELEGRAM_WEBHOOK_SECRET = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip() or _derived_secret("telegram")


def meta_enabled() -> bool:
    return WHATSAPP_PROVIDER == "meta"


def enabled_channels() -> list[str]:
    """Channels that really send, in fallback order. Empty = test mode (nothing is sent)."""
    return [name for name, on in (("meta", meta_enabled()), ("waweb", WAWEB_ENABLED), ("telegram", bool(TELEGRAM_BOT_TOKEN))) if on]

_WEAK = {"", "change-me", "dev-secret-change-me", "change-me-to-a-long-random-string", "admin", "password"}


def production_problems() -> list[str]:
    """Reasons the current configuration is not safe to run in production (empty list = fine)."""
    problems = []
    if ADMIN_PASSWORD in _WEAK or len(ADMIN_PASSWORD) < 14:
        problems.append("ADMIN_PASSWORD must be set to a strong password (14+ characters, e.g. four random words)")
    if SESSION_SECRET in _WEAK or len(SESSION_SECRET) < 32:
        problems.append("SESSION_SECRET must be a random string of 32+ characters")
    if len(TICK_TOKEN) < 24:
        problems.append("TICK_TOKEN must be a random string of 24+ characters")
    if DATABASE_URL.startswith("sqlite"):
        problems.append("DATABASE_URL must point to Postgres (files on the free host are wiped on restart)")
    if WHATSAPP_PROVIDER == "meta":
        if not META_APP_SECRET:
            problems.append("META_APP_SECRET is required to verify WhatsApp webhooks")
        if META_WA_VERIFY_TOKEN in _WEAK:
            problems.append("META_WA_VERIFY_TOKEN must be changed from the default")
    if WAWEB_ENABLED:
        problems.append("WAWEB_ENABLED must be false online: the WhatsApp demo number runs only on your own computer "
                        "(a login from a server's address is far more likely to get the number banned)")
    if TELEGRAM_BOT_TOKEN and TELEGRAM_MODE == "webhook":
        if len(os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()) < 24:
            problems.append("TELEGRAM_WEBHOOK_SECRET must be a random string of 24+ characters (letters, digits, _ and -)")
        if not APP_URL.startswith("https://"):
            problems.append("APP_URL must be the app's public https address, e.g. https://payment-reminders.onrender.com "
                            "(Telegram sends the bot's messages there)")
    return problems
